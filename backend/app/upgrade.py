"""Upgrading an existing database without ever putting it at risk.

The live file is not touched until a finished, checked copy is ready:

1. copy it to ``aura.before-vN.db``, which is kept;
2. upgrade a second, throwaway copy;
3. check that copy: sound file, complete schema, and every row still there;
4. write it over the live database in a single SQLite transaction.

A failure in 1 to 3 leaves the database as it was. A crash during 4 is rolled
back by SQLite the next time the file is opened.
"""

from __future__ import annotations

import filecmp
import logging
import os
import shutil
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import datetime
from pathlib import Path

from sqlalchemy import create_engine

logger = logging.getLogger(__name__)

# Compared row by row; the upgrade has no reason to change any of them.
_WORDS = {
    "users": ("name", "login_identifier", "password_hash"),
    "tasks": ("title", "description", "due_date"),
    "documents": ("filename", "content"),
    "reminders": ("reminder_time",),
    "routine_events": ("title", "start_time"),
    "memories": ("content",),
    "events": ("title", "start_at"),
}


class UpgradeError(RuntimeError):
    """The database could not be upgraded. The message says what is safe and what to do."""


def copy_database(source: Path, target: Path) -> None:
    """A consistent copy, also while the source is in use. Appears only once it is complete."""
    partial = target.with_name(target.name + ".partial")
    partial.unlink(missing_ok=True)
    try:
        with closing(sqlite3.connect(source)) as live, closing(sqlite3.connect(partial)) as copy:
            live.backup(copy)
            # A plain single file, with nothing left in side files.
            copy.execute("PRAGMA journal_mode=DELETE")
            _check_sound(copy)
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)


def version_of(path: Path) -> int | None:
    """The schema version, or None for a missing or empty database."""
    if not path.is_file() or not path.stat().st_size:
        return None
    with closing(sqlite3.connect(path)) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not tables:
            return None
        row = db.execute("SELECT version FROM schema_version LIMIT 1").fetchone() if "schema_version" in tables else None
    return row[0] if row else 0


def upgrade_file(path: Path, required: int, migrate: Callable[[object], None]) -> Path | None:
    """Bring ``path`` to ``required`` with ``migrate(engine)``. Returns the copy kept of the old version."""
    try:
        version = version_of(path)
        if version is None or version == required:
            return None
        if version > required:
            raise UpgradeError(
                f"This data was saved by a newer Aura (version {version}; this one knows {required}). "
                "Nothing was changed. Start the newer version, or restore an older copy with scripts/backup.py."
            )
        if shutil.disk_usage(path.parent).free < path.stat().st_size * 4 + 50_000_000:
            raise UpgradeError("There is not enough free disk space to upgrade safely. Nothing was changed. Free some space and start Aura again.")
        with closing(sqlite3.connect(path)) as watch:
            _check_sound(watch)
            seen = _change_mark(watch)
            kept = _keep(path, required)
            work = path.with_name(f"{path.stem}.upgrading{path.suffix}")
            try:
                copy_database(kept, work)
                engine = create_engine(f"sqlite:///{work.as_posix()}", connect_args={"check_same_thread": False})
                try:
                    migrate(engine)
                finally:
                    engine.dispose()
                _check_nothing_lost(kept, work)
                if _change_mark(watch) != seen:
                    raise UpgradeError("Something else wrote to the database during the upgrade. Nothing was changed. Close any other Aura window and start again.")
                with closing(sqlite3.connect(work)) as done:
                    done.backup(watch)
            finally:
                for suffix in ("", "-wal", "-shm", "-journal"):
                    work.with_name(work.name + suffix).unlink(missing_ok=True)
        if version_of(path) != required:
            raise UpgradeError(f"The upgrade did not finish. Your data as it was is in {kept}.")
    except UpgradeError:
        raise
    except Exception as error:
        logger.exception("Database upgrade failed")
        raise UpgradeError(
            f"Your data could not be upgraded, so it was left exactly as it was in {path}. "
            f"You can keep using the previous version of Aura with it. ({type(error).__name__}: {str(error).splitlines()[0][:200]})"
        ) from error
    logger.info("Database upgraded from version %s to %s; the old one is kept at %s", version, required, kept)
    return kept


def _keep(path: Path, required: int) -> Path:
    """Copy the database aside. An earlier copy is never overwritten, and an identical one is reused."""
    target = path.with_name(f"{path.stem}.before-v{required}{path.suffix}")
    if not target.exists():
        copy_database(path, target)
        return target
    newer = path.with_name(f"{path.stem}.before-v{required}-{datetime.now():%Y%m%d-%H%M%S}{path.suffix}")
    copy_database(path, newer)
    for earlier in sorted(path.parent.glob(f"{path.stem}.before-v{required}*{path.suffix}")):
        if earlier != newer and filecmp.cmp(earlier, newer, shallow=False):
            newer.unlink()
            return earlier
    return newer


def _change_mark(db: sqlite3.Connection) -> int:
    # Changes whenever another connection commits to this database.
    return db.execute("PRAGMA data_version").fetchone()[0]


def _check_sound(db: sqlite3.Connection) -> None:
    result = db.execute("PRAGMA integrity_check").fetchone()[0]
    if result != "ok":
        raise UpgradeError(
            "The database file is damaged, so it was not touched. Restore a backup with scripts/backup.py. "
            f"(SQLite says: {str(result)[:200]})"
        )


def _check_nothing_lost(before: Path, after: Path) -> None:
    """Every row of the old database must still exist, and hold the same words."""
    with closing(sqlite3.connect(after)) as db:
        _check_sound(db)
        db.execute("ATTACH DATABASE ? AS old", (str(before),))
        new = {row[0] for row in db.execute("SELECT name FROM main.sqlite_master WHERE type='table'")}
        old = [
            row[0] for row in db.execute("SELECT name FROM old.sqlite_master WHERE type='table'")
            if not row[0].startswith("sqlite_") and "_fts" not in row[0] and not row[0].endswith("_legacy") and row[0] != "schema_version"
        ]
        for table in old:
            lost = 1 if table not in new else db.execute(
                f'SELECT COUNT(*) FROM old."{table}" WHERE rowid NOT IN (SELECT rowid FROM main."{table}")'
            ).fetchone()[0]
            if lost:
                raise RuntimeError(f"{lost} rows of {table} would have been lost")
            has = {row[1] for row in db.execute(f'PRAGMA old.table_info("{table}")')}
            for column in has.intersection(_WORDS.get(table, ())):
                changed = db.execute(
                    f'SELECT COUNT(*) FROM old."{table}" o JOIN main."{table}" n ON n.rowid = o.rowid '
                    f'WHERE o."{column}" IS NOT NULL AND o."{column}" IS NOT n."{column}"'
                ).fetchone()[0]
                if changed:
                    raise RuntimeError(f"{changed} values of {table}.{column} would have changed")
