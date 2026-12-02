# `src/analytics` — Parquet Lake Builder & DuckDB Analytical Marts

## Purpose
Exports canonical SQLite WAL tables into an atomic Parquet lake and executes in-memory DuckDB analytical marts (Epic A) for source funnels, score distributions, deadline urgency, and cross-source duplication/queue telemetry.

## File Inventory & Public Contracts

| File | Public APIs / Entrypoints | Inputs / Outputs | Side Effects |
| --- | --- | --- | --- |
| `__init__.py` | Re-exports `ANALYTICAL_TABLES`, `export_parquet_lake`, `resolve_lake_dir`, `mart_source_funnel`, `mart_score_distribution`, `mart_deadline_calendar`, `mart_dup_rate` | Public Python API for lake export and DuckDB mart queries. | None on import. |
| `__main__.py` | Module entrypoint (`python -m src.analytics`) | Forwards CLI execution to `cli.main()`. | Same as `cli.py`. |
| `build_marts.py` | `ANALYTICAL_TABLES` (7 tables)<br>`resolve_lake_dir(lake_dir=None) -> Path`<br>`export_parquet_lake(db_path=None, lake_dir=None) -> dict[str, int]` | Exports `opportunities`, `evaluations`, `ingest_queue`, `sources`, `source_observations`, `processed_hashes`, `suppressed_hashes` to PyArrow tables using fixed `_TABLE_SCHEMAS`; returns `{table: row_count}`. | Ensures SQLite store init via `core_store.init_store` and atomically writes `data/lake/<table>.parquet` via `.tmp` + `os.replace`. |
| `duck.py` | `mart_source_funnel(lake_dir=None) -> list[dict]`<br>`mart_score_distribution(lake_dir=None) -> list[dict]`<br>`mart_deadline_calendar(lake_dir=None, today=None) -> list[dict]`<br>`mart_dup_rate(lake_dir=None) -> list[dict]` | Opens `:memory:` DuckDB over `*.parquet` views; computes per-source funnel metrics, score buckets (`90-100` to `<50`), active deadline buckets (`overdue`, `due_7d`, `due_30d`, `due_later`, `rolling`, `unparsed`), and per-source observation/suppression/queue counts. | Read-only Parquet scans in `:memory:` DuckDB; raises `FileNotFoundError` if `opportunities.parquet` is missing. |
| `cli.py` | `build_parser()`, `main(argv=None) -> int`<br>CLI: `python -m src.analytics <build\|funnel\|scores\|deadlines\|dups> [--lake-dir PATH] [--json] ...` | Subcommands `build [--db PATH]`, `funnel`, `scores`, `deadlines [--today YYYY-MM-DD]`, `dups`; formats output as Markdown tables or JSON (`--json`). | Writes Parquet lake on `build`; read-only stdout reporting for mart queries. |

## Key Invariants
1. **Schema-Enforced Atomic Lake Snapshots:** `export_parquet_lake` coerces SQLite values to explicit Arrow schemas (`_TABLE_SCHEMAS`) and swaps each `<table>.parquet` atomically via `.tmp` + `os.replace`.
2. **Read-Only Analytical Isolation:** `duck.py` never writes to SQLite or Excel; all marts run in ephemeral `:memory:` DuckDB connections over exported Parquet files.
3. **Graceful Partial-Lake Fallback:** `mart_dup_rate` requires `opportunities.parquet` and substitutes empty typed queries if `sources`, `source_observations`, `ingest_queue`, or `suppressed_hashes` Parquet files are absent.

## Verification Command
```powershell
.venv\Scripts\python.exe -m pytest -v
```
