# ScholarshipsHunter — Master Implementation Plan

> **Status:** Active implementation — **Phases 0, 1, and 2 (`Epic E` Foundations, `Epic A` Data Platform, and `Epic B` Source Consolidation) are complete**. Phases 3–5 remain open under `#31`.
>
> **Companion docs:** [Issue index](../roadmap/issues.md) · [Desktop API contract](../design/desktop-api.md) · [Phase 0 baseline report](../reports/phase-0-baseline-report.md) · [Epic B provenance report](../reports/epic-b-provenance-report.md)

## Objectives, Cost / Quota, Timeline & Impact

* **Objectives (plain English):** Turn a single-user scholarship scraper and Excel sheet into a reliable, measurable opportunity platform. Every scraped listing is stored once in a transactional database, scored cheaply by small decision models before calling expensive large language models, audited to remove redundant blog aggregators, searchable by meaning for application assistance, and analyzed for deadline and reopening patterns — while keeping the existing desktop app and Excel workbook working cleanly throughout the transition.
* **Architecture in one paragraph:** One transactional SQLite WAL store (`data/processed_history.db`, Postgres-portable schema) holds opportunities, append-only evaluations, deduplication/suppression hashes, and the ingest queue; one writer module (`src/core/store.py`, maturing into `src/store/`) owns canonical writes; DuckDB reads derived Parquet exports for analytics and research; the Excel workbook (`scholarships_tracker.xlsx`) and the desktop app (`src/desktop/`) act as synchronized views/projections over that store; scrapers enqueue work instead of rewriting shared JSON directly; and AI evaluation becomes a two-speed pipeline (calibrated System-1 decision models → generative extraction only for survivors) gated by a frozen gold set.
* **Cost / Quota:**
  * *Phases 0–2:* **\$0 additional infrastructure cost.** Uses local SQLite WAL, local DuckDB/Parquet, existing free/tiered Groq (`GROQ_API_KEYS`) and Gemini (`GEMINI_API_KEYS`) pools, and existing GitHub Actions runner minutes.
  * *Phases 3–5:* **AI spend and local compute budgets are gated on Phase 0.2 baseline telemetry.** Exact Groq/Gemini token budgets, Laya/Kev local inference latency targets, and any optional hosted Jev API spend are grounded in `0.2` measurements (`src/telemetry.py`, `docs/reports/phase-0-baseline-report.md`).
* **Timeline:** Incremental, phase-gated delivery (Phase 0 foundations → Phase 1 data platform & DuckDB marts → Phase 2 portal consolidation → Phase 3 System-1 tiering → Phase 4 embeddings & assistants → Phase 5 experimental forecasting). No phase starts its cutover until the prior phase's exit checks pass.
* **Impact:**
  * *Delivered already:* Completed **Phase 0 Foundations (`Epic E`)** (`pyproject.toml`, `uv.lock`, `ruff` lint + `.github/workflows/ci.yml`, `src/telemetry.py` JSONL `RunRecorder` + live baseline report, modular `src/pipeline/` + unified `src/cli.py`, truthful exits, and desktop UI `#32`), **Phase 1 Data Platform (`Epic A`)** (11-table versioned SQLite WAL schema, pure Excel projection, Parquet lake + DuckDB marts, unified identity, and leased `ingest_queue`), and **Phase 2 Source Consolidation (`Epic B`)** (baseline provenance audit across 967 opportunities, registry-driven pruning policy & dynamic `_is_aggregator_url()`, and 5 upstream direct sources).
  * *Remaining platform impact:* Major token/latency savings via System-1 pre-filtering (`Phase 3`), multi-profile application checklists (`Phase 4`), and calibrated deadline/reopening forecasts (`Phase 5`).

---

## 1. Verified starting point (Phases 0–2 complete)

Everything below was verified directly against the checked-out repository (building on baseline `41cc78b` and re-baseline `a4d82bd` through Phase 0 completion).

### 1.1 Implemented since baseline `41cc78b` (Epics E, A & B)

