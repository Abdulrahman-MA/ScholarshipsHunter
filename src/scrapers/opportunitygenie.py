import argparse
import json
import os
import re
import subprocess
import sys
from typing import Any
from bs4 import BeautifulSoup

_SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from core import config, dates, exporter, http_client, queue_store
from core.matcher import OpportunityExtraction

CATALOG_URL = "https://opportunitygenie.org/scholarships"
SHARE_BASE_URL = "https://opportunitygenie.org/s/"
UUID_RE = re.compile(r"\b([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})\b")

_CATALOG_CACHE: list[dict] | None = None
_LAST_FETCH_FAILED: bool = False

_TIER1_FIELD_TOKENS = (
    "physics",
    "astrophysics",
    "cosmology",
    "quantum",
    "plasma",
    "nuclear",
    "particle",
    "theoretical physics",
    "relativity",
    "astronomy",
)

_STEM_FIELD_TOKENS = (
    "physics",
    "astrophysics",
    "cosmology",
    "quantum",
    "plasma",
    "nuclear",
    "mathematics",
    "math",
    "computational",
    "data science",
    "scientific computing",
    "stem",
    "science",
    "natural science",
    "physical science",
    "engineering",
    "optics",
    "photonics",
    "computer science",
    "artificial intelligence",
)

_ALL_FIELD_TOKENS = (
    "all fields",
    "all disciplines",
    "all subjects",
    "all areas",
    "varies",
    "any field",
    "any discipline",
    "open to all",
    "all",
)

_EXCLUDED_FIELD_TOKENS = (
    "economics",
    "nursing",
    "law",
    "llm",
    "medicine",
    "medical",
    "mbbs",
    "sanitation",
    "civil engineering",
    "pharmacy",
    "dentistry",
    "accounting",
    "business",
    "mba",
    "hospitality",
    "social work",
    "theology",
    "journalism",
    "arts",
    "humanities",
)

_PRESTIGIOUS_FELLOWSHIPS = (
    "gates cambridge",
    "rhodes",
    "chevening",
    "fulbright",
    "erasmus mundus",
    "daad",
    "mext",
    "turkiye burslari",
    "knight-hennessy",
    "schwarzman",
    "eiffel",
    "swiss government",
    "clarendon",
    "stipendium hungaricum",
)

_DIRECT_PHD_COUNTRIES = (
    "united states",
    "usa",
    "u.s.",
    "canada",
    "japan",
    "oist",
    "all",
    "varies",
    "multiple",
    "worldwide",
    "global",
    "international",
)


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return ", ".join(str(v).strip() for v in value if str(v).strip())
    if isinstance(value, dict):
        return ", ".join(f"{k}: {v}" for k, v in value.items() if v)
    return str(value).strip()


def _pick(item: dict, *keys: str, default: str = "") -> str:
    for key in keys:
        if key in item and item[key] not in (None, "", []):
            val = _as_text(item[key])
            if val:
                return val
    return default


def _normalize_catalog_payload(data: Any) -> list[dict]:
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in ("scholarships", "data", "items", "results", "opportunities"):
            sub = data.get(key)
            if isinstance(sub, list):
                return [x for x in sub if isinstance(x, dict)]
    return []


def fetch_catalog(force_refresh: bool = False) -> list[dict]:
    global _CATALOG_CACHE, _LAST_FETCH_FAILED
    if not force_refresh and _CATALOG_CACHE is not None:
        _LAST_FETCH_FAILED = False
        return _CATALOG_CACHE
    items: list[dict] = []
    fetch_ok = False
    for _ in range(2):
        try:
            _, data = http_client.fetch_json(CATALOG_URL, timeout=25.0)
            if isinstance(data, (list, dict)):
                items = _normalize_catalog_payload(data)
                fetch_ok = True
                break
        except Exception:
            try:
                _, body, status = http_client.fetch_url(CATALOG_URL, timeout=25.0)
                if status < 400 and body:
                    cleaned = body.lstrip("\ufeff").strip()
                    parsed = json.loads(cleaned)
                    if isinstance(parsed, (list, dict)):
                        items = _normalize_catalog_payload(parsed)
                        fetch_ok = True
                        break
            except Exception:
                items = []
    _LAST_FETCH_FAILED = not fetch_ok
    if items:
        _CATALOG_CACHE = items
    return items


