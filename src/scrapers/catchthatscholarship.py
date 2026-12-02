import json
import os
import re
import subprocess
import sys
import urllib.parse

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from core import config, dates, exporter, http_client, queue_store
from core.matcher import OpportunityExtraction

EUROPEAN_LOCATIONS = {
    "europe",
    "eu",
    "uk",
    "united kingdom",
    "england",
    "scotland",
    "wales",
    "germany",
    "france",
    "italy",
    "spain",
    "netherlands",
    "holland",
    "sweden",
    "switzerland",
    "norway",
    "denmark",
    "finland",
    "belgium",
    "austria",
    "portugal",
    "poland",
    "ireland",
    "czechia",
    "czech republic",
    "hungary",
    "greece",
    "romania",
    "estonia",
    "latvia",
    "lithuania",
    "slovakia",
    "slovenia",
    "croatia",
    "bulgaria",
    "luxembourg",
    "iceland",
    "malta",
    "cyprus",
}

RESTRICTED_NON_EGYPT_ORIGINS = {
    "eu",
    "eea",
    "eu/eea",
    "eu citizens",
    "usa",
    "us",
    "us citizens",
    "uk",
    "canada",
    "australia",
    "asean",
    "indonesia",
    "india",
    "pakistan",
    "china",
}


_SHORT_EUROPEAN_RE = re.compile(r"\b(?:eu|uk)\b")
_US_OR_CANADA_RE = re.compile(r"\b(?:us|usa|u\.s\.|u\.s\.a\.|united states|canada)\b")


def _is_european(country: str) -> bool:
    low = (country or "").strip().lower()
    if _SHORT_EUROPEAN_RE.search(low):
        return True
    return any(loc in low for loc in EUROPEAN_LOCATIONS if loc not in ("eu", "uk"))


def _is_us_or_canada(country: str) -> bool:
    low = (country or "").strip().lower()
    return bool(_US_OR_CANADA_RE.search(low))


def _has_full_or_substantial_funding(amount: str, coverage: str = "") -> bool:
    if (coverage or "").strip().lower() == "full":
        return True
    low = (amount or "").strip().lower()
    if not low or any(bad in low for bad in ("partial", "unspecified", "self", "check", "varies", "tuition only")):
        return False
    return any(
        tok in low
        for tok in ("full", "100%", "stipend", "all expenses", "living", "generous", "comprehensive", "tuition +")
    )


def _score_item(
    fields: list[str],
    levels: list[str],
    amount: str,
    country: str,
    coverage: str = "",
) -> tuple[int, str, str]:
    norm_levels = [str(lvl).strip().lower() for lvl in (levels or [])]
    norm_fields = [str(f).strip().lower() for f in (fields or [])]
    has_master_or_other = any(lvl in norm_levels for lvl in ("master", "other", "all"))
    is_direct_entry_phd = ("phd" in norm_levels) and _is_us_or_canada(country)
    is_phd_only = ("phd" in norm_levels) and not has_master_or_other

    if is_phd_only and _is_european(country):
        return (
            45,
            "Red",
            "PhD-only listing in Europe without Master's/other track (requires completed Master's degree).",
        )

    science_eligible = ("science" in norm_fields) or ("*" in norm_fields)
    if (
        science_eligible
        and _has_full_or_substantial_funding(amount, coverage)
        and (has_master_or_other or is_direct_entry_phd)
    ):
        return (
            85,
            "Green",
            "Science-eligible opportunity with full/substantial funding and Master's/direct-entry PhD level.",
        )

    return (
        65,
        "Yellow",
        "Partial/unspecified funding or Engineering/IT track; verify physics alignment and living stipend.",
    )