| ID | Implemented capability | Verified evidence |
| :-- | :--- | :--- |
| **I1** | **Canonical SQLite WAL store & versioned schema (`A1`):** 11 canonical tables (`schema_migrations`, `opportunities`, `evaluations`, `ingest_queue`, `processed_hashes`, `suppressed_hashes`, `sources`, `source_observations`, `raw_documents`, `profiles`, `applications`) with idempotent migrations. | `src/store/schema.sql`, `src/store/migrate.py`, `src/core/store.py` |
| **I2** | **Lossless multi-sheet Excel/CSV importer (`A2`):** idempotent CLI importer with `--dry-run` and `legacy_import` evaluation rows. | `src/store/import_excel.py` |
| **I3** | **Pure Excel projection & unified writer (`A3`):** retired direct Excel read-modify-write loops in `exporter.py`, `clean_excel.py`, `deep_evaluator.py`, and `desktop/tracker.py` so mutations write to SQLite first and project via `export_excel.py` / `store.project_to_excel()`. | `src/store/writer.py`, `src/store/export_excel.py`, `src/core/exporter.py`, `src/utils/clean_excel.py`, `src/utils/deep_evaluator.py` |
| **I4** | **Parquet lake & DuckDB analytical marts (`A4`):** atomic Parquet exports to `data/lake/` (`967` opportunities, `3,312` evaluations, `9,017` processed hashes, `4,524` suppressed hashes) and SQL marts `mart_source_funnel`, `mart_score_distribution`, `mart_deadline_calendar`, `mart_dup_rate`. | `src/analytics/build_marts.py`, `src/analytics/duck.py`, `src/analytics/cli.py` |
| **I5** | **Consolidated identity & leased SQLite `ingest_queue` (`A5`, `E1`):** unified `[GS]`/`[GSS]`/`[HS]`/`[CS]`/`[CTS]`/`[OG]` URL/title alias heuristics out of `reconcile_db.py` & `clean_excel.py`; multi-process leased `ingest_queue` verified by 3-process × 50-item = 150-row zero-duplicate test. | `src/store/identity.py`, `src/store/queue.py`, `src/utils/reconcile_db.py` |
| **I6** | **Source provenance audit & registry pruning (`B1`, `B2`):** baseline provenance audit across `967` opportunities, `816` direct-source items, and `8` seed links; `data/portal_sources.json` provenance metadata; dynamic `_is_aggregator_url()` via `portal_sources.get_aggregator_hosts()`; automated `prune --apply` policy. | `src/sources/provenance.py`, `src/sources/registry.py`, `src/core/portal_sources.py`, `src/main.py`, [epic-b-provenance-report.md](../reports/epic-b-provenance-report.md) |
| **I7** | **Upstream direct backfill & desktop tasks (`B3`):** added 5 upstream direct sources (`inspirehep`, `cern_careers`, `ictp`, `daad`, `euraxess`) with `source_observations` tracking plus `source_provenance` & `upstream_backfill` desktop tasks. | `src/sources/backfill.py`, `src/sources/cli.py`, `src/scrapers/portal_feeds.py`, `src/desktop/runner.py` |
| **I8** | **Hardened locks, deterministic dates, desktop UI, truthful exits & offline tests (`E3`, `#32`):** PID file locks, ISO `dates.py`, pywebview + loopback HTTP UI, `run_all.py`/`daily_runner.py` exit propagation, and **8 offline pytest suites (`218` tests)** including `test_phase0_foundation.py`, `test_epic_a_platform.py`, and `test_epic_b_sources.py`. | `src/core/queue_store.py`, `src/core/dates.py`, `src/desktop/`, `run_all.py`, `src/utils/daily_runner.py`, `tests/` |
| **I9** | **Reproducible env/CI, baseline telemetry & modular pipeline (`0.1`, `0.2`, `E2`):** `pyproject.toml`, `uv.lock` (`!uv.lock` in `.gitignore`), `[tool.ruff.lint]` (`ruff check .` 0 errors), `.github/workflows/ci.yml` (`uv sync --frozen --dev --python 3.12`, `ruff check .`, `pytest -q`); `src/telemetry.py` JSONL `RunRecorder` (`data/telemetry/runs.jsonl`), LLM & Excel IO instrumentation, and [phase-0-baseline-report.md](../reports/phase-0-baseline-report.md); modular `src/pipeline/` (`ingest.py`, `hydrate.py`, `evaluate.py`, `persist.py`, `export.py`) + unified `src/cli.py` preserving `HunterMenu.bat`, `HunterApp.bat`, and `RunDaily.bat`. | `pyproject.toml`, `uv.lock`, `.github/workflows/ci.yml`, `src/telemetry.py`, `src/pipeline/`, `src/cli.py`, [phase-0-baseline-report.md](../reports/phase-0-baseline-report.md) |

### 1.2 Remaining gaps & structural debt

| ID | Remaining gap | Verified evidence |
| :-- | :--- | :--- |
| **G9** | **Single-speed 120B/Gemini evaluation & hardcoded profile:** `config.APPLICANT_PROFILE` is a string constant; `matcher.py` sends every item (after a 10-word check) to `openai/gpt-oss-120b` / Gemini with a `1.5 s` sleep and no calibrated System-1 gate or gold set (`C1–C4`, `D1–D3`, `F1–F4`). | `src/core/config.py:24-43`, `src/core/matcher.py:121-257` |

