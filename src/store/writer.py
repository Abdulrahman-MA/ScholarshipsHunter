from __future__ import annotations

import datetime as dt
import hashlib
import importlib
import inspect
import json
import re
import sqlite3
from typing import Any

from src.core import config
from src.core import dates
from src.core import http_client
from src.core import queue_store
from src.core import store as core_store
from src.store import identity

DONE_STATUSES = {"done", "applied", "completed", "submitted"}
DELETE_STATUSES = {"delete", "deleted", "skip", "skipped", "dismiss", "dismissed"}
PRESERVED_ON_EXPIRY_STATUSES = DONE_STATUSES | {"review", "waiting"}
_RE_DELETE_CMD = re.compile(r"\b(DELETE|DELETED|SKIP|SKIPPED|DISMISS|DISMISSED)\b", re.IGNORECASE)
_RE_DELETE_ACTION = re.compile(
    r"(?:\[(?:DELETE|SKIP|DISMISS)\]|^\s*(?:DELETE|DELETED|SKIP|SKIPPED|DISMISS|DISMISSED)\s*$)"
)
_RE_DONE_CMD = re.compile(r"\b(DONE|APPLIED)\b", re.IGNORECASE)
_RE_DONE_ACTION = re.compile(
    r"(?:\[(?:DONE|APPLIED)\]|^\s*(?:DONE|APPLIED)\s*$)"
)
_ACTION_DELETE_EXACT = {"delete", "deleted", "skip", "skipped", "dismiss", "dismissed"}
_ACTION_DONE_EXACT = {"done", "applied"}


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _cell_str(val: Any) -> str:
    return core_store._cell_str(val)


def _parse_int_score(val: Any) -> int | None:
    return core_store._parse_int_score(val)


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    return row is not None


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {str(r[1]) for r in rows}


