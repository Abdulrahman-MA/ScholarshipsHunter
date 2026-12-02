import argparse
import html
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from urllib.parse import urlparse
from bs4 import BeautifulSoup

_SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_REPO_ROOT = os.path.dirname(_SRC_DIR)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from core import config, dates, http_client, portal_sources, queue_store
from scrapers import opportunitygenie
from src.sources import backfill as sources_backfill
from src.sources import registry as sources_registry
from src.store import identity as store_identity
from src.store import writer as store_writer

ROUNDUP_RE = re.compile(r"\btop[-\s]+\d+\b|\blist of\b|\bscholarships in [a-z]+\b", re.IGNORECASE)
EXPLICIT_DEADLINE_RE = re.compile(
    r"(?:application\s+deadline|deadline|last\s+date\s+to\s+apply|closing\s+date)\s*[:\-]\s*([^\n\r]{3,70})",
    re.IGNORECASE,
)


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1].lower()
    return tag.lower()


def _infer_source_name(url: str, portals: dict[str, dict] | None = None) -> str:
    host = urlparse(url).netloc.lower().lstrip("www.")
    catalog = portals or portal_sources.load_portals()
    for cfg in catalog.values():
        cfg_host = urlparse(cfg.get("base_url", "")).netloc.lower().lstrip("www.")
        if cfg_host and (host == cfg_host or host.endswith("." + cfg_host)):
            return cfg.get("name", cfg_host)
    if "opportunitygenie.org" in host:
        return "OpportunityGenie"
    return host or "Portal Feed"


def _has_explicit_expired_deadline(text: str) -> bool:
    if not text:
        return False
    for match in EXPLICIT_DEADLINE_RE.finditer(text):
        snippet = match.group(1).strip()
        if dates.is_deadline_expired(snippet):
            return True
    return False


def _build_article_message(
    source_name: str,
    raw_url: str,
    final_url: str,
    title: str,
    extracted: dict,
    extra_hashes: list[str] | None = None,
    pub_date: str = "",
) -> dict | None:
    clean_title = (title or extracted.get("title") or "").strip() or "Scholarship Opportunity"
    body = (extracted.get("text") or "").strip()
    if len(body) < 80:
        return None
    if _has_explicit_expired_deadline(body):
        return None
    canon_final = http_client.canonicalize_url(final_url or raw_url)
    official_links = extracted.get("official_links") or []
    official_link = http_client.canonicalize_url(official_links[0]) if official_links else ""
    header_lines = [
        f"Title: {clean_title}",
        f"Source URL: {canon_final}",
    ]
    if official_link:
        header_lines.append(f"Official Link: {official_link}")
    if pub_date:
        header_lines.append(f"Published Date: {pub_date[:10]}")
    full_text = "\n".join(header_lines) + "\n\nFull Article Content:\n" + body[:12000]
    hashes: list[str] = []
    for candidate in [raw_url, final_url, canon_final, *(extra_hashes or [])]:
        cleaned = (candidate or "").strip()
        if cleaned and cleaned not in hashes:
            hashes.append(cleaned)
    return {
        "source": source_name,
        "link": canon_final,
        "title": clean_title,
        "official_link": official_link,
        "extra_hashes": hashes,
        "text": full_text,
        "scraped_date": dates.normalize_scraped_date(None),
    }


