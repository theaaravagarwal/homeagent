import asyncio
import json
import stat
from pathlib import Path

import pytest
from sqlalchemy import func, select

from household_agent.audit.service import AuditService
from household_agent.persistence.backup import BackupError, SQLiteBackupService
from household_agent.persistence.database import Database, EmailRow, HouseholdRow
from household_agent.persistence.version import SCHEMA_REVISION
from household_agent.security.redaction import Redactor
from household_agent.security.secrets import LocalKeyProvider
from household_agent.simulation.seed import DEMO_HOUSEHOLD_ID


async def test_encrypted_backup_restores_complete_current_database(backend) -> None:
    backup_path = backend.root / "household.backup"
    restored_path = backend.root / "restored.db"

    created = await asyncio.to_thread(backend.container.backups.create, backup_path)
    restored = await asyncio.to_thread(
        backend.container.backups.restore_to_new, backup_path, restored_path
    )

    assert created.schema_revision == restored.schema_revision == SCHEMA_REVISION
    assert stat.S_IMODE(backup_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(restored_path.stat().st_mode) == 0o600
    # The envelope exposes only operational metadata, not SQLite or seeded content.
    envelope_text = backup_path.read_text(encoding="utf-8")
    assert "SQLite format 3" not in envelope_text
    assert "Demo Family Home" not in envelope_text
    assert "shipping@example.invalid" not in envelope_text

    restored_database = Database(f"sqlite+aiosqlite:///{restored_path}")
    try:
        assert (await restored_database.migration_status())["pending"] is False
        async with restored_database.session() as session:
            households = await session.scalar(select(func.count()).select_from(HouseholdRow))
            emails = await session.scalar(select(func.count()).select_from(EmailRow))
        assert households == 1
        assert emails and emails > 0
        assert await AuditService(restored_database, Redactor()).verify_chain(
            DEMO_HOUSEHOLD_ID
        ) == (True, 0)
    finally:
        await restored_database.close()


async def test_restore_rejects_wrong_key_tampering_and_existing_target(backend) -> None:
    backup_path = backend.root / "household.backup"
    await asyncio.to_thread(backend.container.backups.create, backup_path)

    wrong_key = SQLiteBackupService(
        backend.container.settings.database_url,
        LocalKeyProvider(b"x" * 32, key_version="wrong-key"),
    )
    with pytest.raises(BackupError, match="authentication failed"):
        await asyncio.to_thread(
            wrong_key.restore_to_new, backup_path, backend.root / "wrong-key.db"
        )

    envelope = json.loads(backup_path.read_text(encoding="utf-8"))
    ciphertext = envelope["ciphertext"]
    envelope["ciphertext"] = ("A" if ciphertext[0] != "A" else "B") + ciphertext[1:]
    tampered_path = backend.root / "tampered.backup"
    tampered_path.write_text(json.dumps(envelope), encoding="utf-8")
    with pytest.raises(BackupError, match="authentication failed"):
        await asyncio.to_thread(
            backend.container.backups.restore_to_new,
            tampered_path,
            backend.root / "tampered.db",
        )

    existing = backend.root / "existing.db"
    existing.touch()
    with pytest.raises(BackupError, match="already exists"):
        await asyncio.to_thread(backend.container.backups.restore_to_new, backup_path, existing)


async def test_backup_refuses_unmigrated_source_and_overwrite(tmp_path: Path) -> None:
    source = tmp_path / "unmigrated.db"
    source.touch()
    service = SQLiteBackupService(f"sqlite+aiosqlite:///{source}", LocalKeyProvider(b"y" * 32))
    with pytest.raises(BackupError, match="valid migrated database"):
        service.create(tmp_path / "invalid.backup")

    existing = tmp_path / "existing.backup"
    existing.touch()
    with pytest.raises(BackupError, match="already exists"):
        service.create(existing)
