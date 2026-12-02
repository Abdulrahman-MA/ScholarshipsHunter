from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sqlite3
import sys
from typing import Any

if not __package__:
    _STORE_DIR = os.path.dirname(os.path.abspath(__file__))
    _REPO_ROOT = os.path.dirname(os.path.dirname(_STORE_DIR))
    sys.path[:] = [
        p
        for p in sys.path
        if os.path.normcase(os.path.abspath(p or ".")) != os.path.normcase(_STORE_DIR)
    ]
    if _REPO_ROOT not in sys.path:
        sys.path.insert(0, _REPO_ROOT)

import pandas as pd

from src.core import config
from src.core import dates
from src.core import queue_store
from src.core import store as core_store
from src.store import writer

DONE_STATUSES = {"done", "applied", "completed", "submitted"}
DELETE_STATUSES = {"delete", "deleted", "skip", "skipped", "dismiss", "dismissed"}

_HEADER_SYNONYMS: dict[str, tuple[str, ...]] = {
    "canonical_key": ("canonical_key", "canonical key"),
    "category": ("category", "match tier", "tier", "priority"),
    "title": ("title", "program name", "program", "opportunity title", "name"),
    "opp_type": ("type", "opp_type", "opportunity type", "program type"),
    "deadline": ("deadline", "application deadline", "due date"),
    "funding": ("funding", "funding type", "funding status"),
    "fields": ("fields", "fields of study", "field", "eligibility", "disciplines", "discipline"),
    "link": ("link", "url", "application link", "official url"),
    "action_items": ("action items", "action_items", "required docs", "required documents", "action"),
    "institution_country": ("institution/country", "institution_country"),
    "institution": ("institution", "university", "organization", "host institution"),
    "country": ("country", "location"),
    "scraped_date": ("scraped date", "scraped_date", "date scraped", "observed date"),
    "web_source": ("web source", "web_source", "source", "portal"),
    "match_score": ("match score", "match_score", "score"),
    "ai_rationale": ("ai rationale", "ai_rationale", "why fit", "rationale", "fit reason"),
    "deep_checked": ("deep checked", "deep_checked"),
    "status": ("status",),
    "notes": ("notes", "note"),
    "archive_done": ("archive_done", "archived"),
}

_SCHOLARSHIP_INDICATOR_KEYS = {
    "title",
    "program name",
    "program",
    "opportunity title",
    "link",
    "url",
    "application link",
    "deadline",
    "match score",
    "match tier",
    "category",
    "funding",
    "funding type",
    "institution",
    "institution/country",
    "why fit",
    "ai rationale",
}


def _norm_header(name: Any) -> str:
    s = re.sub(r"[\s_]+", " ", str(name or "").strip().lower())
    return s


def _is_scholarship_sheet(columns: Any) -> bool:
    norm_cols = {_norm_header(c) for c in columns}
    if any(k in norm_cols for k in ("title", "program name", "opportunity title", "link", "application link")):
        return True
    return len(norm_cols & _SCHOLARSHIP_INDICATOR_KEYS) >= 2


def _build_col_lookup(raw: dict[str, Any]) -> dict[str, Any]:
    lookup: dict[str, Any] = {}
    for k, v in raw.items():
        nk = _norm_header(k)
        if nk and nk not in lookup:
            lookup[nk] = v
    return lookup


def _pick_field(lookup: dict[str, Any], *aliases: str) -> str:
    for alias in aliases:
        nk = _norm_header(alias)
        if nk in lookup:
            val = writer._cell_str(lookup[nk])
            if val:
                return val
    return ""


def _is_archive_sheet(sheet_name: str) -> bool:
    low = sheet_name.strip().lower()
    return low == "archive_done_applied" or "archive" in low


