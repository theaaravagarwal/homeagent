"""FastAPI application and typed local API."""

import asyncio
import base64
import hashlib
import time
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from ipaddress import ip_address
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID, uuid4

import structlog
from fastapi import Depends, FastAPI, Header, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from household_agent import __version__
from household_agent.api.passkey_diagnostic import passkey_diagnostic_html
from household_agent.api.rate_limit import RateLimiter
from household_agent.api.schemas import (
    CustomHttpInstall,
    GrantCreate,
    McpCandidateImport,
    OAuthCompleteBody,
    OAuthRefreshBody,
    OAuthStartBody,
    PasskeyConfirmationFinishBody,
    PasskeyConfirmationStartBody,
    PasskeyRegistrationFinishBody,
    PasskeyRegistrationStartBody,
    SafetyRuleCreate,
    SetupBody,
    TokenIssueBody,
    ToolInvokeBody,
    UserCreate,
    UserUpdate,
    VoiceAgentRequest,
    VoiceEnrollmentBody,
    VoiceIdentifyBody,
    VoiceProfileExportBody,
    VoiceProfileImportBody,
)
from household_agent.config import Settings, get_settings
from household_agent.container import Container
from household_agent.domain.enums import (
    AuditEventType,
    IdentityAssurance,
    SafetyProfileName,
    UserRole,
)
from household_agent.domain.schemas import (
    AgentRequest,
    AgentResponse,
    CapabilityGrant,
    ProblemDetail,
    SafetyRule,
    ToolInvocation,
    VoiceProfileExportBundle,
)
from household_agent.errors import AuthenticationError, ErrorCode, HouseholdError
from household_agent.hardware.onboarding import OnboardingPlanner
from household_agent.identity.service import ActorContext
from household_agent.integrations.extensions.mcp import McpReviewGateway
from household_agent.observability.metrics import MetricsRegistry
from household_agent.persistence.database import (
    HouseholdRow,
    IntegrationRow,
    RoomRow,
    UserRow,
)
from household_agent.security.sandbox import local_sandbox_capability
from household_agent.voice.interfaces import AudioSample

logger = structlog.get_logger()
CONSOLE_DIRECTORY = Path(__file__).resolve().parent / "static"


class ConfirmationDecisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action_hash: str = Field(min_length=64, max_length=64)


class RequestBodyLimitMiddleware:
    """Buffer at most the configured request size, including chunked requests.

    Content-Length is only a hint and can be absent or dishonest. This ASGI boundary stops
    forwarding after the first over-limit chunk and replays only bounded request messages to
    FastAPI. Uvicorn may allocate an individual network chunk before this application boundary;
    reverse-proxy/server limits remain a deployment defense in depth.
    """

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        messages: deque[Message] = deque()
        total = 0
        while True:
            message = await receive()
            messages.append(message)
            if message["type"] == "http.request":
                total += len(message.get("body", b""))
                if total > self.max_bytes:
                    state = scope.get("state", {})
                    correlation_id = state.get("correlation_id", str(uuid4()))
                    response = _problem(
                        ErrorCode.VALIDATION,
                        "request body is too large",
                        correlation_id,
                        413,
                    )
                    await response(scope, receive, send)
                    return
                if not message.get("more_body", False):
                    break
            elif message["type"] == "http.disconnect":
                break

        async def replay() -> Message:
            if messages:
                return messages.popleft()
            return {"type": "http.disconnect"}

        await self.app(scope, replay, send)


