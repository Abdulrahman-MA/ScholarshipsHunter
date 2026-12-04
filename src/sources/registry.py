"""Unified source registry, normalization, and provenance pruning policy."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from copy import deepcopy
from typing import Any, Iterable
from urllib.parse import urlparse

if __package__ and __package__.startswith("src."):
    from src.core import config, http_client
else:
    try:
        from core import config, http_client
    except ImportError:
        _SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if _SRC_DIR not in sys.path:
            sys.path.insert(0, _SRC_DIR)
        from core import config, http_client


def _with_provenance_defaults(entry: dict[str, Any]) -> dict[str, Any]:
    out = dict(entry)
    out.setdefault("overlap_rate", None)
    out.setdefault("duplicate_of", None)
    out.setdefault("unique_qualified_yield", None)
    out.setdefault("median_lag_days", None)
    out.setdefault("notes", "")
    return out


DIRECT_SCRAPER_SOURCES: dict[str, dict[str, Any]] = {
    "opportunitygenie": {
        "key": "opportunitygenie",
        "name": "OpportunityGenie",
        "origin_type": "direct_catalog",
        "mode": "standalone_scraper",
        "base_url": "https://opportunitygenie.org",
        "is_aggregator_host": False,
        "enabled": True,
        "source_aliases": [
            "OpportunityGenie",
            "Opportunity Genie",
        ],
    },
    "catchthatscholarship": {
        "key": "catchthatscholarship",
        "name": "Catch That Scholarship",
        "origin_type": "direct_catalog",
        "mode": "standalone_scraper",
        "base_url": "https://catchthatscholarship.com",
        "is_aggregator_host": False,
        "enabled": True,
        "source_aliases": [
            "Catch That Scholarship",
            "CatchThatScholarship",
        ],
    },
    "gradschoolshopper": {
        "key": "gradschoolshopper",
        "name": "GradSchoolShopper",
        "origin_type": "direct_catalog",
        "mode": "standalone_scraper",
        "base_url": "https://gradschoolshopper.com",
        "is_aggregator_host": False,
        "enabled": True,
        "source_aliases": [
            "GradSchoolShopper",
            "Grad School Shopper",
            "AIP GradSchoolShopper",
        ],
    },
    "hussainsilat": {
        "key": "hussainsilat",
        "name": "Hussain Silat (Italy Universities)",
        "origin_type": "direct_catalog",
        "mode": "standalone_scraper",
        "base_url": "https://hussainsilat.com",
        "is_aggregator_host": False,
        "enabled": True,
        "source_aliases": [
            "Hussain Silat (Italy Universities)",
            "Hussain Silat",
            "HussainSilat",
        ],
    },
    "profellow": {
        "key": "profellow",
        "name": "ProFellow",
        "origin_type": "direct_catalog",
        "mode": "standalone_scraper",
        "base_url": "https://www.profellow.com",
        "is_aggregator_host": False,
        "enabled": True,
        "source_aliases": [
            "ProFellow",
        ],
    },
    "wemakescholars": {
        "key": "wemakescholars",
        "name": "WeMakeScholars",
        "origin_type": "direct_catalog",
        "mode": "standalone_scraper",
        "base_url": "https://www.wemakescholars.com",
        "is_aggregator_host": False,
        "enabled": True,
        "source_aliases": [
            "WeMakeScholars",
            "We Make Scholars",
        ],
    },
    "mastersportal": {
        "key": "mastersportal",
        "name": "MastersPortal",
        "origin_type": "direct_catalog",
        "mode": "standalone_scraper",
        "base_url": "https://www.mastersportal.com",
        "is_aggregator_host": False,
        "enabled": True,
        "source_aliases": [
            "MastersPortal",
            "Masters Portal",
        ],
    },
}


LEGACY_AGGREGATOR_ALIASES: dict[str, str] = {
    # Legacy WhatsApp relay channels (must remain distinct from active WP REST portals)
    "world scholarship opportunities (whatsapp)": "legacy_whatsapp_world_scholarship_opportunities",
    "world scholarship opportunities(whatsapp)": "legacy_whatsapp_world_scholarship_opportunities",
    "world scholarship opportunities": "legacy_whatsapp_world_scholarship_opportunities",
    "bright scholarship (whatsapp)": "legacy_whatsapp_bright_scholarship",
    "bright scholarship(whatsapp)": "legacy_whatsapp_bright_scholarship",
    "fully scholarships (whatsapp)": "legacy_whatsapp_fully_scholarships",
    "fully scholarships(whatsapp)": "legacy_whatsapp_fully_scholarships",
    "scholarships corner (whatsapp)": "legacy_whatsapp_scholarships_corner",
    "scholarships corner(whatsapp)": "legacy_whatsapp_scholarships_corner",
    "opportunities corners (whatsapp)": "legacy_whatsapp_opportunities_corners",
    "opportunities corners(whatsapp)": "legacy_whatsapp_opportunities_corners",
    "global gleaning (whatsapp)": "legacy_whatsapp_global_gleaning",
    "global gleaning(whatsapp)": "legacy_whatsapp_global_gleaning",
    "acadimia italia (whatsapp)": "legacy_whatsapp_acadimia_italia",
    "acadimia italia(whatsapp)": "legacy_whatsapp_acadimia_italia",
    "acadimia italia": "legacy_whatsapp_acadimia_italia",
    # Active portal display-name aliases
    "scholarships corner": "scholarshipscorner",
    "bright scholarship": "brightscholarship",
    "fully scholarships": "fullyscholarships",
    "opportunities corners": "opportunitiescorners",
    "global gleaning": "globalgleaning",
    "premium essay writers": "premium_essay_writers",
    "euromag opportunities": "euromag",
    "euromag": "euromag",
}


DEFAULT_PORTALS: dict[str, dict[str, Any]] = {
    "fullyscholarships": _with_provenance_defaults({
        "key": "fullyscholarships",
        "name": "Fully Scholarships",
        "base_url": "https://fullyscholarships.com",
        "mode": "wp_rest",
        "categories": "133,4002,4003,138,141,4081,137",
        "exclude_categories": "",
        "rss": "https://fullyscholarships.com/feed/",
        "origin_type": "aggregator_portal",
        "is_aggregator_host": True,
        "enabled": True,
    }),
    "globalgleaning": _with_provenance_defaults({
        "key": "globalgleaning",
        "name": "Global Gleaning",
        "base_url": "https://globalgleaning.com",
        "mode": "wp_rest",
        "categories": "41,42,24",
        "exclude_categories": "44,43,45",
        "rss": "https://globalgleaning.com/feed/",
        "origin_type": "aggregator_portal",
        "is_aggregator_host": True,
        "enabled": True,
    }),
    "brightscholarship": _with_provenance_defaults({
        "key": "brightscholarship",
        "name": "Bright Scholarship",
        "base_url": "https://brightscholarship.com",
        "mode": "wp_rest",
        "categories": "15,929,16,13,8,18",
        "exclude_categories": "",
        "rss": "https://brightscholarship.com/feed/",
        "origin_type": "aggregator_portal",
        "is_aggregator_host": True,
        "enabled": True,
    }),
    "scholarshipscorner": _with_provenance_defaults({
        "key": "scholarshipscorner",
        "name": "Scholarships Corner",
        "base_url": "https://scholarshipscorner.website",
        "mode": "wp_rest",
        "categories": "27,28,2,84,2027,87",
        "exclude_categories": "",
        "rss": "https://scholarshipscorner.website/feed/",
        "origin_type": "aggregator_portal",
        "is_aggregator_host": True,
        "enabled": True,
    }),
    "opportunitiescorners": _with_provenance_defaults({
        "key": "opportunitiescorners",
        "name": "Opportunities Corners",
        "base_url": "https://opportunitiescorners.com",
        "mode": "wp_rest",
        "categories": "",
        "exclude_categories": "",
        "rss": "https://opportunitiescorners.com/feed/",
        "origin_type": "aggregator_portal",
        "is_aggregator_host": True,
        "enabled": True,
    }),
    "premium_essay_writers": _with_provenance_defaults({
        "key": "premium_essay_writers",
        "name": "Premium Essay Writers",
        "base_url": "https://www.premium-essay-writers.com",
        "mode": "sitemap_xml",
        "sitemap": "https://www.premium-essay-writers.com/sitemap.xml",
        "section_paths": ["/scholarships", "/scholarship-updates", "/internships"],
        "url_filter": ["/scholarships/", "/scholarship-updates/", "/internships/"],
        "origin_type": "aggregator_portal",
        "is_aggregator_host": True,
        "enabled": True,
    }),
    "euromag": _with_provenance_defaults({
        "key": "euromag",
        "name": "EuroMag Opportunities",
        "base_url": "https://www.euromagopportunities.org",
        "mode": "sitemap_xml",
        "sitemap": "https://www.euromagopportunities.org/sitemap.xml",
        "section_paths": ["/scholarships", "/internships", "/exchange-programs"],
        "url_filter": ["/scholarships/", "/internships/", "/exchange-programs/"],
        "origin_type": "aggregator_portal",
        "is_aggregator_host": True,
        "enabled": True,
    }),
    "inspirehep": _with_provenance_defaults({
        "key": "inspirehep",
        "name": "INSPIRE-HEP Jobs",
        "origin_type": "direct_funding_agency",
        "mode": "inspirehep_json",
        "base_url": "https://inspirehep.net",
        "api_url": "https://inspirehep.net/api/jobs?status=open&size=25&sort=mostrecent&rank=PHD&rank=MASTER",
        "is_aggregator_host": False,
        "enabled": True,
    }),
    "cern_careers": _with_provenance_defaults({
        "key": "cern_careers",
        "name": "CERN Careers",
        "origin_type": "direct_funding_agency",
        "mode": "smartrecruiters_json",
        "base_url": "https://careers.cern",
        "api_url": "https://api.smartrecruiters.com/v1/companies/CERN/postings?limit=50",
        "is_aggregator_host": False,
        "enabled": True,
    }),
    "ictp": _with_provenance_defaults({
        "key": "ictp",
        "name": "ICTP Education & Opportunities",
        "origin_type": "direct_university",
        "mode": "direct_html_index",
        "base_url": "https://www.ictp.it",
        "index_urls": [
            "https://www.ictp.it/opportunity/ictp-postgraduate-diploma-programme",
            "https://www.ictp.it/home/education",
        ],
        "url_filter": ["/opportunity/", "/programme", "/diploma", "/phd", "/master"],
        "is_aggregator_host": False,
        "enabled": True,
    }),
    "daad": _with_provenance_defaults({
        "key": "daad",
        "name": "DAAD Scholarship Database",
        "origin_type": "direct_funding_agency",
        "mode": "direct_html_index",
        "base_url": "https://www2.daad.de",
        "index_urls": [
            "https://www2.daad.de/deutschland/stipendium/datenbank/en/21148-scholarship-database/",
        ],
        "url_filter": ["/stipendium/datenbank/en/"],
        "is_aggregator_host": False,
        "enabled": False,
        "notes": "Disabled: live HTTP 403 WAF on www2.daad.de scholarship database; requires API/browser feed",
    }),
    "euraxess": _with_provenance_defaults({
        "key": "euraxess",
        "name": "EURAXESS Physics & Research Jobs",
        "origin_type": "direct_funding_agency",
        "mode": "direct_html_index",
        "base_url": "https://euraxess.ec.europa.eu",
        "index_urls": [
            "https://euraxess.ec.europa.eu/jobs/search?f%5B0%5D=job_research_field%3A406",
        ],
        "url_filter": ["/jobs/"],
        "url_regex": r"/jobs/\d+",
        "exclude_url_patterns": ["/jobs/search", "?sort[", "sort[", "f[0]="],
        "is_aggregator_host": False,
        "enabled": True,
    }),
}


DEFAULT_SEED_LINKS = [
    "https://fullyscholarships.com/crossculture-program-2026-in-germany/",
    "https://globalgleaning.com/university-of-twente-scholarship-2027/",
    "https://brightscholarship.com/top-10-scholarships-in-france/",
    "https://scholarshipscorner.website/tsinghua-university-amgen-scholars-program/",
    "https://opportunitygenie.org/s/2fddba08-fd4f-487e-b91e-b2c06527843d",
    "https://www.premium-essay-writers.com/scholarships/oxford-ertegun-graduate-scholarship-2027-2028",
    "https://www.euromagopportunities.org/scholarships/oslomet-research-stays-abroad-scholarships-2027",
    "https://tinyurl.com/commonwealth-shared-awards",
]


def _normalize_host(url_or_host: str) -> str:
    text = (url_or_host or "").strip()
    if not text:
        return ""
    host = (urlparse(text).hostname or text).lower().strip(".")
    if host.startswith("www."):
        host = host[4:]
    return host


def _resolve_portals_path(path: str | None = None) -> str:
    return path or getattr(config, "PORTAL_SOURCES_FILE", os.path.join(config.DATA_DIR, "portal_sources.json"))


def load_portals(path: str | None = None, include_disabled: bool = True) -> dict[str, dict[str, Any]]:
    target = _resolve_portals_path(path)
    portals = deepcopy(DEFAULT_PORTALS)
    if target and os.path.exists(target):
        try:
            with open(target, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                raw_map = (
                    loaded.get("portals", loaded)
                    if "portals" in loaded and isinstance(loaded.get("portals"), dict)
                    else loaded
                )
                for key, cfg in raw_map.items():
                    if isinstance(cfg, dict) and cfg.get("base_url") and cfg.get("mode"):
                        merged = dict(portals.get(key, {}))
                        merged.update(cfg)
                        merged.setdefault("key", key)
                        merged.setdefault("name", key)
                        merged.setdefault("enabled", True)
                        inferred_origin = (
                            "aggregator_portal"
                            if merged.get("mode") in ("wp_rest", "sitemap_xml")
                            else "direct_funding_agency"
                        )
                        merged.setdefault("origin_type", inferred_origin)
                        merged.setdefault(
                            "is_aggregator_host",
                            merged.get("origin_type") == "aggregator_portal",
                        )
                        portals[key] = _with_provenance_defaults(merged)
        except Exception as exc:
            print(f"[!] Warning: failed to load portal registry {target}: {exc}")
    if not include_disabled:
        return {k: v for k, v in portals.items() if bool(v.get("enabled", True))}
    return portals


def load_enabled_portals(
    path: str | None = None,
    origin_types: Iterable[str] | str | None = None,
) -> dict[str, dict[str, Any]]:
    enabled = load_portals(path=path, include_disabled=False)
    if origin_types is None:
        return enabled
    allowed = {origin_types} if isinstance(origin_types, str) else set(origin_types)
    return {k: v for k, v in enabled.items() if v.get("origin_type") in allowed}


def save_portals(portals: dict[str, dict[str, Any]], path: str | None = None) -> str:
    target = _resolve_portals_path(path)
    parent_dir = os.path.dirname(os.path.abspath(target))
    os.makedirs(parent_dir, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=parent_dir,
            prefix=".portal_sources_",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = tmp.name
            json.dump(portals, tmp, indent=2, ensure_ascii=False)
            tmp.write("\n")
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
    return target


def load_all_sources(path: str | None = None) -> dict[str, dict[str, Any]]:
    combined = load_portals(path=path, include_disabled=True)
    for key, cfg in DIRECT_SCRAPER_SOURCES.items():
        if key not in combined:
            combined[key] = deepcopy(cfg)
    return combined


def load_seed_links(path: str | None = None) -> list[str]:
    target = path or getattr(config, "SEED_LINKS_FILE", os.path.join(config.DATA_DIR, "seed_links.txt"))
    urls: list[str] = []
    if target and os.path.exists(target):
        try:
            with open(target, "r", encoding="utf-8") as fh:
                for line in fh:
                    cleaned = line.strip()
                    if cleaned and cleaned.lower().startswith(("http://", "https://")) and cleaned not in urls:
                        urls.append(cleaned)
        except Exception as exc:
            print(f"[!] Warning: failed to read seed links {target}: {exc}")
    if urls:
        return urls
    return list(DEFAULT_SEED_LINKS)


def get_aggregator_hosts(path: str | None = None) -> tuple[str, ...]:
    portals = load_portals(path=path, include_disabled=True)
    hosts: list[str] = []
    seen: set[str] = set()

    def _add(raw_host: str) -> None:
        host = _normalize_host(raw_host)
        if host and host not in seen:
            seen.add(host)
            hosts.append(host)

    for cfg in portals.values():
        if cfg.get("is_aggregator_host") or cfg.get("origin_type") == "aggregator_portal":
            _add(str(cfg.get("base_url") or ""))

    _add("hussainsilat.com")
    for shortener in sorted(http_client.SHORTENER_DOMAINS):
        _add(shortener)

    return tuple(hosts)


_WHATSAPP_SUFFIX_RE = re.compile(r"\s*\(\s*whatsapp\s*\)\s*$", re.IGNORECASE)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _slugify(text: str) -> str:
    return _NON_ALNUM_RE.sub("_", text.lower()).strip("_")


def normalize_source_key(
    raw_source_name: str,
    portals: dict[str, dict[str, Any]] | None = None,
) -> str:
    cleaned = " ".join((raw_source_name or "").strip().split())
    if not cleaned:
        return "unknown"
    lowered = cleaned.lower()

    if lowered in LEGACY_AGGREGATOR_ALIASES:
        return LEGACY_AGGREGATOR_ALIASES[lowered]

    if _WHATSAPP_SUFFIX_RE.search(cleaned):
        channel = _WHATSAPP_SUFFIX_RE.sub("", cleaned).strip()
        slug = _slugify(channel) or "unknown"
        return f"legacy_whatsapp_{slug}"

    catalog = portals if portals is not None else load_portals()
    for key, cfg in catalog.items():
        if lowered == key.lower():
            return key
        name = (cfg.get("name") or "").strip().lower()
        if name and lowered == name:
            return key
        for alias in cfg.get("source_aliases") or ():
            if lowered == str(alias).strip().lower():
                return key

    for key, cfg in DIRECT_SCRAPER_SOURCES.items():
        if lowered == key.lower():
            return key
        name = (cfg.get("name") or "").strip().lower()
        if name and lowered == name:
            return key
        for alias in cfg.get("source_aliases") or ():
            if lowered == str(alias).strip().lower():
                return key

    if lowered.startswith(("http://", "https://")):
        host = _normalize_host(cleaned)
        if host:
            for source_map in (catalog, DIRECT_SCRAPER_SOURCES):
                for key, cfg in source_map.items():
                    cfg_host = _normalize_host(str(cfg.get("base_url") or ""))
                    if cfg_host and (host == cfg_host or host.endswith("." + cfg_host)):
                        return key
            return _slugify(host) or "unknown"

    return _slugify(cleaned) or "unknown"


def apply_pruning_policy(
    portals: dict[str, dict[str, Any]],
    provenance_rows: Iterable[dict[str, Any]] | dict[str, dict[str, Any]],
    *,
    max_overlap: float = 0.70,
    max_unique_qualified: int = 0,
    min_items: int = 5,
    apply: bool = False,
    path: str | None = None,
) -> dict[str, Any]:
    if isinstance(provenance_rows, dict):
        items_iter = [
            {"source_key": key, **metrics}
            for key, metrics in provenance_rows.items()
            if isinstance(metrics, dict)
        ]
    else:
        items_iter = list(provenance_rows)

    evaluated: list[str] = []
    candidates: list[str] = []
    disabled: list[str] = []

    for row in items_iter:
        if not isinstance(row, dict):
            continue
        raw_key = row.get("source_key") or row.get("key") or row.get("source") or ""
        source_key = raw_key if raw_key in portals else normalize_source_key(str(raw_key), portals=portals)
        if source_key not in portals:
            continue

        cfg = portals[source_key]
        overlap_raw = row.get("overlap_rate")
        overlap_rate = float(overlap_raw) if overlap_raw is not None else None
        unique_raw = row.get("unique_qualified_yield")
        if unique_raw is None:
            unique_raw = row.get("unique_qualified")
        unique_qualified_yield = int(unique_raw) if unique_raw is not None else None
        lag_raw = row.get("median_lag_days")
        median_lag_days = float(lag_raw) if lag_raw is not None else None
        duplicate_of = row.get("duplicate_of")
        total_items = int(row.get("total_items") or row.get("items") or 0)

        cfg["overlap_rate"] = overlap_rate
        cfg["duplicate_of"] = duplicate_of
        cfg["unique_qualified_yield"] = unique_qualified_yield
        cfg["median_lag_days"] = median_lag_days
        evaluated.append(source_key)

        if (
            str(cfg.get("origin_type") or "") == "aggregator_portal"
            and overlap_rate is not None
            and unique_qualified_yield is not None
            and total_items >= min_items
            and overlap_rate >= max_overlap
            and unique_qualified_yield <= max_unique_qualified
        ):
            candidates.append(source_key)
            if apply:
                cfg["enabled"] = False
                disabled.append(source_key)

    saved_path: str | None = None
    if apply:
        saved_path = save_portals(portals, path=path)

    return {
        "portals": portals,
        "evaluated": evaluated,
        "candidates": candidates,
        "disabled": disabled,
        "applied": bool(apply),
        "saved_path": saved_path,
    }
