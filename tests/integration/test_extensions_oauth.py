import asyncio
from uuid import uuid4

import httpx
import pytest

from household_agent.domain.enums import PrivacyClass, RiskLevel
from household_agent.domain.schemas import ToolInvocation
from household_agent.errors import ErrorCode, HouseholdError
from household_agent.integrations.extensions.http import (
    DeclarativeHttpConnector,
    HttpConnectorManifest,
    HttpOperation,
)
from household_agent.integrations.oauth.service import OAuthProviderManifest
from household_agent.persistence.database import IntegrationRow
from household_agent.security.secrets import SecretProvider, new_token
from household_agent.simulation.seed import DEMO_HOUSEHOLD_ID, DEMO_USERS
from household_agent.skills.manifest import (
    NetworkDestination,
    SkillManifest,
    SkillToolManifest,
)
from tests.conftest import SeededBackend

FIXTURE_CONNECTOR_SECRET = new_token()


class FixtureSecrets(SecretProvider):
    def get(self, reference: str) -> str:
        if reference != "weather_key":
            raise KeyError(reference)
        return FIXTURE_CONNECTOR_SECRET


def http_manifests() -> tuple[SkillManifest, HttpConnectorManifest]:
    connector = HttpConnectorManifest(
        id="weather_custom",
        base_url="http://localhost:9876",
        auth_secret_reference="weather_key",
        operations=[
            HttpOperation(
                name="forecast",
                method="GET",
                path="/forecast",
                query_fields={"city"},
            )
        ],
    )
    schema = {
        "type": "object",
        "properties": {"city": {"type": "string", "minLength": 1, "maxLength": 100}},
        "required": ["city"],
        "additionalProperties": False,
    }
    skill = SkillManifest(
        id="weather_custom",
        name="Private weather service",
        version="1.0.0",
        description="Reviewed local weather connector",
        tools=[
            SkillToolManifest(
                name="weather_custom.forecast",
                description="Read a forecast",
                input_schema=schema,
                required_permission="weather.read",
                risk_level=RiskLevel.PUBLIC_READ,
                privacy_class=PrivacyClass.NO_LLM_REQUIRED,
                read_only=True,
                operation="forecast",
                resource_tags={"untrusted_content"},
            )
        ],
        required_permissions={"weather.read"},
        required_secrets={"weather_key"},
        network_destinations=[NetworkDestination(scheme="http", host="localhost", port=9876)],
    )
    return skill, connector


async def test_declarative_http_fixed_request_and_redacted_untrusted_result() -> None:
    _, manifest = http_manifests()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url == httpx.URL("http://localhost:9876/forecast?city=Seattle")
        assert request.headers["Authorization"] == f"Bearer {FIXTURE_CONNECTOR_SECRET}"
        return httpx.Response(
            200,
            json={"forecast": "sunny", "contact": "person@example.com"},
        )

    connector = DeclarativeHttpConnector(
        manifest, FixtureSecrets(), transport=httpx.MockTransport(handler)
    )
    try:
        result = await connector.execute("forecast", {"city": "Seattle"})
        assert result["trust"] == "untrusted"
        assert result["data"]["contact"] == "[REDACTED]"
        with pytest.raises(HouseholdError):
            await connector.execute("forecast", {"city": "Seattle", "url": "http://evil"})
        with pytest.raises(HouseholdError):
            await connector.execute("unknown", {})
    finally:
        await connector.close()


async def test_declarative_http_health_is_opt_in_and_reports_safe_status() -> None:
    _, manifest = http_manifests()
    manifest = manifest.model_copy(update={"health_path": "/health"})

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url == httpx.URL("http://localhost:9876/health")
        return httpx.Response(503)

    connector = DeclarativeHttpConnector(
        manifest, FixtureSecrets(), transport=httpx.MockTransport(handler)
    )
    try:
        assert await connector.health() == {"status": "degraded", "http_status": 503}
    finally:
        await connector.close()

    class MissingSecrets(SecretProvider):
        def get(self, reference: str) -> str:
            raise KeyError(reference)

    missing_secret = DeclarativeHttpConnector(manifest, MissingSecrets())
    try:
        assert await missing_secret.health() == {"status": "missing_secret"}
    finally:
        await missing_secret.close()


