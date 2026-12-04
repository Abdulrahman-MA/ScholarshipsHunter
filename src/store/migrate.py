"""Versioned SQLite WAL schema migrations for ScholarshipsHunter."""

from __future__ import annotations

from collections.abc import Callable
import datetime as dt
import os
from pathlib import Path
import sqlite3
import threading

from src.core import config
from src.core import http_client
from src.store import identity

_SCHEMA_PATH = Path(__file__).with_name("schema.sql")

_LEGACY_COLUMNS: dict[str, list[tuple[str, str]]] = {
    "opportunities": [
        ("canonical_url", "TEXT NOT NULL DEFAULT ''"),
        ("raw_hash", "TEXT NOT NULL DEFAULT ''"),
        ("notes", "TEXT NOT NULL DEFAULT ''"),
    ],
    "evaluations": [
        ("raw_hash", "TEXT NOT NULL DEFAULT ''"),
        ("raw_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("model_name", "TEXT NOT NULL DEFAULT ''"),
    ],
    "ingest_queue": [
        ("item_hash", "TEXT NOT NULL DEFAULT ''"),
        ("url", "TEXT NOT NULL DEFAULT ''"),
        ("canonical_url", "TEXT NOT NULL DEFAULT ''"),
        ("lease_owner", "TEXT"),
        ("lease_expires_at", "TEXT"),
        ("last_error", "TEXT NOT NULL DEFAULT ''"),
        ("updated_at", "TEXT NOT NULL DEFAULT ''"),
    ],
    "processed_hashes": [
        ("status", "TEXT NOT NULL DEFAULT 'processed'"),
        ("reason", "TEXT NOT NULL DEFAULT ''"),
        ("created_at", "TEXT NOT NULL DEFAULT ''"),
        ("updated_at", "TEXT NOT NULL DEFAULT ''"),
    ],
    "suppressed_hashes": [
        ("canonical_key", "TEXT NOT NULL DEFAULT ''"),
        ("reason", "TEXT NOT NULL DEFAULT ''"),
        ("created_at", "TEXT NOT NULL DEFAULT ''"),
    ],
    "sources": [
        ("config_json", "TEXT NOT NULL DEFAULT '{}'"),
    ],
}


def resolve_db_path(db_path: str | None = None) -> str:
    """Resolve the target SQLite database path without creating circular imports."""
    return db_path or getattr(config, "DB_FILE", None) or config.PROCESSED_SQLITE_DB


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {str(r[1]) for r in rows}


def _ensure_expected_columns(conn: sqlite3.Connection) -> None:
    for table_name, columns in _LEGACY_COLUMNS.items():
        if not _table_exists(conn, table_name):
            continue
        existing = _table_columns(conn, table_name)
        for col_name, col_def in columns:
            if col_name not in existing:
                conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}")
                existing.add(col_name)


def _split_sql_statements(sql_text: str) -> list[str]:
    statements: list[str] = []
    buffer: list[str] = []
    for line in sql_text.splitlines():
        stripped = line.strip()
        if not buffer and (not stripped or stripped.startswith("--")):
            continue
        buffer.append(line)
        joined = "\n".join(buffer)
        if sqlite3.complete_statement(joined):
            stmt = joined.strip()
            if stmt:
                statements.append(stmt)
            buffer.clear()
    leftover = "\n".join(buffer).strip()
    if leftover:
        statements.append(leftover)
    return statements


def _apply_canonical_schema(conn: sqlite3.Connection) -> None:
    sql_text = _SCHEMA_PATH.read_text(encoding="utf-8")
    statements = _split_sql_statements(sql_text)
    table_stmts: list[str] = []
    index_stmts: list[str] = []
    for stmt in statements:
        upper = stmt.lstrip().upper()
        if upper.startswith(("CREATE INDEX", "CREATE UNIQUE INDEX")):
            index_stmts.append(stmt)
        else:
            table_stmts.append(stmt)

    for stmt in table_stmts:
        conn.execute(stmt)
    _ensure_expected_columns(conn)
    for stmt in index_stmts:
        conn.execute(stmt)


