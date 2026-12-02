"""Stage 5: Excel projection and Parquet analytical lake export."""

from __future__ import annotations

import time
from typing import Any

from src import telemetry
from src.analytics import build_marts
from src.store import export_excel


def run_export(
    excel_path: str | None = None,
    db_path: str | None = None,
    build_lake: bool = False,
    lake_dir: str | None = None,
    recorder: telemetry.RunRecorder | None = None,
) -> dict[str, Any]:
    """Project SQLite canonical data to Excel and optionally build the Parquet lake."""
    t0 = time.perf_counter()
    projected = False
    lake_counts: dict[str, int] | None = None
    error_msg = ""

    try:
        projected = bool(export_excel.export_projection(excel_path=excel_path, db_path=db_path))
        if build_lake:
            lake_counts = build_marts.export_parquet_lake(db_path=db_path, lake_dir=lake_dir)
    except Exception as exc:
        error_msg = str(exc)

    duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    ok = projected and not error_msg
    items_out = sum(lake_counts.values()) if lake_counts is not None else (1 if projected else 0)

    telemetry.record_stage(
        "export",
        duration_ms=duration_ms,
        status="ok" if ok else "error",
        items_in=0,
        items_out=items_out,
        error=error_msg or ("" if projected else "export_projection returned False"),
        recorder=recorder,
    )

    return {
        "exit_code": 0 if ok else 1,
        "projected": projected,
        "lake_counts": lake_counts,
        "duration_ms": duration_ms,
    }
