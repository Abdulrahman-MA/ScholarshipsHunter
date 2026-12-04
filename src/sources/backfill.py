"""Upstream direct & catalog backfill adapters (Epic B3)."""

from __future__ import annotations

import html
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urljoin, urlsplit

from bs4 import BeautifulSoup

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from src.core import dates, http_client, queue_store
from src.sources import registry
from src.store import identity, queue as store_queue, writer

UPSTREAM_MODES = frozenset({
    "inspirehep_json",
    "smartrecruiters_json",
    "direct_html_index",
})

_ASSET_EXTENSIONS = (
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".svg",
    ".pdf",
    ".css",
    ".js",
    ".ico",
    ".xml",
    ".zip",
)

_GENERIC_ANCHOR_TEXTS = frozenset({
    "read more",
    "more",
    "more info",
    "details",
    "view",
    "apply",
    "apply now",
    "learn more",
    "link",
    "here",
})

_EXPLICIT_DEADLINE_RE = re.compile(
    r"(?:application\s+deadline|deadline|closing\s+date|apply\s+before|last\s+date(?:\s+to\s+apply)?)\s*[:\-–]?\s*([^\n\r;|]{3,70})",
    re.IGNORECASE,
)


def _strip_www(host: str) -> str:
    cleaned = (host or "").lower().split(":")[0].strip()
    if cleaned.startswith("www."):
        return cleaned[4:]
    return cleaned


def _strip_html_text(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if "<" in text and ">" in text:
        text = BeautifulSoup(text, "html.parser").get_text(" ", strip=True)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _parse_json_body(body: Any) -> Any:
    if isinstance(body, (dict, list)):
        return body
    if isinstance(body, str) and body.strip():
        return json.loads(body.lstrip("\ufeff"))
    return {}


def _get_with_retry(
    url: str,
    timeout: float = 20.0,
    headers: dict[str, str] | None = None,
    retries: int = 2,
) -> tuple[str, str, int]:
    """Fetch a URL using http_client.get_with_retry when present, else fetch_url with retries."""
    custom_retry = getattr(http_client, "get_with_retry", None)
    if callable(custom_retry):
        return custom_retry(url, timeout=timeout, headers=headers)

    last_exc: Exception | None = None
    for attempt in range(max(0, int(retries)) + 1):
        try:
            final_url, body, status = http_client.fetch_url(url, timeout=timeout, headers=headers)
            if int(status) not in (429, 500, 502, 503, 504) or attempt >= retries:
                return final_url, body, int(status)
        except Exception as exc:
            last_exc = exc
            if attempt >= retries:
                raise
        time.sleep(0.2 * (attempt + 1))

    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f"Failed to fetch {url}")


