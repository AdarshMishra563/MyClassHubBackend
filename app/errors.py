"""One error shape everywhere: {"error": {"code", "message"}}."""

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError, InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from starlette.exceptions import HTTPException

log = logging.getLogger("uvicorn.error")

CODES = {400: "bad_request", 401: "unauthorized", 404: "not_found", 405: "method_not_allowed", 413: "too_large"}


class AppError(HTTPException):
    def __init__(self, status: int, code: str, message: str, headers: dict | None = None):
        super().__init__(status, message, headers)
        self.code = code


def not_found(what: str = "Not found") -> AppError:
    return AppError(404, "not_found", what)


def unauthorized(message: str = "Please sign in again.") -> AppError:
    return AppError(401, "unauthorized", message)


def invalid(message: str) -> AppError:
    return AppError(422, "validation_error", message)


def body(code: str, message: str) -> dict:
    return {"error": {"code": code, "message": message}}


def readable(err: dict) -> str:
    loc = [str(p) for p in err["loc"] if p not in ("body", "query", "path", "header")]
    msg = str(err["msg"]).removeprefix("Value error, ")
    return f"{'.'.join(loc)}: {msg}" if loc else msg


def install(app: FastAPI) -> None:
    @app.exception_handler(HTTPException)
    def http_error(_: Request, exc: HTTPException):
        code = getattr(exc, "code", None) or CODES.get(exc.status_code, "error")
        return JSONResponse(body(code, str(exc.detail)), exc.status_code, exc.headers)

    @app.exception_handler(RequestValidationError)
    def bad_input(_: Request, exc: RequestValidationError):
        errors = exc.errors()
        if any(e["loc"][:1] == ("path",) for e in errors):  # a malformed id is simply an id that doesn't exist
            return JSONResponse(body("not_found", "Not found"), 404)
        message = "; ".join(readable(e) for e in errors[:3]) or "Invalid request"
        return JSONResponse(body("validation_error", message), 422)

    @app.exception_handler(IntegrityError)
    def conflict(_: Request, exc: IntegrityError):
        return JSONResponse(body("conflict", "This was changed at the same time. Please try again."), 409)

    @app.exception_handler(OperationalError)
    @app.exception_handler(InterfaceError)
    @app.exception_handler(PoolTimeout)
    def db_down(_: Request, exc: Exception):
        log.error("database error: %s", type(exc).__name__)
        return JSONResponse(body("database_unavailable", "The server is busy. Please try again."), 503)

    @app.exception_handler(Exception)
    def crash(_: Request, exc: Exception):
        return JSONResponse(body("server_error", "Something went wrong."), 500)
