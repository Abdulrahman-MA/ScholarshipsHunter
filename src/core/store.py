from __future__ import annotations

import datetime as dt
import logging
import os
import sqlite3
import threading
from typing import Any

import pandas as pd

from . import config
from . import dates
from . import queue_store
from ..store import identity
from ..store import migrate
from ..store import queue

logger = logging.getLogger(__name__)

DONE_STATUSES = {"done", "applied", "completed", "submitted"}
VALID_ROW_STATUSES = {"active", "done", "applied", "completed", "submitted"}

_LAST_PROJECT_STATE = threading.local()


def reset_last_projected_rows() -> None:
    _LAST_PROJECT_STATE.rows = None


def get_last_projected_rows() -> int | None:
    return getattr(_LAST_PROJECT_STATE, "rows", None)


def _mark_suppressed_on_conn(
    conn: sqlite3.Connection,
    keys: list[str],
    reason: str,
    now_iso: str,
    canonical_key: str = "",
) -> None:
    hashes = queue_store._candidate_hashes(keys)
    if not hashes:
        return
    supp_cols = {
        str(r[1]) for r in conn.execute("PRAGMA table_info(suppressed_hashes)").fetchall()
    }
    if "canonical_key" in supp_cols:
        conn.executemany(
            "INSERT OR REPLACE INTO suppressed_hashes (hash, canonical_key, reason, created_at) VALUES (?, ?, ?, ?)",
            [(h, str(canonical_key or ""), reason, now_iso) for h in hashes],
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


def get_db_path(db_path: str | None = None) -> str:
    """Resolve the active SQLite database path."""
    return db_path or getattr(config, "DB_FILE", None) or config.PROCESSED_SQLITE_DB


def canonical_key_for_row(link: str, title: str = "", institution: str = "") -> str:
    """Return the single canonical identity key for an opportunity row."""
    return identity.canonical_key_for_row(link, title, institution)


def _connect(db_path: str | None = None) -> sqlite3.Connection:
    path = get_db_path(db_path)
    init_store(path)
    conn = sqlite3.connect(path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=30000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_store(db_path: str | None = None) -> None:
    """Ensure SQLite WAL canonical tables exist alongside dedup hash tables."""
    migrate.apply_migrations(get_db_path(db_path))


def _cell_str(val: Any) -> str:
    if val is None:
        return ""
    try:
        if pd.isna(val):
            return ""
    except (TypeError, ValueError):
        pass
    return str(val).strip()


def _parse_int_score(val: Any) -> int | None:
    s = _cell_str(val).rstrip("%").strip()
    if not s:
        return None
    try:
        return max(0, min(100, int(round(float(s)))))
    except ValueError:
        return None


def _row_to_excel_dict(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    r = dict(row)
    return {
        "Category": r.get("category", "") or "",
        "Title": r.get("title", "") or "",
        "Type": r.get("opp_type", "") or "",
        "Deadline": r.get("deadline", "") or "Unspecified",
        "Funding": r.get("funding", "") or "",
        "Fields": r.get("fields", "") or "",
        "Link": r.get("link", "") or "",
        "Action Items": r.get("action_items", "") or "",
        "Institution/Country": r.get("institution", "") or "",
        "Scraped Date": r.get("scraped_date", "") or "",
        "Web Source": r.get("web_source", "") or "",
        "Match Score": r.get("match_score") if r.get("match_score") is not None else "",
        "AI Rationale": r.get("ai_rationale", "") or "",
        "Deep Checked": r.get("deep_checked", "") or "",
        "Status": r.get("status", "Active") or "Active",
    }


def _normalize_row_payload(raw: dict[str, Any], today: dt.date) -> dict[str, Any]:
    link = _cell_str(raw.get("Link", raw.get("link", "")))
    title = _cell_str(raw.get("Title", raw.get("title", "")))
    inst = _cell_str(raw.get("Institution/Country", raw.get("institution", "")))
    ckey = _cell_str(raw.get("canonical_key", "")) or canonical_key_for_row(link, title, inst)
    score = _parse_int_score(raw.get("Match Score", raw.get("match_score")))
    category = _cell_str(raw.get("Category", raw.get("category", "")))
    if not category and score is not None:
        category = "Green" if score >= 75 else ("Yellow" if score >= 50 else "Red")
    status = _cell_str(raw.get("Status", raw.get("status", "Active"))) or "Active"
    return {
        "canonical_key": ckey,
        "category": category,
        "title": title,
        "opp_type": _cell_str(raw.get("Type", raw.get("opp_type", ""))),
        "deadline": dates.normalize_deadline(
            raw.get("Deadline", raw.get("deadline", "")), reference_date=today
        ),
        "funding": _cell_str(raw.get("Funding", raw.get("funding", ""))),
        "fields": _cell_str(raw.get("Fields", raw.get("fields", ""))),
        "link": link,
        "action_items": _cell_str(raw.get("Action Items", raw.get("action_items", ""))),
        "institution": inst,
        "scraped_date": dates.normalize_scraped_date(
            raw.get("Scraped Date", raw.get("scraped_date", "")), fallback=today
        ),
        "web_source": _cell_str(raw.get("Web Source", raw.get("web_source", ""))),
        "match_score": score,
        "ai_rationale": _cell_str(raw.get("AI Rationale", raw.get("ai_rationale", ""))),
        "deep_checked": _cell_str(raw.get("Deep Checked", raw.get("deep_checked", ""))),
        "status": status,
        "archived": 1 if raw.get("archived") else 0,
    }


def bootstrap_from_excel_if_empty(
    excel_path: str | None = None,
    db_path: str | None = None,
) -> int:
    """Losslessly import active + Archive_Done_Applied rows if opportunities table is empty."""
    target_db = get_db_path(db_path)
    target_excel = excel_path or config.OUTPUT_EXCEL_FILE
    init_store(target_db)

    conn = _connect(target_db)
    try:
        existing = conn.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0]
    finally:
        conn.close()
    if existing > 0 or not target_excel or not os.path.exists(target_excel):
        return 0

    today = dt.date.today()
    imported_rows: list[dict[str, Any]] = []
    with queue_store.acquire_file_lock(os.path.abspath(target_excel) + ".lock", timeout=30.0):
        if not os.path.exists(target_excel):
            return 0
        with pd.ExcelFile(target_excel) as xf:
            if not xf.sheet_names:
                return 0
            active_df = pd.read_excel(xf, sheet_name=xf.sheet_names[0], keep_default_na=False)
            for rec in active_df.to_dict("records"):
                if not (_cell_str(rec.get("Title")) or _cell_str(rec.get("Link"))):
                    continue
                payload = _normalize_row_payload(rec, today)
                payload["archived"] = 0
                imported_rows.append(payload)
            if "Archive_Done_Applied" in xf.sheet_names:
                arch_df = pd.read_excel(xf, sheet_name="Archive_Done_Applied", keep_default_na=False)
                for rec in arch_df.to_dict("records"):
                    if not (_cell_str(rec.get("Title")) or _cell_str(rec.get("Link"))):
                        continue
                    payload = _normalize_row_payload(rec, today)
                    payload["archived"] = 1
                    imported_rows.append(payload)

    if not imported_rows:
        return 0
    return upsert_opportunities(
        imported_rows,
        replace_keys=None,
        evaluator="excel_bootstrap",
        db_path=target_db,
        bootstrap_excel=None,
    )


def upsert_opportunities(
    rows: list[dict[str, Any]],
    replace_keys: set[str] | list[str] | None = None,
    allow_overwrite: bool = False,
    evaluator: str = "matcher",
    db_path: str | None = None,
    bootstrap_excel: str | None = None,
) -> int:
    """Persist opportunities transactionally in SQLite WAL and append evaluation history."""
    if not rows:
        return 0
    target_db = get_db_path(db_path)
    if bootstrap_excel:
        bootstrap_from_excel_if_empty(excel_path=bootstrap_excel, db_path=target_db)

    today = dt.date.today()
    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    replace_set = {
        canonical_key_for_row(k) if str(k).lower().startswith(("http://", "https://")) else str(k).strip()
        for k in (replace_keys or [])
        if str(k or "").strip()
    }

    conn = _connect(target_db)
    written = 0
    try:
        conn.execute("BEGIN IMMEDIATE")
        for raw in rows:
            p = _normalize_row_payload(raw, today)
            if not p["title"] and not p["link"]:
                continue
            existing = conn.execute(
                "SELECT id FROM opportunities WHERE canonical_key = ?",
                (p["canonical_key"],),
            ).fetchone()
            should_replace = allow_overwrite or (p["canonical_key"] in replace_set)
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO opportunities (
                        canonical_key, category, title, opp_type, deadline, funding, fields,
                        link, action_items, institution, scraped_date, web_source,
                        match_score, ai_rationale, deep_checked, status, archived,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        p["canonical_key"],
                        p["category"],
                        p["title"],
                        p["opp_type"],
                        p["deadline"],
                        p["funding"],
                        p["fields"],
                        p["link"],
                        p["action_items"],
                        p["institution"],
                        p["scraped_date"],
                        p["web_source"],
                        p["match_score"],
                        p["ai_rationale"],
                        p["deep_checked"],
                        p["status"],
                        p["archived"],
                        now_iso,
                        now_iso,
                    ),
                )
                written += 1
            elif should_replace:
                conn.execute(
                    """
                    UPDATE opportunities SET
                        category = ?, title = ?, opp_type = ?, deadline = ?, funding = ?,
                        fields = ?, link = ?, action_items = ?, institution = ?,
                        scraped_date = ?, web_source = ?, match_score = ?, ai_rationale = ?,
                        deep_checked = ?, status = ?, archived = ?, updated_at = ?
                    WHERE canonical_key = ?
                    """,
                    (
                        p["category"],
                        p["title"],
                        p["opp_type"],
                        p["deadline"],
                        p["funding"],
                        p["fields"],
                        p["link"],
                        p["action_items"],
                        p["institution"],
                        p["scraped_date"],
                        p["web_source"],
                        p["match_score"],
                        p["ai_rationale"],
                        p["deep_checked"],
                        p["status"],
                        p["archived"],
                        now_iso,
                        p["canonical_key"],
                    ),
                )
                written += 1

            if existing is None or should_replace:
                conn.execute(
                    """
                    INSERT INTO evaluations (
                        canonical_key, evaluator, match_score, category, deadline,
                        funding, ai_rationale, action_items, evaluated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        p["canonical_key"],
                        evaluator,
                        p["match_score"],
                        p["category"],
                        p["deadline"],
                        p["funding"],
                        p["ai_rationale"],
                        p["action_items"],
                        now_iso,
                    ),
                )
        conn.commit()
    finally:
        conn.close()
    return written


def list_opportunities(
    archived: bool | None = False,
    db_path: str | None = None,
    bootstrap_excel: str | None = None,
) -> list[dict[str, Any]]:
    target_db = get_db_path(db_path)
    if bootstrap_excel:
        bootstrap_from_excel_if_empty(excel_path=bootstrap_excel, db_path=target_db)
    conn = _connect(target_db)
    try:
        if archived is None:
            cur = conn.execute("SELECT * FROM opportunities ORDER BY id ASC")
        else:
            cur = conn.execute(
                "SELECT * FROM opportunities WHERE archived = ? ORDER BY id ASC",
                (1 if archived else 0,),
            )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def _collect_keys_from_db_row(row: dict[str, Any]) -> list[str]:
    return identity.collect_opportunity_keys(row)


def update_opportunity_status(
    row_id: int | None,
    status: str,
    archive_done: bool = True,
    expected_key: str | None = None,
    db_path: str | None = None,
    bootstrap_excel: str | None = None,
) -> dict[str, Any]:
    raw_status = str(status or "").strip()
    if raw_status.lower() not in VALID_ROW_STATUSES:
        raise ValueError(f"Unsupported status: {status}")
    normalized_status = raw_status.title()

    target_db = get_db_path(db_path)
    if bootstrap_excel:
        bootstrap_from_excel_if_empty(excel_path=bootstrap_excel, db_path=target_db)

    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    conn = _connect(target_db)
    try:
        conn.execute("BEGIN IMMEDIATE")
        target: dict[str, Any] | None = None
        if expected_key:
            row = conn.execute(
                "SELECT * FROM opportunities WHERE canonical_key = ?",
                (expected_key,),
            ).fetchone()
            if row is not None:
                target = dict(row)
        if target is None and row_id is not None:
            row_num = int(row_id)
            if row_num < 2:
                raise ValueError("row_id must be >= 2")
            active_rows = conn.execute(
                "SELECT * FROM opportunities WHERE archived = 0 ORDER BY id ASC"
            ).fetchall()
            idx = row_num - 2
            if idx < 0 or idx >= len(active_rows):
                raise IndexError(f"Row {row_num} out of bounds (total active rows: {len(active_rows)})")
            candidate = dict(active_rows[idx])
            if expected_key and candidate["canonical_key"] != expected_key:
                raise ValueError("Row changed concurrently; refresh and try again.")
            target = candidate
        if target is None:
            raise LookupError("Target opportunity not found in store")

        is_done = normalized_status.lower() in DONE_STATUSES
        new_archived = 1 if (archive_done and is_done) else (0 if normalized_status == "Active" else target["archived"])
        conn.execute(
            "UPDATE opportunities SET status = ?, archived = ?, updated_at = ? WHERE canonical_key = ?",
            (normalized_status, new_archived, now_iso, target["canonical_key"]),
        )
        if is_done:
            suppressed_keys = _collect_keys_from_db_row(target)
            _mark_suppressed_on_conn(
                conn,
                suppressed_keys,
                reason=f"status_{normalized_status.lower()}",
                now_iso=now_iso,
                canonical_key=str(target.get("canonical_key") or ""),
            )
        conn.commit()
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()

    return {
        "row_id": row_id,
        "canonical_key": target["canonical_key"],
        "title": target.get("title", ""),
        "status": normalized_status,
        "archived": bool(new_archived),
    }


mark_opportunity_status = update_opportunity_status


def clean_store(
    remove_stale: bool = True,
    archive_done: bool = True,
    remove_red: bool = True,
    today: dt.date | None = None,
    db_path: str | None = None,
    bootstrap_excel: str | None = None,
) -> dict[str, int]:
    target_db = get_db_path(db_path)
    if bootstrap_excel:
        bootstrap_from_excel_if_empty(excel_path=bootstrap_excel, db_path=target_db)

    ref_today = today or dt.date.today()
    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    stats = {
        "initial": 0,
        "kept": 0,
        "removed_stale": 0,
        "archived_done": 0,
        "removed_red": 0,
        "removed_deleted": 0,
        "deduped": 0,
    }
    suppressed_entries: list[tuple[str, list[str], str]] = []

    conn = _connect(target_db)
    try:
        conn.execute("BEGIN IMMEDIATE")
        active_rows = [
            dict(r)
            for r in conn.execute("SELECT * FROM opportunities WHERE archived = 0 ORDER BY id ASC").fetchall()
        ]
        stats["initial"] = len(active_rows)
        for r in active_rows:
            status_val = str(r.get("status") or "Active").strip()
            status_low = status_val.lower()
            cat_low = str(r.get("category") or "").strip().lower()
            score = r.get("match_score")
            ckey = str(r.get("canonical_key") or "")
            norm_deadline = dates.normalize_deadline(r.get("deadline", ""), reference_date=ref_today)

            if status_low in ("delete", "deleted", "skip", "skipped", "dismiss", "dismissed"):
                stats["removed_deleted"] += 1
                suppressed_entries.append(("deleted", _collect_keys_from_db_row(r), ckey))
                conn.execute("DELETE FROM opportunities WHERE id = ?", (r["id"],))
                continue

            if archive_done and status_low in DONE_STATUSES:
                stats["archived_done"] += 1
                suppressed_entries.append(("archived_done", _collect_keys_from_db_row(r), ckey))
                conn.execute(
                    "UPDATE opportunities SET archived = 1, deadline = ?, updated_at = ? WHERE id = ?",
                    (norm_deadline, now_iso, r["id"]),
                )
                continue

            if remove_stale and dates.is_deadline_expired(norm_deadline, today=ref_today):
                stats["removed_stale"] += 1
                suppressed_entries.append(("expired", _collect_keys_from_db_row(r), ckey))
                conn.execute("DELETE FROM opportunities WHERE id = ?", (r["id"],))
                continue

            is_red = (score is not None and int(score) < 50) or (cat_low == "red")
            if remove_red and is_red:
                stats["removed_red"] += 1
                suppressed_entries.append(("red", _collect_keys_from_db_row(r), ckey))
                conn.execute("DELETE FROM opportunities WHERE id = ?", (r["id"],))
                continue

            if norm_deadline != r.get("deadline"):
                conn.execute(
                    "UPDATE opportunities SET deadline = ?, updated_at = ? WHERE id = ?",
                    (norm_deadline, now_iso, r["id"]),
                )
            stats["kept"] += 1

        for reason, keys, ckey in suppressed_entries:
            if keys:
                _mark_suppressed_on_conn(
                    conn,
                    keys,
                    reason=reason,
                    now_iso=now_iso,
                    canonical_key=ckey,
                )
        conn.commit()
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()

    return stats


def project_to_excel(
    excel_path: str | None = None,
    db_path: str | None = None,
) -> bool:
    """Write SQLite canonical store to Excel projection (active sheet + Archive_Done_Applied)."""
    from . import exporter

    target_db = get_db_path(db_path)
    target_excel = os.path.abspath(excel_path or config.OUTPUT_EXCEL_FILE)
    conn = _connect(target_db)
    try:
        conn.execute("BEGIN DEFERRED")
        active_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM opportunities WHERE archived = 0 ORDER BY id ASC"
            ).fetchall()
        ]
        archived_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM opportunities WHERE archived = 1 ORDER BY id ASC"
            ).fetchall()
        ]
        conn.commit()
    finally:
        conn.close()

    cols = list(exporter.COLUMN_ORDER)
    active_df = pd.DataFrame([_row_to_excel_dict(r) for r in active_rows], columns=cols)
    arch_df = pd.DataFrame([_row_to_excel_dict(r) for r in archived_rows], columns=cols)

    out_dir = os.path.dirname(target_excel)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    with queue_store.acquire_file_lock(target_excel + ".lock", timeout=30.0):
        extra_sheets: list[dict[str, Any]] = []
        active_sheet_name = "Sheet1"
        had_archive = False
        if os.path.exists(target_excel):
            try:
                with pd.ExcelFile(target_excel) as xf:
                    if xf.sheet_names:
                        active_sheet_name = xf.sheet_names[0]
                    had_archive = "Archive_Done_Applied" in xf.sheet_names
                extra_sheets = [
                    s
                    for s in exporter._snapshot_extra_sheets(target_excel)
                    if s.get("title") != "Archive_Done_Applied"
                ]
            except Exception as exc:
                logger.warning(
                    "Failed to snapshot extra sheets from existing workbook %s: %s",
                    target_excel,
                    exc,
                )

        tmp_xlsx = target_excel + ".tmp.xlsx"
        try:
            with pd.ExcelWriter(tmp_xlsx, engine="openpyxl") as writer:
                active_df.to_excel(writer, sheet_name=active_sheet_name, index=False)
                if not arch_df.empty or had_archive:
                    arch_df.to_excel(writer, sheet_name="Archive_Done_Applied", index=False)
            if extra_sheets:
                exporter._restore_extra_sheets(tmp_xlsx, extra_sheets)
            exporter.apply_excel_formatting(tmp_xlsx)
            os.replace(tmp_xlsx, target_excel)
            _LAST_PROJECT_STATE.rows = len(active_rows) + len(archived_rows)
            return True
        except PermissionError:
            _LAST_PROJECT_STATE.rows = 0
            return False
        finally:
            if os.path.exists(tmp_xlsx):
                try:
                    os.remove(tmp_xlsx)
                except OSError:
                    pass


def _optional_float(val: Any) -> float | None:
    if val is None:
        return None
    s = _cell_str(val)
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _optional_int(val: Any) -> int | None:
    if val is None:
        return None
    s = _cell_str(val)
    if not s:
        return None
    try:
        return int(round(float(s)))
    except ValueError:
        return None


def sync_sources(
    portals_or_sources: dict[str, dict[str, Any]],
    db_path: str | None = None,
) -> int:
    """Upsert source/portal registry metadata into the sources table."""
    if not portals_or_sources:
        return 0
    target_db = get_db_path(db_path)
    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    conn = _connect(target_db)
    written = 0
    try:
        conn.execute("BEGIN IMMEDIATE")
        for dict_key, raw_cfg in portals_or_sources.items():
            if not isinstance(raw_cfg, dict):
                continue
            key = _cell_str(raw_cfg.get("key")) or _cell_str(dict_key)
            if not key:
                continue
            name = _cell_str(raw_cfg.get("name")) or key
            origin_type = _cell_str(raw_cfg.get("origin_type")) or "aggregator_portal"
            mode = _cell_str(raw_cfg.get("mode")) or "wp_rest"
            base_url = _cell_str(raw_cfg.get("base_url"))
            enabled = 1 if raw_cfg.get("enabled", True) else 0
            is_aggregator_host = 1 if raw_cfg.get("is_aggregator_host", False) else 0
            overlap_rate = _optional_float(raw_cfg.get("overlap_rate"))
            duplicate_of = _cell_str(raw_cfg.get("duplicate_of")) or None
            unique_qualified_yield = _optional_int(raw_cfg.get("unique_qualified_yield"))
            median_lag_days = _optional_float(raw_cfg.get("median_lag_days"))
            notes = _cell_str(raw_cfg.get("notes"))

            conn.execute(
                """
                INSERT INTO sources (
                    key, name, origin_type, mode, base_url, enabled, is_aggregator_host,
                    overlap_rate, duplicate_of, unique_qualified_yield, median_lag_days,
                    notes, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    name = excluded.name,
                    origin_type = excluded.origin_type,
                    mode = excluded.mode,
                    base_url = excluded.base_url,
                    enabled = excluded.enabled,
                    is_aggregator_host = excluded.is_aggregator_host,
                    overlap_rate = COALESCE(excluded.overlap_rate, sources.overlap_rate),
                    duplicate_of = COALESCE(excluded.duplicate_of, sources.duplicate_of),
                    unique_qualified_yield = COALESCE(
                        excluded.unique_qualified_yield, sources.unique_qualified_yield
                    ),
                    median_lag_days = COALESCE(excluded.median_lag_days, sources.median_lag_days),
                    notes = CASE WHEN excluded.notes != '' THEN excluded.notes ELSE sources.notes END,
                    updated_at = excluded.updated_at
                """,
                (
                    key,
                    name,
                    origin_type,
                    mode,
                    base_url,
                    enabled,
                    is_aggregator_host,
                    overlap_rate,
                    duplicate_of,
                    unique_qualified_yield,
                    median_lag_days,
                    notes,
                    now_iso,
                ),
            )
            written += 1
        conn.commit()
    finally:
        conn.close()
    return written


def list_sources(db_path: str | None = None) -> list[dict[str, Any]]:
    """Return all registered sources ordered by key."""
    target_db = get_db_path(db_path)
    conn = _connect(target_db)
    try:
        cur = conn.execute("SELECT * FROM sources ORDER BY key ASC")
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def record_source_observations(
    observations: list[dict[str, Any]],
    db_path: str | None = None,
) -> int:
    """Record per-source observations, inserting new rows and backfilling empty official_url/published_at."""
    if not observations:
        return 0
    target_db = get_db_path(db_path)
    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    conn = _connect(target_db)
    written = 0
    try:
        conn.execute("BEGIN IMMEDIATE")
        for obs in observations:
            if not isinstance(obs, dict):
                continue
            source_key = _cell_str(obs.get("source_key"))
            if not source_key:
                continue
            source_name = _cell_str(obs.get("source_name"))
            source_url = _cell_str(obs.get("source_url"))
            official_url = _cell_str(obs.get("official_url"))
            link = _cell_str(obs.get("link"))
            title = _cell_str(obs.get("title"))
            institution = _cell_str(obs.get("institution"))
            ckey = _cell_str(obs.get("canonical_key")) or canonical_key_for_row(
                link or official_url or source_url,
                title,
                institution,
            )
            if not ckey or ckey == "nolink::::":
                continue
            if not source_url and link:
                source_url = link
            published_at = _cell_str(obs.get("published_at"))
            observed_at = _cell_str(obs.get("observed_at")) or now_iso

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
                    (
                        ckey,
                        source_key,
                        source_name,
                        source_url,
                        official_url,
                        published_at,
                        observed_at,
                    ),
                )
                written += 1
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
                        (
                            new_official,
                            new_published,
                            new_source_name,
                            new_source_url,
                            existing["id"],
                        ),
                    )
                    written += 1
        conn.commit()
    finally:
        conn.close()
    return written


def list_source_observations(db_path: str | None = None) -> list[dict[str, Any]]:
    """Return all recorded source observations ordered by id."""
    target_db = get_db_path(db_path)
    conn = _connect(target_db)
    try:
        cur = conn.execute("SELECT * FROM source_observations ORDER BY id ASC")
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def enqueue_ingest_items(
    items: list[dict[str, Any]],
    db_path: str | None = None,
) -> int:
    """Enqueue pending items into ingest_queue, skipping processed/suppressed or existing keys."""
    if not items:
        return 0
    return queue.enqueue_items(items, db_path=get_db_path(db_path))["enqueued"]


def claim_ingest_batch(
    worker_id: str,
    limit: int = 20,
    lease_ttl_s: float = 300.0,
    db_path: str | None = None,
) -> list[dict[str, Any]]:
    """Atomically claim up to limit pending or expired-lease items from ingest_queue."""
    return queue.claim_batch(
        worker_id=worker_id,
        limit=limit,
        lease_seconds=lease_ttl_s,
        db_path=get_db_path(db_path),
    )


def heartbeat_ingest_lease(
    item_hashes: list[str],
    worker_id: str,
    lease_seconds: float | int = 300,
    db_path: str | None = None,
) -> int:
    """Extend active lease expiration for claimed ingest_queue items."""
    return queue.heartbeat_lease(
        item_hashes=item_hashes,
        worker_id=worker_id,
        lease_seconds=lease_seconds,
        db_path=get_db_path(db_path),
    )


def ack_ingest_items(
    canonical_keys: list[str],
    db_path: str | None = None,
) -> int:
    """Mark claimed ingest_queue rows as acked and clear their lease."""
    return queue.ack_items(
        item_hashes=canonical_keys,
        status="acked",
        db_path=get_db_path(db_path),
        record_processed=False,
    )


def fail_ingest_item(
    canonical_key: str,
    error: str = "",
    max_attempts: int = 3,
    db_path: str | None = None,
) -> str:
    """Mark a failed leased item as dead once attempts >= max_attempts, else requeue as pending."""
    return queue.fail_item(
        item_hash=canonical_key,
        error=error,
        requeue=True,
        max_attempts=max_attempts,
        db_path=get_db_path(db_path),
    )


def ingest_queue_stats(db_path: str | None = None) -> dict[str, int]:
    """Return {status: count} breakdown across ingest_queue."""
    return queue.queue_stats(db_path=get_db_path(db_path))
