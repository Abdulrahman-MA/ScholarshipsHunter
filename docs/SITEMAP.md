# Documentation Sitemap

Index of repository documentation, architecture plans, reports, and package guides.

| Document | Role | Status |
| :--- | :--- | :--- |
| [README.md](../README.md) | Project overview, SQLite/Parquet/DuckDB architecture, modular pipeline & CLI, quickstart, Excel schema | Active |
| [GEMINI.md](../GEMINI.md) | Workspace privacy invariants, API key rules, and SQLite/lock concurrency rules | Active |
| [pyproject.toml](../pyproject.toml) | Project dependencies, `dev` group, `pytest` configuration, and `ruff` lint rules (`[tool.ruff.lint]`) | Active |
| [.github/workflows/ci.yml](../.github/workflows/ci.yml) | GitHub Actions CI (`uv sync --frozen --dev --python 3.12`, `ruff check .`, `pytest -q`) | Active |
| [docs/design/desktop-api.md](design/desktop-api.md) | JS <-> Python bridge contract, SQLite canonical backing, HTTP preview hardening, and task keys | Active |
| [docs/plans/2026-11-03-scholarships-hunter-master-implementation-plan.md](plans/2026-11-03-scholarships-hunter-master-implementation-plan.md) | Multi-phase master architecture and migration plan (Phases 0, 1 & 2 / Epics E, A & B complete) | Active / Reference |
| [docs/roadmap/issues.md](roadmap/issues.md) | In-repo issue checklist across Phases 0-5 (Phases 0, 1 & 2 / Epics E, A & B marked done) | Active |
| [docs/reports/phase-0-baseline-report.md](reports/phase-0-baseline-report.md) | Phase 0.2 live baseline telemetry, I/O & DuckDB latencies, and per-source yield report | Report |
| [docs/reports/epic-b-provenance-report.md](reports/epic-b-provenance-report.md) | Baseline B1 provenance audit, B2 pruning decision, and B3 upstream backfill registry | Report |
| [src/README.md](../src/README.md) | Package map for `src/` entrypoints and subpackages | Active |
| [src/cli.py](../src/cli.py) | Unified CLI entrypoint (`ingest`, `evaluate`, `export`, `run-all`, `clean`, `analytics`, `sources`, `baseline`, `desktop`) | Active |
| [src/telemetry.py](../src/telemetry.py) | JSONL `RunRecorder` (`data/telemetry/runs.jsonl`) and live baseline measurement/report builder | Active |
| [src/core/README.md](../src/core/README.md) | Core modules: config, store, queue_store, http_client, dates, matcher, exporter, portal_sources | Active |
| [src/store/schema.sql](../src/store/schema.sql) | Canonical 11-table SQLite WAL DDL (`src/store/` package: `migrate`, `writer`, `identity`, `queue`, `import_excel`, `export_excel`) | Active |
| [src/analytics/cli.py](../src/analytics/cli.py) | Parquet lake builder (`data/lake/`) and DuckDB SQL marts CLI (`build`, `funnel`, `scores`, `deadlines`, `dups`) | Active |
| [src/sources/cli.py](../src/sources/cli.py) | Source registry, B1 provenance audit, B2 pruning policy, and B3 upstream backfill CLI | Active |
| [src/desktop/README.md](../src/desktop/README.md) | Desktop UI server, pywebview bridge, TaskManager runner, key checker, tracker queries | Active |
| [src/scrapers/README.md](../src/scrapers/README.md) | Multi-source scraper modules, arguments, and ingestion targets | Active |
| [src/utils/README.md](../src/utils/README.md) | Maintenance, evaluation, login preload, daily runner, and DB reconciliation utilities | Active |