def _load_catalog_items(html: str, page_url: str) -> list[dict]:
    data_match = re.search(r'const\s+DATA_URL\s*=\s*"([^"]+)"', html)
    if data_match:
        data_rel = data_match.group(1).replace("\\/", "/")
        data_url = urllib.parse.urljoin(page_url, data_rel)
        print(f"  -> Found JSON catalog endpoint: {data_url}")
        _, payload = http_client.fetch_json(data_url, timeout=30.0)
        rows = payload.get("rows", []) if isinstance(payload, dict) else payload
        normalized: list[dict] = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            normalized.append(
                {
                    "title": r.get("t", "Unknown Scholarship"),
                    "country": r.get("c", "International"),
                    "levels": r.get("l", []),
                    "fields": r.get("f", []),
                    "fields_text": r.get("ft", ""),
                    "coverage": r.get("cv", ""),
                    "amount": r.get("a", "Unspecified Funding"),
                    "deadline": r.get("d", ""),
                    "origin": r.get("e", ""),
                    "official_url": r.get("u", ""),
                    "internal_link": r.get("g", ""),
                    "excluded_iso": r.get("ex", []) or [],
                    "included_iso": r.get("in", []) or [],
                }
            )
        return normalized

    legacy_match = re.search(r"const\s+scholarshipDatabase\s*=\s*(\[.*?\]);", html, re.DOTALL | re.IGNORECASE)
    if legacy_match:
        js_array = legacy_match.group(1)
        node_code = f"""
        const data = {js_array};
        console.log(JSON.stringify(data));
        """
        result = subprocess.run(["node", "-e", node_code], capture_output=True, text=True, encoding="utf-8", check=True)
        return json.loads(result.stdout)

    raise RuntimeError("Could not locate DATA_URL JSON endpoint or legacy scholarshipDatabase array.")


def _is_egypt_eligible(item: dict) -> bool:
    excluded = [str(c).strip().upper() for c in (item.get("excluded_iso") or [])]
    if "EG" in excluded:
        return False
    included = [str(c).strip().upper() for c in (item.get("included_iso") or [])]
    if included:
        return "EG" in included
    origin_low = str(item.get("origin", "") or "").strip().lower()
    if origin_low in RESTRICTED_NON_EGYPT_ORIGINS:
        return False
    return True