async def test_extension_review_enable_and_manifest_binding(backend: SeededBackend) -> None:
    root = await backend.container.identity.demo_actor("root")
    skill, connector = http_manifests()
    integration_id = await backend.container.extensions.install_http_for_review(
        root, skill, connector
    )
    await backend.container.extensions.review_and_enable(root, integration_id)
    assert backend.container.skills.can_execute(skill.id)
    health = await backend.container.extensions.health(DEMO_HOUSEHOLD_ID)
    assert health[0]["enabled"] is True
    await backend.container.extensions.disable(root, integration_id)
    assert not backend.container.skills.can_execute(skill.id)
    with pytest.raises(HouseholdError):
        backend.container.registry.get("weather_custom.forecast")
    await backend.container.extensions.review_and_enable(root, integration_id)
    assert backend.container.skills.can_execute(skill.id)
    with pytest.raises(HouseholdError) as duplicate:
        await backend.container.extensions.install_http_for_review(root, skill, connector)
    assert duplicate.value.code is ErrorCode.CONFLICT
    await backend.container.extensions.uninstall(root, integration_id)
    assert not backend.container.skills.can_execute(skill.id)
    replacement_id = await backend.container.extensions.install_http_for_review(
        root, skill.model_copy(update={"version": "1.0.1"}), connector
    )
    assert replacement_id != integration_id
    guest = await backend.container.identity.demo_actor("guest")
    with pytest.raises(HouseholdError) as forbidden:
        await backend.container.extensions.install_http_for_review(guest, skill, connector)
    assert forbidden.value.code is ErrorCode.AUTHORIZATION


async def test_extension_diagnostics_validate_manifests_without_network_probes(
    backend: SeededBackend,
) -> None:
    root = await backend.container.identity.demo_actor("root")
    skill, connector = http_manifests()
    integration_id = await backend.container.extensions.install_http_for_review(
        root, skill, connector
    )
    await backend.container.extensions.review_and_enable(root, integration_id)

    diagnostics = await backend.container.extensions.diagnostics(DEMO_HOUSEHOLD_ID)

    assert diagnostics == [
        {
            "id": str(integration_id),
            "name": skill.name,
            "enabled": True,
            "schema_digest": skill.digest(),
            "manifest": "valid",
            "runtime": {"status": "loaded", "network_probe": "not_run"},
        }
    ]
    async with backend.container.database.session() as session:
        row = await session.get(IntegrationRow, str(integration_id))
        assert row is not None
        row.schema_digest = "0" * 64
    tampered = await backend.container.extensions.diagnostics(DEMO_HOUSEHOLD_ID)
    assert tampered[0]["manifest"] == "tampered"
    assert tampered[0]["runtime"] == {"status": "loaded", "network_probe": "not_run"}


async def test_extension_lifecycle_rejects_wrong_actor_missing_and_repeated_actions(
    backend: SeededBackend,
) -> None:
    root = await backend.container.identity.demo_actor("root")
    guest = await backend.container.identity.demo_actor("guest")
    skill, connector = http_manifests()
    integration_id = await backend.container.extensions.install_http_for_review(
        root, skill, connector
    )

    for action in (
        backend.container.extensions.review_and_enable,
        backend.container.extensions.disable,
        backend.container.extensions.uninstall,
    ):
        with pytest.raises(HouseholdError) as forbidden:
            await action(guest, integration_id)
        assert forbidden.value.code is ErrorCode.AUTHORIZATION
    with pytest.raises(HouseholdError) as missing:
        await backend.container.extensions.review_and_enable(root, uuid4())
    assert missing.value.code is ErrorCode.NOT_FOUND

    await backend.container.extensions.review_and_enable(root, integration_id)
    with pytest.raises(HouseholdError) as repeated_enable:
        await backend.container.extensions.review_and_enable(root, integration_id)
    assert repeated_enable.value.code is ErrorCode.CONFLICT
    await backend.container.extensions.disable(root, integration_id)
    with pytest.raises(HouseholdError) as repeated_disable:
        await backend.container.extensions.disable(root, integration_id)
    assert repeated_disable.value.code is ErrorCode.CONFLICT
    await backend.container.extensions.uninstall(root, integration_id)
    with pytest.raises(HouseholdError) as removed:
        await backend.container.extensions.uninstall(root, integration_id)
    assert removed.value.code is ErrorCode.NOT_FOUND


