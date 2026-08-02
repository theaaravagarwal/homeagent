from uuid import uuid4

import pytest

from household_agent.domain.enums import PrivacyClass
from household_agent.domain.schemas import ModelEndpoint
from household_agent.policy.privacy import PrivacyRouter
from household_agent.security.redaction import Redactor


@pytest.mark.parametrize(
    "secret",
    [
        "person@example.com",
        "415-555-1212",
        "api_key=supersecretvalue",
        "alarm code 1234",
        "4111 1111 1111 1111",
        "123 Main Street",
    ],
)
def test_secret_patterns_are_redacted(secret: str) -> None:
    redacted, count = Redactor().redact_text(f"before {secret} after")
    assert count >= 1
    assert secret not in redacted


def test_structured_sensitive_fields_are_redacted() -> None:
    value, count = Redactor().redact(
        {
            "token": "abc",
            "nested": [{"password": "hidden"}],
            "street_address": "55 Example Road",
            "full_name": "Fixture Person",
            "export_key_base64": "sensitive-portability-key",
            "encrypted_payload": "sensitive-biometric-ciphertext",
            "safe": "hello",
        }
    )
    assert value == {
        "token": "[REDACTED]",
        "nested": [{"password": "[REDACTED]"}],
        "street_address": "[REDACTED]",
        "full_name": "[REDACTED]",
        "export_key_base64": "[REDACTED]",
        "encrypted_payload": "[REDACTED]",
        "safe": "hello",
    }
    assert count == 6


def endpoint(url: str, privacy: PrivacyClass, *, enabled: bool = True) -> ModelEndpoint:
    return ModelEndpoint(
        id=uuid4(),
        name="test",
        provider="test",
        base_url=url,
        model_name="test",
        privacy_capability=privacy,
        enabled=enabled,
    )


def test_privacy_router_prefers_deterministic_and_fails_closed() -> None:
    router = PrivacyRouter()
    deterministic = router.route(PrivacyClass.NO_LLM_REQUIRED, [], model_required=True)
    assert not deterministic.model_required
    never = router.route(PrivacyClass.NEVER_EXPOSE_TO_MODEL, [], model_required=True)
    assert never.fail_closed and not never.eligible_endpoint_ids
    local = endpoint("http://127.0.0.1:11434", PrivacyClass.LOCAL_ONLY)
    decision = router.route(PrivacyClass.LOCAL_ONLY, [local], model_required=True)
    assert decision.eligible_endpoint_ids == [local.id]


def test_privacy_router_lan_and_external_opt_in() -> None:
    router = PrivacyRouter()
    lan = endpoint("http://192.168.1.4:8000", PrivacyClass.LOCAL_NETWORK_ALLOWED)
    cloud = endpoint("https://models.example.com", PrivacyClass.EXTERNAL_ALLOWED)
    assert not router.route(
        PrivacyClass.LOCAL_NETWORK_ALLOWED, [lan], model_required=True
    ).eligible_endpoint_ids
    assert router.route(
        PrivacyClass.LOCAL_NETWORK_ALLOWED, [lan], model_required=True, allow_lan=True
    ).eligible_endpoint_ids == [lan.id]
    assert not router.route(
        PrivacyClass.EXTERNAL_ALLOWED, [cloud], model_required=True
    ).eligible_endpoint_ids
    assert router.route(
        PrivacyClass.EXTERNAL_ALLOWED,
        [cloud],
        model_required=True,
        cloud_enabled=True,
    ).eligible_endpoint_ids == [cloud.id]


def test_privacy_router_skips_disabled_and_wrong_location_endpoints() -> None:
    router = PrivacyRouter()
    disabled = endpoint("http://127.0.0.1:11434", PrivacyClass.LOCAL_ONLY, enabled=False)
    lan = endpoint("http://10.0.0.5:8000", PrivacyClass.LOCAL_ONLY)
    decision = router.route(PrivacyClass.LOCAL_ONLY, [disabled, lan], model_required=True)
    assert decision.fail_closed and not decision.eligible_endpoint_ids
    assert PrivacyRouter._location("http://not-an-ip.invalid") == "external"


def test_privacy_router_prefers_loopback_and_bounds_candidates() -> None:
    router = PrivacyRouter()
    loopbacks = [
        ModelEndpoint(
            id=uuid4(),
            name=f"local-{index:02d}",
            provider="test",
            base_url=f"http://127.0.0.1:{12000 + index}",
            model_name="test",
            privacy_capability=PrivacyClass.LOCAL_ONLY,
            enabled=True,
        )
        for index in range(10)
    ]
    lan = endpoint("http://10.0.0.5:8000", PrivacyClass.LOCAL_NETWORK_ALLOWED)
    decision = router.route(
        PrivacyClass.LOCAL_NETWORK_ALLOWED,
        [lan, *reversed(loopbacks)],
        model_required=True,
        allow_lan=True,
    )
    assert len(decision.eligible_endpoint_ids) == router.MAX_ELIGIBLE_ENDPOINTS
    assert decision.selected_endpoint_id == loopbacks[0].id
    assert lan.id not in decision.eligible_endpoint_ids


def test_privacy_router_rejects_endpoint_with_insufficient_external_capability() -> None:
    router = PrivacyRouter()
    incorrectly_declared = endpoint(
        "https://models.example.com", PrivacyClass.LOCAL_NETWORK_ALLOWED
    )
    decision = router.route(
        PrivacyClass.EXTERNAL_ALLOWED,
        [incorrectly_declared],
        model_required=True,
        cloud_enabled=True,
    )
    assert decision.fail_closed and decision.selected_endpoint_id is None
