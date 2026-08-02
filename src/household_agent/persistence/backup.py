"""Encrypted, authenticated SQLite backup and restore-to-new-location service."""

import os
import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict
from sqlalchemy.engine import make_url

from household_agent.audit.service import canonical_json
from household_agent.persistence.version import SCHEMA_REVISION
from household_agent.security.secrets import MasterKeyProvider

BACKUP_FORMAT = "household-agent-sqlite"
BACKUP_VERSION = 1
MAX_DATABASE_BYTES = 512 * 1024 * 1024
MAX_ENVELOPE_BYTES = 700 * 1024 * 1024


class BackupError(RuntimeError):
    """Safe operator-facing backup failure."""


class BackupHeader(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: str = BACKUP_FORMAT
    version: int = BACKUP_VERSION
    created_at: datetime
    schema_revision: str
    key_version: str


class BackupEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    header: BackupHeader
    ciphertext: str


class BackupResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: Path
    created_at: datetime
    schema_revision: str
    plaintext_bytes: int
    envelope_bytes: int


def sqlite_database_path(database_url: str) -> Path:
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        raise BackupError("backup requires a file-backed SQLite database")
    return Path(url.database).expanduser().resolve()


class SQLiteBackupService:
    def __init__(self, database_url: str, keys: MasterKeyProvider) -> None:
        self.database_path = sqlite_database_path(database_url)
        self.keys = keys

    def create(self, output_path: Path) -> BackupResult:
        output = output_path.expanduser().resolve()
        if output.exists():
            raise BackupError("backup destination already exists")
        if not output.parent.is_dir():
            raise BackupError("backup destination directory does not exist")
        if not self.database_path.is_file():
            raise BackupError("source database does not exist")

        snapshot = self._snapshot()
        try:
            plaintext_bytes = snapshot.stat().st_size
            if plaintext_bytes > MAX_DATABASE_BYTES:
                raise BackupError("database exceeds the configured backup size limit")
            database_bytes = snapshot.read_bytes()
            schema_revision = self._validate_database(snapshot)
            if schema_revision != SCHEMA_REVISION:
                raise BackupError("source database schema is not current")
            header = BackupHeader(
                created_at=datetime.now(UTC),
                schema_revision=schema_revision,
                key_version=self.keys.key_version,
            )
            associated_data = canonical_json(header.model_dump(mode="json")).encode()
            envelope = BackupEnvelope(
                header=header,
                ciphertext=self.keys.encrypt(database_bytes, associated_data=associated_data),
            )
            encoded = envelope.model_dump_json(indent=2).encode()
            if len(encoded) > MAX_ENVELOPE_BYTES:
                raise BackupError("encrypted backup exceeds the configured size limit")
            self._atomic_write(output, encoded)
            return BackupResult(
                path=output,
                created_at=header.created_at,
                schema_revision=schema_revision,
                plaintext_bytes=plaintext_bytes,
                envelope_bytes=len(encoded),
            )
        finally:
            snapshot.unlink(missing_ok=True)

    def restore_to_new(self, backup_path: Path, target_path: Path) -> BackupResult:
        source = backup_path.expanduser().resolve()
        target = target_path.expanduser().resolve()
        if target.exists():
            raise BackupError("restore target already exists")
        if not target.parent.is_dir():
            raise BackupError("restore target directory does not exist")
        envelope_bytes = source.stat().st_size if source.is_file() else 0
        if envelope_bytes <= 0 or envelope_bytes > MAX_ENVELOPE_BYTES:
            raise BackupError("backup file is missing, empty, or too large")
        try:
            envelope = BackupEnvelope.model_validate_json(source.read_bytes())
        except Exception as exc:
            raise BackupError("backup envelope is invalid") from exc
        header = envelope.header
        if header.format != BACKUP_FORMAT or header.version != BACKUP_VERSION:
            raise BackupError("backup format or version is unsupported")
        if header.schema_revision != SCHEMA_REVISION:
            raise BackupError("backup schema revision is unsupported")
        associated_data = canonical_json(header.model_dump(mode="json")).encode()
        try:
            plaintext = self.keys.decrypt(
                envelope.ciphertext,
                associated_data=associated_data,
                key_version=header.key_version,
            )
        except Exception as exc:
            raise BackupError("backup authentication failed") from exc
        if len(plaintext) > MAX_DATABASE_BYTES:
            raise BackupError("restored database exceeds the configured size limit")

        temporary = self._temporary_path(target.parent, ".restore-", ".db")
        try:
            self._write_private(temporary, plaintext)
            schema_revision = self._validate_database(temporary)
            if schema_revision != header.schema_revision:
                raise BackupError("backup schema metadata does not match its database")
            os.replace(temporary, target)
            os.chmod(target, 0o600)
        finally:
            temporary.unlink(missing_ok=True)
        return BackupResult(
            path=target,
            created_at=header.created_at,
            schema_revision=schema_revision,
            plaintext_bytes=len(plaintext),
            envelope_bytes=envelope_bytes,
        )

    def _snapshot(self) -> Path:
        snapshot = self._temporary_path(self.database_path.parent, ".backup-snapshot-", ".db")
        source: sqlite3.Connection | None = None
        destination: sqlite3.Connection | None = None
        try:
            source = sqlite3.connect(f"file:{self.database_path}?mode=ro", uri=True)
            destination = sqlite3.connect(snapshot)
            source.backup(destination)
            destination.commit()
            return snapshot
        except Exception:
            snapshot.unlink(missing_ok=True)
            raise
        finally:
            if destination is not None:
                destination.close()
            if source is not None:
                source.close()

    @staticmethod
    def _validate_database(path: Path) -> str:
        try:
            with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as connection:
                check = connection.execute("PRAGMA quick_check").fetchone()
                if check != ("ok",):
                    raise BackupError("SQLite integrity check failed")
                revision = connection.execute("SELECT version_num FROM alembic_version").fetchone()
        except BackupError:
            raise
        except Exception as exc:
            raise BackupError("backup does not contain a valid migrated database") from exc
        if revision is None or not isinstance(revision[0], str):
            raise BackupError("backup has no schema revision")
        return revision[0]

    @staticmethod
    def _temporary_path(directory: Path, prefix: str, suffix: str) -> Path:
        descriptor, name = tempfile.mkstemp(dir=directory, prefix=prefix, suffix=suffix)
        os.close(descriptor)
        os.chmod(name, 0o600)
        return Path(name)

    @classmethod
    def _atomic_write(cls, path: Path, content: bytes) -> None:
        temporary = cls._temporary_path(path.parent, ".backup-envelope-", ".tmp")
        try:
            cls._write_private(temporary, content)
            os.replace(temporary, path)
            os.chmod(path, 0o600)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _write_private(path: Path, content: bytes) -> None:
        descriptor = os.open(path, os.O_WRONLY | os.O_TRUNC)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
