from uuid import uuid4

import pytest
from pydantic import ValidationError

from household_agent.config import Settings
from household_agent.domain.enums import PolicyEffect, SafetyProfileName, UserRole
from household_agent.domain.schemas import (
    AgentRequest,
    CapabilityGrant,
    SafetyRule,
    User,
)


def test_strict_domain_rejects_unknown_fields_and_oversized_request() -> None:
    with pytest.raises(ValidationError):
        AgentRequest(text="ok", made_up=True)  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        AgentRequest(text="x" * 8193)


def test_user_slug_and_profile_validation() -> None:
    household_id = uuid4()
    user = User(
        household_id=household_id,
        slug="aarav",
        display_name="Aarav",
        role=UserRole.TEEN,
        safety_profile=SafetyProfileName.CONVENIENT,
    )
    assert user.household_id == household_id
    with pytest.raises(ValidationError):
        User(
            household_id=household_id,
            slug="Not Valid",
            display_name="A",
            role=UserRole.ADULT,
        )


def test_capability_grant_requires_exactly_one_subject() -> None:
    household_id = uuid4()
    with pytest.raises(ValidationError):
        CapabilityGrant(household_id=household_id, permission="home.read")
    with pytest.raises(ValidationError):
        CapabilityGrant(
            household_id=household_id,
            subject_user_id=uuid4(),
            subject_role=UserRole.GUEST,
            permission="home.read",
        )
    grant = CapabilityGrant(
        household_id=household_id,
        subject_role=UserRole.GUEST,
        permission="home.read",
    )
    assert grant.subject_role is UserRole.GUEST


def test_safety_rule_selector_validation() -> None:
    with pytest.raises(ValidationError):
        SafetyRule(
            household_id=uuid4(),
            user_id=uuid4(),
            profile=SafetyProfileName.CUSTOM,
            effect=PolicyEffect.ALLOW,
        )
    rule = SafetyRule(household_id=uuid4(), effect=PolicyEffect.DENY)
    assert rule.tool_pattern == "*"


def test_settings_bind_and_urls() -> None:
    assert Settings(_env_file=None).bind_host == "127.0.0.1"
    with pytest.raises(ValidationError):
        Settings(bind_host="0.0.0.0", _env_file=None)  # noqa: S104 - verifying rejection
    lan = Settings(bind_host="0.0.0.0", allow_lan_bind=True, _env_file=None)  # noqa: S104
    assert lan.allow_lan_bind
    trusted_lan = Settings(trusted_lan_root_access=True, _env_file=None)
    assert trusted_lan.trusted_lan_root_access
    container = Settings(
        bind_host="0.0.0.0",  # noqa: S104 - explicit container profile
        deployment_profile="container",
        _env_file=None,
    )
    assert container.bind_host == "0.0.0.0"  # noqa: S104 - explicit container profile
    with pytest.raises(ValidationError):
        Settings(ollama_url="file:///tmp/model", _env_file=None)
    with pytest.raises(ValidationError):
        Settings(ollama_url="http://192.168.1.50:11434", _env_file=None)
    lan_model = Settings(
        ollama_url="http://192.168.1.50:11434", allow_lan_models=True, _env_file=None
    )
    assert lan_model.allow_lan_models
    with pytest.raises(ValidationError):
        Settings(ollama_url="https://models.example.com", _env_file=None)
    with pytest.raises(ValidationError):
        Settings(home_gateway="home_assistant", _env_file=None)
    configured = Settings(
        home_gateway="home_assistant",
        home_assistant_url="http://localhost:8123",
        home_assistant_token="fixture-token",
        _env_file=None,
    )
    assert configured.home_gateway == "home_assistant"
    with pytest.raises(ValidationError):
        Settings(home_gateway="hue", _env_file=None)
    hue = Settings(
        home_gateway="hue",
        hue_bridge_url="http://10.0.0.2",
        hue_application_key="A" * 16,
        _env_file=None,
    )
    assert hue.home_gateway == "hue"
    with pytest.raises(ValidationError):
        Settings(
            home_gateway="hue",
            hue_bridge_url="https://hue.example.invalid",
            hue_application_key="not valid",
            _env_file=None,
        )
    speechbrain = Settings(voice_speaker_provider="speechbrain", _env_file=None)
    assert speechbrain.voice_speechbrain_model == "speechbrain/spkrec-ecapa-voxceleb"
    with pytest.raises(ValidationError):
        Settings(voice_speechbrain_model="someone/unreviewed", _env_file=None)
