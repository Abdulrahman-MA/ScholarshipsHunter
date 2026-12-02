from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import threading
from collections import Counter
from pathlib import Path
from typing import Any

import pandas as pd

from src.core import config, dates, store
from src.store import identity, queue as store_queue, writer

REPO_ROOT = Path(__file__).resolve().parents[2]
TRACKER_PATH = REPO_ROOT / "scholarships_tracker.xlsx"
BACKLOG_PATH = REPO_ROOT / "data" / "scraped_backlog.json"
DLQ_PATH = REPO_ROOT / "data" / "dead_letter_queue.jsonl"
LAST_RUN_PATH = REPO_ROOT / "data" / "last_daily_run.txt"

EXCEL_FILE: str | None = None
DB_FILE: str | None = None
_DEFAULT_REPO_DB = os.path.normcase(os.path.abspath(config.PROCESSED_SQLITE_DB))
_CORE_STORE_MODULE = store

GREEN_MIN = 75
YELLOW_MIN = 50
MAX_ROWS = 2500
CLOSING_DAYS = 30
YIELD_DAYS = 7

COLUMN_MAP = {
    "Category": "category",
    "Title": "title",
    "Type": "type",
    "Deadline": "deadline",
    "Funding": "funding",
    "Fields": "fields",
    "Link": "link",
    "Action Items": "action_items",
    "Institution/Country": "institution",
    "Scraped Date": "scraped_date",
    "Web Source": "source",
    "Match Score": "score",
    "AI Rationale": "rationale",
    "Deep Checked": "deep_checked",
    "Status": "status",
}

_lock = threading.Lock()
_cache: dict[str, Any] = {"key": None, "df": None}

_LEVEL_PATTERNS = {
    "phd": r"\bph\.?\s?d\b|doctoral|doctorate",
    "masters": r"\bmasters?\b|\bmsc\b|\bm\.sc\b|postgraduate",
    "bachelor": r"bachelor|\bbsc\b|undergrad",
    "internship": r"intern|fellowship|research (?:stay|position)",
    "school": r"summer school|winter school|\bschool\b|course|workshop|diploma",
}


def _text(value: Any) -> str:
    if value is None or value is pd.NaT:
        return ""
    if isinstance(value, float) and math.isnan(value):
        return ""
    return str(value).strip()


def parse_deadline(raw: Any, reference_date: dt.date | None = None) -> dt.date | None:
    return dates.parse_deadline(raw, reference_date=reference_date)


def score_to_int(raw: Any) -> int | None:
    s = _text(raw).rstrip("%").strip()
    try:
        value = float(s)
    except ValueError:
        return None
    if math.isnan(value) or math.isinf(value):
        return None
    rounded = round(value)
    return int(rounded) if 0 <= rounded <= 100 else None


def tier_for(score: int | None) -> str | None:
    if score is None:
        return None
    if score >= GREEN_MIN:
        return "fit"
    if score >= YELLOW_MIN:
        return "maybe"
    return "no"


def _empty_frame() -> pd.DataFrame:
    return pd.DataFrame(columns=list(COLUMN_MAP))


def invalidate_cache() -> None:
    with _lock:
        _cache["key"] = None
        _cache["df"] = None


def _load_frame(path: Path) -> pd.DataFrame:
    try:
        st = path.stat()
    except FileNotFoundError:
        return _empty_frame()
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _lock:
        if _cache["key"] == key:
            return _cache["df"]
        df = pd.read_excel(path, keep_default_na=False)
        _cache["key"] = key
        _cache["df"] = df
        return df


def _is_canonical_tracker(resolved: Path) -> bool:
    return resolved == TRACKER_PATH and TRACKER_PATH == REPO_ROOT / "scholarships_tracker.xlsx"


def row_count(path: Path | None = None) -> int:
    resolved = Path(path) if path is not None else TRACKER_PATH
    if _is_canonical_tracker(resolved):
        store.bootstrap_from_excel_if_empty(excel_path=str(resolved))
        conn = store._connect()
        try:
            return int(conn.execute("SELECT COUNT(*) FROM opportunities WHERE archived = 0").fetchone()[0])
        finally:
            conn.close()
    return len(_load_frame(resolved))


