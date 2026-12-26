"""原生浏览器媒体请求使用限定路径的临时票据。所有读取仍须复核当前用户权限。"""

import asyncio
from contextlib import AsyncExitStack
from datetime import datetime, timedelta, timezone
from io import BytesIO
import secrets
from urllib.parse import quote, urlsplit

from fastapi import Request, Response
from fastapi.responses import StreamingResponse
from fastapi.routing import APIRoute
import filetype
from PIL import Image
from starlette.background import BackgroundTask

from app.core.config import settings
from app.core.exceptions import ApiException, NotFoundException
from app.core.safe_mode import safe_mode
from app.db.mongodb import get_mongodb
from app.service.auth.session import verify_login_session
from app.utils.cos import get_cos_client

from .catalog import same_object
from .policy import digest
from .previews import cached_preview
from .reader import UNAVAILABLE
from .storage import BLOCK, IMAGES, PLAYABLE, checked_get, image_data, object_args, range_spec

ACCESS_SECONDS = 600
HEADERS = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox",
    "Referrer-Policy": "no-referrer",
}


def same_site_origin(request: Request) -> str | None:
    """只允许同协议、同主机的浏览器页面跨端口读取凭据模式的响应。"""
    origin = request.headers.get("origin")
    if origin:
        try:
            source = urlsplit(origin)
            if (
                source.scheme != request.url.scheme
                or source.hostname != request.url.hostname
                or source.username is not None
                or source.path or source.query or source.fragment
                or source.port == 0
            ):
                raise ValueError
        except ValueError:
            return None
    return origin


async def grant(reader, request, response, ref_id, purpose, *, targets=None):
    """给同站原生播放或下载签发路径受限的 HttpOnly 票据。

    Args:
        reader: 已校验的可见来源与用户权限。
        request: 当前登录请求。
        response: 只在此响应发送一次专用票据。
        ref_id: 单条引用。批量预览时留空。
        purpose: 票据用途，批量只允许预览。
        targets: 仅限刚刚批量验权的引用与对象映射，不接受客户端指定。
    """
    origin = same_site_origin(request)
    if request.headers.get("origin") and not origin:
        raise NotFoundException(UNAVAILABLE)
    context = request.state.auth_context
    now, token = datetime.now(timezone.utc), secrets.token_urlsafe(32)
    until = now + timedelta(seconds=ACCESS_SECONDS)
    if targets is None:
        _, doc = await reader.access(ref_id, purpose)
        fields = {"ref_id": ref_id, "file_id": doc["_id"]}
        path = f"/files/content/{ref_id}/{purpose}"
    else:
        if purpose != "preview" or not 1 <= len(targets) <= 100:
            raise NotFoundException(UNAVAILABLE)
        # 同一会话续签时路径保持稳定，播放器无需更换地址或重置进度。
        group = digest([context.session.id, context.user.authorization_version, safe_mode.get(), targets])[:32]
        fields = {"batch_id": group, "targets": targets}
        path = f"/files/content/batch/{group}"
    await reader.db.file_jobs.insert_one(
        {
            "_id": "read:" + digest(token),
            "kind": "access",
            "owner": context.user.id,
            "session_id": context.session.id,
            "cv": context.user.credential_version,
            "av": context.user.authorization_version,
            "safe": safe_mode.get(),
            **fields,
            "purpose": purpose,
            "created_at": now,
            "expires_at": until,
            "purge_at": now + timedelta(days=30),
        }
    )
    request.state.file_ticket_origin = origin
    response.set_cookie(
        "csi_file",
        token,
        max_age=ACCESS_SECONDS,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
        path=settings.API_V1_STR.rstrip("/") + path,
    )
    response.headers["Cache-Control"] = "no-store"
    return {"path": path, "expires_at": until, "purpose": purpose}


class ContentRoute(APIRoute):
    """仅绑定文件流 GET 路由，不为任何其他业务 API 接受 Cookie 身份。"""

    def get_route_handler(self):
        """为原生媒体标签补充已复核的上下文，继续经过路由权限矩阵与业务授权。"""
        handler = super().get_route_handler()

        async def protected(request: Request):
            """先识别文件票据，带 Bearer 的客户端继续使用既有鉴权。"""
            if request.headers.get("authorization"):
                return await handler(request)
            token = request.cookies.get("csi_file", "")
            if not 32 <= len(token) <= 64 or request.headers.get("sec-fetch-site") == "cross-site":
                return Response(status_code=404, headers=HEADERS)
            params = request.path_params
            ticket = await get_mongodb().file_jobs.find_one(
                {
                    "_id": "read:" + digest(token),
                    "kind": "access",
                    **({"batch_id": params["batch_id"]} if "batch_id" in params else {"ref_id": params["ref_id"]}),
                    "purpose": params["purpose"],
                    "expires_at": {"$gt": datetime.now(timezone.utc)},
                }
            )
            if not ticket or ("batch_id" in params and params["ref_id"] not in ticket.get("targets", {})):
                return Response(status_code=404, headers=HEADERS)
            original = safe_mode.set(ticket["safe"] or safe_mode.get())
            try:
                ctx = await verify_login_session(
                    {"sub": ticket["owner"], "sid": ticket["session_id"], "cv": ticket["cv"], "av": ticket["av"]}
                )
                if ticket["av"] != ctx.user.authorization_version:
                    return Response(status_code=404, headers=HEADERS)
                request.state.auth_context = ctx
                request.state.authorization_version = ctx.user.authorization_version
                request.state.file_ticket = ticket["targets"][params["ref_id"]] if "batch_id" in params else ticket["file_id"]
                return await handler(request)
            except ApiException:
                return Response(status_code=404, headers=HEADERS)
            finally:
                safe_mode.reset(original)

        return protected


