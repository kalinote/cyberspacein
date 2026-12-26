import uuid
from datetime import datetime
from fastapi import APIRouter, Depends, Path, Query

from app.core.exceptions import BadRequestException, NotFoundException
from app.dependencies.auth import get_current_user
from app.service.auth.service import has_backend_permissions
from app.service.message import MEDIA, MISSING, content_version, find_rows, message_query, resolve

from app.core.safe_mode import SAFE_FILTER, safe_mode
from app.db.elasticsearch import get_es
from app.schemas.constants import ALL_INDEX
from app.models.annotation import AnnotationModel, AnnotationTargetModel, TextOffsetModel
from app.schemas.annotation import (
    AnnotationCreateSchema,
    AnnotationSchema,
    AnnotationUpdateSchema,
)
from app.schemas.response import ApiResponseSchema

router = APIRouter(
    prefix="/annotation",
    tags=["批注"],
)


async def _visible_notes(user, entity_uuid, notes, *, listing=False, creating=False):
    """按会话批量复核标注锚点，防止安全模式、跨会话和已删除消息泄露。

    Args:
        user: 已通过批注操作权限检查的用户。
        entity_uuid: 会话资料的业务 UUID。
        notes: 会话标注或正在创建的请求。
        listing: 列表隐藏不可读项，单条操作直接拒绝。
        creating: 新建时校验并由后端绑定选区和版本。
    """
    profile = await resolve(user, entity_uuid, roles=["conversation"])
    cid = profile["conversation_id"]
    keys = {n.meta.get("message_uuid") for n in notes if isinstance(n.meta.get("message_uuid"), str)}
    keys = list(keys)
    visible = {}
    for offset in range(0, len(keys), 200):
        hits = await find_rows(message_query([cid], [{"ids": {"values": keys[offset:offset + 200]}}]), 200)
        visible.update({hit["_id"]: hit.get("_source", {}) for hit in hits})
    media = await has_backend_permissions(user, [MEDIA])
    allowed = [n for n in notes if isinstance(n.meta.get("message_uuid"), str)
               and n.meta["message_uuid"] in visible and (media or not n.meta.get("attachment"))]
    if not listing and len(allowed) != len(notes):
        raise NotFoundException(MISSING)
    from app.service.files.telegram_links import media_version

    for note in allowed:
        meta = note.meta
        row = visible[meta["message_uuid"]]
        version = content_version(row)
        if creating and meta.get("content_version") not in (None, version):
            raise BadRequestException("消息已变化，请重新选择标注位置")
        if creating:
            meta["content_version"] = version
            for name in ("content_stale", "attachment_stale"):
                meta.pop(name, None)
        if meta.get("whole") and not meta.get("attachment") and (creating or listing):
            if creating and row.get("clean_content"):
                raise BadRequestException("请选择当前消息的原文范围")
            if listing:
                meta["content_stale"] = meta.get("content_version") != version
            region = note.target.text_offset
            region.start, region.end, region.text = 0, 4, "[消息]"
        elif not meta.get("attachment") and (creating or listing) and hasattr(note, "target"):
            region = note.target.text_offset
            raw = (row.get("clean_content") or "").encode("utf-16-le")
            valid = 0 <= region.start < region.end <= len(raw) // 2
            valid = valid and raw[region.start * 2:region.end * 2] == region.text.encode("utf-16-le")
            if creating and not valid:
                raise BadRequestException("标注选区与当前消息不符")
            if listing:
                meta["content_stale"] = not valid or meta.get("content_version", version) != version
                if meta["content_stale"]:
                    region.text = ""
        if meta.get("attachment"):
            slot = meta.get("attachment_slot")
            stale = (type(slot) is not int or not 0 <= slot < len(row.get("media_resources") or [])
                     or not meta.get("media_version") or media_version(row) != meta["media_version"])
            if stale and creating:
                raise NotFoundException(MISSING)
            if listing:
                meta["attachment_stale"] = stale
                if stale:
                    note.target.text_offset.text = ""
    return allowed


