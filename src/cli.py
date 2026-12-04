"""Unified CLI entrypoint (``python -m src.cli``) for ScholarshipsHunter."""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Sequence

from src import telemetry
from src.core import config, queue_store
from src.pipeline import evaluate, export, ingest


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _parse_sources_arg(raw: str | None) -> list[str] | None:
    if not raw or not raw.strip():
        return None
    items = [part.strip() for part in raw.split(",") if part.strip()]
    if not items or items == ["all"]:
        return None
    return items


def _cmd_ingest(args: argparse.Namespace, recorder: telemetry.RunRecorder) -> int:
    try:
        sources = _parse_sources_arg(args.sources)
        res = ingest.run_ingest(sources=sources, timeout_s=args.timeout, recorder=recorder)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return int(res["exit_code"])


def _cmd_evaluate(args: argparse.Namespace, recorder: telemetry.RunRecorder) -> int:
    if args.mode == "portals":
        print("[Mode: portals] Harvesting portal feeds before evaluation...")
        harvest_res = ingest.run_ingest(sources=["portal_feeds"], recorder=recorder)
        if int(harvest_res["exit_code"]) != 0:
            print(f"[!] Portal harvest failed with exit code {harvest_res['exit_code']}")
            return int(harvest_res["exit_code"])

    eval_kwargs: dict[str, object] = {
        "limit": args.limit,
        "sleep_s": args.sleep,
        "recorder": recorder,
    }
    if getattr(args, "tiered", False):
        eval_kwargs["use_decision_gate"] = True

    eval_res = evaluate.evaluate_backlog(**eval_kwargs)
    return int(eval_res["exit_code"])


def _cmd_export(args: argparse.Namespace, recorder: telemetry.RunRecorder) -> int:
    res = export.run_export(
        excel_path=args.output,
        db_path=args.db,
        build_lake=bool(args.lake),
        lake_dir=args.lake_dir,
        recorder=recorder,
    )
    if int(res["exit_code"]) == 0:
        if res.get("lake_counts") is not None:
            print(f"Exported Excel projection and Parquet lake: {res['lake_counts']}")
        else:
            print("Exported Excel projection successfully.")
    else:
        print("Export failed.", file=sys.stderr)
    return int(res["exit_code"])


def _cmd_run_all(args: argparse.Namespace, recorder: telemetry.RunRecorder) -> int:
    print("=" * 60, flush=True)
    print(" STARTING SCHOLARSHIPS HUNTER PIPELINE ", flush=True)
    print("=" * 60, flush=True)

    try:
        sources = _parse_sources_arg(args.sources)
        ingest_res = ingest.run_ingest(sources=sources, recorder=recorder)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    had_failure = int(ingest_res["exit_code"]) != 0

    pending = queue_store.load_backlog()
    if pending and not args.skip_eval:
        if evaluate.has_ai_backend():
            print(
                f"\n[Orchestrator] Evaluating {len(pending)} queued item(s)...",
                flush=True,
            )
            eval_res = evaluate.evaluate_backlog(limit=args.limit, recorder=recorder)
            if int(eval_res["exit_code"]) != 0:
                had_failure = True
        else:
            print(
                f"\n[Orchestrator] {len(pending)} item(s) queued in backlog, "
                "but no Groq/Gemini API keys or Ollama configured. Skipping evaluation.",
                flush=True,
            )

    if args.lake:
        export_res = export.run_export(build_lake=True, recorder=recorder)
        if int(export_res["exit_code"]) != 0:
            had_failure = True

    results = ingest_res.get("results") or []
    passed = ingest_res.get("passed") or []
    failed = ingest_res.get("failed") or []
    print("\n" + "=" * 60, flush=True)
    print(" PIPELINE EXECUTION SUMMARY ", flush=True)
    print("=" * 60, flush=True)
    for entry in results:
        status_label = "PASS (0)" if entry["rc"] == 0 else f"FAIL ({entry['rc']})"
        print(f"  {entry['name']:<24} : {status_label}", flush=True)
    print("-" * 60, flush=True)
    print(f"  Sources: {len(results)} | Passed: {len(passed)} | Failed: {len(failed)}", flush=True)
    print("=" * 60, flush=True)

    return 1 if had_failure else 0


