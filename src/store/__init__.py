"""Canonical SQLite WAL store, migrations, identity, and leased ingest queue."""

from __future__ import annotations

import importlib
from typing import Any

from src.store.identity import (
    candidate_hashes,
    canonical_key_for_row,
    collect_opportunity_keys,
    get_hash,
    raw_md5,
    url_hash,
)
from src.store.migrate import (
    MIGRATIONS,
    apply_migrations,
    current_version,
    resolve_db_path,
)
from src.store.queue import (
    ack_items,
    claim_batch,
    enqueue_items,
    fail_item,
    heartbeat_lease,
    list_pending,
    migrate_json_backlog,
    queue_stats,
)
from src.store.writer import (
    clean_store,
    record_raw_document,
    record_source_observations,
    sync_sources,
    update_opportunity_status,
    upsert_application,
    upsert_opportunities,
    upsert_profile,
)

__all__ = [
    "MIGRATIONS",
    "ack_items",
    "apply_migrations",
    "candidate_hashes",
    "canonical_key_for_row",
    "claim_batch",
    "clean_store",
    "collect_opportunity_keys",
    "current_version",
    "enqueue_items",
    "export_projection",
    "fail_item",
    "get_hash",
    "heartbeat_lease",
    "import_workbook",
    "list_pending",
    "migrate_json_backlog",
    "queue_stats",
    "raw_md5",
    "record_raw_document",
    "record_source_observations",
    "resolve_db_path",
    "sync_sources",
    "update_opportunity_status",
    "upsert_application",
    "upsert_opportunities",
    "upsert_profile",
    "url_hash",
]

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "export_projection": ("src.store.export_excel", "export_projection"),
    "import_workbook": ("src.store.import_excel", "import_workbook"),
}


def __getattr__(name: str) -> Any:
    if name in _LAZY_EXPORTS:
        module_name, attr_name = _LAZY_EXPORTS[name]
        module = importlib.import_module(module_name)
        value = getattr(module, attr_name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
