import argparse
import os
import subprocess
import sys
import time
import urllib.parse

from bs4 import BeautifulSoup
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


def _extract_scholarship_links_from_html(html_str: str, base_url: str) -> list[str]:
    soup = BeautifulSoup(html_str, "html.parser")
    links: list[str] = []
    seen: set[str] = set()
    for a in soup.find_all("a", href=True):
        href = (a["href"] or "").strip()
        if not href:
            continue
        abs_url = urllib.parse.urljoin(base_url, href)
        parsed = urllib.parse.urlparse(abs_url)
        if "wemakescholars.com" not in parsed.netloc.lower():
            continue
        path = parsed.path.rstrip("/")
        if "/scholarship/" not in path:
            continue
        if path.endswith("/scholarship") or path.endswith("/scholarship/apply"):
            continue
        canon = http_client.canonicalize_url(f"{parsed.scheme}://{parsed.netloc}{path}")
        if canon not in seen:
            seen.add(canon)
            links.append(canon)
    return links


def _pick_external_official_link(official_links: list[str]) -> str:
    for link in official_links:
        if "wemakescholars.com" not in link.lower():
            return link
    return ""


def _sweep_search_pages_http(cat: str, pages: int) -> tuple[list[str], int]:
    all_links: list[str] = []
    seen: set[str] = set()
    failed_pages = 0
    for current_page in range(1, pages + 1):
        search_url = f"https://www.wemakescholars.com/masters-scholarships-in-{cat}-to-study-abroad?page={current_page}"
        print(f"  -> [Page {current_page}/{pages}] Fetching (HTTP): {search_url}")
        try:
            final_url, html_str, status = http_client.fetch_url(search_url, timeout=25.0)
            if status >= 400 or not html_str or len(html_str) < 500:
                print(f"    [!] HTTP {status} on page {current_page}.")
                failed_pages += 1
                continue
            low_html = html_str[:2000].lower()
            if "attention required" in low_html or "just a moment" in low_html or "cf-browser-verification" in low_html:
                print(f"    [!] Anti-bot / Cloudflare challenge on page {current_page}.")
                failed_pages += 1
                continue
            page_links = _extract_scholarship_links_from_html(html_str, final_url)
            print(f"    Found {len(page_links)} scholarship links on page {current_page}.")
            for link in page_links:
                if link not in seen:
                    seen.add(link)
                    all_links.append(link)
        except Exception as exc:
            print(f"    [!] HTTP fetch note on page {current_page}: {exc}")
            failed_pages += 1
    return all_links, failed_pages


def _sweep_search_pages_playwright(cat: str, pages: int) -> tuple[list[str], int]:
    user_data_dir = os.path.join(config.DATA_DIR, "wemakescholars_session")
    os.makedirs(user_data_dir, exist_ok=True)
    all_links: list[str] = []
    seen: set[str] = set()
    failed_pages = 0

    with sync_playwright() as p:
        browser = p.chromium.launch_persistent_context(
            user_data_dir=user_data_dir,
            headless=False,
            viewport={"width": 1280, "height": 800},
            ignore_default_args=["--enable-automation"],
            args=["--disable-blink-features=AutomationControlled"],
        )
        page = None
        try:
            page = browser.new_page()
            from playwright_stealth import Stealth

            Stealth().apply_stealth_sync(page)

            for current_page in range(1, pages + 1):
                search_url = (
                    f"https://www.wemakescholars.com/masters-scholarships-in-{cat}-to-study-abroad?page={current_page}"
                )
                print(f"  -> [Page {current_page}/{pages}] Fetching (Browser fallback): {search_url}")
                nav_failed = False
                resp = None
                try:
                    resp = page.goto(search_url, wait_until="domcontentloaded", timeout=45000)
                except Exception as exc:
                    print(f"    [!] Navigation note: {exc}")
                    nav_failed = True
                if resp is not None and resp.status >= 400:
                    nav_failed = True

                time.sleep(3)
                try:
                    page_title = page.title()
                except Exception as exc:
                    print(f"    [!] Failed to read page title: {exc}")
                    failed_pages += 1
                    continue

                if "Attention Required" in page_title or "Cloudflare" in page_title or "Just a moment" in page_title:
                    print("    [!] Anti-bot / Cloudflare verification page encountered; skipping automated extraction.")
                    failed_pages += 1
                    continue

                try:
                    for _ in range(4):
                        page.keyboard.press("PageDown")
                        time.sleep(0.8)

                    page_links = _extract_scholarship_links_from_html(page.content(), page.url)
                except Exception as exc:
                    print(f"    [!] Failed to extract links on page {current_page}: {exc}")
                    failed_pages += 1
                    continue

                if nav_failed and not page_links:
                    failed_pages += 1
                print(f"    Found {len(page_links)} scholarship links on page {current_page}.")
                for link in page_links:
                    if link not in seen:
                        seen.add(link)
                        all_links.append(link)
        finally:
            if page is not None:
                try:
                    page.close()
                except Exception:
                    pass
            try:
                browser.close()
            except Exception as exc:
                print(f"  [!] Warning closing browser: {exc}")
    return all_links, failed_pages