def _ensure_auxiliary_tables(conn: sqlite3.Connection) -> None:
    """Create Epic A auxiliary tables when migrate.py is not yet installed."""
    if not _table_exists(conn, "raw_documents"):
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS raw_documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                canonical_key TEXT NOT NULL,
                source_key TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL DEFAULT '',
                raw_text TEXT NOT NULL DEFAULT '',
                content_hash TEXT NOT NULL DEFAULT '',
                fetched_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_raw_documents_key ON raw_documents (canonical_key, fetched_at)"
        )

    if not _table_exists(conn, "profiles"):
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS profiles (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL DEFAULT '',
                profile_text TEXT NOT NULL DEFAULT '',
                constraints_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            )
            """
        )

    if not _table_exists(conn, "applications"):
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS applications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                canonical_key TEXT UNIQUE NOT NULL,
                status TEXT NOT NULL DEFAULT '',
                applied_at TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )


def _apply_migrations_if_available(target_db: str, conn: sqlite3.Connection | None = None) -> None:
    """Invoke src.store.migrate.apply_migrations if present without circular imports."""
    try:
        migrate_mod = importlib.import_module("src.store.migrate")
    except ImportError:
        return

    apply_fn = getattr(migrate_mod, "apply_migrations", None)
    if apply_fn is None:
        return

    try:
        params = list(inspect.signature(apply_fn).parameters.values())
    except (TypeError, ValueError):
        params = []

    expects_conn = bool(params) and params[0].name in ("conn", "connection")
    if expects_conn:
        if conn is not None:
            apply_fn(conn)
        return

    if conn is None:
        apply_fn(target_db)


def _connect(db_path: str | None = None) -> sqlite3.Connection:
    """Open a SQLite WAL connection with schema initialization and migrations applied."""
    target_db = db_path or config.PROCESSED_SQLITE_DB
    conn = core_store._connect(target_db)
    try:
        _ensure_auxiliary_tables(conn)
        if conn.in_transaction:
            conn.commit()
    except Exception:
        conn.close()
        raise
    return conn


def _archive_column_names(opp_cols: set[str]) -> list[str]:
    cols: list[str] = []
    if "archive_done" in opp_cols:
        cols.append("archive_done")
    if "archived" in opp_cols:
        cols.append("archived")
    return cols or ["archived"]


def _read_archive_flag(row: dict[str, Any], opp_cols: set[str]) -> int:
    for col in _archive_column_names(opp_cols):
        if col in row and row[col] is not None:
            return 1 if int(row[col]) else 0
    return 0


def _collect_keys_from_row(row: dict[str, Any]) -> list[str]:
    return core_store._collect_keys_from_db_row(row)


def _is_suppressed_on_conn(conn: sqlite3.Connection, keys: list[str]) -> bool:
    hashes = queue_store._candidate_hashes(keys)
    if not hashes:
        return False
    chunk_size = 400
    for i in range(0, len(hashes), chunk_size):
        chunk = hashes[i : i + chunk_size]
        placeholders = ",".join("?" for _ in chunk)
        row = conn.execute(
            f"SELECT 1 FROM suppressed_hashes WHERE hash IN ({placeholders}) LIMIT 1",
            chunk,
        ).fetchone()
        if row is not None:
            return True
    return False


def _mark_suppressed_on_conn(
    conn: sqlite3.Connection,
    keys: list[str],
    reason: str,
    now_iso: str,
    canonical_key: str = "",
) -> int:
    hashes = queue_store._candidate_hashes(keys)
    if not hashes:
        return 0
    supp_cols = _table_columns(conn, "suppressed_hashes")
    existing: set[str] = set()
    chunk_size = 400
    for i in range(0, len(hashes), chunk_size):
        chunk = hashes[i : i + chunk_size]
        placeholders = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"SELECT hash FROM suppressed_hashes WHERE hash IN ({placeholders})",
            chunk,
        ).fetchall()
        existing.update(str(r[0]) for r in rows)

    if "canonical_key" in supp_cols:
        conn.executemany(
            "INSERT OR REPLACE INTO suppressed_hashes (hash, canonical_key, reason, created_at) VALUES (?, ?, ?, ?)",
            [(h, canonical_key, reason, now_iso) for h in hashes],
        )
    else:
        conn.executemany(
            "INSERT OR REPLACE INTO suppressed_hashes (hash, reason, created_at) VALUES (?, ?, ?)",
            [(h, reason, now_iso) for h in hashes],
        )
    conn.executemany(
        "INSERT OR IGNORE INTO processed_hashes (hash) VALUES (?)",
        [(h,) for h in hashes],
    )
    return len(set(hashes) - existing)


def _normalize_incoming_row(
    raw: dict[str, Any],
    today: dt.date,
    source_default: str = "",
) -> dict[str, Any]:
    link = _cell_str(raw.get("Link", raw.get("link", "")))
    title = _cell_str(raw.get("Title", raw.get("title", raw.get("Program Name", raw.get("program_name", "")))))
    inst = _cell_str(
        raw.get(
            "Institution/Country",
            raw.get("institution", raw.get("Institution", "")),
        )
    )
    ckey = _cell_str(raw.get("canonical_key", "")) or core_store.canonical_key_for_row(link, title, inst)
    score = _parse_int_score(raw.get("Match Score", raw.get("match_score")))
    category = _cell_str(raw.get("Category", raw.get("category", raw.get("Match Tier", raw.get("Priority", "")))))
    if not category and score is not None:
        category = "Green" if score >= 75 else ("Yellow" if score >= 50 else "Red")

    raw_status = _cell_str(raw.get("Status", raw.get("status", "")))
    status = raw_status or "Active"
    web_source = _cell_str(raw.get("Web Source", raw.get("web_source", raw.get("Source", "")))) or _cell_str(source_default)
    notes = _cell_str(raw.get("Notes", raw.get("notes", "")))
    raw_arch = raw.get("archive_done", raw.get("archived", 0))
    arch_val = 1 if bool(raw_arch) and str(raw_arch).strip().lower() not in ("0", "false", "no", "") else 0

    return {
        "canonical_key": ckey,
        "canonical_url": (
            http_client.canonicalize_url(link)
            if link.lower().startswith(("http://", "https://"))
            else ""
        ),
        "raw_hash": queue_store.get_hash(link or ckey),
        "category": category,
        "title": title,
        "opp_type": _cell_str(raw.get("Type", raw.get("opp_type", ""))),
        "deadline": dates.normalize_deadline(
            raw.get("Deadline", raw.get("deadline", "")), reference_date=today
        ),
        "funding": _cell_str(raw.get("Funding", raw.get("funding", raw.get("Funding Type", "")))),
        "fields": _cell_str(raw.get("Fields", raw.get("fields", raw.get("Eligibility", "")))),
        "link": link,
        "action_items": _cell_str(raw.get("Action Items", raw.get("action_items", raw.get("Required Docs", "")))),
        "institution": inst,
        "scraped_date": dates.normalize_scraped_date(
            raw.get("Scraped Date", raw.get("scraped_date", "")), fallback=today
        ),
        "web_source": web_source,
        "match_score": score,
        "ai_rationale": _cell_str(raw.get("AI Rationale", raw.get("ai_rationale", raw.get("Why Fit", "")))),
        "deep_checked": _cell_str(raw.get("Deep Checked", raw.get("deep_checked", ""))),
        "status": status,
        "notes": notes,
        "archive_done": arch_val,
        "archived": arch_val,
        "unarchive": bool(raw.get("unarchive")),
        "source_key": _cell_str(raw.get("source_key", "")) or _cell_str(source_default),
        "source_name": _cell_str(raw.get("source_name", "")) or web_source,
        "source_url": _cell_str(raw.get("source_url", "")) or link,
        "official_url": _cell_str(raw.get("official_url", "")),
        "published_at": _cell_str(raw.get("published_at", "")),
    }


def _insert_evaluation_on_conn(
    conn: sqlite3.Connection,
    eval_cols: set[str],
    payload: dict[str, Any],
    model_name: str,
    raw_json: str,
    now_iso: str,
) -> None:
    col_values: dict[str, Any] = {
        "canonical_key": payload["canonical_key"],
        "evaluator": model_name,
        "model_name": model_name,
        "match_score": payload["match_score"],
        "category": payload["category"],
        "deadline": payload["deadline"],
        "funding": payload["funding"],
        "ai_rationale": payload["ai_rationale"],
        "action_items": payload["action_items"],
        "raw_hash": payload.get("raw_hash", ""),
        "raw_json": raw_json or "{}",
        "evaluated_at": now_iso,
    }
    insert_cols = [c for c in col_values if c in eval_cols]
    placeholders = ",".join("?" for _ in insert_cols)
    conn.execute(
        f"INSERT INTO evaluations ({', '.join(insert_cols)}) VALUES ({placeholders})",
        [col_values[c] for c in insert_cols],
    )


def _upsert_source_observation_on_conn(
    conn: sqlite3.Connection,
    payload: dict[str, Any],
    now_iso: str,
) -> None:
    source_key = payload.get("source_key", "")
    if not source_key:
        return
    ckey = payload["canonical_key"]
    source_name = payload.get("source_name", "")
    source_url = payload.get("source_url", "")
    official_url = payload.get("official_url", "")
    published_at = payload.get("published_at", "")

    existing = conn.execute(
        """
        SELECT id, source_name, source_url, official_url, published_at
        FROM source_observations
        WHERE canonical_key = ? AND source_key = ?
        """,
        (ckey, source_key),
    ).fetchone()
    if existing is None:
        conn.execute(
            """
            INSERT INTO source_observations (
                canonical_key, source_key, source_name, source_url,
                official_url, published_at, observed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (ckey, source_key, source_name, source_url, official_url, published_at, now_iso),
        )
    else:
        new_official = existing["official_url"] or official_url
        new_published = existing["published_at"] or published_at
        new_source_name = existing["source_name"] or source_name
        new_source_url = existing["source_url"] or source_url
        if (
            new_official != existing["official_url"]
            or new_published != existing["published_at"]
            or new_source_name != existing["source_name"]
            or new_source_url != existing["source_url"]
        ):
            conn.execute(
                """
                UPDATE source_observations
                SET official_url = ?, published_at = ?, source_name = ?, source_url = ?
                WHERE id = ?
                """,
                (new_official, new_published, new_source_name, new_source_url, existing["id"]),
            )


