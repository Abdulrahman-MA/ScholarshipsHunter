"""DuckDB analytical layer and Parquet lake for ScholarshipsHunter."""

from __future__ import annotations

from .build_marts import ANALYTICAL_TABLES, export_parquet_lake, resolve_lake_dir
from .duck import (
    mart_deadline_calendar,
    mart_dup_rate,
    mart_score_distribution,
    mart_source_funnel,
)

__all__ = [
    "ANALYTICAL_TABLES",
    "export_parquet_lake",
    "resolve_lake_dir",
    "mart_source_funnel",
    "mart_score_distribution",
    "mart_deadline_calendar",
    "mart_dup_rate",
]