**What this state enables:** With **Phase 0 (`Epic E`)**, **Phase 1 (`Epic A`)**, and **Phase 2 (`Epic B`)** complete and verified by 218 offline tests across 8 suites, Phase 3 (`C1–C4`) can build directly on the baseline telemetry, unified CLI, 11-table SQLite WAL store, Parquet lake, and source provenance registry.

---

## 2. Storage topology and System-1 decision-model architecture

The project brief originally asked for "a db like duckdb for horizontal scaling". Stated plainly:

- **DuckDB is not a horizontal write-scale engine.** It is an embedded, single-process, columnar OLAP engine. Concurrent writers from multiple processes are not supported; it excels at scanning large tables, joining Parquet, and analytical queries.
- **Therefore the plan uses DuckDB where it is strong** — analytics, vector search (if selected in Phase 4), statistics, and experiment data — as a read layer over Parquet exported from the store, and keeps the transactional write path on SQLite (WAL) now with a Postgres-portable schema for the day concurrent writers must scale out.

**DECIDED (owner, 2026-11-03):** Go with the recommended topology — DuckDB as the analytical read layer over Parquet, a transactional store underneath with a Postgres-portable schema, and SQLite (WAL) as the initial writer (`src/core/store.py`). Revisit only if parallel scraper writes become the bottleneck; the migration path stays open because the schema avoids SQLite-only constructs.

### 2.1 Model tiering — resolved: these are System One *decision* models

The brief named "jev / kev / laya" for fast local/API analysis. They are a different species from generative LLMs:

| Model | What it is | Access | Size / context | Notes |
| :-- | :--- | :--- | :--- | :--- |
| **Jev** (TypeSafe AI) | Proprietary non-generative decision model. `POST /v1/systemone`, Bearer key, Python `typesafe-sdk` / Node `@typesafe-ai/sdk`; also resold on OpenRouter as `typesafe/jev-1.13`. | Hosted API (console.typesafe.ai keys); limited early access since 2026-09-15 | Hosted; strongest accuracy in the family | Reference implementation of the family's API and calibration semantics |
| **Kev** (jaredpalmer) | Open-weights "Jev-like" decision model family, Apache-2.0, base Qwen3.5/3.8. Same `/v1/systemone` surface, so TypeSafe's SDK drives a local server unchanged. Fine-tunable; ships fitted temperatures. | Local, no PyPI package (install from source); needs Python 3.12/3.13 (torch has no 3.14 wheels) | 0.8B / 4B / 9B / 27B; validated 8,192 tokens (27B: 65,536); CPU, CUDA, MLX | 0.8B runs on a laptop; 4B is the accuracy/speed sweet spot |
| **Laya** (Convai Innovations) | Apache-2.0 non-autoregressive decision model on ModernBERT-large (`421M`), multilingual sister checkpoint on mmBERT-base (`322M`). `pip install laya`; also on Ollama (`laya`), GGUF, HTTP/MCP/LangChain extras. | Local, trivial install | 421M EN (512 ctx) / 322M multilingual (1024, up to 8k); p50 ≈ 33 ms on a T4 | RLCD-trained against strictly proper scoring rules → calibrated probabilities by construction |

**Architectural correction:** System-1 models cannot simply replace generative extraction ("swap in a smaller generative model"), because they are non-generative. All three answer **typed questions about supplied text** — `bool` (yes/no), `choice` (multi-class), `score` (ordinal rating) — and return calibrated probabilities. They never generate free text, so they cannot extract a title, deadline, link, or action item. What they do well is the expensive gating half of the current work: *is this an opportunity, is it in the right field, is it fully funded, is an Egyptian national eligible, does the GPA bar clear, how urgent is it*. The pipeline therefore becomes:

```text
raw text ──► decision tier (Laya 421M / Kev-0.8B→4B / Jev API)
             typed questions + calibrated probabilities, ~30–500 ms
             │
             ├─ high-confidence reject                 ──► stored as rejected, no generative call
             ├─ high-confidence accept + needs fields  ──► generative tier (small → 120B) for extraction
             └─ probability inside uncertainty band    ──► escalate (Kev-9B/27B or Jev, then 120B)
```

This is the actual System-1 / System-2 split: cheap calibrated gating first, generative extraction only for survivors. Accuracy is verified on the frozen gold set (`C1`), never assumed — so the gold set must carry decision-tier labels, not just scores.

---

