"""Source provenance, cross-source overlap, and pruning recommendation metrics."""

from __future__ import annotations

import datetime as dt
import os
import re
import sqlite3
import statistics
import sys
import tempfile
from typing import Any
from urllib.parse import urlparse

if __package__ and __package__.startswith("src."):
    from src.core import http_client
    from src.sources import registry
    from src.store import identity, migrate
else:
    try:
        from core import http_client
        from sources import registry
        from store import identity, migrate
    except ImportError:
        _SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if _SRC_DIR not in sys.path:
            sys.path.insert(0, _SRC_DIR)
        from core import http_client
        from sources import registry
        from store import identity, migrate


DONE_STATUSES = frozenset({"done", "applied", "completed", "submitted"})
PRUNE_MIN_ITEMS = 5
PRUNE_MAX_OVERLAP = 0.70
PRUNE_MAX_UNIQUE_QUALIFIED = 0
_TITLE_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {str(r[1]) for r in rows}


def _open_readonly_connection(db_path: str) -> sqlite3.Connection | None:
    if not db_path:
        return None
    if db_path != ":memory:" and not os.path.exists(db_path):
        return None
    if db_path == ":memory:":
        conn = sqlite3.connect(":memory:", timeout=30.0)
    else:
        abs_path = os.path.abspath(db_path)
        try:
            conn = sqlite3.connect(f"file:{abs_path}?mode=ro", uri=True, timeout=30.0)
        except sqlite3.Error:
            conn = sqlite3.connect(abs_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only=ON;")
    except sqlite3.Error:
        pass
    return conn


def _normalize_host(url_or_host: str) -> str:
    text = (url_or_host or "").strip()
    if not text:
        return ""
    parsed = urlparse(text if "://" in text else f"https://{text}")
    host = (parsed.hostname or "").lower().strip(".")
    if host.startswith("www."):
        host = host[4:]
    return host


def _normalize_title_slug(title: str) -> str:
    return _TITLE_SLUG_RE.sub(" ", (title or "").lower()).strip()


def _canonical_url_variants(url: str) -> list[str]:
    raw = (url or "").strip()
    if not raw or not raw.lower().startswith(("http://", "https://")):
        return []
    canon = http_client.canonicalize_url(raw)
    if not canon:
        return []
    variants = [canon]
    try:
        parsed = urlparse(canon)
        host = (parsed.hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        if host:
            path = parsed.path or "/"
            query = f"?{parsed.query}" if parsed.query else ""
            variants.append(f"host://{host}{path}{query}")
    except ValueError:
        pass
    return variants


def _parse_timestamp(raw: Any) -> dt.datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            parsed = dt.datetime.strptime(text[:19], fmt)
            return parsed.replace(tzinfo=dt.timezone.utc)
        except ValueError:
            continue
    return None


def _parse_score(val: Any) -> int | None:
    if val is None or val == "":
        return None
    try:
        return max(0, min(100, int(round(float(str(val).rstrip("%").strip())))))
    except (TypeError, ValueError):
        return None


def _is_direct_source(origin_type: str, source_kind: str) -> bool:
    return origin_type.startswith("direct") or source_kind == "direct_scraper"


def _source_metadata(
    source_key: str,
    all_sources: dict[str, dict[str, Any]],
    observed_raw_names: dict[str, dict[str, int]],
) -> dict[str, Any]:
    cfg = all_sources.get(source_key)
    if cfg:
        origin_type = str(cfg.get("origin_type") or "aggregator_portal")
        if source_key in registry.DIRECT_SCRAPER_SOURCES or cfg.get("mode") == "standalone_scraper":
            source_kind = "direct_scraper"
        elif origin_type.startswith("direct"):
            source_kind = "direct_source"
        else:
            source_kind = origin_type
        return {
            "source_key": source_key,
            "display_name": str(cfg.get("name") or source_key),
            "origin_type": origin_type,
            "source_kind": source_kind,
            "enabled": bool(cfg.get("enabled", True)),
            "base_url": str(cfg.get("base_url") or ""),
            "configured_duplicate_of": str(cfg.get("duplicate_of") or ""),
        }

    raw_counts = observed_raw_names.get(source_key) or {}
    if raw_counts:
        display_name = sorted(raw_counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
    else:
        display_name = source_key.replace("_", " ").strip() or source_key

    if source_key.startswith("legacy_whatsapp_"):
        return {
            "source_key": source_key,
            "display_name": display_name,
            "origin_type": "legacy_whatsapp",
            "source_kind": "legacy_whatsapp",
            "enabled": False,
            "base_url": "",
            "configured_duplicate_of": "",
        }

    return {
        "source_key": source_key,
        "display_name": display_name,
        "origin_type": "observed_unknown",
        "source_kind": "observed_unknown",
        "enabled": False,
        "base_url": "",
        "configured_duplicate_of": "",
    }


def _source_tier(meta: dict[str, Any]) -> int:
    if _is_direct_source(meta["origin_type"], meta["source_kind"]):
        return 0
    if meta["origin_type"] == "aggregator_portal" and meta["enabled"]:
        return 1
    if meta["origin_type"] == "aggregator_portal":
        return 2
    return 3


def _is_upstream_target(
    source_key: str,
    source_meta: dict[str, Any],
    source_count: int,
    source_seen: dt.datetime | None,
    target_key: str,
    target_meta: dict[str, Any],
    target_count: int,
    target_seen: dt.datetime | None,
) -> bool:
    if target_key == source_key:
        return False
    s_tier = _source_tier(source_meta)
    t_tier = _source_tier(target_meta)
    if t_tier < s_tier:
        return True
    if t_tier > s_tier:
        return False

    if target_seen is not None and source_seen is not None and target_seen != source_seen:
        return target_seen < source_seen
    if target_seen is not None and source_seen is None:
        return True
    if target_seen is None and source_seen is not None:
        return False
    if target_count != source_count:
        return target_count > source_count
    return target_key < source_key


def _pick_earliest_dt(*values: Any) -> dt.datetime | None:
    parsed = [d for d in (_parse_timestamp(v) for v in values) if d is not None]
    return min(parsed) if parsed else None


def measure_source_provenance(
    db_path: str | None = None,
    json_path: str | None = None,
    seed_path: str | None = None,
) -> dict[str, Any]:
    """Compute per-source yield, cross-source overlap, and pruning recommendations."""
    resolved_db = migrate.resolve_db_path(db_path)
    all_sources = registry.load_all_sources(path=json_path)
    seed_links = registry.load_seed_links(path=seed_path)

    seed_hosts: dict[str, int] = {}
    for link in seed_links:
        host = _normalize_host(link)
        if host:
            seed_hosts[host] = seed_hosts.get(host, 0) + 1

    seed_counts_by_source: dict[str, int] = {}
    for skey, cfg in all_sources.items():
        base_host = _normalize_host(str(cfg.get("base_url") or ""))
        if not base_host:
            seed_counts_by_source[skey] = 0
            continue
        count = sum(
            cnt
            for host, cnt in seed_hosts.items()
            if host == base_host or host.endswith("." + base_host)
        )
        seed_counts_by_source[skey] = count

    observed_raw_names: dict[str, dict[str, int]] = {}
    source_items: dict[str, dict[str, dict[str, Any]]] = {}
    opp_by_ckey: dict[str, dict[str, Any]] = {}
    total_opportunities = 0
    total_observations = 0

    def _record_raw_name(skey: str, raw_name: str) -> None:
        cleaned = " ".join((raw_name or "").strip().split())
        if not cleaned:
            return
        bucket = observed_raw_names.setdefault(skey, {})
        bucket[cleaned] = bucket.get(cleaned, 0) + 1

    def _add_or_enrich_item(
        skey: str,
        ckey: str,
        *,
        title: str,
        urls: list[str],
        match_score: int | None,
        status: str,
        archived: bool,
        seen_at: dt.datetime | None,
    ) -> None:
        bucket = source_items.setdefault(skey, {})
        existing = bucket.get(ckey)
        if existing is None:
            bucket[ckey] = {
                "canonical_key": ckey,
                "title": title,
                "urls": list(dict.fromkeys(u for u in urls if u)),
                "match_score": match_score,
                "status": status,
                "archived": archived,
                "seen_at": seen_at,
            }
            return

        if not existing["title"] and title:
            existing["title"] = title
        for u in urls:
            if u and u not in existing["urls"]:
                existing["urls"].append(u)
        if existing["match_score"] is None and match_score is not None:
            existing["match_score"] = match_score
        if not existing["status"] and status:
            existing["status"] = status
        existing["archived"] = existing["archived"] or archived
        if seen_at is not None and (existing["seen_at"] is None or seen_at < existing["seen_at"]):
            existing["seen_at"] = seen_at

    conn = _open_readonly_connection(resolved_db)
    if conn is not None:
        try:
            if _table_exists(conn, "opportunities"):
                opp_cols = _table_columns(conn, "opportunities")
                select_fields = [
                    "canonical_key" if "canonical_key" in opp_cols else "'' AS canonical_key",
                    "title" if "title" in opp_cols else "'' AS title",
                    "link" if "link" in opp_cols else "'' AS link",
                    "canonical_url" if "canonical_url" in opp_cols else "'' AS canonical_url",
                    "institution" if "institution" in opp_cols else "'' AS institution",
                    "web_source" if "web_source" in opp_cols else "'' AS web_source",
                    "match_score" if "match_score" in opp_cols else "NULL AS match_score",
                    "status" if "status" in opp_cols else "'Active' AS status",
                    "archived" if "archived" in opp_cols else "0 AS archived",
                    "first_seen_at" if "first_seen_at" in opp_cols else "'' AS first_seen_at",
                    "created_at" if "created_at" in opp_cols else "'' AS created_at",
                    "scraped_date" if "scraped_date" in opp_cols else "'' AS scraped_date",
                    "updated_at" if "updated_at" in opp_cols else "'' AS updated_at",
                ]
                rows = conn.execute(
                    f"SELECT {', '.join(select_fields)} FROM opportunities"
                ).fetchall()
                total_opportunities = len(rows)
                for row in rows:
                    r = dict(row)
                    raw_source = str(r.get("web_source") or "").strip()
                    skey = registry.normalize_source_key(raw_source, portals=all_sources)
                    _record_raw_name(skey, raw_source)

                    title = str(r.get("title") or "").strip()
                    link = str(r.get("link") or "").strip()
                    canon_url = str(r.get("canonical_url") or "").strip()
                    inst = str(r.get("institution") or "").strip()
                    ckey = str(r.get("canonical_key") or "").strip() or identity.canonical_key_for_row(
                        link or canon_url, title, inst
                    )
                    seen_at = _pick_earliest_dt(
                        r.get("first_seen_at"),
                        r.get("created_at"),
                        r.get("scraped_date"),
                        r.get("updated_at"),
                    )
                    score = _parse_score(r.get("match_score"))
                    status = str(r.get("status") or "Active").strip()
                    archived = bool(r.get("archived"))

                    urls: list[str] = []
                    for candidate in (canon_url, link):
                        urls.extend(_canonical_url_variants(candidate))

                    item_payload = {
                        "canonical_key": ckey,
                        "title": title,
                        "urls": urls,
                        "match_score": score,
                        "status": status,
                        "archived": archived,
                        "seen_at": seen_at,
                    }
                    opp_by_ckey[ckey] = item_payload
                    _add_or_enrich_item(
                        skey,
                        ckey,
                        title=title,
                        urls=urls,
                        match_score=score,
                        status=status,
                        archived=archived,
                        seen_at=seen_at,
                    )

            if _table_exists(conn, "source_observations"):
                obs_cols = _table_columns(conn, "source_observations")
                obs_fields = [
                    "canonical_key" if "canonical_key" in obs_cols else "'' AS canonical_key",
                    "source_key" if "source_key" in obs_cols else "'' AS source_key",
                    "source_name" if "source_name" in obs_cols else "'' AS source_name",
                    "source_url" if "source_url" in obs_cols else "'' AS source_url",
                    "official_url" if "official_url" in obs_cols else "'' AS official_url",
                    "published_at" if "published_at" in obs_cols else "'' AS published_at",
                    "observed_at" if "observed_at" in obs_cols else "'' AS observed_at",
                ]
                obs_rows = conn.execute(
                    f"SELECT {', '.join(obs_fields)} FROM source_observations"
                ).fetchall()
                total_observations = len(obs_rows)
                for obs in obs_rows:
                    o = dict(obs)
                    raw_obs_source = str(
                        o.get("source_key") or o.get("source_name") or o.get("source_url") or ""
                    ).strip()
                    skey = registry.normalize_source_key(raw_obs_source, portals=all_sources)
                    _record_raw_name(skey, str(o.get("source_name") or o.get("source_key") or ""))

                    ckey = str(o.get("canonical_key") or "").strip()
                    if not ckey:
                        ckey = identity.canonical_key_for_row(
                            str(o.get("official_url") or o.get("source_url") or ""),
                            "",
                            "",
                        )
                    base_opp = opp_by_ckey.get(ckey) or {}
                    obs_urls: list[str] = list(base_opp.get("urls") or [])
                    for candidate in (o.get("source_url"), o.get("official_url")):
                        obs_urls.extend(_canonical_url_variants(str(candidate or "")))
                    obs_seen = _pick_earliest_dt(
                        o.get("published_at"),
                        o.get("observed_at"),
                        base_opp.get("seen_at"),
                    )
                    _add_or_enrich_item(
                        skey,
                        ckey,
                        title=str(base_opp.get("title") or ""),
                        urls=obs_urls,
                        match_score=base_opp.get("match_score"),
                        status=str(base_opp.get("status") or ""),
                        archived=bool(base_opp.get("archived", False)),
                        seen_at=obs_seen,
                    )
        finally:
            conn.close()

    all_keys = sorted(set(all_sources.keys()) | set(source_items.keys()))
    meta_by_key = {
        skey: _source_metadata(skey, all_sources, observed_raw_names) for skey in all_keys
    }
    counts_by_key = {skey: len(source_items.get(skey, {})) for skey in all_keys}

    direct_ckeys: set[str] = set()
    for skey in all_keys:
        meta = meta_by_key[skey]
        if _is_direct_source(meta["origin_type"], meta["source_kind"]):
            direct_ckeys.update(source_items.get(skey, {}).keys())

    # Inverted indexes for fast cross-source matching: (source_key, canonical_key, seen_at)
    by_ckey: dict[str, list[tuple[str, str, dt.datetime | None]]] = {}
    by_url: dict[str, list[tuple[str, str, dt.datetime | None]]] = {}
    by_title_exact: dict[str, list[tuple[str, str, dt.datetime | None]]] = {}
    by_title_slug: dict[str, list[tuple[str, str, dt.datetime | None]]] = {}

    for skey in all_keys:
        for ckey, item in source_items.get(skey, {}).items():
            ref = (skey, ckey, item.get("seen_at"))
            if ckey:
                by_ckey.setdefault(ckey, []).append(ref)
            for u in item.get("urls") or ():
                by_url.setdefault(u, []).append(ref)
            title_low = (item.get("title") or "").strip().lower()
            if title_low:
                by_title_exact.setdefault(title_low, []).append(ref)
            slug = _normalize_title_slug(item.get("title") or "")
            if len(slug) >= 12:
                by_title_slug.setdefault(slug, []).append(ref)

    report_rows: list[dict[str, Any]] = []
    for skey in all_keys:
        meta = meta_by_key[skey]
        items = list(source_items.get(skey, {}).values())
        total_items = len(items)
        active_count = sum(1 for it in items if not it["archived"])
        archived_count = sum(1 for it in items if it["archived"])
        scores = [it["match_score"] for it in items if it["match_score"] is not None]
        qualified_count = sum(1 for s in scores if s >= 70)
        done_applied_count = sum(
            1 for it in items if (it.get("status") or "").strip().lower() in DONE_STATUSES
        )
        avg_score = round(sum(scores) / len(scores), 2) if scores else None

        is_direct = _is_direct_source(meta["origin_type"], meta["source_kind"])
        direct_overlap_count = 0
        overlap_count = 0
        unique_qualified_yield = 0
        target_hit_counts: dict[str, int] = {}
        lag_samples: list[float] = []

        for it in items:
            ckey = it["canonical_key"]
            title_low = (it.get("title") or "").strip().lower()
            slug = _normalize_title_slug(it.get("title") or "")

            candidate_refs: list[tuple[str, str, dt.datetime | None]] = []
            candidate_refs.extend(by_ckey.get(ckey, ()))
            for u in it.get("urls") or ():
                candidate_refs.extend(by_url.get(u, ()))
            if title_low:
                candidate_refs.extend(by_title_exact.get(title_low, ()))
            if len(slug) >= 12:
                candidate_refs.extend(by_title_slug.get(slug, ()))

            direct_targets: dict[str, dt.datetime | None] = {}
            upstream_targets: dict[str, dt.datetime | None] = {}

            for target_key, _target_ckey, target_seen in candidate_refs:
                if target_key == skey:
                    continue
                target_meta = meta_by_key[target_key]
                target_is_direct = _is_direct_source(
                    target_meta["origin_type"], target_meta["source_kind"]
                )
                upstream = _is_upstream_target(
                    skey,
                    meta,
                    total_items,
                    it.get("seen_at"),
                    target_key,
                    target_meta,
                    counts_by_key.get(target_key, 0),
                    target_seen,
                )
                if target_is_direct and (not is_direct or upstream):
                    prev_dt = direct_targets.get(target_key)
                    if target_key not in direct_targets or (
                        target_seen is not None and (prev_dt is None or target_seen < prev_dt)
                    ):
                        direct_targets[target_key] = target_seen
                if upstream:
                    prev_dt = upstream_targets.get(target_key)
                    if target_key not in upstream_targets or (
                        target_seen is not None and (prev_dt is None or target_seen < prev_dt)
                    ):
                        upstream_targets[target_key] = target_seen

            if direct_targets:
                direct_overlap_count += 1

            matched_targets = direct_targets if direct_targets else upstream_targets
            if matched_targets:
                overlap_count += 1
                for tkey in matched_targets:
                    target_hit_counts[tkey] = target_hit_counts.get(tkey, 0) + 1
                if it.get("seen_at") is not None:
                    dated_targets = [
                        (dt_val, tkey)
                        for tkey, dt_val in matched_targets.items()
                        if dt_val is not None
                    ]
                    if dated_targets:
                        dated_targets.sort(key=lambda pair: (pair[0], pair[1]))
                        earliest_target_dt = dated_targets[0][0]
                        lag_samples.append(
                            (it["seen_at"] - earliest_target_dt).total_seconds() / 86400.0
                        )

            is_qualified = it["match_score"] is not None and it["match_score"] >= 70
            if is_qualified:
                if is_direct:
                    if not upstream_targets:
                        unique_qualified_yield += 1
                elif not direct_targets and not upstream_targets:
                    unique_qualified_yield += 1

        overlap_rate = round(overlap_count / total_items, 4) if total_items > 0 else 0.0
        if target_hit_counts:
            duplicate_of = sorted(
                target_hit_counts.items(),
                key=lambda kv: (
                    -kv[1],
                    0 if _is_direct_source(meta_by_key[kv[0]]["origin_type"], meta_by_key[kv[0]]["source_kind"]) else 1,
                    kv[0],
                ),
            )[0][0]
        else:
            duplicate_of = meta["configured_duplicate_of"] or ""

        median_lag_days = round(statistics.median(lag_samples), 2) if lag_samples else None

        if not meta["enabled"]:
            recommendation = "disabled"
            recommendation_reason = "Source is disabled in registry or retired legacy channel."
        elif total_items == 0:
            recommendation = "unobserved"
            recommendation_reason = "No opportunities or observations recorded in database yet."
        elif is_direct:
            recommendation = "keep_direct"
            recommendation_reason = (
                f"Direct source ({meta['origin_type']}) with {total_items} items and "
                f"{unique_qualified_yield} unique qualified."
            )
        elif (
            meta["origin_type"] == "aggregator_portal"
            and total_items >= PRUNE_MIN_ITEMS
            and overlap_rate >= PRUNE_MAX_OVERLAP
            and unique_qualified_yield <= PRUNE_MAX_UNIQUE_QUALIFIED
        ):
            recommendation = "candidate_disable"
            recommendation_reason = (
                f"Meets pruning threshold (items={total_items} >= {PRUNE_MIN_ITEMS}, "
                f"overlap={overlap_rate:.1%} >= {PRUNE_MAX_OVERLAP:.0%}, "
                f"unique_qualified={unique_qualified_yield} <= {PRUNE_MAX_UNIQUE_QUALIFIED}; "
                f"duplicate_of={duplicate_of or 'upstream'})."
            )
        else:
            recommendation = "keep_portal"
            recommendation_reason = (
                f"Below pruning threshold (items={total_items}, overlap={overlap_rate:.1%}, "
                f"unique_qualified={unique_qualified_yield})."
            )

        report_rows.append(
            {
                "source_key": skey,
                "display_name": meta["display_name"],
                "origin_type": meta["origin_type"],
                "source_kind": meta["source_kind"],
                "enabled": meta["enabled"],
                "seed_count": seed_counts_by_source.get(skey, 0),
                "total_items": total_items,
                "total_count": total_items,
                "active_count": active_count,
                "archived_count": archived_count,
                "qualified_count": qualified_count,
                "done_applied_count": done_applied_count,
                "avg_score": avg_score,
                "direct_overlap_count": direct_overlap_count,
                "overlap_count": overlap_count,
                "overlap_rate": overlap_rate,
                "unique_qualified_yield": unique_qualified_yield,
                "duplicate_of": duplicate_of,
                "median_lag_days": median_lag_days,
                "recommendation": recommendation,
                "recommendation_reason": recommendation_reason,
            }
        )

    report_rows.sort(
        key=lambda r: (
            -r["total_items"],
            -r["qualified_count"],
            0 if r["enabled"] else 1,
            r["source_key"],
        )
    )

    sorted_seed_hosts = dict(
        sorted(seed_hosts.items(), key=lambda kv: (-kv[1], kv[0]))
    )
    rec_counts: dict[str, int] = {}
    for row in report_rows:
        rec = row["recommendation"]
        rec_counts[rec] = rec_counts.get(rec, 0) + 1

    summary = {
        "total_sources": len(report_rows),
        "observed_sources": sum(1 for r in report_rows if r["total_items"] > 0),
        "unobserved_sources": sum(1 for r in report_rows if r["total_items"] == 0),
        "direct_sources": sum(
            1 for r in report_rows if _is_direct_source(r["origin_type"], r["source_kind"])
        ),
        "aggregator_portals": sum(
            1 for r in report_rows if r["origin_type"] == "aggregator_portal"
        ),
        "legacy_sources": sum(
            1 for r in report_rows if r["origin_type"] == "legacy_whatsapp"
        ),
        "candidate_disable_keys": [
            r["source_key"] for r in report_rows if r["recommendation"] == "candidate_disable"
        ],
        "recommendation_counts": rec_counts,
    }

    return {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "db_path": os.path.abspath(resolved_db) if resolved_db != ":memory:" else ":memory:",
        "total_opportunities": total_opportunities,
        "total_observations": total_observations,
        "direct_opportunity_count": len(direct_ckeys),
        "seed_link_count": len(seed_links),
        "seed_hosts": sorted_seed_hosts,
        "sources": report_rows,
        "rows": report_rows,
        "summary": summary,
    }


measure_provenance = measure_source_provenance


def _md_cell(val: Any) -> str:
    return str(val if val is not None else "").replace("|", "\\|").replace("\n", " ").strip()


def render_provenance_markdown(report: dict[str, Any]) -> str:
    """Render an aggregate-only Markdown provenance report without personal PII."""
    sources = report.get("sources") or report.get("rows") or []
    seed_hosts = report.get("seed_hosts") or {}
    summary = report.get("summary") or {}
    candidates = summary.get("candidate_disable_keys") or [
        r.get("source_key") for r in sources if r.get("recommendation") == "candidate_disable"
    ]

    lines: list[str] = [
        "# Source Provenance Report",
        "",
        f"- **Generated (UTC):** `{report.get('generated_at', '')}`",
        f"- **Total Opportunities:** `{report.get('total_opportunities', 0)}`",
        f"- **Total Source Observations:** `{report.get('total_observations', 0)}`",
        f"- **Direct-Source Unique Items:** `{report.get('direct_opportunity_count', 0)}`",
        f"- **Seed Links:** `{report.get('seed_link_count', 0)}`",
        "",
        "## Pruning Threshold Policy",
        "",
        "A portal is flagged as `candidate_disable` when ALL of the following hold:",
        "- `origin_type == \"aggregator_portal\"`",
        f"- `total_items >= {PRUNE_MIN_ITEMS}`",
        f"- `overlap_rate >= {PRUNE_MAX_OVERLAP:.2f}`",
        f"- `unique_qualified_yield <= {PRUNE_MAX_UNIQUE_QUALIFIED}`",
        "",
        f"**Candidate Disable Sources:** {', '.join(f'`{k}`' for k in candidates) if candidates else 'None'}",
        "",
        "## Source Metrics",
        "",
        "| source_key | name | origin_type | enabled | total_items | qualified (>=70) | avg_score | overlap_rate | unique_qualified | duplicate_of | recommendation |",
        "| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | --- | --- |",
    ]

    for row in sources:
        avg_val = f"{row['avg_score']:.2f}" if row.get("avg_score") is not None else "-"
        overlap_val = f"{float(row.get('overlap_rate') or 0.0):.2%}"
        enabled_val = "yes" if row.get("enabled") else "no"
        dup_val = row.get("duplicate_of") or "-"
        lines.append(
            "| "
            + " | ".join(
                [
                    _md_cell(row.get("source_key")),
                    _md_cell(row.get("display_name")),
                    _md_cell(row.get("origin_type")),
                    enabled_val,
                    str(row.get("total_items", 0)),
                    str(row.get("qualified_count", 0)),
                    avg_val,
                    overlap_val,
                    str(row.get("unique_qualified_yield", 0)),
                    _md_cell(dup_val),
                    _md_cell(row.get("recommendation")),
                ]
            )
            + " |"
        )

    lines.extend(["", "## Seed Links Host Breakdown", ""])
    if seed_hosts:
        lines.extend(
            [
                "| host | seed_count |",
                "| --- | ---: |",
            ]
        )
        for host, count in seed_hosts.items():
            lines.append(f"| {_md_cell(host)} | {int(count)} |")
    else:
        lines.append("No seed links configured.")

    lines.append("")
    return "\n".join(lines)


def write_provenance_report(
    output_path: str,
    db_path: str | None = None,
    json_path: str | None = None,
    seed_path: str | None = None,
) -> dict[str, Any]:
    """Measure source provenance and atomically write the Markdown report to output_path."""
    report = measure_source_provenance(
        db_path=db_path,
        json_path=json_path,
        seed_path=seed_path,
    )
    markdown = render_provenance_markdown(report)

    target = os.path.abspath(output_path)
    parent_dir = os.path.dirname(target)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)

    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=parent_dir or ".",
            prefix=".provenance_",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = tmp.name
            tmp.write(markdown)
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

    report["output_path"] = target
    return report
