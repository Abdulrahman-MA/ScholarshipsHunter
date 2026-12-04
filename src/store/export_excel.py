from __future__ import annotations

import argparse
import os
import sys
import time

if not __package__:
    _STORE_DIR = os.path.dirname(os.path.abspath(__file__))
    _REPO_ROOT = os.path.dirname(os.path.dirname(_STORE_DIR))
    sys.path[:] = [
        p
        for p in sys.path
        if os.path.normcase(os.path.abspath(p or ".")) != os.path.normcase(_STORE_DIR)
    ]
    if _REPO_ROOT not in sys.path:
        sys.path.insert(0, _REPO_ROOT)

from src import telemetry
from src.core import config
from src.core import store as core_store


def export_projection(
    excel_path: str | None = None,
    db_path: str | None = None,
) -> bool:
    """Project the SQLite canonical store to a synchronized read-only Excel workbook."""
    t0 = time.perf_counter()
    ok = False
    projected_rows = 0
    try:
        core_store.reset_last_projected_rows()
        ok = bool(core_store.project_to_excel(excel_path=excel_path, db_path=db_path))
        if ok:
            last_rows = core_store.get_last_projected_rows()
            if last_rows is not None:
                projected_rows = int(last_rows)
        return ok
    finally:
        telemetry.record_excel_io(
            duration_ms=(time.perf_counter() - t0) * 1000.0,
            rows=projected_rows,
            ok=ok,
            excel_path=str(excel_path or ""),
        )


def build_parser() -> argparse.ArgumentParser:
    default_output = getattr(config, "EXCEL_FILE", None) or config.OUTPUT_EXCEL_FILE
    parser = argparse.ArgumentParser(
        description="Export the SQLite canonical store as a synchronized Excel projection."
    )
    parser.add_argument(
        "--output",
        default=default_output,
        help="Path to output .xlsx workbook.",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Path to source SQLite database (defaults to config.PROCESSED_SQLITE_DB).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        ok = export_projection(excel_path=args.output, db_path=args.db)
    except Exception as exc:
        print(f"Export projection failed: {exc}", file=sys.stderr)
        return 1

    if not ok:
        print(
            f"Could not write Excel projection to {args.output} (file may be open in Excel).",
            file=sys.stderr,
        )
        return 1

    print(f"Exported Excel projection to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