def extract_uuid(url_or_uuid: str) -> str | None:
    if not url_or_uuid:
        return None
    match = UUID_RE.search(str(url_or_uuid).strip())
    return match.group(1).lower() if match else None


def _format_item_details(item: dict, share_url: str, official_link: str, deadline_norm: str) -> str:
    name = _pick(item, "name", "title", "scholarship_name", "opportunity_name", default="OpportunityGenie Scholarship")
    provider = _pick(item, "provider", "institution", "university")
    country = _pick(item, "country", "countries", "host_country", "location")
    level = _pick(item, "level", "levels", "degree_level", "study_level", "education_level")
    field = _pick(item, "field", "fields", "field_of_study", "fields_of_study", "subject", "subjects", "discipline")
    funding = _pick(item, "funding", "funding_status", "funding_type", "coverage", "amount")
    funding_amount = _pick(item, "funding_amount", "benefits", "award_details")
    tags = _pick(item, "tags")
    eligibility = _pick(item, "eligibility", "requirements", "eligible_countries", "nationality")
    description = _pick(item, "blurb", "description", "summary", "details", "overview")
    parts = [
        f"Title: {name}",
        f"Share URL: {share_url}",
    ]
    if official_link:
        parts.append(f"Official Link: {official_link}")
    if provider:
        parts.append(f"Provider: {provider}")
    if country:
        parts.append(f"Country: {country}")
    if level:
        parts.append(f"Level: {level}")
    if field:
        parts.append(f"Fields: {field}")
    if funding:
        parts.append(f"Funding: {funding}")
    if funding_amount:
        parts.append(f"Funding Amount: {funding_amount}")
    parts.append(f"Deadline: {deadline_norm}")
    if tags:
        parts.append(f"Tags: {tags}")
    if eligibility:
        parts.append(f"Eligibility: {eligibility}")
    if description:
        parts.append(f"\nDescription:\n{description}")
    return "\n".join(parts)


def resolve_opportunitygenie_uuid(url_or_uuid: str) -> dict | None:
    uid = extract_uuid(url_or_uuid)
    if not uid:
        return None
    share_url = f"{SHARE_BASE_URL}{uid}"
    catalog = fetch_catalog()
    matched = None
    for entry in catalog:
        entry_id = str(entry.get("id") or entry.get("uuid") or "").strip().lower()
        if entry_id == uid:
            matched = entry
            break

    if matched is not None:
        name = _pick(matched, "name", "title", "scholarship_name", "opportunity_name", default=f"OpportunityGenie {uid[:8]}")
        raw_official = _pick(matched, "official_link", "application_link", "apply_url", "website", "url", "link")
        official_link = http_client.canonicalize_url(raw_official) if raw_official.lower().startswith(("http://", "https://")) else ""
        if official_link and "opportunitygenie.org/s/" in official_link.lower():
            official_link = ""
        deadline_raw = _pick(matched, "deadline_window", "deadline", "application_deadline", "closing_date")
        deadline_norm = dates.normalize_deadline(deadline_raw)
        formatted_details = _format_item_details(matched, share_url, official_link, deadline_norm)
        extra = [share_url]
        if official_link:
            extra.append(official_link)
        return {
            "source": "OpportunityGenie",
            "link": official_link or share_url,
            "source_url": share_url,
            "official_link": official_link,
            "title": name,
            "deadline": deadline_norm,
            "text": formatted_details,
            "scraped_date": dates.normalize_scraped_date(None),
            "extra_hashes": extra,
        }

    try:
        final_url, html_str, status = http_client.fetch_url(share_url, timeout=15.0)
    except Exception:
        return None
    if status >= 400 or not html_str:
        return None

    soup = BeautifulSoup(html_str, "html.parser")
    og_title = ""
    og_desc = ""
    tag_title = soup.find("meta", attrs={"property": "og:title"}) or soup.find("meta", attrs={"name": "twitter:title"})
    if tag_title and tag_title.get("content"):
        og_title = tag_title["content"].strip()
    tag_desc = soup.find("meta", attrs={"property": "og:description"}) or soup.find("meta", attrs={"name": "description"})
    if tag_desc and tag_desc.get("content"):
        og_desc = tag_desc["content"].strip()

    extracted = http_client.extract_article_content_and_links(html_str, final_url or share_url)
    ext_links = [
        lnk for lnk in extracted.get("official_links", [])
        if "opportunitygenie.org" not in lnk.lower()
    ]
    official_link = http_client.canonicalize_url(ext_links[0]) if ext_links else ""
    name = og_title or extracted.get("title", "").strip() or f"OpportunityGenie {uid[:8]}"
    combined_body = "\n".join(part for part in (og_desc, extracted.get("text", "")) if part).strip()
    if not name and not combined_body:
        return None
    deadline_norm = dates.normalize_deadline(og_desc or combined_body)
    formatted_details = "\n".join(
        part for part in (
            f"Title: {name}",
            f"Share URL: {share_url}",
            f"Official Link: {official_link}" if official_link else "",
            f"Deadline: {deadline_norm}",
            f"\nDetails:\n{combined_body[:8000]}" if combined_body else "",
        )
        if part
    )
    extra = [share_url]
    if official_link:
        extra.append(official_link)
    return {
        "source": "OpportunityGenie",
        "link": official_link or share_url,
        "source_url": share_url,
        "official_link": official_link,
        "title": name,
        "deadline": deadline_norm,
        "text": formatted_details,
        "scraped_date": dates.normalize_scraped_date(None),
        "extra_hashes": extra,
    }