def _call_fetch(
    url: str,
    fetch_fn: Callable[[str], Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 20.0,
) -> tuple[str, Any, int]:
    if fetch_fn is None:
        return _get_with_retry(url, timeout=timeout, headers=headers)
    res = fetch_fn(url)
    if isinstance(res, tuple):
        if len(res) >= 3:
            return str(res[0] or url), res[1], int(res[2])
        if len(res) == 2:
            return str(res[0] or url), res[1], 200
    if isinstance(res, (dict, list, str)):
        return url, res, 200
    if res is None:
        return url, "", 404
    return url, str(res), 200


def _dedupe_hashes(candidates: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in candidates:
        cleaned = str(raw or "").strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def _build_candidate(
    *,
    source_name: str,
    source_key: str,
    source_url: str,
    link: str,
    official_link: str,
    title: str,
    institution: str,
    raw_text: str,
    deadline: str,
    extra_hashes: list[str],
    published_at: str,
) -> dict[str, Any]:
    canon_source = http_client.canonicalize_url(source_url) if source_url else ""
    canon_link = http_client.canonicalize_url(link or source_url)
    canon_official = http_client.canonicalize_url(official_link) if official_link else canon_link
    hashes = _dedupe_hashes([source_url, canon_source, link, canon_link, canon_official, *extra_hashes])
    return {
        "source": source_name,
        "source_key": source_key,
        "source_url": canon_source or canon_link,
        "link": canon_link,
        "official_link": canon_official,
        "title": title.strip() or "Scholarship Opportunity",
        "institution": institution.strip(),
        "raw_text": raw_text.strip(),
        "text": raw_text.strip(),
        "deadline": deadline or "Unspecified",
        "extra_hashes": hashes,
        "published_at": str(published_at or "").strip(),
        "scraped_date": dates.normalize_scraped_date(None),
    }


def _extract_inspirehep_urls(meta: dict[str, Any]) -> list[str]:
    urls: list[str] = []
    for item in meta.get("urls") or []:
        val = item.get("value") if isinstance(item, dict) else str(item or "")
        val = str(val or "").strip()
        if val.lower().startswith(("http://", "https://")):
            urls.append(val)
    return urls


def parse_inspirehep_records(
    payload: dict[str, Any] | list[Any] | str,
    cfg: dict[str, Any] | None = None,
    limit: int = 25,
) -> list[dict[str, Any]]:
    """Parse INSPIRE-HEP Jobs JSON response into normalized candidate records."""
    cfg = cfg or {}
    source_key = str(cfg.get("key") or "inspirehep")
    source_name = str(cfg.get("name") or "INSPIRE-HEP Jobs")
    base_url = str(cfg.get("base_url") or "https://inspirehep.net").rstrip("/")

    data = _parse_json_body(payload)
    if isinstance(data, dict):
        hits_obj = data.get("hits")
        if isinstance(hits_obj, dict) and isinstance(hits_obj.get("hits"), list):
            hits = hits_obj["hits"]
        elif isinstance(data.get("hits"), list):
            hits = data["hits"]
        else:
            hits = []
    elif isinstance(data, list):
        hits = data
    else:
        hits = []

    results: list[dict[str, Any]] = []
    for hit in hits:
        if limit > 0 and len(results) >= limit:
            break
        if not isinstance(hit, dict):
            continue
        meta = hit.get("metadata") if isinstance(hit.get("metadata"), dict) else hit

        control_number = meta.get("control_number") or hit.get("id")
        ext_urls = _extract_inspirehep_urls(meta)
        job_url = f"{base_url}/jobs/{control_number}" if control_number else (ext_urls[0] if ext_urls else "")
        if not job_url:
            continue

        title = _strip_html_text(str(meta.get("position") or meta.get("title") or ""))
        if not title:
            title = f"INSPIRE-HEP Job {control_number or ''}".strip()

        raw_insts = meta.get("institutions") or []
        inst_names: list[str] = []
        for inst in raw_insts:
            val = inst.get("value", "") if isinstance(inst, dict) else str(inst or "")
            val = _strip_html_text(val)
            if val and val not in inst_names:
                inst_names.append(val)
        institution = ", ".join(inst_names)

        raw_deadline = str(meta.get("deadline_date") or "").strip()
        if raw_deadline and dates.is_deadline_expired(raw_deadline):
            continue
        norm_deadline = dates.normalize_deadline(raw_deadline) if raw_deadline else "Unspecified"

        arxiv_cats = [str(c).strip() for c in (meta.get("arxiv_categories") or []) if str(c).strip()]
        ranks = [str(r).strip() for r in (meta.get("ranks") or []) if str(r).strip()]
        regions = [str(r).strip() for r in (meta.get("regions") or []) if str(r).strip()]
        desc = _strip_html_text(str(meta.get("description") or ""))
        published_at = str(hit.get("created") or meta.get("_created") or hit.get("updated") or "").strip()

        non_inspire_urls = [u for u in ext_urls if "inspirehep.net" not in u.lower()]
        official_link = non_inspire_urls[0] if non_inspire_urls else job_url

        lines = [
            f"Title: {title}",
            f"Source URL: {http_client.canonicalize_url(job_url)}",
        ]
        if institution:
            lines.append(f"Institution: {institution}")
        if norm_deadline != "Unspecified":
            lines.append(f"Deadline: {norm_deadline}")
        if ranks:
            lines.append(f"Ranks: {', '.join(ranks)}")
        if arxiv_cats:
            lines.append(f"arXiv Categories: {', '.join(arxiv_cats)}")
        if regions:
            lines.append(f"Regions: {', '.join(regions)}")
        if official_link and official_link != job_url:
            lines.append(f"Official Link: {http_client.canonicalize_url(official_link)}")
        if published_at:
            lines.append(f"Published Date: {published_at[:10]}")
        lines.append("")
        if desc:
            lines.append(desc[:10000])
        else:
            lines.append(
                f"Direct research opportunity listed on INSPIRE-HEP Jobs"
                f"{f' at {institution}' if institution else ''}."
            )

        extras = [*ext_urls]
        if control_number:
            extras.append(f"inspirehep:{control_number}")

        results.append(
            _build_candidate(
                source_name=source_name,
                source_key=source_key,
                source_url=job_url,
                link=job_url,
                official_link=official_link,
                title=title,
                institution=institution,
                raw_text="\n".join(lines),
                deadline=norm_deadline,
                extra_hashes=extras,
                published_at=published_at,
            )
        )
    return results


def _infer_smartrecruiters_company(cfg: dict[str, Any]) -> str:
    explicit = str(cfg.get("company") or "").strip()
    if explicit:
        return explicit
    api_url = str(cfg.get("api_url") or "")
    match = re.search(r"/companies/([^/?#]+)", api_url, re.IGNORECASE)
    if match:
        return match.group(1)
    return "CERN"


def _format_smartrecruiters_location(raw_loc: Any) -> str:
    if isinstance(raw_loc, str):
        return raw_loc.strip()
    if not isinstance(raw_loc, dict):
        return ""
    if raw_loc.get("fullLocation"):
        return str(raw_loc["fullLocation"]).strip()
    parts = [
        str(raw_loc.get("city") or "").strip(),
        str(raw_loc.get("region") or "").strip(),
        str(raw_loc.get("country") or "").strip().upper(),
    ]
    return ", ".join(p for p in parts if p)


def _format_smartrecruiters_department(raw_dept: Any) -> str:
    if isinstance(raw_dept, str):
        return raw_dept.strip()
    if isinstance(raw_dept, dict):
        return str(raw_dept.get("label") or raw_dept.get("name") or "").strip()
    return ""


def parse_smartrecruiters_records(
    payload: dict[str, Any] | list[Any] | str,
    cfg: dict[str, Any] | None = None,
    limit: int = 25,
) -> list[dict[str, Any]]:
    """Parse SmartRecruiters JSON postings into normalized candidate records."""
    cfg = cfg or {}
    source_key = str(cfg.get("key") or "cern_careers")
    source_name = str(cfg.get("name") or "CERN Careers")
    company = _infer_smartrecruiters_company(cfg)

    data = _parse_json_body(payload)
    if isinstance(data, dict):
        postings = data.get("content") if isinstance(data.get("content"), list) else []
    elif isinstance(data, list):
        postings = data
    else:
        postings = []

    results: list[dict[str, Any]] = []
    for post in postings:
        if limit > 0 and len(results) >= limit:
            break
        if not isinstance(post, dict):
            continue

        post_id = str(post.get("id") or post.get("uuid") or "").strip()
        title = _strip_html_text(str(post.get("name") or post.get("title") or ""))
        if not title and not post_id:
            continue

        posting_url = str(post.get("postingUrl") or "").strip()
        apply_url = str(post.get("applyUrl") or "").strip()
        ref_url = str(post.get("ref") or "").strip()
        careers_url = f"https://careers.smartrecruiters.com/{company}/{post_id}" if post_id else ""

        public_url = posting_url or careers_url or apply_url or ref_url
        if not public_url:
            continue
        official_link = apply_url or posting_url or careers_url or public_url

        location_str = _format_smartrecruiters_location(post.get("location"))
        department_str = _format_smartrecruiters_department(post.get("department"))
        released_date = str(post.get("releasedDate") or post.get("createdOn") or "").strip()

        raw_deadline = str(post.get("deadline") or post.get("closingDate") or "").strip()
        if not raw_deadline:
            for cf in post.get("customField") or []:
                if isinstance(cf, dict) and "deadline" in str(cf.get("fieldLabel") or "").lower():
                    raw_deadline = str(cf.get("valueLabel") or cf.get("value") or "").strip()
                    break
        if raw_deadline and dates.is_deadline_expired(raw_deadline):
            continue
        norm_deadline = dates.normalize_deadline(raw_deadline) if raw_deadline else "Unspecified"

        emp_type = ""
        if isinstance(post.get("typeOfEmployment"), dict):
            emp_type = str(post["typeOfEmployment"].get("label") or "").strip()
        exp_level = ""
        if isinstance(post.get("experienceLevel"), dict):
            exp_level = str(post["experienceLevel"].get("label") or "").strip()

        desc_parts: list[str] = []
        job_ad = post.get("jobAd")
        if isinstance(job_ad, dict) and isinstance(job_ad.get("sections"), dict):
            for sec in job_ad["sections"].values():
                if isinstance(sec, dict) and sec.get("text"):
                    cleaned_sec = _strip_html_text(str(sec["text"]))
                    if cleaned_sec:
                        desc_parts.append(cleaned_sec)

        institution = f"{company} ({location_str})" if location_str else company

        lines = [
            f"Title: {title or post_id}",
            f"Source URL: {http_client.canonicalize_url(public_url)}",
            f"Institution: {institution}",
        ]
        if department_str:
            lines.append(f"Department: {department_str}")
        if emp_type:
            lines.append(f"Employment Type: {emp_type}")
        if exp_level:
            lines.append(f"Experience Level: {exp_level}")
        if norm_deadline != "Unspecified":
            lines.append(f"Deadline: {norm_deadline}")
        if official_link:
            lines.append(f"Official Link: {http_client.canonicalize_url(official_link)}")
        if released_date:
            lines.append(f"Published Date: {released_date[:10]}")
        lines.append("")
        if desc_parts:
            lines.append("\n\n".join(desc_parts)[:10000])
        else:
            lines.append(
                f"Direct opening at {institution}"
                f"{f' in {department_str}' if department_str else ''}."
            )

        extras = [posting_url, apply_url, ref_url, careers_url]
        if post_id:
            extras.append(f"smartrecruiters:{company}:{post_id}")

        results.append(
            _build_candidate(
                source_name=source_name,
                source_key=source_key,
                source_url=public_url,
                link=public_url,
                official_link=official_link,
                title=title or f"{company} Opening {post_id}",
                institution=institution,
                raw_text="\n".join(lines),
                deadline=norm_deadline,
                extra_hashes=extras,
                published_at=released_date,
            )
        )
    return results


def _extract_surrounding_card_text(anchor, anchor_text: str) -> tuple[str, str]:
    best_title = anchor_text
    card_text = anchor_text

    current = anchor.parent
    for _ in range(4):
        if current is None or getattr(current, "name", None) in ("body", "html", "[document]"):
            break
        if getattr(current, "name", None) in ("article", "li", "tr", "section", "div"):
            candidate_text = " ".join(current.get_text(" ", strip=True).split())
            if len(candidate_text) >= max(len(anchor_text), 25) and len(candidate_text) <= 2000:
                card_text = candidate_text
                if not best_title or best_title.lower() in _GENERIC_ANCHOR_TEXTS:
                    for h_tag in current.find_all(["h1", "h2", "h3", "h4", "strong"]):
                        h_text = " ".join(h_tag.get_text(" ", strip=True).split())
                        if h_text and h_text.lower() not in _GENERIC_ANCHOR_TEXTS:
                            best_title = h_text
                            break
                if len(candidate_text) >= 60:
                    break
        current = current.parent

    if not best_title or best_title.lower() in _GENERIC_ANCHOR_TEXTS:
        best_title = card_text[:140]
    return best_title.strip(), card_text.strip()


def _parse_clean_html(html_str: str) -> BeautifulSoup:
    """Parse HTML and strip navigation/chrome tags so menus never pollute raw_text."""
    soup = BeautifulSoup(html_str, "html.parser")
    for tag in soup(["script", "style", "noscript", "nav", "header", "footer"]):
        tag.decompose()
    return soup


def parse_direct_html_index(
    html_str: str,
    index_url: str,
    cfg: dict[str, Any] | None = None,
    limit: int = 25,
) -> list[dict[str, Any]]:
    """Parse an HTML directory/index page into normalized candidate records."""
    if not html_str:
        return []

    cfg = cfg or {}
    source_key = str(cfg.get("key") or "direct_html")
    source_name = str(cfg.get("name") or source_key)
    base_url = str(cfg.get("base_url") or index_url)
    base_host = _strip_www(urlsplit(base_url).netloc or urlsplit(index_url).netloc)
    url_filters = [str(f).strip() for f in (cfg.get("url_filter") or []) if str(f).strip()]
    exclude_url_patterns = [
        str(p).strip() for p in (cfg.get("exclude_url_patterns") or []) if str(p).strip()
    ]
    url_regex_raw = str(cfg.get("url_regex") or "").strip()
    url_regex = re.compile(url_regex_raw, re.IGNORECASE) if url_regex_raw else None
    canon_index = http_client.canonicalize_url(index_url)

    soup = _parse_clean_html(html_str)

    results: list[dict[str, Any]] = []
    seen_local: set[str] = set()

    for anchor in soup.find_all("a", href=True):
        if limit > 0 and len(results) >= limit:
            break

        raw_href = str(anchor.get("href") or "").strip()
        if not raw_href:
            continue
        low_href = raw_href.lower()
        if (
            low_href.startswith("#")
            or low_href.startswith("mailto:")
            or low_href.startswith("javascript:")
            or low_href.startswith("tel:")
            or "/cdn-cgi/" in low_href
        ):
            continue

        resolved = urljoin(index_url, raw_href)
        canon = http_client.canonicalize_url(resolved)
        if not canon or not canon.lower().startswith(("http://", "https://")):
            continue
        if canon == canon_index or canon in seen_local:
            continue

        parsed = urlsplit(canon)
        host = _strip_www(parsed.netloc)
        if base_host and not (host == base_host or host.endswith("." + base_host)):
            continue
        if parsed.path.lower().endswith(_ASSET_EXTENSIONS):
            continue

        path_and_query = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
        decoded_pq = unquote(path_and_query)
        low_pq = path_and_query.lower()
        low_decoded_pq = decoded_pq.lower()

        if exclude_url_patterns and any(
            pat.lower() in low_pq or pat.lower() in low_decoded_pq
            for pat in exclude_url_patterns
        ):
            continue

        if url_regex is not None and not (
            url_regex.search(parsed.path or "/") or url_regex.search(decoded_pq)
        ):
            continue

        if url_filters:
            if not any(
                flt.lower() in low_pq or flt.lower() in low_decoded_pq
                for flt in url_filters
            ):
                continue

        anchor_text = " ".join(anchor.get_text(" ", strip=True).split())
        title, card_text = _extract_surrounding_card_text(anchor, anchor_text)
        if not title and not card_text:
            continue

        deadline_val = "Unspecified"
        dl_match = _EXPLICIT_DEADLINE_RE.search(card_text)
        if dl_match:
            snippet = dl_match.group(1).strip()
            if dates.is_deadline_expired(snippet):
                continue
            deadline_val = dates.normalize_deadline(snippet)

        seen_local.add(canon)
        lines = [
            f"Title: {title}",
            f"Source URL: {canon}",
            f"Index URL: {canon_index}",
        ]
        if deadline_val != "Unspecified":
            lines.append(f"Deadline: {deadline_val}")
        lines.append("")
        if card_text:
            lines.append(card_text[:4000])
        else:
            lines.append(f"Opportunity listed on {source_name} ({canon}).")

        results.append(
            _build_candidate(
                source_name=source_name,
                source_key=source_key,
                source_url=canon,
                link=canon,
                official_link=canon,
                title=title,
                institution=source_name,
                raw_text="\n".join(lines),
                deadline=deadline_val,
                extra_hashes=[resolved, canon],
                published_at="",
            )
        )

    return results


def fetch_inspirehep(
    cfg: dict[str, Any],
    limit: int = 25,
    fetch_fn: Callable[[str], Any] | None = None,
) -> list[dict[str, Any]]:
    """Fetch and parse INSPIRE-HEP Jobs JSON feed."""
    base_url = str(cfg.get("base_url") or "https://inspirehep.net").rstrip("/")
    api_url = str(
        cfg.get("api_url")
        or f"{base_url}/api/jobs?status=open&size={max(1, int(limit))}&sort=mostrecent&rank=PHD&rank=MASTER"
    )
    _, body, status = _call_fetch(
        api_url,
        fetch_fn=fetch_fn,
        headers={"Accept": "application/json, text/plain, */*"},
        timeout=25.0,
    )
    if status >= 400 or not body:
        raise RuntimeError(f"INSPIRE-HEP fetch failed with HTTP {status} from {api_url}")
    return parse_inspirehep_records(body, cfg=cfg, limit=limit)


def fetch_smartrecruiters(
    cfg: dict[str, Any],
    limit: int = 25,
    fetch_fn: Callable[[str], Any] | None = None,
) -> list[dict[str, Any]]:
    """Fetch and parse SmartRecruiters JSON postings feed."""
    company = _infer_smartrecruiters_company(cfg)
    api_url = str(
        cfg.get("api_url")
        or f"https://api.smartrecruiters.com/v1/companies/{company}/postings?limit={max(1, int(limit))}"
    )
    _, body, status = _call_fetch(
        api_url,
        fetch_fn=fetch_fn,
        headers={"Accept": "application/json, text/plain, */*"},
        timeout=25.0,
    )
    if status >= 400 or not body:
        raise RuntimeError(f"SmartRecruiters fetch failed with HTTP {status} from {api_url}")
    return parse_smartrecruiters_records(body, cfg=cfg, limit=limit)


def fetch_direct_html_index(
    cfg: dict[str, Any],
    limit: int = 25,
    fetch_fn: Callable[[str], Any] | None = None,
    fetch_details: bool = True,
) -> list[dict[str, Any]]:
    """Fetch and parse one or more direct HTML index pages without browser dependencies."""
    index_urls = [str(u).strip() for u in (cfg.get("index_urls") or []) if str(u).strip()]
    if not index_urls and cfg.get("base_url"):
        index_urls = [str(cfg["base_url"]).strip()]

    candidates: list[dict[str, Any]] = []
    seen_links: set[str] = set()
    any_ok = False
    last_error: Exception | None = None

    for idx_url in index_urls:
        if limit > 0 and len(candidates) >= limit:
            break
        try:
            final_url, body, status = _call_fetch(idx_url, fetch_fn=fetch_fn, timeout=20.0)
        except Exception as exc:
            last_error = exc
            continue
        if status >= 400 or not body:
            last_error = RuntimeError(f"HTTP {status} fetching {idx_url}")
            continue
        any_ok = True
        remaining = max(1, limit - len(candidates)) if limit > 0 else 0
        parsed = parse_direct_html_index(str(body), final_url or idx_url, cfg=cfg, limit=remaining)
        for item in parsed:
            link = item["link"]
            if link in seen_links:
                continue
            seen_links.add(link)
            if fetch_details and len(item.get("raw_text", "")) < 180:
                try:
                    d_url, d_body, d_status = _call_fetch(link, fetch_fn=fetch_fn, timeout=15.0)
                    if d_status < 400 and isinstance(d_body, str) and d_body:
                        clean_detail_html = str(_parse_clean_html(d_body))
                        extracted = http_client.extract_article_content_and_links(
                            clean_detail_html, d_url or link
                        )
                        d_text = (extracted.get("text") or "").strip()
                        if len(d_text) > len(item["raw_text"]):
                            enriched = f"{item['raw_text']}\n\n[Detail Page]:\n{d_text[:8000]}"
                            item["raw_text"] = enriched
                            item["text"] = enriched
                        off_links = extracted.get("official_links") or []
                        if off_links and item.get("official_link") == link:
                            item["official_link"] = http_client.canonicalize_url(off_links[0])
                except Exception:
                    pass
            candidates.append(item)
            if limit > 0 and len(candidates) >= limit:
                break

    if not any_ok and last_error is not None:
        raise last_error
    return candidates


def _is_processed_or_suppressed_readonly(keys: list[str], db_path: str | None = None) -> bool:
    """Check processed/suppressed tables strictly read-only without initializing or mutating DB."""
    hashes = queue_store._candidate_hashes(keys)
    if not hashes:
        return False
    target_db = queue_store._resolve_db_path(db_path)
    if not target_db or (target_db != ":memory:" and not os.path.exists(target_db)):
        return False
    if target_db == ":memory:":
        return False

    uri = f"{Path(os.path.abspath(target_db)).resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=30.0)
    try:
        conn.execute("PRAGMA query_only=ON;")
        tables = {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('processed_hashes', 'suppressed_hashes')"
            ).fetchall()
        }
        chunk_size = 400
        for i in range(0, len(hashes), chunk_size):
            chunk = hashes[i : i + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            if "processed_hashes" in tables:
                if (
                    conn.execute(
                        f"SELECT 1 FROM processed_hashes WHERE hash IN ({placeholders}) LIMIT 1",
                        chunk,
                    ).fetchone()
                    is not None
                ):
                    return True
            if "suppressed_hashes" in tables:
                if (
                    conn.execute(
                        f"SELECT 1 FROM suppressed_hashes WHERE hash IN ({placeholders}) LIMIT 1",
                        chunk,
                    ).fetchone()
                    is not None
                ):
                    return True
        return False
    finally:
        conn.close()


def fetch_upstream_source(
    cfg: dict[str, Any],
    seen_urls: set[str] | None = None,
    limit: int = 25,
    fetch_fn: Callable[[str], Any] | None = None,
    db_path: str | None = None,
    dry_run: bool = False,
) -> list[dict[str, Any]]:
    """Fetch candidates from a configured upstream source, skipping seen/processed items."""
    mode = str(cfg.get("mode") or "").strip()
    if mode == "inspirehep_json":
        raw_items = fetch_inspirehep(cfg, limit=limit, fetch_fn=fetch_fn)
    elif mode == "smartrecruiters_json":
        raw_items = fetch_smartrecruiters(cfg, limit=limit, fetch_fn=fetch_fn)
    elif mode == "direct_html_index":
        raw_items = fetch_direct_html_index(cfg, limit=limit, fetch_fn=fetch_fn)
    else:
        raise ValueError(f"Unsupported upstream source mode: {mode!r}")

    seen = seen_urls if seen_urls is not None else set()
    filtered: list[dict[str, Any]] = []
    for item in raw_items:
        link = str(item.get("link") or item.get("source_url") or "").strip()
        canon = http_client.canonicalize_url(link) if link else ""
        if canon and canon in seen:
            continue
        keys = [
            link,
            canon,
            str(item.get("source_url") or ""),
            *(item.get("extra_hashes") or []),
        ]
        already_seen = (
            _is_processed_or_suppressed_readonly(keys, db_path=db_path)
            if dry_run
            else queue_store.is_processed_or_suppressed(keys, db_path=db_path)
        )
        if already_seen:
            continue
        if canon:
            seen.add(canon)
        if link:
            seen.add(link)
        filtered.append(item)
        if limit > 0 and len(filtered) >= limit:
            break
    return filtered


def _is_upstream_direct_source(cfg: dict[str, Any]) -> bool:
    mode = str(cfg.get("mode") or "").strip()
    origin_type = str(cfg.get("origin_type") or "").strip()
    return mode in UPSTREAM_MODES and origin_type.startswith("direct")


def run_backfill(
    source_keys: list[str] | None = None,
    db_path: str | None = None,
    json_path: str | None = None,
    limit: int = 25,
    enqueue: bool = False,
    dry_run: bool = False,
    fetch_fn: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Run upstream direct/catalog backfill across selected or enabled direct sources."""
    portals = registry.load_portals(json_path)

    selected_keys: list[str] = []
    per_source: dict[str, dict[str, Any]] = {}
    if source_keys:
        for raw_key in source_keys:
            cleaned = str(raw_key or "").strip()
            if not cleaned:
                continue
            resolved = cleaned if cleaned in portals else registry.normalize_source_key(cleaned, portals=portals)
            if resolved not in portals:
                per_source[cleaned] = {"fetched": 0, "mode": "", "error": "unknown_source"}
                continue
            if portals[resolved].get("mode") not in UPSTREAM_MODES:
                per_source[resolved] = {
                    "fetched": 0,
                    "mode": str(portals[resolved].get("mode") or ""),
                    "error": "unsupported_mode",
                }
                continue
            if resolved not in selected_keys:
                selected_keys.append(resolved)
    else:
        for key, cfg in portals.items():
            if bool(cfg.get("enabled", True)) and _is_upstream_direct_source(cfg):
                selected_keys.append(key)

    seen_urls: set[str] = set()
    candidates: list[dict[str, Any]] = []
    sources_run: list[str] = []
    selected_cfgs: dict[str, dict[str, Any]] = {}

    for key in selected_keys:
        cfg = portals[key]
        selected_cfgs[key] = cfg
        sources_run.append(key)
        try:
            items = fetch_upstream_source(
                cfg,
                seen_urls=seen_urls,
                limit=limit,
                fetch_fn=fetch_fn,
                db_path=db_path,
                dry_run=dry_run,
            )
            per_source[key] = {
                "fetched": len(items),
                "mode": str(cfg.get("mode") or ""),
                "error": None,
            }
            candidates.extend(items)
        except Exception as exc:
            per_source[key] = {
                "fetched": 0,
                "mode": str(cfg.get("mode") or ""),
                "error": str(exc),
            }

    observations_recorded = 0
    enqueued_stats: dict[str, int] = {
        "enqueued": 0,
        "duplicates_skipped": 0,
        "suppressed_skipped": 0,
    }

    if not dry_run:
        if selected_cfgs:
            writer.sync_sources(selected_cfgs, db_path=db_path)

        observations: list[dict[str, Any]] = []
        for cand in candidates:
            link_val = str(cand.get("link") or cand.get("source_url") or "").strip()
            title_val = str(cand.get("title") or "").strip()
            inst_val = str(cand.get("institution") or "").strip()
            ckey = identity.canonical_key_for_row(link_val, title_val, inst_val)
            if not ckey or ckey == "nolink::::":
                continue
            observations.append(
                {
                    "canonical_key": ckey,
                    "source_key": str(cand.get("source_key") or ""),
                    "source_name": str(cand.get("source") or ""),
                    "source_url": str(cand.get("source_url") or link_val),
                    "official_url": str(cand.get("official_link") or link_val),
                    "link": link_val,
                    "title": title_val,
                    "institution": inst_val,
                    "published_at": str(cand.get("published_at") or ""),
                }
            )

        if observations:
            observations_recorded = writer.record_source_observations(observations, db_path=db_path)

        if enqueue and candidates:
            enqueued_stats = store_queue.enqueue_items(candidates, db_path=db_path)

    return {
        "sources_run": sources_run,
        "fetched_total": len(candidates),
        "per_source": per_source,
        "observations_recorded": observations_recorded,
        "enqueued": enqueued_stats,
        "candidates": candidates,
    }


def _extract_provenance_rows(report: dict[str, Any]) -> list[dict[str, Any]]:
    for key in ("sources", "rows", "by_source"):
        val = report.get(key)
        if isinstance(val, list):
            return [r for r in val if isinstance(r, dict)]
        if isinstance(val, dict):
            return [
                {"source_key": k, **v}
                for k, v in val.items()
                if isinstance(v, dict)
            ]
    return []


def _first_int(mappings: list[dict[str, Any]], keys: tuple[str, ...]) -> int | None:
    for m in mappings:
        if not isinstance(m, dict):
            continue
        for k in keys:
            val = m.get(k)
            if val is not None:
                try:
                    return int(round(float(val)))
                except (TypeError, ValueError):
                    continue
    return None


def _extract_coverage_metrics(report: dict[str, Any]) -> dict[str, int]:
    report = report if isinstance(report, dict) else {}
    summary = report.get("summary") if isinstance(report.get("summary"), dict) else {}
    totals = report.get("totals") if isinstance(report.get("totals"), dict) else {}
    rows = _extract_provenance_rows(report)

    mappings = [summary, totals, report]

    unique_qualified = _first_int(
        mappings,
        ("unique_qualified_total", "unique_qualified_coverage", "unique_qualified_yield", "unique_qualified"),
    )
    if unique_qualified is None:
        unique_qualified = sum(
            int(round(float(r.get("unique_qualified_yield") if r.get("unique_qualified_yield") is not None else (r.get("unique_qualified") or 0))))
            for r in rows
        )

    direct_rows = [
        r for r in rows
        if str(r.get("origin_type") or "").startswith("direct")
    ]
    active_direct_rows = [
        r for r in direct_rows
        if int(r.get("total_items") or r.get("items") or r.get("observed_count") or r.get("opportunities") or 0) > 0
    ]

    upstream_direct_count = _first_int(
        mappings,
        ("upstream_direct_count", "direct_sources_active", "direct_sources_count"),
    )
    if upstream_direct_count is None:
        upstream_direct_count = len(active_direct_rows) if active_direct_rows else len(direct_rows)

    upstream_direct_items = _first_int(
        mappings,
        ("upstream_direct_items", "direct_items_total", "upstream_direct_observations"),
    )
    if upstream_direct_items is None:
        upstream_direct_items = sum(
            int(r.get("total_items") or r.get("items") or r.get("observed_count") or r.get("opportunities") or 0)
            for r in direct_rows
        )

    net_covered = _first_int(
        mappings,
        (
            "net_covered_opportunities",
            "covered_opportunities",
            "distinct_opportunities",
            "total_opportunities",
            "unique_opportunities",
        ),
    )
    if net_covered is None:
        net_covered = sum(
            int(r.get("total_items") or r.get("items") or r.get("observed_count") or 0)
            for r in rows
        )

    return {
        "unique_qualified": unique_qualified,
        "upstream_direct_count": upstream_direct_count,
        "upstream_direct_items": upstream_direct_items,
        "net_covered_opportunities": net_covered,
    }


def compute_coverage_diff(before_report: dict[str, Any], after_report: dict[str, Any]) -> dict[str, Any]:
    """Compare B1 provenance coverage metrics before and after upstream backfill."""
    before_metrics = _extract_coverage_metrics(before_report)
    after_metrics = _extract_coverage_metrics(after_report)
    return {
        "before": before_metrics,
        "after": after_metrics,
        "unique_qualified_delta": after_metrics["unique_qualified"] - before_metrics["unique_qualified"],
        "upstream_direct_count_delta": (
            after_metrics["upstream_direct_count"] - before_metrics["upstream_direct_count"]
        ),
        "upstream_direct_items_delta": (
            after_metrics["upstream_direct_items"] - before_metrics["upstream_direct_items"]
        ),
        "net_covered_opportunities_delta": (
            after_metrics["net_covered_opportunities"] - before_metrics["net_covered_opportunities"]
        ),
    }