async def test_extension_review_rejects_tampered_and_conflicting_loaded_manifest(
    backend: SeededBackend,
) -> None:
    root = await backend.container.identity.demo_actor("root")
    skill, connector = http_manifests()
    integration_id = await backend.container.extensions.install_http_for_review(
        root, skill, connector
    )
    async with backend.container.database.session() as session:
        row = await session.get(IntegrationRow, str(integration_id))
        assert row is not None
        row.schema_digest = "0" * 64
    with pytest.raises(HouseholdError) as tampered:
        await backend.container.extensions.review_and_enable(root, integration_id)
    assert tampered.value.code is ErrorCode.CONFLICT

    async with backend.container.database.session() as session:
        row = await session.get(IntegrationRow, str(integration_id))
        assert row is not None
        row.schema_digest = skill.digest()
    backend.container.skills.install_for_review(skill.model_copy(update={"version": "1.0.1"}))
    with pytest.raises(HouseholdError) as conflicting_registry:
        await backend.container.extensions.review_and_enable(root, integration_id)
    assert conflicting_registry.value.code is ErrorCode.CONFLICT


async def test_extension_reload_degrades_invalid_or_conflicting_state_and_reports_fallback_health(
    backend: SeededBackend,
) -> None:
    root = await backend.container.identity.demo_actor("root")
    skill, connector = http_manifests()
    integration_id = await backend.container.extensions.install_http_for_review(
        root, skill, connector
    )
    await backend.container.extensions.review_and_enable(root, integration_id)
    await backend.container.extensions.close()
    await backend.container.extensions.load_enabled()
    assert backend.container.skills.can_execute(skill.id)
    # Existing runtime is retained rather than duplicated.
    await backend.container.extensions.load_enabled()

    await backend.container.extensions.close()
    backend.container.skills.install_for_review(skill.model_copy(update={"version": "1.0.1"}))
    await backend.container.extensions.load_enabled()
    async with backend.container.database.session() as session:
        row = await session.get(IntegrationRow, str(integration_id))
        assert row is not None and not row.enabled and row.status == "degraded"
        row.enabled = True
        row.config = {"invalid": True}
    await backend.container.extensions.load_enabled()
    diagnostics = await backend.container.extensions.diagnostics(DEMO_HOUSEHOLD_ID)
    health = await backend.container.extensions.health(DEMO_HOUSEHOLD_ID)
    assert diagnostics[0]["manifest"] == "invalid"
    assert diagnostics[0]["runtime"]["status"] == "disabled"
    assert health[0]["runtime"] == {"status": "degraded"}


@pytest.mark.parametrize(
    "skill_update,connector_update",
    [
        ({"id": "other_skill"}, {}),
        ({"built_in": True}, {}),
        ({"required_secrets": set()}, {}),
        ({"network_destinations": []}, {}),
        ({}, {"id": "other_connector"}),
    ],
)
def test_custom_http_manifest_pair_rejects_unreviewed_handler_selection(
    backend: SeededBackend,
    skill_update: dict[str, object],
    connector_update: dict[str, object],
) -> None:
    skill, connector = http_manifests()
    with pytest.raises(ValueError):
        backend.container.extensions.validate_http_manifest(
            skill.model_copy(update=skill_update), connector.model_copy(update=connector_update)
        )


