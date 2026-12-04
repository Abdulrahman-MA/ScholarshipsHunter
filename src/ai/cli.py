"""CLI for System-1 decisions, model registry, gold-set evaluation, embeddings, semantic search, and near-duplicate reporting."""

from __future__ import annotations

import argparse
import dataclasses
import json
from pathlib import Path
import sys
from typing import Any, Sequence

from pydantic import BaseModel

from src.ai.decisions import DecisionGate
from src.ai.embed import (
    DEFAULT_DIM,
    build_embedding_index,
    find_near_duplicates,
    get_embedder,
    render_near_duplicate_report,
    semantic_search,
)
from src.ai.gold import (
    build_gold_v1_from_db,
    evaluate_gold_harness,
    load_gold_set,
    render_eval_report_markdown,
    write_eval_report,
    write_frozen_gold_set,
)
from src.ai.registry import check_all_health, load_model_registry


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _to_serializable(obj: Any) -> Any:
    if isinstance(obj, BaseModel):
        return obj.model_dump()
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, dict):
        return {str(k): _to_serializable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_to_serializable(v) for v in obj]
    return obj


def _print_json(payload: Any) -> None:
    print(json.dumps(_to_serializable(payload), indent=2, ensure_ascii=False))


def _cmd_build_gold(args: argparse.Namespace) -> int:
    items = build_gold_v1_from_db(
        db_path=args.db,
        target_size=args.size,
        seed=args.seed,
    )
    manifest = write_frozen_gold_set(items, output_path=args.output)
    if args.json:
        _print_json(manifest)
    else:
        print(f"Wrote {manifest['count']} gold items to {manifest['output_path']}")
        print(f"Manifest: {manifest['manifest_path']}")
        print(f"SHA-256:  {manifest['sha256']}")
        print(f"Categories: {manifest['strata']['by_category']}")
        print(f"Sources:    {manifest['strata']['by_source']}")
    return 0


def _cmd_eval_gold(args: argparse.Namespace) -> int:
    items = load_gold_set(
        path=args.gold,
        verify_hash=not args.no_verify_hash,
    )
    reg = load_model_registry(path=args.config) if args.config else load_model_registry()
    metrics = evaluate_gold_harness(items, registry=reg)
    if args.output:
        report_path = write_eval_report(args.output, metrics)
        metrics["report_path"] = str(report_path)
    if args.json:
        _print_json(metrics)
    else:
        print(render_eval_report_markdown(metrics))
        if args.output:
            print(f"Report written to {args.output}")
    return 0


def _cmd_health(args: argparse.Namespace) -> int:
    reg = load_model_registry(path=args.config) if args.config else load_model_registry()
    health = check_all_health(registry=reg)
    if args.json:
        _print_json(health)
    else:
        items = health if isinstance(health, list) else _to_serializable(health)
        if isinstance(items, dict):
            for key, val in items.items():
                print(f"{key}: {val}")
        elif isinstance(items, list):
            for entry in items:
                if isinstance(entry, dict):
                    name = entry.get("name", entry.get("model", "unknown"))
                    status = entry.get("status", entry.get("ok", entry.get("healthy", "unknown")))
                    detail = entry.get("detail", entry.get("error", entry.get("endpoint", "")))
                    print(f"- {name}: {status}" + (f" ({detail})" if detail else ""))
                else:
                    print(f"- {entry}")
        else:
            print(items)
    return 0


def _cmd_decide(args: argparse.Namespace) -> int:
    text = sys.stdin.read() if args.text == "-" else args.text
    reg = load_model_registry(path=args.config) if args.config else load_model_registry()
    gate = DecisionGate(registry=reg)
    use_second_opinion = True if args.second_opinion else None
    result = gate.decide(text, use_second_opinion=use_second_opinion)
    if args.json:
        _print_json(result)
    else:
        data = _to_serializable(result)
        print(
            f"route={data.get('route')} backend={data.get('backend')} "
            f"model={data.get('model')} qualified_prob={data.get('qualified_prob')} "
            f"field_fit={data.get('field_fit')} latency_ms={data.get('latency_ms')}"
        )
        if data.get("reasons"):
            print(f"reasons: {data.get('reasons')}")
    return 0