def upsert_opportunities(
    rows: list[dict[str, Any]],
    db_path: str | None = None,
    source_default: str = "",
    evaluation_model: str = "",
    evaluation_raw_json: str = "",
) -> dict[str, Any]:
    """Transactionally upsert opportunities, preserving status and monotonic archive_done."""
    if not rows:
        return {"inserted": 0, "updated": 0, "skipped_suppressed": 0, "keys": []}

    today = dt.date.today()
    now_iso = _utc_now_iso()
    inserted = 0
    updated = 0
    skipped_suppressed = 0
    written_keys: list[str] = []

    conn = _connect(db_path)
    try:
        opp_cols = _table_columns(conn, "opportunities")
        eval_cols = _table_columns(conn, "evaluations")
        arch_cols = _archive_column_names(opp_cols)
        has_notes = "notes" in opp_cols

        conn.execute("BEGIN IMMEDIATE")
        for raw in rows:
            if not isinstance(raw, dict):
                continue
            p = _normalize_incoming_row(raw, today, source_default=source_default)
            if not p["title"] and not p["link"]:
                continue
            ckey = p["canonical_key"]

            supp_keys = _collect_keys_from_row(p)
            if not p["unarchive"] and _is_suppressed_on_conn(conn, supp_keys):
                skipped_suppressed += 1
                continue

            existing_row = conn.execute(
                "SELECT * FROM opportunities WHERE canonical_key = ?",
                (ckey,),
            ).fetchone()

            if existing_row is None:
                col_values: dict[str, Any] = {
                    "canonical_key": ckey,
                    "canonical_url": p.get("canonical_url", ""),
                    "raw_hash": p.get("raw_hash", ""),
                    "category": p["category"],
                    "title": p["title"],
                    "opp_type": p["opp_type"],
                    "deadline": p["deadline"],
                    "funding": p["funding"],
                    "fields": p["fields"],
                    "link": p["link"],
                    "action_items": p["action_items"],
                    "institution": p["institution"],
                    "scraped_date": p["scraped_date"],
                    "web_source": p["web_source"],
                    "match_score": p["match_score"],
                    "ai_rationale": p["ai_rationale"],
                    "deep_checked": p["deep_checked"],
                    "status": p["status"],
                    "created_at": now_iso,
                    "updated_at": now_iso,
                }
                for ac in arch_cols:
                    col_values[ac] = p["archive_done"]
                if has_notes:
                    col_values["notes"] = p["notes"]

                insert_cols = [c for c in col_values if c in opp_cols]
                placeholders = ",".join("?" for _ in insert_cols)
                conn.execute(
                    f"INSERT INTO opportunities ({', '.join(insert_cols)}) VALUES ({placeholders})",
                    [col_values[c] for c in insert_cols],
                )
                inserted += 1
            else:
                existing = dict(existing_row)
                existing_status = str(existing.get("status") or "Active").strip() or "Active"
                existing_arch = _read_archive_flag(existing, opp_cols)
                if p["unarchive"]:
                    final_arch = p["archive_done"]
                    final_status = p["status"] or "Active"
                else:
                    final_arch = max(existing_arch, p["archive_done"])
                    if existing_status.lower() in DONE_STATUSES or p["status"].lower() not in DONE_STATUSES:
                        final_status = existing_status
                    else:
                        final_status = p["status"] or existing_status

                merged_deadline = (
                    p["deadline"]
                    if p["deadline"] not in ("", "Unspecified")
                    else (existing.get("deadline") or p["deadline"])
                )
                merged_score = (
                    p["match_score"] if p["match_score"] is not None else existing.get("match_score")
                )
                update_values: dict[str, Any] = {
                    "category": p["category"] or existing.get("category", ""),
                    "title": p["title"] or existing.get("title", ""),
                    "opp_type": p["opp_type"] or existing.get("opp_type", ""),
                    "deadline": merged_deadline,
                    "funding": p["funding"] or existing.get("funding", ""),
                    "fields": p["fields"] or existing.get("fields", ""),
                    "link": p["link"] or existing.get("link", ""),
                    "canonical_url": p.get("canonical_url") or existing.get("canonical_url", ""),
                    "raw_hash": p.get("raw_hash") or existing.get("raw_hash", ""),
                    "action_items": p["action_items"] or existing.get("action_items", ""),
                    "institution": p["institution"] or existing.get("institution", ""),
                    "scraped_date": existing.get("scraped_date") or p["scraped_date"],
                    "web_source": p["web_source"] or existing.get("web_source", ""),
                    "match_score": merged_score,
                    "ai_rationale": p["ai_rationale"] or existing.get("ai_rationale", ""),
                    "deep_checked": p["deep_checked"] or existing.get("deep_checked", ""),
                    "status": final_status,
                    "updated_at": now_iso,
                }
                for ac in arch_cols:
                    update_values[ac] = final_arch
                if has_notes:
                    update_values["notes"] = p["notes"] or existing.get("notes", "")

                update_cols = [c for c in update_values if c in opp_cols]
                set_clause = ", ".join(f"{c} = ?" for c in update_cols)
                conn.execute(
                    f"UPDATE opportunities SET {set_clause} WHERE canonical_key = ?",
                    [*[update_values[c] for c in update_cols], ckey],
                )
                updated += 1

            written_keys.append(ckey)

            if evaluation_model or evaluation_raw_json:
                model_label = evaluation_model or source_default or "writer"
                _insert_evaluation_on_conn(
                    conn,
                    eval_cols,
                    p,
                    model_name=model_label,
                    raw_json=evaluation_raw_json,
                    now_iso=now_iso,
                )

            if p["source_key"]:
                _upsert_source_observation_on_conn(conn, p, now_iso)

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return {
        "inserted": inserted,
        "updated": updated,
        "skipped_suppressed": skipped_suppressed,
        "keys": written_keys,
    }