## 3. Canonical SQLite DDL, Excel mapping & Target layout

### 3.1 Live canonical DDL (`src/store/schema.sql` & `src/store/migrate.py`)

Initialized and migrated in `data/processed_history.db` (SQLite WAL, `busy_timeout=30000`, `foreign_keys=ON`) across **11 canonical tables**:

- **Core tracking & audit:** `schema_migrations`, `opportunities`, `evaluations` (including `raw_hash`, `raw_json`, `model_name`), `applications`
- **Queue & deduplication:** `ingest_queue` (with `item_hash`, `url`, `canonical_url`, `lease_owner`, `lease_expires_at`, `last_error`, `updated_at`), `processed_hashes`, `suppressed_hashes`
- **Source provenance & documents:** `sources`, `source_observations`, `raw_documents`, `profiles`

See [`src/store/schema.sql`](../../src/store/schema.sql) for the full Postgres-portable DDL and [`src/store/migrate.py`](../../src/store/migrate.py) for versioned migrations (`001_canonical_schema`, `002_legacy_column_backfill`).

### 3.2 `COLUMN_ORDER` → `opportunities` migration mapping

`src/core/exporter.py` (`COLUMN_ORDER`) and `src/core/store.py` (`_normalize_row_payload` / `_row_to_excel_dict`) map the 15 Excel columns to SQLite columns losslessly:

| Excel `COLUMN_ORDER` | SQLite `opportunities` column | Normalization / Notes |
| :-- | :-- | :--- |
| `Category` | `category` | `"Green"` (≥75), `"Yellow"` (50–74), `"Red"` (<50); inferred from `match_score` if blank |
| `Title` | `title` | Stripped text |
| `Type` | `opp_type` | E.g., `MSc`, `PhD`, `Internship`, `Short Course` |
| `Deadline` | `deadline` | Normalized via `dates.normalize_deadline()` → `YYYY-MM-DD`, `Rolling`, `Closed`, or `Unspecified` |
| `Funding` | `funding` | Stripped text |
| `Fields` | `fields` | Comma-joined eligible fields |
| `Link` | `link` | URL; drives `canonical_key` via `http_client.canonicalize_url()` (fallback `nolink::{title}::{institution}`) |
| `Action Items` | `action_items` | Stripped text |
| `Institution/Country` | `institution` | Stripped text |
| `Scraped Date` | `scraped_date` | Normalized via `dates.normalize_scraped_date()` → `YYYY-MM-DD` |
| `Web Source` | `web_source` | Source adapter / portal display name |
| `Match Score` | `match_score` | Clamped integer `0..100` (nullable `INTEGER`) |
| `AI Rationale` | `ai_rationale` | Stripped text |
| `Deep Checked` | `deep_checked` | `"Yes"`, error marker, or blank |
| `Status` | `status` | Defaults to `"Active"`; `"Done"` / `"Applied"` / `"Completed"` / `"Submitted"` set `archived = 1` |
| *(Sheet metadata)* | `canonical_key`, `archived`, `created_at`, `updated_at` | `archived = 0` for active sheet, `1` for `Archive_Done_Applied`; `evaluations` records `evaluator` (`excel_bootstrap`, `exporter`, `deep_evaluator`, `clean_excel`, `mark_row_status`) |

### 3.3 Target repository layout

```text
src/
  core/         config.py, dates.py, store.py, queue_store.py, exporter.py,
                http_client.py, matcher.py, portal_sources.py  (compatibility facades & shared clients)
  store/        schema.sql, migrate.py, writer.py, identity.py, queue.py,
                import_excel.py, export_excel.py                <- single canonical write path (Phase 1 DONE)
  sources/      registry.py, provenance.py, backfill.py, cli.py
                (+ data/portal_sources.json, data/seed_links.txt) <- provenance & backfill (Phase 2 DONE)
  scrapers/     portal_feeds.py, opportunitygenie.py, catchthatscholarship.py,
                gradschoolshopper.py, hussainsilat.py, mastersportal.py,
                profellow.py, scholarshipscorner.py, wemakescholars.py
  pipeline/     ingest.py, hydrate.py, evaluate.py, persist.py, export.py  <- modular stages (Phase 0 E2 DONE)
  desktop/      __init__.py, __main__.py, bridge.py, keys.py, runner.py,
                server.py, tracker.py, ui/                      <- pywebview + loopback HTTP UI (live via store)
  ai/           registry.py, decisions.py (Laya/Kev/Jev clients), extract.py, embed.py,
                prompts.py (single prompt builder)              (planned Phases 3-4)
  assist/       review.py, applier.py, rubrics/*.yaml           (planned Phase 4)
  analytics/    build_marts.py, duck.py, cli.py                 <- Parquet lake + DuckDB marts (Phase 1 DONE)
  research/     deadlines.py, funnel.py, predict.py, calibration.py  (planned Phase 5)
  telemetry.py  JSONL RunRecorder + baseline report builder     <- telemetry (Phase 0.2 DONE)
  cli.py        unified CLI subcommands                         <- unified CLI (Phase 0 E2 DONE)
tests/
  test_core_pipeline.py, test_desktop.py, test_desktop_live.py,
  test_epic_a_platform.py, test_epic_b_sources.py,
  test_phase0_foundation.py, test_portal_harvester.py,
  test_store_and_hardening.py                                   <- 218 offline tests across 8 suites
data/
  lake/         parquet partitions (gitignored)
  gold/         committed labels (small, redacted)
  reports/      generated markdown (gitignored; committed baselines in docs/reports/phase-0-baseline-report.md & docs/reports/epic-b-provenance-report.md)
```

