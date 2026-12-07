import hashlib
import logging
from collections.abc import Mapping
from pathlib import Path
from secrets import compare_digest
from threading import BoundedSemaphore
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from peremarshrut.application.dispatch import Conflict, Dispatch, Job, Missing, Record
from peremarshrut.application.scenario import demo_shift
from peremarshrut.domain.models import RuleViolation
from peremarshrut.domain.planning import project_route

from .database import SQLStore
from .schemas import ClockInput, CreateInput, DecisionInput, IncidentInput, PlanInput

WEB = Path(__file__).resolve().parents[1] / "web"
MAX_BODY = 65_536
Role = Literal["dispatcher", "observer"]
Bearer = Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))]
logger = logging.getLogger(__name__)


def problem(
    status: int, code: str, message: str, headers: Mapping[str, str] | None = None
) -> JSONResponse:
    return JSONResponse(
        {"type": "about:blank", "title": message, "status": status, "code": code},
        status,
        headers=headers,
        media_type="application/problem+json",
    )


class Boundaries:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = str(uuid4())

        async def secured(message: Message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [
                    *message.get("headers", []),
                    (b"x-request-id", request_id.encode()),
                    (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"no-referrer"),
                    (b"x-frame-options", b"DENY"),
                    (b"cache-control", b"no-store"),
                    (
                        b"content-security-policy",
                        b"default-src 'none'; script-src 'self'; style-src 'self'; "
                        b"connect-src 'self'; img-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
                    ),
                ]
            await send(message)

        if scope["method"] != "POST":
            await self.app(scope, receive, secured)
            return
        data = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(data) + len(chunk) > MAX_BODY:
                await problem(413, "body_too_large", "Запрос превышает допустимый размер.")(
                    scope, receive, secured
                )
                return
            data.extend(chunk)
            if not message.get("more_body"):
                break

        ready = True

        async def buffered() -> Message:
            nonlocal ready
            if ready:
                ready = False
                return {"type": "http.request", "body": bytes(data), "more_body": False}
            return await receive()

        await self.app(scope, buffered, secured)


def create_app(
    store: SQLStore,
    dispatcher_token: str,
    observer_token: str,
    allowed_hosts: tuple[str, ...] = ("localhost", "127.0.0.1"),
    *,
    docs: bool = False,
) -> FastAPI:
    if any(len(token) < 32 or not token.isascii() for token in (dispatcher_token, observer_token)):
        raise ValueError("Ролевые токены должны содержать не менее 32 ASCII-символов.")
    if not allowed_hosts or "*" in allowed_hosts or dispatcher_token == observer_token:
        raise ValueError("Задайте разные токены и допустимые имена хостов.")
    dispatcher_digest = hashlib.sha256(dispatcher_token.encode()).digest()
    observer_digest = hashlib.sha256(observer_token.encode()).digest()
    app = FastAPI(
        title="Перемаршрут",
        version="1.0",
        docs_url=None,
        openapi_url="/openapi.json" if docs else None,
        redoc_url=None,
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(allowed_hosts))
    app.add_middleware(Boundaries)
    dispatch = Dispatch(store)
    replay_slots = BoundedSemaphore(1)

    def authenticated(credentials: Bearer) -> Role:
        if credentials and len(credentials.credentials) <= 256:
            supplied = hashlib.sha256(credentials.credentials.encode()).digest()
            if compare_digest(dispatcher_digest, supplied):
                return "dispatcher"
            if compare_digest(observer_digest, supplied):
                return "observer"
        raise HTTPException(
            401, "Введите действительный токен доступа.", {"WWW-Authenticate": "Bearer"}
        )

    Reader = Annotated[Role, Depends(authenticated)]

    def writer(role: Reader) -> Role:
        if role != "dispatcher":
            raise HTTPException(403, "Для действия нужны права диспетчера.")
        return role

    Writer = Annotated[Role, Depends(writer)]

    @app.exception_handler(Missing)
    async def missing(request: Request, error: Missing):
        return problem(404, "not_found", str(error))

    @app.exception_handler(Conflict)
    async def conflict(request: Request, error: Conflict):
        return problem(409, "conflict", str(error))

    @app.exception_handler(RuleViolation)
    async def invalid_rule(request: Request, error: RuleViolation):
        return problem(422, "rule_violation", str(error))

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, error: RequestValidationError):
        return problem(422, "invalid_input", "Проверьте поля и допустимые значения запроса.")

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, error: StarletteHTTPException):
        return problem(error.status_code, "http_error", str(error.detail), error.headers)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, error: Exception):
        logger.error("Request failed method=%s error_type=%s", request.method, type(error).__name__)
        return problem(500, "internal_error", "Сервис не смог обработать запрос.")

    @app.get("/health/live", include_in_schema=False)
    def live():
        return {"status": "ok"}

    @app.get("/health/ready", include_in_schema=False)
    def ready():
        try:
            store.ready()
        except Exception:
            return problem(503, "not_ready", "Хранилище недоступно.")
        return {"status": "ok"}

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(WEB / "index.html", media_type="text/html")

    @app.get("/assets/{asset}", include_in_schema=False)
    def asset(asset: Literal["dashboard.js", "dashboard.css"]):
        return FileResponse(WEB / asset)

    @app.get("/api/v1/session")
    def session(role: Reader):
        return {"role": role}

    @app.get("/api/v1/shifts")
    def shifts(role: Reader):
        return store.list_shifts()

    @app.post("/api/v1/shifts", status_code=201)
    def create(body: CreateInput, role: Writer) -> Record:
        return dispatch.create(body.domain(), role)

    @app.post("/api/v1/shifts/demo", status_code=201)
    def demo(role: Writer) -> Record:
        return dispatch.create(demo_shift(), role)

    @app.get("/api/v1/shifts/{shift_id}")
    def read(shift_id: UUID, role: Reader):
        record = store.read(shift_id)
        shift = record.shift
        active = {}
        for key, vehicle in shift.vehicles.items():
            remaining = [item for item in shift.routes.get(key, []) if item not in shift.deliveries]
            result = project_route(shift, vehicle, remaining)
            active[key] = result.stops if result else []
        return {"record": record, "active_stops": active}

    @app.get("/api/v1/shifts/{shift_id}/history")
    def history(shift_id: UUID, role: Reader):
        return store.history(shift_id)

    @app.post("/api/v1/shifts/{shift_id}/clock")
    def clock(shift_id: UUID, body: ClockInput, role: Writer) -> Record:
        return dispatch.move_clock(shift_id, body.revision, body.minute, role)

    @app.post("/api/v1/shifts/{shift_id}/incidents")
    def incident(shift_id: UUID, body: IncidentInput, role: Writer) -> Record:
        return dispatch.incident(shift_id, body.revision, body.domain(), role)

    @app.post("/api/v1/shifts/{shift_id}/plans", status_code=202)
    def queue(shift_id: UUID, body: PlanInput, role: Writer) -> Job:
        return store.enqueue(shift_id, body.revision, body.strategy, role)

    @app.get("/api/v1/shifts/{shift_id}/plans")
    def jobs(shift_id: UUID, role: Reader) -> list[Job]:
        return store.jobs(shift_id)

    @app.post("/api/v1/shifts/{shift_id}/plans/{job_id}/decision")
    def decide(shift_id: UUID, job_id: UUID, body: DecisionInput, role: Writer) -> Record:
        return dispatch.decide(shift_id, job_id, body.revision, body.accept, role)

    @app.post("/api/v1/shifts/{shift_id}/replay")
    def replay(shift_id: UUID, role: Writer):
        """Replay the recorded incidents from the original shift input."""
        if not replay_slots.acquire(blocking=False):
            raise HTTPException(
                429, "Уже выполняется другой сравнительный прогон.", {"Retry-After": "2"}
            )
        try:
            return dispatch.replay(shift_id)
        finally:
            replay_slots.release()

    return app
