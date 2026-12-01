from __future__ import annotations

import datetime as dt
import os
import sqlite3
from typing import Any

import pandas as pd

from . import config
from . import dates
from . import http_client
from . import queue_store

DONE_STATUSES = {"done", "applied", "completed", "submitted"}
VALID_ROW_STATUSES = {"active", "done", "applied", "completed", "submitted"}


def canonical_key_for_row(link: str, title: str = "", institution: str = "") -> str:
    """Return the single canonical identity key for an opportunity row."""
    clean_link = str(link or "").strip()
    if clean_link.lower().startswith(("http://", "https://")):
        return http_client.canonicalize_url(clean_link)
    clean_title = str(title or "").strip().lower()
    clean_inst = str(institution or "").strip().lower()
    return f"nolink::{clean_title}::{clean_inst}"


def _connect(db_path: str | None = None) -> sqlite3.Connection:
    path = db_path or config.PROCESSED_SQLITE_DB
    init_store(path)
    conn = sqlite3.connect(path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=30000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_store(db_path: str | None = None) -> None:
    """Ensure SQLite WAL canonical tables exist alongside dedup hash tables."""
    path = db_path or config.PROCESSED_SQLITE_DB
    queue_store.init_db(path)
    conn = sqlite3.connect(path, timeout=30.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=30000;")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS opportunities (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                canonical_key TEXT UNIQUE NOT NULL,
                category TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                opp_type TEXT NOT NULL DEFAULT '',
                deadline TEXT NOT NULL DEFAULT 'Unspecified',
                funding TEXT NOT NULL DEFAULT '',
                fields TEXT NOT NULL DEFAULT '',
                link TEXT NOT NULL DEFAULT '',
                action_items TEXT NOT NULL DEFAULT '',
                institution TEXT NOT NULL DEFAULT '',
                scraped_date TEXT NOT NULL DEFAULT '',
                web_source TEXT NOT NULL DEFAULT '',
                match_score INTEGER,
                ai_rationale TEXT NOT NULL DEFAULT '',
                deep_checked TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'Active',
                archived INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS evaluations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                canonical_key TEXT NOT NULL,
                evaluator TEXT NOT NULL,
                match_score INTEGER,
                category TEXT NOT NULL DEFAULT '',
                deadline TEXT NOT NULL DEFAULT '',
                funding TEXT NOT NULL DEFAULT '',
                ai_rationale TEXT NOT NULL DEFAULT '',
                action_items TEXT NOT NULL DEFAULT '',
                evaluated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ingest_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                canonical_key TEXT UNIQUE NOT NULL,
                link TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT '',
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                leased_by TEXT,
                leased_at TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_opportunities_archived ON opportunities (archived, status)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_evaluations_key ON evaluations (canonical_key, evaluated_at)"
        )
        conn.commit()
    finally:
        conn.close()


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
    target_db = db_path or config.PROCESSED_SQLITE_DB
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
    target_db = db_path or config.PROCESSED_SQLITE_DB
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
    target_db = db_path or config.PROCESSED_SQLITE_DB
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
    keys: list[str] = []
    link = str(row.get("link") or "").strip()
    title = str(row.get("title") or "").strip()
    inst = str(row.get("institution") or "").strip()
    source = str(row.get("web_source") or "").strip()
    ckey = str(row.get("canonical_key") or "").strip()
    for candidate in (ckey, link):
        if candidate and candidate.lower() not in ("unspecified", "nan", "none", "n/a"):
            keys.append(candidate)
            if candidate.lower().startswith(("http://", "https://")):
                keys.append(http_client.canonicalize_url(candidate))
    if title and title.lower() not in ("unspecified", "nan", "none", "n/a"):
        keys.append(title)
        keys.append(f"catch_{title}")
        if " at " in title:
            spec, school_part = title.split(" at ", 1)
            if inst:
                keys.append(f"gss::{inst}::{spec.strip()}")
            if school_part.strip():
                keys.append(f"gss::{school_part.strip()}::{spec.strip()}")
            if link:
                keys.append(f"gss_{title}_{link}")
        elif inst and "gradschoolshopper" in source.lower():
            keys.append(f"gss::{inst}::{title}")
        if ("hussain" in source.lower() or "italy" in source.lower() or "italy" in inst.lower()) and link:
            if inst:
                keys.append(f"Italy_Uni_{inst}_{link}")
                if inst.lower().endswith(", italy"):
                    keys.append(f"Italy_Uni_{inst[:-7].strip()}_{link}")
            if " - " in title:
                keys.append(f"Italy_Uni_{title.split(' - ', 1)[0].strip()}_{link}")
    deduped: list[str] = []
    seen: set[str] = set()
    for k in keys:
        if k and k not in seen:
            seen.add(k)
            deduped.append(k)
    return deduped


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

    target_db = db_path or config.PROCESSED_SQLITE_DB
    if bootstrap_excel:
        bootstrap_from_excel_if_empty(excel_path=bootstrap_excel, db_path=target_db)

    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    conn = _connect(target_db)
    suppressed_keys: list[str] = []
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
        conn.commit()
    finally:
        conn.close()

    if suppressed_keys:
        queue_store.mark_suppressed(
            suppressed_keys,
            reason=f"status_{normalized_status.lower()}",
            db_path=target_db,
        )

    return {
        "row_id": row_id,
        "canonical_key": target["canonical_key"],
        "title": target.get("title", ""),
        "status": normalized_status,
        "archived": bool(new_archived),
    }


def clean_store(
    remove_stale: bool = True,
    archive_done: bool = True,
    remove_red: bool = True,
    today: dt.date | None = None,
    db_path: str | None = None,
    bootstrap_excel: str | None = None,
) -> dict[str, int]:
    target_db = db_path or config.PROCESSED_SQLITE_DB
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
    suppressed: dict[str, list[str]] = {"deleted": [], "archived_done": [], "expired": [], "red": []}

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
            norm_deadline = dates.normalize_deadline(r.get("deadline", ""), reference_date=ref_today)

            if status_low in ("delete", "deleted", "skip", "skipped", "dismiss", "dismissed"):
                stats["removed_deleted"] += 1
                suppressed["deleted"].extend(_collect_keys_from_db_row(r))
                conn.execute("DELETE FROM opportunities WHERE id = ?", (r["id"],))
                continue

            if archive_done and status_low in DONE_STATUSES:
                stats["archived_done"] += 1
                suppressed["archived_done"].extend(_collect_keys_from_db_row(r))
                conn.execute(
                    "UPDATE opportunities SET archived = 1, deadline = ?, updated_at = ? WHERE id = ?",
                    (norm_deadline, now_iso, r["id"]),
                )
                continue

            if remove_stale and dates.is_deadline_expired(norm_deadline, today=ref_today):
                stats["removed_stale"] += 1
                suppressed["expired"].extend(_collect_keys_from_db_row(r))
                conn.execute("DELETE FROM opportunities WHERE id = ?", (r["id"],))
                continue

            is_red = (score is not None and int(score) < 50) or (cat_low == "red")
            if remove_red and is_red:
                stats["removed_red"] += 1
                suppressed["red"].extend(_collect_keys_from_db_row(r))
                conn.execute("DELETE FROM opportunities WHERE id = ?", (r["id"],))
                continue

            if norm_deadline != r.get("deadline"):
                conn.execute(
                    "UPDATE opportunities SET deadline = ?, updated_at = ? WHERE id = ?",
                    (norm_deadline, now_iso, r["id"]),
                )
            stats["kept"] += 1
        conn.commit()
    finally:
        conn.close()

    for reason, keys in suppressed.items():
        if keys:
            queue_store.mark_suppressed(keys, reason=reason, db_path=target_db)
    return stats


def project_to_excel(
    excel_path: str | None = None,
    db_path: str | None = None,
) -> bool:
    """Write SQLite canonical store to Excel projection (active sheet + Archive_Done_Applied)."""
    from . import exporter

    target_db = db_path or config.PROCESSED_SQLITE_DB
    target_excel = os.path.abspath(excel_path or config.OUTPUT_EXCEL_FILE)
    active_rows = list_opportunities(archived=False, db_path=target_db)
    archived_rows = list_opportunities(archived=True, db_path=target_db)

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
            except Exception:
                pass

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
            return True
        except PermissionError:
            return False
        finally:
            if os.path.exists(tmp_xlsx):
                try:
                    os.remove(tmp_xlsx)
                except OSError:
                    pass