def _cmd_models(args: argparse.Namespace) -> int:
    reg = load_model_registry(path=args.config) if args.config else load_model_registry()
    data = _to_serializable(reg)
    if args.json:
        _print_json(data)
    else:
        print(f"version: {data.get('version')}")
        print(f"thresholds: {data.get('thresholds')}")
        print("decision_tier:")
        for spec in data.get("decision_tier", []) or []:
            print(
                f"  - {spec.get('name')} (backend={spec.get('backend')}, "
                f"model={spec.get('model')}, enabled={spec.get('enabled')})"
            )
        gen = data.get("generative_tier", {}) or {}
        for tier_name in ("fast_extractors", "strong_extractors"):
            print(f"{tier_name}:")
            for spec in gen.get(tier_name, []) or []:
                models = spec.get("models") or spec.get("model")
                print(
                    f"  - {spec.get('name')} (provider={spec.get('provider')}, "
                    f"models={models}, enabled={spec.get('enabled')})"
                )
        print("routing:")
        for stage_name, pol in (data.get("routing", {}) or {}).items():
            print(f"  - {stage_name}: {pol}")
    return 0


def _parse_item_types(raw_types: list[str] | None) -> list[str] | None:
    if not raw_types:
        return None
    parsed: list[str] = []
    for entry in raw_types:
        for part in str(entry).split(","):
            cleaned = part.strip()
            if cleaned:
                parsed.append(cleaned)
    return parsed or None


def _cmd_embed_build(args: argparse.Namespace) -> int:
    embedder = get_embedder(model_id=args.model, backend=args.backend, dim=DEFAULT_DIM)
    manifest = build_embedding_index(
        db_path=args.db,
        lake_dir=args.lake_dir,
        model_id=args.model,
        include_raw_documents=not args.no_raw,
        include_profiles=not args.no_profiles,
        embedder=embedder,
        backend=args.backend,
    )
    if args.json:
        _print_json(manifest)
    else:
        print(f"Indexed {manifest['total_indexed']} items using {manifest['model_id']} (dim={manifest['dim']})")
        print(f"Counts by type: {manifest['counts_by_type']}")
        print(f"Parquet:  {manifest['parquet_path']}")
        print(f"Manifest: {manifest['manifest_path']}")
    return 0


def _cmd_search(args: argparse.Namespace) -> int:
    item_types = _parse_item_types(args.type)
    hits = semantic_search(
        query=args.query,
        lake_dir=args.lake_dir,
        item_types=item_types,
        top_k=args.top_k,
        model_id=args.model,
        backend=args.backend,
    )
    if args.json:
        _print_json(hits)
    else:
        if not hits:
            print("No results found.")
            return 0
        for idx, hit in enumerate(hits, start=1):
            print(
                f"{idx}. [{hit['similarity']:.4f}] ({hit['item_type']}) "
                f"{hit['title'] or hit['item_id']} "
                f"[source={hit['source'] or '-'}, key={hit['canonical_key'] or '-'}]"
            )
    return 0


