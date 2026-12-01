import argparse
import os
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

if __package__ and __package__.startswith("src."):
    from src.core import config
    from src.core import dates
    from src.core import exporter
    from src.core import matcher
    from src.core import queue_store
    from src.core import store
else:
    sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from core import config
    from core import dates
    from core import exporter
    from core import matcher
    from core import queue_store
    from core import store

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


def _is_canonical_excel(excel_path: str) -> bool:
    default_excel = os.path.abspath(getattr(config, "OUTPUT_EXCEL_FILE", ""))
    return bool(default_excel) and (
        os.path.normcase(os.path.abspath(excel_path)) == os.path.normcase(default_excel)
    )


def _extract_updates_by_key(
    updates_or_df: pd.DataFrame | dict[str, dict[str, Any]] | list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    updates_by_key: dict[str, dict[str, Any]] = {}
    if isinstance(updates_or_df, pd.DataFrame):
        for row in updates_or_df.to_dict("records"):
            ckey = store.canonical_key_for_row(
                row.get("Link", ""),
                row.get("Title", ""),
                row.get("Institution/Country", ""),
            )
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
            ckey = str(row.get("canonical_key") or "").strip() or store.canonical_key_for_row(
                row.get("Link", ""),
                row.get("Title", ""),
                row.get("Institution/Country", ""),
            )
            upd = {col: row[col] for col in MERGED_COLUMNS if col in row}
            if upd:
                updates_by_key[ckey] = upd
    return updates_by_key


def save_df_safely(
    updates_or_df: pd.DataFrame | dict[str, dict[str, Any]] | list[dict[str, Any]],
    excel_path: str,
) -> bool:
    abs_excel = os.path.abspath(excel_path)
    lock_path = abs_excel + ".lock"
    is_canonical = _is_canonical_excel(abs_excel)
    if is_canonical:
        store.bootstrap_from_excel_if_empty(excel_path=abs_excel)

    updates_by_key = _extract_updates_by_key(updates_or_df)
    updated_full_rows: list[dict[str, Any]] = []

    with queue_store.acquire_file_lock(lock_path, timeout=30.0):
        extra_sheets: list[dict[str, Any]] = []
        active_sheet_name = "Sheet1"
        if os.path.exists(abs_excel):
            try:
                with pd.ExcelFile(abs_excel) as xf:
                    if xf.sheet_names:
                        active_sheet_name = xf.sheet_names[0]
                    live_df = pd.read_excel(xf, sheet_name=active_sheet_name, keep_default_na=False)
                extra_sheets = [
                    s
                    for s in exporter._snapshot_extra_sheets(abs_excel)
                    if s.get("title") != active_sheet_name
                ]
            except Exception as e:
                print(f"  [!] Error reading live Excel before save: {e}")
                return False

            needed_cols = {col for upd in updates_by_key.values() for col in upd}
            for col in needed_cols:
                if col not in live_df.columns:
                    live_df[col] = ""
                else:
                    live_df[col] = live_df[col].astype(object)

            if updates_by_key:
                has_link = "Link" in live_df.columns
                has_title = "Title" in live_df.columns
                has_inst = "Institution/Country" in live_df.columns
                for row_idx in live_df.index:
                    ckey = store.canonical_key_for_row(
                        live_df.at[row_idx, "Link"] if has_link else "",
                        live_df.at[row_idx, "Title"] if has_title else "",
                        live_df.at[row_idx, "Institution/Country"] if has_inst else "",
                    )
                    upd = updates_by_key.get(ckey)
                    if upd is None:
                        continue
                    for col, val in upd.items():
                        live_df.at[row_idx, col] = val
                    merged_row = live_df.loc[row_idx].to_dict()
                    merged_row["archived"] = 0
                    updated_full_rows.append(merged_row)
        elif isinstance(updates_or_df, pd.DataFrame):
            live_df = updates_or_df.copy()
            updated_full_rows = [{**r, "archived": 0} for r in live_df.to_dict("records")]
        else:
            print(f"  [!] Error: Cannot save updates because {abs_excel} does not exist.")
            return False

        parent_dir = os.path.dirname(abs_excel)
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)

        tmp_path = abs_excel + ".tmp.xlsx"
        saved = False
        for attempt in range(3):
            try:
                with pd.ExcelWriter(tmp_path, engine="openpyxl") as writer:
                    live_df.to_excel(writer, sheet_name=active_sheet_name, index=False)
                if extra_sheets:
                    exporter._restore_extra_sheets(tmp_path, extra_sheets)
                exporter.apply_excel_formatting(tmp_path)
                os.replace(tmp_path, abs_excel)
                saved = True
                break
            except PermissionError:
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
                if attempt < 2:
                    print(f"  [!] Excel file is open! Retrying in 2 seconds... ({attempt + 1}/3)")
                    time.sleep(2)
                else:
                    print(f"  [!] CRITICAL: PermissionError saving {abs_excel}. Please close Excel!")
                    return False
            except Exception as e:
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
                print(f"  [!] Error saving Excel: {e}")
                return False

        if not saved:
            return False

    if is_canonical and updated_full_rows:
        store.upsert_opportunities(
            updated_full_rows,
            allow_overwrite=True,
            evaluator="deep_evaluator",
            bootstrap_excel=None,
        )
    return True


def run(limit=None, all_sources=True, auto=False) -> bool:
    print("=" * 60)
    print(" Deep Website Evaluator & Verification Engine ")
    print("=" * 60)

    excel_path = config.OUTPUT_EXCEL_FILE
    if not os.path.exists(excel_path):
        print(f"Error: Could not find {excel_path}")
        return False

    print(f"Loading {excel_path}...")
    lock_path = os.path.abspath(excel_path) + ".lock"
    try:
        with queue_store.acquire_file_lock(lock_path, timeout=30.0):
            df = pd.read_excel(excel_path, sheet_name=0, keep_default_na=False)
    except Exception as e:
        print(f"Failed to read Excel file. Please make sure it is closed! Error: {e}")
        return False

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

                for count, idx in enumerate(target_indices, 1):
                    row = df.loc[idx]
                    title = str(row.get("Title", "Unknown Title"))
                    url = str(row.get("Link", "")).strip()
                    inst = str(row.get("Institution/Country", "")).strip()
                    ckey = store.canonical_key_for_row(url, title, inst)

                    print(f"[{count}/{len(target_indices)}] Deep checking: {title[:55]}")
                    print(f"  -> Visiting: {url}")

                    try:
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
