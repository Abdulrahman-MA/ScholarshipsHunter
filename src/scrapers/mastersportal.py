import argparse
import os
import subprocess
import sys
import time

from playwright.sync_api import sync_playwright

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from core import config, dates, http_client, queue_store


def run(argv=None) -> int:
    parser = argparse.ArgumentParser(description="MastersPortal Physics Scholarships Scraper")
    parser.add_argument("--pages", type=int, default=1, help="Number of search result pages to sweep (Default: 1)")
    parser.add_argument(
        "--discipline",
        type=str,
        default="physics",
        help="Field slug (Default: physics, e.g. astronomy-space-sciences)",
    )
    parser.add_argument("--no-eval", action="store_true", help="Skip running backlog evaluation after scraping")
    args = parser.parse_args(argv)

    discipline = args.discipline.strip()

    print("=" * 60)
    print(" PIPELINE: MastersPortal (Target 6) ")
    print(f" URL: https://www.mastersportal.com/search/scholarships/master/{discipline}")
    print(f" Mode: Stealth Browser Extraction ({args.pages} page(s), discipline='{discipline}') + AI Backlog")
    print("=" * 60)

    user_data_dir = os.path.join(config.DATA_DIR, "mastersportal_session")
    os.makedirs(user_data_dir, exist_ok=True)
    print(f"\n[Step 1/5] Initializing persistent Stealth Chromium context ({user_data_dir})...")

    queue_store.init_db()
    new_items: list[dict] = []

    with sync_playwright() as p:
        browser = p.chromium.launch_persistent_context(
            user_data_dir=user_data_dir,
            headless=False,
            viewport={"width": 1280, "height": 800},
            ignore_default_args=["--enable-automation"],
            args=["--disable-blink-features=AutomationControlled"],
        )
        try:
            page = browser.new_page()
            from playwright_stealth import Stealth

            Stealth().apply_stealth_sync(page)

            print(f"\n[Step 2/5] Sweeping {args.pages} search result page(s) for '{discipline}' Master scholarships...")
            all_links: list[str] = []
            for current_page in range(1, args.pages + 1):
                if current_page == 1:
                    search_url = f"https://www.mastersportal.com/search/scholarships/master/{discipline}"
                else:
                    search_url = (
                        f"https://www.mastersportal.com/search/scholarships/master/{discipline}?page={current_page}"
                    )

                print(f"  -> [Page {current_page}/{args.pages}] Fetching: {search_url}")
                try:
                    page.goto(search_url, wait_until="domcontentloaded", timeout=45000)
                except Exception as exc:
                    print(f"    [!] Navigation note: {exc}")

                time.sleep(5)

                page_title = page.title()
                if "Attention Required" in page_title or "Cloudflare" in page_title or "Just a moment" in page_title:
                    print("    [!] Anti-bot / Cloudflare verification page encountered; skipping automated extraction.")
                    continue

                for _ in range(3):
                    page.keyboard.press("PageDown")
                    time.sleep(1)

                links = page.evaluate(
                    """() => {
                        const anchors = Array.from(document.querySelectorAll('a'));
                        return anchors
                            .map(a => a.href)
                            .filter(href => href && href.includes('/scholarships/') && !href.includes('/search/') && !href.includes('\\x23'));
                    }"""
                )

                unique_page_links = list(dict.fromkeys(links))
                print(f"    Found {len(unique_page_links)} scholarship links on page {current_page}.")
                all_links.extend(unique_page_links)

            unique_links = list(dict.fromkeys(all_links))
            print(
                f"\n[Step 3/5] Discovered {len(unique_links)} unique physics scholarship URLs across {args.pages} page(s)."
            )

            existing_backlog = queue_store.load_backlog()
            backlog_links = {
                http_client.canonicalize_url(m.get("link", ""))
                for m in existing_backlog
                if m.get("link")
            }
            existing_texts = {m.get("text", "") for m in existing_backlog}

            print("\n[Step 4/5] Cross-referencing against SQLite and local backlog queue...")
            new_links: list[str] = []
            for link in unique_links:
                clean_l = link.strip()
                canon_l = http_client.canonicalize_url(clean_l)
                if queue_store.is_processed_or_suppressed([clean_l, canon_l]):
                    continue
                if canon_l in backlog_links:
                    continue
                new_links.append(clean_l)
                backlog_links.add(canon_l)

            print(
                f"  -> Found {len(new_links)} BRAND NEW scholarships to deeply scrape "
                f"({len(unique_links) - len(new_links)} already processed/queued)."
            )

            if new_links:
                print(f"\n[Step 5/5] Deep-scraping {len(new_links)} new opportunities into backlog queue...")
                for idx, link in enumerate(new_links):
                    print(f"  [{idx + 1}/{len(new_links)}] Extracting: {link}")
                    try:
                        page.goto(link, wait_until="domcontentloaded", timeout=30000)
                        time.sleep(3)
                        page.keyboard.press("PageDown")
                        time.sleep(1)
                        body_text = page.locator("body").inner_text()
                    except Exception as exc:
                        print(f"    [!] Failed to read page text: {exc}")
                        continue

                    if not body_text or len(body_text.strip()) < 50:
                        print("    [!] Page content was empty or blocked. Skipping.")
                        continue

                    text_to_eval = f"Source URL: {link}\n\nFull Webpage Content:\n{body_text[:12000]}"
                    if text_to_eval not in existing_texts:
                        title = link.rstrip("/").split("/")[-1].replace(".html", "").replace("-", " ").title()
                        msg_dict = {
                            "source": "MastersPortal",
                            "link": link,
                            "title": title,
                            "text": text_to_eval,
                            "scraped_date": dates.normalize_scraped_date(None),
                        }
                        new_items.append(msg_dict)
                        existing_texts.add(text_to_eval)
                        print(f"    + Prepared for AI backlog queue: {link}")
            else:
                print("\n[Step 5/5] No new scholarships to deep-scrape.")
        finally:
            browser.close()

    if new_items:
        added = queue_store.append_to_backlog(new_items)
        print(f"\nSuccessfully queued {added} new MastersPortal scholarships atomically.")

    print("\n" + "=" * 60)
    print(" MastersPortal Pipeline Scrape Finished ")
    print("=" * 60)

    if not args.no_eval:
        pending = queue_store.load_backlog()
        if pending:
            print(f"\nStarting AI Evaluation Pipeline for {len(pending)} pending backlog items...")
            subprocess.run([sys.executable, os.path.join(SRC_DIR, "main.py"), "--mode", "backlog"], check=False)
        else:
            print("\nBacklog queue is currently clear.")

    return 0


if __name__ == "__main__":
    sys.exit(run())
