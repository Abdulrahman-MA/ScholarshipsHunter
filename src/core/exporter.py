from __future__ import annotations

from copy import copy
import datetime as dt
import gc
import os
import sqlite3
import sys
import time
from typing import Any

from openpyxl import load_workbook
from openpyxl.styles import Font, PatternFill
import pandas as pd

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from src.sources import registry
from src.store import export_excel, identity, import_excel, writer

from . import config
from . import dates
from . import http_client
from . import queue_store

EXCEL_FILE: str | None = None
DB_FILE: str | None = None

_DEFAULT_REPO_DB = os.path.normcase(os.path.abspath(config.PROCESSED_SQLITE_DB))

COLUMN_ORDER = [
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


def _dedupe_key_for_series(row: pd.Series) -> str:
    link = str(row.get("Link", "") or "").strip()
    if link.lower().startswith(("http://", "https://")):
        return http_client.canonicalize_url(link)
    title = str(row.get("Title", "") or "").strip().lower()
    inst = str(row.get("Institution/Country", "") or "").strip().lower()
    return f"nolink::{title}::{inst}"


def _snapshot_extra_sheets(excel_path: str) -> list[dict[str, Any]]:
    snapshots: list[dict[str, Any]] = []
    wb = load_workbook(excel_path)
    try:
        active_title = wb.active.title if wb.active is not None else (wb.sheetnames[0] if wb.sheetnames else "")
        for sheet_name in wb.sheetnames:
            if sheet_name == active_title:
                continue
            ws = wb[sheet_name]
            rows_data: list[list[dict[str, Any]]] = []
            for row in ws.iter_rows():
                row_cells: list[dict[str, Any]] = []
                for cell in row:
                    row_cells.append({
                        "value": cell.value,
                        "hyperlink": cell.hyperlink.target if cell.hyperlink else None,
                        "style": cell.style,
                        "fill": copy(cell.fill) if cell.has_style else None,
                        "font": copy(cell.font) if cell.has_style else None,
                        "alignment": copy(cell.alignment) if cell.has_style else None,
                        "number_format": cell.number_format,
                    })
                rows_data.append(row_cells)
            col_widths = {
                col_letter: dim.width
                for col_letter, dim in ws.column_dimensions.items()
                if dim.width is not None
            }
            snapshots.append({
                "title": sheet_name,
                "rows": rows_data,
                "col_widths": col_widths,
            })
    finally:
        wb.close()
    return snapshots


def _restore_extra_sheets(excel_path: str, snapshots: list[dict[str, Any]]) -> None:
    if not snapshots:
        return
    wb = load_workbook(excel_path)
    try:
        for snap in snapshots:
            title = snap["title"]
            if title in wb.sheetnames:
                del wb[title]
            ws = wb.create_sheet(title=title)
            for r_idx, row_cells in enumerate(snap["rows"], start=1):
                for c_idx, meta in enumerate(row_cells, start=1):
                    cell = ws.cell(row=r_idx, column=c_idx, value=meta["value"])
                    if meta["fill"] is not None:
                        cell.fill = copy(meta["fill"])
                    if meta["font"] is not None:
                        cell.font = copy(meta["font"])
                    if meta["alignment"] is not None:
                        cell.alignment = copy(meta["alignment"])
                    if meta["number_format"]:
                        cell.number_format = meta["number_format"]
                    if meta["hyperlink"]:
                        cell.hyperlink = meta["hyperlink"]
                        base_font = copy(meta["font"]) if meta["font"] is not None else Font()
                        cell.font = Font(
                            name=base_font.name,
                            size=base_font.size,
                            bold=base_font.bold,
                            italic=base_font.italic,
                            color="0563C1",
                            underline="single",
                        )
            for col_letter, width in snap["col_widths"].items():
                ws.column_dimensions[col_letter].width = width
        wb.save(excel_path)
    finally:
        wb.close()


def _normalize_frame_columns(df: pd.DataFrame, today_date: dt.date) -> pd.DataFrame:
    out = df.copy()
    for col in COLUMN_ORDER:
        if col not in out.columns:
            out[col] = "Active" if col == "Status" else ""

    out["Status"] = (
        out["Status"]
        .fillna("")
        .astype(str)
        .str.strip()
        .replace({"": "Active", "nan": "Active", "None": "Active"})
    )
    out["Deadline"] = out["Deadline"].apply(
        lambda val: dates.normalize_deadline(val, reference_date=today_date)
    )
    out["Scraped Date"] = out["Scraped Date"].apply(
        lambda val: dates.normalize_scraped_date(val, fallback=today_date)
    )
    extra_cols = [c for c in out.columns if c not in COLUMN_ORDER]
    return out[COLUMN_ORDER + extra_cols]


def _save_pending_csv(backup_path: str, df: pd.DataFrame) -> None:
    abs_backup = os.path.abspath(backup_path)
    os.makedirs(os.path.dirname(abs_backup), exist_ok=True)
    merged = df.copy()
    if os.path.exists(abs_backup):
        try:
            existing_backup = pd.read_csv(abs_backup, keep_default_na=False)
            merged = pd.concat([existing_backup, merged], ignore_index=True)
        except Exception as exc:
            corrupt = f"{abs_backup}.corrupt.{int(time.time())}"
            try:
                os.replace(abs_backup, corrupt)
            except OSError:
                pass
            print(f"Warning: quarantined unreadable pending_exports.csv to {corrupt}: {exc}")
    merged["_dedupe_key"] = merged.apply(_dedupe_key_for_series, axis=1)
    merged = merged.drop_duplicates(subset=["_dedupe_key"], keep="first")
    merged = merged.drop(columns=["_dedupe_key"])
    tmp_csv = f"{abs_backup}.{os.getpid()}.tmp"
    merged.to_csv(tmp_csv, index=False)
    os.replace(tmp_csv, abs_backup)


def _resolve_excel_path(output_path: str | None) -> str:
    target = (
        output_path
        or globals().get("EXCEL_FILE")
        or getattr(config, "EXCEL_FILE", None)
        or config.OUTPUT_EXCEL_FILE
    )
    return os.path.abspath(target)


def _resolve_db_path(abs_output: str, db_path: str | None = None) -> str:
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
    if default_excel and os.path.normcase(abs_output) == os.path.normcase(default_excel):
        return cfg_sqlite
    return os.path.join(os.path.dirname(abs_output), "data", "processed_history.db")


def _existing_opportunity_keys(db_path: str) -> set[str]:
    if not os.path.exists(db_path):
        return set()
    conn = sqlite3.connect(db_path, timeout=30.0)
    try:
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='opportunities'"
        ).fetchone()
        if has_table is None:
            return set()
        return {
            str(r[0])
            for r in conn.execute("SELECT canonical_key FROM opportunities").fetchall()
            if r and r[0]
        }
    finally:
        conn.close()


