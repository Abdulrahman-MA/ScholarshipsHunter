import argparse
import os
import sqlite3
import sys
import time
from typing import Any

import pandas as pd
from playwright.sync_api import sync_playwright

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from src.store import export_excel, identity, import_excel, writer

if __package__ and __package__.startswith("src."):
    from src.core import config
    from src.core import dates
    from src.core import http_client
    from src.core import matcher
else:
    sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from core import config
    from core import dates
    from core import http_client
    from core import matcher

EXCEL_FILE: str | None = None
DB_FILE: str | None = None
_DEFAULT_REPO_DB = os.path.normcase(os.path.abspath(config.PROCESSED_SQLITE_DB))

SKIP_STATUSES = {"done", "applied", "completed", "submitted", "delete", "deleted", "skip", "dismiss"}
MERGED_COLUMNS = (
    "Category",
    "Match Score",
    "AI Rationale",
    "Action Items",
    "Deadline",
    "Funding",
    "Deep Checked",
)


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


def _db_row_to_excel_dict(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "canonical_key": row.get("canonical_key", ""),
        "Category": row.get("category", "") or "",
        "Title": row.get("title", "") or "",
        "Type": row.get("opp_type", "") or "",
        "Deadline": row.get("deadline", "") or "Unspecified",
        "Funding": row.get("funding", "") or "",
        "Fields": row.get("fields", "") or "",
        "Link": row.get("link", "") or "",
        "Action Items": row.get("action_items", "") or "",
        "Institution/Country": row.get("institution", "") or "",
        "Scraped Date": row.get("scraped_date", "") or "",
        "Web Source": row.get("web_source", "") or "",
        "Match Score": row.get("match_score") if row.get("match_score") is not None else "",
        "AI Rationale": row.get("ai_rationale", "") or "",
        "Deep Checked": row.get("deep_checked", "") or "",
        "Status": row.get("status", "Active") or "Active",
        "archived": row.get("archived", 0),
    }


