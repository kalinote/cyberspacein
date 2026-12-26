"""消息检索及详情的权限边界与群聊上下文。"""

import os
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from beanie import init_beanie
from motor.motor_asyncio import AsyncIOMotorClient

from app.api.v1.endpoints import annotation, message as api
from app.core.exceptions import BadRequestException, NotFoundException
from app.core.safe_mode import SAFE_FILTER, safe_mode
from app.service import message as svc


def hit(number, parent=None):
    """构造同一秒、按来源序号排序的群消息。"""
    row = dict(uuid=str(number), source_id=f"telegram:-9:{number}", conversation_id="-9", sequence=number,
               publish_at="2026-01-01T00:00:00Z", message_type="text", clean_content=f"内容{number}", sender_name="甲")
    if parent:
        row["reply_to"] = {"source_id": f"telegram:-9:{parent}"}
    return {"_source": row, "_id": str(number)}


def test_message_safe_scope_and_projection():
    """安全模式与文件权限在群名及正文检索中一致生效。"""
    token = safe_mode.set(True)
    try:
        q = svc.message_query(["-9"], [], "@群", ["conversation", "message"])
        assert q["bool"]["filter"] == [SAFE_FILTER]
        assert "file_name" not in str(q) and "conversation_username" in str(q)
        assert "file_name" in str(svc.message_query(["-9"], [], "文件", media=True))
    finally:
        safe_mode.reset(token)
    raw = dict(hit(2)["_source"], quote="其他群", reply_to={"source_id": "telegram:-92:1"},
               url="javascript:void(0)", media_resources=[{"file_name": "照片", "file_reference": "不可见"}])
    assert svc.project(raw, True)["media_resources"] == [{"file_name": "照片"}]
    row = svc.project(raw, False)
    assert not row["media_resources"] and not row["reply_to"] and "quote" not in row and "url" not in row


@pytest.mark.asyncio
async def test_read_scope(monkeypatch):
    """缺少来源授权不能通过详情、锚点绕过。"""
    user = SimpleNamespace(is_system=False, id="reader")
    db = SimpleNamespace(action_accounts=AsyncMock(), message_sources=AsyncMock())
    db.action_accounts.distinct.return_value = ["mine"]
    db.message_sources.distinct.return_value = []
    monkeypatch.setattr(svc, "get_mongodb", lambda: db)
    monkeypatch.setattr(svc, "has_backend_permissions", AsyncMock(return_value=True))
    assert await svc.visible_chats(user) == []
    with pytest.raises(NotFoundException):
        await svc.stream(user, "-9", anchor="1")
    assert db.message_sources.distinct.call_args.args[1] == {"_id": "telegram:-9", "account_id": {"$in": ["mine"]}}


@pytest.mark.asyncio
async def test_anchor_reply_and_boundary(monkeypatch):
    """锚点两侧独立续读，引用不要求父消息已在窗口中。"""
    monkeypatch.setattr(svc, "visible_chats", AsyncMock(return_value=["-9"]))
    monkeypatch.setattr(svc, "has_backend_permissions", AsyncMock(return_value=True))
    es = AsyncMock()
    es.search.return_value = {"aggregations": {"counts": {"buckets": [{"key": "telegram:-9:3", "doc_count": 1}]}}}
    monkeypatch.setattr(svc, "get_es", lambda: es)
    fetch = AsyncMock(side_effect=[[hit(3, 1)], [hit(2), hit(1)], [hit(4), hit(5)], [hit(1)], []])
    monkeypatch.setattr(svc, "find_rows", fetch)
    result = await svc.stream(None, "-9", anchor="3", limit=3)
    assert result["has_older"] and result["has_newer"]
    assert [r["sequence"] for r in result["items"]] == [2, 3, 4]
    middle = result["items"][1]
    assert middle["parent"]["uuid"] == "1" and middle["visible_replies"] == 1
    assert fetch.await_args_list[1].kwargs["search_after"] == [middle[k] for k in svc.SORT_KEYS]
    with pytest.raises(NotFoundException):
        await svc.stream(None, "-9", after="未知")
    with pytest.raises(BadRequestException):
        await svc.stream(None, "-9", before="2", after="1")


@pytest.mark.asyncio
async def test_reply_cycle(monkeypatch):
    """循环引用停止回溯且不重复列出同一节点。"""
    monkeypatch.setattr(api, "resolve", AsyncMock(return_value=hit(2, 1)["_source"]))
    monkeypatch.setattr(api, "has_backend_permissions", AsyncMock(return_value=True))
    monkeypatch.setattr(api, "find_rows", AsyncMock(side_effect=[[hit(1, 2)], [hit(1, 2), hit(3, 2)]]))
    result = (await api.replies("2", 1, None)).data
    assert result["incomplete"]
    assert [n["uuid"] for n in result["chain"]] == ["1", "2"]
    assert [n["uuid"] for n in result["replies"]] == ["3"]


