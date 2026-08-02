import asyncio
import base64
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidTag

from household_agent.errors import ErrorCode, HouseholdError
from household_agent.models.gateway import (
    DisabledExternalProvider,
    FakeModelProvider,
    FakeStep,
    ModelRequest,
    ModelResponse,
    UnavailableModelProvider,
)
from household_agent.security.secrets import LocalKeyProvider, hash_token, new_token


def test_local_key_provider_round_trip_and_binding(tmp_path: Path) -> None:
    key = LocalKeyProvider.load_or_create(tmp_path / "key")
    encrypted = key.encrypt(b"private", associated_data=b"context-a")
    assert key.decrypt(encrypted, associated_data=b"context-a") == b"private"
    with pytest.raises(InvalidTag):
        key.decrypt(encrypted, associated_data=b"context-b")
    encoded = base64.urlsafe_b64encode(b"x" * 32).decode()
    assert LocalKeyProvider.from_base64(encoded).key_version == "local-v1"
    token = new_token()
    assert token not in hash_token(token)


@pytest.mark.parametrize("kind", ["timeout", "malformed"])
def test_fake_model_failures(kind: str) -> None:
    async def run() -> None:
        provider = FakeModelProvider([FakeStep(kind)])
        with pytest.raises(HouseholdError):
            await provider.complete(ModelRequest(trusted_instruction="x", user_text="x"))

    asyncio.run(run())


def test_fake_model_response_refusal_and_disabled_providers() -> None:
    async def run() -> None:
        scripted = FakeModelProvider([ModelResponse(message="ok"), FakeStep("refusal")])
        assert (
            await scripted.complete(ModelRequest(trusted_instruction="x", user_text="x"))
        ).message == "ok"
        assert (
            await scripted.complete(ModelRequest(trusted_instruction="x", user_text="x"))
        ).refused
        assert (await scripted.health())["status"] == "ready"
        assert await scripted.list_models() == ["deterministic-fake"]
        disabled = DisabledExternalProvider()
        assert (await disabled.health())["status"] == "disabled"
        with pytest.raises(HouseholdError) as error:
            await disabled.complete(ModelRequest(trusted_instruction="x", user_text="x"))
        assert error.value.code is ErrorCode.PRIVACY
        unavailable = UnavailableModelProvider()
        assert not await unavailable.list_models()
        with pytest.raises(HouseholdError):
            await unavailable.complete(ModelRequest(trusted_instruction="x", user_text="x"))

    asyncio.run(run())