def _extract_updates_by_key(
    updates_or_df: pd.DataFrame | dict[str, dict[str, Any]] | list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    updates_by_key: dict[str, dict[str, Any]] = {}
    if isinstance(updates_or_df, pd.DataFrame):
        for row in updates_or_df.to_dict("records"):
            ckey = identity.canonical_key_for_row(row)
            upd = {col: row[col] for col in MERGED_COLUMNS if col in row}
            if upd:
                updates_by_key[ckey] = upd
    elif isinstance(updates_or_df, dict):
        for ckey, row in updates_or_df.items():
            if not isinstance(row, dict):
                continue
            upd = {col: row[col] for col in MERGED_COLUMNS if col in row}
            if upd:
                updates_by_key[str(ckey)] = upd
    elif isinstance(updates_or_df, list):
        for row in updates_or_df:
            if not isinstance(row, dict):
                continue
            ckey = identity.canonical_key_for_row(row)
            upd = {col: row[col] for col in MERGED_COLUMNS if col in row}
            if upd:
                updates_by_key[ckey] = upd
    return updates_by_key


def save_df_safely(
    updates_or_df: pd.DataFrame | dict[str, dict[str, Any]] | list[dict[str, Any]],
    excel_path: str | None = None,
    db_path: str | None = None,
) -> bool:
    abs_excel = _resolve_excel_path(excel_path)
    target_db = _resolve_db_path(abs_excel, db_path=db_path)

    if _count_opportunities(target_db) == 0:
        if os.path.exists(abs_excel):
            import_excel.import_workbook(abs_excel, db_path=target_db)
        elif not isinstance(updates_or_df, pd.DataFrame):
            print(f"  [!] Error: Cannot save updates because {abs_excel} does not exist.")
            return False

    conn = writer._connect(target_db)
    try:
        existing_by_key = {
            str(r["canonical_key"]): _db_row_to_excel_dict(dict(r))
            for r in conn.execute("SELECT * FROM opportunities").fetchall()
        }
    finally:
        conn.close()

    merged_rows: list[dict[str, Any]] = []
    if isinstance(updates_or_df, pd.DataFrame):
        for rec in updates_or_df.to_dict("records"):
            ckey = identity.canonical_key_for_row(rec)
            base = dict(existing_by_key.get(ckey, {}))
            base.update(rec)
            base["canonical_key"] = ckey
            base.setdefault("archived", 0)
            merged_rows.append(base)
    else:
        updates_by_key = _extract_updates_by_key(updates_or_df)
        for ckey, upd in updates_by_key.items():
            base = existing_by_key.get(ckey)
            if base is None:
                continue
            merged = dict(base)
            merged.update(upd)
            merged["canonical_key"] = ckey
            merged_rows.append(merged)

    if merged_rows:
        writer.upsert_opportunities(
            merged_rows,
            db_path=target_db,
            source_default="",
            evaluation_model="deep_evaluator",
        )

    for attempt in range(3):
        try:
            if export_excel.export_projection(excel_path=abs_excel, db_path=target_db):
                return True
        except Exception as e:
            print(f"  [!] Error saving Excel projection: {e}")
            return False
        if attempt < 2:
            print(f"  [!] Excel file is open! Retrying in 2 seconds... ({attempt + 1}/3)")
            time.sleep(2)
        else:
            print(f"  [!] CRITICAL: PermissionError saving {abs_excel}. Please close Excel!")
            return False
    return False


def _install_ssrf_route_guard(page) -> None:
    def _guard_route(route) -> None:
        req_url = route.request.url
        low = req_url.strip().lower()
        if low.startswith(("data:", "blob:", "about:")):
            route.continue_()
            return
        try:
            http_client.validate_public_http_url(req_url, allow_loopback=False)
        except ValueError:
            route.abort("blockedbyclient")
            return
        route.continue_()

    page.route("**/*", _guard_route)


def run(limit=None, all_sources=True, auto=False) -> bool:
    print("=" * 60)
    print(" Deep Website Evaluator & Verification Engine ")
    print("=" * 60)

    excel_path = _resolve_excel_path(None)
    target_db = _resolve_db_path(excel_path, None)

    if _count_opportunities(target_db) == 0:
        if not os.path.exists(excel_path):
            print(f"Error: Could not find {excel_path}")
            return False
        import_excel.import_workbook(excel_path, db_path=target_db)

    print(f"Loading canonical store ({target_db})...")
    try:
        conn = writer._connect(target_db)
        try:
            opp_cols = writer._table_columns(conn, "opportunities")
            arch_col = writer._archive_column_names(opp_cols)[0]
            rows = [
                _db_row_to_excel_dict(dict(r))
                for r in conn.execute(
                    f"SELECT * FROM opportunities WHERE {arch_col} = 0 ORDER BY id ASC"
                ).fetchall()
            ]
        finally:
            conn.close()
        df = pd.DataFrame(rows)
    except Exception as e:
        print(f"Failed to read canonical store: {e}")
        return False

    if df.empty:
        print("\nAll eligible scholarships are already Deep Checked! (0 unchecked links remaining)")
        return True

    if "Deep Checked" not in df.columns:
        df["Deep Checked"] = ""
    else:
        df["Deep Checked"] = df["Deep Checked"].fillna("")

    if "Status" not in df.columns:
        df["Status"] = "Active"
    else:
        df["Status"] = df["Status"].apply(lambda v: str(v).strip() or "Active")

    if auto:
        print(f"Mode: Automated run (All sources: True, Limit: {limit})")

    target_items = []
    for idx, row in df.iterrows():
        status = str(row.get("Status", "Active")).strip().lower()
        if status in SKIP_STATUSES:
            continue

        deadline_val = row.get("Deadline", "")
        if dates.is_deadline_expired(deadline_val):
            continue

        try:
            score_raw = str(row.get("Match Score", 0)).rstrip("%").strip()
            score = float(score_raw) if score_raw else 0.0
        except (ValueError, TypeError):
            score = 0.0

        deep_checked = str(row.get("Deep Checked", "")).strip().lower()
        link = str(row.get("Link", "")).strip()
        category = str(row.get("Category", "")).strip().lower()

        if score >= 50 and not deep_checked and link.startswith("http"):
            pri = 0 if "green" in category else 1
            target_items.append((pri, -score, idx))

    if not target_items:
        print("\nAll eligible scholarships are already Deep Checked! (0 unchecked links remaining)")
        return True

    target_items.sort()
    target_indices = [item[2] for item in target_items]

    print(f"\nFound {len(target_indices)} scholarships eligible for Deep Website Evaluation.")

    if not auto:
        batch_input = input(
            f"How many would you like to process right now? (Enter a number, or press ENTER for all {len(target_indices)}): "
        ).strip()
        if batch_input.isdigit() and int(batch_input) > 0:
            target_indices = target_indices[: int(batch_input)]
    elif limit and limit > 0:
        target_indices = target_indices[:limit]
        print(f"Batch ceiling applied: Processing top {len(target_indices)} priority rows today.")

    user_data_dir = os.path.join(config.DATA_DIR, "deep_evaluator_session")
    os.makedirs(user_data_dir, exist_ok=True)

    print(f"\nLaunching Stealth Browser to evaluate {len(target_indices)} scholarships...")
    print("AI Engine: Groq Ultra-Fast LPUs (120B Model) with Gemini Fallback.\n")

    processed_count = 0
    dirty_count = 0
    pending_updates: dict[str, dict[str, Any]] = {}
    save_failed = False

    try:
        with sync_playwright() as p:
            browser = None
            try:
                browser = p.chromium.launch_persistent_context(
                    user_data_dir=user_data_dir,
                    headless=True,
                    viewport={"width": 1280, "height": 800},
                    ignore_default_args=["--enable-automation"],
                    args=["--disable-blink-features=AutomationControlled"],
                )
                page = browser.new_page()

                from playwright_stealth import Stealth

                Stealth().apply_stealth_sync(page)
                _install_ssrf_route_guard(page)

                for count, idx in enumerate(target_indices, 1):
                    row = df.loc[idx]
                    title = str(row.get("Title", "Unknown Title"))
                    url = str(row.get("Link", "")).strip()
                    inst = str(row.get("Institution/Country", "")).strip()
                    ckey = str(row.get("canonical_key") or "").strip() or identity.canonical_key_for_row(url, title, inst)

                    print(f"[{count}/{len(target_indices)}] Deep checking: {title[:55]}")
                    print(f"  -> Visiting: {url}")

                    try:
                        url = http_client.validate_public_http_url(url, allow_loopback=False)
                        page.goto(url, wait_until="domcontentloaded", timeout=20000)
                        time.sleep(1.5)
                        body_text = page.locator("body").inner_text()
                    except Exception as e:
                        print(f"  -> [!] Webpage load failed: {e}")
                        df.at[idx, "Deep Checked"] = "Failed (Load Error)"
                        pending_updates[ckey] = {"Deep Checked": "Failed (Load Error)"}
                        dirty_count += 1
                    else:
                        if not body_text or len(body_text.strip()) < 100:
                            print("  -> [!] Webpage had insufficient text (possibly blocked or empty). Skipping.")
                            df.at[idx, "Deep Checked"] = "Failed (Empty/Blocked)"
                            pending_updates[ckey] = {"Deep Checked": "Failed (Empty/Blocked)"}
                            dirty_count += 1
                        else:
                            text_to_eval = (
                                f"Original Summary Title: {title}\n"
                                f"Source URL: {url}\n\n"
                                f"Full Website Text:\n{body_text[:12000]}"
                            )

                            print("  -> Querying Groq/Gemini LPU...")
                            opp, error_msg = matcher.evaluate_opportunity(text_to_eval, allow_ollama=False)

                            if opp:
                                print(f"  -> Verdict: {opp.category.upper()} (New Score: {opp.match_score})")
                                print(f"  -> Reason: {opp.reasoning[:100]}...")

                                row_update: dict[str, Any] = {
                                    "Category": opp.category,
                                    "Match Score": opp.match_score,
                                    "AI Rationale": opp.reasoning,
                                    "Action Items": opp.action_items,
                                    "Deep Checked": "Yes",
                                }
                                norm_deadline = dates.normalize_deadline(opp.deadline)
                                if norm_deadline and norm_deadline.lower() != "unspecified":
                                    row_update["Deadline"] = norm_deadline
                                if opp.funding_status and opp.funding_status.lower() != "unspecified":
                                    row_update["Funding"] = opp.funding_status

                                for col, val in row_update.items():
                                    df.at[idx, col] = val
                                pending_updates[ckey] = row_update
                                processed_count += 1
                                dirty_count += 1
                            else:
                                print(f"  -> [!] AI evaluation error: {error_msg}")
                                err_marker = f"Error: {error_msg}"
                                df.at[idx, "Deep Checked"] = err_marker
                                pending_updates[ckey] = {"Deep Checked": err_marker}
                                dirty_count += 1

                    if dirty_count > 0 and dirty_count % 5 == 0 and pending_updates:
                        print("  [Auto-Save] Saving progress to Excel...")
                        if save_df_safely(pending_updates, excel_path):
                            pending_updates.clear()
                            print("  [Auto-Save] Saved!\n")
                        else:
                            save_failed = True
                            print("  [!] Auto-save failed; updates remain queued for final save.\n")

                    if count < len(target_indices):
                        time.sleep(1.0)
            finally:
                if browser is not None:
                    try:
                        browser.close()
                    except Exception:
                        pass

    except KeyboardInterrupt:
        print("\n[!] Deep evaluation manually interrupted by user. Saving progress so far...")
    finally:
        if dirty_count > 0 and pending_updates:
            print("\nSaving final updates and re-applying Excel formatting...")
            if save_df_safely(pending_updates, excel_path):
                pending_updates.clear()
                save_failed = False
                print(
                    f"Successfully updated {dirty_count} row(s) "
                    f"({processed_count} scholarships with full website verification)!"
                )
            else:
                save_failed = True
                print(f"[ERROR] Failed to persist {len(pending_updates)} pending update(s) to {excel_path}.")

    return not save_failed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Deep Website Evaluator")
    parser.add_argument("--limit", type=int, default=None, help="Max rows to process (e.g. 100)")
    parser.add_argument("--all-sources", action="store_true", help="Evaluate all eligible web sources")
    parser.add_argument("--auto", action="store_true", help="Run unattended in automated mode")
    args = parser.parse_args()

    sys.exit(0 if run(limit=args.limit, all_sources=True, auto=args.auto) else 1)
