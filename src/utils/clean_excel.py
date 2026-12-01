import argparse
import datetime as dt
import os
import re
import sys
import time
from typing import Any
import pandas as pd

if __package__ and __package__.startswith("src."):
    from src.core import config
    from src.core import dates
    from src.core import exporter
    from src.core import http_client
    from src.core import queue_store
    from src.core import store
else:
    sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from core import config
    from core import dates
    from core import exporter
    from core import http_client
    from core import queue_store
    from core import store

DEFAULT_COLUMNS = [
    "Category",
    "Title",
    "Type",
    "Deadline",
    "Funding",
    "Fields",
    "Link",
    "Action Items",
    "Institution/Country",
    "Scraped Date",
    "Web Source",
    "Match Score",
    "AI Rationale",
    "Deep Checked",
    "Status",
]

DONE_STATUSES = {"done", "applied", "completed", "submitted"}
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


def _is_canonical_excel(excel_path: str) -> bool:
    default_excel = os.path.abspath(getattr(config, "OUTPUT_EXCEL_FILE", ""))
    return bool(default_excel) and (
        os.path.normcase(os.path.abspath(excel_path)) == os.path.normcase(default_excel)
    )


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


def _dedupe_key(row: dict) -> tuple:
    link = _cell_str(row.get("Link", ""))
    if link.lower().startswith(("http://", "https://")):
        return ("url", http_client.canonicalize_url(link))
    title = _cell_str(row.get("Title", "")).lower()
    inst = _cell_str(row.get("Institution/Country", "")).lower()
    return ("text", title, inst)


def _collect_suppression_keys(row: dict) -> list[str]:
    keys: list[str] = []
    link = _cell_str(row.get("Link", ""))
    title = _cell_str(row.get("Title", ""))
    inst = _cell_str(row.get("Institution/Country", ""))
    source = _cell_str(row.get("Web Source", ""))

    if link and link.lower() not in ("unspecified", "nan", "none", "n/a"):
        keys.append(link)
        if link.lower().startswith(("http://", "https://")):
            keys.append(http_client.canonicalize_url(link))

    if title and title.lower() not in ("unspecified", "nan", "none", "n/a"):
        keys.append(title)
        keys.append(f"catch_{title}")
        if " at " in title:
            spec, school_part = title.split(" at ", 1)
            spec = spec.strip()
            school_part = school_part.strip()
            if inst:
                keys.append(f"gss::{inst}::{spec}")
            if school_part:
                keys.append(f"gss::{school_part}::{spec}")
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


def _align_columns(df: pd.DataFrame, column_order: list[str]) -> pd.DataFrame:
    out = df.copy()
    for col in column_order:
        if col not in out.columns:
            out[col] = "Active" if col == "Status" else ""
    extra_cols = [c for c in out.columns if c not in column_order]
    return out[column_order + extra_cols]


def _snapshot_preserved_sheets(excel_path: str, active_sheet_name: str) -> list[dict[str, Any]]:
    if not os.path.exists(excel_path):
        return []
    return [
        s
        for s in exporter._snapshot_extra_sheets(excel_path)
        if s.get("title") not in (active_sheet_name, "Archive_Done_Applied")
    ]


def _write_workbook_atomic(
    excel_path: str,
    active_df: pd.DataFrame,
    active_sheet_name: str,
    archive_df: pd.DataFrame,
    include_archive: bool,
    extra_sheets: list[dict[str, Any]] | None = None,
) -> None:
    tmp_path = excel_path + ".tmp.xlsx"
    parent_dir = os.path.dirname(os.path.abspath(excel_path))
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)

    if extra_sheets is None:
        extra_sheets = _snapshot_preserved_sheets(excel_path, active_sheet_name)
    else:
        extra_sheets = [
            s
            for s in extra_sheets
            if s.get("title") not in (active_sheet_name, "Archive_Done_Applied")
        ]

    for attempt in range(3):
        try:
            with pd.ExcelWriter(tmp_path, engine="openpyxl") as writer:
                active_df.to_excel(writer, sheet_name=active_sheet_name, index=False)
                if include_archive:
                    archive_df.to_excel(writer, sheet_name="Archive_Done_Applied", index=False)
            if extra_sheets:
                exporter._restore_extra_sheets(tmp_path, extra_sheets)
            exporter.apply_excel_formatting(tmp_path)
            os.replace(tmp_path, excel_path)
            return
        except PermissionError:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
            if attempt < 2:
                print(
                    f"Excel file is open in another program. Retrying in 2 seconds... "
                    f"(Attempt {attempt + 1}/3)"
                )
                time.sleep(2)
            else:
                raise
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass


