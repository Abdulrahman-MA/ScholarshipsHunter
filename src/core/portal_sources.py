import json
import os
from copy import deepcopy
from . import config

DEFAULT_PORTALS = {
    "fullyscholarships": {
        "key": "fullyscholarships",
        "name": "Fully Scholarships",
        "base_url": "https://fullyscholarships.com",
        "mode": "wp_rest",
        "categories": "133,4002,4003,138,141,4081,137",
        "exclude_categories": "",
        "rss": "https://fullyscholarships.com/feed/",
        "enabled": True,
    },
    "globalgleaning": {
        "key": "globalgleaning",
        "name": "Global Gleaning",
        "base_url": "https://globalgleaning.com",
        "mode": "wp_rest",
        "categories": "41,42,24",
        "exclude_categories": "44,43,45",
        "rss": "https://globalgleaning.com/feed/",
        "enabled": True,
    },
    "brightscholarship": {
        "key": "brightscholarship",
        "name": "Bright Scholarship",
        "base_url": "https://brightscholarship.com",
        "mode": "wp_rest",
        "categories": "15,929,16,13,8,18",
        "exclude_categories": "",
        "rss": "https://brightscholarship.com/feed/",
        "enabled": True,
    },
    "scholarshipscorner": {
        "key": "scholarshipscorner",
        "name": "Scholarships Corner",
        "base_url": "https://scholarshipscorner.website",
        "mode": "wp_rest",
        "categories": "27,28,2,84,2027,87",
        "exclude_categories": "",
        "rss": "https://scholarshipscorner.website/feed/",
        "enabled": True,
    },
    "opportunitiescorners": {
        "key": "opportunitiescorners",
        "name": "Opportunities Corners",
        "base_url": "https://opportunitiescorners.com",
        "mode": "wp_rest",
        "categories": "",
        "exclude_categories": "",
        "rss": "https://opportunitiescorners.com/feed/",
        "enabled": True,
    },
    "premium_essay_writers": {
        "key": "premium_essay_writers",
        "name": "Premium Essay Writers",
        "base_url": "https://www.premium-essay-writers.com",
        "mode": "sitemap_xml",
        "sitemap": "https://www.premium-essay-writers.com/sitemap.xml",
        "section_paths": ["/scholarships", "/scholarship-updates", "/internships"],
        "url_filter": ["/scholarships/", "/scholarship-updates/", "/internships/"],
        "enabled": True,
    },
    "euromag": {
        "key": "euromag",
        "name": "EuroMag Opportunities",
        "base_url": "https://www.euromagopportunities.org",
        "mode": "sitemap_xml",
        "sitemap": "https://www.euromagopportunities.org/sitemap.xml",
        "section_paths": ["/scholarships", "/internships", "/exchange-programs"],
        "url_filter": ["/scholarships/", "/internships/", "/exchange-programs/"],
        "enabled": True,
    },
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


def load_portals(path: str | None = None) -> dict[str, dict]:
    target = path or getattr(config, "PORTAL_SOURCES_FILE", os.path.join(config.DATA_DIR, "portal_sources.json"))
    portals = deepcopy(DEFAULT_PORTALS)
    if target and os.path.exists(target):
        try:
            with open(target, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                raw_map = loaded.get("portals", loaded) if "portals" in loaded and isinstance(loaded.get("portals"), dict) else loaded
                for key, cfg in raw_map.items():
                    if isinstance(cfg, dict) and cfg.get("base_url") and cfg.get("mode"):
                        merged = dict(portals.get(key, {}))
                        merged.update(cfg)
                        merged.setdefault("key", key)
                        merged.setdefault("name", key)
                        merged.setdefault("enabled", True)
                        portals[key] = merged
        except Exception as exc:
            print(f"[!] Warning: failed to load portal registry {target}: {exc}")
    return portals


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