def _apply_legacy_column_backfill(conn: sqlite3.Connection) -> None:
    _ensure_expected_columns(conn)

    if _table_exists(conn, "opportunities"):
        rows = conn.execute(
            "SELECT id, link FROM opportunities WHERE canonical_url = '' AND link != ''"
        ).fetchall()
        for row_id, link in rows:
            clean_link = str(link or "").strip()
            if clean_link.lower().startswith(("http://", "https://")):
                conn.execute(
                    "UPDATE opportunities SET canonical_url = ? WHERE id = ?",
                    (http_client.canonicalize_url(clean_link), row_id),
                )

    if _table_exists(conn, "ingest_queue"):
        cols = _table_columns(conn, "ingest_queue")
        select_cols = [
            "id",
            "canonical_key",
            "link" if "link" in cols else "'' AS link",
            "url" if "url" in cols else "'' AS url",
            "canonical_url" if "canonical_url" in cols else "'' AS canonical_url",
            "item_hash" if "item_hash" in cols else "'' AS item_hash",
            "leased_by" if "leased_by" in cols else "NULL AS leased_by",
            "lease_owner" if "lease_owner" in cols else "NULL AS lease_owner",
            "created_at",
            "updated_at" if "updated_at" in cols else "'' AS updated_at",
        ]
        q_rows = conn.execute(f"SELECT {', '.join(select_cols)} FROM ingest_queue").fetchall()
        seen_hashes: set[str] = {
            str(r[0])
            for r in conn.execute(
                "SELECT item_hash FROM ingest_queue WHERE item_hash != ''"
            ).fetchall()
        }
        for row in q_rows:
            row_id, ckey, link, url, canon_url, item_hash, leased_by, lease_owner, created_at, updated_at = row
            effective_url = str(url or link or "").strip()
            effective_canon = str(canon_url or "").strip()
            if not effective_canon and effective_url.lower().startswith(("http://", "https://")):
                effective_canon = http_client.canonicalize_url(effective_url)
            effective_hash = str(item_hash or "").strip()
            if not effective_hash:
                candidate = identity.get_hash(effective_url or str(ckey or ""))
                if candidate in seen_hashes:
                    candidate = identity.raw_md5(f"{ckey}::{row_id}")
                effective_hash = candidate
                seen_hashes.add(effective_hash)
            effective_owner = lease_owner if lease_owner is not None else leased_by
            effective_updated = str(updated_at or created_at or "").strip()
            conn.execute(
                """
                UPDATE ingest_queue
                SET url = ?,
                    canonical_url = ?,
                    item_hash = ?,
                    lease_owner = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    effective_url,
                    effective_canon,
                    effective_hash,
                    effective_owner,
                    effective_updated,
                    row_id,
                ),
            )

        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_queue_status_lease "
            "ON ingest_queue (status, lease_expires_at, leased_at)"
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_queue_item_hash "
            "ON ingest_queue (item_hash) WHERE item_hash != ''"
        )


MIGRATIONS: list[tuple[int, str, Callable[[sqlite3.Connection], None]]] = [
    (1, "001_canonical_schema", _apply_canonical_schema),
    (2, "002_legacy_column_backfill", _apply_legacy_column_backfill),
]

LATEST_VERSION: int = max((version for version, _, _ in MIGRATIONS), default=0)

_MIGRATED_LOCK = threading.Lock()
_MIGRATED_DBS: dict[str, tuple[int, int]] = {}


def _db_stat_signature(abs_path: str) -> int:
    st = os.stat(abs_path)
    return (int(st.st_ino) << 64) ^ (int(st.st_size) << 32) ^ int(st.st_mtime_ns)


def current_version(db_path: str | None = None) -> int:
    """Return the highest applied migration version, or 0 if uninitialized."""
    path = resolve_db_path(db_path)
    if not os.path.exists(path):
        return 0
    try:
        conn = sqlite3.connect(path, timeout=30.0)
    except sqlite3.OperationalError:
        return 0
    try:
        conn.execute("PRAGMA busy_timeout=30000;")
        if not _table_exists(conn, "schema_migrations"):
            return 0
        row = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()
        return int(row[0] or 0) if row else 0
    except sqlite3.OperationalError:
        return 0
    finally:
        conn.close()


def apply_migrations(db_path: str | None = None) -> list[int]:
    """Apply pending schema migrations inside a BEGIN IMMEDIATE transaction."""
    path = os.path.abspath(resolve_db_path(db_path))
    norm_path = os.path.normcase(path)
    target_version = max((version for version, _, _ in MIGRATIONS), default=LATEST_VERSION)

    if os.path.exists(path):
        try:
            sig = _db_stat_signature(path)
        except OSError:
            sig = 0
        with _MIGRATED_LOCK:
            cached = _MIGRATED_DBS.get(norm_path)
        if cached is not None and cached[0] >= target_version and cached[1] == sig and sig != 0:
            return []

        existing_version = current_version(path)
        if existing_version >= target_version:
            if sig != 0:
                with _MIGRATED_LOCK:
                    _MIGRATED_DBS[norm_path] = (existing_version, sig)
            return []

    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)

    conn = sqlite3.connect(path, timeout=30.0)
    newly_applied: list[int] = []
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=30000;")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at TEXT NOT NULL
            )
            """
        )
        applied = {
            int(row[0])
            for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
        }
        now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
        for version, name, migration_fn in MIGRATIONS:
            if version in applied:
                continue
            migration_fn(conn)
            conn.execute(
                "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                (version, name, now_iso),
            )
            newly_applied.append(version)
            applied.add(version)
        conn.commit()
        final_version = max(applied, default=0)
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()

    try:
        final_sig = _db_stat_signature(path)
    except OSError:
        final_sig = 0
    if final_sig != 0 and final_version >= target_version:
        with _MIGRATED_LOCK:
            _MIGRATED_DBS[norm_path] = (final_version, final_sig)
    return newly_applied
