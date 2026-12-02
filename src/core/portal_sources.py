"""Backward-compatible facade re-exporting portal registry helpers."""

import os
import sys

if __package__ and __package__.startswith("src."):
    from src.sources.registry import (
        DEFAULT_PORTALS,
        DEFAULT_SEED_LINKS,
        get_aggregator_hosts,
        load_all_sources,
        load_enabled_portals,
        load_portals,
        load_seed_links,
        save_portals,
    )
else:
    try:
        from sources.registry import (
            DEFAULT_PORTALS,
            DEFAULT_SEED_LINKS,
            get_aggregator_hosts,
            load_all_sources,
            load_enabled_portals,
            load_portals,
            load_seed_links,
            save_portals,
        )
    except ImportError:
        _SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if _SRC_DIR not in sys.path:
            sys.path.insert(0, _SRC_DIR)
        from sources.registry import (
            DEFAULT_PORTALS,
            DEFAULT_SEED_LINKS,
            get_aggregator_hosts,
            load_all_sources,
            load_enabled_portals,
            load_portals,
            load_seed_links,
            save_portals,
        )

__all__ = [
    "DEFAULT_PORTALS",
    "DEFAULT_SEED_LINKS",
    "get_aggregator_hosts",
    "load_all_sources",
    "load_enabled_portals",
    "load_portals",
    "load_seed_links",
    "save_portals",
]