def parse_rss_items(xml_text: str) -> list[dict]:
    items: list[dict] = []
    if not xml_text:
        return items
    try:
        root = ET.fromstring(xml_text.lstrip("\ufeff").strip())
        for elem in root.iter():
            tag = _local_tag(elem.tag)
            if tag not in ("item", "entry"):
                continue
            title = ""
            link = ""
            content = ""
            description = ""
            pub_date = ""
            for child in elem:
                ctag = _local_tag(child.tag)
                ctext = (child.text or "").strip()
                if ctag == "title" and not title:
                    title = html.unescape(ctext)
                elif ctag == "link" and not link:
                    link = (ctext or child.attrib.get("href", "")).strip()
                elif ctag == "encoded":
                    content = ctext
                elif ctag in ("description", "summary", "content") and not description:
                    description = ctext
                elif ctag in ("pubdate", "published", "updated") and not pub_date:
                    pub_date = ctext
            if link:
                items.append(
                    {
                        "title": title,
                        "link": link,
                        "content": content or description,
                        "pub_date": pub_date,
                    }
                )
        if items:
            return items
    except ET.ParseError:
        pass

    soup = BeautifulSoup(xml_text, "html.parser")
    for item_tag in soup.find_all(["item", "entry"]):
        t_el = item_tag.find("title")
        l_el = item_tag.find("link")
        c_el = item_tag.find("content:encoded") or item_tag.find("encoded") or item_tag.find("description") or item_tag.find("summary")
        p_el = item_tag.find("pubdate") or item_tag.find("pubDate") or item_tag.find("published")
        link_val = ""
        if l_el:
            link_val = l_el.get_text(strip=True) or (l_el.get("href") or "").strip()
        if link_val:
            items.append(
                {
                    "title": html.unescape(t_el.get_text(strip=True)) if t_el else "",
                    "link": link_val,
                    "content": c_el.get_text() if c_el else "",
                    "pub_date": p_el.get_text(strip=True) if p_el else "",
                }
            )
    return items


def parse_sitemap_xml(xml_text: str) -> tuple[str, list[tuple[str, str]]]:
    if not xml_text:
        return "urlset", []
    entries: list[tuple[str, str]] = []
    try:
        root = ET.fromstring(xml_text.lstrip("\ufeff").strip())
        root_kind = _local_tag(root.tag)
        node_tag = "sitemap" if root_kind == "sitemapindex" else "url"
        for elem in root.iter():
            if _local_tag(elem.tag) != node_tag:
                continue
            loc = ""
            lastmod = ""
            for child in elem:
                ctag = _local_tag(child.tag)
                if ctag == "loc":
                    loc = (child.text or "").strip()
                elif ctag == "lastmod":
                    lastmod = (child.text or "").strip()
            if loc:
                entries.append((loc, lastmod))
        return ("sitemapindex" if root_kind == "sitemapindex" else "urlset"), entries
    except ET.ParseError:
        soup = BeautifulSoup(xml_text, "html.parser")
        if soup.find("sitemapindex"):
            for node in soup.find_all("sitemap"):
                loc_el = node.find("loc")
                mod_el = node.find("lastmod")
                if loc_el and loc_el.get_text(strip=True):
                    entries.append((loc_el.get_text(strip=True), mod_el.get_text(strip=True) if mod_el else ""))
            return "sitemapindex", entries
        for node in soup.find_all("url"):
            loc_el = node.find("loc")
            mod_el = node.find("lastmod")
            if loc_el and loc_el.get_text(strip=True):
                entries.append((loc_el.get_text(strip=True), mod_el.get_text(strip=True) if mod_el else ""))
        return "urlset", entries


def _fetch_and_build_article(
    source_name: str,
    target_url: str,
    seen_urls: set[str],
    extra_hashes: list[str] | None = None,
    fallback_title: str = "",
) -> tuple[dict | None, dict]:
    canon_target = http_client.canonicalize_url(target_url)
    if canon_target in seen_urls or queue_store.is_processed_or_suppressed([target_url, canon_target]):
        return None, {}
    seen_urls.add(canon_target)
    try:
        final_url, html_str, status = http_client.fetch_url(target_url, timeout=20.0)
    except Exception:
        return None, {}
    if status >= 400 or not html_str:
        return None, {}
    canon_final = http_client.canonicalize_url(final_url or canon_target)
    if canon_final != canon_target:
        if canon_final in seen_urls or queue_store.is_processed_or_suppressed([final_url, canon_final]):
            return None, {}
        seen_urls.add(canon_final)
    extracted = http_client.extract_article_content_and_links(html_str, canon_final)
    msg = _build_article_message(
        source_name=source_name,
        raw_url=target_url,
        final_url=canon_final,
        title=extracted.get("title") or fallback_title,
        extracted=extracted,
        extra_hashes=extra_hashes,
    )
    return msg, extracted


