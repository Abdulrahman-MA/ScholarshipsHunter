import argparse
import datetime as dt
import os
import re
import sqlite3
import sys
import pandas as pd

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from src.store import export_excel, identity, import_excel, writer

if __package__ and __package__.startswith("src."):
    from src.core import config
    from src.core import dates
    from src.core import queue_store
else:
    sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from core import config
    from core import dates
    from core import queue_store

EXCEL_FILE: str | None = None
DB_FILE: str | None = None
_DEFAULT_REPO_DB = os.path.normcase(os.path.abspath(config.PROCESSED_SQLITE_DB))

DONE_STATUSES = {"done", "applied", "completed", "submitted"}
DELETE_STATUSES = {"delete", "deleted", "skip", "skipped", "dismiss", "dismissed"}
VALID_ROW_STATUSES = {"active", "done", "applied", "completed", "submitted"}
RE_DELETE_CMD = re.compile(r"\b(DELETE|DELETED|SKIP|SKIPPED|DISMISS|DISMISSED)\b", re.IGNORECASE)
RE_DELETE_ACTION = re.compile(
    r"(?:\[(?:DELETE|SKIP|DISMISS)\]|^\s*(?:DELETE|DELETED|SKIP|SKIPPED|DISMISS|DISMISSED)\s*$)"
)
RE_DONE_CMD = re.compile(r"\b(DONE|APPLIED)\b", re.IGNORECASE)
RE_DONE_ACTION = re.compile(
    r"(?:\[(?:DONE|APPLIED)\]|^\s*(?:DONE|APPLIED)\s*$)"
)
ACTION_DELETE_EXACT = {"delete", "deleted", "skip", "skipped", "dismiss", "dismissed"}
ACTION_DONE_EXACT = {"done", "applied"}


def _resolve_excel_path(excel_path: str | None = None) -> str:
    target = (
        excel_path
        or globals().get("EXCEL_FILE")
        or getattr(config, "EXCEL_FILE", None)
        or config.OUTPUT_EXCEL_FILE
    )
    return os.path.abspath(target)


def _resolve_db_path(abs_excel: str, db_path: str | None = None) -> str:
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
    default_excel = os.path.abspath(
        globals().get("EXCEL_FILE") or getattr(config, "OUTPUT_EXCEL_FILE", "")
    )
    if default_excel and os.path.normcase(abs_excel) == os.path.normcase(default_excel):
        return cfg_sqlite
    return os.path.join(os.path.dirname(abs_excel), "data", "processed_history.db")


def _cell_str(val) -> str:
    if val is None:
        return ""
    try:
        if pd.isna(val):
            return ""
    except (TypeError, ValueError):
        pass
    return str(val).strip()


def _parse_score(val) -> float | None:
    s = _cell_str(val).rstrip("%").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _count_opportunities(db_path: str) -> int:
    if not os.path.exists(db_path):
        return 0
    conn = sqlite3.connect(db_path, timeout=30.0)
    try:
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='opportunities'"
        ).fetchone()
        if has_table is None:
            return 0
        return int(conn.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0])
    finally:
        conn.close()


def _detect_excel_dedup_count(excel_path: str) -> int:
    if not os.path.exists(excel_path):
        return 0
    with queue_store.acquire_file_lock(excel_path + ".lock", timeout=30.0):
        with pd.ExcelFile(excel_path) as xf:
            if not xf.sheet_names:
                return 0
            df = pd.read_excel(xf, sheet_name=xf.sheet_names[0], keep_default_na=False)
    seen: set[str] = set()
    dups = 0
    for rec in df.to_dict("records"):
        title = _cell_str(rec.get("Title", rec.get("title", "")))
        link = _cell_str(rec.get("Link", rec.get("link", "")))
        if not title and not link:
            continue
        ckey = identity.canonical_key_for_row(rec)
        if ckey in seen:
            dups += 1
        else:
            seen.add(ckey)
    return dups


def _promote_inline_markers(db_path: str) -> None:
    """Promote legacy Category/Action Items DELETE or DONE markers via store writer."""
    writer.promote_inline_markers(db_path)


def _remove_red_rows(db_path: str) -> int:
    """Remove low-score/red active opportunities via store writer."""
    return writer.remove_red_opportunities(db_path)


def clean_tracker(
    excel_path: str | None = None,
    remove_stale: bool = True,
    archive_done: bool = True,
    remove_red: bool = True,
    today: dt.date | None = None,
    db_path: str | None = None,
) -> dict:
    stats = {
        "initial": 0,
        "kept": 0,
        "removed_stale": 0,
        "archived_done": 0,
        "removed_red": 0,
        "removed_deleted": 0,
        "deduped": 0,
    }
    target_path = _resolve_excel_path(excel_path)
    target_db = _resolve_db_path(target_path, db_path=db_path)
    ref_today = today or dt.date.today()

    deduped = 0
    if _count_opportunities(target_db) == 0:
        if not os.path.exists(target_path):
            return stats
        deduped = _detect_excel_dedup_count(target_path)
        import_excel.import_workbook(target_path, db_path=target_db)

    _promote_inline_markers(target_db)

    conn = writer._connect(target_db)
    try:
        opp_cols = writer._table_columns(conn, "opportunities")
        arch_col = writer._archive_column_names(opp_cols)[0]
        active_rows = [
            dict(r)
            for r in conn.execute(
                f"SELECT * FROM opportunities WHERE {arch_col} = 0 ORDER BY id ASC"
            ).fetchall()
        ]
    finally:
        conn.close()

    stats["deduped"] = deduped
    stats["initial"] = len(active_rows) + deduped

    for row in active_rows:
        status_low = (_cell_str(row.get("status")) or "Active").lower()
        norm_deadline = dates.normalize_deadline(
            row.get("deadline", ""), reference_date=ref_today
        )
        if status_low in DELETE_STATUSES:
            stats["removed_deleted"] += 1
            continue
        if archive_done and status_low in DONE_STATUSES:
            stats["archived_done"] += 1
            continue
        if status_low in writer.PRESERVED_ON_EXPIRY_STATUSES:
            pass
        elif remove_stale and dates.is_deadline_expired(norm_deadline, today=ref_today):
            stats["removed_stale"] += 1
            continue

        score_val = _parse_score(row.get("match_score"))
        cat_val = _cell_str(row.get("category"))
        is_red = (score_val is not None and score_val < 50) or (cat_val.lower() == "red")
        if remove_red and is_red:
            continue
        stats["kept"] += 1

    writer.clean_store(
        db_path=target_db,
        drop_expired=remove_stale,
        archive_done_rows=archive_done,
        today=ref_today,
    )
    if remove_red:
        stats["removed_red"] = _remove_red_rows(target_db)

    if not export_excel.export_projection(excel_path=target_path, db_path=target_db):
        raise PermissionError(f"Could not write Excel projection to {target_path}")

    return stats


