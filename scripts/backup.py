"""Create or restore a portable AURA data backup.

    python scripts/backup.py backup  my-aura.tar.gz
    python scripts/backup.py restore my-aura.tar.gz
    python scripts/backup.py restore data/aura.before-v7.db

Secrets are intentionally excluded. SQLite is copied through the SQLite backup
API, so a backup of a running AURA is consistent. Restoring first keeps what is
there now as ``aura.before-restore-<time>.db``. Stop AURA before restoring.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
from datetime import datetime
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.config import Settings
from backend.app.upgrade import copy_database, version_of


def _sqlite_backup(source: Path, destination: Path) -> None:
    source_db = sqlite3.connect(source)
    try:
        target_db = sqlite3.connect(destination)
        try:
            source_db.backup(target_db)
        finally:
            target_db.close()
    finally:
        source_db.close()


def create_backup(settings: Settings, archive: Path) -> None:
    settings.init_dirs()
    archive = archive.resolve()
    archive.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="aura-backup-") as temporary:
        root = Path(temporary)
        _sqlite_backup(settings.db_path, root / "aura.db")
        if settings.uploads_dir.exists():
            shutil.copytree(settings.uploads_dir, root / "uploads")
        with tarfile.open(archive, "w:gz") as output:
            for item in root.iterdir():
                output.add(item, arcname=item.name)


def _replace_database(settings: Settings, restored: Path) -> None:
    """Check the copy, put the current database aside, then swap in one transaction."""
    if version_of(restored) is None:
        raise RuntimeError("This is not an AURA database")
    with tempfile.TemporaryDirectory(prefix="aura-restore-check-") as temporary:
        checked = Path(temporary) / "aura.db"
        copy_database(restored, checked)
        if settings.db_path.is_file() and settings.db_path.stat().st_size:
            kept = settings.db_path.with_name(f"aura.before-restore-{datetime.now():%Y%m%d-%H%M%S}.db")
            try:
                copy_database(settings.db_path, kept)
            except Exception:
                # A damaged database is often the reason to restore; keep its raw bytes.
                shutil.copy2(settings.db_path, kept)
                for suffix in ("", "-wal", "-shm"):
                    settings.db_path.with_name(settings.db_path.name + suffix).unlink(missing_ok=True)
            print(f"What was there before is kept at {kept}")
        _sqlite_backup(checked, settings.db_path)


def restore_backup(settings: Settings, archive: Path) -> None:
    settings.init_dirs()
    if archive.suffix == ".db":
        _replace_database(settings, archive)
        return
    with tempfile.TemporaryDirectory(prefix="aura-restore-") as temporary:
        root = Path(temporary)
        with tarfile.open(archive, "r:gz") as source:
            for member in source.getmembers():
                if member.issym() or member.islnk():
                    raise RuntimeError("Backup contains an unsupported link")
                target = (root / member.name).resolve()
                if os.path.commonpath((str(root.resolve()), str(target))) != str(root.resolve()):
                    raise RuntimeError("Backup contains an unsafe path")
            source.extractall(root, filter="data")
        restored_db = root / "aura.db"
        if not restored_db.is_file():
            raise RuntimeError("Backup does not contain aura.db")
        _replace_database(settings, restored_db)
        # Archives from before version 2 may also hold "chroma_db". It is derived
        # data that AURA now rebuilds from the documents, so it is not restored.
        source_dir, destination = root / "uploads", settings.uploads_dir
        if source_dir.exists():
            if destination.exists():
                shutil.rmtree(destination)
            shutil.copytree(source_dir, destination)


def main() -> int:
    parser = argparse.ArgumentParser(description="Back up or restore AURA persistent data")
    parser.add_argument("operation", choices=("backup", "restore"))
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    settings = Settings()
    if args.operation == "backup":
        create_backup(settings, args.archive)
    else:
        restore_backup(settings, args.archive)
    print(f"AURA {args.operation} completed: {args.archive.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
