"""CLI for building the Parquet lake and querying DuckDB analytical marts."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from .build_marts import export_parquet_lake
from .duck import (
    mart_deadline_calendar,
    mart_dup_rate,
    mart_score_distribution,
    mart_source_funnel,
)


def _format_cell(val: Any) -> str:
    if val is None:
        return "-"
    if isinstance(val, list):
        return ", ".join(str(v) for v in val) if val else "-"
    return str(val).replace("|", "\\|")


def _format_markdown_table(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "No rows."
    headers = list(rows[0].keys())
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(_format_cell(row.get(h)) for h in headers) + " |")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser for ``python -m src.analytics``."""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--lake-dir",
        default=None,
        help="Path to the Parquet lake directory (defaults to data/lake).",
    )
    common.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )

    parser = argparse.ArgumentParser(
        prog="python -m src.analytics",
        description="Build Parquet lake exports and query DuckDB analytical marts.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    build_cmd = subparsers.add_parser(
        "build",
        parents=[common],
        help="Export SQLite canonical tables into the Parquet lake.",
    )
    build_cmd.add_argument(
        "--db",
        default=None,
        help="Path to source SQLite database (defaults to config.PROCESSED_SQLITE_DB).",
    )

    subparsers.add_parser(
        "funnel",
        parents=[common],
        help="Show per-source opportunity funnel metrics.",
    )
    subparsers.add_parser(
        "scores",
        parents=[common],
        help="Show match score bucket distribution.",
    )
    deadlines_cmd = subparsers.add_parser(
        "deadlines",
        parents=[common],
        help="Show active opportunity deadline urgency buckets.",
    )
    deadlines_cmd.add_argument(
        "--today",
        default=None,
        help="Reference date YYYY-MM-DD (defaults to today).",
    )
    subparsers.add_parser(
        "dups",
        parents=[common],
        help="Show per-source observation, suppression, and queue stats.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the analytics CLI and return a process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "build":
            counts = export_parquet_lake(db_path=args.db, lake_dir=args.lake_dir)
            if args.json:
                print(json.dumps(counts, indent=2, ensure_ascii=False))
            else:
                rows = [{"table": k, "rows": v} for k, v in counts.items()]
                print(_format_markdown_table(rows))
            return 0

        if args.command == "funnel":
            rows = mart_source_funnel(lake_dir=args.lake_dir)
        elif args.command == "scores":
            rows = mart_score_distribution(lake_dir=args.lake_dir)
        elif args.command == "deadlines":
            rows = mart_deadline_calendar(lake_dir=args.lake_dir, today=args.today)
        elif args.command == "dups":
            rows = mart_dup_rate(lake_dir=args.lake_dir)
        else:
            parser.error(f"Unknown command: {args.command}")
            return 2

        if args.json:
            print(json.dumps(rows, indent=2, ensure_ascii=False))
        else:
            print(_format_markdown_table(rows))
        return 0
    except (FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
