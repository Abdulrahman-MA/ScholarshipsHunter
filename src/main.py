import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import time
from urllib.parse import urlparse

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from core import config, dates, exporter, http_client, queue_store
from core.matcher import evaluate_opportunity

AGGREGATOR_HOSTS = (
    "fullyscholarships.com",
    "globalgleaning.com",
    "brightscholarship.com",
    "scholarshipscorner.website",
    "opportunitiescorners.com",
    "premium-essay-writers.com",
    "euromagopportunities.org",
    "hussainsilat.com",
    "opportunitygenie.org",
    "tinyurl.com",
    "bit.ly",
    "t.co",
    "cutt.ly",
    "rb.gy",
    "is.gd",
    "ow.ly",
    "buff.ly",
    "shorturl.at",
    "lnkd.in",
)

TRANSIENT_ERROR_TOKENS = (
    "no api keys",
    "exhausted",
    "429",
    "503",
    "quota",
    "limit",
    "timeout",
    "timed out",
    "connection",
    "refused",
)


def _is_aggregator_url(url: str) -> bool:
    if not url or not url.startswith(("http://", "https://")):
        return False
    host = (urlparse(url).hostname or "").lower()
    if not host:
        return False
    return any(host == agg or host.endswith("." + agg) for agg in AGGREGATOR_HOSTS)


def _enrich_application_link(opp, msg: dict) -> None:
    current = (getattr(opp, "application_link", "") or "").strip()
    official = (msg.get("official_link") or "").strip()
    source_link = (msg.get("link") or "").strip()
    if official.startswith(("http://", "https://")):
        if current in ("", "Unspecified", "N/A") or _is_aggregator_url(current):
            opp.application_link = official
            return
        if source_link.startswith(("http://", "https://")) and (
            http_client.canonicalize_url(current) == http_client.canonicalize_url(source_link)
        ):
            opp.application_link = official
            return
    if current in ("", "Unspecified", "N/A") and source_link.startswith(("http://", "https://")):
        opp.application_link = source_link


def _collect_msg_keys(msg: dict) -> list[str]:
    keys = []
    for candidate in (
        msg.get("text", ""),
        msg.get("link", ""),
        *(msg.get("extra_hashes") or []),
    ):
        if isinstance(candidate, str) and candidate.strip():
            keys.append(candidate.strip())
    return keys


