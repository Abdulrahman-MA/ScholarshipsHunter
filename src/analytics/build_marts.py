"""Export canonical SQLite WAL tables into an atomic Parquet lake."""

from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import tempfile
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from src.core import config
from src.core import store as core_store

ANALYTICAL_TABLES: tuple[str, ...] = (
    "opportunities",
    "evaluations",
    "ingest_queue",
    "sources",
    "source_observations",
    "processed_hashes",
    "suppressed_hashes",
)

_TABLE_SCHEMAS: dict[str, pa.Schema] = {
    "opportunities": pa.schema(
        [
            ("id", pa.int64()),
            ("canonical_key", pa.string()),
            ("category", pa.string()),
            ("title", pa.string()),
            ("opp_type", pa.string()),
            ("deadline", pa.string()),
            ("funding", pa.string()),
            ("fields", pa.string()),
            ("link", pa.string()),
            ("canonical_url", pa.string()),
            ("action_items", pa.string()),
            ("institution", pa.string()),
            ("scraped_date", pa.string()),
            ("web_source", pa.string()),
            ("match_score", pa.int64()),
            ("ai_rationale", pa.string()),
            ("deep_checked", pa.string()),
            ("status", pa.string()),
            ("archived", pa.int64()),
            ("raw_hash", pa.string()),
            ("notes", pa.string()),
            ("created_at", pa.string()),
            ("updated_at", pa.string()),
        ]
    ),
    "evaluations": pa.schema(
        [
            ("id", pa.int64()),
            ("canonical_key", pa.string()),
            ("evaluator", pa.string()),
            ("match_score", pa.int64()),
            ("category", pa.string()),
            ("deadline", pa.string()),
            ("funding", pa.string()),
            ("ai_rationale", pa.string()),
            ("action_items", pa.string()),
            ("raw_hash", pa.string()),
            ("raw_json", pa.string()),
            ("model_name", pa.string()),
            ("evaluated_at", pa.string()),
        ]
    ),
    "ingest_queue": pa.schema(
        [
            ("id", pa.int64()),
            ("canonical_key", pa.string()),
            ("item_hash", pa.string()),
            ("link", pa.string()),
            ("url", pa.string()),
            ("canonical_url", pa.string()),
            ("title", pa.string()),
            ("source", pa.string()),
            ("payload_json", pa.string()),
            ("status", pa.string()),
            ("attempts", pa.int64()),
            ("leased_by", pa.string()),
            ("leased_at", pa.string()),
            ("lease_owner", pa.string()),
            ("lease_expires_at", pa.string()),
            ("last_error", pa.string()),
            ("created_at", pa.string()),
            ("updated_at", pa.string()),
        ]
    ),
    "sources": pa.schema(
        [
            ("key", pa.string()),
            ("name", pa.string()),
            ("origin_type", pa.string()),
            ("mode", pa.string()),
            ("base_url", pa.string()),
            ("enabled", pa.int64()),
            ("is_aggregator_host", pa.int64()),
            ("overlap_rate", pa.float64()),
            ("duplicate_of", pa.string()),
            ("unique_qualified_yield", pa.int64()),
            ("median_lag_days", pa.float64()),
            ("notes", pa.string()),
            ("config_json", pa.string()),
            ("updated_at", pa.string()),
        ]
    ),
    "source_observations": pa.schema(
        [
            ("id", pa.int64()),
            ("canonical_key", pa.string()),
            ("source_key", pa.string()),
            ("source_name", pa.string()),
            ("source_url", pa.string()),
            ("official_url", pa.string()),
            ("published_at", pa.string()),
            ("observed_at", pa.string()),
        ]
    ),
    "processed_hashes": pa.schema(
        [
            ("hash", pa.string()),
            ("status", pa.string()),
            ("reason", pa.string()),
            ("created_at", pa.string()),
            ("updated_at", pa.string()),
        ]
    ),
    "suppressed_hashes": pa.schema(
        [
            ("hash", pa.string()),
            ("canonical_key", pa.string()),
            ("reason", pa.string()),
            ("created_at", pa.string()),
        ]
    ),
}


def resolve_lake_dir(lake_dir: str | Path | None = None) -> Path:
    """Resolve the Parquet lake directory, defaulting to <PROJECT_ROOT>/data/lake."""
    if lake_dir is not None and str(lake_dir).strip():
        return Path(lake_dir)
    return Path(config.BASE_DIR) / "data" / "lake"


def _coerce_value(val: Any, arrow_type: pa.DataType) -> Any:
    if val is None:
        return None
    if pa.types.is_int64(arrow_type):
        if isinstance(val, bool):
            return int(val)
        if isinstance(val, int):
            return val
        if isinstance(val, float):
            return int(round(val))
        s = str(val).strip()
        if not s:
            return None
        try:
            return int(round(float(s)))
        except ValueError:
            return None
    if pa.types.is_float64(arrow_type):
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return float(val)
        s = str(val).strip()
        if not s:
            return None
        try:
            return float(s)
        except ValueError:
            return None
    return str(val)


def _row_to_dict(row: sqlite3.Row, schema: pa.Schema) -> dict[str, Any]:
    keys = set(row.keys())
    return {
        field.name: _coerce_value(row[field.name] if field.name in keys else None, field.type)
        for field in schema
    }


def _write_parquet_atomic(table: pa.Table, final_path: Path) -> None:
    lake_dir = final_path.parent
    table_name = final_path.stem
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=lake_dir,
            prefix=f".{table_name}_",
            suffix=".parquet.tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
        pq.write_table(table, tmp_path)
        os.replace(tmp_path, final_path)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def export_parquet_lake(
    db_path: str | None = None,
    lake_dir: str | Path | None = None,
) -> dict[str, int]:
    """Export all analytical SQLite tables to Parquet files atomically."""
    target_db = core_store.get_db_path(db_path)
    if target_db != ":memory:" and not os.path.exists(target_db):
        core_store.init_store(target_db)

    target_lake = resolve_lake_dir(lake_dir)
    target_lake.mkdir(parents=True, exist_ok=True)

    if target_db == ":memory:":
        conn = sqlite3.connect(":memory:", timeout=30.0, isolation_level=None)
    else:
        db_uri = f"{Path(target_db).resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(db_uri, uri=True, timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON;")
    conn.execute("PRAGMA busy_timeout=30000;")

    snapshot_tables: list[tuple[str, pa.Table]] = []
    try:
        conn.execute("BEGIN DEFERRED")
        existing_tables = {
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        for table_name in ANALYTICAL_TABLES:
            schema = _TABLE_SCHEMAS[table_name]
            if table_name not in existing_tables:
                py_rows: list[dict[str, Any]] = []
            else:
                table_cols = {
                    str(r["name"])
                    for r in conn.execute(f"PRAGMA table_info({table_name})").fetchall()
                }
                select_cols = [col for col in schema.names if col in table_cols]
                if select_cols:
                    col_list = ", ".join(select_cols)
                    rows = conn.execute(f"SELECT {col_list} FROM {table_name}").fetchall()
                    py_rows = [_row_to_dict(row, schema) for row in rows]
                else:
                    py_rows = []
            pa_table = pa.Table.from_pylist(py_rows, schema=schema)
            snapshot_tables.append((table_name, pa_table))
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        conn.close()

    counts: dict[str, int] = {}
    for table_name, pa_table in snapshot_tables:
        _write_parquet_atomic(pa_table, target_lake / f"{table_name}.parquet")
        counts[table_name] = pa_table.num_rows

    return counts
