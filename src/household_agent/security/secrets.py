"""Local secret primitives. Hardware-backed providers implement the same contract later."""

import base64
import hashlib
import os
import secrets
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

    def decrypt(self, ciphertext: str, *, associated_data: bytes) -> bytes: ...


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
    def from_base64(cls, value: str) -> "LocalKeyProvider":
        return cls(base64.urlsafe_b64decode(value.encode()))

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

    def decrypt(self, ciphertext: str, *, associated_data: bytes) -> bytes:
        raw = base64.urlsafe_b64decode(ciphertext.encode())
        return AESGCM(self._key).decrypt(raw[:12], raw[12:], associated_data)