def _normalize_legacy_row(
    raw: dict[str, Any],
    sheet_name: str,
    today: dt.date,
) -> dict[str, Any] | None:
    lookup = _build_col_lookup(raw)
    title = _pick_field(lookup, *_HEADER_SYNONYMS["title"])
    link = _pick_field(lookup, *_HEADER_SYNONYMS["link"])
    if not title and not link:
        return None

    inst_combined = _pick_field(lookup, *_HEADER_SYNONYMS["institution_country"])
    if not inst_combined:
        inst_part = _pick_field(lookup, *_HEADER_SYNONYMS["institution"])
        country_part = _pick_field(lookup, *_HEADER_SYNONYMS["country"])
        if inst_part and country_part and country_part.lower() not in inst_part.lower():
            inst_combined = f"{inst_part}, {country_part}"
        else:
            inst_combined = inst_part or country_part

    ckey = _pick_field(lookup, *_HEADER_SYNONYMS["canonical_key"]) or core_store.canonical_key_for_row(
        link, title, inst_combined
    )
    if not ckey or ckey == "nolink::::":
        return None

    score = writer._parse_int_score(_pick_field(lookup, *_HEADER_SYNONYMS["match_score"]))
    category = _pick_field(lookup, *_HEADER_SYNONYMS["category"])
    if not category and score is not None:
        category = "Green" if score >= 75 else ("Yellow" if score >= 50 else "Red")

    is_archive = _is_archive_sheet(sheet_name)
    raw_arch_str = _pick_field(lookup, *_HEADER_SYNONYMS["archive_done"]).lower()
    explicit_arch = raw_arch_str in ("1", "true", "yes")
    archive_done = 1 if (is_archive or explicit_arch) else 0

    raw_status = _pick_field(lookup, *_HEADER_SYNONYMS["status"])
    if not raw_status:
        status = "Done" if is_archive else "Active"
    else:
        status = writer._normalize_status_label(raw_status) or raw_status

    return {
        "canonical_key": ckey,
        "category": category,
        "title": title,
        "opp_type": _pick_field(lookup, *_HEADER_SYNONYMS["opp_type"]),
        "deadline": dates.normalize_deadline(
            _pick_field(lookup, *_HEADER_SYNONYMS["deadline"]), reference_date=today
        ),
        "funding": _pick_field(lookup, *_HEADER_SYNONYMS["funding"]),
        "fields": _pick_field(lookup, *_HEADER_SYNONYMS["fields"]),
        "link": link,
        "action_items": _pick_field(lookup, *_HEADER_SYNONYMS["action_items"]),
        "institution": inst_combined,
        "scraped_date": dates.normalize_scraped_date(
            _pick_field(lookup, *_HEADER_SYNONYMS["scraped_date"]), fallback=today
        ),
        "web_source": _pick_field(lookup, *_HEADER_SYNONYMS["web_source"]),
        "match_score": score,
        "ai_rationale": _pick_field(lookup, *_HEADER_SYNONYMS["ai_rationale"]),
        "deep_checked": _pick_field(lookup, *_HEADER_SYNONYMS["deep_checked"]),
        "status": status,
        "notes": _pick_field(lookup, *_HEADER_SYNONYMS["notes"]),
        "archive_done": archive_done,
        "archived": archive_done,
    }


def _read_input_sheets(input_path: str) -> list[tuple[str, pd.DataFrame]]:
    if not os.path.exists(input_path):
        raise FileNotFoundError(f"Input file not found: {input_path}")

    ext = os.path.splitext(input_path)[1].lower()
    if ext == ".csv":
        df = pd.read_csv(input_path, keep_default_na=False)
        return [("CSV", df)] if _is_scholarship_sheet(df.columns) else []

    abs_path = os.path.abspath(input_path)
    sheets: list[tuple[str, pd.DataFrame]] = []
    with queue_store.acquire_file_lock(abs_path + ".lock", timeout=30.0):
        with pd.ExcelFile(abs_path) as xf:
            for sheet_name in xf.sheet_names:
                df = pd.read_excel(xf, sheet_name=sheet_name, keep_default_na=False)
                if df.empty and not _is_scholarship_sheet(df.columns):
                    continue
                if _is_scholarship_sheet(df.columns):
                    sheets.append((sheet_name, df))
    return sheets