def _sync_cleaned_store(
    kept_rows: list[dict],
    archive_rows: list[dict],
    removed_rows: list[dict],
    remove_stale: bool,
    archive_done: bool,
    remove_red: bool,
    today: dt.date,
) -> None:
    store.init_store()
    sync_rows = [{**row, "archived": 0} for row in kept_rows] + [
        {**row, "archived": 1} for row in archive_rows
    ]
    if sync_rows:
        store.upsert_opportunities(
            sync_rows,
            allow_overwrite=True,
            evaluator="clean_excel",
            bootstrap_excel=None,
        )

    live_keys = {
        store.canonical_key_for_row(
            _cell_str(r.get("Link", "")),
            _cell_str(r.get("Title", "")),
            _cell_str(r.get("Institution/Country", "")),
        )
        for r in (kept_rows + archive_rows)
    }
    removed_keys = [
        ckey
        for ckey in (
            store.canonical_key_for_row(
                _cell_str(r.get("Link", "")),
                _cell_str(r.get("Title", "")),
                _cell_str(r.get("Institution/Country", "")),
            )
            for r in removed_rows
        )
        if ckey and ckey not in live_keys
    ]
    if removed_keys:
        conn = store._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            for i in range(0, len(removed_keys), 400):
                chunk = removed_keys[i : i + 400]
                placeholders = ",".join("?" for _ in chunk)
                conn.execute(
                    f"DELETE FROM opportunities WHERE canonical_key IN ({placeholders})",
                    chunk,
                )
            conn.commit()
        finally:
            conn.close()

    store.clean_store(
        remove_stale=remove_stale,
        archive_done=archive_done,
        remove_red=remove_red,
        today=today,
        bootstrap_excel=None,
    )