async def stream(reader, request, ref_id, purpose, *, avatar=None):
    """逐次复核来源和对象指纹，按需返回缩略图、单段 Range 或完整流。

    Args:
        reader: 已完成用户权限检查的目录读取器。
        request: 携带 Range 或短期票据的请求。
        ref_id: 归属已确认的引用编号。
        purpose: 预览、缩略图或原件下载。
        avatar: 仅由会话头像入口传入的会话和成员编号。
    """
    if avatar is not None:
        if purpose != "thumbnail":
            raise NotFoundException(UNAVAILABLE)
        ref, doc = await reader.avatar(*avatar)
    else:
        ref, doc = await reader.access(ref_id, purpose)
    if getattr(request.state, "file_ticket", doc["_id"]) != doc["_id"]:
        raise NotFoundException(UNAVAILABLE)
    target = object_args(doc, reader.policy)
    stack = AsyncExitStack()
    try:
        client = await stack.enter_async_context(get_cos_client())
        head = await client.head_object(**target)
        if not same_object(doc, head) or not head.get("ETag"):
            raise NotFoundException(UNAVAILABLE)
        raw = reader.policy.config.raw_if_match
        size = doc["size"]
        headers = {**HEADERS, "Accept-Ranges": "bytes"}
        mime = "application/octet-stream"
        if purpose == "thumbnail" or (purpose == "preview" and doc.get("detected_mime") == "application/pdf"):
            preview = await cached_preview(reader.db, client, reader.policy, doc)
            if preview:
                return Response(preview, media_type="image/jpeg", headers=HEADERS)
            if doc.get("detected_mime") == "application/pdf":
                raise NotFoundException(UNAVAILABLE)
        if purpose == "download":
            name = ref["source"]["name"] or f"file-{doc['_id'][:12]}"
            headers["Content-Disposition"] = "attachment; filename*=UTF-8''" + quote(name, safe="")
        elif purpose == "thumbnail":
            if not 0 < size <= 12 * 1024 * 1024:
                raise NotFoundException(UNAVAILABLE)
            obj = await checked_get(client, target, head, raw_if_match=raw)
            async with obj["Body"]:
                if obj.get("ContentLength") != size:
                    raise NotFoundException(UNAVAILABLE)
                sample = await obj["Body"].read()
            if len(sample) != size or filetype.guess_mime(sample) not in IMAGES:
                raise NotFoundException(UNAVAILABLE)
            try:
                thumbnail = await asyncio.to_thread(image_data, BytesIO(sample), thumbnail=True)
            except (ValueError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
                raise NotFoundException(UNAVAILABLE) from exc
            return Response(thumbnail, media_type="image/jpeg", headers=HEADERS)
        else:
            if not size:
                raise NotFoundException(UNAVAILABLE)
            probe = await checked_get(
                client, target, head, raw_if_match=raw, Range=f"bytes=0-{min(8191, size - 1)}"
            )
            async with probe["Body"]:
                if probe.get("ContentLength", 8193) > 8192:
                    raise NotFoundException(UNAVAILABLE)
                mime = filetype.guess_mime(await probe["Body"].read())
            if mime not in IMAGES | PLAYABLE:
                raise NotFoundException(UNAVAILABLE)
        requested = request.headers.get("range")
        try:
            first, last = range_spec(requested, size)
        except ValueError:
            return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"})
        if requested:
            target["Range"] = f"bytes={first}-{last}"
            headers["Content-Range"] = f"bytes {first}-{last}/{size}"
        response = await checked_get(client, target, head, raw_if_match=raw)
        body = response["Body"]
        await stack.enter_async_context(body)
        if response["ContentLength"] != last - first + 1:
            raise NotFoundException(UNAVAILABLE)
        headers["Content-Length"] = str(last - first + 1)
        resources = stack.pop_all()

        async def chunks():
            """连接中断时一并释放响应体和异步客户端。"""
            try:
                while chunk := await body.read(BLOCK):
                    yield chunk
            finally:
                await resources.aclose()

        return StreamingResponse(
            chunks(),
            status_code=206 if requested else 200,
            media_type=mime,
            headers=headers,
            background=BackgroundTask(resources.aclose),
        )
    finally:
        await stack.aclose()
