"""P15.7 Startup self-checks (engine health, audit chain, DB integrity_check, backup restore)."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from typing import Any

from balanciv.db.audit import verify_chain


def run_startup_self_checks(db_path: Path, backup_dir: Path) -> dict[str, Any]:
    """Verify DB integrity, audit hash chain, and backup-restore round trip."""
    con = sqlite3.connect(str(db_path))
    try:
        integrity_row = con.execute("PRAGMA integrity_check").fetchone()
        integrity_ok = integrity_row is not None and str(integrity_row[0]).lower() == "ok"
        has_audit = (
            con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit_event'"
            ).fetchone()
            is not None
        )
        chain_bad_seq = verify_chain(con) if has_audit else None
    finally:
        con.close()

    backup_dir.mkdir(parents=True, exist_ok=True)
    backup_file = backup_dir / f"{db_path.stem}.backup.db"
    restore_file = backup_dir / f"{db_path.stem}.restore_check.db"
    shutil.copy2(db_path, backup_file)
    shutil.copy2(backup_file, restore_file)

    r_con = sqlite3.connect(str(restore_file))
    try:
        r_ok_row = r_con.execute("PRAGMA integrity_check").fetchone()
        restore_ok = r_ok_row is not None and str(r_ok_row[0]).lower() == "ok"
    finally:
        r_con.close()
        restore_file.unlink(missing_ok=True)

    return {
        "db_integrity_ok": integrity_ok,
        "audit_chain_ok": chain_bad_seq is None,
        "audit_chain_bad_seq": chain_bad_seq,
        "backup_restore_ok": restore_ok,
        "backup_path": str(backup_file),
    }