def harvest_rss_portal(
    portal: dict,
    max_items: int,
    seen_urls: set[str],
    stats: dict[str, int] | None = None,
) -> list[dict]:
    rss_url = portal.get("rss") or f"{portal['base_url'].rstrip('/')}/feed/"
    source_name = portal.get("name", portal.get("key", "RSS Portal"))
    results: list[dict] = []
    try:
        _, xml_text, status = http_client.fetch_url(rss_url, timeout=20.0)
    except Exception as exc:
        print(f"  [!] RSS fetch failed for {source_name}: {exc}")
        if stats is not None:
            stats["failed"] += 1
        return results
    if status >= 400 or not xml_text:
        print(f"  [!] RSS returned HTTP {status} for {source_name}")
        if stats is not None:
            stats["failed"] += 1
        return results

    if stats is not None:
        stats["succeeded"] += 1
    rss_items = parse_rss_items(xml_text)
    print(f"  -> RSS fallback parsed {len(rss_items)} item(s) from {rss_url}")
    for entry in rss_items[:max_items]:
        raw_link = entry["link"].strip()
        canon_link = http_client.canonicalize_url(raw_link)
        if not canon_link or canon_link in seen_urls:
            continue
        if queue_store.is_processed_or_suppressed([raw_link, canon_link]):
            continue
        seen_urls.add(canon_link)
        extracted = http_client.extract_article_content_and_links(entry.get("content", ""), canon_link)
        body_len = len((extracted.get("text") or "").strip())
        is_excerpt = body_len < 400 or "[...]" in entry.get("content", "") or "appeared first on" in entry.get("content", "").lower()
        final_url = canon_link
        if is_excerpt or not extracted.get("official_links"):
            try:
                fetched_url, page_html, page_status = http_client.fetch_url(canon_link, timeout=20.0)
                if page_status < 400 and page_html:
                    final_url = http_client.canonicalize_url(fetched_url or canon_link)
                    full_extracted = http_client.extract_article_content_and_links(page_html, final_url)
                    if len(full_extracted.get("text", "")) > len(extracted.get("text", "")):
                        extracted = full_extracted
            except Exception:
                pass
        msg = _build_article_message(
            source_name=source_name,
            raw_url=raw_link,
            final_url=final_url,
            title=entry.get("title") or extracted.get("title", ""),
            extracted=extracted,
            pub_date=entry.get("pub_date", ""),
        )
        if msg:
            results.append(msg)
    return results


def harvest_wp_rest_portal(
    portal: dict,
    pages: int,
    per_page: int,
    seen_urls: set[str],
    stats: dict[str, int] | None = None,
) -> list[dict]:
    base_url = portal["base_url"].rstrip("/")
    source_name = portal.get("name", portal.get("key", "WP Portal"))
    categories = portal.get("categories", "").strip()
    exclude_cats = portal.get("exclude_categories", "").strip()
    results: list[dict] = []
    used_fallback = False
    page1_ok = False

    for page_num in range(1, pages + 1):
        params = [f"per_page={per_page}", f"page={page_num}"]
        if categories:
            params.append(f"categories={categories}")
        if exclude_cats:
            params.append(f"categories_exclude={exclude_cats}")
        api_url = f"{base_url}/wp-json/wp/v2/posts?" + "&".join(params)
        try:
            _, body, status = http_client.fetch_url(api_url, timeout=20.0)
        except Exception as exc:
            print(f"  [!] WP REST error on {source_name} page {page_num}: {exc}")
            if page_num == 1:
                used_fallback = True
            break

        if status == 400 and page_num > 1:
            break
        if status in (202, 403, 404, 429, 500, 502, 503) or status >= 400:
            print(f"  [!] WP REST returned HTTP {status} for {source_name}; falling back to RSS.")
            if page_num == 1:
                used_fallback = True
            break

        try:
            posts = json.loads(body.lstrip("\ufeff"))
        except Exception:
            print(f"  [!] Non-JSON WP REST response for {source_name}; falling back to RSS.")
            if page_num == 1:
                used_fallback = True
            break

        if not isinstance(posts, list):
            if page_num == 1:
                used_fallback = True
            break
        if page_num == 1:
            page1_ok = True
        if not posts:
            break

        print(f"  -> {source_name} page {page_num}/{pages}: {len(posts)} post(s)")
        for post in posts:
            raw_link = str(post.get("link", "")).strip()
            if not raw_link:
                continue
            canon_link = http_client.canonicalize_url(raw_link)
            if canon_link in seen_urls or queue_store.is_processed_or_suppressed([raw_link, canon_link]):
                continue
            seen_urls.add(canon_link)
            raw_title = str(post.get("title", {}).get("rendered", ""))
            title = html.unescape(raw_title).strip()
            raw_html = str(post.get("content", {}).get("rendered", ""))
            extracted = http_client.extract_article_content_and_links(raw_html, canon_link)
            final_url = canon_link
            if len((extracted.get("text") or "").strip()) < 250:
                try:
                    fetched_url, page_html, page_status = http_client.fetch_url(canon_link, timeout=20.0)
                    if page_status < 400 and page_html:
                        final_url = http_client.canonicalize_url(fetched_url or canon_link)
                        full_extracted = http_client.extract_article_content_and_links(page_html, final_url)
                        if len(full_extracted.get("text", "")) > len(extracted.get("text", "")):
                            extracted = full_extracted
                except Exception:
                    pass
            msg = _build_article_message(
                source_name=source_name,
                raw_url=raw_link,
                final_url=final_url,
                title=title or extracted.get("title", ""),
                extracted=extracted,
                pub_date=str(post.get("date", "")),
            )
            if msg:
                results.append(msg)

    if used_fallback:
        return harvest_rss_portal(portal, max_items=pages * per_page, seen_urls=seen_urls, stats=stats)
    if stats is not None:
        if page1_ok:
            stats["succeeded"] += 1
        else:
            stats["failed"] += 1
    return results


