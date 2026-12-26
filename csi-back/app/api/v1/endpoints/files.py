"""独立的文件库接口。不开启时不访问任何业务索引或文件集合。"""

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, Request, Response
from pymongo.errors import PyMongoError

from app.core.exceptions import ApiException, ForbiddenException, NotFoundException
from app.db import get_es, get_mongodb
from app.dependencies.auth import get_current_user
from app.schemas.files import (
    FileAccess,
    FileID,
    FileQuery,
    FileUpload,
    JobAction,
    JobRepeat,
    Purpose,
    ResolveFiles,
    OwnerFiles,
    DetachFile,
)
from app.schemas.response import ApiResponseSchema as Result
from app.service.files.catalog import SCHEMA
from app.service.files.content import ContentRoute, grant, same_site_origin, stream
from app.service.files.maintenance import summary
from app.service.files.migration import control, enqueue, job_view
from app.service.files.plans import Plan, signature
from app.service.files.policy import FileSettings, policy
from app.service.files.reading import detach, owner_page, read_options
from app.service.files.reader import EXECUTE, MAINTAIN, UPLOAD, Reader
from app.service.files.storage import private_write_options
from app.service.files.uploads import Uploads, upload_view
from app.utils.cos import get_cos_client
from app.utils.status_codes import FILE_CONFLICT, FILE_UNAVAILABLE

router = APIRouter(prefix="/files", tags=["文件库"])
content_router = APIRouter(route_class=ContentRoute)


async def reader(user=Depends(get_current_user)):
    """文件库独立开关和目录权限不会改变原业务详情的读取入口。"""
    if not policy().config.catalog_read:
        raise NotFoundException("文件库尚未启用")
    return await Reader.load(get_mongodb(), get_es(), policy(), user)


async def upload_service(current=Depends(reader)):
    """从服务器会话确定用户及个人文件区。"""
    if not current.allowed(UPLOAD):
        raise ForbiddenException("无文件上传权限")
    if not await current.db.file_jobs.find_one({"_id": SCHEMA}, {"_id": 1}):
        raise ApiException(FILE_UNAVAILABLE, "文件库尚未初始化")
    return Uploads(current.db, current.policy, current.user.id)


async def operator(current=Depends(reader)):
    """运维操作同时需要维护视图权限、执行权限和写入总开关。"""
    if not current.allowed(MAINTAIN) or not current.allowed(EXECUTE) or current.policy.config.scan_mode != "apply":
        raise ForbiddenException("未授予任务控制权限或未开启目录写入")
    return current


@router.get("/capabilities", summary="查询文件库开放范围")
async def capabilities(user=Depends(get_current_user)):
    """旧系统默认不展示入口，关闭时不连接文件存储。"""
    if not FileSettings().catalog_read:
        return Result.success({"enabled": False})
    current = await reader(user)
    if not await current.db.file_jobs.find_one({"_id": SCHEMA}, {"_id": 1}):
        return Result.success({"enabled": False})
    return Result.success(
        {
            "enabled": True,
            "upload": current.policy.upload_enabled and current.allowed(UPLOAD),
            "maintenance": current.allowed(MAINTAIN),
            "orphans": current.can_review_orphans,
            "owners": current.kinds,
            "reading": read_options(current),
            "control": current.allowed(MAINTAIN)
            and current.allowed(EXECUTE)
            and current.policy.config.scan_mode == "apply",
        }
    )


@router.post("/search", summary="按可见文件检索")
async def search(data: FileQuery, current=Depends(reader)):
    """按物理文件去重，未归档项从引用视图查找。"""
    page = await current.search(data, grouped=True)
    return Result.success(page)


@router.post("/references/search", summary="按引用位置检索")
async def references(data: FileQuery, current=Depends(reader)):
    """同时包含未能关联已归档对象的可见来源。"""
    page = await current.search(data)
    return Result.success(page)