def create_app(settings: Settings | None = None, *, container: Container | None = None) -> FastAPI:
    configured = settings or get_settings()
    services = container or Container(configured)
    limiter = RateLimiter(configured.rate_limit_per_minute, configured.rate_limit_max_buckets)
    metrics = MetricsRegistry()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await services.initialize()
        yield
        await services.close()

    app = FastAPI(
        title="HomeAgent",
        version=__version__,
        description="Local-first household authority and agent orchestration backend",
        lifespan=lifespan,
    )
    # This is intentionally a same-origin, dependency-free console. It has no alternate
    # execution channel: browser requests use the exact same authenticated API as every
    # other client. Browser credentials remain in JavaScript memory only.
    app.mount(
        "/assets",
        StaticFiles(directory=CONSOLE_DIRECTORY),
        name="homeagent-assets",
    )
    app.add_middleware(RequestBodyLimitMiddleware, max_bytes=configured.request_limit_bytes)
    app.state.container = services

    @app.middleware("http")
    async def boundaries(request: Request, call_next: Any) -> Any:
        requested_correlation = request.headers.get("x-correlation-id")
        try:
            correlation_id = (
                str(UUID(requested_correlation)) if requested_correlation else str(uuid4())
            )
        except ValueError:
            correlation_id = str(uuid4())
        request.state.correlation_id = correlation_id
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                declared_length = int(content_length)
            except ValueError:
                return _problem(
                    ErrorCode.VALIDATION, "content-length header is invalid", correlation_id, 400
                )
            if declared_length < 0:
                return _problem(
                    ErrorCode.VALIDATION, "content-length header is invalid", correlation_id, 400
                )
            if declared_length > configured.request_limit_bytes:
                return _problem(
                    ErrorCode.VALIDATION,
                    "request body is too large",
                    correlation_id,
                    413,
                )
        raw_key = request.headers.get(
            "authorization", request.client.host if request.client else "local"
        )
        key = hashlib.sha256(raw_key.encode()).hexdigest()
        if not limiter.check(key):
            return _problem(ErrorCode.RATE_LIMIT, "rate limit exceeded", correlation_id, 429)
        started = time.perf_counter()
        response = await call_next(request)
        duration_ms = (time.perf_counter() - started) * 1000
        route = request.scope.get("route")
        route_template = getattr(route, "path", "__unmatched__")
        metrics.record(request.method, route_template, response.status_code, duration_ms)
        response.headers["x-correlation-id"] = correlation_id
        response.headers["x-response-time-ms"] = f"{duration_ms:.2f}"
        return response

    @app.exception_handler(HouseholdError)
    async def household_error(request: Request, exc: HouseholdError) -> JSONResponse:
        return _problem(
            exc.code,
            exc.safe_message,
            request.state.correlation_id,
            exc.status_code,
            exc.details,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return _problem(
            ErrorCode.VALIDATION,
            "request validation failed",
            request.state.correlation_id,
            422,
            {"errors": exc.errors()},
        )

    @app.exception_handler(Exception)
    async def internal_error(request: Request, exc: Exception) -> JSONResponse:
        logger.error(
            "unhandled_request_error",
            error_type=type(exc).__name__,
            correlation_id=request.state.correlation_id,
        )
        return _problem(
            ErrorCode.INTERNAL,
            "internal backend error",
            request.state.correlation_id,
            500,
        )

    async def actor_dependency(
        request: Request,
        authorization: Annotated[str | None, Header()] = None,
    ) -> ActorContext:
        if authorization and authorization.lower().startswith("bearer "):
            actor = await services.identity.authenticate_token(authorization.split(" ", 1)[1])
            if not actor.has_scope("api:access"):
                raise AuthenticationError("bearer token is not valid for the API")
            return actor
        if configured.trusted_lan_root_access and request.client is not None:
            try:
                client_address = ip_address(request.client.host)
            except ValueError:
                client_address = None
            if client_address is not None and (
                client_address.is_private or client_address.is_loopback
            ):
                household_id = await services.identity.default_household_id()
                async with services.database.session() as session:
                    household = await session.get(HouseholdRow, str(household_id))
                if household is not None and household.root_user_id is not None:
                    # Deliberate opt-in appliance mode: anyone on the trusted private LAN uses the
                    # root's convenient profile. The source remains visible in every audit event.
                    return await services.identity.actor_for_user(
                        household_id,
                        UUID(household.root_user_id),
                        assurance=IdentityAssurance.TRUSTED_DEVICE,
                        source="trusted_private_lan",
                    )
        raise AuthenticationError()

    Actor = Annotated[ActorContext, Depends(actor_dependency)]

    def require_root(actor: ActorContext) -> None:
        if not actor.is_root:
            raise HouseholdError(
                ErrorCode.AUTHORIZATION, "household root access required", status_code=403
            )

    def require_feature(enabled: bool, name: str) -> None:
        if not enabled:
            raise HouseholdError(
                ErrorCode.INTEGRATION_UNAVAILABLE,
                f"{name} is disabled by configuration",
                status_code=503,
            )

    async def audit_configuration(
        actor: ActorContext,
        category: str,
        target_id: str | None = None,
        **detail: Any,
    ) -> None:
        await services.audit.append(
            actor.household_id,
            AuditEventType.CONFIG_CHANGED,
            actor_user_id=actor.user_id,
            detail={"category": category, "target_id": target_id, **detail},
        )

    @app.get("/health", tags=["diagnostics"])
    async def health() -> dict[str, Any]:
        return {"status": "ok", "version": __version__}

    @app.get("/", response_class=FileResponse, include_in_schema=False)
    async def console() -> FileResponse:
        """Serve the local HomeAgent console without a separate frontend runtime."""

        return FileResponse(
            CONSOLE_DIRECTORY / "index.html",
            media_type="text/html",
            headers={"cache-control": "no-store"},
        )

    @app.get("/ready", tags=["diagnostics"])
    async def ready() -> Any:
        try:
            async with services.database.session() as session:
                await session.execute(text("SELECT 1"))
            home = await services.home.health()
            if home.get("status") != "ready":
                return JSONResponse(
                    status_code=503,
                    content={"status": "not_ready", "database": "ready", "home": home},
                )
            return {"status": "ready", "database": "ready", "home": home}
        except Exception as exc:  # pragma: no cover - defensive readiness
            return JSONResponse(
                status_code=503,
                content={"status": "not_ready", "error": type(exc).__name__},
            )

    @app.get("/version", tags=["diagnostics"])
    async def version() -> dict[str, str]:
        return {"version": __version__}

    @app.get(
        "/diagnostics/passkeys",
        response_class=HTMLResponse,
        include_in_schema=False,
    )
    async def passkey_diagnostic() -> HTMLResponse:
        if not configured.demo_mode or not configured.passkeys_enabled:
            raise HouseholdError(
                ErrorCode.NOT_FOUND, "diagnostic page is unavailable", status_code=404
            )
        return HTMLResponse(passkey_diagnostic_html(), headers={"cache-control": "no-store"})

    @app.post("/api/v1/setup", status_code=201, tags=["household"])
    async def initial_setup(payload: SetupBody, response: Response) -> dict[str, Any]:
        household_id, root_id, token = await services.setup.create(
            payload.household_name, payload.root_name, payload.root_slug
        )
        await services.audit.append(
            household_id,
            AuditEventType.CONFIG_CHANGED,
            actor_user_id=root_id,
            detail={"category": "initial_household_setup"},
        )
        response.headers["cache-control"] = "no-store"
        return {
            "household_id": str(household_id),
            "root_user_id": str(root_id),
            "root_bearer_token": token,
            "token_notice": "This root token is shown once; store it outside conversations.",
        }

    @app.get("/api/v1/setup/status", tags=["household"])
    async def initial_setup_status() -> dict[str, bool]:
        """Expose only whether bootstrap is complete so installers/UIs can safely resume."""

        return {"initialized": await services.setup.is_initialized()}

    @app.get("/api/v1/households", tags=["household"])
    async def households(actor: Actor) -> list[dict[str, Any]]:
        async with services.database.session() as session:
            result = await session.execute(
                select(HouseholdRow).where(HouseholdRow.id == str(actor.household_id))
            )
            rows = result.scalars().all()
        return [{"id": row.id, "name": row.name, "root_user_id": row.root_user_id} for row in rows]

    @app.get("/api/v1/users", tags=["household"])
    async def users(actor: Actor) -> list[dict[str, Any]]:
        async with services.database.session() as session:
            result = await session.execute(
                select(UserRow)
                .where(UserRow.household_id == str(actor.household_id))
                .order_by(UserRow.slug)
            )
            rows = result.scalars().all()
        return [
            {
                "id": row.id,
                "slug": row.slug,
                "display_name": row.display_name,
                "role": row.role,
                "safety_profile": row.safety_profile,
                "assigned_room_id": row.assigned_room_id,
            }
            for row in rows
        ]

    @app.post("/api/v1/users", status_code=201, tags=["household"])
    async def create_user(payload: UserCreate, actor: Actor) -> dict[str, Any]:
        require_root(actor)
        if payload.role is UserRole.ROOT:
            raise HouseholdError(
                ErrorCode.CONFLICT, "a household has exactly one root user", status_code=409
            )
        if payload.assigned_room_id:
            async with services.database.session() as session:
                room = await session.get(RoomRow, str(payload.assigned_room_id))
            if room is None or room.household_id != str(actor.household_id):
                raise HouseholdError(
                    ErrorCode.VALIDATION, "assigned room is invalid", status_code=422
                )
        user_id = uuid4()
        async with services.database.session() as session:
            session.add(
                UserRow(
                    id=str(user_id),
                    household_id=str(actor.household_id),
                    slug=payload.slug,
                    display_name=payload.display_name,
                    role=payload.role.value,
                    assigned_room_id=str(payload.assigned_room_id)
                    if payload.assigned_room_id
                    else None,
                    safety_profile=payload.safety_profile.value,
                    enabled=True,
                )
            )
        await audit_configuration(actor, "user_created", str(user_id), role=payload.role.value)
        return {"id": str(user_id), **payload.model_dump(mode="json")}

    @app.patch("/api/v1/users/{user_id}", tags=["household"])
    async def update_user(user_id: UUID, payload: UserUpdate, actor: Actor) -> dict[str, Any]:
        require_root(actor)
        async with services.database.session() as session:
            row = await session.get(UserRow, str(user_id))
            if row is None or row.household_id != str(actor.household_id):
                raise HouseholdError(ErrorCode.NOT_FOUND, "user not found", status_code=404)
            if row.role == UserRole.ROOT.value and payload.role not in {None, UserRole.ROOT}:
                raise HouseholdError(
                    ErrorCode.CONFLICT,
                    "root transfer is not supported by this API",
                    status_code=409,
                )
            if payload.role is UserRole.ROOT and row.role != UserRole.ROOT.value:
                raise HouseholdError(
                    ErrorCode.CONFLICT, "a household has exactly one root user", status_code=409
                )
            values = payload.model_dump(exclude_unset=True)
            for key, value in values.items():
                if key in {"role", "safety_profile"} and value is not None:
                    value = value.value
                if key == "assigned_room_id" and value is not None:
                    room = await session.get(RoomRow, str(value))
                    if room is None or room.household_id != str(actor.household_id):
                        raise HouseholdError(
                            ErrorCode.VALIDATION, "assigned room is invalid", status_code=422
                        )
                    value = str(value)
                setattr(row, key, value)
        await audit_configuration(
            actor,
            "user_updated",
            str(user_id),
            fields=sorted(payload.model_dump(exclude_unset=True)),
        )
        return {"updated": True, "user_id": str(user_id)}

    @app.get("/api/v1/rooms", tags=["home"])
    async def rooms(actor: Actor) -> list[dict[str, Any]]:
        result = await services.orchestrator.handle_invocation(
            ToolInvocation(tool_name="home.list_rooms", arguments={}), actor
        )
        return list(result.data["rooms"])

    @app.get("/api/v1/devices", tags=["home"])
    async def devices(actor: Actor) -> list[dict[str, Any]]:
        result = await services.orchestrator.handle_invocation(
            ToolInvocation(tool_name="home.list_devices", arguments={}), actor
        )
        devices = list(result.data["devices"])
        if actor.role in {UserRole.TEEN, UserRole.CHILD, UserRole.GUEST, UserRole.SERVICE}:
            devices = [item for item in devices if not item.get("sensitive")]
        return devices

    @app.get("/api/v1/devices/{device_id}/state", tags=["home"])
    async def device_state(device_id: UUID, actor: Actor) -> dict[str, Any]:
        result = await services.orchestrator.handle_invocation(
            ToolInvocation(
                tool_name="home.get_device_state", arguments={"device_id": str(device_id)}
            ),
            actor,
        )
        return result.data

    @app.post("/api/v1/agent/requests", response_model=AgentResponse, tags=["agent"])
    async def agent_request(payload: AgentRequest, actor: Actor) -> AgentResponse:
        return await services.orchestrator.handle(payload, actor)

    @app.get("/api/v1/sessions", tags=["identity"])
    async def sessions(actor: Actor) -> list[dict[str, Any]]:
        return await services.identity.list_sessions(actor)

    @app.post("/api/v1/auth/tokens", status_code=201, tags=["identity"])
    async def issue_token(
        payload: TokenIssueBody, response: Response, actor: Actor
    ) -> dict[str, Any]:
        if actor.user_id is None or not actor.has_scope("token:manage"):
            raise HouseholdError(
                ErrorCode.AUTHORIZATION, "token-management scope required", status_code=403
            )
        target_user_id = payload.user_id or actor.user_id
        if target_user_id != actor.user_id and not actor.is_root:
            raise HouseholdError(
                ErrorCode.AUTHORIZATION,
                "only the household root may provision another user's token",
                status_code=403,
            )
        if payload.trusted_device and actor.assurance is not IdentityAssurance.TRUSTED_DEVICE:
            raise HouseholdError(
                ErrorCode.AUTHORIZATION,
                "trusted-device assurance is required to provision a trusted device",
                status_code=403,
            )
        if not actor.is_root and any(not actor.has_scope(scope) for scope in payload.scopes):
            raise HouseholdError(
                ErrorCode.AUTHORIZATION, "a token cannot gain new scopes", status_code=403
            )
        issued = await services.identity.issue_token(
            actor.household_id,
            target_user_id,
            label=payload.label,
            scopes=payload.scopes,
            ttl_seconds=payload.ttl_seconds,
            trusted_device=payload.trusted_device,
        )
        await audit_configuration(
            actor,
            "access_token_issued",
            str(issued.session_id),
            target_user_id=str(target_user_id),
            trusted_device=payload.trusted_device,
            expires_at=issued.expires_at.isoformat(),
            scopes=payload.scopes,
        )
        response.headers["cache-control"] = "no-store"
        return {
            "bearer_token": issued.token,
            "session_id": str(issued.session_id),
            "trusted_device_id": (
                str(issued.trusted_device_id) if issued.trusted_device_id else None
            ),
            "expires_at": issued.expires_at,
            "notice": "This credential is shown once; do not place it in conversations or logs.",
        }

    @app.delete("/api/v1/sessions/{session_id}", status_code=204, tags=["identity"])
    async def revoke_session(session_id: UUID, actor: Actor) -> None:
        await services.identity.revoke_session(actor, session_id)
        await audit_configuration(actor, "session_revoked", str(session_id))

    @app.get("/api/v1/auth/passkeys", tags=["identity"])
    async def passkeys(actor: Actor) -> list[dict[str, Any]]:
        require_feature(configured.passkeys_enabled, "passkeys")
        return await services.passkeys.list_credentials(actor)

    @app.post("/api/v1/auth/passkeys/registration/options", tags=["identity"])
    async def passkey_registration_options(
        body: PasskeyRegistrationStartBody, response: Response, actor: Actor
    ) -> dict[str, Any]:
        require_feature(configured.passkeys_enabled, "passkeys")
        result = await services.passkeys.start_registration(
            actor, origin=body.origin, label=body.label
        )
        response.headers["cache-control"] = "no-store"
        return result

    @app.post("/api/v1/auth/passkeys/registration/verify", status_code=201, tags=["identity"])
    async def passkey_registration_verify(
        body: PasskeyRegistrationFinishBody, response: Response, actor: Actor
    ) -> dict[str, Any]:
        require_feature(configured.passkeys_enabled, "passkeys")
        result = await services.passkeys.finish_registration(
            actor,
            ceremony_id=body.ceremony_id,
            label=body.label,
            credential=body.credential,
        )
        await audit_configuration(actor, "passkey_registered", result["id"])
        response.headers["cache-control"] = "no-store"
        return result

    @app.delete("/api/v1/auth/passkeys/{passkey_id}", status_code=204, tags=["identity"])
    async def revoke_passkey(passkey_id: UUID, actor: Actor) -> None:
        require_feature(configured.passkeys_enabled, "passkeys")
        await services.passkeys.revoke(actor, passkey_id)
        await audit_configuration(actor, "passkey_revoked", str(passkey_id))

    @app.get("/api/v1/confirmations", tags=["confirmations"])
    async def confirmations(actor: Actor) -> list[dict[str, Any]]:
        values = await services.confirmations.get_pending(actor.household_id)
        visible = [
            item
            for item in values
            if actor.is_root
            or item.requesting_user_id == actor.user_id
            or (item.requesting_user_id is None and actor.role in item.eligible_approver_roles)
        ]
        return [item.model_dump(mode="json") for item in visible]

    @app.post(
        "/api/v1/confirmations/{confirmation_id}/approve",
        response_model=AgentResponse,
        tags=["confirmations"],
    )
    async def approve(
        confirmation_id: UUID, body: ConfirmationDecisionBody, actor: Actor
    ) -> AgentResponse:
        return await services.orchestrator.approve_and_execute(
            confirmation_id, actor, body.action_hash
        )

    @app.post(
        "/api/v1/confirmations/{confirmation_id}/reject", status_code=204, tags=["confirmations"]
    )
    async def reject(confirmation_id: UUID, body: ConfirmationDecisionBody, actor: Actor) -> None:
        await services.orchestrator.reject_confirmation(confirmation_id, actor, body.action_hash)

    @app.post(
        "/api/v1/confirmations/{confirmation_id}/passkey/options",
        tags=["confirmations"],
    )
    async def passkey_confirmation_options(
        confirmation_id: UUID,
        body: PasskeyConfirmationStartBody,
        response: Response,
        actor: Actor,
    ) -> dict[str, Any]:
        require_feature(configured.passkeys_enabled, "passkeys")
        result = await services.passkeys.start_confirmation(
            actor,
            confirmation_id,
            action_hash=body.action_hash,
            origin=body.origin,
        )
        response.headers["cache-control"] = "no-store"
        return result

    @app.post(
        "/api/v1/confirmations/{confirmation_id}/passkey/verify",
        response_model=AgentResponse,
        tags=["confirmations"],
    )
    async def passkey_confirmation_verify(
        confirmation_id: UUID,
        body: PasskeyConfirmationFinishBody,
        response: Response,
        actor: Actor,
    ) -> AgentResponse:
        require_feature(configured.passkeys_enabled, "passkeys")
        elevated = await services.passkeys.finish_confirmation(
            actor,
            confirmation_id,
            ceremony_id=body.ceremony_id,
            action_hash=body.action_hash,
            credential=body.credential,
        )
        result = await services.orchestrator.approve_and_execute(
            confirmation_id, elevated, body.action_hash
        )
        response.headers["cache-control"] = "no-store"
        return result

    @app.get("/api/v1/audit", tags=["audit"])
    async def audit(actor: Actor, limit: int = 100) -> list[dict[str, Any]]:
        if actor.role not in {UserRole.ROOT, UserRole.SUPERUSER, UserRole.ADMINISTRATOR}:
            raise HouseholdError(
                ErrorCode.AUTHORIZATION, "administrator access required", status_code=403
            )
        return [
            item.model_dump(mode="json")
            for item in await services.audit.list(actor.household_id, limit)
        ]

    @app.get("/api/v1/audit/verify", tags=["audit"])
    async def verify_audit(actor: Actor) -> dict[str, Any]:
        if actor.role not in {UserRole.ROOT, UserRole.SUPERUSER, UserRole.ADMINISTRATOR}:
            raise HouseholdError(
                ErrorCode.AUTHORIZATION, "administrator access required", status_code=403
            )
        valid, count = await services.audit.verify_chain(actor.household_id)
        return {"valid": valid, "events": count}

    @app.get("/api/v1/metrics", tags=["diagnostics"])
    async def local_metrics(actor: Actor) -> dict[str, Any]:
        if actor.role not in {UserRole.ROOT, UserRole.SUPERUSER, UserRole.ADMINISTRATOR}:
            raise HouseholdError(
                ErrorCode.AUTHORIZATION, "administrator access required", status_code=403
            )
        return metrics.snapshot()

    @app.get("/api/v1/models", tags=["integrations"])
    async def model_health(actor: Actor) -> dict[str, Any]:
        return await services.model.health()

    @app.get("/api/v1/tools", tags=["integrations"])
    async def tools(actor: Actor) -> list[dict[str, Any]]:
        del actor
        return [item.model_dump(mode="json") for item in services.registry.definitions()]

    @app.post(
        "/api/v1/tools/{tool_name}/invoke",
        response_model=AgentResponse,
        tags=["integrations"],
    )
    async def invoke_tool(tool_name: str, payload: ToolInvokeBody, actor: Actor) -> AgentResponse:
        return await services.orchestrator.handle_invocation(
            ToolInvocation(tool_name=tool_name, arguments=payload.arguments),
            actor,
            idempotency_key=payload.idempotency_key,
        )

    @app.get("/api/v1/skills", tags=["integrations"])
    async def skills(actor: Actor) -> list[dict[str, Any]]:
        del actor
        return services.skills.list()

    @app.post("/api/v1/skills/http", status_code=201, tags=["integrations"])
    async def install_http(payload: CustomHttpInstall, actor: Actor) -> dict[str, Any]:
        require_feature(configured.custom_http_integrations_enabled, "custom HTTP integrations")
        integration_id = await services.extensions.install_http_for_review(
            actor, payload.skill, payload.connector
        )
        await audit_configuration(
            actor, "custom_integration_installed_for_review", str(integration_id)
        )
        return {"id": str(integration_id), "status": "needs_review"}

    @app.post("/api/v1/skills/http/{integration_id}/enable", tags=["integrations"])
    async def enable_http(integration_id: UUID, actor: Actor) -> dict[str, Any]:
        require_feature(configured.custom_http_integrations_enabled, "custom HTTP integrations")
        await services.extensions.review_and_enable(actor, integration_id)
        await audit_configuration(actor, "custom_integration_enabled", str(integration_id))
        return {"id": str(integration_id), "status": "ready"}

    @app.post("/api/v1/skills/http/{integration_id}/disable", tags=["integrations"])
    async def disable_http(integration_id: UUID, actor: Actor) -> dict[str, Any]:
        require_feature(configured.custom_http_integrations_enabled, "custom HTTP integrations")
        await services.extensions.disable(actor, integration_id)
        await audit_configuration(actor, "custom_integration_disabled", str(integration_id))
        return {"id": str(integration_id), "status": "disabled"}

    @app.delete("/api/v1/skills/http/{integration_id}", status_code=204, tags=["integrations"])
    async def uninstall_http(integration_id: UUID, actor: Actor) -> None:
        require_feature(configured.custom_http_integrations_enabled, "custom HTTP integrations")
        await services.extensions.uninstall(actor, integration_id)
        await audit_configuration(actor, "custom_integration_removed", str(integration_id))

    @app.post("/api/v1/oauth/start", status_code=201, tags=["integrations"])
    async def oauth_start(payload: OAuthStartBody, actor: Actor) -> dict[str, Any]:
        if actor.user_id is None:
            raise HouseholdError(
                ErrorCode.AUTHORIZATION,
                "a household member is required to connect an account",
                status_code=403,
            )
        started = await services.oauth.start(
            actor.household_id,
            actor.user_id,
            payload.manifest,
            payload.redirect_uri,
        )
        await audit_configuration(actor, "oauth_authorization_started", payload.manifest.id)
        return started.model_dump(mode="json")

    @app.post("/api/v1/oauth/complete", status_code=201, tags=["integrations"])
    async def oauth_complete(payload: OAuthCompleteBody, actor: Actor) -> dict[str, Any]:
        if actor.user_id is None:
            raise HouseholdError(
                ErrorCode.AUTHORIZATION,
                "a household member is required to connect an account",
                status_code=403,
            )
        credential_id = await services.oauth.complete(
            payload.manifest,
            state=payload.state,
            code=payload.code,
            expected_household_id=actor.household_id,
            expected_user_id=actor.user_id,
        )
        await audit_configuration(actor, "oauth_account_connected", str(credential_id))
        return {"credential_id": str(credential_id), "tokens_exposed": False}

    @app.get("/api/v1/oauth/credentials", tags=["integrations"])
    async def oauth_credentials(actor: Actor) -> list[dict[str, object]]:
        if actor.user_id is None:
            return []
        return await services.oauth.list_credentials(actor.household_id, actor.user_id)

    @app.post("/api/v1/oauth/credentials/{credential_id}/refresh", tags=["integrations"])
    async def oauth_refresh(
        credential_id: UUID, payload: OAuthRefreshBody, actor: Actor
    ) -> dict[str, Any]:
        if actor.user_id is None:
            raise HouseholdError(
                ErrorCode.AUTHORIZATION, "a household member is required", status_code=403
            )
        await services.oauth.refresh(
            credential_id,
            actor.household_id,
            actor.user_id,
            payload.manifest,
        )
        await audit_configuration(actor, "oauth_credential_refreshed", str(credential_id))
        return {"credential_id": str(credential_id), "status": "ready"}

    @app.delete("/api/v1/oauth/credentials/{credential_id}", status_code=204, tags=["integrations"])
    async def oauth_revoke(credential_id: UUID, actor: Actor) -> None:
        if actor.user_id is None:
            raise HouseholdError(
                ErrorCode.AUTHORIZATION, "a household member is required", status_code=403
            )
        await services.oauth.revoke(credential_id, actor.household_id, actor.user_id)
        await audit_configuration(actor, "oauth_credential_revoked", str(credential_id))

    @app.get("/api/v1/mcp/status", tags=["integrations"])
    async def mcp_status(actor: Actor) -> dict[str, Any]:
        del actor
        return {
            "metadata_import": "available",
            "execution": "disabled" if not configured.mcp_execution_enabled else "unimplemented",
            "strong_sandbox": False,
        }

    @app.post("/api/v1/mcp/candidates/import", status_code=201, tags=["integrations"])
    async def import_mcp_candidate(payload: McpCandidateImport, actor: Actor) -> dict[str, Any]:
        require_root(actor)
        if payload.server.enabled:
            raise HouseholdError(
                ErrorCode.VALIDATION,
                "MCP execution is unavailable; import a disabled review candidate",
                status_code=422,
            )
        candidate = McpReviewGateway.import_candidate(
            payload.server.id,
            payload.remote_name,
            payload.description,
            payload.input_schema,
        )
        await audit_configuration(
            actor,
            "mcp_metadata_imported_for_review",
            candidate.schema_digest,
            server_id=payload.server.id,
        )
        return {
            **candidate.model_dump(mode="json"),
            "execution_enabled": False,
            "notice": "Metadata was normalized for review; no MCP process was started.",
        }

    @app.get("/api/v1/integrations/health", tags=["integrations"])
    async def integration_health(actor: Actor) -> list[dict[str, Any]]:
        async with services.database.session() as session:
            result = await session.execute(
                select(IntegrationRow).where(IntegrationRow.household_id == str(actor.household_id))
            )
            rows = result.scalars().all()
        builtins = [
            {
                "id": row.id,
                "name": row.name,
                "kind": row.kind,
                "status": row.status,
                "enabled": row.enabled,
            }
            for row in rows
        ]
        custom = await services.extensions.health(actor.household_id)
        existing = {item["id"] for item in custom}
        return [item for item in builtins if item["id"] not in existing] + custom

    @app.get("/api/v1/safety/profiles", tags=["policy"])
    async def safety_profiles(actor: Actor) -> list[dict[str, Any]]:
        del actor
        descriptions = {
            SafetyProfileName.CONVENIENT: (
                "Trusted actions through Level 3 execute without prompts; Level 4 still "
                "needs trusted-device assurance."
            ),
            SafetyProfileName.BALANCED: (
                "Private reads are automatic; external writes and security actions require "
                "confirmation."
            ),
            SafetyProfileName.STRICT: "Private reads and higher-risk actions require confirmation.",
            SafetyProfileName.CUSTOM: "Balanced defaults plus root-authored per-tool rules.",
            SafetyProfileName.GUEST: "Role-restricted shared home controls only.",
            SafetyProfileName.SERVICE: "Explicit service grants only.",
        }
        return [
            {"name": profile.value, "description": descriptions[profile]}
            for profile in SafetyProfileName
        ]

    @app.get("/api/v1/safety/rules", tags=["policy"])
    async def safety_rules(actor: Actor) -> list[dict[str, Any]]:
        require_root(actor)
        return [
            item.model_dump(mode="json")
            for item in await services.policy.list_rules(actor.household_id)
        ]

    @app.post("/api/v1/safety/rules", status_code=201, tags=["policy"])
    async def create_safety_rule(payload: SafetyRuleCreate, actor: Actor) -> dict[str, Any]:
        require_root(actor)
        rule = SafetyRule(
            household_id=actor.household_id,
            **payload.model_dump(exclude_none=True),
        )
        await services.policy.add_rule(rule)
        await audit_configuration(actor, "safety_rule_created", str(rule.id))
        return rule.model_dump(mode="json")

    @app.post("/api/v1/permissions/grants", status_code=201, tags=["policy"])
    async def create_grant(payload: GrantCreate, actor: Actor) -> dict[str, Any]:
        require_root(actor)
        grant = CapabilityGrant(
            household_id=actor.household_id,
            **payload.model_dump(exclude_none=True),
        )
        await services.policy.add_grant(grant)
        await audit_configuration(actor, "capability_grant_created", str(grant.id))
        return grant.model_dump(mode="json")

    @app.post("/api/v1/voice/profiles/{user_id}/enroll", status_code=201, tags=["voice"])
    async def enroll_voice(
        user_id: UUID, payload: VoiceEnrollmentBody, actor: Actor
    ) -> dict[str, Any]:
        require_feature(configured.voice_profiles_enabled, "voice profiles")
        if actor.user_id != user_id and not actor.is_root:
            raise HouseholdError(
                ErrorCode.AUTHORIZATION, "users may enroll only their own voice", status_code=403
            )
        async with services.database.session() as session:
            target = await session.get(UserRow, str(user_id))
        if target is None or target.household_id != str(actor.household_id):
            raise HouseholdError(ErrorCode.NOT_FOUND, "voice user not found", status_code=404)
        if target.role == UserRole.CHILD.value and not actor.is_root:
            raise HouseholdError(
                ErrorCode.AUTHORIZATION,
                "a child voice profile requires household-root enrollment",
                status_code=403,
            )
        samples = [
            AudioSample(
                pcm_s16le=base64.b64decode(item, validate=True),
                sample_rate_hz=payload.sample_rate_hz,
                channels=payload.channels,
            )
            for item in payload.samples_base64
        ]
        profile_id = await services.voice.enroll(
            actor.household_id,
            user_id,
            samples,
            consent=payload.consent,
            threshold=payload.threshold,
        )
        await services.consent.record(
            actor.household_id,
            user_id,
            "voiceprint",
            "development-v1",
            granted=payload.consent,
            evidence={"source": "local_api"},
        )
        await audit_configuration(actor, "voice_profile_enrolled", str(profile_id))
        return {"profile_id": str(profile_id), "raw_audio_retained": False}

    @app.post("/api/v1/voice/identify", tags=["voice"])
    async def identify_voice(payload: VoiceIdentifyBody, actor: Actor) -> dict[str, Any]:
        require_feature(configured.voice_profiles_enabled, "voice profiles")
        sample = AudioSample(
            pcm_s16le=base64.b64decode(payload.sample_base64, validate=True),
            sample_rate_hz=payload.sample_rate_hz,
            channels=payload.channels,
        )
        return (await services.voice.identify(actor.household_id, sample)).model_dump(mode="json")

    @app.post(
        "/api/v1/voice/profiles/{user_id}/export",
        response_model=VoiceProfileExportBundle,
        tags=["voice"],
    )
    async def export_voice_profile(
        user_id: UUID, payload: VoiceProfileExportBody, actor: Actor
    ) -> VoiceProfileExportBundle:
        require_feature(configured.voice_profiles_enabled, "voice profiles")
        if actor.user_id != user_id and not actor.is_root:
            raise HouseholdError(
                ErrorCode.AUTHORIZATION,
                "users may export only their own voice profile",
                status_code=403,
            )
        if actor.user_id != user_id:
            await services.audit.append(
                actor.household_id,
                AuditEventType.PRIVATE_DATA_ROOT_ACCESS,
                actor_user_id=actor.user_id,
                detail={"resource_type": "voice_profile", "target_user_id": str(user_id)},
            )
        bundle = await services.voice.export_profile(
            actor.household_id,
            user_id,
            base64.b64decode(payload.export_key_base64.encode(), altchars=b"-_", validate=True),
        )
        await audit_configuration(actor, "voice_profile_exported", str(user_id))
        return bundle

    @app.post(
        "/api/v1/voice/profiles/{user_id}/import",
        status_code=201,
        tags=["voice"],
    )
    async def import_voice_profile(
        user_id: UUID, payload: VoiceProfileImportBody, actor: Actor
    ) -> dict[str, Any]:
        require_feature(configured.voice_profiles_enabled, "voice profiles")
        if actor.user_id != user_id and not actor.is_root:
            raise HouseholdError(
                ErrorCode.AUTHORIZATION,
                "users may import only their own voice profile",
                status_code=403,
            )
        async with services.database.session() as session:
            target = await session.get(UserRow, str(user_id))
        if target is None or target.household_id != str(actor.household_id):
            raise HouseholdError(ErrorCode.NOT_FOUND, "voice user not found", status_code=404)
        if target.role == UserRole.CHILD.value and not actor.is_root:
            raise HouseholdError(
                ErrorCode.AUTHORIZATION,
                "a child voice profile requires household-root enrollment",
                status_code=403,
            )
        profile_id = await services.voice.import_profile(
            actor.household_id,
            user_id,
            payload.bundle,
            base64.b64decode(payload.export_key_base64.encode(), altchars=b"-_", validate=True),
            consent=payload.consent,
        )
        await services.consent.record(
            actor.household_id,
            user_id,
            "voiceprint",
            "development-v1",
            granted=payload.consent,
            evidence={"source": "encrypted_local_import"},
        )
        await audit_configuration(actor, "voice_profile_imported", str(profile_id))
        return {"profile_id": str(profile_id), "raw_audio_retained": False}

    @app.post("/api/v1/voice/requests", response_model=AgentResponse, tags=["voice"])
    async def voice_request(payload: VoiceAgentRequest, actor: Actor) -> AgentResponse:
        require_feature(configured.voice_profiles_enabled, "voice profiles")
        if actor.role not in {UserRole.SERVICE, UserRole.ROOT} or not actor.has_scope(
            "voice:ingest"
        ):
            raise HouseholdError(
                ErrorCode.AUTHORIZATION,
                "voice request ingestion requires a satellite service token",
                status_code=403,
            )
        sample = AudioSample(
            pcm_s16le=base64.b64decode(payload.sample_base64, validate=True),
            sample_rate_hz=payload.sample_rate_hz,
            channels=payload.channels,
        )
        match = await services.voice.identify(actor.household_id, sample)
        voice_actor = await services.identity.anonymous_service_actor(actor.household_id)
        if match.user_id is not None:
            from household_agent.domain.enums import IdentityAssurance

            voice_actor = await services.identity.actor_for_user(
                actor.household_id,
                match.user_id,
                assurance=IdentityAssurance.MEDIUM,
                source="automatic_speaker_recognition",
            )
        return await services.orchestrator.handle(AgentRequest(text=payload.text), voice_actor)

    @app.delete("/api/v1/voice/profiles/{user_id}", status_code=204, tags=["voice"])
    async def delete_voice(user_id: UUID, actor: Actor) -> None:
        require_feature(configured.voice_profiles_enabled, "voice profiles")
        if actor.user_id != user_id and not actor.is_root:
            raise HouseholdError(
                ErrorCode.AUTHORIZATION, "users may delete only their own voice", status_code=403
            )
        await services.voice.delete(actor.household_id, user_id)
        await services.consent.record(
            actor.household_id,
            user_id,
            "voiceprint",
            "development-v1",
            granted=False,
            evidence={"source": "profile_deletion"},
        )
        await audit_configuration(actor, "voice_profile_deleted", str(user_id))

    @app.get("/api/v1/hardware/status", tags=["hardware"])
    async def hardware_status(actor: Actor) -> dict[str, Any]:
        del actor
        return (await services.hardware.health()).model_dump(mode="json")

    @app.get("/api/v1/hardware/onboarding", tags=["hardware"])
    async def hardware_onboarding(actor: Actor) -> list[dict[str, Any]]:
        del actor
        return [item.model_dump(mode="json") for item in OnboardingPlanner.paths()]

    @app.get("/api/v1/security/sandbox", tags=["diagnostics"])
    async def sandbox_status(actor: Actor) -> dict[str, Any]:
        require_root(actor)
        return local_sandbox_capability().model_dump(mode="json")

    @app.post("/api/v1/demo/reset", tags=["demo"])
    async def demo_reset(actor: Actor) -> dict[str, Any]:
        if not configured.demo_mode or not actor.is_root:
            raise HouseholdError(ErrorCode.AUTHORIZATION, "demo root required", status_code=403)
        tokens = await services.seeder.seed(reset=True)
        await audit_configuration(actor, "demo_reset", str(actor.household_id))
        return {"reset": True, "tokens_rotated": len(tokens)}

    @app.websocket("/api/v1/events")
    async def events(websocket: WebSocket) -> None:
        # URL query credentials leak into proxy/access logs and browser history. Accept a normal
        # Authorization header for non-browser clients or a bounded first-frame authentication
        # message for browser clients. TLS remains required outside loopback.
        if websocket.query_params.get("token") is not None:
            await websocket.close(code=4401)
            return
        authorization = websocket.headers.get("authorization")
        token: str | None = None
        accepted = False
        if authorization and authorization.lower().startswith("bearer "):
            token = authorization.split(" ", 1)[1]
        else:
            await websocket.accept()
            accepted = True
            try:
                auth_message = await asyncio.wait_for(websocket.receive_json(), timeout=5)
                if isinstance(auth_message, dict) and auth_message.get("type") == "authenticate":
                    candidate = auth_message.get("token")
                    if isinstance(candidate, str):
                        token = candidate
            except (TimeoutError, ValueError, WebSocketDisconnect):
                token = None
        if token is None:
            await websocket.close(code=4401)
            return
        try:
            actor = await services.identity.authenticate_token(token)
        except HouseholdError:
            await websocket.close(code=4401)
            return
        if not actor.has_scope("api:events"):
            await websocket.close(code=4403)
            return
        if not accepted:
            await websocket.accept()
        await websocket.send_json({"type": "authenticated", "session_id": str(actor.session_id)})
        try:
            async for event in services.events.subscribe("*"):
                try:
                    actor = await services.identity.authenticate_token(token)
                except HouseholdError:
                    await websocket.close(code=4401)
                    return
                if event.household_id == actor.household_id:
                    await websocket.send_json(
                        {
                            "id": str(event.id),
                            "type": event.type,
                            "data": event.data,
                            "created_at": event.created_at.isoformat(),
                        }
                    )
        except WebSocketDisconnect:
            return

    return app


def _problem(
    code: ErrorCode,
    message: str,
    correlation_id: str,
    status_code: int,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    problem = ProblemDetail(
        code=code.value,
        message=message,
        correlation_id=UUID(correlation_id),
        details=details or {},
    )
    return JSONResponse(status_code=status_code, content=problem.model_dump(mode="json"))
