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
from household_agent.security.secrets import (
    LocalKeyProvider,
    LocalKeyRingProvider,
    hash_token,
    new_token,
)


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


def test_versioned_local_key_ring_import_rotation_and_reload(tmp_path: Path) -> None:
    legacy = tmp_path / "master.key"
    legacy.write_text(LocalKeyProvider(b"a" * 32).to_base64(), encoding="utf-8")
    keyring_path = tmp_path / "master-keyring.json"
    ring = LocalKeyRingProvider.load_or_create(keyring_path, legacy_path=legacy)
    old = ring.encrypt(b"old secret", associated_data=b"old")
    staged = ring.stage_rotation()
    new = ring.encrypt_with_version(b"new secret", associated_data=b"new", key_version=staged)
    ring.activate(staged)
    reloaded = LocalKeyRingProvider.load_or_create(keyring_path)
    assert reloaded.key_version == staged
    assert reloaded.decrypt(old, associated_data=b"old", key_version="local-v1") == b"old secret"
    assert reloaded.decrypt(new, associated_data=b"new", key_version=staged) == b"new secret"
    assert keyring_path.stat().st_mode & 0o777 == 0o600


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