def _matches_url_filter(url: str, url_filters: list[str]) -> bool:
    if not url_filters:
        return True
    parsed = urlparse(url)
    path = parsed.path or "/"
    for prefix in url_filters:
        norm_prefix = prefix if prefix.endswith("/") else prefix + "/"
        if norm_prefix in path and not path.rstrip("/").endswith(prefix.rstrip("/")):
            return True
    return False


def harvest_sitemap_portal(
    portal: dict,
    max_sitemap_urls: int,
    seen_urls: set[str],
    stats: dict[str, int] | None = None,
) -> list[dict]:
    base_url = portal["base_url"].rstrip("/")
    source_name = portal.get("name", portal.get("key", "Sitemap Portal"))
    sitemap_url = portal.get("sitemap") or f"{base_url}/sitemap.xml"
    url_filters = list(portal.get("url_filter") or [])
    section_paths = list(portal.get("section_paths") or [])

    candidates: dict[str, str] = {}
    root_ok = False
    section_ok = False
    try:
        _, root_xml, status = http_client.fetch_url(sitemap_url, timeout=20.0)
        if status < 400 and root_xml:
            kind, entries = parse_sitemap_xml(root_xml)
            if kind == "sitemapindex":
                if not entries:
                    root_ok = True
                sub_maps = sorted(
                    entries,
                    key=lambda item: ("blog" in item[0].lower(), item[1]),
                    reverse=True,
                )
                for sub_loc, _ in sub_maps[:10]:
                    try:
                        _, sub_xml, sub_status = http_client.fetch_url(sub_loc, timeout=20.0)
                    except Exception:
                        continue
                    if sub_status >= 400 or not sub_xml:
                        continue
                    root_ok = True
                    sub_kind, sub_entries = parse_sitemap_xml(sub_xml)
                    if sub_kind == "urlset":
                        for loc, lastmod in sub_entries:
                            if _matches_url_filter(loc, url_filters):
                                canon = http_client.canonicalize_url(loc)
                                if canon not in candidates or lastmod > candidates[canon]:
                                    candidates[canon] = lastmod
            else:
                root_ok = True
                for loc, lastmod in entries:
                    if _matches_url_filter(loc, url_filters):
                        canon = http_client.canonicalize_url(loc)
                        if canon not in candidates or lastmod > candidates[canon]:
                            candidates[canon] = lastmod
    except Exception as exc:
        print(f"  [!] Sitemap fetch failed for {source_name}: {exc}")

    for sec_path in section_paths:
        sec_url = f"{base_url}{sec_path if sec_path.startswith('/') else '/' + sec_path}"
        try:
            final_sec, sec_html, sec_status = http_client.fetch_url(sec_url, timeout=20.0)
        except Exception:
            continue
        if sec_status >= 400 or not sec_html:
            continue
        section_ok = True
        sec_extracted = http_client.extract_article_content_and_links(sec_html, final_sec or sec_url)
        for internal_link in sec_extracted.get("internal_scholarship_links", []):
            if _matches_url_filter(internal_link, url_filters):
                canon = http_client.canonicalize_url(internal_link)
                candidates.setdefault(canon, "")

    if stats is not None:
        if root_ok or section_ok:
            stats["succeeded"] += 1
        else:
            stats["failed"] += 1

    ordered_urls = [
        loc
        for loc, _ in sorted(candidates.items(), key=lambda pair: pair[1], reverse=True)
    ]
    unseen_urls = [
        u for u in ordered_urls
        if u not in seen_urls and not queue_store.is_processed_or_suppressed([u])
    ][:max_sitemap_urls]

    print(f"  -> {source_name} sitemap/sections found {len(ordered_urls)} matching URL(s), fetching {len(unseen_urls)} new...")
    results: list[dict] = []
    for target_url in unseen_urls:
        msg, _ = _fetch_and_build_article(source_name, target_url, seen_urls)
        if msg:
            results.append(msg)
    return results