def _load_dry_run_snapshot(
    target_db: str,
) -> tuple[dict[str, dict[str, Any]], set[str], set[str], set[str], set[str], set[str]]:
    if not os.path.exists(target_db):
        opp_cols = {
            "canonical_key", "category", "title", "opp_type", "deadline", "funding",
            "fields", "link", "action_items", "institution", "scraped_date",
            "web_source", "match_score", "ai_rationale", "deep_checked", "status",
            "archived", "created_at", "updated_at",
        }
        eval_cols = {
            "canonical_key", "evaluator", "match_score", "category", "deadline",
            "funding", "ai_rationale", "action_items", "evaluated_at",
        }
        return {}, set(), set(), set(), opp_cols, eval_cols

    conn = sqlite3.connect(f"file:{os.path.abspath(target_db)}?mode=ro", uri=True, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        existing_opps: dict[str, dict[str, Any]] = {}
        existing_evals: set[str] = set()
        existing_proc: set[str] = set()
        existing_supp: set[str] = set()
        opp_cols: set[str] = set()
        eval_cols: set[str] = set()

        if writer._table_exists(conn, "opportunities"):
            opp_cols = writer._table_columns(conn, "opportunities")
            for row in conn.execute("SELECT * FROM opportunities").fetchall():
                d = dict(row)
                existing_opps[d["canonical_key"]] = d

        if writer._table_exists(conn, "evaluations"):
            eval_cols = writer._table_columns(conn, "evaluations")
            conds = []
            if "model_name" in eval_cols:
                conds.append("model_name = 'legacy_import'")
            if "evaluator" in eval_cols:
                conds.append("evaluator = 'legacy_import'")
            if conds:
                for row in conn.execute(
                    f"SELECT DISTINCT canonical_key FROM evaluations WHERE {' OR '.join(conds)}"
                ).fetchall():
                    existing_evals.add(str(row[0]))

        if writer._table_exists(conn, "processed_hashes"):
            existing_proc = {
                str(r[0]) for r in conn.execute("SELECT hash FROM processed_hashes").fetchall()
            }

        if writer._table_exists(conn, "suppressed_hashes"):
            existing_supp = {
                str(r[0]) for r in conn.execute("SELECT hash FROM suppressed_hashes").fetchall()
            }

        return existing_opps, existing_evals, existing_proc, existing_supp, opp_cols, eval_cols
    finally:
        conn.close()


def _merge_with_existing(
    existing: dict[str, Any],
    incoming: dict[str, Any],
    opp_cols: set[str],
) -> tuple[dict[str, Any], bool]:
    arch_cols = writer._archive_column_names(opp_cols)
    existing_arch = writer._read_archive_flag(existing, opp_cols)
    final_arch = max(existing_arch, incoming["archive_done"])

    existing_status = str(existing.get("status") or "Active").strip() or "Active"
    incoming_status = incoming["status"]
    if existing_status.lower() in DONE_STATUSES or incoming_status.lower() not in DONE_STATUSES:
        final_status = existing_status
    else:
        final_status = incoming_status or existing_status

    merged: dict[str, Any] = {
        "category": existing.get("category") or incoming["category"],
        "title": existing.get("title") or incoming["title"],
        "opp_type": existing.get("opp_type") or incoming["opp_type"],
        "deadline": (
            existing.get("deadline")
            if existing.get("deadline") not in ("", None, "Unspecified")
            else incoming["deadline"]
        ),
        "funding": existing.get("funding") or incoming["funding"],
        "fields": existing.get("fields") or incoming["fields"],
        "link": existing.get("link") or incoming["link"],
        "action_items": existing.get("action_items") or incoming["action_items"],
        "institution": existing.get("institution") or incoming["institution"],
        "scraped_date": existing.get("scraped_date") or incoming["scraped_date"],
        "web_source": existing.get("web_source") or incoming["web_source"],
        "match_score": (
            existing.get("match_score")
            if existing.get("match_score") is not None
            else incoming["match_score"]
        ),
        "ai_rationale": existing.get("ai_rationale") or incoming["ai_rationale"],
        "deep_checked": existing.get("deep_checked") or incoming["deep_checked"],
        "status": final_status,
    }
    for ac in arch_cols:
        merged[ac] = final_arch
    if "notes" in opp_cols:
        merged["notes"] = existing.get("notes") or incoming["notes"]

    changed = any(merged[col] != existing.get(col) for col in merged if col in opp_cols)
    return merged, changed


def import_workbook(
    excel_path: str,
    db_path: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Losslessly and idempotently import multi-sheet .xlsx/.xlsm or .csv into SQLite."""
    target_db = db_path or config.PROCESSED_SQLITE_DB
    today = dt.date.today()
    now_iso = writer._utc_now_iso()

    sheets = _read_input_sheets(excel_path)
    sheets_read = [name for name, _ in sheets]

    normalized_rows: list[dict[str, Any]] = []
    for sheet_name, df in sheets:
        for rec in df.to_dict("records"):
            norm = _normalize_legacy_row(rec, sheet_name=sheet_name, today=today)
            if norm is not None:
                normalized_rows.append(norm)

    rows_read = len(normalized_rows)
    inserted = 0
    updated = 0
    skipped_existing = 0
    evaluations_created = 0
    hashes_seeded = 0

    if dry_run:
        (
            existing_opps,
            existing_evals,
            existing_proc,
            existing_supp,
            opp_cols,
            _eval_cols,
        ) = _load_dry_run_snapshot(target_db)
        conn = None
    else:
        conn = writer._connect(target_db)
        opp_cols = writer._table_columns(conn, "opportunities")
        eval_cols = writer._table_columns(conn, "evaluations")
        existing_opps = {}
        existing_evals = set()
        existing_proc = set()
        existing_supp = set()

    try:
        if conn is not None:
            conn.execute("BEGIN IMMEDIATE")
            for row in conn.execute("SELECT * FROM opportunities").fetchall():
                d = dict(row)
                existing_opps[d["canonical_key"]] = d

            conds = []
            if "model_name" in eval_cols:
                conds.append("model_name = 'legacy_import'")
            if "evaluator" in eval_cols:
                conds.append("evaluator = 'legacy_import'")
            if conds:
                for row in conn.execute(
                    f"SELECT DISTINCT canonical_key FROM evaluations WHERE {' OR '.join(conds)}"
                ).fetchall():
                    existing_evals.add(str(row[0]))

            existing_proc = {
                str(r[0]) for r in conn.execute("SELECT hash FROM processed_hashes").fetchall()
            }
            existing_supp = {
                str(r[0]) for r in conn.execute("SELECT hash FROM suppressed_hashes").fetchall()
            }

        arch_cols = writer._archive_column_names(opp_cols)
        has_notes = "notes" in opp_cols

        for p in normalized_rows:
            ckey = p["canonical_key"]
            existing = existing_opps.get(ckey)

            if existing is None:
                row_values: dict[str, Any] = {
                    "canonical_key": ckey,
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
                    row_values[ac] = p["archive_done"]
                if has_notes:
                    row_values["notes"] = p["notes"]

                if conn is not None:
                    insert_cols = [c for c in row_values if c in opp_cols]
                    placeholders = ",".join("?" for _ in insert_cols)
                    conn.execute(
                        f"INSERT INTO opportunities ({', '.join(insert_cols)}) VALUES ({placeholders})",
                        [row_values[c] for c in insert_cols],
                    )
                existing_opps[ckey] = dict(row_values)
                inserted += 1
            else:
                merged, changed = _merge_with_existing(existing, p, opp_cols)
                if changed:
                    if conn is not None:
                        update_values = dict(merged)
                        update_values["updated_at"] = now_iso
                        update_cols = [c for c in update_values if c in opp_cols]
                        set_clause = ", ".join(f"{c} = ?" for c in update_cols)
                        conn.execute(
                            f"UPDATE opportunities SET {set_clause} WHERE canonical_key = ?",
                            [*[update_values[c] for c in update_cols], ckey],
                        )
                    existing.update(merged)
                    updated += 1
                else:
                    skipped_existing += 1

            if ckey not in existing_evals:
                if conn is not None:
                    writer._insert_evaluation_on_conn(
                        conn,
                        eval_cols,
                        p,
                        model_name="legacy_import",
                        raw_json="",
                        now_iso=now_iso,
                    )
                existing_evals.add(ckey)
                evaluations_created += 1

            supp_keys = writer._collect_keys_from_row(p)
            cand_hashes = queue_store._candidate_hashes(supp_keys)
            new_proc = [h for h in cand_hashes if h not in existing_proc]
            if new_proc:
                if conn is not None:
                    conn.executemany(
                        "INSERT OR IGNORE INTO processed_hashes (hash) VALUES (?)",
                        [(h,) for h in new_proc],
                    )
                existing_proc.update(new_proc)

            status_low = p["status"].lower()
            should_suppress = p["archive_done"] == 1 or status_low in (DONE_STATUSES | DELETE_STATUSES)
            new_supp: list[str] = []
            if should_suppress:
                new_supp = [h for h in cand_hashes if h not in existing_supp]
                if new_supp:
                    reason = "archived_done" if (p["archive_done"] == 1 or status_low in DONE_STATUSES) else f"status_{status_low}"
                    if conn is not None:
                        conn.executemany(
                            "INSERT OR REPLACE INTO suppressed_hashes (hash, reason, created_at) VALUES (?, ?, ?)",
                            [(h, reason, now_iso) for h in new_supp],
                        )
                    existing_supp.update(new_supp)

            hashes_seeded += len(set(new_proc) | set(new_supp))

        if conn is not None:
            conn.commit()
    except Exception:
        if conn is not None:
            conn.rollback()
        raise
    finally:
        if conn is not None:
            conn.close()

    return {
        "rows_read": rows_read,
        "inserted": inserted,
        "updated": updated,
        "skipped_existing": skipped_existing,
        "evaluations_created": evaluations_created,
        "hashes_seeded": hashes_seeded,
        "sheets_read": sheets_read,
        "dry_run": bool(dry_run),
    }


def build_parser() -> argparse.ArgumentParser:
    default_input = getattr(config, "EXCEL_FILE", None) or config.OUTPUT_EXCEL_FILE
    parser = argparse.ArgumentParser(
        description="Losslessly and idempotently import Excel/CSV trackers into the SQLite store."
    )
    parser.add_argument(
        "--input",
        default=default_input,
        help="Path to input .xlsx/.xlsm workbook or .csv file.",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Path to target SQLite database (defaults to config.PROCESSED_SQLITE_DB).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate import and report counts without modifying the database.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit summary metrics as JSON.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        stats = import_workbook(
            excel_path=args.input,
            db_path=args.db,
            dry_run=args.dry_run,
        )
    except Exception as exc:
        print(f"Import failed: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(stats, indent=2))
    else:
        print(
            f"Sheets: {', '.join(stats['sheets_read']) or '(none)'} | "
            f"Read: {stats['rows_read']} | Inserted: {stats['inserted']} | "
            f"Updated: {stats['updated']} | Skipped: {stats['skipped_existing']} | "
            f"Evals: {stats['evaluations_created']} | Hashes: {stats['hashes_seeded']} | "
            f"Dry-run: {stats['dry_run']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
