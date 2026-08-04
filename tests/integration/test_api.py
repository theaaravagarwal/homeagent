import base64
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx

from household_agent.api.app import RateLimiter, create_app
from household_agent.config import Settings
from household_agent.container import Container
from household_agent.domain.enums import AuditEventType
from household_agent.models.gateway import FakeModelProvider
from household_agent.simulation.seed import DEMO_HOUSEHOLD_ID, DEMO_USERS
from tests.conftest import SeededBackend


@asynccontextmanager
async def client_for(backend: SeededBackend) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(backend.container.settings, container=backend.container)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client


def auth(backend: SeededBackend, user: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {backend.tokens[user]}"}


async def test_health_readiness_auth_and_home_api(backend: SeededBackend) -> None:
    async with client_for(backend) as client:
        console = await client.get("/")
        assert console.status_code == 200
        assert "HomeAgent" in console.text
        asset = await client.get("/assets/homeagent.js")
        assert asset.status_code == 200
        assert "localStorage" not in asset.text
        assert (await client.get("/health")).status_code == 200
        ready = await client.get("/ready")
        assert ready.status_code == 200 and ready.json()["status"] == "ready"
        assert (await client.get("/version")).json()["version"] == "0.1.0"
        assert (await client.get("/api/v1/setup/status")).json() == {"initialized": True}
        assert (await client.get("/api/v1/rooms")).status_code == 401
        rooms = await client.get("/api/v1/rooms", headers=auth(backend, "aarav"))
        devices = await client.get("/api/v1/devices", headers=auth(backend, "aarav"))
        assert len(rooms.json()) == 7
        assert len(devices.json()) >= 10
        assert not any(item["sensitive"] for item in devices.json())
        root_devices = await client.get("/api/v1/devices", headers=auth(backend, "root"))
        sensitive = next(item for item in root_devices.json() if item["sensitive"])
        guest_sensitive = await client.get(
            f"/api/v1/devices/{sensitive['id']}/state", headers=auth(backend, "guest")
        )
        assert guest_sensitive.status_code == 403
        device_id = devices.json()[0]["id"]
        assert (
            await client.get(f"/api/v1/devices/{device_id}/state", headers=auth(backend, "aarav"))
        ).status_code == 200


async def test_explicit_trusted_private_lan_mode_uses_root_policy_without_a_token(
    backend: SeededBackend,
) -> None:
    backend.container.settings.trusted_lan_root_access = True
    app = create_app(backend.container.settings, container=backend.container)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("10.0.0.42", 12345)),
            base_url="http://test",
        ) as client:
            assert (await client.get("/api/v1/devices")).status_code == 200
            response = await client.post(
                "/api/v1/agent/requests", json={"text": "What time is it?"}
            )
            assert response.status_code == 200
            assert response.json()["processed_by"] == "deterministic"
    app = create_app(backend.container.settings, container=backend.container)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("8.8.8.8", 12345)),
            base_url="http://test",
        ) as client:
            assert (await client.get("/api/v1/devices")).status_code == 401


async def test_agent_api_and_structured_errors(backend: SeededBackend) -> None:
    async with client_for(backend) as client:
        response = await client.post(
            "/api/v1/agent/requests",
            headers=auth(backend, "aarav"),
            json={"text": "Set my bedroom lights to 30 percent"},
        )
        assert response.status_code == 200
        assert response.json()["status"] == "executed"
        denied = await client.post(
            "/api/v1/agent/requests",
            headers=auth(backend, "guest"),
            json={"text": "Read Aarav's email"},
        )
        assert denied.status_code == 403
        assert denied.json()["code"] == "authorization_denial"
        invalid = await client.post(
            "/api/v1/agent/requests",
            headers=auth(backend, "aarav"),
            json={"text": ""},
        )
        assert invalid.status_code == 422
        assert invalid.json()["code"] == "validation_error"