def _dedupe_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    deduped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        ckey = identity.canonical_key_for_row(row)
        if not ckey or ckey == "nolink::::" or ckey in seen:
            continue
        seen.add(ckey)
        deduped.append(row)
    return deduped


def export_to_excel(
    opportunities,
    output_path: str | None = None,
    replace_links=None,
    db_path: str | None = None,
) -> bool:
    if not opportunities:
        print("No opportunities to export.")
        return False

    today_date = dt.date.today()
    data: list[dict[str, Any]] = []

    for item in opportunities:
        if not item or "opp" not in item:
            continue
        opp = item["opp"]
        msg = item.get("msg") or {}

        scraped_date = dates.normalize_scraped_date(msg.get("scraped_date"), fallback=today_date)
        source = str(msg.get("source") or msg.get("sender") or "Portal Submission").strip() or "Portal Submission"
        raw_text = str(msg.get("text", "") or "")
        deep_checked_val = str(msg.get("deep_checked", "") or "").strip()
        if not deep_checked_val and len(raw_text.strip()) >= 500:
            deep_checked_val = "Yes"
        status_val = str(msg.get("status", "Active") or "Active").strip() or "Active"
        deadline_val = dates.normalize_deadline(getattr(opp, "deadline", ""), reference_date=today_date)
        fields_raw = getattr(opp, "fields_of_study", [])
        if isinstance(fields_raw, (list, tuple)):
            fields_str = ", ".join(str(f) for f in fields_raw)
        else:
            fields_str = str(fields_raw or "")

        source_key = str(msg.get("source_key") or "").strip()
        if not source_key and (msg.get("source") or msg.get("sender")):
            source_key = registry.normalize_source_key(source)
        source_url = str(msg.get("source_url") or msg.get("link") or "").strip()
        official_url = str(msg.get("official_url") or msg.get("official_link") or "").strip()
        published_at = str(msg.get("published_at") or "").strip()

        row = {
            "Category": opp.category,
            "Title": opp.opportunity_title,
            "Type": opp.opportunity_type,
            "Deadline": deadline_val,
            "Funding": opp.funding_status,
            "Fields": fields_str,
            "Link": opp.application_link,
            "Action Items": opp.action_items,
            "Institution/Country": opp.institution_or_country,
            "Scraped Date": scraped_date,
            "Web Source": source,
            "Match Score": opp.match_score,
            "AI Rationale": opp.reasoning,
            "Deep Checked": deep_checked_val,
            "Status": status_val,
            "source_key": source_key,
            "source_url": source_url,
            "official_url": official_url,
            "published_at": published_at,
        }
        data.append(row)

    if not data:
        print("No valid opportunities to export.")
        return False

    df = _normalize_frame_columns(pd.DataFrame(data), today_date)
    abs_output = _resolve_excel_path(output_path)
    target_db = _resolve_db_path(abs_output, db_path=db_path)
    backup_path = os.path.join(os.path.dirname(abs_output), "data", "pending_exports.csv")

    existing_keys = _existing_opportunity_keys(target_db)
    if not existing_keys and os.path.exists(abs_output):
        import_excel.import_workbook(abs_output, db_path=target_db)
        existing_keys = _existing_opportunity_keys(target_db)

    pending_rows: list[dict[str, Any]] = []
    if os.path.exists(backup_path):
        try:
            with queue_store.acquire_file_lock(backup_path + ".lock", timeout=30.0):
                if os.path.exists(backup_path):
                    print("Found pending exports from a previous run. Merging them in...")
                    pending_rows = pd.read_csv(backup_path, keep_default_na=False).to_dict("records")
        except Exception as e:
            print(f"Warning: could not read pending_exports.csv: {e}")

    combined_rows = _dedupe_rows(
        (data + pending_rows) if replace_links else (pending_rows + data)
    )
    replace_keys = {
        identity.canonical_key_for_row(k)
        if str(k).lower().startswith(("http://", "https://"))
        else str(k).strip()
        for k in (replace_links or [])
        if str(k or "").strip()
    }
    rows_to_upsert = [
        row
        for row in combined_rows
        if (ckey := identity.canonical_key_for_row(row)) not in existing_keys
        or ckey in replace_keys
    ]
    if replace_keys:
        replaced_count = sum(
            1 for row in rows_to_upsert if identity.canonical_key_for_row(row) in existing_keys
        )
        if replaced_count:
            print(f"Replacing {replaced_count} existing row(s) with the new evaluation.")

    if rows_to_upsert:
        writer.upsert_opportunities(
            rows_to_upsert,
            db_path=target_db,
            evaluation_model="exporter",
        )

    max_retries = 3
    success = False
    for attempt in range(max_retries):
        try:
            if export_excel.export_projection(excel_path=abs_output, db_path=target_db):
                success = True
                break
        except PermissionError:
            pass
        except IndexError as e:
            if "At least one sheet must be visible" not in str(e):
                print(f"Failed to write Excel workbook: {e}")
                return False
        except Exception as e:
            print(f"Failed to write Excel workbook: {e}")
            return False
        gc.collect()

        if attempt < max_retries - 1:
            print(
                f"Excel file is open in another program. Retrying in 2 seconds... "
                f"(Attempt {attempt + 1}/{max_retries})"
            )
            time.sleep(2)
        else:
            print(f"CRITICAL: Could not write to {abs_output} because it is open in Excel.")
            print(f"Saving data to backup queue: {backup_path}")
            try:
                with queue_store.acquire_file_lock(backup_path + ".lock", timeout=30.0):
                    _save_pending_csv(backup_path, df)
                return True
            except Exception as csv_err:
                print(f"Failed to save backup queue: {csv_err}")
                return False

    if success and os.path.exists(backup_path):
        try:
            with queue_store.acquire_file_lock(backup_path + ".lock", timeout=30.0):
                if os.path.exists(backup_path):
                    os.remove(backup_path)
                    print("Cleared pending backup queue.")
        except OSError:
            pass

    return success