def _cmd_clean(args: argparse.Namespace, _recorder: telemetry.RunRecorder) -> int:
    from src.store import writer
    from src.utils import clean_excel

    excel_path = args.excel or config.OUTPUT_EXCEL_FILE
    if not args.auto:
        choice = input("Clean stale/red rows and archive Done/Applied items? (y/n): ").lower().strip()
        if choice not in ("y", "yes"):
            print("Operation cancelled. No changes made.")
            return 0

    try:
        if os.path.exists(excel_path) or clean_excel._count_opportunities(config.PROCESSED_SQLITE_DB) > 0:
            stats = clean_excel.clean_tracker(
                excel_path=excel_path,
                remove_stale=not args.keep_expired,
                archive_done=not args.keep_done,
                remove_red=not args.keep_red,
            )
            print(
                f"Initial: {stats['initial']} | Kept: {stats['kept']} | "
                f"Archived Done/Applied: {stats['archived_done']} | "
                f"Removed Stale: {stats['removed_stale']} | "
                f"Removed Red: {stats['removed_red']} | "
                f"Removed Deleted: {stats['removed_deleted']} | "
                f"Deduped: {stats['deduped']}"
            )
        else:
            stats = writer.clean_store(
                drop_expired=not args.keep_expired,
                archive_done_rows=not args.keep_done,
            )
            print(
                f"Store cleaned | Before: {stats['total_before']} | "
                f"Archived: {stats['archived']} | "
                f"Expired Removed: {stats['expired_removed']} | "
                f"After: {stats['total_after']}"
            )
        return 0
    except PermissionError:
        print(
            f"CRITICAL ERROR: Could not write to {excel_path} because it is open in Excel.",
            file=sys.stderr,
        )
        return 1
    except Exception as exc:
        print(f"Failed to clean tracker/store: {exc}", file=sys.stderr)
        return 1


def _cmd_analytics(args: argparse.Namespace, _recorder: telemetry.RunRecorder) -> int:
    from src.analytics import cli as analytics_cli

    return int(analytics_cli.main(list(args.argv)))


def _cmd_sources(args: argparse.Namespace, _recorder: telemetry.RunRecorder) -> int:
    from src.sources import cli as sources_cli

    return int(sources_cli.main(list(args.argv)))


def _cmd_ai(args: argparse.Namespace, _recorder: telemetry.RunRecorder) -> int:
    from src.ai import cli as ai_cli

    return int(ai_cli.main(list(args.argv)))


def _cmd_assist(args: argparse.Namespace, _recorder: telemetry.RunRecorder) -> int:
    from src.assist import cli as assist_cli

    return int(assist_cli.main(list(args.argv)))


def _cmd_baseline(args: argparse.Namespace, _recorder: telemetry.RunRecorder) -> int:
    if args.output:
        summary = telemetry.write_baseline_report(
            args.output,
            db_path=args.db,
            telemetry_path=args.telemetry,
        )
    else:
        summary = telemetry.measure_live_baseline(
            db_path=args.db,
            telemetry_path=args.telemetry,
            include_lake=not args.no_lake,
            include_excel_projection=not args.no_excel,
        )

    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        print(telemetry.render_baseline_markdown(summary))
        if args.output:
            print(f"Baseline report written to: {args.output}")
    return 0


def _cmd_desktop(args: argparse.Namespace, _recorder: telemetry.RunRecorder) -> int:
    from src.desktop import __main__ as desktop_main

    return int(desktop_main.main(list(args.argv)))