async def test_confirmations_audit_models_and_integrations_api(
    backend: SeededBackend,
) -> None:
    async with client_for(backend) as client:
        proposed = await client.post(
            "/api/v1/agent/requests",
            headers=auth(backend, "satellite"),
            json={"text": "Unlock the front door"},
        )
        assert proposed.status_code == 200
        data = proposed.json()
        assert data["status"] == "pending_confirmation"
        pending = await client.get("/api/v1/confirmations", headers=auth(backend, "root"))
        assert any(item["id"] == data["confirmation_id"] for item in pending.json())
        approved = await client.post(
            f"/api/v1/confirmations/{data['confirmation_id']}/approve",
            headers=auth(backend, "root"),
            json={"action_hash": data["data"]["action_hash"]},
        )
        assert approved.status_code == 200 and approved.json()["status"] == "executed"
        audit = await client.get("/api/v1/audit", headers=auth(backend, "root"))
        verify = await client.get("/api/v1/audit/verify", headers=auth(backend, "root"))
        assert audit.status_code == 200 and audit.json()
        assert verify.json()["valid"] is True
        assert (
            await client.get("/api/v1/models", headers=auth(backend, "root"))
        ).status_code == 200
        assert (
            await client.get("/api/v1/integrations/health", headers=auth(backend, "root"))
        ).status_code == 200


async def test_root_user_and_policy_mutations(backend: SeededBackend) -> None:
    async with client_for(backend) as client:
        rooms = (await client.get("/api/v1/rooms", headers=auth(backend, "root"))).json()
        created = await client.post(
            "/api/v1/users",
            headers=auth(backend, "root"),
            json={
                "slug": "trusted",
                "display_name": "Trusted Adult",
                "role": "superuser",
                "assigned_room_id": rooms[0]["id"],
                "safety_profile": "convenient",
            },
        )
        assert created.status_code == 201
        user_id = created.json()["id"]
        updated = await client.patch(
            f"/api/v1/users/{user_id}",
            headers=auth(backend, "root"),
            json={"safety_profile": "strict"},
        )
        assert updated.status_code == 200
        forbidden_root = await client.post(
            "/api/v1/users",
            headers=auth(backend, "root"),
            json={"slug": "secondroot", "display_name": "No", "role": "root"},
        )
        assert forbidden_root.status_code == 409
        profiles = await client.get("/api/v1/safety/profiles", headers=auth(backend, "aarav"))
        assert {item["name"] for item in profiles.json()} >= {"convenient", "balanced", "custom"}
        rule = await client.post(
            "/api/v1/safety/rules",
            headers=auth(backend, "root"),
            json={
                "user_id": str(DEMO_USERS["aarav"]),
                "tool_pattern": "email.send",
                "effect": "allow",
                "priority": 100,
            },
        )
        assert rule.status_code == 201
        grant = await client.post(
            "/api/v1/permissions/grants",
            headers=auth(backend, "root"),
            json={"subject_role": "guest", "permission": "chores.*"},
        )
        assert grant.status_code == 201
        assert (await client.get("/api/v1/safety/rules", headers=auth(backend, "root"))).json()


async def test_voice_api_automatic_identity_and_level_four_boundary(
    backend: SeededBackend,
) -> None:
    raw = bytes([7, 0]) * 1200
    encoded = base64.b64encode(raw).decode()
    async with client_for(backend) as client:
        enrolled = await client.post(
            f"/api/v1/voice/profiles/{DEMO_USERS['aarav']}/enroll",
            headers=auth(backend, "aarav"),
            json={"samples_base64": [encoded, encoded], "sample_rate_hz": 8000, "consent": True},
        )
        assert enrolled.status_code == 201
        identified = await client.post(
            "/api/v1/voice/identify",
            headers=auth(backend, "satellite"),
            json={"sample_base64": encoded, "sample_rate_hz": 8000},
        )
        assert identified.json()["user_id"] == str(DEMO_USERS["aarav"])
        normal = await client.post(
            "/api/v1/voice/requests",
            headers=auth(backend, "satellite"),
            json={
                "sample_base64": encoded,
                "sample_rate_hz": 8000,
                "text": "Set my bedroom lights to 44 percent",
            },
        )
        assert normal.json()["status"] == "executed"
        root_raw = bytes([11, 0]) * 1200
        root_encoded = base64.b64encode(root_raw).decode()
        root_enrolled = await client.post(
            f"/api/v1/voice/profiles/{DEMO_USERS['root']}/enroll",
            headers=auth(backend, "root"),
            json={
                "samples_base64": [root_encoded, root_encoded],
                "sample_rate_hz": 8000,
                "consent": True,
            },
        )
        assert root_enrolled.status_code == 201
        security = await client.post(
            "/api/v1/voice/requests",
            headers=auth(backend, "satellite"),
            json={
                "sample_base64": root_encoded,
                "sample_rate_hz": 8000,
                "text": "Unlock the front door",
            },
        )
        assert security.json()["status"] == "pending_confirmation"