def run(argv=None) -> int:
    parser = argparse.ArgumentParser(description="WeMakeScholars Physics Masters Scraper")
    parser.add_argument("--pages", type=int, default=1, help="Number of search pages to sweep (Default: 1)")
    parser.add_argument(
        "--category",
        type=str,
        default="physics",
        help="Discipline slug (Default: physics, e.g. applied-physics, astronomy)",
    )
    parser.add_argument("--no-eval", action="store_true", help="Skip running backlog evaluation after scraping")
    args = parser.parse_args(argv)

    cat = args.category.strip()

    print("=" * 60)
    print(" PIPELINE: WeMakeScholars (Target 4) ")
    print(f" URL: https://www.wemakescholars.com/masters-scholarships-in-{cat}-to-study-abroad")
    print(f" Mode: Fast HTTP + Stealth Fallback ({args.pages} page(s), category='{cat}') + AI Backlog")
    print("=" * 60)

    queue_store.init_db()

    print(f"\n[Step 1/4] Sweeping {args.pages} search result page(s) for '{cat}' Masters...")
    unique_links, http_failed_pages = _sweep_search_pages_http(cat, args.pages)
    used_playwright = False
    pw_failed_pages = 0
    if not unique_links:
        print("  -> HTTP sweep returned 0 links; falling back to Stealth Chromium...")
        used_playwright = True
        try:
            unique_links, pw_failed_pages = _sweep_search_pages_playwright(cat, args.pages)
        except Exception as exc:
            print(f"  [!] Stealth Chromium fallback failed: {exc}")
            pw_failed_pages = args.pages

    if args.pages > 0 and not unique_links:
        if (used_playwright and pw_failed_pages >= args.pages) or (
            not used_playwright and http_failed_pages >= args.pages
        ):
            print("\n[!] Every search page failed or hit anti-bot verification with 0 links discovered.")
            return 1

    print(
        f"\n[Step 2/4] Discovered {len(unique_links)} unique scholarship opportunity URLs across {args.pages} page(s)."
    )

    existing_backlog = queue_store.load_backlog()
    backlog_links = {
        http_client.canonicalize_url(m.get("link", ""))
        for m in existing_backlog
        if m.get("link")
    }
    existing_texts = {m.get("text", "") for m in existing_backlog}

    print("\n[Step 3/4] Cross-referencing against SQLite and local backlog queue...")
    new_links: list[str] = []
    for link in unique_links:
        canon_l = http_client.canonicalize_url(link.strip())
        if queue_store.is_processed_or_suppressed([link, canon_l]):
            continue
        if canon_l in backlog_links:
            continue
        new_links.append(canon_l)
        backlog_links.add(canon_l)

    print(
        f"  -> Found {len(new_links)} BRAND NEW scholarships to deeply scrape "
        f"({len(unique_links) - len(new_links)} already processed/queued)."
    )

    new_items: list[dict] = []
    try:
        if new_links:
            print(f"\n[Step 4/4] Deep-scraping {len(new_links)} new opportunities into backlog queue...")
            for idx, link in enumerate(new_links):
                print(f"  [{idx + 1}/{len(new_links)}] Extracting: {link}")
                try:
                    final_url, html_str, status = http_client.fetch_url(link, timeout=25.0)
                    if status >= 400 or not html_str:
                        print(f"    [!] HTTP {status} for {link}. Skipping.")
                        continue
                    extracted = http_client.extract_article_content_and_links(html_str, final_url)
                    body_text = extracted.get("text", "").strip()
                except Exception as exc:
                    print(f"    [!] Failed to extract page body: {exc}")
                    continue

                if len(body_text) < 200:
                    print("    [!] Page body empty or blocked. Skipping.")
                    continue

                text_to_eval = f"Source URL: {final_url}\n\nFull Webpage Content:\n{body_text[:12000]}"
                if text_to_eval not in existing_texts:
                    slug_title = link.rstrip("/").split("/")[-1].replace("-", " ").title()
                    title = (extracted.get("title") or "").strip() or slug_title
                    official_link = _pick_external_official_link(extracted.get("official_links") or [])
                    msg_dict = {
                        "source": "WeMakeScholars",
                        "link": final_url or link,
                        "official_link": official_link,
                        "title": title,
                        "text": text_to_eval,
                        "scraped_date": dates.normalize_scraped_date(None),
                    }
                    new_items.append(msg_dict)
                    existing_texts.add(text_to_eval)
                    print(f"    + Prepared for AI backlog queue: {title[:60]}")
        else:
            print("\n[Step 4/4] No new scholarships to deep-scrape.")
    finally:
        if new_items:
            added = queue_store.append_to_backlog(new_items)
            print(f"\nSuccessfully queued {added} WeMakeScholars opportunities atomically.")

    print("\n" + "=" * 60)
    print(" WeMakeScholars Pipeline Scrape Finished ")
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