def _flush_evaluated(evaluated_opps: list[dict]) -> bool:
    if not evaluated_opps:
        return True
    saved = exporter.export_to_excel(evaluated_opps, config.OUTPUT_EXCEL_FILE)
    if not saved:
        print("\n[!] Failed to export batch to Excel. Evaluated items remain safely in backlog.")
        return False
    processed_keys: list[str] = []
    backlog_keys: list[str] = []
    for item in evaluated_opps:
        raw_msg = item["msg"]
        saved_opp = item["opp"]
        for candidate in (
            raw_msg.get("text", ""),
            raw_msg.get("link", ""),
            raw_msg.get("official_link", ""),
            getattr(saved_opp, "application_link", ""),
            *(raw_msg.get("extra_hashes") or []),
        ):
            if isinstance(candidate, str) and candidate.strip() and candidate.strip() not in ("Unspecified", "N/A"):
                processed_keys.append(candidate.strip())
        backlog_keys.extend(_collect_msg_keys(raw_msg))
    if processed_keys:
        queue_store.mark_processed(processed_keys)
    if backlog_keys:
        queue_store.remove_from_backlog(backlog_keys)
    evaluated_opps.clear()
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="ScholarshipsHunter Portal & Backlog Evaluator")
    parser.add_argument("--mode", type=str, choices=["backlog", "portals"], default="backlog", help="Execution mode")
    parser.add_argument("--limit", type=int, default=0, help="Maximum number of backlog items to evaluate (0 = all)")
    args = parser.parse_args()

    os.makedirs(config.DATA_DIR, exist_ok=True)
    queue_store.init_db()

    if args.mode == "portals":
        portal_script = os.path.join(SRC_DIR, "scrapers", "portal_feeds.py")
        print("[Mode: portals] Harvesting configured portals and seed links before evaluation...")
        harvest_proc = subprocess.run(
            [sys.executable, portal_script, "--portal", "all", "--pages", "2", "--include-seeds", "--no-eval"],
            check=False,
        )
        if harvest_proc.returncode != 0:
            print(f"[!] Portal harvest failed with exit code {harvest_proc.returncode}")
            return harvest_proc.returncode

    lock_path = os.path.join(config.DATA_DIR, "backlog_evaluation.lock")
    had_fatal_error = False
    try:
        with queue_store.acquire_file_lock(lock_path, timeout=5.0):
            queue = queue_store.load_backlog()
            if not queue:
                print("No pending messages in the backlog queue to evaluate.")
                return 0

            print(f"Loaded {len(queue)} pending item(s) from the backlog queue.")
            evaluated_opps: list[dict] = []
            eval_attempts = 0

            try:
                for idx, msg in enumerate(queue):
                    text = msg.get("text", "")
                    msg_keys = _collect_msg_keys(msg)

                    if len(text.split()) < 10:
                        if msg_keys:
                            queue_store.remove_from_backlog(msg_keys)
                        continue

                    if msg_keys and queue_store.is_processed_or_suppressed(msg_keys):
                        title_preview = msg.get("title", "") or msg.get("opportunity_title", "")
                        print(f"  [{idx + 1}/{len(queue)}] Already processed or suppressed. Skipping '{title_preview[:40]}'...")
                        queue_store.remove_from_backlog(msg_keys)
                        continue

                    raw_deadline = msg.get("deadline")
                    if raw_deadline and dates.is_deadline_expired(raw_deadline):
                        print(f"  [{idx + 1}/{len(queue)}] Expired deadline ({raw_deadline}). Suppressing and skipping.")
                        if msg_keys:
                            queue_store.mark_suppressed(msg_keys, reason="expired_pre_eval")
                            queue_store.remove_from_backlog(msg_keys)
                        continue

                    if args.limit > 0 and eval_attempts >= args.limit:
                        print(f"\nReached evaluation cap (--limit={args.limit}). Stopping cleanly.")
                        break

                    eval_text = text
                    if len(text.split()) < 75:
                        target_url = (msg.get("link") or "").strip()
                        if not target_url.startswith(("http://", "https://")):
                            urls = re.findall(r'https?://[^\s<>"]+|www\.[^\s<>"]+', text)
                            if urls:
                                target_url = urls[0].rstrip(".,;:)")
                                if target_url.startswith("www."):
                                    target_url = f"https://{target_url}"
                        if target_url.startswith(("http://", "https://")):
                            try:
                                final_url, html_str, status = http_client.fetch_url(target_url, timeout=20.0)
                                if status < 400 and html_str:
                                    extracted = http_client.extract_article_content_and_links(html_str, final_url)
                                    extracted_text = extracted.get("text", "")
                                    if len(extracted_text) > 200:
                                        print(f"  -> Hydrated full webpage text ({len(extracted_text[:10000])} chars) from {final_url}.")
                                        eval_text = f"{text}\n\n[Full Webpage Text from {final_url}]:\n{extracted_text[:10000]}"
                                        msg["deep_checked"] = "Yes"
                                        official_links = extracted.get("official_links") or []
                                        if official_links and not msg.get("official_link"):
                                            msg["official_link"] = official_links[0]
                                        if final_url and final_url != target_url:
                                            extras = list(msg.get("extra_hashes") or [])
                                            if final_url not in extras:
                                                extras.append(final_url)
                                                msg["extra_hashes"] = extras
                            except Exception:
                                pass
                    else:
                        msg["deep_checked"] = "Yes"

                    print(f"Evaluating item {idx + 1}/{len(queue)}...")
                    eval_attempts += 1
                    opp, error_msg = evaluate_opportunity(eval_text)

                    if opp:
                        _enrich_application_link(opp, msg)
                        opp.deadline = dates.normalize_deadline(opp.deadline)
                        evaluated_opps.append({"opp": opp, "msg": msg})

                        if len(evaluated_opps) >= 5:
                            print("\n[Auto-Save] Saving batch to Excel & SQLite...")
                            if not _flush_evaluated(evaluated_opps):
                                had_fatal_error = True
                                break
                            print("Batch successfully secured.")
                    else:
                        err_lower = (error_msg or "").lower()
                        is_transient = (not error_msg) or any(tok in err_lower for tok in TRANSIENT_ERROR_TOKENS)
                        if is_transient:
                            print(f"\n[!] API/Config limitation: {error_msg or 'Unknown transient error'}")
                            print("[!] Preserving all remaining backlog items for the next run.")
                            if not _flush_evaluated(evaluated_opps):
                                had_fatal_error = True
                            break

                        print(f"  [!] Permanent content error ({error_msg}). Moving item to DLQ...")
                        failed_msg = {
                            "timestamp": datetime.datetime.now().isoformat(),
                            "source": msg.get("source", msg.get("sender", "Unknown")),
                            "link": msg.get("link", ""),
                            "raw_text": text,
                            "error_reason": error_msg,
                        }
                        with open(config.DLQ_FILE, "a", encoding="utf-8") as f:
                            f.write(json.dumps(failed_msg, ensure_ascii=False) + "\n")
                        if msg_keys:
                            queue_store.remove_from_backlog(msg_keys)

                    time.sleep(2)
            except KeyboardInterrupt:
                print("\n[!] Script manually stopped by user. Saving current progress...")
            except Exception as exc:
                print(f"\n[!] Unexpected evaluation error: {exc}")
                had_fatal_error = True
            finally:
                if evaluated_opps:
                    print(f"\nExporting final batch of {len(evaluated_opps)} opportunities to {config.OUTPUT_EXCEL_FILE}...")
                    if _flush_evaluated(evaluated_opps):
                        print("Data safely saved.")
                    else:
                        had_fatal_error = True
                else:
                    print("\nBacklog run complete.")
    except (TimeoutError, BlockingIOError):
        print("\n  [!] Another process is already actively evaluating the backlog.")
        print("  [!] Skipping duplicate evaluation to save tokens and prevent collisions.")
        return 0

    return 1 if had_fatal_error else 0


if __name__ == "__main__":
    sys.exit(main())