async def test_voice_profile_portability_is_private_keyed_and_audited(
    backend: SeededBackend,
) -> None:
    raw = bytes([8, 0]) * 1200
    encoded = base64.b64encode(raw).decode()
    export_key = base64.urlsafe_b64encode(os.urandom(32)).decode()
    profile_path = f"/api/v1/voice/profiles/{DEMO_USERS['aarav']}"
    async with client_for(backend) as client:
        enrolled = await client.post(
            f"{profile_path}/enroll",
            headers=auth(backend, "aarav"),
            json={"samples_base64": [encoded, encoded], "sample_rate_hz": 8000, "consent": True},
        )
        assert enrolled.status_code == 201
        denied = await client.post(
            f"{profile_path}/export",
            headers=auth(backend, "guest"),
            json={"export_key_base64": export_key},
        )
        assert denied.status_code == 403
        exported = await client.post(
            f"{profile_path}/export",
            headers=auth(backend, "root"),
            json={"export_key_base64": export_key},
        )
        assert exported.status_code == 200
        bundle = exported.json()
        assert "embedding" not in bundle
        assert (
            await client.delete(profile_path, headers=auth(backend, "aarav"))
        ).status_code == 204
        assert not await backend.container.consent.current(
            DEMO_HOUSEHOLD_ID,
            DEMO_USERS["aarav"],
            "voiceprint",
            "development-v1",
        )
        imported = await client.post(
            f"{profile_path}/import",
            headers=auth(backend, "aarav"),
            json={"export_key_base64": export_key, "bundle": bundle, "consent": True},
        )
        assert imported.status_code == 201
        assert await backend.container.consent.current(
            DEMO_HOUSEHOLD_ID,
            DEMO_USERS["aarav"],
            "voiceprint",
            "development-v1",
        )
        identified = await client.post(
            "/api/v1/voice/identify",
            headers=auth(backend, "satellite"),
            json={"sample_base64": encoded, "sample_rate_hz": 8000},
        )
        assert identified.json()["user_id"] == str(DEMO_USERS["aarav"])
    events = await backend.container.audit.list(DEMO_HOUSEHOLD_ID)
    assert any(event.event_type is AuditEventType.PRIVATE_DATA_ROOT_ACCESS for event in events)


async def test_hardware_tools_skills_and_sandbox_diagnostics(backend: SeededBackend) -> None:
    async with client_for(backend) as client:
        headers = auth(backend, "root")
        assert (await client.get("/api/v1/tools", headers=headers)).json()
        skills = (await client.get("/api/v1/skills", headers=headers)).json()
        assert {item["id"] for item in skills} >= {"home-control", "email-simulator"}
        hardware = await client.get("/api/v1/hardware/status", headers=headers)
        onboarding = await client.get("/api/v1/hardware/onboarding", headers=headers)
        sandbox = await client.get("/api/v1/security/sandbox", headers=headers)
        assert hardware.json()["status"] == "simulated"
        assert len(onboarding.json()) >= 4
        assert sandbox.json()["strong_isolation"] is False


async def test_oauth_api_lifecycle_and_privacy_safe_metrics(backend: SeededBackend) -> None:
    provider = {
        "id": "api_calendar",
        "authorization_endpoint": "https://accounts.example.test/authorize",
        "token_endpoint": "https://accounts.example.test/token",
        "client_id": "local-client",
        "scopes": ["calendar.read"],
    }
    async with client_for(backend) as client:
        started = await client.post(
            "/api/v1/oauth/start",
            headers=auth(backend, "aarav"),
            json={
                "manifest": provider,
                "redirect_uri": "http://127.0.0.1:8787/oauth/callback",
            },
        )
        assert started.status_code == 201
        completed = await client.post(
            "/api/v1/oauth/complete",
            headers=auth(backend, "aarav"),
            json={
                "manifest": provider,
                "state": started.json()["state"],
                "code": "valid-demo-code",
            },
        )
        assert completed.status_code == 201 and completed.json()["tokens_exposed"] is False
        credential_id = completed.json()["credential_id"]
        listed = await client.get("/api/v1/oauth/credentials", headers=auth(backend, "aarav"))
        assert listed.json()[0]["provider"] == "api_calendar"
        refreshed = await client.post(
            f"/api/v1/oauth/credentials/{credential_id}/refresh",
            headers=auth(backend, "aarav"),
            json={"manifest": provider},
        )
        assert refreshed.status_code == 200
        revoked = await client.delete(
            f"/api/v1/oauth/credentials/{credential_id}",
            headers=auth(backend, "aarav"),
        )
        assert revoked.status_code == 204
        metrics = await client.get("/api/v1/metrics", headers=auth(backend, "root"))
        assert metrics.status_code == 200
        encoded = metrics.text
        assert credential_id not in encoded
        assert str(DEMO_USERS["aarav"]) not in encoded
        assert any(
            item["route"] == "/api/v1/oauth/credentials/{credential_id}/refresh"
            for item in metrics.json()["http"]
        )