@router.post("/references/resolve", summary="批量解析现有文件引用")
async def resolve(data: ResolveFiles, current=Depends(reader)):
    """按输入位置返回已授权的引用，失效和无权均返回空项。"""
    records = {item["reference"]["id"]: item async for item in current.visible(FileQuery(), ref_ids=data.ref_ids)}
    return Result.success({"items": [records.get(key) for key in data.ref_ids]})


@router.post("/references/owners", summary="按业务类型和版本批量解析可见位置")
async def owners(data: OwnerFiles, request: Request, response: Response, current=Depends(reader)):
    """关联当前用户实际可见的详情或消息页，正文不经此接口传输。"""
    response.headers["Cache-Control"] = "no-store"
    page = await owner_page(current, data, request, response)
    # 比对或没有可预览文件时仍是带凭据的请求，但不能签发票据。
    if not page["ticket"]:
        request.state.file_ticket_origin = same_site_origin(request)
    return Result.success(page)


@router.post("/references/{ref_id}/detach", summary="从可编辑的人工修订中移除一处图片")
async def remove_reference(ref_id: FileID, data: DetachFile, current=Depends(reader)):
    """校验文件权限、原业务权限和预期版本，不直接改动引用组或对象。"""
    return await detach(current, ref_id, data.version)


@router.post("/references/{ref_id}/access", summary="申请文件短时访问")
async def access(ref_id: FileID, data: FileAccess, request: Request, response: Response, current=Depends(reader)):
    """获得仅限一个引用及一个用途的原生媒体访问入口。"""
    ticket = await grant(current, request, response, ref_id, data.purpose)
    return Result.success(ticket)


@content_router.get("/content/{ref_id}/{purpose}", summary="受控预览或下载", response_class=Response)
async def content(ref_id: FileID, purpose: Purpose, request: Request, current=Depends(reader)):
    """媒体标签与已认证客户端复用同一套单段 Range 读取逻辑。"""
    try:
        return await stream(current, request, ref_id, purpose)
    except (ApiException, ClientError, BotoCoreError, PyMongoError, ValueError):
        return Response(status_code=404, headers={"Cache-Control": "no-store"})


@content_router.get("/content/batch/{batch_id}/{ref_id}/{purpose}", summary="读取已验证的同页媒体", response_class=Response)
async def batch_content(batch_id: FileID, ref_id: FileID, purpose: Purpose, request: Request, current=Depends(reader)):
    """批量签发只允许预览，逐次读取仍验证原引用和实际来源。"""
    if purpose != "preview":
        return Response(status_code=404, headers={"Cache-Control": "no-store"})
    return await content(ref_id, purpose, request, current)


router.include_router(content_router)


@router.get("/uploads", summary="个人配额与近期上传")
async def upload_list(uploads=Depends(upload_service)):
    """只列出当前用户自己的上传记录。"""
    state = await uploads.overview()
    return Result.success(state)


@router.post("/uploads", summary="创建上传意图")
async def create_upload(data: FileUpload, uploads=Depends(upload_service)):
    """在接收字节之前核对容量及请求唯一性。"""
    state = await uploads.create(data)
    return Result.success(state)


@router.get("/uploads/{upload_id}", summary="查询上传进度")
async def upload_status(upload_id: FileID, uploads=Depends(upload_service)):
    """恢复网络中断前已完成的步骤。"""
    state = await uploads.get(upload_id)
    return Result.success(upload_view(state))


@router.put("/uploads/{upload_id}/content", summary="接收有长度上限的上传流")
async def upload_body(upload_id: FileID, request: Request, uploads=Depends(upload_service)):
    """只接收原始字节，上传路径由后端决定。"""
    try:
        async with get_cos_client(**private_write_options(uploads.policy)) as client:
            return Result.success(await uploads.receive(upload_id, request.stream(), client))
    except (BotoCoreError, ClientError, RuntimeError, OSError):
        raise ApiException(FILE_UNAVAILABLE, "私有存储暂不可用，请稍后重试") from None


