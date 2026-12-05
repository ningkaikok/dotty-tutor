"""FastAPI application factory and cross-cutting HTTP middleware."""

from __future__ import annotations

import os
import re
import time
import tomllib
import uuid
from collections import deque
from pathlib import Path
from secrets import compare_digest

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse

from application.errors import AppError, problem_details
from observability import log_event, request_id_var
from public_protection import PublicProtection

# 管理员调试环形缓冲：最近 50 条失败请求的脱敏摘要；进程内存态，重启即清。
_DEBUG_ERROR_RING: deque[dict[str, str | float]] = deque(maxlen=50)


def _csv_env(name: str, default: str) -> list[str]:
    value = os.getenv(name, default)
    return [item.strip() for item in value.split(",") if item.strip()]


def create_app() -> FastAPI:
    auth_mode = os.getenv("AUTH_MODE", "demo").strip().lower()
    if auth_mode not in {"demo", "protected"}:
        raise RuntimeError("AUTH_MODE 只支持 demo 或 protected")
    if auth_mode == "protected":
        bootstrap_secret = os.getenv("TEACHER_BOOTSTRAP_SECRET", "")
        if len(bootstrap_secret) < 32:
            raise RuntimeError("protected 模式需要至少 32 字符的 TEACHER_BOOTSTRAP_SECRET")
        if os.getenv("AUTH_COOKIE_SECURE", "") != "1":
            raise RuntimeError("protected 模式必须设置 AUTH_COOKIE_SECURE=1 并通过 HTTPS 访问")
    # 源码运行和 Docker 都保留 pyproject.toml；发布时只维护包版本，避免 API 描述漂移。
    with Path(__file__).with_name("pyproject.toml").open("rb") as project_file:
        project_version = tomllib.load(project_file)["project"]["version"]
    app = FastAPI(title="Dotty Tutor", version=project_version)
    app.state.auth_mode = auth_mode
    public_protection = PublicProtection.from_env()

    def current_request_id(request: Request) -> str:
        """Prefer the middleware context, with a safe fallback for direct handlers."""
        return request_id_var.get() or request.headers.get("X-Request-ID", "")

    def response(
        request: Request,
        *,
        status_code: int,
        payload: dict,
        headers: dict[str, str] | None = None,
    ) -> JSONResponse:
        response_headers = {"X-Request-ID": current_request_id(request)}
        response_headers.update(headers or {})
        return JSONResponse(status_code=status_code, content=payload, headers=response_headers)

    @app.exception_handler(AppError)
    async def app_error_handler(request: Request, error: AppError) -> JSONResponse:
        return response(
            request,
            status_code=error.status_code,
            payload=error.to_problem(current_request_id(request)),
            headers=error.headers,
        )

    @app.exception_handler(HTTPException)
    async def http_error_handler(request: Request, error: HTTPException) -> JSONResponse:
        detail = error.detail
        if isinstance(detail, str):
            message = detail
            details = None
        elif detail is None:
            message = "请求失败"
            details = None
        else:
            message = "请求失败"
            details = detail
        retryable = error.status_code in {408, 425, 429, 502, 503, 504}
        return response(
            request,
            status_code=error.status_code,
            payload=problem_details(
                request_id=current_request_id(request),
                error_code="HTTP_ERROR",
                message=message,
                retryable=retryable,
                details=details,
            ),
            headers=dict(error.headers or {}),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, error: RequestValidationError) -> JSONResponse:
        # ``input`` and ``ctx`` may contain full student/document content or an
        # unserialisable exception; location and message are sufficient to fix a request.
        details = [
            {
                "loc": list(item.get("loc", ())),
                "message": str(item.get("msg", "参数无效")),
                "type": str(item.get("type", "value_error")),
            }
            for item in error.errors()
        ]
        return response(
            request,
            status_code=422,
            payload=problem_details(
                request_id=current_request_id(request),
                error_code="VALIDATION_ERROR",
                message="请求参数校验失败",
                details=details,
            ),
        )

    @app.get("/api/debug/errors")
    def debug_errors(
        request: Request,
        request_id: str = "",
    ) -> JSONResponse:
        """管理员调试入口（P1 收尾）：按 request_id 查最近失败请求的内部摘要。

        三重门控：环境未配置 token 时端点返回 404（对外等于不存在）；
        token 不匹配返回 403；匹配才返回环形缓冲中的脱敏摘要。
        正常 Problem JSON 响应仍然不含任何内部信息，两者互补。
        """
        # token 只从 X-Debug-Token 读取。此前签名上还有一个 x_debug_token 查询
        # 参数，但函数体从不读它——按签名传查询参数的人只会拿到 403 并误判成
        # token 配错，因此删掉而不是补上支持：凭据不该出现在 URL 里（会进访问
        # 日志、浏览器历史和 Referer）。docstring 会进公开 OpenAPI 描述，
        # 所以这段说明留在注释里。
        expected = os.getenv("DOTTY_DEBUG_TOKEN", "").strip()
        if not expected:
            raise HTTPException(status_code=404, detail="Not Found")
        if not compare_digest(request.headers.get("X-Debug-Token") or "", expected):
            raise HTTPException(status_code=403, detail="Forbidden")
        items = list(_DEBUG_ERROR_RING)
        if request_id:
            items = [item for item in items if item["requestId"] == request_id]
        return JSONResponse({"items": items})

    @app.exception_handler(Exception)
    async def unhandled_error_handler(request: Request, error: Exception) -> JSONResponse:
        # Middleware records the exception with request metadata. Keep the HTTP
        # response deliberately generic so provider errors and paths do not leak.
        log_event(
            "http.exception.unhandled",
            level=40,
            method=request.method,
            path=request.url.path,
            error_type=type(error).__name__,
            exc_info=True,
        )
        return response(
            request,
            status_code=500,
            payload=problem_details(
                request_id=current_request_id(request),
                error_code="INTERNAL_ERROR",
                message="服务器内部错误",
                retryable=False,
            ),
        )

    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_csv_env(
            "CORS_ORIGINS",
            "http://localhost:59174,http://127.0.0.1:59174",
        ),
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization", "X-Request-ID", "Idempotency-Key", "X-Learner-ID", "X-Voice-Session-Token"],
    )
    trusted_hosts = _csv_env("TRUSTED_HOSTS", "")
    if trusted_hosts:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=trusted_hosts)

    # 仅用于观测与测试：真实限制仍由下面三个中间件执行。
    app.state.public_protection = public_protection

    async def enforce_model_concurrency(request: Request, call_next):
        """只给确实要跑模型的请求占并发槽。

        该中间件是最内层（见 ``create_app`` 末尾的注册顺序），因此认证与角色
        拒绝会先生效：匿名请求永远不会占用模型并发槽。资源所有者校验仍在各路由
        内部执行，这里只保证“没通过会话/角色检查的请求不占槽”。
        """
        if not (public_protection.enabled and public_protection.is_expensive_request(request)):
            return await call_next(request)
        if not await public_protection.acquire_model_slot():
            return response(
                request,
                status_code=429,
                payload=problem_details(
                    request_id=current_request_id(request),
                    error_code="MODEL_CONCURRENCY_LIMITED",
                    message="当前模型请求较多，请稍后再试",
                    retryable=True,
                ),
                headers={"Retry-After": "5"},
            )
        try:
            return await call_next(request)
        finally:
            public_protection.release_model_slot()

    async def add_security_headers(request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        http_response = None

        def reject(
            status_code: int,
            payload: dict[str, object],
            headers: dict[str, str] | None = None,
        ) -> JSONResponse:
            nonlocal http_response
            http_response = response(
                request,
                status_code=status_code,
                payload=payload,
                headers=headers,
            )
            return http_response

        try:
            decision = public_protection.check(request)
            if not decision.allowed:
                if decision.reason == "request_too_large":
                    return reject(
                        status_code=413,
                        payload=problem_details(
                            request_id=request_id,
                            error_code="REQUEST_TOO_LARGE",
                            message="请求体超过公网 Demo 的大小限制",
                            retryable=False,
                        ),
                        headers={"X-RateLimit-Limit": str(decision.limit)},
                    )
                if decision.reason == "invalid_content_length":
                    return reject(
                        status_code=400,
                        payload=problem_details(
                            request_id=request_id,
                            error_code="INVALID_CONTENT_LENGTH",
                            message="请求体长度无效",
                            retryable=False,
                        ),
                    )
                return reject(
                    status_code=429,
                    payload=problem_details(
                        request_id=request_id,
                        error_code="PUBLIC_RATE_LIMITED",
                        message="公网 Demo 请求过于频繁，请稍后再试",
                        retryable=True,
                    ),
                    headers={
                        "Retry-After": str(decision.retry_after),
                        "X-RateLimit-Limit": str(decision.limit),
                    },
                )
            http_response = await call_next(request)
            return http_response
        except Exception as error:
            # 管理员调试环形缓冲：只存脱敏摘要（类型 + 截断消息），完整堆栈仍只进日志。
            _DEBUG_ERROR_RING.append({
                "requestId": request_id,
                "method": request.method,
                "path": request.url.path,
                "errorType": type(error).__name__,
                "error": str(error)[:300],
                "at": time.time(),
            })
            log_event(
                "http.request.failed",
                level=40,
                method=request.method,
                path=request.url.path,
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
                error_type=type(error).__name__,
                exc_info=True,
            )
            raise
        finally:
            if http_response is not None:
                http_response.headers["X-Request-ID"] = request_id
                http_response.headers.setdefault("X-Content-Type-Options", "nosniff")
                http_response.headers.setdefault("X-Frame-Options", "DENY")
                http_response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
                http_response.headers.setdefault("Permissions-Policy", "camera=(self), microphone=(self)")
                status_code = http_response.status_code
                log_event(
                    "http.request",
                    level=30 if status_code >= 400 else 20,
                    method=request.method,
                    path=request.url.path,
                    status_code=status_code,
                    duration_ms=round((time.perf_counter() - started) * 1000, 1),
                )
            request_id_var.reset(token)

    async def authenticate_protected_requests(request: Request, call_next):
        if auth_mode != "protected" or not request.url.path.startswith("/api/"):
            return await call_next(request)
        path = request.url.path
        method = request.method.upper()
        if path in {"/api/health", "/api/auth/config"}:
            return await call_next(request)
        if method == "OPTIONS":
            return await call_next(request)

        # SameSite=Strict prevents ambient cross-site cookies. This origin check
        # adds an explicit CSRF boundary for browser writes behind a TLS proxy.
        if method in {"POST", "PUT", "PATCH", "DELETE"}:
            origin = request.headers.get("origin")
            if origin and origin not in _csv_env("CORS_ORIGINS", ""):
                return JSONResponse(status_code=403, content={"detail": "请求来源不受信任"})

        if path == "/api/auth/sessions" and method == "POST":
            return await call_next(request)

        session_store = getattr(request.app.state, "auth_session_store", None)
        if session_store is None:
            return JSONResponse(status_code=503, content={"detail": "身份服务不可用"})
        from routers.auth_routes import COOKIE_NAME

        actor = session_store.resolve(request.cookies.get(COOKIE_NAME))
        if actor is None:
            return JSONResponse(status_code=401, content={"detail": "请先登录"})
        request.state.actor = actor

        # Learners may follow only their own image-import work. The generic job
        # API also carries textbook paths, model traces and source content, so
        # it stays teacher-only unless the durable job proves this narrow scope.
        job_match = re.fullmatch(r"/api/jobs/([^/]+)(?:/(cancel|retry|events))?", path)
        if job_match and actor["role"] == "student":
            if not (
                (method == "GET" and job_match.group(2) in {None, "events"})
                or (method == "POST" and job_match.group(2) in {"cancel", "retry"})
            ):
                return JSONResponse(status_code=403, content={"detail": "此操作需要教师会话"})
            job_store = getattr(request.app.state, "background_job_store", None)
            job = job_store.get_job(job_match.group(1)) if job_store is not None else None
            payload = job.get("payload") if isinstance(job, dict) else None
            if not isinstance(job, dict) or not isinstance(payload, dict):
                return JSONResponse(status_code=404, content={"detail": "后台任务不存在"})
            if (
                job.get("jobType") != "mistake.image.import"
                or payload.get("learnerId") != actor.get("learnerId")
            ):
                return JSONResponse(status_code=404, content={"detail": "后台任务不存在"})
            request.state.student_mistake_job = True

        # Unknown API paths default to teacher-only so a newly added endpoint cannot
        # silently become part of the student surface before its data scope is audited.
        teacher_only = True
        teacher_only_prefixes = (
            "/api/debug", "/api/tts", "/api/system",
            "/api/runtime", "/api/models", "/api/tutor-models", "/api/review-models",
            "/api/ocr", "/api/metrics", "/api/reports", "/api/classes",
            "/api/learners", "/api/uploads", "/api/jobs", "/api/textbook",
            "/api/library", "/api/runs", "/api/tutor-search/rebuild",
            "/api/tutor-model-evaluations", "/api/question",
        )
        if path.startswith(teacher_only_prefixes):
            teacher_only = True
        student_only = path.startswith((
            "/api/mistakes", "/api/tutor/", "/api/learning", "/api/reviews", "/api/progress",
            "/api/variations", "/api/help",
        ))
        if path == "/api/funnel":
            student_only = True
        if getattr(request.state, "student_mistake_job", False):
            student_only = True
        if path == "/api/tts" and method == "POST":
            # This exact bounded-text synthesis operation is part of student tutoring;
            # provider diagnostics and every other TTS path remain teacher-only.
            student_only = True
        if path == "/api/voice/status" and method == "GET":
            # Capability availability has no learner data and is safe for either role.
            teacher_only = False
            student_only = False
        elif path == "/api/voice" or path.startswith("/api/voice/"):
            # Voice sessions and their private transcripts are student scoped.
            teacher_only = False
            student_only = True
            learner_header = request.headers.get("X-Learner-ID")
            if not learner_header or learner_header != actor.get("learnerId"):
                return JSONResponse(status_code=403, content={"detail": "请求身份与当前学生会话不匹配"})
        if student_only:
            teacher_only = False
        if path == "/api/assignments":
            teacher_only = method != "GET"
            student_only = method == "GET"
        if path.startswith("/api/lessons"):
            teacher_only = True
        chapter_student_match = re.fullmatch(r"/api/chapters/[^/]+/(?:published|attempts(?:/[^/]+)?)", path)
        if chapter_student_match and path.endswith("/published") and method == "GET":
            # Published projections contain only learner-safe blocks and question prompts.
            teacher_only = False
            student_only = False
        elif chapter_student_match and "/attempts" in path and method in {"GET", "POST"}:
            teacher_only = False
            student_only = True
        chapter_media_match = re.fullmatch(
            r"/api/chapters/[^/]+/media/published(?:/[^/]+/(?:asset|captions))?",
            path,
        )
        if chapter_media_match and method == "GET":
            teacher_only = False
            student_only = False
        if path.startswith("/api/chapters/") and not chapter_student_match and not chapter_media_match:
            teacher_only = True
            student_only = False
        courseware_match = re.fullmatch(
            r"/api/courseware/([^/]+)/(published|presentation|assets/[^/]+|attempts)",
            path,
        )
        if courseware_match:
            action = courseware_match.group(2)
            if action == "published" and method == "GET":
                teacher_only = False
                student_only = False
            elif action == "attempts" and method == "POST":
                teacher_only = False
                student_only = True
            elif action.startswith("assets/") and method == "GET" and request.query_params.get("publicationId"):
                # Publication-bound asset access is validated again by the service
                # against immutable scope and source references.
                teacher_only = False
                student_only = False
        if (path == "/api/courseware-units" and method == "GET") or (
            re.fullmatch(r"/api/courseware/[^/]+/unit", path) and method == "GET"
        ) or (re.fullmatch(r"/api/courseware/[^/]+/progress", path) and method == "PUT"):
            # Reading markers and activity summaries are resolved from the authenticated
            # learner at the router, never from an arbitrary directory URL.
            teacher_only = False
            student_only = True
        if (
            re.fullmatch(r"/api/courseware/[^/]+/source-search(?:/evidence/[^/]+/preview)?", path) and method == "GET"
        ) or (re.fullmatch(r"/api/courseware/[^/]+/source-search/explain", path) and method == "POST"):
            # Evidence services re-check the requested public frozen publication;
            # these exact actions accept either role after the session gate above.
            teacher_only = False
            student_only = False
        if re.fullmatch(r"/api/courseware/[^/]+/voice-sessions", path) and method == "POST":
            # Courseware voice uses the same learner-bound capability protocol as
            # chapter voice; a page publication is not a teacher preview session.
            teacher_only = False
            student_only = True
            if request.headers.get("X-Learner-ID") != actor.get("learnerId"):
                return JSONResponse(status_code=403, content={"detail": "请求身份与当前学生会话不匹配"})
        courseware_media_match = re.fullmatch(
            r"/api/courseware/[^/]+/media/published(?:/[^/]+/(?:asset|captions(?:/download)?))?",
            path,
        )
        if courseware_media_match and method == "GET":
            # These handlers additionally verify the immutable courseware/media
            # association; authoring and render endpoints remain teacher-only.
            teacher_only = False
            student_only = False
        if path.startswith("/api/publications"):
            teacher_only = method != "GET"
        if path.startswith("/api/publications/source/"):
            teacher_only = True
        if path.startswith("/api/auth/invites") or path.startswith("/api/auth/sessions/"):
            teacher_only = True
        if path == "/api/auth/sessions":
            teacher_only = False
        if teacher_only and actor["role"] != "teacher":
            return JSONResponse(status_code=403, content={"detail": "此操作需要教师会话"})
        if student_only and actor["role"] == "teacher":
            return JSONResponse(status_code=403, content={"detail": "此操作需要学生会话"})
        return await call_next(request)

    # Starlette 把后注册的中间件包在更外层。这里显式按“由内到外”注册：
    # 1. 模型并发槽最内层——认证与角色拒绝（以及只读请求）不占槽；
    # 2. 认证与角色校验（资源所有者校验仍留在各路由）；
    # 3. 请求限流、体积检查、request id 与安全头最外层。
    # 这样 401/403 同样是经保护的响应：有 request id 与安全头，也计入请求限流。
    app.middleware("http")(enforce_model_concurrency)
    app.middleware("http")(authenticate_protected_requests)
    app.middleware("http")(add_security_headers)

    return app