---

## 4. Phases, tasks, and exit checks

Task IDs match the GitHub issues in [docs/roadmap/issues.md](../roadmap/issues.md) (index in §5).

### Phase 0 — Foundations and measurement — `[x]` COMPLETE
Nothing refactored before it can be measured.

- [x] **0.1** Reproducible env: `pyproject.toml`, `uv.lock` (tracked via `!uv.lock` in `.gitignore`), `[tool.ruff.lint]` passing `ruff check .` with 0 errors, `.github/workflows/ci.yml` (`uv sync --frozen --dev --python 3.12`, `ruff check .`, `pytest -q`), and 8 offline test suites (`218` tests) in `tests/` including `tests/test_phase0_foundation.py`.
- [x] **0.2** Baseline telemetry: `src/telemetry.py` JSONL `RunRecorder` (`data/telemetry/runs.jsonl`), Groq/Gemini/Ollama call & token instrumentation in `src/core/matcher.py`, Excel projection IO timing in `src/store/export_excel.py`, per-source yield & stage timings, and published live baseline report at [docs/reports/phase-0-baseline-report.md](../reports/phase-0-baseline-report.md).
- [x] **E2** Split `src/main.py` and `run_all.py` into pipeline stages + one unified CLI: `src/pipeline/` (`ingest.py`, `hydrate.py`, `evaluate.py`, `persist.py`, `export.py`) + `src/cli.py` (`python -m src.cli <ingest|evaluate|export|run-all|clean|analytics|sources|baseline|desktop>`), with `src/main.py`, `run_all.py`, and `src/utils/daily_runner.py` delegating to the modular pipeline & telemetry recorder while keeping `HunterMenu.bat`, `HunterApp.bat`, and `RunDaily.bat` working.
- [x] **E3** *(Completed in `65009f6` / `run_all.py` / `daily_runner.py`)* Truthful per-source run summary and non-zero exit propagation; `daily_runner.py` no longer updates `last_daily_run.txt` on partial failure.

**Exit check (verified):** `ruff check .` (`0` errors) and `218` offline tests across 8 suites in `tests/` pass (CI workflow runs `uv sync --frozen --dev --python 3.12`, `ruff check .`, `pytest -q`); published live baseline report ([docs/reports/phase-0-baseline-report.md](../reports/phase-0-baseline-report.md)) measured on `data/processed_history.db`: `967` opportunities, `3,312` evaluations, SQLite read/migration check `771.82 ms`, temp Excel projection `2295.28 ms` (`186,903` bytes), temp Parquet lake build `711.76 ms`, and DuckDB `mart_source_funnel` query `667.42 ms`.