@pytest.mark.asyncio
async def test_annotations_are_bound_to_visible_messages(monkeypatch):
    """不显示其他会话、不可见消息及无权读取的附件标注。"""
    monkeypatch.setattr(annotation, "resolve", AsyncMock(return_value={"conversation_id": "-9"}))
    monkeypatch.setattr(annotation, "find_rows", AsyncMock(return_value=[hit(1)]))
    monkeypatch.setattr(annotation, "has_backend_permissions", AsyncMock(return_value=False))
    notes = [SimpleNamespace(meta={"message_uuid": "1"}), SimpleNamespace(meta={"message_uuid": "2"}),
             SimpleNamespace(meta={"message_uuid": "1", "attachment": True})]
    assert await annotation._visible_notes(None, "chat", notes, listing=True) == notes[:1]
    with pytest.raises(NotFoundException):
        await annotation._visible_notes(None, "chat", notes)


@pytest.mark.asyncio
async def test_group_members_and_notes(monkeypatch):
    """本机临时库核验成员去重范围、标注增删改查及定位字段保护。"""
    port = os.getenv("CSI_TEST_MONGO_PORT")
    if not port:
        pytest.skip("需要本机隔离实例的 CSI_TEST_MONGO_PORT")
    client = AsyncIOMotorClient("127.0.0.1", int(port), serverSelectionTimeoutMS=2500)
    db = client["test_message_" + uuid.uuid4().hex]
    try:
        await init_beanie(database=db, document_models=[annotation.AnnotationModel])
        monkeypatch.setattr(api, "get_mongodb", lambda: db)
        monkeypatch.setattr(api, "visible_chats", AsyncMock(return_value=["-9"]))
        monkeypatch.setattr(api, "find_rows", AsyncMock(return_value=[hit(1)]))
        assert (await api.members("-9", 1, "", None)).data["total"] is None
        await db.conversation_members.insert_many([
            {"conversation_id": "-9", "platform": "Telegram", "user_id": "42", "role": "admin"},
            {"conversation_id": "-8", "platform": "Telegram", "user_id": "43", "role": "admin"},
        ])
        await db.external_users.insert_one({"platform": "Telegram", "user_id": "42", "display_name": "甲"})
        members = (await api.members("-9", 1, "admin", None)).data
        assert members["total"] == 1 and "display_name" not in members["items"][0]
        from app.service.files.telegram_links import source_binding

        origin = {"_id": "telegram:-9", "account_id": "test", "user_id": "5"}
        await db.message_sources.insert_one(origin.copy())
        await db.message_user_sources.insert_one({
            "platform": "Telegram", "conversation_id": "-9", "user_id": "42", "display_name": "甲（当前群）",
            "binding": source_binding(origin),
        })
        members = (await api.members("-9", 1, "admin", None, keyword="甲")).data
        assert members["items"][0]["display_name"] == "甲（当前群）"
        monkeypatch.setattr(annotation, "resolve", AsyncMock(return_value={"conversation_id": "-9"}))
        monkeypatch.setattr(annotation, "find_rows", AsyncMock(return_value=[hit(1)]))
        monkeypatch.setattr(annotation, "has_backend_permissions", AsyncMock(return_value=True))
        doc = annotation.AnnotationCreateSchema(entity_uuid="chat", entity_type="message", meta={"message_uuid": "1"},
            target={"region": "clean", "text_offset": {"start": 0, "end": 2, "text": "内容"}})
        key = (await annotation.create_annotation(doc, None)).data.id
        await annotation.update_annotation(key, annotation.AnnotationUpdateSchema(content="备注"), None)
        found = (await annotation.list_annotations("chat", None, "message")).data
        assert found[0].content == "备注" and found[0].meta["message_uuid"] == "1"
        with pytest.raises(BadRequestException):
            await annotation.update_annotation(key, annotation.AnnotationUpdateSchema(meta={"message_uuid": "2"}), None)
        changed = hit(1)
        changed["_source"]["clean_content"] = "已编辑"
        annotation.find_rows.return_value = [changed]
        updated = (await annotation.update_annotation(key, annotation.AnnotationUpdateSchema(content="新备注"), None)).data
        assert updated.meta["content_stale"] and updated.target.text_offset.text == ""
        await annotation.delete_annotation(None, key)
        assert not (await annotation.list_annotations("chat", None, "message")).data
    finally:
        await client.drop_database(db.name)
        client.close()