def _normalize_status_label(status: str) -> str:
    raw = str(status or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    mapping = {
        "active": "Active",
        "done": "Done",
        "applied": "Applied",
        "completed": "Completed",
        "submitted": "Submitted",
        "review": "Review",
        "waiting": "Waiting",
        "delete": "Deleted",
        "deleted": "Deleted",
        "skip": "Skipped",
        "skipped": "Skipped",
        "dismiss": "Dismissed",
        "dismissed": "Dismissed",
    }
    return mapping.get(low, raw.title())


def update_opportunity_status(
    canonical_key: str | None = None,
    link: str | None = None,
    program_name: str | None = None,
    status: str = "",
    notes: str | None = None,
    archive_done: bool | None = None,
    suppress: bool = True,
    db_path: str | None = None,
    excel_path: str | None = None,
    project_excel: bool = False,
) -> dict[str, Any]:
    """Update status/notes/archive_done for an opportunity and optionally suppress & project."""
    target_db = db_path or config.PROCESSED_SQLITE_DB
    now_iso = _utc_now_iso()
    normalized_status = _normalize_status_label(status)

    conn = _connect(target_db)
    try:
        opp_cols = _table_columns(conn, "opportunities")
        arch_cols = _archive_column_names(opp_cols)
        has_notes = "notes" in opp_cols

        conn.execute("BEGIN IMMEDIATE")
        target_row = None

        if canonical_key:
            target_row = conn.execute(
                "SELECT * FROM opportunities WHERE canonical_key = ?",
                (str(canonical_key).strip(),),
            ).fetchone()
        if target_row is None and link:
            clean_link = str(link).strip()
            link_key = core_store.canonical_key_for_row(clean_link)
            target_row = conn.execute(
                "SELECT * FROM opportunities WHERE canonical_key = ? OR link = ? LIMIT 1",
                (link_key, clean_link),
            ).fetchone()
        if target_row is None and program_name:
            clean_name = str(program_name).strip()
            target_row = conn.execute(
                "SELECT * FROM opportunities WHERE LOWER(title) = LOWER(?) LIMIT 1",
                (clean_name,),
            ).fetchone()
        if target_row is None:
            raise LookupError("Target opportunity not found in store")

        target = dict(target_row)
        final_status = normalized_status or str(target.get("status") or "Active").strip() or "Active"
        status_low = final_status.lower()
        existing_arch = _read_archive_flag(target, opp_cols)

        if archive_done is None:
            if status_low in DONE_STATUSES:
                final_arch = 1
            elif status_low == "active":
                final_arch = 0
            else:
                final_arch = existing_arch
        else:
            final_arch = 1 if archive_done else 0

        updates: dict[str, Any] = {
            "status": final_status,
            "updated_at": now_iso,
        }
        for ac in arch_cols:
            updates[ac] = final_arch
        if has_notes and notes is not None:
            updates["notes"] = str(notes)

        set_clause = ", ".join(f"{c} = ?" for c in updates)
        conn.execute(
            f"UPDATE opportunities SET {set_clause} WHERE canonical_key = ?",
            [*updates.values(), target["canonical_key"]],
        )

        suppressed_count = 0
        if suppress and status_low in (DONE_STATUSES | DELETE_STATUSES):
            supp_keys = _collect_keys_from_row(target)
            suppressed_count = _mark_suppressed_on_conn(
                conn,
                supp_keys,
                reason=f"status_{status_low}",
                now_iso=now_iso,
                canonical_key=target["canonical_key"],
            )

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    projected = False
    if project_excel:
        projected = core_store.project_to_excel(excel_path=excel_path, db_path=target_db)

    return {
        "canonical_key": target["canonical_key"],
        "title": target.get("title", ""),
        "status": final_status,
        "notes": str(notes) if notes is not None else target.get("notes", ""),
        "archive_done": bool(final_arch),
        "archived": bool(final_arch),
        "suppressed": bool(suppress and status_low in (DONE_STATUSES | DELETE_STATUSES)),
        "suppressed_hashes_added": suppressed_count,
        "projected": projected,
    }


def clean_store(
    db_path: str | None = None,
    drop_expired: bool = True,
    archive_done_rows: bool = True,
    today: dt.date | None = None,
) -> dict[str, int]:
    """Canonical DB-native cleaning: archive Done/Applied rows and prune expired deadlines."""
    ref_today = today or dt.date.today()
    now_iso = _utc_now_iso()
    is_expired_fn = getattr(dates, "is_expired", None) or dates.is_deadline_expired

    archived_count = 0
    expired_removed = 0
    suppressed_entries: list[tuple[str, list[str], str]] = []

    conn = _connect(db_path)
    try:
        opp_cols = _table_columns(conn, "opportunities")
        arch_cols = _archive_column_names(opp_cols)
        primary_arch_col = arch_cols[0]

        conn.execute("BEGIN IMMEDIATE")
        total_before = int(conn.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0])

        active_rows = [
            dict(r)
            for r in conn.execute(
                f"SELECT * FROM opportunities WHERE {primary_arch_col} = 0 ORDER BY id ASC"
            ).fetchall()
        ]

        for row in active_rows:
            status_val = str(row.get("status") or "Active").strip()
            status_low = status_val.lower()
            ckey = _cell_str(row.get("canonical_key"))
            norm_deadline = dates.normalize_deadline(
                row.get("deadline", ""), reference_date=ref_today
            )

            if status_low in DELETE_STATUSES:
                expired_removed += 1
                suppressed_entries.append(("deleted", _collect_keys_from_row(row), ckey))
                conn.execute("DELETE FROM opportunities WHERE id = ?", (row["id"],))
                continue

            if archive_done_rows and status_low in DONE_STATUSES:
                archived_count += 1
                suppressed_entries.append(("archived_done", _collect_keys_from_row(row), ckey))
                set_parts = [f"{ac} = ?" for ac in arch_cols] + ["deadline = ?", "updated_at = ?"]
                params = [1 for _ in arch_cols] + [norm_deadline, now_iso, row["id"]]
                conn.execute(
                    f"UPDATE opportunities SET {', '.join(set_parts)} WHERE id = ?",
                    params,
                )
                continue

            if status_low in PRESERVED_ON_EXPIRY_STATUSES:
                if norm_deadline != row.get("deadline"):
                    conn.execute(
                        "UPDATE opportunities SET deadline = ?, updated_at = ? WHERE id = ?",
                        (norm_deadline, now_iso, row["id"]),
                    )
                continue

            if drop_expired and is_expired_fn(norm_deadline, today=ref_today):
                expired_removed += 1
                suppressed_entries.append(("expired", _collect_keys_from_row(row), ckey))
                conn.execute("DELETE FROM opportunities WHERE id = ?", (row["id"],))
                continue

            if norm_deadline != row.get("deadline"):
                conn.execute(
                    "UPDATE opportunities SET deadline = ?, updated_at = ? WHERE id = ?",
                    (norm_deadline, now_iso, row["id"]),
                )

        for reason, keys, ckey in suppressed_entries:
            if keys:
                _mark_suppressed_on_conn(
                    conn,
                    keys,
                    reason=reason,
                    now_iso=now_iso,
                    canonical_key=ckey,
                )

        total_after = int(conn.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0])
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return {
        "total_before": total_before,
        "archived": archived_count,
        "expired_removed": expired_removed,
        "total_after": total_after,
    }


