"""统一错误格式（《API 接口规范》§1.5）：{"code", "message", "detail"}。"""

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


class AppError(Exception):
    status_code = 400
    code = "BAD_REQUEST"
    message = "请求有误"

    def __init__(
        self, message: str | None = None, *, code: str | None = None, detail: Any = None, status_code: int | None = None
    ) -> None:
        self.message = message or self.message
        self.code = code or self.code
        self.status_code = status_code or self.status_code
        self.detail = detail
        super().__init__(self.message)


class Unauthorized(AppError):
    status_code, code, message = 401, "UNAUTHORIZED", "未登录或登录已过期"


class Forbidden(AppError):
    status_code, code, message = 403, "FORBIDDEN", "没有权限"


class NotFound(AppError):
    """跨 workspace 访问也返回它，不暴露资源是否存在（《API 接口规范》§1.5）。"""

    status_code, code, message = 404, "NOT_FOUND", "资源不存在"


class Conflict(AppError):
    status_code, code, message = 409, "CONFLICT", "状态冲突"


class Unprocessable(AppError):
    status_code, code, message = 422, "VALIDATION_FAILED", "业务校验失败"


class TooManyRequests(AppError):
    status_code, code, message = 429, "TOO_MANY_REQUESTS", "请求过于频繁"


def _body(code: str, message: str, detail: Any = None) -> dict[str, Any]:
    return {"code": code, "message": message, "detail": detail}


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(_body(exc.code, exc.message, exc.detail), status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        detail = [{"loc": e["loc"], "msg": e["msg"]} for e in exc.errors()]
        return JSONResponse(_body("BAD_REQUEST", "参数错误", detail), status_code=400)