def map_row(rec: dict, row_id: int, today: dt.date) -> dict:
    row: dict[str, Any] = {"id": row_id}
    for col, field in COLUMN_MAP.items():
        if field not in ("score",):
            row[field] = _text(rec.get(col, ""))
    if not row.get("status"):
        row["status"] = "Active"
    raw_deadline = rec.get("Deadline", "")
    row["deadline"] = dates.normalize_deadline(raw_deadline, reference_date=today) if _text(raw_deadline) else ""
    raw_scraped = rec.get("Scraped Date", "")
    row["scraped_date"] = dates.normalize_scraped_date(raw_scraped) if _text(raw_scraped) else ""
    deadline = parse_deadline(raw_deadline, reference_date=today)
    score = score_to_int(rec.get("Match Score", ""))
    row["deadline_iso"] = deadline.isoformat() if deadline else None
    row["days_left"] = (deadline - today).days if deadline else None
    row["expired"] = dates.is_deadline_expired(raw_deadline, today=today)
    row["score"] = score
    row["tier"] = tier_for(score)
    if store is not _CORE_STORE_MODULE and hasattr(store, "canonical_key_for_row"):
        row["canonical_key"] = store.canonical_key_for_row(
            row.get("link", ""), row.get("title", ""), row.get("institution", "")
        )
    else:
        row["canonical_key"] = identity.canonical_key_for_row(
            row.get("link", ""), row.get("title", ""), row.get("institution", "")
        )
    return row


def load_rows(path: Path | None = None, today: dt.date | None = None) -> list[dict]:
    today = today or dt.date.today()
    resolved = Path(path) if path is not None else TRACKER_PATH
    if _is_canonical_tracker(resolved):
        records = [
            (store._row_to_excel_dict(r), _text(r.get("canonical_key", "")))
            for r in store.list_opportunities(archived=False, bootstrap_excel=str(resolved))
        ]
    else:
        records = [(rec, "") for rec in _load_frame(resolved).to_dict("records")]
    rows = []
    for idx, (rec, ckey) in enumerate(records):
        row = map_row(rec, idx + 2, today)
        if ckey:
            row["canonical_key"] = ckey
        if row["title"] or row["link"]:
            rows.append(row)
    return rows


def levels_of(row: dict) -> set[str]:
    text = " ".join(row.get(k, "") for k in ("title", "type", "category", "fields")).lower()
    return {name for name, pat in _LEVEL_PATTERNS.items() if re.search(pat, text)}


def _matches(row: dict, f: dict[str, str]) -> bool:
    if f["q"]:
        hay = " ".join(row.get(k, "") for k in ("title", "institution", "fields", "category", "source")).lower()
        if f["q"].lower() not in hay:
            return False
    if f["tier"] and row["tier"] != f["tier"]:
        return False
    if f["funding"] and f["funding"].lower() not in row["funding"].lower():
        return False
    if f["level"] and f["level"].lower() not in levels_of(row):
        return False
    if f["status"] and (row.get("status") or "Active").lower() != f["status"].lower():
        return False
    if f["hide_stale"].lower() in ("1", "true", "yes") and row.get("expired"):
        return False
    return True


def _sorted(rows: list[dict], sort: str) -> list[dict]:
    if sort == "deadline":
        return sorted(rows, key=lambda r: (r["deadline_iso"] is None, r["deadline_iso"] or ""))
    if sort == "score":
        return sorted(rows, key=lambda r: (r["score"] is None, -(r["score"] or 0)))
    if sort == "newest":
        return sorted(rows, key=lambda r: r["scraped_date"] or "", reverse=True)
    return rows


def query(rows: list[dict], filters: dict | None = None) -> dict:
    raw = filters or {}
    f = {k: str(raw.get(k) or "").strip() for k in ("q", "tier", "funding", "level", "sort", "status", "hide_stale")}
    matched = _sorted([r for r in rows if _matches(r, f)], f["sort"])
    return {"total": len(matched), "rows": matched[:MAX_ROWS]}


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _backlog_count(path: Path) -> int:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return len(data) if isinstance(data, list) else 0
    except (OSError, ValueError):
        return 0


def _dlq_entries(path: Path) -> list[dict]:
    entries = []
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if isinstance(item, dict):
                    entries.append(item)
    except OSError:
        pass
    return entries


def source_yield(rows: list[dict], dlq_path: Path, today: dt.date) -> list[dict]:
    cutoff = today - dt.timedelta(days=YIELD_DAYS)
    counts: Counter = Counter()
    failed: Counter = Counter()
    for r in rows:
        d = parse_deadline(r["scraped_date"])
        if d and cutoff <= d <= today:
            counts[r["source"] or "Unknown"] += 1
    for entry in _dlq_entries(dlq_path):
        d = parse_deadline(str(entry.get("timestamp", ""))[:10])
        if d and cutoff <= d <= today:
            failed[str(entry.get("source") or "Unknown")] += 1
    names = set(counts) | set(failed)
    ordered = sorted(names, key=lambda s: (-counts[s], -failed[s], s))
    return [{"source": s, "count": counts[s], "failed": failed[s]} for s in ordered]


def _resolve_excel_path(excel_path: str | Path | None = None) -> str:
    target = (
        excel_path
        or globals().get("EXCEL_FILE")
        or getattr(config, "EXCEL_FILE", None)
        or str(TRACKER_PATH)
    )
    return os.path.abspath(str(target))