def run() -> int:
    print("=" * 60)
    print(" PIPELINE: Catch That Scholarship (Target 1) ")
    print(" URL: https://catchthatscholarship.com/tools/scholarships/")
    print("=" * 60)

    url = "https://catchthatscholarship.com/tools/scholarships/"
    print(f"\n[Step 1/4] Fetching directory HTML from: {url}")

    try:
        _, html, status = http_client.fetch_url(url, timeout=25.0)
        if status >= 400 or not html:
            print(f"  [!] HTTP {status} fetching CatchThatScholarship.")
            return 1
        print(f"  -> Successfully fetched HTML page ({len(html):,} chars).")
    except Exception as exc:
        print(f"  [!] Failed to connect to CatchThatScholarship: {exc}")
        return 1

    print("\n[Step 2/4] Loading CatchThatScholarship catalog...")
    try:
        db = _load_catalog_items(html, url)
        print(f"  -> Successfully loaded {len(db):,} raw opportunities from CatchThatScholarship.")
    except Exception as exc:
        print(f"  [!] Failed to parse CatchThatScholarship catalog: {exc}")
        return 1

    print("\n[Step 3/4] Applying profile, Egypt-eligibility, & deadline filters...")
    filtered_results = []
    expired_skipped = 0

    for item in db:
        fields = [str(f).strip().lower() for f in (item.get("fields", []) or [])]
        coverage = str(item.get("coverage", "") or "").strip().lower()
        levels = [str(lvl).strip().lower() for lvl in item.get("levels", [])]

        stem_match = any(f in fields for f in ("science", "engineering", "it"))
        all_fields_funded = ("*" in fields) and (coverage in ("full", "stipend") or not coverage)
        if not stem_match and not all_fields_funded:
            continue
        if not any(lvl in levels for lvl in ("master", "phd", "other", "all")):
            continue
        if not _is_egypt_eligible(item):
            continue

        norm_deadline = dates.normalize_deadline(item.get("deadline"))
        if dates.is_deadline_expired(norm_deadline):
            expired_skipped += 1
            continue

        item_copy = dict(item)
        item_copy["_normalized_deadline"] = norm_deadline
        filtered_results.append(item_copy)

    print(
        f"  -> {len(filtered_results)} active scholarships matched filters ({expired_skipped} expired skipped)."
    )

    print(f"\n[Step 4/4] Checking against SQLite database ({config.PROCESSED_SQLITE_DB})...")
    queue_store.init_db()

    evaluated_opps = []
    processed_keys: list[str] = []
    skipped_count = 0

    for item in filtered_results:
        title = str(item.get("title", "Unknown Scholarship")).strip()
        amount = str(item.get("amount", "Unspecified Funding")).strip()
        deadline = item["_normalized_deadline"]
        country = str(item.get("country", "International")).strip()
        official_url = str(item.get("official_url", "") or "").strip()
        internal_link = str(item.get("internal_link", "") or "").strip()

        if official_url.startswith(("http://", "https://")):
            link = official_url
        elif internal_link.startswith("/"):
            link = f"https://catchthatscholarship.com{internal_link}"
        elif internal_link.startswith(("http://", "https://")):
            link = internal_link
        else:
            search_query = urllib.parse.quote_plus(f"{title} scholarship {country}")
            link = f"https://www.google.com/search?q={search_query}"

        item_key = f"catch_{title}"
        has_real_link = official_url.startswith(("http://", "https://")) or bool(internal_link)
        dedupe_keys = [item_key] + ([link] if has_real_link else [])

        if queue_store.is_processed_or_suppressed(dedupe_keys):
            skipped_count += 1
            continue

        coverage = str(item.get("coverage", "") or "")
        score, category, reasoning = _score_item(
            item.get("fields", []),
            item.get("levels", []),
            amount,
            country,
            coverage=coverage,
        )
        if score < 50:
            continue

        raw_fields = item.get("fields", [])
        display_fields = [item.get("fields_text") or "All Fields (STEM Eligible)"] if raw_fields == ["*"] else raw_fields

        opp = OpportunityExtraction(
            match_score=score,
            category=category,
            opportunity_title=title,
            opportunity_type="/".join(item.get("levels", [])),
            institution_or_country=country,
            deadline=deadline,
            funding_status=amount,
            fields_of_study=[str(f) for f in display_fields if f],
            application_link=link,
            reasoning=reasoning,
            action_items="Review official scholarship link to confirm eligibility, stipend, and deadline.",
        )

        msg_dict = {
            "source": "Catch That Scholarship",
            "link": link,
            "official_link": official_url if official_url.startswith(("http://", "https://")) else "",
            "text": f"Title: {title}\nAmount: {amount}\nCountry: {country}\nDeadline: {deadline}",
            "scraped_date": dates.normalize_scraped_date(None),
        }

        evaluated_opps.append({"opp": opp, "msg": msg_dict})
        processed_keys.extend(dedupe_keys)
        print(f"  + [NEW] [{category} {score}] {title[:50]} | Country: {country} | Deadline: {deadline}")

    print(f"\n  -> Found {len(evaluated_opps)} brand new scholarships ({skipped_count} already processed/suppressed).")

    if evaluated_opps:
        print(f"  -> Exporting {len(evaluated_opps)} new records to {config.OUTPUT_EXCEL_FILE}...")
        saved = exporter.export_to_excel(evaluated_opps, config.OUTPUT_EXCEL_FILE)
        if saved:
            queue_store.mark_processed(processed_keys)
            print("  -> Export and database sync completed successfully!")
        else:
            print("  [!] Export returned False. Database was NOT marked processed.")
            return 1
    else:
        print("  -> Database is fully up-to-date! No new records needed exporting.")

    print("\n" + "=" * 60)
    print(" Catch That Scholarship Pipeline Finished ")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(run())