### Phase 1 — Data platform (Excel → SQLite WAL → DuckDB) — `[x]` COMPLETE
- [x] **A1** Canonical schema + idempotent migrations: `src/store/schema.sql` and `src/store/migrate.py` define and migrate all 11 canonical tables (`schema_migrations`, `opportunities`, `evaluations`, `ingest_queue`, `processed_hashes`, `suppressed_hashes`, `sources`, `source_observations`, `raw_documents`, `profiles`, `applications`) in Postgres-portable SQLite WAL.
- [x] **A2** Excel importer: `src/store/import_excel.py` provides lossless, idempotent multi-sheet `.xlsx`/`.xlsm` + `.csv` import with `--dry-run`, `--json`, and `legacy_import` evaluation rows.
- [x] **A3** Complete Excel demotion to pure projection: `src/store/writer.py` + `src/store/export_excel.py` own canonical SQLite writes and pure Excel projection; direct Excel read-modify-write paths in `exporter.py`, `clean_excel.py`, `deep_evaluator.py`, and `desktop/tracker.py` are retired.
- [x] **A4** DuckDB layer: `src/analytics/` (`build_marts.py`, `duck.py`, `cli.py`) exports canonical SQLite tables to `data/lake/` Parquet and queries DuckDB SQL marts (`mart_source_funnel`, `mart_score_distribution`, `mart_deadline_calendar`, `mart_dup_rate`).
- [x] **A5** Identity consolidation: `src/store/identity.py` consolidates `[GS]`/`[GSS]`/`[HS]`/`[CS]`/`[CTS]`/`[OG]` URL/title alias heuristics out of `reconcile_db.py` & `clean_excel.py`.
- [x] **E1** DB-backed leased queue cutover: `src/store/queue.py` provides leased SQLite `ingest_queue` claim/heartbeat/fail/ack operations, wired with `queue_store.py`, `src/main.py`, and `desktop/tracker.py`.

**Exit check (verified):** Live `data/processed_history.db` snapshot (`967` opportunities, `3,312` evaluations, `9,017` processed hashes, `4,524` suppressed hashes) exported cleanly to `data/lake/` and queried via `python -m src.analytics funnel` with no Excel in the loop; 3-process × 50-item = 150-row concurrency test in `tests/test_epic_a_platform.py` acked all 150 rows with zero duplicates.

### Phase 2 — Source consolidation (aggregator portals → upstream sites) — `[x]` COMPLETE
- [x] **B1** Provenance & overlap audit: `src/sources/provenance.py` and [docs/reports/epic-b-provenance-report.md](../reports/epic-b-provenance-report.md) measured baseline provenance across `967` opportunities, `816` direct-source items, and `8` seed links vs. direct/catalog scrapers (`opportunitygenie`, `catchthatscholarship`, `gradschoolshopper`, `profellow`, `mastersportal`, `hussainsilat`, `wemakescholars`).
- [x] **B2** Registry-driven pruning & adapter hygiene: `src/sources/registry.py` + `data/portal_sources.json` track provenance fields (`origin_type`, `is_aggregator_host`, `overlap_rate`, `duplicate_of`, `unique_qualified_yield`, `median_lag_days`, `notes`), `src/main.py` `_is_aggregator_url()` uses `portal_sources.get_aggregator_hosts()` dynamically, and `python -m src.sources prune --apply` enforces the pruning threshold (`total_items >= 5`, `overlap_rate >= 0.70`, `unique_qualified_yield <= 0`). In the baseline audit, `scholarshipscorner` had `26` items / `13` qualified >=70 / `0.00%` overlap and the remaining 6 aggregator portals had `0` historical DB rows, so `0` portals met the disable threshold and all remain `enabled: true` until live `source_observations` telemetry warrants pruning.
- [x] **B3** Backfill upstream direct/catalog sources: `src/sources/backfill.py`, `portal_feeds.py`, `data/portal_sources.json`, and `src/desktop/runner.py` added 5 upstream direct sources (`inspirehep`, `cern_careers`, `ictp`, `daad`, `euraxess`), `source_observations` tracking, and `source_provenance` / `upstream_backfill` desktop tasks.

**Exit check (verified):** Published baseline provenance report ([docs/reports/epic-b-provenance-report.md](../reports/epic-b-provenance-report.md)); active portal/upstream source set controlled via `data/portal_sources.json` and `src/sources/registry.py`; `tests/test_epic_b_sources.py` passes offline (`218` total offline tests across 8 suites in `tests/`).

### Phase 3 — System-1 decision tier and model tiering
- **C1** Frozen gold set (~300 real items, stratified, hand-labelled) carrying **decision-tier labels** (`is_opportunity`, `field_fit` choice, `fully_funded`, `egypt_eligible`, `gpa_clear`, `priority` score) plus field-extraction expectations. Freeze before any tuning.
- **C4** Model registry (`config/models.yaml`) covering two distinct roles — decision models (`Laya`/`Kev`/`Jev`) and generative extractors — with per-stage routing, replacing `USE_OLLAMA` and hardcoded model literals in `config.py` / `matcher.py`.
- **C2** Decision tier as the pre-filter: calibrated gate from `Laya` (421M, ~33 ms) over typed questions (`bool`, `choice`, `score`), `Kev-0.8B`/`4B` as a second opinion where needed, and threshold routing on calibrated probabilities with an explicit uncertainty band.
- **C3** Generative extraction tier only for survivors (small → 120B), with escalation driven by decision-tier confidence and Pydantic schema validity; single shared prompt builder replacing duplicated prompt logic.