def build_parser() -> argparse.ArgumentParser:
    """Build the unified CLI argument parser for ``python -m src.cli``."""
    parser = argparse.ArgumentParser(
        prog="python -m src.cli",
        description="Unified ScholarshipsHunter CLI for ingestion, evaluation, export, cleaning, analytics, sources, AI, assist, baseline, and desktop UI.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_ingest = sub.add_parser("ingest", help="Run Stage 1 multi-source async ingestion.")
    p_ingest.add_argument(
        "--sources",
        default=None,
        help="Comma-separated source keys (default: all configured pipelines).",
    )
    p_ingest.add_argument(
        "--timeout",
        type=int,
        default=None,
        help="Per-pipeline timeout in seconds.",
    )
    p_ingest.set_defaults(func=_cmd_ingest)

    p_eval = sub.add_parser("evaluate", help="Run Stage 3 AI backlog evaluation.")
    p_eval.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Maximum number of backlog items to evaluate (0 = all).",
    )
    p_eval.add_argument(
        "--mode",
        choices=["backlog", "portals"],
        default="backlog",
        help="Execution mode (default: backlog).",
    )
    p_eval.add_argument(
        "--sleep",
        type=float,
        default=2.0,
        help="Seconds to sleep between evaluated items (default: 2.0).",
    )
    p_eval.add_argument(
        "--tiered",
        action="store_true",
        help="Enable System-1 decision gate and fast/strong tiered extraction.",
    )
    p_eval.set_defaults(func=_cmd_evaluate)

    p_export = sub.add_parser("export", help="Run Stage 5 Excel projection and optional Parquet lake build.")
    p_export.add_argument("--output", default=None, help="Output Excel workbook path.")
    p_export.add_argument("--db", default=None, help="Path to SQLite database.")
    p_export.add_argument("--lake", action="store_true", help="Also build Parquet analytical lake.")
    p_export.add_argument("--lake-dir", default=None, help="Directory for Parquet lake files.")
    p_export.set_defaults(func=_cmd_export)

    p_run_all = sub.add_parser("run-all", help="Run ingest -> evaluate -> optional export/lake.")
    p_run_all.add_argument(
        "--sources",
        default=None,
        help="Comma-separated source keys to ingest (default: all).",
    )
    p_run_all.add_argument(
        "--skip-eval",
        action="store_true",
        help="Skip Stage 3 AI backlog evaluation.",
    )
    p_run_all.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Maximum backlog items to evaluate (0 = all).",
    )
    p_run_all.add_argument(
        "--lake",
        action="store_true",
        help="Run Stage 5 Excel projection + Parquet lake export at the end.",
    )
    p_run_all.set_defaults(func=_cmd_run_all)

    p_clean = sub.add_parser("clean", help="Clean expired/red rows and archive Done/Applied opportunities.")
    p_clean.add_argument("--auto", action="store_true", help="Run unattended without confirmation prompts.")
    p_clean.add_argument("--keep-expired", action="store_true", help="Keep expired/closed deadline rows.")
    p_clean.add_argument("--keep-red", action="store_true", help="Keep Red / Match Score < 50 rows.")
    p_clean.add_argument("--keep-done", action="store_true", help="Do not archive Done/Applied rows.")
    p_clean.add_argument("--excel", default=None, help="Optional path to Excel workbook.")
    p_clean.set_defaults(func=_cmd_clean)

    p_analytics = sub.add_parser(
        "analytics",
        add_help=False,
        help="Forward subcommands to DuckDB/Parquet analytics CLI (src.analytics.cli).",
    )
    p_analytics.add_argument("argv", nargs=argparse.REMAINDER)
    p_analytics.set_defaults(func=_cmd_analytics)

    p_sources = sub.add_parser(
        "sources",
        add_help=False,
        help="Forward subcommands to source registry & provenance CLI (src.sources.cli).",
    )
    p_sources.add_argument("argv", nargs=argparse.REMAINDER)
    p_sources.set_defaults(func=_cmd_sources)

    p_ai = sub.add_parser(
        "ai",
        add_help=False,
        help="Forward subcommands to System-1 decision, registry & gold-eval CLI (src.ai.cli).",
    )
    p_ai.add_argument("argv", nargs=argparse.REMAINDER)
    p_ai.set_defaults(func=_cmd_ai)

    p_assist = sub.add_parser(
        "assist",
        add_help=False,
        help="Forward subcommands to paper/SOP review, profiles, checklist & ICS CLI (src.assist.cli).",
    )
    p_assist.add_argument("argv", nargs=argparse.REMAINDER)
    p_assist.set_defaults(func=_cmd_assist)

    p_baseline = sub.add_parser("baseline", help="Measure live baseline metrics and write/print report.")
    p_baseline.add_argument("--db", default=None, help="Path to SQLite database.")
    p_baseline.add_argument("--output", default=None, help="Write Markdown baseline report to path.")
    p_baseline.add_argument("--telemetry", default=None, help="Path to telemetry JSONL file.")
    p_baseline.add_argument("--no-lake", action="store_true", help="Skip temporary Parquet lake benchmark.")
    p_baseline.add_argument("--no-excel", action="store_true", help="Skip temporary Excel projection benchmark.")
    p_baseline.add_argument("--json", action="store_true", help="Print JSON summary instead of Markdown.")
    p_baseline.set_defaults(func=_cmd_baseline)

    p_desktop = sub.add_parser(
        "desktop",
        add_help=False,
        help="Launch the desktop UI (src.desktop.__main__).",
    )
    p_desktop.add_argument("argv", nargs=argparse.REMAINDER)
    p_desktop.set_defaults(func=_cmd_desktop)

    return parser


_FORWARDED_SUBCOMMANDS = ("analytics", "sources", "ai", "assist", "desktop")


def _dispatch_forwarded(command: str, rest: list[str]) -> int:
    if command == "analytics":
        from src.analytics import cli as analytics_cli

        return int(analytics_cli.main(rest))
    if command == "sources":
        from src.sources import cli as sources_cli

        return int(sources_cli.main(rest))
    if command == "ai":
        from src.ai import cli as ai_cli

        return int(ai_cli.main(rest))
    if command == "assist":
        from src.assist import cli as assist_cli

        return int(assist_cli.main(rest))
    if command == "desktop":
        from src.desktop import __main__ as desktop_main

        return int(desktop_main.main(rest))
    raise ValueError(f"Unsupported forwarded command: {command}")


def main(argv: Sequence[str] | None = None) -> int:
    """Parse CLI arguments, record telemetry run, and dispatch to subcommand."""
    _configure_stdio()
    raw_argv = list(sys.argv[1:] if argv is None else argv)

    if raw_argv and raw_argv[0] in _FORWARDED_SUBCOMMANDS:
        command = raw_argv[0]
        rest = raw_argv[1:]
        with telemetry.RunRecorder(f"cli:{command}") as recorder:
            try:
                rc = _dispatch_forwarded(command, rest)
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
                recorder.set_exit_code(code)
                raise
            recorder.set_exit_code(rc)
            return rc

    parser = build_parser()
    args = parser.parse_args(raw_argv)

    with telemetry.RunRecorder(f"cli:{args.command}") as recorder:
        rc = int(args.func(args, recorder))
        recorder.set_exit_code(rc)
        return rc


if __name__ == "__main__":
    raise SystemExit(main())