def harvest_seed_url(
    url: str,
    max_fanout: int = 15,
    source_name: str | None = None,
    seen_urls: set[str] | None = None,
    stats: dict[str, int] | None = None,
) -> list[dict]:
    if seen_urls is None:
        seen_urls = set()
    raw_seed = (url or "").strip()
    if not raw_seed:
        return []
    portals = portal_sources.load_portals()
    results: list[dict] = []

    if "opportunitygenie.org/s/" in raw_seed.lower():
        if raw_seed in seen_urls or http_client.canonicalize_url(raw_seed) in seen_urls:
            if stats is not None:
                stats["succeeded"] += 1
            return results
        resolved = opportunitygenie.resolve_opportunitygenie_uuid(raw_seed)
        if resolved is None:
            if stats is not None:
                stats["failed"] += 1
            return results
        if stats is not None:
            stats["succeeded"] += 1
        if not dates.is_deadline_expired(resolved.get("deadline", "")):
            keys = [raw_seed, resolved.get("link", ""), resolved.get("source_url", "")]
            if not queue_store.is_processed_or_suppressed(keys):
                canon = http_client.canonicalize_url(resolved.get("link") or raw_seed)
                if canon not in seen_urls:
                    seen_urls.add(canon)
                    resolved["extra_hashes"] = list(dict.fromkeys([k for k in keys if k] + resolved.get("extra_hashes", [])))
                    results.append(resolved)
        return results

    try:
        final_url, body, status = http_client.fetch_url(raw_seed, timeout=20.0)
    except Exception as exc:
        print(f"  [!] Failed to fetch seed URL {raw_seed}: {exc}")
        if stats is not None:
            stats["failed"] += 1
        return results

    if status >= 400 or not body:
        print(f"  [!] Seed URL returned HTTP {status}: {raw_seed}")
        if stats is not None:
            stats["failed"] += 1
        return results

    canon_final = http_client.canonicalize_url(final_url or raw_seed)
    if "opportunitygenie.org/s/" in canon_final.lower():
        if canon_final in seen_urls:
            if stats is not None:
                stats["succeeded"] += 1
            return results
        resolved = opportunitygenie.resolve_opportunitygenie_uuid(canon_final)
        if resolved is None:
            if stats is not None:
                stats["failed"] += 1
            return results
        if stats is not None:
            stats["succeeded"] += 1
        if not dates.is_deadline_expired(resolved.get("deadline", "")):
            keys = [raw_seed, final_url, canon_final, resolved.get("link", ""), resolved.get("source_url", "")]
            if not queue_store.is_processed_or_suppressed(keys):
                canon_resolved = http_client.canonicalize_url(resolved.get("link") or canon_final)
                if canon_resolved not in seen_urls:
                    seen_urls.add(canon_resolved)
                    seen_urls.add(canon_final)
                    resolved["extra_hashes"] = list(dict.fromkeys([k for k in keys if k] + resolved.get("extra_hashes", [])))
                    results.append(resolved)
        return results

    if stats is not None:
        stats["succeeded"] += 1

    resolved_source = source_name or _infer_source_name(canon_final, portals)
    extracted = http_client.extract_article_content_and_links(body, canon_final)
    title = (extracted.get("title") or "").strip()
    url_path = urlparse(canon_final).path or ""
    internal_links = extracted.get("internal_scholarship_links") or []
    is_roundup = bool(ROUNDUP_RE.search(f"{title} {url_path}")) and len(internal_links) >= 3

    if not is_roundup:
        seed_keys = [raw_seed, final_url, canon_final]
        if canon_final not in seen_urls and not queue_store.is_processed_or_suppressed(seed_keys):
            seen_urls.add(canon_final)
            msg = _build_article_message(
                source_name=resolved_source,
                raw_url=raw_seed,
                final_url=canon_final,
                title=title,
                extracted=extracted,
                extra_hashes=seed_keys,
            )
            if msg:
                results.append(msg)

    fanout_count = 0
    section_index_paths = {
        "/scholarships",
        "/scholarship-updates",
        "/internships",
        "/exchange-programs",
        "/blog",
        "/news",
    }
    for child_url in internal_links:
        if fanout_count >= max_fanout:
            break
        canon_child = http_client.canonicalize_url(child_url)
        child_path = urlparse(canon_child).path.rstrip("/").lower()
        if child_path in section_index_paths:
            continue
        if not canon_child or canon_child == canon_final or canon_child in seen_urls:
            continue
        if queue_store.is_processed_or_suppressed([child_url, canon_child]):
            continue
        msg, _ = _fetch_and_build_article(resolved_source, child_url, seen_urls)
        if msg:
            results.append(msg)
            fanout_count += 1

    return results