_LEVEL_MASTER_RE = re.compile(
    r"\b(?:masters?|msc|m\.?sc|postgraduate|graduate|internships?|interns?|research|fellowships?|diploma|summer\s+school|winter\s+school|all\s+levels?|all|any)\b",
    re.IGNORECASE,
)
_LEVEL_PHD_RE = re.compile(r"\b(?:ph\.?d|d\.?phil|doctoral|doctorate)\b", re.IGNORECASE)
_LEVEL_UNDERGRAD_RE = re.compile(r"\b(?:undergraduate|bachelors?|high\s+school|secondary\s+school)\b", re.IGNORECASE)


def _has_token(text: str, token: str) -> bool:
    if not token or not text:
        return False
    tok = token.strip()
    if not tok:
        return False
    if len(tok) <= 5 or "." in tok:
        return bool(re.search(rf"(?<!\w){re.escape(tok)}(?!\w)", text))
    return token in text


def _is_level_eligible(level_text: str, country_text: str, field_text: str) -> bool:
    low = level_text.lower().strip()
    if not low:
        return True
    has_master_or_research = bool(_LEVEL_MASTER_RE.search(low))
    has_phd = bool(_LEVEL_PHD_RE.search(low))
    has_undergrad = bool(_LEVEL_UNDERGRAD_RE.search(low))
    if has_undergrad and not has_master_or_research and not has_phd:
        return False
    if has_phd and not has_master_or_research:
        country_low = country_text.lower()
        field_low = field_text.lower()
        is_direct_country = any(_has_token(country_low, c) for c in _DIRECT_PHD_COUNTRIES)
        is_all_fields = any(_has_token(field_low, tok) for tok in _ALL_FIELD_TOKENS)
        return is_direct_country or is_all_fields
    return has_master_or_research or has_phd


_EXCLUDED_TITLE_TOKENS = (
    "economics",
    "nursing",
    "law",
    "llm",
    "medicine",
    "medical",
    "mbbs",
    "sanitation",
    "civil engineering",
    "pharmacy",
    "dentistry",
    "accounting",
    "business",
    "mba",
    "hospitality",
    "social work",
    "theology",
    "journalism",
    "humanism",
    "bank of ",
    "banking",
    "finance",
    "public policy",
    "fashion",
    "music",
    "fine art",
)