@router.get("/list", response_model=ApiResponseSchema[list[AnnotationSchema]], summary="获取批注列表")
async def list_annotations(
    entity_uuid: str = Query(..., description="实体 UUID"),
    user=Depends(get_current_user),
    entity_type: str = Query(..., description="实体类型，如 article / forum"),
):
    if safe_mode.get() and entity_type in ALL_INDEX:
        es = get_es()
        query = {"bool": {"filter": [SAFE_FILTER, {"ids": {"values": [entity_uuid]}}]}}
        result = await es.count(index=entity_type, query=query) if es is not None else {}
        if not result.get("count"):
            return ApiResponseSchema.success(data=[])
    annotations = await AnnotationModel.find(
        AnnotationModel.entity_uuid == entity_uuid,
        AnnotationModel.entity_type == entity_type,
    ).sort(AnnotationModel.created_at).to_list()

    if entity_type == "message":
        annotations = await _visible_notes(user, entity_uuid, annotations, listing=True)
    result = [AnnotationSchema.from_doc(a) for a in annotations]
    return ApiResponseSchema.success(data=result)


@router.post("", response_model=ApiResponseSchema[AnnotationSchema], summary="创建批注")
async def create_annotation(data: AnnotationCreateSchema, user=Depends(get_current_user)):
    if data.entity_type == "message":
        await _visible_notes(user, data.entity_uuid, [data], creating=True)
    annotation = AnnotationModel(
        id=str(uuid.uuid4()),
        entity_uuid=data.entity_uuid,
        entity_type=data.entity_type,
        annotation_type=data.annotation_type,
        style=data.style,
        content=data.content,
        target=AnnotationTargetModel(
            region=data.target.region,
            text_offset=TextOffsetModel(
                start=data.target.text_offset.start,
                end=data.target.text_offset.end,
                text=data.target.text_offset.text,
            ),
        ),
        meta=data.meta,
    )
    await annotation.insert()

    return ApiResponseSchema.success(data=AnnotationSchema.from_doc(annotation))


@router.put("/{annotation_id}", response_model=ApiResponseSchema[AnnotationSchema], summary="更新批注")
async def update_annotation(
    annotation_id: str = Path(..., description="批注 ID"),
    data: AnnotationUpdateSchema = ...,
    user=Depends(get_current_user),
):
    annotation = await AnnotationModel.find_one({"_id": annotation_id})
    if not annotation:
        return ApiResponseSchema.error(code=240413, message=f"批注不存在，ID: {annotation_id}")

    if annotation.entity_type == "message":
        await _visible_notes(user, annotation.entity_uuid, [annotation])
        if data.meta is not None and data.meta != annotation.meta:
            raise BadRequestException("消息标注不可更换定位信息")
    if data.content is not None:
        annotation.content = data.content
    if data.meta is not None:
        annotation.meta = data.meta
    annotation.updated_at = datetime.now()

    await annotation.save()
    result = AnnotationSchema.from_doc(annotation)
    if annotation.entity_type == "message" and not await _visible_notes(user, annotation.entity_uuid, [result], listing=True):
        raise NotFoundException(MISSING)
    return ApiResponseSchema.success(data=result)


@router.delete("/{annotation_id}", response_model=ApiResponseSchema[None], summary="删除批注")
async def delete_annotation(
    user=Depends(get_current_user),
    annotation_id: str = Path(..., description="批注 ID"),
):
    annotation = await AnnotationModel.find_one({"_id": annotation_id})
    if not annotation:
        return ApiResponseSchema.error(code=240413, message=f"批注不存在，ID: {annotation_id}")

    if annotation.entity_type == "message":
        await _visible_notes(user, annotation.entity_uuid, [annotation])
    await annotation.delete()
    return ApiResponseSchema.success()
