import html
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import create_engine, event
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.types import DateTime, TypeDecorator

from .config import config

Base = declarative_base()
logger = logging.getLogger(__name__)


def utc_now() -> datetime:
    """Return an aware UTC instant for persisted timestamps."""
    return datetime.now(timezone.utc)


class UTCDateTime(TypeDecorator):
    """Store UTC consistently on databases, including SQLite."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            # Legacy callers supplied naive values; interpret those as UTC while
            # making the persisted policy explicit and deterministic.
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return value.replace(tzinfo=timezone.utc)

# Database Connection
# For SQLite we keep a single file-based database with check_same_thread disabled
# so sessions can be used across FastAPI workers safely.
engine = create_engine(
    config.resolved_database_url,
    connect_args={"check_same_thread": False} if config.resolved_database_url.startswith("sqlite") else {},
    pool_pre_ping=True,
)


@event.listens_for(engine, "connect")
def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record):
    if engine.url.get_backend_name() == "sqlite":
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        # Readers never block the reminder poller or a streaming reply's writes.
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
REQUIRED_SCHEMA_VERSION = 7


class DatabaseIntegrityError(RuntimeError):
    """Raised when required database state is missing or inconsistent."""


@contextmanager
def session_scope(session_factory=SessionLocal) -> Iterator:
    """Run a unit of database work with explicit commit/rollback/close."""
    db = session_factory()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def init_db():
    """Initialize database with tables and default data"""
    # Import models here to ensure they are registered with Base.metadata
    from .models import sql_models as _sql_models
    User = _sql_models.User
    
    _backup_before_upgrade()
    Base.metadata.create_all(engine)
    
    # Create default user if not exists
    db = SessionLocal()
    try:
        if not db.query(User).first():
            user = User(
                name="User", 
                preferences='{}',
                settings={
                    'theme': 'light',
                    'notifications_enabled': True,
                    'default_reminder_time': '09:00'
                }
            )
            db.add(user)
            db.commit()
            logger.info("Default user created")
    except Exception:
        logger.exception("Error creating default user")
        db.rollback()
    finally:
        db.close()
    _apply_schema_migrations()

def _backup_before_upgrade() -> None:
    """Keep a copy of an older database beside the live one before migrating it."""
    import sqlite3

    path = config.db_path
    if config.database_url or not path.is_file():
        return
    source = sqlite3.connect(path)
    try:
        try:
            row = source.execute("SELECT version FROM schema_version LIMIT 1").fetchone()
        except sqlite3.OperationalError:
            row = (0,)
        version = row[0] if row else 0
        if version >= REQUIRED_SCHEMA_VERSION:
            return
        target_path = path.with_name(f"{path.stem}.before-v{REQUIRED_SCHEMA_VERSION}{path.suffix}")
        if target_path.exists():
            return
        target = sqlite3.connect(target_path)
        try:
            source.backup(target)
        finally:
            target.close()
        logger.info("Database copied to %s before upgrading its schema", target_path)
    finally:
        source.close()


def get_db():
    """Dependency for getting database session"""
    db = SessionLocal()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _table_columns(connection, table: str) -> set[str]:
    from sqlalchemy import inspect

    return {column["name"] for column in inspect(connection).get_columns(table)}


def _apply_schema_migrations(target_engine=None) -> None:
    """Upgrade SQLite schemas transactionally to the enforced integrity model."""
    target_engine = target_engine or engine
    if target_engine.url.get_backend_name() != "sqlite":
        return

    from sqlalchemy import text

    with target_engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        connection.commit()
        transaction = connection.begin()
        try:
            connection.execute(text("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)"))
            if connection.execute(text("SELECT COUNT(*) FROM schema_version")).scalar() == 0:
                connection.execute(text("INSERT INTO schema_version(version) VALUES (0)"))
            version = connection.execute(text("SELECT version FROM schema_version LIMIT 1")).scalar() or 0
            if version >= REQUIRED_SCHEMA_VERSION:
                if not schema_status(target_engine)["ready"]:
                    raise DatabaseIntegrityError("Database schema version is marked complete but validation failed")
                transaction.commit()
                return

            existing_missing = schema_status(target_engine)["missing"]
            if version == 0 and all(item in {"table:schema_version", "schema_version"} for item in existing_missing):
                _migrate_provider_storage(connection)
                _migrate_assistant(connection)
                connection.execute(text("UPDATE schema_version SET version = :version"), {"version": REQUIRED_SCHEMA_VERSION})
                transaction.commit()
                return

            if version in (5, 6):
                _migrate_provider_storage(connection)
                _migrate_assistant(connection)
            else:
                first_user = connection.execute(text("SELECT id FROM users ORDER BY id LIMIT 1")).scalar()
                if first_user is None:
                    raise DatabaseIntegrityError("Cannot migrate an ownership schema without a user")

                _rebuild_tasks(connection, first_user)
                _rebuild_reminders(connection, first_user)
                _rebuild_documents(connection, first_user)
                _create_integrity_indexes(connection)
                _migrate_user_authentication(connection)
                _migrate_provider_storage(connection)
                _migrate_assistant(connection)
            connection.execute(text("UPDATE schema_version SET version = :version"), {"version": REQUIRED_SCHEMA_VERSION})
            transaction.commit()
        except Exception:
            transaction.rollback()
            raise
        finally:
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")

    result = schema_status(target_engine)
    if not result["ready"]:
        raise DatabaseIntegrityError("Database migration completed without a valid schema")


def _rebuild_tasks(connection, first_user: int) -> None:
    from sqlalchemy import text

    if "tasks" not in {row[0] for row in connection.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))}:
        return
    if "tasks_legacy" not in {row[0] for row in connection.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))} and _table_has_sql(connection, "tasks", "fk_tasks_parent_same_user"):
        return
    if "tasks_legacy" in {row[0] for row in connection.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))} and _table_has_sql(connection, "tasks", "fk_tasks_parent_same_user"):
        if connection.execute(text("SELECT COUNT(*) FROM tasks_legacy")).scalar() != connection.execute(text("SELECT COUNT(*) FROM tasks")).scalar():
            raise DatabaseIntegrityError("Unfinished task migration contains data that cannot be safely discarded")
        connection.execute(text("DROP TABLE tasks_legacy"))
        return
    columns = _table_columns(connection, "tasks")
    connection.execute(text("ALTER TABLE tasks RENAME TO tasks_legacy"))
    connection.exec_driver_sql(
        """CREATE TABLE tasks (
            id INTEGER PRIMARY KEY,
            title VARCHAR(200) NOT NULL,
            description TEXT,
            due_date DATETIME,
            completed BOOLEAN NOT NULL DEFAULT 0,
            priority VARCHAR(20) NOT NULL DEFAULT 'medium',
            category VARCHAR(50) NOT NULL DEFAULT 'Personal',
            duration_minutes INTEGER NOT NULL DEFAULT 30,
            is_flexible BOOLEAN NOT NULL DEFAULT 0,
            conflict_flag BOOLEAN NOT NULL DEFAULT 0,
            tags TEXT NOT NULL DEFAULT '[]',
            recurring VARCHAR(50),
            recurring_end_date DATETIME,
            parent_task_id INTEGER,
            user_id INTEGER NOT NULL,
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL,
            completed_at DATETIME,
            CONSTRAINT ck_tasks_duration_positive CHECK (duration_minutes > 0),
            CONSTRAINT ck_tasks_priority CHECK (priority IN ('low', 'medium', 'high', 'urgent')),
            CONSTRAINT ck_tasks_completion_time CHECK ((completed = 0 AND completed_at IS NULL) OR (completed = 1 AND completed_at IS NOT NULL)),
            CONSTRAINT ck_tasks_recurring CHECK (recurring IS NULL OR recurring IN ('daily', 'weekly', 'monthly')),
            CONSTRAINT uq_tasks_id_user UNIQUE (id, user_id),
            CONSTRAINT fk_tasks_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            CONSTRAINT fk_tasks_parent_same_user FOREIGN KEY (parent_task_id, user_id) REFERENCES tasks(id, user_id) ON DELETE CASCADE
        )"""
    )
    def col(name, fallback):
        return f't."{name}"' if name in columns else fallback
    connection.execute(text(f"""INSERT INTO tasks
        (id,title,description,due_date,completed,priority,category,duration_minutes,is_flexible,conflict_flag,tags,recurring,recurring_end_date,parent_task_id,user_id,created_at,updated_at,completed_at)
        SELECT t.id, COALESCE(t.title, ''), t.description, {col('due_date', 'NULL')},
            CASE WHEN COALESCE(t.completed, 0) <> 0 THEN 1 ELSE 0 END,
            CASE WHEN {col('priority', "'medium'")} IN ('low','medium','high','urgent') THEN {col('priority', "'medium'")} ELSE 'medium' END,
            COALESCE({col('category', "'Personal'")}, 'Personal'),
            CASE WHEN COALESCE({col('duration_minutes', '30')}, 30) > 0 THEN COALESCE({col('duration_minutes', '30')}, 30) ELSE 30 END,
            COALESCE({col('is_flexible', '0')}, 0), COALESCE({col('conflict_flag', '0')}, 0), COALESCE({col('tags', "'[]'")}, '[]'),
            CASE WHEN {col('recurring', 'NULL')} IN ('daily','weekly','monthly') THEN {col('recurring', 'NULL')} ELSE NULL END,
            {col('recurring_end_date', 'NULL')},
            CASE WHEN p.id IS NOT NULL AND p.user_id = COALESCE(t.user_id, :first_user) THEN t.parent_task_id ELSE NULL END,
            COALESCE(u.id, :first_user), COALESCE({col('created_at', 'CURRENT_TIMESTAMP')}, CURRENT_TIMESTAMP),
            COALESCE({col('updated_at', col('created_at', 'CURRENT_TIMESTAMP'))}, CURRENT_TIMESTAMP),
            CASE WHEN COALESCE(t.completed, 0) <> 0 THEN COALESCE({col('completed_at', 'NULL')}, {col('updated_at', col('created_at', 'CURRENT_TIMESTAMP'))}, CURRENT_TIMESTAMP) ELSE NULL END
        FROM tasks_legacy t
        LEFT JOIN users u ON u.id = t.user_id
        LEFT JOIN tasks_legacy p ON p.id = t.parent_task_id"""), {"first_user": first_user})
    connection.execute(text("DROP TABLE tasks_legacy"))


def _rebuild_reminders(connection, first_user: int) -> None:
    from sqlalchemy import text

    if "reminders" not in {row[0] for row in connection.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))}:
        return
    reminder_schema_complete = (
        _table_has_sql(connection, "reminders", "fk_reminders_task_same_user")
        and _table_has_sql(connection, "reminders", "'processing'")
        and {"attempt_count", "last_attempt_at", "next_attempt_at", "last_error"}.issubset(
            _table_columns(connection, "reminders")
        )
    )
    if "reminders_legacy" not in {row[0] for row in connection.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))} and reminder_schema_complete:
        return
    if "reminders_legacy" in {row[0] for row in connection.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))} and reminder_schema_complete:
        if connection.execute(text("SELECT COUNT(*) FROM reminders_legacy")).scalar() != connection.execute(text("SELECT COUNT(*) FROM reminders")).scalar():
            raise DatabaseIntegrityError("Unfinished reminder migration contains data that cannot be safely discarded")
        connection.execute(text("DROP TABLE reminders_legacy"))
        return
    columns = _table_columns(connection, "reminders")
    if "status" in columns:
        legacy_sent = " WHEN COALESCE(r.sent,0) <> 0 THEN 'sent'" if "sent" in columns else ""
        status_expr = f"CASE WHEN r.status IN ('pending','processing','sent','cancelled','failed') THEN r.status{legacy_sent} ELSE 'pending' END"
    else:
        status_expr = "CASE WHEN COALESCE(r.sent,0) <> 0 THEN 'sent' ELSE 'pending' END" if "sent" in columns else "'pending'"
    user_expr = "COALESCE(t.user_id, u.id, :first_user)" if "user_id" in columns else "COALESCE(t.user_id, :first_user)"
    connection.execute(text("ALTER TABLE reminders RENAME TO reminders_legacy"))
    connection.exec_driver_sql(
        """CREATE TABLE reminders (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            task_id INTEGER,
            reminder_time DATETIME NOT NULL,
            status VARCHAR(20) NOT NULL DEFAULT 'pending',
            timezone VARCHAR(64) NOT NULL DEFAULT 'UTC',
            attempt_count INTEGER NOT NULL DEFAULT 0,
            last_attempt_at DATETIME,
            next_attempt_at DATETIME,
            last_error VARCHAR(500),
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL,
            CONSTRAINT ck_reminders_status CHECK (status IN ('pending','processing','sent','cancelled','failed')),
            CONSTRAINT ck_reminders_attempt_count CHECK (attempt_count >= 0),
            CONSTRAINT fk_reminders_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            CONSTRAINT fk_reminders_task_same_user FOREIGN KEY (task_id, user_id) REFERENCES tasks(id, user_id) ON DELETE CASCADE
        )"""
    )
    def col(name, fallback):
        return f'r."{name}"' if name in columns else fallback
    connection.execute(text(f"""INSERT INTO reminders
        (id,user_id,task_id,reminder_time,status,timezone,attempt_count,last_attempt_at,next_attempt_at,last_error,created_at,updated_at)
        SELECT r.id, {user_expr}, CASE WHEN t.id IS NULL THEN NULL ELSE t.id END,
            r.reminder_time, {status_expr}, COALESCE({col('timezone', "'UTC'")}, 'UTC'),
            MAX(COALESCE({col('attempt_count', '0')}, 0), 0), {col('last_attempt_at', 'NULL')},
            {col('next_attempt_at', 'NULL')}, {col('last_error', 'NULL')},
            COALESCE({col('created_at', 'CURRENT_TIMESTAMP')}, CURRENT_TIMESTAMP),
            COALESCE({col('updated_at', col('created_at', 'CURRENT_TIMESTAMP'))}, CURRENT_TIMESTAMP)
        FROM reminders_legacy r
        LEFT JOIN tasks t ON t.id = r.task_id
        LEFT JOIN users u ON u.id = r.user_id"""), {"first_user": first_user})
    connection.execute(text("DROP TABLE reminders_legacy"))


def _rebuild_documents(connection, first_user: int) -> None:
    from sqlalchemy import text

    if "documents" not in {row[0] for row in connection.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))}:
        return
    if "documents_legacy" not in {row[0] for row in connection.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))} and _table_has_sql(connection, "documents", "ck_documents_indexing_state"):
        return
    if "documents_legacy" in {row[0] for row in connection.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))} and _table_has_sql(connection, "documents", "ck_documents_indexing_state"):
        if connection.execute(text("SELECT COUNT(*) FROM documents_legacy")).scalar() != connection.execute(text("SELECT COUNT(*) FROM documents")).scalar():
            raise DatabaseIntegrityError("Unfinished document migration contains data that cannot be safely discarded")
        connection.execute(text("DROP TABLE documents_legacy"))
        return
    columns = _table_columns(connection, "documents")
    connection.execute(text("ALTER TABLE documents RENAME TO documents_legacy"))
    connection.exec_driver_sql(
        """CREATE TABLE documents (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            filename VARCHAR(200) NOT NULL,
            stored_path VARCHAR(500),
            content TEXT NOT NULL,
            file_type VARCHAR(50) NOT NULL,
            indexing_state VARCHAR(20) NOT NULL DEFAULT 'pending',
            indexing_error TEXT,
            uploaded_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL,
            CONSTRAINT ck_documents_indexing_state CHECK (indexing_state IN ('pending','indexed','failed')),
            CONSTRAINT fk_documents_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )"""
    )
    def col(name, fallback):
        return f'd."{name}"' if name in columns else fallback
    connection.execute(text(f"""INSERT INTO documents
        (id,user_id,filename,stored_path,content,file_type,indexing_state,indexing_error,uploaded_at,updated_at)
        SELECT d.id, COALESCE(u.id, :first_user), COALESCE(d.filename, 'unnamed'), {col('stored_path', 'NULL')},
            COALESCE(d.content, ''), COALESCE(d.file_type, 'application/octet-stream'),
            CASE WHEN {col('indexing_state', "'pending'")} IN ('pending','indexed','failed') THEN {col('indexing_state', "'pending'")} ELSE 'pending' END,
            {col('indexing_error', 'NULL')}, COALESCE({col('uploaded_at', 'CURRENT_TIMESTAMP')}, CURRENT_TIMESTAMP),
            COALESCE({col('updated_at', col('uploaded_at', 'CURRENT_TIMESTAMP'))}, CURRENT_TIMESTAMP)
        FROM documents_legacy d LEFT JOIN users u ON u.id = d.user_id"""), {"first_user": first_user})
    connection.execute(text("DROP TABLE documents_legacy"))


def _create_integrity_indexes(connection) -> None:
    for sql in (
        "CREATE INDEX IF NOT EXISTS ix_tasks_user_due ON tasks (user_id, due_date)",
        "CREATE INDEX IF NOT EXISTS ix_tasks_user_completed ON tasks (user_id, completed)",
        "CREATE INDEX IF NOT EXISTS ix_chat_history_user_timestamp ON chat_history (user_id, timestamp)",
        "CREATE INDEX IF NOT EXISTS ix_documents_user ON documents (user_id)",
        "CREATE INDEX IF NOT EXISTS ix_reminders_user_trigger ON reminders (user_id, reminder_time)",
    ):
        connection.exec_driver_sql(sql)


def _table_has_sql(connection, table: str, fragment: str) -> bool:
    row = connection.exec_driver_sql(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name = ?", (table,)
    ).first()
    return row is not None and fragment.lower() in (row[0] or "").lower()


def _migrate_user_authentication(connection) -> None:
    """Add credential columns without changing legacy user identity or data."""
    columns = _table_columns(connection, "users")
    if "login_identifier" not in columns:
        connection.exec_driver_sql("ALTER TABLE users ADD COLUMN login_identifier VARCHAR(255)")
    if "password_hash" not in columns:
        connection.exec_driver_sql("ALTER TABLE users ADD COLUMN password_hash VARCHAR(255)")
    if "is_active" not in columns:
        connection.exec_driver_sql("ALTER TABLE users ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT 1")
    connection.exec_driver_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_users_login_identifier ON users (login_identifier)"
    )


def _migrate_provider_storage(connection) -> None:
    """Add provider-owned records and identify legacy embeddings additively."""
    from sqlalchemy import text

    from .models import sql_models

    for model in (
        sql_models.ProviderConnection,
        sql_models.ProviderCredential,
        sql_models.ModelRoleSelection,
        sql_models.ProviderCapabilityCache,
        sql_models.UserModelPreference,
    ):
        model.__table__.create(connection, checkfirst=True)

    source_columns = (
        "context_length_source",
        "tools_source",
        "json_mode_source",
        "vision_source",
        "streaming_source",
        "embeddings_source",
    )
    allowed_sources = "'controlled_probe', 'provider_metadata', 'unknown'"
    existing_capability_columns = _table_columns(connection, "provider_capability_cache")
    for column in source_columns:
        if column not in existing_capability_columns:
            connection.exec_driver_sql(
                f"ALTER TABLE provider_capability_cache "
                f"ADD COLUMN {column} VARCHAR(24) NOT NULL DEFAULT 'unknown' "
                f"CHECK ({column} IN ({allowed_sources}))"
            )

    tables = {
        row[0]
        for row in connection.execute(
            text("SELECT name FROM sqlite_master WHERE type='table'")
        )
    }
    if "documents" in tables and "embedding_model_id" not in _table_columns(
        connection, "documents"
    ):
        connection.exec_driver_sql(
            "ALTER TABLE documents ADD COLUMN embedding_model_id VARCHAR(255)"
        )

    # Existing accounts start with Local only enabled. Preserve a row that was
    # explicitly set already if this migration is retried or resumed.
    connection.exec_driver_sql(
        """INSERT OR IGNORE INTO user_model_preferences (user_id, local_only, updated_at)
           SELECT id, 1, CURRENT_TIMESTAMP FROM users"""
    )


_ASSISTANT_COLUMNS = (
    ("tasks", "due_all_day", "BOOLEAN NOT NULL DEFAULT 0"),
    ("tasks", "planned_start", "DATETIME"),
    ("reminders", "message", "VARCHAR(300)"),
    ("reminders", "recurrence", "VARCHAR(20)"),
    ("reminders", "acknowledged_at", "DATETIME"),
    ("chat_history", "conversation_id", "INTEGER"),
)
_ASSISTANT_TABLES = (
    "conversations", "agent_runs", "agent_actions", "memories", "events", "document_chunks",
)


def _migrate_assistant(connection) -> None:
    """Schema 7: conversations, agent ledger, memory, events and local search.

    Additive only. Earlier single-thread chat history is kept and gathered into
    one conversation per user; documents are re-chunked lazily from stored text.
    """
    from sqlalchemy import text

    from .models import sql_models as m

    for model in (m.Conversation, m.AgentRun, m.AgentAction, m.Memory, m.Event, m.DocumentChunk):
        model.__table__.create(connection, checkfirst=True)
    ensure_search_index(connection)
    tables = {row[0] for row in connection.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))}
    for table, column, ddl in _ASSISTANT_COLUMNS:
        if table in tables and column not in _table_columns(connection, table):
            connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
    if "chat_history" in tables:
        # Earlier versions stored what people typed HTML-escaped. Runs once: only
        # rows not yet in a conversation are from those versions.
        escaped = connection.execute(
            text("SELECT id, content FROM chat_history "
                 "WHERE conversation_id IS NULL AND role = 'user' AND content LIKE '%&%;%'")
        ).all()
        for row_id, content in escaped:
            connection.execute(
                text("UPDATE chat_history SET content = :c WHERE id = :i"), {"c": html.unescape(content), "i": row_id}
            )
        owners = connection.execute(
            text("SELECT user_id, MIN(timestamp), MAX(timestamp) FROM chat_history "
                 "WHERE conversation_id IS NULL GROUP BY user_id")
        ).all()
        for user_id, first, last in owners:
            connection.execute(
                text("INSERT INTO conversations (user_id, title, created_at, updated_at) "
                     "VALUES (:u, 'Earlier conversation', :a, :b)"),
                {"u": user_id, "a": first, "b": last},
            )
            conversation_id = connection.execute(text("SELECT last_insert_rowid()")).scalar()
            connection.execute(
                text("UPDATE chat_history SET conversation_id = :c WHERE user_id = :u AND conversation_id IS NULL"),
                {"c": conversation_id, "u": user_id},
            )


def ensure_search_index(connection) -> None:
    """Create the full-text index over passages and the triggers that maintain it."""
    for sql in (
        "CREATE VIRTUAL TABLE IF NOT EXISTS document_chunks_fts USING fts5("
        "text, content='document_chunks', content_rowid='id', tokenize='porter unicode61')",
        "CREATE TRIGGER IF NOT EXISTS document_chunks_ai AFTER INSERT ON document_chunks BEGIN "
        "INSERT INTO document_chunks_fts(rowid, text) VALUES (new.id, new.text); END",
        "CREATE TRIGGER IF NOT EXISTS document_chunks_ad AFTER DELETE ON document_chunks BEGIN "
        "INSERT INTO document_chunks_fts(document_chunks_fts, rowid, text) VALUES ('delete', old.id, old.text); END",
    ):
        connection.exec_driver_sql(sql)


@event.listens_for(Base.metadata, "after_create")
def _create_search_index(_target, connection, **_kwargs):
    from sqlalchemy import inspect

    if connection.dialect.name == "sqlite" and inspect(connection).has_table("document_chunks"):
        ensure_search_index(connection)


def schema_status(target_engine=None) -> dict:
    """Validate the actual active SQLite schema, not only ORM declarations."""
    target_engine = target_engine or engine
    from sqlalchemy import inspect, text

    if target_engine.url.get_backend_name() != "sqlite":
        return {"ready": True, "version": REQUIRED_SCHEMA_VERSION, "missing": []}
    missing = []
    inspector = inspect(target_engine)
    tables = set(inspector.get_table_names())
    required_tables = {
        "users",
        "tasks",
        "reminders",
        "documents",
        "chat_history",
        "routine_events",
        "schema_version",
        "provider_connections",
        "provider_credentials",
        "model_role_selections",
        "provider_capability_cache",
        "user_model_preferences",
        *_ASSISTANT_TABLES,
    }
    missing.extend(f"table:{table}" for table in sorted(required_tables - tables))
    version = None
    if "schema_version" in tables:
        with target_engine.connect() as connection:
            version = connection.execute(text("SELECT version FROM schema_version LIMIT 1")).scalar()
    if version is None or version < REQUIRED_SCHEMA_VERSION:
        missing.append("schema_version")

    def columns(table):
        return {item["name"]: item for item in inspector.get_columns(table)} if table in tables else {}
    if columns("reminders").get("sent"):
        missing.append("reminders:sent_removed")
    for column in ("attempt_count", "last_attempt_at", "next_attempt_at", "last_error"):
        if column not in columns("reminders"):
            missing.append(f"reminders:{column}")
    for table, column in (("tasks", "user_id"), ("reminders", "user_id"), ("documents", "user_id")):
        if column not in columns(table) or columns(table)[column]["nullable"] is not False:
            missing.append(f"{table}:{column}_not_null")
    for table, column, _ddl in _ASSISTANT_COLUMNS:
        if column not in columns(table):
            missing.append(f"{table}:{column}")
    if "embedding_model_id" not in columns("documents"):
        missing.append("documents:embedding_model_id")
    with target_engine.connect() as connection:
        cache_sql = connection.execute(
            text(
                "SELECT sql FROM sqlite_master "
                "WHERE type='table' AND name='provider_capability_cache'"
            )
        ).scalar() or ""
    normalized_cache_sql = "".join(cache_sql.lower().split()).replace('"', "")
    for capability in (
        "context_length",
        "tools",
        "json_mode",
        "vision",
        "streaming",
        "embeddings",
    ):
        source_column = f"{capability}_source"
        if source_column not in columns("provider_capability_cache"):
            missing.append(f"provider_capability_cache:{capability}_source")
            continue
        expected_source_check = (
            f"check({source_column}in('controlled_probe','provider_metadata','unknown'))"
        )
        if expected_source_check not in normalized_cache_sql:
            missing.append(f"provider_capability_cache:{source_column}_constraint")
    for column in ("login_identifier", "password_hash", "is_active"):
        if column not in columns("users"):
            missing.append(f"users:{column}")

    with target_engine.connect() as connection:
        for table, target, expected_from in (
            ("tasks", "tasks", {"parent_task_id", "user_id"}),
            ("reminders", "tasks", {"task_id", "user_id"}),
        ):
            groups = {}
            for row in connection.exec_driver_sql(f"PRAGMA foreign_key_list('{table}')"):
                groups.setdefault(row[0], []).append(row)
            if not any(
                rows[0][2] == target and {row[3] for row in rows} == expected_from
                for rows in groups.values()
            ):
                missing.append(f"{table}:same_owner_foreign_key")
        sql_rows = connection.execute(text("SELECT name, sql FROM sqlite_master WHERE type='table' AND name IN ('tasks','reminders')")).all()
        sql_by_name = {row[0]: (row[1] or "").lower() for row in sql_rows}
        if "completed = 1" not in sql_by_name.get("tasks", "") or "completed_at is not null" not in sql_by_name.get("tasks", ""):
            missing.append("tasks:completion_check")
        if "status in" not in sql_by_name.get("reminders", "") or "processing" not in sql_by_name.get("reminders", ""):
            missing.append("reminders:status_check")
        if "attempt_count >= 0" not in sql_by_name.get("reminders", ""):
            missing.append("reminders:attempt_count_check")
        if "indexing_state in" not in (connection.execute(text("SELECT sql FROM sqlite_master WHERE type='table' AND name='documents'")).scalar() or "").lower():
            missing.append("documents:indexing_state_check")
        for table in (
            "provider_credentials",
            "model_role_selections",
            "provider_capability_cache",
        ):
            groups = {}
            for row in connection.exec_driver_sql(f"PRAGMA foreign_key_list('{table}')"):
                groups.setdefault(row[0], []).append(row)
            if not any(
                rows[0][2] == "provider_connections"
                and {row[3] for row in rows} == {"user_id", "connection_id"}
                and {row[4] for row in rows} == {"user_id", "id"}
                for rows in groups.values()
            ):
                missing.append(f"{table}:same_owner_connection_foreign_key")
    return {"ready": not missing, "version": version, "missing": missing}
