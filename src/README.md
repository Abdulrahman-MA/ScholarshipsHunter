# `src` — ScholarshipsHunter Application Blueprint

## Purpose
Top-level source tree for ScholarshipsHunter: modular 5-stage ingestion/hydration/evaluation/persistence/export pipeline (`src/pipeline/`), unified CLI (`src/cli.py`), JSONL run telemetry & live baseline benchmarking (`src/telemetry.py`), System-1 gating, tiered extraction & Parquet/DuckDB semantic embeddings (`src/ai/`), local paper/SOP review, applicant profiles, readiness checklists & ICS export (`src/assist/`), direct upstream backfill & source provenance/pruning, leased queueing, canonical SQLite WAL storage + Excel projection, Parquet/DuckDB analytics, lifecycle maintenance utilities, and the local desktop/browser UI.

## Child Subsystem Contracts
| Subsystem | Contract | Responsibility |
| --- | --- | --- |
| `src/ai/` | [ai/README.md](ai/README.md) | Model registry & health checks (`config/models.yaml`, `registry.py`), shared prompt builder (`prompts.py`), System-1 `DecisionGate` (`decisions.py`), fast/strong tiered extraction (`extract.py`), Parquet/DuckDB semantic embeddings & near-duplicate detection (`embed.py`), frozen SHA-256 gold harness (`gold.py`), and `python -m src.ai` CLI (`cli.py`). |
| `src/assist/` | [assist/README.md](assist/README.md) | Zero-network paper/SOP rubric review & verbatim claim verification (`review.py`, `rubrics/*.yaml`), credential-safe YAML/SQLite applicant profiles (`profiles.py`, `config/profiles/*.yaml`), read-only application readiness checklists & RFC 5545 ICS deadline export (`applier.py`), and `python -m src.assist` CLI (`cli.py`). |
| `src/pipeline/` | [pipeline/README.md](pipeline/README.md) | Modular 5-stage pipeline (`ingest.py`, `hydrate.py`, `evaluate.py`, `persist.py`, `export.py`) orchestrating async scrapers, `<75`-word webpage hydration, locked LLM backlog evaluation + DLQ handling, Excel/SQLite persistence + hash ack, and Parquet lake export. |
| `src/store/` | [store/README.md](store/README.md) | Canonical SQLite WAL schema & versioned migrations (`migrate.py`), identity/legacy hash aliases (`identity.py`), leased `ingest_queue` (`queue.py`), single-write-boundary mutations (`writer.py`), and lossless Excel import/projection CLIs (`import_excel.py`, `export_excel.py`). |
| `src/analytics/` | [analytics/README.md](analytics/README.md) | Atomic Parquet lake export (`build_marts.py`) and in-memory DuckDB marts (`duck.py`, `cli.py`) for source funnels, score brackets, deadline urgency, and duplication/queue telemetry. |
| `src/sources/` | [sources/README.md](sources/README.md) | Unified source registry & pruning policy (`registry.py`), B1 read-only provenance/overlap audits (`provenance.py`), B3 direct upstream adapters (`inspirehep_json`, `smartrecruiters_json`, `direct_html_index` in `backfill.py`), and `python -m src.sources` CLI (`cli.py`). |
| `src/core/` | [core/README.md](core/README.md) | Environment config, date parsing/normalization, SSRF-safe HTTP & HTML extraction, Groq/Gemini/Ollama scoring (`OpportunityExtraction`), `portal_sources` facade, PID file locks, SQLite WAL store/queue facades (`store.py`, `queue_store.py`), and Excel projection/export (`exporter.py`). |
| `src/desktop/` | [desktop/README.md](desktop/README.md) | `pywebview` desktop window (`python -m src.desktop`), token-authenticated loopback HTTP preview (`--serve`), 19-task runner (`TaskManager`), API key health probes, tracker/queue overview & status updates, and `ui/` 5-view frontend. |
| `src/scrapers/` | [scrapers/README.md](scrapers/README.md) | Source harvesters: deterministic direct exporters (`catchthatscholarship.py`, `gradschoolshopper.py`), hybrid direct/queue (`opportunitygenie.py`), WP REST/sitemap/RSS/upstream/seed spider (`portal_feeds.py`, `scholarshipscorner.py`), HTML table (`hussainsilat.py`), and Playwright Stealth scrapers (`profellow.py`, `mastersportal.py`, `wemakescholars.py`). |
| `src/utils/` | [utils/README.md](utils/README.md) | Tracker cleaning & row status transitions via `src/store` (`clean_excel.py`), 3-step daily sweep (`daily_runner.py`), live-URL deep re-evaluation (`deep_evaluator.py`), interactive portal login (`manual_login.py`), single-URL manual evaluation (`manual_url_evaluator.py`), and hash/DB reconciliation (`reconcile_db.py`). |

## Top-Level Modules & Entrypoints

