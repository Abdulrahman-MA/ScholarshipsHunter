"""CLI entrypoint for source provenance, pruning policy, backfill, and registry listing."""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from src.sources import backfill, registry


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _safe_print(text: str) -> None:
    try:
        print(text)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "ascii"
        print(text.encode(enc, errors="replace").decode(enc, errors="replace"))


def _extract_provenance_rows(report: dict[str, Any]) -> Any:
    for key in ("sources", "rows", "by_source"):
        if key in report and report[key] is not None:
            return report[key]
    return report


def _cmd_provenance(args: argparse.Namespace) -> int:
    from src.sources import provenance

    if args.output:
        report = provenance.write_provenance_report(
            args.output,
            db_path=args.db,
            json_path=args.portals,
            seed_path=args.seeds,
        )
    else:
        measure_fn = getattr(provenance, "measure_source_provenance", None) or getattr(
            provenance, "measure_provenance"
        )
        report = measure_fn(
            db_path=args.db,
            json_path=args.portals,
            seed_path=args.seeds,
        )

    if args.json:
        _safe_print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        markdown = provenance.render_provenance_markdown(report)
        _safe_print(markdown)
        if args.output:
            _safe_print(f"\nReport written to: {args.output}")
    return 0


def _cmd_prune(args: argparse.Namespace) -> int:
    from src.sources import provenance

    measure_fn = getattr(provenance, "measure_source_provenance", None) or getattr(
        provenance, "measure_provenance"
    )
    report = measure_fn(db_path=args.db, json_path=args.portals)
    portals = registry.load_portals(args.portals)
    rows = _extract_provenance_rows(report)

    result = registry.apply_pruning_policy(
        portals,
        rows,
        max_overlap=args.max_overlap,
        max_unique_qualified=args.max_unique,
        min_items=args.min_items,
        apply=args.apply,
        path=args.portals,
    )

    payload = {
        "evaluated": result["evaluated"],
        "candidates": result["candidates"],
        "disabled": result["disabled"],
        "applied": result["applied"],
        "saved_path": result["saved_path"],
        "thresholds": {
            "max_overlap": args.max_overlap,
            "max_unique": args.max_unique,
            "min_items": args.min_items,
        },
    }

    if args.json:
        _safe_print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        _safe_print("Source Pruning Policy Audit")
        _safe_print(
            f"Thresholds: max_overlap>={args.max_overlap:.2f}, "
            f"max_unique<={args.max_unique}, min_items>={args.min_items}"
        )
        _safe_print(f"Evaluated: {len(payload['evaluated'])} source(s)")
        _safe_print(
            "Candidates: "
            + (", ".join(payload["candidates"]) if payload["candidates"] else "(none)")
        )
        if payload["applied"]:
            _safe_print(
                "Disabled: "
                + (", ".join(payload["disabled"]) if payload["disabled"] else "(none)")
            )
            if payload["saved_path"]:
                _safe_print(f"Saved registry: {payload['saved_path']}")
        else:
            _safe_print("Dry-run mode (pass --apply to disable candidate sources).")
    return 0


def _parse_source_keys(raw_sources: list[str] | None) -> list[str] | None:
    if not raw_sources:
        return None
    keys: list[str] = []
    for entry in raw_sources:
        for part in str(entry or "").split(","):
            cleaned = part.strip()
            if cleaned and cleaned.lower() != "all" and cleaned not in keys:
                keys.append(cleaned)
    return keys or None