def promote_inline_markers(db_path: str | None = None) -> int:
    """Promote legacy Category/Action Items DELETE or DONE markers to canonical status."""
    updated_count = 0
    conn = _connect(db_path)
    try:
        opp_cols = _table_columns(conn, "opportunities")
        arch_col = _archive_column_names(opp_cols)[0]
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            f"SELECT id, status, category, action_items FROM opportunities WHERE {arch_col} = 0"
        ).fetchall()
        now_iso = _utc_now_iso()
        for row in rows:
            status_val = _cell_str(row["status"]) or "Active"
            status_low = status_val.lower()
            cat_val = _cell_str(row["category"])
            action_val = _cell_str(row["action_items"])

            is_deleted = (
                bool(_RE_DELETE_CMD.search(status_val))
                or bool(_RE_DELETE_CMD.search(cat_val))
                or action_val.lower() in _ACTION_DELETE_EXACT
                or bool(_RE_DELETE_ACTION.search(action_val))
            )
            if is_deleted and status_low not in DELETE_STATUSES:
                conn.execute(
                    "UPDATE opportunities SET status = ?, updated_at = ? WHERE id = ?",
                    ("Deleted", now_iso, row["id"]),
                )
                updated_count += 1
                continue

            is_done = (
                status_low in DONE_STATUSES
                or bool(_RE_DONE_CMD.search(cat_val))
                or action_val.lower() in _ACTION_DONE_EXACT
                or bool(_RE_DONE_ACTION.search(action_val))
            )
            if is_done and status_low not in DONE_STATUSES:
                target_status = (
                    "Applied"
                    if ("APPLIED" in cat_val.upper() or "APPLIED" in action_val.upper())
                    else "Done"
                )
                conn.execute(
                    "UPDATE opportunities SET status = ?, updated_at = ? WHERE id = ?",
                    (target_status, now_iso, row["id"]),
                )
                updated_count += 1
        conn.commit()
        return updated_count
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def remove_red_opportunities(db_path: str | None = None) -> int:
    """Remove low-score (<50 or Category='Red') active rows and record suppressed hashes."""
    conn = _connect(db_path)
    removed = 0
    now_iso = _utc_now_iso()
    try:
        opp_cols = _table_columns(conn, "opportunities")
        arch_col = _archive_column_names(opp_cols)[0]
        conn.execute("BEGIN IMMEDIATE")
        active_rows = [
            dict(r)
            for r in conn.execute(
                f"SELECT * FROM opportunities WHERE {arch_col} = 0 ORDER BY id ASC"
            ).fetchall()
        ]
        for row in active_rows:
            status_val = _cell_str(row.get("status")) or "Active"
            if status_val.lower() in PRESERVED_ON_EXPIRY_STATUSES:
                continue
            score_val = _parse_int_score(row.get("match_score"))
            cat_val = _cell_str(row.get("category"))
            is_red = (score_val is not None and score_val < 50) or (cat_val.lower() == "red")
            if not is_red:
                continue
            removed += 1
            keys = list(identity.collect_opportunity_keys(row))
            for extra in (_cell_str(row.get("link")), _cell_str(row.get("title"))):
                if extra and extra not in keys:
                    keys.append(extra)
            if keys:
                _mark_suppressed_on_conn(
                    conn,
                    keys,
                    reason="red",
                    now_iso=now_iso,
                    canonical_key=_cell_str(row.get("canonical_key")),
                )
            conn.execute("DELETE FROM opportunities WHERE id = ?", (row["id"],))
        conn.commit()
        return removed
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def record_raw_document(
    canonical_key: str,
    source_key: str = "",
    url: str = "",
    raw_text: str = "",
    content_hash: str = "",
    fetched_at: str | None = None,
    db_path: str | None = None,
) -> int:
    """Persist a raw fetched document snapshot and return its row id."""
    now_iso = _utc_now_iso()
    fetched = fetched_at or now_iso
    text_val = str(raw_text or "")
    hash_val = str(content_hash or "").strip()
    if not hash_val and text_val:
        hash_val = hashlib.sha256(text_val.encode("utf-8")).hexdigest()

    conn = _connect(db_path)
    try:
        cols = _table_columns(conn, "raw_documents")
        conn.execute("BEGIN IMMEDIATE")
        col_values: dict[str, Any] = {
            "canonical_key": str(canonical_key or "").strip(),
            "source_key": str(source_key or "").strip(),
            "url": str(url or "").strip(),
            "raw_text": text_val,
            "content_hash": hash_val,
            "fetched_at": fetched,
            "created_at": now_iso,
        }
        insert_cols = [c for c in col_values if c in cols]
        placeholders = ",".join("?" for _ in insert_cols)
        try:
            cur = conn.execute(
                f"INSERT INTO raw_documents ({', '.join(insert_cols)}) VALUES ({placeholders})",
                [col_values[c] for c in insert_cols],
            )
            row_id = int(cur.lastrowid)
        except sqlite3.IntegrityError:
            existing = conn.execute(
                """
                SELECT id FROM raw_documents
                WHERE canonical_key = ? AND source_key = ? AND content_hash = ?
                ORDER BY id DESC LIMIT 1
                """,
                (col_values["canonical_key"], col_values["source_key"], hash_val),
            ).fetchone()
            if existing is None:
                raise
            row_id = int(existing[0])
        conn.commit()
        return row_id
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def upsert_profile(
    profile_id: str,
    name: str,
    profile_text: str,
    constraints_json: str | dict[str, Any] = "{}",
    db_path: str | None = None,
) -> None:
    """Create or update an applicant profile record."""
    now_iso = _utc_now_iso()
    constraints_str = (
        json.dumps(constraints_json, ensure_ascii=False)
        if isinstance(constraints_json, (dict, list))
        else str(constraints_json or "{}")
    )

    conn = _connect(db_path)
    try:
        cols = _table_columns(conn, "profiles")
        pk_col = "profile_id" if "profile_id" in cols else "id"
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            f"SELECT 1 FROM profiles WHERE {pk_col} = ?",
            (profile_id,),
        ).fetchone()
        if existing is None:
            col_values: dict[str, Any] = {
                pk_col: profile_id,
                "name": str(name or ""),
                "profile_text": str(profile_text or ""),
                "constraints_json": constraints_str,
                "created_at": now_iso,
                "updated_at": now_iso,
            }
            insert_cols = [c for c in col_values if c in cols]
            placeholders = ",".join("?" for _ in insert_cols)
            conn.execute(
                f"INSERT INTO profiles ({', '.join(insert_cols)}) VALUES ({placeholders})",
                [col_values[c] for c in insert_cols],
            )
        else:
            update_values: dict[str, Any] = {
                "name": str(name or ""),
                "profile_text": str(profile_text or ""),
                "constraints_json": constraints_str,
                "updated_at": now_iso,
            }
            update_cols = [c for c in update_values if c in cols]
            set_clause = ", ".join(f"{c} = ?" for c in update_cols)
            conn.execute(
                f"UPDATE profiles SET {set_clause} WHERE {pk_col} = ?",
                [*[update_values[c] for c in update_cols], profile_id],
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def upsert_application(
    canonical_key: str,
    status: str,
    applied_at: str | None = None,
    notes: str = "",
    db_path: str | None = None,
) -> None:
    """Create or update an application tracking record keyed by canonical_key."""
    now_iso = _utc_now_iso()
    norm_status = _normalize_status_label(status) or str(status or "").strip()
    applied_val = (
        str(applied_at)
        if applied_at is not None
        else (now_iso if norm_status.lower() in {"applied", "submitted"} else "")
    )
    ckey = str(canonical_key or "").strip()

    conn = _connect(db_path)
    try:
        cols = _table_columns(conn, "applications")
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT * FROM applications WHERE canonical_key = ?",
            (ckey,),
        ).fetchone()
        if existing is None:
            col_values: dict[str, Any] = {
                "canonical_key": ckey,
                "status": norm_status,
                "applied_at": applied_val,
                "notes": str(notes or ""),
                "created_at": now_iso,
                "updated_at": now_iso,
            }
            insert_cols = [c for c in col_values if c in cols]
            placeholders = ",".join("?" for _ in insert_cols)
            conn.execute(
                f"INSERT INTO applications ({', '.join(insert_cols)}) VALUES ({placeholders})",
                [col_values[c] for c in insert_cols],
            )
        else:
            existing_dict = dict(existing)
            final_applied = applied_val or existing_dict.get("applied_at", "")
            update_values: dict[str, Any] = {
                "status": norm_status,
                "applied_at": final_applied,
                "notes": str(notes) if notes else existing_dict.get("notes", ""),
                "updated_at": now_iso,
            }
            update_cols = [c for c in update_values if c in cols]
            set_clause = ", ".join(f"{c} = ?" for c in update_cols)
            conn.execute(
                f"UPDATE applications SET {set_clause} WHERE canonical_key = ?",
                [*[update_values[c] for c in update_cols], ckey],
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def sync_sources(
    sources: dict[str, dict[str, Any]] | list[dict[str, Any]],
    db_path: str | None = None,
) -> int:
    """Upsert source registry entries using the canonical store."""
    if not sources:
        return 0
    if isinstance(sources, list):
        mapping: dict[str, dict[str, Any]] = {}
        for item in sources:
            if isinstance(item, dict) and item.get("key"):
                mapping[str(item["key"])] = item
    else:
        mapping = sources
    target_db = db_path or config.PROCESSED_SQLITE_DB
    conn = _connect(target_db)
    conn.close()
    return core_store.sync_sources(mapping, db_path=target_db)


def record_source_observations(
    observations: list[dict[str, Any]],
    db_path: str | None = None,
) -> int:
    """Record per-source observations using the canonical store."""
    if not observations:
        return 0
    target_db = db_path or config.PROCESSED_SQLITE_DB
    conn = _connect(target_db)
    conn.close()
    return core_store.record_source_observations(observations, db_path=target_db)