def _classify_field(field_text: str, title_text: str) -> str:
    field_low = field_text.lower()
    title_low = title_text.lower()
    combined = f"{field_low} {title_low}"
    if any(_has_token(title_low, ex) for ex in _EXCLUDED_TITLE_TOKENS):
        return "excluded"
    if any(_has_token(combined, tok) for tok in _TIER1_FIELD_TOKENS):
        return "tier1"
    is_all = any(tok == field_low.strip() or _has_token(field_low, tok) for tok in _ALL_FIELD_TOKENS)
    if is_all:
        return "all_fields"
    if any(_has_token(combined, tok) for tok in _STEM_FIELD_TOKENS):
        if any(_has_token(field_low, ex) for ex in _EXCLUDED_FIELD_TOKENS) and not any(
            _has_token(field_low, k)
            for k in ("physics", "math", "quantum", "computational", "data science", "stem", "natural science", "physical science")
        ):
            return "excluded"
        return "stem"
    if any(_has_token(combined, ex) for ex in _EXCLUDED_FIELD_TOKENS):
        return "excluded"
    return "ambiguous"


def _is_fully_funded(funding_text: str) -> bool:
    low = funding_text.lower()
    if not low:
        return False
    if any(neg in low for neg in ("self funded", "self-funded", "partial", "tuition only", "unpaid")):
        if "fully funded" not in low and "full funding" not in low:
            return False
    return any(
        tok in low
        for tok in (
            "fully funded",
            "fully-funded",
            "full funding",
            "full scholarship",
            "full ride",
            "stipend",
            "tuition waiver",
            "all expenses",
            "100%",
            "living allowance",
        )
    )


def _score_opportunity(field_kind: str, title_text: str, funding_text: str) -> tuple[int, str, bool]:
    fully = _is_fully_funded(funding_text)
    prestigious = any(p in title_text.lower() for p in _PRESTIGIOUS_FELLOWSHIPS)
    if field_kind == "tier1" and fully:
        return 88, "Green", True
    if (field_kind == "all_fields" or prestigious) and fully:
        return 78, "Green", True
    if field_kind in ("tier1", "stem", "all_fields"):
        clear_funding = bool(funding_text.strip())
        return 62, "Yellow", clear_funding
    return 62, "Yellow", False


def _extract_fields_list(raw_field: str) -> list[str]:
    if not raw_field:
        return ["STEM"]
    parts = [p.strip() for p in re.split(r"[,;/|]+", raw_field) if p.strip()]
    return parts or ["STEM"]