def _cmd_backfill(args: argparse.Namespace) -> int:
    source_keys = _parse_source_keys(args.source)
    result = backfill.run_backfill(
        source_keys=source_keys,
        db_path=args.db,
        json_path=args.portals,
        limit=max(1, int(args.limit)),
        enqueue=bool(args.enqueue),
        dry_run=bool(args.dry_run),
    )

    if args.json:
        _safe_print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        _safe_print(
            f"Upstream Backfill: ran {len(result['sources_run'])} source(s), "
            f"fetched {result['fetched_total']} candidate(s), "
            f"recorded {result['observations_recorded']} observation(s)."
        )
        for key, info in result["per_source"].items():
            err = f" [error: {info['error']}]" if info.get("error") else ""
            _safe_print(f"  - {key} ({info.get('mode', '')}): {info.get('fetched', 0)} item(s){err}")
        if args.enqueue and not args.dry_run:
            enq = result["enqueued"]
            _safe_print(
                f"Queue: enqueued={enq.get('enqueued', 0)}, "
                f"duplicates_skipped={enq.get('duplicates_skipped', 0)}, "
                f"suppressed_skipped={enq.get('suppressed_skipped', 0)}"
            )

    had_error = any(info.get("error") for info in result["per_source"].values())
    if had_error and result["fetched_total"] == 0:
        return 1
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    portals = registry.load_portals(
        path=args.portals,
        include_disabled=not bool(args.enabled_only),
    )

    rows = [
        {
            "key": key,
            "name": str(cfg.get("name") or key),
            "enabled": bool(cfg.get("enabled", True)),
            "origin_type": str(cfg.get("origin_type") or ""),
            "mode": str(cfg.get("mode") or ""),
            "base_url": str(cfg.get("base_url") or ""),
        }
        for key, cfg in portals.items()
    ]

    if args.json:
        _safe_print(json.dumps(rows, indent=2, ensure_ascii=False))
    else:
        _safe_print("KEY | ENABLED | ORIGIN_TYPE | MODE | NAME")
        _safe_print("--- | ------- | ----------- | ---- | ----")
        for r in rows:
            status = "yes" if r["enabled"] else "no"
            _safe_print(f"{r['key']} | {status} | {r['origin_type']} | {r['mode']} | {r['name']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.sources",
        description="Manage scholarship source registry, provenance audits, pruning, and direct backfill.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_prov = sub.add_parser("provenance", help="Run source provenance audit (B1).")
    p_prov.add_argument("--db", default=None, help="Path to SQLite DB.")
    p_prov.add_argument("--portals", default=None, help="Path to portal_sources.json.")
    p_prov.add_argument("--seeds", default=None, help="Path to seed_links.txt.")
    p_prov.add_argument("--output", default=None, help="Write Markdown report to file path.")
    p_prov.add_argument("--json", action="store_true", help="Output JSON instead of Markdown.")
    p_prov.set_defaults(func=_cmd_provenance)

    p_prune = sub.add_parser("prune", help="Evaluate or apply source pruning policy (B2).")
    p_prune.add_argument("--db", default=None, help="Path to SQLite DB.")
    p_prune.add_argument("--portals", default=None, help="Path to portal_sources.json.")
    p_prune.add_argument("--max-overlap", type=float, default=0.70, help="Overlap threshold (default: 0.70).")
    p_prune.add_argument("--max-unique", type=int, default=0, help="Max unique qualified yield (default: 0).")
    p_prune.add_argument("--min-items", type=int, default=5, help="Minimum observed items (default: 5).")
    p_prune.add_argument("--apply", action="store_true", help="Persist disabled flags to portal registry.")
    p_prune.add_argument("--json", action="store_true", help="Output JSON summary.")
    p_prune.set_defaults(func=_cmd_prune)

    p_back = sub.add_parser("backfill", help="Run upstream direct & catalog backfill (B3).")
    p_back.add_argument("--source", action="append", default=None, help="Source key(s) to backfill (repeatable or comma-separated).")
    p_back.add_argument("--db", default=None, help="Path to SQLite DB.")
    p_back.add_argument("--portals", default=None, help="Path to portal_sources.json.")
    p_back.add_argument("--limit", type=int, default=25, help="Max items per source (default: 25).")
    p_back.add_argument("--enqueue", action="store_true", help="Enqueue fetched candidates into ingest_queue.")
    p_back.add_argument("--dry-run", action="store_true", help="Fetch without writing observations or enqueueing.")
    p_back.add_argument("--json", action="store_true", help="Output JSON summary.")
    p_back.set_defaults(func=_cmd_backfill)

    p_list = sub.add_parser("list", help="List configured registry sources and status.")
    p_list.add_argument("--portals", default=None, help="Path to portal_sources.json.")
    p_list.add_argument("--enabled-only", action="store_true", help="Show only enabled sources.")
    p_list.add_argument("--json", action="store_true", help="Output JSON list.")
    p_list.set_defaults(func=_cmd_list)

    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (FileNotFoundError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
