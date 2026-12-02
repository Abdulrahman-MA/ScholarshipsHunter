"""Source registry, provenance tracking, and historical backfill package."""

from .registry import (
    DEFAULT_PORTALS,
    DEFAULT_SEED_LINKS,
    DIRECT_SCRAPER_SOURCES,
    LEGACY_AGGREGATOR_ALIASES,
    apply_pruning_policy,
    get_aggregator_hosts,
    load_all_sources,
    load_enabled_portals,
    load_portals,
    load_seed_links,
    normalize_source_key,
    save_portals,
)

__all__ = [
    "DEFAULT_PORTALS",
    "DEFAULT_SEED_LINKS",
    "DIRECT_SCRAPER_SOURCES",
    "LEGACY_AGGREGATOR_ALIASES",
    "apply_pruning_policy",
    "get_aggregator_hosts",
    "load_all_sources",
    "load_enabled_portals",
    "load_portals",
    "load_seed_links",
    "normalize_source_key",
    "save_portals",
]
