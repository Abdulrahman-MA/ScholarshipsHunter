"""Stage 4: Canonical persistence, link enrichment, and queue/hash acknowledgment."""

from __future__ import annotations

import time
from typing import Any, Callable
from urllib.parse import urlparse

from src import telemetry
from src.core import config, exporter, http_client, portal_sources, queue_store


def is_aggregator_url(url: str, hosts_fn: Callable[[], Any] | None = None) -> bool:
    """Return True if URL belongs to a known scholarship aggregator host."""
    if not url or not url.startswith(("http://", "https://")):
        return False
    host = (urlparse(url).hostname or "").lower()
    if not host:
        return False
    hosts = (hosts_fn or portal_sources.get_aggregator_hosts)()
    return any(host == agg or host.endswith("." + agg) for agg in hosts)


def enrich_application_link(
    opp: Any,
    msg: dict[str, Any],
    is_agg_fn: Callable[[str], bool] | None = None,
) -> None:
    """Prefer official program URLs over aggregator or missing application links."""
    check_agg = is_agg_fn or is_aggregator_url
    current = (getattr(opp, "application_link", "") or "").strip()
    official = (msg.get("official_link") or "").strip()
    source_link = (msg.get("link") or "").strip()

    if official.startswith(("http://", "https://")):
        if current in ("", "Unspecified", "N/A") or check_agg(current):
            opp.application_link = official
            return
        if source_link.startswith(("http://", "https://")) and (
            http_client.canonicalize_url(current) == http_client.canonicalize_url(source_link)
        ):
            opp.application_link = official
            return

    if current in ("", "Unspecified", "N/A") and source_link.startswith(("http://", "https://")):
        opp.application_link = source_link


def collect_msg_keys(msg: dict[str, Any]) -> list[str]:
    """Collect non-empty deduplication and backlog keys from a queued message."""
    keys: list[str] = []
    for candidate in (
        msg.get("text", ""),
        msg.get("link", ""),
        *(msg.get("extra_hashes") or []),
    ):
        if isinstance(candidate, str) and candidate.strip():
            keys.append(candidate.strip())
    return keys


def flush_evaluated_batch(
    evaluated_opps: list[dict[str, Any]],
    excel_path: str | None = None,
    cfg: Any = None,
    exp_mod: Any = None,
    qs_mod: Any = None,
    recorder: telemetry.RunRecorder | None = None,
) -> bool:
    """Persist evaluated opportunities via exporter, ack queue/processed hashes, and record telemetry."""
    if not evaluated_opps:
        return True

    active_cfg = cfg or config
    active_exp = exp_mod or exporter
    active_qs = qs_mod or queue_store
    target_excel = excel_path or active_cfg.OUTPUT_EXCEL_FILE
    batch_count = len(evaluated_opps)

    t0 = time.perf_counter()
    saved = bool(active_exp.export_to_excel(evaluated_opps, target_excel))
    duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    if not saved:
        print("\n[!] Failed to export batch to Excel. Evaluated items remain safely in backlog.")
        telemetry.record_stage(
            "persist",
            duration_ms=duration_ms,
            status="error",
            items_in=batch_count,
            items_out=0,
            error="export_to_excel returned False",
            recorder=recorder,
        )
        return False

    processed_keys: list[str] = []
    backlog_keys: list[str] = []
    for item in evaluated_opps:
        raw_msg = item["msg"]
        saved_opp = item["opp"]
        for candidate in (
            raw_msg.get("text", ""),
            raw_msg.get("link", ""),
            raw_msg.get("official_link", ""),
            getattr(saved_opp, "application_link", ""),
            *(raw_msg.get("extra_hashes") or []),
        ):
            if (
                isinstance(candidate, str)
                and candidate.strip()
                and candidate.strip() not in ("Unspecified", "N/A")
            ):
                processed_keys.append(candidate.strip())
        backlog_keys.extend(collect_msg_keys(raw_msg))

    if processed_keys:
        active_qs.mark_processed(processed_keys)
    if backlog_keys:
        active_qs.remove_from_backlog(backlog_keys)

    evaluated_opps.clear()

    telemetry.record_stage(
        "persist",
        duration_ms=duration_ms,
        status="ok",
        items_in=batch_count,
        items_out=batch_count,
        recorder=recorder,
    )
    return True