def clean_tracker(
    excel_path: str | None = None,
    remove_stale: bool = True,
    archive_done: bool = True,
    remove_red: bool = True,
    today: dt.date | None = None,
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
    target_path = excel_path or config.OUTPUT_EXCEL_FILE
    ref_today = today or dt.date.today()

    if not os.path.exists(target_path):
        return stats

    queue_store.init_db()
    column_order = list(getattr(exporter, "COLUMN_ORDER", DEFAULT_COLUMNS))
    is_canonical = _is_canonical_excel(target_path)

    with queue_store.acquire_file_lock(target_path + ".lock", timeout=30.0):
        if not os.path.exists(target_path):
            return stats

        with pd.ExcelFile(target_path) as xf:
            sheet_names = xf.sheet_names
            active_sheet_name = sheet_names[0] if sheet_names else "Sheet1"
            df = pd.read_excel(xf, sheet_name=active_sheet_name, keep_default_na=False)
            had_archive = "Archive_Done_Applied" in sheet_names
            existing_archive_df = (
                pd.read_excel(xf, sheet_name="Archive_Done_Applied", keep_default_na=False)
                if had_archive
                else pd.DataFrame(columns=column_order)
            )
        extra_sheets = _snapshot_preserved_sheets(target_path, active_sheet_name)

        stats["initial"] = len(df)
        df = _align_columns(df, column_order)
        df["Status"] = df["Status"].apply(lambda v: _cell_str(v) or "Active")
        df["Deadline"] = df["Deadline"].apply(
            lambda v: dates.normalize_deadline(v, reference_date=ref_today)
        )
        df["Scraped Date"] = df["Scraped Date"].apply(
            lambda v: dates.normalize_scraped_date(v, fallback=ref_today)
        )

        suppressed_by_reason: dict[str, list[str]] = {
            "deleted": [],
            "archived_done": [],
            "expired": [],
            "red": [],
        }
        archived_rows: list[dict] = []
        removed_rows: list[dict] = []
        candidate_kept: list[dict] = []

        for _, series in df.iterrows():
            row = series.to_dict()
            status_val = _cell_str(row.get("Status", "Active")) or "Active"
            status_lower = status_val.lower()
            cat_val = _cell_str(row.get("Category", ""))
            action_val = _cell_str(row.get("Action Items", ""))

            is_deleted = (
                bool(RE_DELETE_CMD.search(status_val))
                or bool(RE_DELETE_CMD.search(cat_val))
                or action_val.lower() in ACTION_DELETE_EXACT
                or bool(RE_DELETE_ACTION.search(action_val))
            )
            if is_deleted:
                stats["removed_deleted"] += 1
                removed_rows.append(row)
                suppressed_by_reason["deleted"].extend(_collect_suppression_keys(row))
                continue

            is_done = (
                status_lower in DONE_STATUSES
                or bool(RE_DONE_CMD.search(cat_val))
                or action_val.lower() in ACTION_DONE_EXACT
                or bool(RE_DONE_ACTION.search(action_val))
            )
            if archive_done and is_done:
                if status_lower not in DONE_STATUSES:
                    if "APPLIED" in cat_val.upper() or "APPLIED" in action_val.upper():
                        row["Status"] = "Applied"
                    else:
                        row["Status"] = "Done"
                stats["archived_done"] += 1
                archived_rows.append(row)
                suppressed_by_reason["archived_done"].extend(_collect_suppression_keys(row))
                continue

            if remove_stale and dates.is_deadline_expired(row.get("Deadline", ""), today=ref_today):
                stats["removed_stale"] += 1
                removed_rows.append(row)
                suppressed_by_reason["expired"].extend(_collect_suppression_keys(row))
                continue

            score_val = _parse_score(row.get("Match Score", ""))
            is_red = (score_val is not None and score_val < 50) or (cat_val.lower() == "red")
            if remove_red and is_red:
                stats["removed_red"] += 1
                removed_rows.append(row)
                suppressed_by_reason["red"].extend(_collect_suppression_keys(row))
                continue

            candidate_kept.append(row)

        kept_rows: list[dict] = []
        seen_keys: set[tuple] = set()
        for row in candidate_kept:
            dkey = _dedupe_key(row)
            if dkey in seen_keys:
                stats["deduped"] += 1
                continue
            seen_keys.add(dkey)
            kept_rows.append(row)

        stats["kept"] = len(kept_rows)

        for reason, keys in suppressed_by_reason.items():
            if keys:
                queue_store.mark_suppressed(keys, reason=reason)

        kept_df = (
            _align_columns(pd.DataFrame(kept_rows), column_order)
            if kept_rows
            else pd.DataFrame(columns=list(df.columns))
        )

        archive_records: list[dict] = []
        if not existing_archive_df.empty:
            aligned_existing = _align_columns(existing_archive_df, column_order)
            aligned_existing["Deadline"] = aligned_existing["Deadline"].apply(
                lambda v: dates.normalize_deadline(v, reference_date=ref_today)
            )
            aligned_existing["Scraped Date"] = aligned_existing["Scraped Date"].apply(
                lambda v: dates.normalize_scraped_date(v, fallback=ref_today)
            )
            archive_records.extend(aligned_existing.to_dict("records"))
        archive_records.extend(archived_rows)

        deduped_archive_map: dict[tuple, dict] = {}
        for row in archive_records:
            deduped_archive_map[_dedupe_key(row)] = row
        deduped_archive = list(deduped_archive_map.values())

        archive_df = (
            _align_columns(pd.DataFrame(deduped_archive), column_order)
            if deduped_archive
            else pd.DataFrame(columns=list(kept_df.columns))
        )

        _write_workbook_atomic(
            target_path,
            kept_df,
            active_sheet_name,
            archive_df,
            include_archive=bool(deduped_archive or had_archive),
            extra_sheets=extra_sheets,
        )

    if is_canonical:
        _sync_cleaned_store(
            kept_rows=kept_rows,
            archive_rows=deduped_archive,
            removed_rows=removed_rows,
            remove_stale=remove_stale,
            archive_done=archive_done,
            remove_red=remove_red,
            today=ref_today,
        )

    return stats


def mark_row_status(
    row_id: int,
    status: str,
    excel_path: str | None = None,
    archive_done: bool = False,
    expected_key: str | None = None,
) -> dict:
    row_num = int(row_id)
    if row_num < 2:
        raise ValueError("row_id must be >= 2")

    raw_status = _cell_str(status)
    if raw_status.lower() not in VALID_ROW_STATUSES:
        raise ValueError(f"Unsupported status: {status}")
    normalized_status = raw_status.title()

    target_path = excel_path or config.OUTPUT_EXCEL_FILE
    if not os.path.exists(target_path):
        raise FileNotFoundError(f"Tracker file not found: {target_path}")

    column_order = list(getattr(exporter, "COLUMN_ORDER", DEFAULT_COLUMNS))
    is_canonical = _is_canonical_excel(target_path)

    with queue_store.acquire_file_lock(target_path + ".lock", timeout=30.0):
        with pd.ExcelFile(target_path) as xf:
            sheet_names = xf.sheet_names
            active_sheet_name = sheet_names[0] if sheet_names else "Sheet1"
            df = pd.read_excel(xf, sheet_name=active_sheet_name, keep_default_na=False)
            had_archive = "Archive_Done_Applied" in sheet_names
            archive_df = (
                pd.read_excel(xf, sheet_name="Archive_Done_Applied", keep_default_na=False)
                if had_archive
                else pd.DataFrame(columns=column_order)
            )
        extra_sheets = _snapshot_preserved_sheets(target_path, active_sheet_name)

        df = _align_columns(df, column_order)
        df["Status"] = df["Status"].apply(lambda v: _cell_str(v) or "Active")

        df_idx = row_num - 2
        if df_idx < 0 or df_idx >= len(df):
            raise IndexError(f"Row {row_num} out of bounds (total active rows: {len(df)})")

        target_row = df.iloc[df_idx].to_dict()
        row_key = store.canonical_key_for_row(
            _cell_str(target_row.get("Link", "")),
            _cell_str(target_row.get("Title", "")),
            _cell_str(target_row.get("Institution/Country", "")),
        )
        if expected_key is not None and row_key != expected_key:
            raise ValueError(
                f"Row changed concurrently; expected key '{expected_key}', found '{row_key}'."
            )

        target_row["Status"] = normalized_status
        title = _cell_str(target_row.get("Title", ""))

        is_done_status = normalized_status.lower() in DONE_STATUSES
        if is_done_status:
            queue_store.init_db()
            keys = _collect_suppression_keys(target_row)
            if keys:
                queue_store.mark_suppressed(keys, reason=f"status_{normalized_status.lower()}")

        archived_flag = False
        if archive_done and is_done_status:
            df = df.drop(df.index[df_idx]).reset_index(drop=True)
            archive_records = (
                _align_columns(archive_df, column_order).to_dict("records")
                if not archive_df.empty
                else []
            )
            archive_records.append(target_row)
            deduped_map = {_dedupe_key(r): r for r in archive_records}
            archive_df = _align_columns(pd.DataFrame(list(deduped_map.values())), column_order)
            had_archive = True
            archived_flag = True
        else:
            df.at[df.index[df_idx], "Status"] = normalized_status

        _write_workbook_atomic(
            target_path,
            df,
            active_sheet_name,
            _align_columns(archive_df, column_order) if not archive_df.empty else archive_df,
            include_archive=bool(had_archive or not archive_df.empty),
            extra_sheets=extra_sheets,
        )

    if is_canonical:
        store.bootstrap_from_excel_if_empty(excel_path=os.path.abspath(target_path))
        store.upsert_opportunities(
            [{**target_row, "archived": 1 if archived_flag else 0}],
            allow_overwrite=False,
            evaluator="mark_row_status",
            bootstrap_excel=None,
        )
        store.update_opportunity_status(
            row_id=row_num,
            status=normalized_status,
            archive_done=archive_done,
            expected_key=row_key,
            bootstrap_excel=None,
        )

    return {
        "row_id": row_num,
        "canonical_key": row_key,
        "title": title,
        "status": normalized_status,
        "archived": archived_flag,
    }


def run(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Scholarship Tracker Cleaner & Lifecycle Sweeper")
    parser.add_argument("--auto", action="store_true", help="Run unattended without prompts")
    parser.add_argument("--keep-red", action="store_true", help="Keep Red / Match Score < 50 rows")
    parser.add_argument("--keep-stale", action="store_true", help="Keep expired/closed deadline rows")
    parser.add_argument("--no-archive", action="store_true", help="Do not archive Done/Applied rows")
    parser.add_argument("--excel", default=None, help="Optional path to tracker workbook")
    args = parser.parse_args(argv)

    excel_path = args.excel or config.OUTPUT_EXCEL_FILE

    print("==================================================")
    print(" Excel Cleaner & Lifecycle Sweeper ")
    print("==================================================")

    if not os.path.exists(excel_path):
        print(f"Error: Could not find {excel_path}")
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
