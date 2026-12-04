import argparse
import os
import re
import sys
import time
from playwright.sync_api import sync_playwright

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import config
from core import dates
from core import exporter
from core import http_client
from core import matcher
from core import queue_store
from scrapers.opportunitygenie import resolve_opportunitygenie_uuid

RE_OG_SHARE = re.compile(r"opportunitygenie\.org/s/([0-9a-fA-F-]+)", re.IGNORECASE)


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


def evaluate_manual_url(raw_url: str) -> int:
    url = str(raw_url or "").strip()
    if not url:
        print("No URL provided. Exiting.")
        return 1

    try:
        url = http_client.validate_public_http_url(url, allow_loopback=False)
    except ValueError as exc:
        print(f"Invalid or disallowed URL: {exc}")
        return 1

    print(f"\n[1/3] Fetching and unrolling URL: {url}")
    final_url = url
    html_str = ""
    status_code = 0

    extracted_text = ""
    official_link = ""
    source_label = "Manual Link Submission"
    resolved = None

    og_match = RE_OG_SHARE.search(url)
    if og_match:
        print("  -> Detected OpportunityGenie share link; resolving via catalog API...")
        resolved = resolve_opportunitygenie_uuid(url)
        if resolved and resolved.get("text"):
            extracted_text = str(resolved["text"]).strip()
            official_link = str(resolved.get("link") or "").strip()
            source_label = str(resolved.get("source") or "OpportunityGenie").strip()

    if not extracted_text:
        try:
            final_url, html_str, status_code = http_client.fetch_url(url, timeout=20.0)
            final_url = final_url or url
        except Exception as e:
            print(f"  [!] Fast HTTP fetch warning: {e}")

        og_match_final = RE_OG_SHARE.search(final_url)
        if og_match_final:
            print("  -> Detected OpportunityGenie share link after redirect; resolving via catalog API...")
            resolved = resolve_opportunitygenie_uuid(final_url)
            if resolved and resolved.get("text"):
                extracted_text = str(resolved["text"]).strip()
                official_link = str(resolved.get("link") or "").strip()
                source_label = str(resolved.get("source") or "OpportunityGenie").strip()

    if not extracted_text:
        if html_str and (status_code == 0 or status_code < 400):
            parsed = http_client.extract_article_content_and_links(html_str, final_url)
            extracted_text = str(parsed.get("text") or "").strip()
            official_links = parsed.get("official_links") or []
            if official_links:
                official_link = str(official_links[0]).strip()

        if len(extracted_text) < 250:
            print("  -> Extracted text < 250 chars; falling back to Stealth Browser...")
            user_data_dir = os.path.join(config.DATA_DIR, "manual_evaluator_session")
            os.makedirs(user_data_dir, exist_ok=True)
            try:
                page_html = ""
                body_text = ""
                final_url = http_client.validate_public_http_url(final_url, allow_loopback=False)
                with sync_playwright() as p:
                    browser = p.chromium.launch_persistent_context(
                        user_data_dir=user_data_dir,
                        headless=True,
                        viewport={"width": 1280, "height": 800},
                        ignore_default_args=["--enable-automation"],
                        args=["--disable-blink-features=AutomationControlled"],
                    )
                    try:
                        page = browser.new_page()

                        from playwright_stealth import Stealth

                        Stealth().apply_stealth_sync(page)
                        _install_ssrf_route_guard(page)

                        page.goto(final_url, wait_until="domcontentloaded", timeout=25000)
                        time.sleep(2.5)
                        final_url = page.url or final_url
                        page_html = page.content()
                        body_text = page.locator("body").inner_text()
                    finally:
                        try:
                            browser.close()
                        except Exception:
                            pass

                parsed = http_client.extract_article_content_and_links(page_html, final_url)
                parsed_text = str(parsed.get("text") or "").strip()
                official_links = parsed.get("official_links") or []
                if not official_link and official_links:
                    official_link = str(official_links[0]).strip()

                if len(parsed_text) >= 100:
                    extracted_text = parsed_text
                elif body_text:
                    extracted_text = body_text.strip()
            except Exception as e:
                print(f"Failed to scrape URL: {e}")
                if not extracted_text:
                    return 1

    if not extracted_text:
        print("Failed to extract content from URL.")
        return 1

    if resolved and resolved.get("text"):
        text_to_eval = extracted_text
    else:
        text_to_eval = f"Source URL: {final_url}\n\n{extracted_text[:12000]}"

    print("[2/3] Extracted content ready.")
    print("[3/3] Feeding text to AI with your Applicant Profile...")
    result, error_msg = matcher.evaluate_opportunity(text_to_eval)

    if not result:
        print(f"\nAI Failed to evaluate. Reason: {error_msg}")
        return 1

    print("\n==================================================")
    print(f"{result.opportunity_title} ({result.institution_or_country})")
    print(f"Verdict: {result.category.upper()} (Score: {result.match_score})")
    print(f"\nReason:\n{result.reasoning}")
    print(f"\nNext Step:\n{result.action_items}")
    print("==================================================")

    result.deadline = dates.normalize_deadline(result.deadline)
    if (
        not result.application_link
        or result.application_link.strip().lower() in ("unspecified", "none", "n/a")
        or not result.application_link.strip().lower().startswith(("http://", "https://"))
    ):
        result.application_link = official_link or final_url

    replace_links: list[str] = []
    for candidate in (url, final_url, official_link, result.application_link):
        c = str(candidate or "").strip()
        if c and c.lower().startswith(("http://", "https://")) and c not in replace_links:
            replace_links.append(c)

    msg_dict = {
        "source": source_label,
        "link": final_url,
        "official_link": official_link,
        "text": text_to_eval,
        "scraped_date": dates.normalize_scraped_date(None),
        "extra_hashes": replace_links,
    }

    print("\nSaving evaluation directly to your Excel Tracker...")
    saved = exporter.export_to_excel(
        [{"opp": result, "msg": msg_dict}],
        config.OUTPUT_EXCEL_FILE,
        replace_links=replace_links,
    )

    if saved:
        queue_store.init_db()
        queue_store.mark_processed(replace_links)
        print("Done! Evaluation exported and recorded in SQLite.")
        return 0

    print("Export failed; SQLite processed_hashes were not modified.")
    return 1


def run(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Manual URL Evaluator (AI Profiler)")
    parser.add_argument("--url", default=None, help="Scholarship URL to evaluate")
    args = parser.parse_args(argv)

    print("==================================================")
    print(" Manual URL Evaluator (AI Profiler) ")
    print("==================================================")

    url = args.url
    if not url:
        url = input("\nPaste the Scholarship URL you want to evaluate: ").strip()

    return evaluate_manual_url(url)


if __name__ == "__main__":
    sys.exit(run())
