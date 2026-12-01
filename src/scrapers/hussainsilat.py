import argparse
import os
import subprocess
import sys

from bs4 import BeautifulSoup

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
    parser = argparse.ArgumentParser(description="Hussain Silat Italian Public Universities Directory Scraper")
    parser.add_argument("--no-eval", action="store_true", help="Skip running main.py backlog evaluation after scraping")
    args = parser.parse_args(argv)

    print("=" * 60)
    print(" PIPELINE: Hussain Silat (Target 7) ")
    print(" URL: https://hussainsilat.com/italian-public-universities/")
    print(" Mode: Fast HTML Table Extraction + DSU Regional Metadata + AI Backlog")
    print("=" * 60)

    target_url = "https://hussainsilat.com/italian-public-universities/"
    print(f"\n[Step 1/5] Connecting to Italian Universities Directory: {target_url}")

    html_content = ""
    try:
        _, html_content, status = http_client.fetch_url(target_url, timeout=30.0)
        if status >= 400 or not html_content:
            raise RuntimeError(f"HTTP {status}")
        print(f"  -> Successfully downloaded directory page ({len(html_content):,} chars).")
    except Exception as exc:
        print(f"  [!] Failed to fetch {target_url}: {exc}")
        local_cache = os.path.join(config.DATA_DIR, "hussainsilat.html")
        if os.path.exists(local_cache):
            print(f"  -> Falling back to local cached copy: {local_cache}")
            with open(local_cache, "r", encoding="utf-8", errors="replace") as f:
                html_content = f.read()
        else:
            print("  [!] No local cache available. Exiting scraper.")
            return 1

    print("\n[Step 2/5] Parsing HTML table structure for public universities...")
    soup = BeautifulSoup(html_content, "html.parser")
    table = soup.find("table")
    if not table:
        print("  [!] No table found on the page.")
        return 1

    rows = table.find_all("tr")
    print(f"  -> Discovered table with {len(rows)} total rows.")

    queue_store.init_db()
    existing_backlog = queue_store.load_backlog()
    existing_links = {
        http_client.canonicalize_url(m.get("link", ""))
        for m in existing_backlog
        if m.get("link")
    }
    existing_texts = {m.get("text", "") for m in existing_backlog}

    new_items: list[dict] = []
    scraped_count = 0
    expired_count = 0

    print("\n[Step 3/5] Extracting university application portals, admission fees, and EMI waivers...")
    print("[Step 4/5] Binding Italian Regional DSU Full-Ride scholarship metadata...")

    for r in rows[1:]:
        tds = r.find_all("td")
        if len(tds) < 9:
            continue

        uni_name = tds[1].text.strip()
        if not uni_name or "whatsapp" in uni_name.lower() or "facebook" in uni_name.lower():
            continue

        app_link = ""
        a_tag = tds[2].find("a")
        if a_tag and a_tag.get("href"):
            app_link = a_tag["href"].strip()

        blog_link = ""
        if len(tds) > 3:
            b_tag = tds[3].find("a")
            if b_tag and b_tag.get("href"):
                blog_link = b_tag["href"].strip()

        primary_link = app_link or blog_link or target_url

        fee = tds[4].text.strip() if len(tds) > 4 else "Unspecified"
        eng_cert = tds[5].text.strip() if len(tds) > 5 else "English Proficiency"
        admission_date = tds[6].text.strip() if len(tds) > 6 else ""
        raw_deadline = tds[7].text.strip() if len(tds) > 7 else ""
        status = tds[8].text.strip() if len(tds) > 8 else "Upcoming"
        cgpa_req = tds[9].text.strip() if len(tds) > 9 else "No strict CGPA requirement"

        scraped_count += 1

        norm_deadline = dates.normalize_deadline(raw_deadline)
        if dates.is_deadline_expired(norm_deadline):
            expired_count += 1
            continue

        unique_key = f"Italy_Uni_{uni_name}_{primary_link}"
        check_keys = [unique_key] + ([primary_link] if primary_link != target_url else [])

        if queue_store.is_processed_or_suppressed(check_keys):
            continue

        canon_link = http_client.canonicalize_url(primary_link)
        if primary_link != target_url and canon_link in existing_links:
            continue

        deadline_display = norm_deadline if norm_deadline != "Unspecified" else (
            raw_deadline if raw_deadline else "Check university portal / Rolling admission calls"
        )
        start_text = admission_date if admission_date else "Check portal"

        text_to_eval = (
            f"Opportunity: {uni_name} - Master of Science & Regional DSU Scholarship\n"
            f"Institution / Country: {uni_name}, Italy\n"
            f"Official Application Portal: {primary_link}\n"
            f"Blog Tutorial / Guide: {blog_link if blog_link else 'N/A'}\n"
            f"Admission Application Fee: {fee}\n"
            f"English Language Requirement: {eng_cert} (English Proficiency Certificate accepted by most Italian public universities)\n"
            f"Estimated Admission Date: {start_text}\n"
            f"Application Deadline: {deadline_display}\n"
            f"Current Call Status: {status}\n"
            f"Academic / CGPA Requirement: {cgpa_req}\n\n"
            f"Funding & Scholarship Structure:\n"
            f"- Regional DSU Scholarship (Diritto allo Studio Universitario / ER.GO / LazioDiSCo / EDiSU):\n"
            f"  All admitted international students from developing / non-EU nations (including Egypt) with an equivalent family income (ISEE-Parificato) below €25,000 to €30,000 are eligible for full regional support.\n"
            f"  Benefits: 100% Tuition Fee Waiver, Free University Housing / Accommodation Subsidy, Free University Canteen Meals, and an annual cash stipend of approximately €7,000 to €8,500/year.\n"
            f"- University Merit Scholarships: Many Italian public universities offer automatic or competitive institutional merit awards (€5,000 - €10,000/yr) for high-achieving STEM applicants.\n"
            f"Eligible Programs: Master of Science (MSc) taught in English in Physics, Theoretical Physics, Applied & Nuclear Physics, Materials Science, Data Science, and Engineering."
        )

        if text_to_eval in existing_texts:
            continue

        msg_dict = {
            "source": "Hussain Silat (Italy Universities)",
            "link": primary_link,
            "official_link": app_link if app_link.startswith(("http://", "https://")) else "",
            "title": f"{uni_name} - MSc & DSU Scholarship",
            "deadline": norm_deadline,
            "extra_hashes": [unique_key],
            "text": text_to_eval,
            "scraped_date": dates.normalize_scraped_date(None),
        }
        new_items.append(msg_dict)
        existing_texts.add(text_to_eval)
        if primary_link != target_url:
            existing_links.add(canon_link)
        print(f"    + [NEW] {uni_name[:45]} | Fee: {fee} | Deadline: {deadline_display}")

    if len(rows) > 1 and scraped_count == 0:
        print("  [!] Table had data rows, but 0 university items parsed (column structure may have shifted).")
        return 1

    added = queue_store.append_to_backlog(new_items) if new_items else 0
    print(
        f"\n[Step 5/5] Processed {scraped_count} universities ({expired_count} expired skipped). "
        f"Queued {added} BRAND NEW opportunities atomically."
    )

    print("\n" + "=" * 60)
    print(" Hussain Silat Pipeline Scrape Finished ")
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