### `src/cli.py` — Unified CLI (`python -m src.cli`)
Wraps every invocation in `telemetry.RunRecorder(f"cli:{command}")` and dispatches 11 subcommands:
- `ingest [--sources S] [--timeout N]`: Runs Stage 1 concurrent scraping via `src.pipeline.ingest.run_ingest`.
- `evaluate [--limit N] [--mode backlog|portals] [--sleep S] [--tiered]`: Optionally harvests `portal_feeds` (`--mode portals`) and runs Stage 3 `src.pipeline.evaluate.evaluate_backlog` (passing `use_decision_gate=True` when `--tiered` is set).
- `export [--output PATH] [--db PATH] [--lake] [--lake-dir PATH]`: Runs Stage 5 `src.pipeline.export.run_export` (Excel projection + optional Parquet lake).
- `run-all [--sources S] [--skip-eval] [--limit N] [--tiered] [--lake]`: Executes `ingest` -> conditional `evaluate` (when `has_ai_backend()`, forwarding `--tiered`) -> optional `export --lake`.
- `clean [--auto] [--keep-expired] [--keep-red] [--keep-done] [--excel PATH]`: Runs `src.utils.clean_excel.clean_tracker` (or `src.store.writer.clean_store` when no tracker/opportunities exist).
- `analytics ...`, `sources ...`, `ai ...`, `assist ...`, `desktop ...`: Forwards remaining arguments to `src.analytics.cli.main`, `src.sources.cli.main`, `src.ai.cli.main`, `src.assist.cli.main`, and `src.desktop.__main__.main`.
- `baseline [--db PATH] [--output PATH] [--telemetry PATH] [--no-lake] [--no-excel] [--json]`: Runs non-destructive `telemetry.measure_live_baseline` (or `write_baseline_report`) and prints Markdown or JSON.

### `src/telemetry.py` — JSONL Run Telemetry & Live Baseline
- **Telemetry Log (`data/telemetry/runs.jsonl`):** `resolve_telemetry_path()` resolves explicit path > `HUNTER_TELEMETRY_FILE` > `data/telemetry/runs.jsonl`.
- **Collector (`RunRecorder` & Context Helpers):** Thread-safe, `contextvars`-scoped collector (`current_recorder()`) recording stage timings (`record_stage`), LLM call latency/tokens (`record_llm_call`), Excel projection I/O (`record_excel_io`), and per-source yield (`record_source_yield`), flushing one aggregate JSON line on exit.
- **Instrumentation Points:** `src/cli.py`, `src/main.py`, `run_all.py`, `src/pipeline/*` (stage & source metrics), `src/core/matcher.py` and `src/ai/` (`decisions.py`, `extract.py` LLM call timing/tokens), `src/store/export_excel.py` (`record_excel_io`), and `src/utils/daily_runner.py` (`RunRecorder("daily")` + per-step stages).
- **Non-Destructive Baseline (`measure_live_baseline`):** Measures SQLite counts/read latency, temporary Excel projection latency/size, temporary Parquet build + DuckDB `mart_source_funnel` latency, per-source yield, and JSONL telemetry totals; rendered via `render_baseline_markdown` / `write_baseline_report` with zero PII.

### `src/main.py` — Backward-Compatible Backlog & Portal Entrypoint
- **CLI:** `python src/main.py [--mode backlog|portals] [--limit N]`
- Wraps execution in `telemetry.RunRecorder(f"main:{args.mode}")`, invokes `src/scrapers/portal_feeds.py --portal all --pages 2 --include-seeds --no-eval` when `--mode portals`, and delegates backlog evaluation (locking, `<10`-word / duplicate / expired filtering, `<75`-word hydration, batch flush every `5` items, and DLQ routing) to `src.pipeline.evaluate.evaluate_backlog` while preserving module-level helper shims (`_is_aggregator_url`, `_enrich_application_link`, `_collect_msg_keys`, `_flush_evaluated`).

## High-Level Dataflow
```text
  [src/cli.py] / [../run_all.py] / [src/main.py]  ──▶  [src/telemetry.py] (data/telemetry/runs.jsonl)
         │
         ▼
  [1. pipeline/ingest.py] (src/scrapers/*) ──(direct match)──────────────────────┐
         │                                                                       ▼
   (needs LLM eval)                                                     [core/exporter.py]
         │                                                                       │
         ▼                                                                       ▼
  scraped_backlog.json / ingest_queue ──▶ [2-4. hydrate -> evaluate -> persist] ──▶ [src/store/writer.py] (SQLite WAL)
                                               │                                         │               │
                                      (permanent error)                                  ▼               ▼
                                               ▼                                [scholarships_      [5. export.py /
                                      dead_letter_queue.jsonl                    tracker.xlsx]       src/analytics/]
                                                                                         ▲
  [src/desktop/] & [src/sources/provenance.py] ◀─────────────── via store ───────────────┘
```

## Related Repository Entrypoints
- Async multi-scraper + backlog orchestrator (delegates to `pipeline.ingest.run_ingest`, `pipeline.evaluate.has_ai_backend`, `src/main.py --mode backlog`, and `telemetry.RunRecorder("run_all")`): [../run_all.py](../run_all.py)
- Automated test suite directory: [../tests/](../tests/) (`283` offline tests across `11` suites: `test_core_pipeline.py`, `test_desktop.py`, `test_desktop_live.py`, `test_epic_a_platform.py`, `test_epic_b_sources.py`, `test_epic_c_ai_tiering.py`, `test_epic_d_assistants.py`, `test_phase0_foundation.py`, `test_portal_harvester.py`, `test_post_phase4_hardening.py`, `test_store_and_hardening.py`)

## Verification Command
```powershell
.venv\Scripts\python.exe -m pytest -v
```