**Exit check:** Decision-tier rejections contain no `is_opportunity=True` gold item beyond the declared error budget; tiered field-level accuracy ≥ the 120B-only baseline on the gold set with a stated delta; mean cost and p50 latency per item are strictly lower per source; escalation rate and per-tier share are reported.

**Environment note:** `Kev` requires Python 3.12/3.13 (no PyTorch wheels for 3.14); `uv` can pin a 3.13 toolchain for `Kev`, while `Laya` (`pip install laya`) or Ollama carries the tier until then.

### Phase 4 — Embeddings, classifiers, assistants
- **D1** Embedding index over opportunities, raw documents, and applicant profiles (`sqlite-vec` or `duckdb vss` — deferred Phase 4 decision), versioned model IDs, and near-duplicate report (report only — no auto-merge in this phase).
- **D2** Paper-review assistant: rubric as YAML (`src/assist/rubrics/*.yaml`), per-criterion evidence spans quoted from the document, unsupported-claim flags citing the opportunity text.
- **D3** Personal-info helper + applier assistant: profiles as data (supporting a second applicant profile with zero code changes), requirements extraction, document/fee/deadline checklist, gap report, and ICS calendar export. Hard boundary: read-only against external portals, no auto-submission, no credential storage.

**Exit check:** Paraphrase retrieval top-3 hit on a fixture; 3 planted false claims in a review fixture all flagged; a real open opportunity's checklist verified by hand; profile #2 works via data config alone.

### Phase 5 — Methodology, statistics, prediction (experimental)
- **F1** Typed deadlines: preserve `deadline_raw` alongside the normalized `dates.py` output (`deadline_date` with parse confidence + source), cycle clustering, and measured parse rate across all historical rows.
- **F2** Source funnel + cost report (qualified per hour, qualified per dollar), reconciled against `0.2` telemetry.
- **F3** Reopening-date prediction with two baselines, time-split backtest, MAE in days, honest intervals, and explicit `no_estimate` where evidence is thin.
- **F4** Score calibration (Brier, reliability, nDCG@10 vs. owner shortlist), log user accept/dismiss verdicts that `clean_excel.py` currently discards into suppression hashes, experimental re-ranker, and budget-to-source allocation against a random-order control.

**Exit check:** Every claim carries an out-of-sample number and a snapshot hash; a "no improvement" result is an acceptable, recorded outcome.

---

## 5. Issue index

Tracked on `Abdulrahman-MA/ScholarshipsHunter` — mirrored in [docs/roadmap/issues.md](../roadmap/issues.md) (32 issues across 6 milestones + desktop UI `#32`).