async def test_reviewed_custom_skill_executes_only_through_policy_pipeline(
    backend: SeededBackend,
) -> None:
    schema = {
        "type": "object",
        "properties": {"topic": {"type": "string", "maxLength": 60}},
        "required": ["topic"],
        "additionalProperties": False,
    }
    skill = SkillManifest(
        id="family_notes",
        name="Family notes connector",
        version="1.0.0",
        description="Test executor supplied by a reviewed local integration",
        tools=[
            SkillToolManifest(
                name="family_notes.lookup",
                description="Look up a family note",
                input_schema=schema,
                required_permission="notes.read",
                risk_level=RiskLevel.PUBLIC_READ,
                privacy_class=PrivacyClass.NO_LLM_REQUIRED,
                read_only=True,
                operation="lookup",
                resource_tags={"untrusted_content"},
            )
        ],
        required_permissions={"notes.read"},
    )
    calls: list[tuple[str, dict[str, object]]] = []

    async def executor(operation: str, arguments: dict[str, object]) -> dict[str, object]:
        calls.append((operation, arguments))
        return {"note": "fixture result", "trust": "untrusted"}

    backend.container.skills.install_for_review(skill)
    backend.container.skills.enable(skill.id, executor)  # type: ignore[arg-type]
    root = await backend.container.identity.demo_actor("root")
    response = await backend.container.orchestrator.handle_invocation(
        ToolInvocation(tool_name="family_notes.lookup", arguments={"topic": "bins"}),
        root,
    )
    assert response.status.value == "executed"
    assert calls == [("lookup", {"topic": "bins"})]
    with pytest.raises(HouseholdError) as invalid:
        await backend.container.orchestrator.handle_invocation(
            ToolInvocation(
                tool_name="family_notes.lookup",
                arguments={"topic": "bins", "url": "https://attacker.invalid"},
            ),
            root,
        )
    assert invalid.value.code is ErrorCode.VALIDATION


async def test_enabled_extension_tampering_is_disabled_on_reload(backend: SeededBackend) -> None:
    root = await backend.container.identity.demo_actor("root")
    skill, connector = http_manifests()
    integration_id = await backend.container.extensions.install_http_for_review(
        root, skill, connector
    )
    await backend.container.extensions.review_and_enable(root, integration_id)
    await backend.container.extensions.close()
    async with backend.container.database.session() as session:
        row = await session.get(IntegrationRow, str(integration_id))
        assert row is not None
        changed = dict(row.config)
        changed_skill = dict(changed["skill"])
        changed_skill["description"] = "changed after review"
        changed["skill"] = changed_skill
        row.config = changed
    await backend.container.extensions.load_enabled()
    async with backend.container.database.session() as session:
        row = await session.get(IntegrationRow, str(integration_id))
    assert row is not None and not row.enabled and row.status == "degraded"
    assert not backend.container.skills.can_execute(skill.id)


async def test_custom_tool_timeout_is_enforced_outside_the_executor(
    backend: SeededBackend,
) -> None:
    tool = SkillToolManifest(
        name="slow_local.read",
        description="Deliberately slow fixture",
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        required_permission="slow.read",
        risk_level=RiskLevel.PUBLIC_READ,
        privacy_class=PrivacyClass.NO_LLM_REQUIRED,
        read_only=True,
        operation="read",
        timeout_seconds=0.01,
        max_retries=0,
        resource_tags={"untrusted_content"},
    )
    skill = SkillManifest(
        id="slow_local",
        name="Slow local fixture",
        version="1.0.0",
        description="Timeout contract fixture",
        tools=[tool],
        required_permissions={"slow.read"},
    )

    async def slow_executor(operation: str, arguments: dict[str, object]) -> dict[str, object]:
        del operation, arguments
        await asyncio.sleep(0.1)
        return {"unexpected": True}

    backend.container.skills.install_for_review(skill)
    backend.container.skills.enable(skill.id, slow_executor)  # type: ignore[arg-type]
    root = await backend.container.identity.demo_actor("root")
    with pytest.raises(HouseholdError) as timed_out:
        await backend.container.orchestrator.handle_invocation(
            ToolInvocation(tool_name="slow_local.read", arguments={}), root
        )
    assert timed_out.value.code is ErrorCode.TIMEOUT