def _resolve_db_path(
    abs_excel: str | None = None,
    db_path: str | None = None,
) -> str:
    if db_path:
        return db_path
    mod_db = globals().get("DB_FILE")
    if mod_db:
        return mod_db
    cfg_db = getattr(config, "DB_FILE", None)
    if cfg_db:
        return cfg_db
    cfg_sqlite = config.PROCESSED_SQLITE_DB
    if os.path.normcase(os.path.abspath(cfg_sqlite)) != _DEFAULT_REPO_DB:
        return cfg_sqlite
    if abs_excel:
        default_excel = os.path.abspath(
            globals().get("EXCEL_FILE") or str(REPO_ROOT / "scholarships_tracker.xlsx")
        )
        if os.path.normcase(abs_excel) != os.path.normcase(default_excel):
            return os.path.join(os.path.dirname(abs_excel), "data", "processed_history.db")
    return cfg_sqlite


def queue_stats(db_path: str | None = None) -> dict[str, int]:
    """Return {status: count} breakdown across the SQLite ingest_queue."""
    target_db = _resolve_db_path(db_path=db_path)
    return store_queue.queue_stats(db_path=target_db)


def update_opportunity_status(
    canonical_key: str | None = None,
    link: str | None = None,
    program_name: str | None = None,
    status: str = "",
    notes: str | None = None,
    archive_done: bool | None = None,
    suppress: bool = True,
    db_path: str | None = None,
    excel_path: str | Path | None = None,
    project_excel: bool = True,
) -> dict[str, Any]:
    """Update status/notes/archive_done via writer and project to Excel."""
    abs_excel = _resolve_excel_path(excel_path)
    target_db = _resolve_db_path(abs_excel=abs_excel, db_path=db_path)

    if store is not _CORE_STORE_MODULE and hasattr(store, "update_opportunity_status"):
        res = store.update_opportunity_status(
            canonical_key=canonical_key,
            link=link,
            program_name=program_name,
            status=status,
            notes=notes,
            archive_done=archive_done,
            suppress=suppress,
            db_path=target_db,
            excel_path=abs_excel,
            project_excel=project_excel,
        )
    else:
        res = writer.update_opportunity_status(
            canonical_key=canonical_key,
            link=link,
            program_name=program_name,
            status=status,
            notes=notes,
            archive_done=archive_done,
            suppress=suppress,
            db_path=target_db,
            excel_path=abs_excel,
            project_excel=project_excel,
        )
    invalidate_cache()
    return res


update_status = update_opportunity_status


def overview(
    today: dt.date | None = None,
    tracker_path: Path | None = None,
    backlog_path: Path | None = None,
    dlq_path: Path | None = None,
    last_run_path: Path | None = None,
    db_path: str | None = None,
) -> dict:
    today = today or dt.date.today()
    resolved_tracker = (
        Path(tracker_path)
        if tracker_path is not None
        else (Path(EXCEL_FILE) if EXCEL_FILE else TRACKER_PATH)
    )
    rows = load_rows(resolved_tracker, today)
    tiers = Counter(r["tier"] for r in rows)
    closing = [
        r for r in rows
        if r["days_left"] is not None
        and 0 <= r["days_left"] <= CLOSING_DAYS
        and (r.get("status") or "Active").lower() != "done"
    ]
    closing.sort(key=lambda r: r["deadline_iso"])

    resolved_backlog = backlog_path if backlog_path is not None else BACKLOG_PATH
    json_backlog = _backlog_count(resolved_backlog)

    use_db_queue = bool(
        db_path
        or globals().get("DB_FILE")
        or getattr(config, "DB_FILE", None)
        or os.path.normcase(os.path.abspath(config.PROCESSED_SQLITE_DB)) != _DEFAULT_REPO_DB
        or (
            tracker_path is None
            and backlog_path is None
            and _is_canonical_tracker(resolved_tracker)
        )
    )
    q_stats = (
        queue_stats(db_path=_resolve_db_path(str(resolved_tracker), db_path=db_path))
        if use_db_queue
        else {}
    )
    if backlog_path is None and q_stats:
        backlog_total = max(
            json_backlog,
            int(q_stats.get("pending", 0)) + int(q_stats.get("leased", 0)),
        )
    else:
        backlog_total = json_backlog

    return {
        "total": len(rows),
        "fit": tiers["fit"],
        "maybe": tiers["maybe"],
        "no": tiers["no"],
        "stale": sum(1 for r in rows if r["expired"]),
        "backlog": backlog_total,
        "queue_stats": q_stats,
        "last_sweep": _read_text(last_run_path if last_run_path is not None else LAST_RUN_PATH) or None,
        "closing": closing,
        "yield": source_yield(rows, dlq_path if dlq_path is not None else DLQ_PATH, today),
    }
