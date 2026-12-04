# Documentation Sitemap

Index of repository documentation, architecture plans, reports, and package guides.

| Document | Role | Status |
| :--- | :--- | :--- |
| [README.md](../README.md) | Project overview, SQLite/Parquet/DuckDB architecture, modular pipeline & CLI, quickstart, Excel schema | Active |
| [GEMINI.md](../GEMINI.md) | Workspace privacy invariants, API key rules, and SQLite/lock concurrency rules | Active |
| [pyproject.toml](../pyproject.toml) | Project dependencies, `dev` group, `pytest` configuration, and `ruff` lint rules (`[tool.ruff.lint]`) | Active |
| [.github/workflows/ci.yml](../.github/workflows/ci.yml) | GitHub Actions CI (`uv sync --frozen --dev --python 3.12`, `ruff check .`, `pytest -q`) | Active |
| [docs/design/desktop-api.md](design/desktop-api.md) | JS <-> Python bridge contract, SQLite canonical backing, HTTP preview hardening, and task keys | Active |
| [docs/plans/2026-11-03-scholarships-hunter-master-implementation-plan.md](plans/2026-11-03-scholarships-hunter-master-implementation-plan.md) | Multi-phase master architecture and migration plan (Phases 0-4 / Epics E, A, B, C & D complete) | Active / Reference |
| [docs/roadmap/issues.md](roadmap/issues.md) | In-repo issue checklist across Phases 0-5 (Phases 0-4 / Epics E, A, B, C & D marked done) | Active |
| [docs/reports/phase-0-baseline-report.md](reports/phase-0-baseline-report.md) | Phase 0.2 live baseline telemetry, I/O & DuckDB latencies, and per-source yield report | Report |
| [docs/reports/epic-b-provenance-report.md](reports/epic-b-provenance-report.md) | Baseline B1 provenance audit, B2 pruning decision, and B3 upstream backfill registry | Report |
| [docs/reports/epic-c-eval-report.md](reports/epic-c-eval-report.md) | Epic C gold-set evaluation report (300-item frozen `gold_v1`, 0.00% Green FNR, 35.62% cost reduction) | Report |
| [docs/reports/epic-d-assistants-report.md](reports/epic-d-assistants-report.md) | Epic D verification report (D1 DuckDB/Parquet embeddings over 1,056 items & near-dups, D2 YAML rubric review, D3 multi-profile applier & ICS export) | Report |
| [config/models.yaml](../config/models.yaml) | Model registry, System-1 probability thresholds, fast/strong extractor pools, and stage routing | Active |
| [data/gold/gold_v1.manifest.json](../data/gold/gold_v1.manifest.json) | Frozen 300-item stratified gold-set manifest (SHA-256 + Green/Yellow/Red & 19-source strata) | Active |
| [src/README.md](../src/README.md) | Package map for `src/` entrypoints and subpackages | Active |
| [src/cli.py](../src/cli.py) | Unified CLI entrypoint (`ingest`, `evaluate`, `export`, `run-all`, `clean`, `analytics`, `sources`, `ai`, `assist`, `baseline`, `desktop`) | Active |
| [src/telemetry.py](../src/telemetry.py) | JSONL `RunRecorder` (`data/telemetry/runs.jsonl`) and live baseline measurement/report builder | Active |
| [src/core/README.md](../src/core/README.md) | Core modules: config, store, queue_store, http_client, dates, matcher, exporter, portal_sources | Active |
| [src/store/schema.sql](../src/store/schema.sql) | Canonical 11-table SQLite WAL DDL (`src/store/` package: `migrate`, `writer`, `identity`, `queue`, `import_excel`, `export_excel`) | Active |
| [src/analytics/cli.py](../src/analytics/cli.py) | Parquet lake builder (`data/lake/`) and DuckDB SQL marts CLI (`build`, `funnel`, `scores`, `deadlines`, `dups`) | Active |
| [src/sources/cli.py](../src/sources/cli.py) | Source registry, B1 provenance audit, B2 pruning policy, and B3 upstream backfill CLI | Active |
| [src/ai/cli.py](../src/ai/cli.py) | System-1 `DecisionGate`, model registry health, gold-set eval, and DuckDB/Parquet embeddings CLI (`build-gold`, `eval-gold`, `health`, `decide`, `models`, `embed-build`, `search`, `near-dups`) | Active |
| [src/assist/cli.py](../src/assist/cli.py) | Paper/SOP YAML rubric review, multi-profile config loader, readiness checklists, and RFC 5545 ICS deadline export CLI (`rubrics`, `review`, `profiles`, `checklist`, `ics`) | Active |
| [src/desktop/README.md](../src/desktop/README.md) | Desktop UI server, pywebview bridge, TaskManager runner, key checker, tracker queries | Active |
| [src/scrapers/README.md](../src/scrapers/README.md) | Multi-source scraper modules, arguments, and ingestion targets | Active |
| [src/utils/README.md](../src/utils/README.md) | Maintenance, evaluation, login preload, daily runner, and DB reconciliation utilities | Active |
