"""Local secret primitives. Hardware-backed providers implement the same contract later."""

import base64
import hashlib
import json
import os
import secrets
import tempfile
from pathlib import Path
from typing import Protocol

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def new_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class MasterKeyProvider(Protocol):
    @property
    def key_version(self) -> str: ...

    def encrypt(self, plaintext: bytes, *, associated_data: bytes) -> str: ...

    def decrypt(
        self, ciphertext: str, *, associated_data: bytes, key_version: str | None = None
    ) -> bytes: ...


class SecretProvider(Protocol):
    """Returns a secret to a connector; models and tool arguments never receive it."""

    def get(self, reference: str) -> str: ...


class EnvironmentSecretProvider:
    def __init__(self, prefix: str = "HOUSEHOLD_AGENT_SECRET_") -> None:
        self.prefix = prefix

    def get(self, reference: str) -> str:
        if not reference or not reference.replace("_", "").isalnum():
            raise ValueError("invalid secret reference")
        variable = f"{self.prefix}{reference.upper()}"
        value = os.environ.get(variable)
        if value is None:
            raise KeyError(f"configured secret reference {reference!r} is unavailable")
        return value


class LocalKeyProvider:
    """AES-GCM provider backed by an environment value or mode-0600 local file."""

    def __init__(self, key: bytes, key_version: str = "local-v1") -> None:
        if len(key) != 32:
            raise ValueError("master key must be exactly 32 bytes")
        self._key = key
        self._key_version = key_version

    @property
    def key_version(self) -> str:
        return self._key_version

    @classmethod
    def from_base64(cls, value: str, *, key_version: str = "local-v1") -> "LocalKeyProvider":
        return cls(base64.urlsafe_b64decode(value.encode()), key_version=key_version)

    def to_base64(self) -> str:
        return base64.urlsafe_b64encode(self._key).decode()

    @classmethod
    def load_or_create(cls, path: Path) -> "LocalKeyProvider":
        if path.exists():
            return cls.from_base64(path.read_text(encoding="utf-8").strip())
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        key = AESGCM.generate_key(bit_length=256)
        encoded = base64.urlsafe_b64encode(key).decode()
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
        return cls(key)

    def encrypt(self, plaintext: bytes, *, associated_data: bytes) -> str:
        nonce = os.urandom(12)
        encrypted = AESGCM(self._key).encrypt(nonce, plaintext, associated_data)
        return base64.urlsafe_b64encode(nonce + encrypted).decode()

    def decrypt(
        self, ciphertext: str, *, associated_data: bytes, key_version: str | None = None
    ) -> bytes:
        if key_version is not None and key_version != self.key_version:
            raise ValueError("requested encryption key version is unavailable")
        raw = base64.urlsafe_b64decode(ciphertext.encode())
        return AESGCM(self._key).decrypt(raw[:12], raw[12:], associated_data)


class LocalKeyRingProvider:
    """Versioned local AES-GCM key ring with atomic mode-0600 persistence."""

    MAX_KEYRING_BYTES = 65_536

    def __init__(self, path: Path, active: str, providers: dict[str, LocalKeyProvider]) -> None:
        if active not in providers or not providers:
            raise ValueError("key ring has no valid active key")
        self.path = path
        self.active = active
        self.providers = providers

    @property
    def key_version(self) -> str:
        return self.active

    @classmethod
    def load_or_create(
        cls, path: Path, *, legacy_path: Path | None = None
    ) -> "LocalKeyRingProvider":
        resolved = path.expanduser().resolve()
        if resolved.exists():
            if not resolved.is_file() or resolved.stat().st_size > cls.MAX_KEYRING_BYTES:
                raise ValueError("local key ring is missing or too large")
            payload = json.loads(resolved.read_text(encoding="utf-8"))
            if not isinstance(payload, dict) or set(payload) != {"active", "keys"}:
                raise ValueError("local key ring is invalid")
            active = payload["active"]
            keys = payload["keys"]
            if not isinstance(active, str) or not isinstance(keys, dict) or len(keys) > 32:
                raise ValueError("local key ring is invalid")
            providers = {
                str(version): LocalKeyProvider.from_base64(str(value), key_version=str(version))
                for version, value in keys.items()
            }
            return cls(resolved, active, providers)

        resolved.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if legacy_path is not None and legacy_path.is_file():
            provider = LocalKeyProvider.from_base64(legacy_path.read_text(encoding="utf-8").strip())
        else:
            provider = LocalKeyProvider(AESGCM.generate_key(bit_length=256))
        ring = cls(resolved, provider.key_version, {provider.key_version: provider})
        ring._persist()
        return ring

    def encrypt(self, plaintext: bytes, *, associated_data: bytes) -> str:
        return self.providers[self.active].encrypt(plaintext, associated_data=associated_data)

    def encrypt_with_version(
        self, plaintext: bytes, *, associated_data: bytes, key_version: str
    ) -> str:
        provider = self.providers.get(key_version)
        if provider is None:
            raise ValueError("requested encryption key version is unavailable")
        return provider.encrypt(plaintext, associated_data=associated_data)

    def decrypt(
        self, ciphertext: str, *, associated_data: bytes, key_version: str | None = None
    ) -> bytes:
        version = key_version or self.active
        provider = self.providers.get(version)
        if provider is None:
            raise ValueError("requested encryption key version is unavailable")
        return provider.decrypt(ciphertext, associated_data=associated_data, key_version=version)

    def stage_rotation(self) -> str:
        indexes = [
            int(version.removeprefix("local-v"))
            for version in self.providers
            if version.startswith("local-v") and version.removeprefix("local-v").isdigit()
        ]
        version = f"local-v{max(indexes, default=0) + 1}"
        self.providers[version] = LocalKeyProvider(
            AESGCM.generate_key(bit_length=256), key_version=version
        )
        self._persist()
        return version

    def activate(self, version: str) -> None:
        if version not in self.providers:
            raise ValueError("cannot activate an unknown key version")
        self.active = version
        self._persist()

    def _persist(self) -> None:
        payload = {
            "active": self.active,
            "keys": {version: provider.to_base64() for version, provider in self.providers.items()},
        }
        descriptor, temporary_name = tempfile.mkstemp(
            dir=self.path.parent, prefix=".master-keyring-", suffix=".tmp"
        )
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, sort_keys=True, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_name, self.path)
            os.chmod(self.path, 0o600)
        finally:
            Path(temporary_name).unlink(missing_ok=True)