def _cmd_near_dups(args: argparse.Namespace) -> int:
    pairs = find_near_duplicates(
        lake_dir=args.lake_dir,
        threshold=args.threshold,
        max_pairs=args.limit,
        cross_source_only=args.cross_source,
    )
    stats = {
        "threshold": args.threshold,
        "limit": args.limit,
        "cross_source_only": args.cross_source,
        "pair_count": len(pairs),
    }
    report = render_near_duplicate_report(pairs, stats=stats)
    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report, encoding="utf-8")
    if args.json:
        payload: dict[str, Any] = {"stats": stats, "pairs": pairs}
        if args.output:
            payload["output_path"] = str(args.output)
        _print_json(payload)
    else:
        print(report)
        if args.output:
            print(f"\nReport written to {args.output}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.ai",
        description=(
            "System-1 decision routing, model registry, gold-set evaluation, "
            "embeddings, semantic search, and near-duplicate reporting CLI."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build-gold", help="Build frozen stratified gold set from SQLite.")
    p_build.add_argument("--db", default=None, help="Path to SQLite database.")
    p_build.add_argument(
        "--output",
        default="data/gold/gold_v1.jsonl",
        help="Output JSONL path (default: data/gold/gold_v1.jsonl).",
    )
    p_build.add_argument("--size", type=int, default=300, help="Target gold set size (default: 300).")
    p_build.add_argument("--seed", type=int, default=20261103, help="Deterministic RNG seed.")
    p_build.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_build.set_defaults(func=_cmd_build_gold)

    p_eval = sub.add_parser("eval-gold", help="Evaluate DecisionGate against frozen gold set.")
    p_eval.add_argument(
        "--gold",
        default="data/gold/gold_v1.jsonl",
        help="Gold JSONL path (default: data/gold/gold_v1.jsonl).",
    )
    p_eval.add_argument("--output", default=None, help="Optional Markdown report output path.")
    p_eval.add_argument("--config", default=None, help="Optional path to config/models.yaml.")
    p_eval.add_argument(
        "--no-verify-hash",
        action="store_true",
        help="Skip SHA-256 verification against companion manifest.",
    )
    p_eval.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_eval.set_defaults(func=_cmd_eval_gold)

    p_health = sub.add_parser("health", help="Check configured decision & generative backends.")
    p_health.add_argument("--config", default=None, help="Optional path to config/models.yaml.")
    p_health.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_health.set_defaults(func=_cmd_health)

    p_decide = sub.add_parser("decide", help="Run System-1 DecisionGate on a single text.")
    p_decide.add_argument(
        "--text",
        required=True,
        help="Opportunity text to evaluate (pass '-' to read from stdin).",
    )
    p_decide.add_argument("--config", default=None, help="Optional path to config/models.yaml.")
    p_decide.add_argument(
        "--second-opinion",
        action="store_true",
        help="Request second opinion on uncertainty.",
    )
    p_decide.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_decide.set_defaults(func=_cmd_decide)

    p_models = sub.add_parser("models", help="Inspect loaded model registry and routing policies.")
    p_models.add_argument("--config", default=None, help="Optional path to config/models.yaml.")
    p_models.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_models.set_defaults(func=_cmd_models)

    p_embed_build = sub.add_parser("embed-build", help="Build Parquet embedding index from read-only SQLite.")
    p_embed_build.add_argument("--db", default=None, help="Path to SQLite database.")
    p_embed_build.add_argument("--lake-dir", default=None, help="Parquet lake directory.")
    p_embed_build.add_argument("--model", default=None, help="Embedding model identifier.")
    p_embed_build.add_argument(
        "--backend",
        default="local",
        choices=("local", "ollama", "gemini"),
        help="Embedding backend (default: local).",
    )
    p_embed_build.add_argument("--no-raw", action="store_true", help="Exclude raw_documents table.")
    p_embed_build.add_argument("--no-profiles", action="store_true", help="Exclude profiles table.")
    p_embed_build.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_embed_build.set_defaults(func=_cmd_embed_build)

    p_search = sub.add_parser("search", help="Semantic search over embeddings.parquet via DuckDB.")
    p_search.add_argument("--lake-dir", default=None, help="Parquet lake directory.")
    p_search.add_argument("--query", required=True, help="Search query text.")
    p_search.add_argument(
        "--type",
        action="append",
        default=None,
        help="Filter by item_type (repeatable or comma-separated, e.g. opportunity,profile).",
    )
    p_search.add_argument("--top-k", type=int, default=10, help="Maximum results to return (default: 10).")
    p_search.add_argument("--model", default=None, help="Embedding model identifier.")
    p_search.add_argument(
        "--backend",
        default=None,
        choices=("local", "ollama", "gemini"),
        help="Embedding backend (default: read from manifest, fallback local).",
    )
    p_search.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_search.set_defaults(func=_cmd_search)

    p_near_dups = sub.add_parser("near-dups", help="Find near-duplicate opportunities via DuckDB self-join.")
    p_near_dups.add_argument("--lake-dir", default=None, help="Parquet lake directory.")
    p_near_dups.add_argument(
        "--threshold",
        type=float,
        default=0.88,
        help="Cosine similarity threshold (default: 0.88).",
    )
    p_near_dups.add_argument("--limit", type=int, default=100, help="Max pairs to return (default: 100).")
    p_near_dups.add_argument(
        "--cross-source",
        action="store_true",
        help="Only return pairs from different sources.",
    )
    p_near_dups.add_argument("--output", default=None, help="Optional Markdown report output path.")
    p_near_dups.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_near_dups.set_defaults(func=_cmd_near_dups)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