def _format_worksheet(ws) -> None:
    green_fill = PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid")
    yellow_fill = PatternFill(start_color="FFEB9C", end_color="FFEB9C", fill_type="solid")
    red_fill = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")

    score_col_idx = None
    for col in range(1, ws.max_column + 1):
        if ws.cell(row=1, column=col).value == "Match Score":
            score_col_idx = col
            break

    if score_col_idx:
        for row in range(2, ws.max_row + 1):
            score_val = ws.cell(row=row, column=score_col_idx).value
            try:
                score = int(float(score_val))
            except (ValueError, TypeError):
                continue
            if score >= 75:
                fill = green_fill
            elif score >= 50:
                fill = yellow_fill
            else:
                fill = red_fill
            for col in range(1, ws.max_column + 1):
                ws.cell(row=row, column=col).fill = fill

    for col in ws.columns:
        max_length = 0
        column = col[0].column_letter
        for cell in col:
            val_str = str(cell.value or "")
            if len(val_str) > max_length:
                max_length = len(val_str)
        adjusted_width = min(max_length + 2, 50)
        ws.column_dimensions[column].width = adjusted_width

    link_col_idx = None
    for col in range(1, ws.max_column + 1):
        if ws.cell(row=1, column=col).value == "Link":
            link_col_idx = col
            break

    if link_col_idx:
        for row in range(2, ws.max_row + 1):
            cell = ws.cell(row=row, column=link_col_idx)
            if cell.value and isinstance(cell.value, str) and cell.value.startswith("http"):
                cell.hyperlink = cell.value
                cell.font = Font(
                    name=cell.font.name,
                    size=cell.font.size,
                    bold=cell.font.bold,
                    italic=cell.font.italic,
                    color="0563C1",
                    underline="single",
                )


def apply_excel_formatting(file_path):
    wb = load_workbook(file_path)
    try:
        targets = [wb.active]
        if "Archive_Done_Applied" in wb.sheetnames:
            arch_ws = wb["Archive_Done_Applied"]
            if arch_ws is not wb.active:
                targets.append(arch_ws)
        for ws in targets:
            _format_worksheet(ws)
        wb.save(file_path)
    finally:
        wb.close()