def run(argv: list[str] | None = None) -> int:
    global _LAST_FETCH_FAILED
    parser = argparse.ArgumentParser(description="OpportunityGenie JSON Catalog Harvester")
    parser.add_argument("--limit", type=int, default=0, help="Maximum number of matched scholarships to process (0 = all)")
    parser.add_argument("--mode", choices=["direct", "queue"], default="direct", help="Direct Excel export or backlog queue")
    parser.add_argument("--no-eval", action="store_true", help="Skip backlog evaluation if items are queued")
    args = parser.parse_args(argv)

    queue_store.init_db()
    _LAST_FETCH_FAILED = False
    catalog = fetch_catalog()
    if not catalog:
        if _LAST_FETCH_FAILED:
            print("[OpportunityGenie] Catalog fetch failed.")
            return 1
        print("[OpportunityGenie] Catalog fetch returned 0 records.")
        return 0

    queued_links: set[str] = set()
    for b_item in queue_store.load_backlog():
        if not isinstance(b_item, dict):
            continue
        for k_field in ("link", "source_url", "official_link"):
            val = str(b_item.get(k_field) or "").strip()
            if val:
                queued_links.add(val)
                canon_val = http_client.canonicalize_url(val)
                if canon_val:
                    queued_links.add(canon_val)

    evaluated_opps: list[dict] = []
    queued_items: list[dict] = []
    processed_keys: list[str] = []
    matched_count = 0

    for entry in catalog:
        uid = str(entry.get("id") or entry.get("uuid") or "").strip().lower()
        name = _pick(entry, "name", "title", "scholarship_name", "opportunity_name", default="Unknown Scholarship")
        raw_official = _pick(entry, "official_link", "application_link", "apply_url", "website", "url", "link")
        official_link = http_client.canonicalize_url(raw_official) if raw_official.lower().startswith(("http://", "https://")) else ""
        share_url = f"{SHARE_BASE_URL}{uid}" if uid else official_link
        deadline_raw = _pick(entry, "deadline_window", "deadline", "application_deadline", "closing_date")
        if dates.is_deadline_expired(deadline_raw):
            continue

        level_text = _pick(entry, "level", "levels", "degree_level", "study_level", "education_level")
        provider_text = _pick(entry, "provider", "institution", "university")
        country_text = _pick(entry, "country", "countries", "host_country", "location", default="International")
        institution_display = f"{provider_text} ({country_text})" if provider_text and country_text and provider_text.lower() not in country_text.lower() else (provider_text or country_text)
        field_text = _pick(entry, "field", "fields", "field_of_study", "fields_of_study", "subject", "subjects", "discipline")
        funding_text = _pick(entry, "funding", "funding_status", "funding_type", "coverage", "amount", "benefits")
        funding_amount_text = _pick(entry, "funding_amount")
        funding_display = f"{funding_text} ({funding_amount_text})" if funding_text and funding_amount_text else (funding_text or funding_amount_text)

        if not _is_level_eligible(level_text, country_text, field_text):
            continue

        field_kind = _classify_field(field_text, name)
        if field_kind == "excluded":
            continue

        dedupe_keys = [k for k in (official_link, share_url, f"genie::{uid}" if uid else "", name) if k]
        if queue_store.is_processed_or_suppressed(dedupe_keys):
            continue

        target_link = official_link or share_url
        link_candidates = {k for k in (target_link, official_link, share_url) if k}
        canon_candidates = {http_client.canonicalize_url(k) for k in link_candidates if k}
        if (link_candidates | canon_candidates) & queued_links:
            continue

        deadline_norm = dates.normalize_deadline(deadline_raw)
        formatted_details = _format_item_details(entry, share_url, official_link, deadline_norm)
        score, category, is_clear_direct = _score_opportunity(field_kind, name, funding_display)

        msg_dict = {
            "source": "OpportunityGenie",
            "link": target_link,
            "source_url": share_url,
            "official_link": official_link,
            "title": name,
            "deadline": deadline_norm,
            "text": formatted_details,
            "scraped_date": dates.normalize_scraped_date(None),
            "extra_hashes": dedupe_keys,
        }

        if args.mode == "queue" or not is_clear_direct or field_kind == "ambiguous":
            queued_items.append(msg_dict)
            queued_links.update(link_candidates | canon_candidates)
        else:
            opp = OpportunityExtraction(
                match_score=score,
                category=category,
                opportunity_title=name,
                opportunity_type=level_text or "Scholarship",
                institution_or_country=institution_display or "International",
                deadline=deadline_norm,
                funding_status=funding_display or "Unspecified",
                fields_of_study=_extract_fields_list(field_text),
                application_link=target_link or "Unspecified",
                reasoning=f"Structured OpportunityGenie match ({field_kind}, funding: {funding_display or 'unspecified'}).",
                action_items="Review the official scholarship page and prepare application documents.",
            )
            evaluated_opps.append({"opp": opp, "msg": msg_dict})
            processed_keys.extend(dedupe_keys)

        matched_count += 1
        if args.limit > 0 and matched_count >= args.limit:
            break

    if evaluated_opps:
        saved = exporter.export_to_excel(evaluated_opps, config.OUTPUT_EXCEL_FILE)
        if saved:
            queue_store.mark_processed(processed_keys)
            print(f"[OpportunityGenie] Exported {len(evaluated_opps)} opportunities and marked processed.")
        else:
            print("[OpportunityGenie] Export failed; processed_hashes NOT updated.")
            return 1

    added = 0
    if queued_items:
        added = queue_store.append_to_backlog(queued_items)
        print(f"[OpportunityGenie] Queued {added} ambiguous/selected opportunities to backlog.")

    if not args.no_eval and (added > 0 or (args.mode == "queue" and bool(queue_store.load_backlog()))):
        print("[OpportunityGenie] Triggering AI Evaluation Pipeline (src/main.py --mode backlog)...")
        eval_proc = subprocess.run([sys.executable, os.path.join(_SRC_DIR, "main.py"), "--mode", "backlog"])
        if eval_proc.returncode != 0:
            return eval_proc.returncode

    if not evaluated_opps and not queued_items:
        print("[OpportunityGenie] No new matching opportunities found.")

    return 0


if __name__ == "__main__":
    raise SystemExit(run())