async def test_oauth_pkce_state_encrypted_token_and_replay(backend: SeededBackend) -> None:
    manifest = OAuthProviderManifest(
        id="demo_calendar",
        authorization_endpoint="https://accounts.example.test/authorize",
        token_endpoint="https://accounts.example.test/token",
        client_id="local-client",
        scopes=("calendar.read",),
    )
    started = await backend.container.oauth.start(
        DEMO_HOUSEHOLD_ID,
        DEMO_USERS["aarav"],
        manifest,
        "http://127.0.0.1:8787/oauth/callback",
    )
    assert "code_challenge_method=S256" in started.authorization_url
    credential_id = await backend.container.oauth.complete(
        manifest, state=started.state, code="valid-demo-code"
    )
    token_set = await backend.container.oauth.load_for_connector(credential_id, "demo_calendar")
    assert token_set.granted_scopes == ("calendar.read",)
    listed = await backend.container.oauth.list_credentials(DEMO_HOUSEHOLD_ID, DEMO_USERS["aarav"])
    assert listed[0]["provider"] == "demo_calendar"
    await backend.container.oauth.refresh(
        credential_id,
        DEMO_HOUSEHOLD_ID,
        DEMO_USERS["aarav"],
        manifest,
    )
    refreshed = await backend.container.oauth.load_for_connector(credential_id, "demo_calendar")
    assert refreshed.access_token != token_set.access_token
    with pytest.raises(HouseholdError) as replay:
        await backend.container.oauth.complete(
            manifest, state=started.state, code="valid-demo-code"
        )
    assert replay.value.code is ErrorCode.AUTHENTICATION
    with pytest.raises(HouseholdError):
        await backend.container.oauth.complete(
            manifest, state="invalid-state", code="valid-demo-code"
        )
    swapped = await backend.container.oauth.start(
        DEMO_HOUSEHOLD_ID,
        DEMO_USERS["aarav"],
        manifest,
        "http://127.0.0.1:8787/oauth/callback",
    )
    changed_manifest = manifest.model_copy(update={"scopes": ("calendar.write",)})
    with pytest.raises(HouseholdError) as manifest_swap:
        await backend.container.oauth.complete(
            changed_manifest, state=swapped.state, code="valid-demo-code"
        )
    assert manifest_swap.value.code is ErrorCode.AUTHENTICATION
    await backend.container.oauth.revoke(credential_id, DEMO_HOUSEHOLD_ID, DEMO_USERS["aarav"])
    with pytest.raises(HouseholdError):
        await backend.container.oauth.load_for_connector(credential_id, "demo_calendar")


def test_http_and_oauth_manifests_reject_untrusted_origins() -> None:
    with pytest.raises(ValueError):
        HttpConnectorManifest(
            id="bad_http",
            base_url="http://example.com",
            operations=[HttpOperation(name="read", method="GET", path="/x")],
        )
    with pytest.raises(ValueError):
        HttpOperation(name="read", method="GET", path="/../secrets")
    with pytest.raises(ValueError):
        HttpOperation(name="read", method="GET", path="/%2e%2e/secrets")
    with pytest.raises(ValueError):
        HttpConnectorManifest(
            id="bad_base_path",
            base_url="https://example.com/api",
            operations=[HttpOperation(name="read", method="GET", path="/x")],
        )
    with pytest.raises(ValueError):
        HttpConnectorManifest(
            id="bad_health_path",
            base_url="https://example.com",
            health_path="/%2e%2e/status",
            operations=[HttpOperation(name="read", method="GET", path="/x")],
        )
    with pytest.raises(ValueError):
        OAuthProviderManifest(
            id="bad_oauth",
            authorization_endpoint="http://example.com/authorize",
            token_endpoint="http://example.com/token",
            client_id="x",
            scopes=("read",),
        )