def run(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Multi-Adapter Scholarship Portal & Seed-Link Harvester")
    parser.add_argument("--portal", type=str, default=None, help="'all' or comma-separated portal keys")
    parser.add_argument("--pages", type=int, default=2, help="Archive pages per WP REST portal")
    parser.add_argument("--per-page", type=int, default=25, help="Posts per page for WP REST (max 100)")
    parser.add_argument("--max-sitemap-urls", type=int, default=40, help="Max new URLs per sitemap portal")
    parser.add_argument("--seed-url", nargs="*", default=None, help="One or more seed or roundup URLs to harvest")
    parser.add_argument("--seed-file", type=str, default=config.SEED_LINKS_FILE, help="Path to seed links file")
    parser.add_argument("--include-seeds", action="store_true", help="Also harvest seed links from --seed-file")
    parser.add_argument("--include-disabled", action="store_true", help="Harvest disabled portals as well")
    parser.add_argument("--no-eval", action="store_true", help="Skip triggering src/main.py backlog evaluation")
    args = parser.parse_args(argv)

    queue_store.init_db()
    per_page = min(max(args.per_page, 1), 100)
    pages = max(args.pages, 1)
    max_sitemap_urls = max(args.max_sitemap_urls, 1)

    portals = portal_sources.load_portals()
    seen_urls: set[str] = set()
    for b_item in queue_store.load_backlog():
        if not isinstance(b_item, dict):
            continue
        raw_b_link = str(b_item.get("link") or "").strip()
        if raw_b_link:
            seen_urls.add(raw_b_link)
            canon_b = http_client.canonicalize_url(raw_b_link)
            if canon_b:
                seen_urls.add(canon_b)

    harvested_items: list[dict] = []
    stats: dict[str, int] = {"succeeded": 0, "failed": 0}

    portal_arg = args.portal
    if portal_arg is None and not args.seed_url and not args.include_seeds:
        portal_arg = "all"

    if portal_arg:
        if portal_arg.strip().lower() == "all":
            if args.include_disabled:
                selected_keys = list(portals.keys())
            else:
                selected_keys = [k for k, cfg in portals.items() if cfg.get("enabled", True)]
        else:
            selected_keys = [k.strip() for k in portal_arg.split(",") if k.strip()]

        for key in selected_keys:
            cfg = portals.get(key)
            if not cfg:
                print(f"[!] Unknown portal key '{key}', skipping.")
                stats["failed"] += 1
                continue
            if not cfg.get("enabled", True) and not args.include_disabled:
                print(f"[PortalFeeds] Skipping disabled portal '{key}' (pass --include-disabled to override).")
                continue
            mode = cfg.get("mode", "wp_rest")
            print(f"[PortalFeeds] Harvesting {cfg.get('name', key)} ({mode})...")
            portal_items: list[dict] = []
            if mode == "wp_rest":
                portal_items = harvest_wp_rest_portal(cfg, pages, per_page, seen_urls, stats=stats)
            elif mode == "sitemap_xml":
                portal_items = harvest_sitemap_portal(cfg, max_sitemap_urls, seen_urls, stats=stats)
            elif mode in sources_backfill.UPSTREAM_MODES:
                try:
                    portal_items = sources_backfill.fetch_upstream_source(
                        cfg,
                        seen_urls=seen_urls,
                        limit=pages * per_page,
                    )
                    stats["succeeded"] += 1
                except Exception as exc:
                    print(f"  [!] Upstream fetch failed for {cfg.get('name', key)}: {exc}")
                    stats["failed"] += 1
            else:
                portal_items = harvest_rss_portal(cfg, max_items=pages * per_page, seen_urls=seen_urls, stats=stats)
            for item in portal_items:
                if isinstance(item, dict):
                    item.setdefault("source_key", key)
            harvested_items.extend(portal_items)

    seed_targets: list[str] = []
    if args.include_seeds:
        seed_targets.extend(portal_sources.load_seed_links(args.seed_file))
    if args.seed_url:
        for u in args.seed_url:
            if u and u.strip() and u.strip() not in seed_targets:
                seed_targets.append(u.strip())

    for seed in seed_targets:
        print(f"[PortalFeeds] Harvesting seed URL: {seed}")
        seed_items = harvest_seed_url(seed, max_fanout=15, seen_urls=seen_urls, stats=stats)
        for item in seed_items:
            if isinstance(item, dict) and not item.get("source_key"):
                skey = sources_registry.normalize_source_key(str(item.get("source") or ""), portals=portals)
                if skey and skey != "unknown":
                    item["source_key"] = skey
        harvested_items.extend(seed_items)

    added = queue_store.append_to_backlog(harvested_items) if harvested_items else 0
    if harvested_items:
        try:
            observations = []
            for item in harvested_items:
                if not isinstance(item, dict):
                    continue
                link_val = str(item.get("link") or item.get("source_url") or "").strip()
                title_val = str(item.get("title") or "").strip()
                inst_val = str(item.get("institution") or "").strip()
                ckey = store_identity.canonical_key_for_row(link_val, title_val, inst_val)
                if not ckey or ckey == "nolink::::":
                    continue
                skey = str(item.get("source_key") or "").strip() or sources_registry.normalize_source_key(
                    str(item.get("source") or ""),
                    portals=portals,
                )
                if not skey or skey == "unknown":
                    continue
                observations.append({
                    "canonical_key": ckey,
                    "source_key": skey,
                    "source_name": str(item.get("source") or ""),
                    "source_url": str(item.get("source_url") or link_val),
                    "official_url": str(item.get("official_link") or ""),
                    "link": link_val,
                    "title": title_val,
                    "institution": inst_val,
                    "published_at": str(item.get("published_at") or ""),
                })
            if observations:
                store_writer.record_source_observations(observations)
        except Exception as exc:
            print(f"  [!] Warning: failed to record source observations: {exc}")
    print(f"[PortalFeeds] Harvested {len(harvested_items)} candidate(s); queued {added} new item(s) to backlog.")

    if not args.no_eval and (added > 0 or bool(queue_store.load_backlog())):
        print("[PortalFeeds] Triggering AI Evaluation Pipeline (src/main.py --mode backlog)...")
        eval_proc = subprocess.run([sys.executable, os.path.join(_SRC_DIR, "main.py"), "--mode", "backlog"])
        if eval_proc.returncode != 0:
            return eval_proc.returncode

    if stats["failed"] > 0 and stats["succeeded"] == 0:
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(run())