def mark_row_status(
    row_id: int,
    status: str,
    excel_path: str | None = None,
    archive_done: bool = False,
    expected_key: str | None = None,
    db_path: str | None = None,
) -> dict:
    row_num = int(row_id)
    if row_num < 2:
        raise ValueError("row_id must be >= 2")

    raw_status = _cell_str(status)
    if raw_status.lower() not in VALID_ROW_STATUSES:
        raise ValueError(f"Unsupported status: {status}")
    normalized_status = raw_status.title()

    target_path = _resolve_excel_path(excel_path)
    target_db = _resolve_db_path(target_path, db_path=db_path)

    if _count_opportunities(target_db) == 0:
        if not os.path.exists(target_path):
            raise FileNotFoundError(f"Tracker file not found: {target_path}")
        import_excel.import_workbook(target_path, db_path=target_db)

    conn = writer._connect(target_db)
    try:
        opp_cols = writer._table_columns(conn, "opportunities")
        arch_col = writer._archive_column_names(opp_cols)[0]
        active_rows = conn.execute(
            f"SELECT canonical_key, title FROM opportunities WHERE {arch_col} = 0 ORDER BY id ASC"
        ).fetchall()
    finally:
        conn.close()

    df_idx = row_num - 2
    if df_idx < 0 or df_idx >= len(active_rows):
        raise IndexError(f"Row {row_num} out of bounds (total active rows: {len(active_rows)})")

    row_key = str(active_rows[df_idx]["canonical_key"])
    if expected_key is not None and row_key != expected_key:
        raise ValueError(
            f"Row changed concurrently; expected key '{expected_key}', found '{row_key}'."
        )

    is_done_status = normalized_status.lower() in DONE_STATUSES
    archive_arg: bool | None = (
        bool(archive_done)
        if is_done_status
        else (False if normalized_status.lower() == "active" else None)
    )
    res = writer.update_opportunity_status(
        canonical_key=row_key,
        status=normalized_status,
        archive_done=archive_arg,
        suppress=True,
        db_path=target_db,
        excel_path=target_path,
        project_excel=True,
    )
    if not res.get("projected"):
        raise PermissionError(f"Could not write Excel projection to {target_path}")

    return {
        "row_id": row_num,
        "canonical_key": res["canonical_key"],
        "title": res["title"],
        "status": res["status"],
        "archived": res["archived"],
    }


def run(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Scholarship Tracker Cleaner & Lifecycle Sweeper")
    parser.add_argument("--auto", action="store_true", help="Run unattended without prompts")
    parser.add_argument("--keep-red", action="store_true", help="Keep Red / Match Score < 50 rows")
    parser.add_argument("--keep-stale", action="store_true", help="Keep expired/closed deadline rows")
    parser.add_argument("--no-archive", action="store_true", help="Do not archive Done/Applied rows")
    parser.add_argument("--excel", default=None, help="Optional path to tracker workbook")
    args = parser.parse_args(argv)

    excel_path = _resolve_excel_path(args.excel)
    target_db = _resolve_db_path(excel_path)

    print("==================================================")
    print(" Excel Cleaner & Lifecycle Sweeper ")
    print("==================================================")

    if not os.path.exists(excel_path) and _count_opportunities(target_db) == 0:
        print(f"Error: Could not find {excel_path} and no opportunities exist in {target_db}")
        return 1

    if not args.auto:
        choice = input("Clean stale/red rows and archive Done/Applied items? (y/n): ").lower().strip()
        if choice not in ("y", "yes"):
            print("Operation cancelled. No changes made.")
            return 0

    try:
        stats = clean_tracker(
            excel_path=excel_path,
            remove_stale=not args.keep_stale,
            archive_done=not args.no_archive,
            remove_red=not args.keep_red,
        )
    except PermissionError:
        print("\nCRITICAL ERROR: The Excel file is open!")
        print("Please close Microsoft Excel and run this tool again.")
        return 1
    except Exception as e:
        print(f"Failed to clean Excel file: {e}")
        return 1

    print(
        f"Initial: {stats['initial']} | Kept: {stats['kept']} | "
        f"Archived Done/Applied: {stats['archived_done']} | "
        f"Removed Stale: {stats['removed_stale']} | "
        f"Removed Red: {stats['removed_red']} | "
        f"Removed Deleted: {stats['removed_deleted']} | "
        f"Deduped: {stats['deduped']}"
    )

    if not args.auto:
        input("\nPress ENTER to return to menu...")

    return 0


if __name__ == "__main__":
    sys.exit(run())
