import json
from loguru import logger
from typing import Callable
from fastapi import Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

from app.core.safe_mode import safe_mode
from app.schemas.response import ApiResponseSchema
import app.utils.status_codes as status_codes

logger = logger.bind(name=__name__)


class ResponseMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: ASGIApp):
        super().__init__(app)

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        response = None
        token = safe_mode.set(request.headers.get("X-Safe-Mode") == "1")
        try:
            response = await call_next(request)
            response.headers.add_vary_header("X-Safe-Mode")
            # 原生播放票据使用 Cookie，同主机不同端口时浏览器要求精确来源。
            if origin := getattr(request.state, "file_ticket_origin", None):
                response.headers["Access-Control-Allow-Origin"] = origin
                response.headers.add_vary_header("Origin")
            authorization_version = getattr(request.state, "authorization_version", None)
            if isinstance(authorization_version, int):
                response.headers["X-Authorization-Version"] = str(authorization_version)
            
            exclude_paths = ["/openapi.json", "/docs", "/redoc"]
            if any(request.url.path == path for path in exclude_paths):
                return response
            
            if response.status_code == 200 and "application/json" in response.headers.get("content-type", ""):
                response_body = b""
                async for chunk in response.body_iterator:
                    response_body += chunk
                
                try:
                    original_data = json.loads(response_body.decode())
                    
                    response_headers = dict(response.headers)
                    response_headers.pop("content-length", None)
                    
                    if not isinstance(original_data, dict) or "code" not in original_data:
                        wrapped_response = ApiResponseSchema.success(data=original_data)
                        return JSONResponse(
                            content=wrapped_response.model_dump(),
                            status_code=200,
                            headers=response_headers
                        )
                    else:
                        return JSONResponse(
                            content=original_data,
                            status_code=200,
                            headers=response_headers
                        )
                except json.JSONDecodeError:
                    return Response(
                        content=response_body,
                        status_code=response.status_code,
                        headers=dict(response.headers),
                        media_type=response.media_type
                    )
            
            return response
            
        except Exception:
            logger.exception("响应中间件处理异常")
            if response is not None:
                return response
            return JSONResponse(
                content=ApiResponseSchema.error(
                    code=status_codes.INTERNAL_ERROR,
                    message="服务器内部错误",
                ).model_dump(),
                status_code=200
            )
        finally:
            safe_mode.reset(token)
