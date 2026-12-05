"""Shared HTTP error-mapping and actor helpers for API routers."""

from __future__ import annotations

import json
from typing import Any, Callable

from fastapi import HTTPException, Request
from sqlalchemy.exc import IntegrityError

from application.errors import AppError

SSE_HEADERS: dict[str, str] = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def format_sse(event: str, data: Any) -> str:
    """Serialize one Server-Sent Event frame with JSON payload."""
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {encoded}\n\n"


def http_call(
    fn: Callable[..., Any],
    *args: Any,
    permission_status: int = 403,
    value_error_status: int = 409,
    integrity_detail: str | None = None,
    runtime_error_status: int | None = None,
    **kwargs: Any,
) -> Any:
    try:
        return fn(*args, **kwargs)
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except PermissionError as error:
        raise HTTPException(status_code=permission_status, detail=str(error)) from error
    except IntegrityError as error:
        if integrity_detail is None:
            raise
        raise HTTPException(status_code=409, detail=integrity_detail) from error
    except ValueError as error:
        raise HTTPException(status_code=value_error_status, detail=str(error)) from error
    except RuntimeError as error:
        if runtime_error_status is None:
            raise
        raise HTTPException(status_code=runtime_error_status, detail=str(error)) from error


def teacher_actor_id(request: Request) -> str:
    actor = getattr(request.state, "actor", None)
    if getattr(request.app.state, "auth_mode", "demo") == "protected":
        if not actor or actor.get("role") != "teacher":
            raise AppError("此操作需要教师会话", status_code=403, error_code="TEACHER_SESSION_REQUIRED")
        if not actor.get("sessionId"):
            raise AppError("教师会话身份无效", status_code=401, error_code="INVALID_ACTOR")
        return str(actor["sessionId"])
    if actor and actor.get("role") == "teacher" and actor.get("sessionId"):
        return str(actor["sessionId"])
    return "demo-teacher"