| Phase | Epic | Tasks |
| :-- | :-- | :--- |
| 0 — Foundations | [#5 Epic E (done)](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/5) | [#7 0.1 env/CI (done)](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/7), [#8 0.2 baseline (done)](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/8), [#25 E2 modularize (done)](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/25), [#26 E3 truthful exit (done)](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/26), [#32 Desktop GUI (done)](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/32) |
| 1 — Data platform | [#1 Epic A (done)](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/1) | [#9 A1 schema (done)](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/9), [#10 A2 Excel import (done)](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/10), [#11 A3 Excel→projection (done)](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/11), [#12 A4 DuckDB marts (done)](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/12), [#13 A5 identity (done)](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/13), [#24 E1 DB queue (done)](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/24) |
| 2 — Sources | [#2 Epic B (done)](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/2) | [#14 B1 provenance audit (done)](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/14), [#15 B2 registry+prune (done)](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/15), [#16 B3 backfill upstream (done)](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/16) |
| 3 — System-1 tiering | [#3 Epic C](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/3) | [#17 C1 gold set+harness](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/17), [#18 C2 pre-filter](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/18), [#19 C3 small-model tier](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/19), [#20 C4 model registry](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/20) |
| 4 — Assistants | [#4 Epic D](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/4) | [#21 D1 embeddings](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/21), [#22 D2 paper reviewer](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/22), [#23 D3 applier](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/23) |
| 5 — Research | [#6 Epic F](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/6) | [#27 F1 deadlines](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/27), [#28 F2 funnel/cost](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/28), [#29 F3 reopening prediction](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/29), [#30 F4 calibration](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/30) |

Tracking issue: [#31 Roadmap](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/31).

Sequencing constraints that invert numeric order:
- **C1 (freeze gold set) must precede any tuning in C2/C3/C4** — the eval exists to be frozen.
- **C4 precedes C2/C3** — the model registry names the models and stage routing.
- **B1 must precede B2**; **A5 must precede B3** (canonical keys make the coverage diff meaningful).
- **E1 must precede B3** (backfill writes into `ingest_queue`).
- **A1 must precede everything in Phase 1**; **A2 precedes A3** (lossless import before retiring legacy Excel read-modify-write).

---

## 6. Risks and trade-offs

1. **Two stores during the transition** (SQLite WAL + Parquet). Mitigated by making Parquet strictly derived and rebuildable from SQLite; `A4`'s acceptance requires rebuilding all marts from the store alone.
2. **Gold-set overfitting.** Mitigated by freezing `gold_v1`, keeping any later revision (`gold_v2`) separate with a changelog, and never re-labelling during a tuning phase.
3. **Fast-path false negatives** cost real opportunities, unlike false positives. Hence the declared error-budget criterion in `C2` and the rule that uncertain items escalate rather than being guessed.
4. **Portal removal can silently lose coverage.** `B1`'s "unique only on portal" column exists precisely to price that loss before `B2` disables any portal in `data/portal_sources.json`.
5. **DuckDB does not solve write concurrency.** Addressed in §2; the SQLite schema avoids dialect-specific constructs so moving to Postgres remains a migration, not a rewrite.
6. **Scope creep in Phases 4–5.** Rule: an experimental issue that proves nothing closes with a recorded negative result.
7. **Hybrid Excel + SQLite writes (RESOLVED by `A2`/`A3`).** Closed in Phase 1 (`src/store/writer.py`, `src/store/export_excel.py`); direct Excel read-modify-write paths in `exporter.py`, `clean_excel.py`, `deep_evaluator.py`, and `desktop/tracker.py` were retired in favor of pure SQLite-backed projection.
8. **Decision-model substitution risk.** `Laya`/`Kev`/`Jev` are calibrated and fast but cannot extract fields; mitigated by declared error budgets, probability-band escalation, optional second-opinion checks, and live `C4` health checks before enabling routing.

---

## 7. Decisions

### Resolved

* **D1 — Storage topology (`A1`) — DECIDED (2026-11-03) & IMPLEMENTED (`Epic A`):** DuckDB as the analytical read layer over Parquet (`data/lake/`), transactional store underneath with a Postgres-portable schema (`src/store/schema.sql`), and SQLite (WAL) (`src/store/` + `src/core/store.py`) as the canonical writer. Revisit only if parallel scraper writes become a bottleneck.
* **D2 — Small-model naming (`C4`) — RESOLVED (2026-11-03):** `Jev` (TypeSafe hosted API), `Kev` (open weights, 0.8B/4B/9B/27B, local), and `Laya` (421M, Apache-2.0, ~33 ms, local) are System-1 decision models (see §2.1). They gate and score; generative extractors handle structured field extraction for survivors.
* **D3 — Desktop UI & canonical store cutover (`#32`) — IMPLEMENTED (`a4d82bd`):** `src/desktop/` exposes the pywebview + token-hardened loopback HTTP UI backed by `src/store/` & `src/core/store.py` (`data/processed_history.db`), with `scholarships_tracker.xlsx` synchronized as a projection.
* **D4 — Aggregator portal pruning thresholds (`B2`) — DECIDED & IMPLEMENTED (`Epic B`):** Disable (`enabled: false`) any `aggregator_portal` in `data/portal_sources.json` once `total_items >= 5`, `overlap_rate >= 0.70`, and `unique_qualified_yield <= 0` via `python -m src.sources prune --apply`. In the baseline audit ([epic-b-provenance-report.md](../reports/epic-b-provenance-report.md)), `0` portals met this threshold, so all 7 remain `enabled: true` until `source_observations` telemetry warrants pruning.

### Deferred decision gates

* **D5 — Gold set location (`C1`, Phase 3 gate — DEFERRED):** Committed redacted in-repo (`data/gold/`, recommended) vs. local-only with evaluation metrics committed. Deferred until Phase 3 (`C1`) begins.
* **D6 — Decision-tier deployment order (`C2`/`C4`, Phase 3 gate — DEFERRED):** `Laya` first (pure `pip install laya`, no PyTorch/Python 3.13 toolchain fight) followed by `Kev-0.8B`/`4B` once a 3.13 `uv` toolchain is pinned, vs. starting directly on `Kev-4B` for accuracy. Deferred until Phase 3 (`C1`/`C4`).
* **D7 — Vector store backend (`D1`, Phase 4 gate — DEFERRED):** `duckdb vss` (reusing the Phase 1 DuckDB layer) vs. `sqlite-vec` (co-located with `data/processed_history.db`). Deferred until Phase 4 (`D1`) begins.