@router.post("/uploads/{upload_id}/complete", summary="验证上传并建立个人引用")
async def upload_complete(upload_id: FileID, uploads=Depends(upload_service)):
    """对象字节和元信息一致后才能通过文件库读取。"""
    try:
        async with get_cos_client() as client:
            return Result.success(await uploads.complete(upload_id, client))
    except (BotoCoreError, ClientError, RuntimeError, OSError, ValueError):
        raise ApiException(FILE_UNAVAILABLE, "上传核验未完成，请稍后重试") from None


@router.delete("/uploads/{upload_id}", summary="取消尚未完成的上传")
async def cancel_upload(upload_id: FileID, uploads=Depends(upload_service)):
    """只撤销上传意图，不执行对象删除。"""
    state = await uploads.cancel(upload_id)
    return Result.success(state)


@router.get("/maintenance/summary", summary="读取维护概况")
async def dashboard(current=Depends(reader)):
    """显示受管历史对象及任务运行情况，独立于个人文件库统计。"""
    stats = await summary(current.db)
    return Result.success(stats)


@router.get("/maintenance/jobs/{job_id}", summary="读取任务进度与脱敏异常")
async def job_info(job_id: FileID, current=Depends(reader)):
    """不返回对象键、原始业务定位和存储令牌。"""
    doc = await current.db.file_jobs.find_one({"_id": job_id, "kind": "scan"})
    if not doc:
        raise NotFoundException("扫描任务不存在")
    samples = (
        await current.db.file_jobs.find(
            {"parent_id": job_id, "kind": "issue"}, {"_id": 0, "error": 1, "subject": 1}
        )
        .limit(30)
        .to_list(30)
    )
    return Result.success({**job_view(doc), "samples": samples})


@router.post("/maintenance/jobs", summary="重新排队既有授权计划")
async def repeat_job(data: JobRepeat, current=Depends(operator)):
    """仅允许复跑已审核的不含字节下载和撤销操作的计划，实际运行由命令领取。"""
    original = await current.db.file_jobs.find_one(
        {
            "_id": data.job_id,
            "plan_id": data.plan_id,
            "kind": "scan",
            "status": "succeeded",
            "plan.command": {"$in": ["inventory", "references", "reconcile"]},
        }
    )
    if not original:
        raise NotFoundException("未找到可复跑的计划")
    plan = Plan.model_validate(original["plan"])
    if await signature(plan, current.policy, current.db, current.es) != data.plan_id:
        raise ApiException(FILE_CONFLICT, "范围或索引已变动，请重新盘点")
    queued = await enqueue(current.db, plan, data.plan_id, current.user.id, write=True)
    return Result.success(job_view(queued))


@router.post("/maintenance/jobs/{job_id}/actions", summary="控制文件任务")
async def manage_job(job_id: FileID, data: JobAction, current=Depends(operator)):
    """只控制已创建任务，不接受存储路径或任意扫描条件。"""
    try:
        return Result.success(job_view(await control(current.db, job_id, data.action, current.user.id)))
    except ValueError as exc:
        raise ApiException(FILE_CONFLICT, str(exc)) from exc


@router.get("/{file_id}/references", summary="反查当前可见的来源")
async def uses(file_id: FileID, cursor: FileID | None = None, limit: int = 32, current=Depends(reader)):
    """按引用翻页，不暴露不可见来源总量。"""
    page = await current.search(FileQuery(cursor=cursor, limit=min(100, max(1, limit))), file_id=file_id)
    return Result.success(page)


@router.get("/{file_id}", summary="文件技术信息及可见引用统计")
async def detail(file_id: FileID, current=Depends(reader)):
    """只根据实际仍可见的引用生成详情。"""
    data = await current.detail(file_id)
    return Result.success(data)