async def test_typed_tool_api_and_mcp_review_only_import(backend: SeededBackend) -> None:
    async with client_for(backend) as client:
        invoked = await client.post(
            "/api/v1/tools/home.list_rooms/invoke",
            headers=auth(backend, "aarav"),
            json={"arguments": {}, "idempotency_key": "rooms-request-0001"},
        )
        assert invoked.status_code == 200
        assert invoked.json()["status"] == "executed"
        assert len(invoked.json()["data"]["rooms"]) == 7

        candidate = await client.post(
            "/api/v1/mcp/candidates/import",
            headers=auth(backend, "root"),
            json={
                "server": {
                    "id": "review_server",
                    "transport": "stdio",
                    "command": "reviewed-server-binary",
                },
                "remote_name": "read_status",
                "description": "Candidate metadata only",
                "input_schema": {
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
            },
        )
        assert candidate.status_code == 201
        assert candidate.json()["status"] == "needs_review"
        assert candidate.json()["execution_enabled"] is False
        status = await client.get("/api/v1/mcp/status", headers=auth(backend, "aarav"))
        assert status.json()["execution"] == "disabled"
        denied = await client.post(
            "/api/v1/mcp/candidates/import",
            headers=auth(backend, "aarav"),
            json={
                "server": {
                    "id": "review_server_2",
                    "transport": "stdio",
                    "command": "reviewed-server-binary",
                },
                "remote_name": "read_status",
                "input_schema": {"type": "object"},
            },
        )
        assert denied.status_code == 403


async def test_request_size_rate_limit_and_bad_correlation(tmp_path) -> None:
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'limits.db'}",
        state_directory=tmp_path,
        model_provider="fake",
        test_mode=True,
        request_limit_bytes=1024,
        rate_limit_per_minute=2,
    )
    container = Container(settings, model=FakeModelProvider())
    app = create_app(settings, container=container)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            first = await client.get("/health", headers={"x-correlation-id": "not-a-uuid"})
            assert first.status_code == 200
            assert first.headers["x-correlation-id"] != "not-a-uuid"
            assert (await client.get("/health")).status_code == 200
            assert (await client.get("/health")).status_code == 429
    second_settings = settings.model_copy(
        update={
            "database_url": f"sqlite+aiosqlite:///{tmp_path / 'size.db'}",
            "rate_limit_per_minute": 10,
        }
    )
    second = Container(second_settings, model=FakeModelProvider())
    second_app = create_app(second_settings, container=second)
    async with second_app.router.lifespan_context(second_app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=second_app), base_url="http://test"
        ) as client:
            invalid_length = await client.get("/health", headers={"content-length": "invalid"})
            assert invalid_length.status_code == 400
            oversized = await client.post(
                "/api/v1/setup",
                headers={"content-length": "2000"},
                content=b"{}",
            )
            assert oversized.status_code == 413

            async def chunks() -> AsyncIterator[bytes]:
                yield b"x" * 600
                yield b"y" * 600

            chunked = await client.post(
                "/api/v1/setup", content=chunks(), headers={"content-type": "application/json"}
            )
            assert chunked.status_code == 413


def test_rate_limiter_bounds_identity_bucket_memory() -> None:
    limiter = RateLimiter(limit=2, max_buckets=2)
    assert limiter.check("first")
    assert limiter.check("second")
    assert limiter.check("third")
    assert list(limiter.requests) == ["second", "third"]
