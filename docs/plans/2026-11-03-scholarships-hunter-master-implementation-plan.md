# ScholarshipsHunter — Master Implementation Plan

> **Status:** Active implementation — re-baselined at `HEAD` (`a4d82bd`, post-PR #36 + SQLite canonical store & desktop hardening; original planning baseline was `41cc78b`). Execution proceeds one phase at a time with an explicit stop for owner review at every phase exit.
>
> **Companion docs:** [Issue index](../roadmap/issues.md) · [Desktop API contract](../design/desktop-api.md)

## Objectives, Cost / Quota, Timeline & Impact

* **Objectives (plain English):** Turn a single-user scholarship scraper and Excel sheet into a reliable, measurable opportunity platform. Every scraped listing is stored once in a transactional database, scored cheaply by small decision models before calling expensive large language models, audited to remove redundant blog aggregators, searchable by meaning for application assistance, and analyzed for deadline and reopening patterns — while keeping the existing desktop app and Excel workbook working cleanly throughout the transition.
* **Architecture in one paragraph:** One transactional SQLite WAL store (`data/processed_history.db`, Postgres-portable schema) holds opportunities, append-only evaluations, deduplication/suppression hashes, and the ingest queue; one writer module (`src/core/store.py`, maturing into `src/store/`) owns canonical writes; DuckDB reads derived Parquet exports for analytics and research; the Excel workbook (`scholarships_tracker.xlsx`) and the desktop app (`src/desktop/`) act as synchronized views/projections over that store; scrapers enqueue work instead of rewriting shared JSON directly; and AI evaluation becomes a two-speed pipeline (calibrated System-1 decision models → generative extraction only for survivors) gated by a frozen gold set.
* **Cost / Quota:**
  * *Phases 0–2:* **\$0 additional infrastructure cost.** Uses local SQLite WAL, local DuckDB/Parquet, existing free/tiered Groq (`GROQ_API_KEYS`) and Gemini (`GEMINI_API_KEYS`) pools, and existing GitHub Actions runner minutes.
  * *Phases 3–5:* **AI spend and local compute budgets are gated on Phase 0.2 baseline telemetry.** Exact Groq/Gemini token budgets, Laya/Kev local inference latency targets, and any optional hosted Jev API spend will be fixed only after `0.2` measures current tokens/item, call counts, and per-source yield.
* **Timeline:** Incremental, phase-gated delivery (Phase 0 foundations → Phase 1 data platform & DuckDB marts → Phase 2 portal consolidation → Phase 3 System-1 tiering → Phase 4 embeddings & assistants → Phase 5 experimental forecasting). No phase starts its cutover until the prior phase's exit checks pass.
* **Impact:**
  * *Delivered already:* Eliminated silent daily-runner false positives, split-brain Excel/DB corruption, expired-deadline zombie re-ingestion, and unauthenticated desktop preview exposure.
  * *Remaining platform impact:* Repeatable CI + telemetry (`Phase 0`), zero Excel read-modify-write bottleneck + SQLite/Parquet analytics (`Phase 1`), lower duplicate scraping and token burn across 7 aggregator portals (`Phase 2`), major token/latency savings via System-1 pre-filtering (`Phase 3`), multi-profile application checklists (`Phase 4`), and calibrated deadline/reopening forecasts (`Phase 5`).

---

## 1. Verified starting point (re-baselined at `a4d82bd`)

Everything below was verified directly against the checked-out repository (`HEAD` `a4d82bd`, original baseline `41cc78b`).

### 1.1 Implemented since baseline `41cc78b`

| ID | Implemented capability | Verified evidence |
| :-- | :--- | :--- |
| **I1** | **Canonical SQLite WAL store (`opportunities`, `evaluations`, `ingest_queue`):** transactional upserts, append-only `evaluations` audit rows, `clean_store()`, `update_opportunity_status()`, `bootstrap_from_excel_if_empty()`, and `project_to_excel()` are live. | `src/core/store.py` |
| **I2** | **Hardened locks, hash suppression, & atomic backlog I/O:** PID-checked cross-platform file locks (`acquire_file_lock`), `processed_hashes` + `suppressed_hashes` tables, canonicalized URL + raw MD5 hashing, and atomic temp+fsync+`os.replace` backlog writes with corrupt-file quarantine. | `src/core/queue_store.py`, `src/core/http_client.py` |
| **I3** | **Deterministic date normalization:** strict ISO `YYYY-MM-DD`, `"Rolling"`, `"Closed"`, and `"Unspecified"` parsing/expiry checks shared across store, exporter, cleaner, matcher, and desktop UI. | `src/core/dates.py`, `src/core/matcher.py:42` |
| **I4** | **Desktop GUI & hardened loopback preview server:** pywebview app (`src/desktop/`) + token-authenticated `127.0.0.1` HTTP server (`Host` check, `X-Hunter-Token`, `no-store`), reading active opportunities from `store.list_opportunities()` and archiving/suppressing via `clean_excel.py` + `store.py`. | `src/desktop/` (`bridge.py`, `tracker.py`, `server.py`, `runner.py`, `keys.py`), [desktop-api.md](../design/desktop-api.md) |
| **I5** | **Data-driven portal harvester & OpportunityGenie resolver:** `portal_sources.json` (5 `wp_rest` + 2 `sitemap_xml` portals), `data/seed_links.txt`, `portal_feeds.py`, and `opportunitygenie.py` replace legacy relay scraping with configurable feeds. | `src/core/portal_sources.py`, `data/portal_sources.json`, `data/seed_links.txt`, `src/scrapers/portal_feeds.py`, `src/scrapers/opportunitygenie.py` |
| **I6** | **Truthful orchestrator & daily runner exits:** `run_all.py` enforces per-pipeline timeouts (`HUNTER_PIPELINE_TIMEOUT_S`), prints pass/fail summary, and exits `1` on any failure; `daily_runner.py` skips updating `data/last_daily_run.txt` unless all 3 steps exit `0`. | `run_all.py:33-153`, `src/utils/daily_runner.py:112-133` |
| **I7** | **Non-destructive reconciliation & Excel backup safety:** `reconcile_db.py` snapshots SQLite `.bak`, diffs `processed_hashes` without wiping `suppressed_hashes`, and `exporter.py` falls back to `data/pending_exports.csv` on `PermissionError` while preserving extra sheets + `Archive_Done_Applied`. | `src/utils/reconcile_db.py`, `src/core/exporter.py` |
| **I8** | **Offline test suites:** 5 pytest suites (`test_core_pipeline.py`, `test_desktop.py`, `test_desktop_live.py`, `test_portal_harvester.py`, `test_store_and_hardening.py`) with `pytest>=8.0.0` in `requirements.txt`. | `tests/`, `requirements.txt` |

### 1.2 Remaining gaps & structural debt

| ID | Remaining gap | Verified evidence |
| :-- | :--- | :--- |
| **G1** | **No `pyproject.toml`, lockfile, linter config, or CI:** dependencies live in `requirements.txt` (13 packages); no `uv.lock`, `ruff` config, or `.github/workflows/` CI run exists yet (`0.1`). | `requirements.txt`, repo root |
| **G2** | **No structured baseline telemetry:** no JSONL run log capturing per-stage ms, LLM token/call counts, Excel write timings, or per-source yield (`0.2`). | `run_all.py`, `src/main.py` |
| **G3** | **Monolithic orchestration & unsplit stages:** `src/main.py` (283 lines) still combines hydration, hashing, LLM evaluation, Excel flush, DLQ, and backlog pruning; `run_all.py` fans out 8 subprocesses with no shared CLI (`E2`). | `src/main.py`, `run_all.py` |
| **G4** | **Excel still read-modify-written by legacy callers:** `exporter.py`, `clean_excel.py`, and `deep_evaluator.py` still read and re-merge `scholarships_tracker.xlsx` alongside `store.py` instead of writing strictly to SQLite and calling `store.project_to_excel()` (`A3`). Also no dedicated `--dry-run` multi-sheet/CSV Excel importer CLI exists beyond `bootstrap_from_excel_if_empty` (`A2`). | `src/core/exporter.py:227-277`, `src/utils/clean_excel.py:305-456`, `src/utils/deep_evaluator.py:87-197` |
| **G5** | **Schema & queue cutover incomplete:** `store.py` defines `opportunities`, `evaluations`, and `ingest_queue`, but lacks `raw_documents`, `profiles`, `applications`, `sources`, and versioned migrations (`A1`). `ingest_queue` is not yet wired: scrapers and `src/main.py` still read/write `data/scraped_backlog.json` via `queue_store.py` (`E1`). | `src/core/store.py:48-115`, `src/main.py:152-258`, `src/core/queue_store.py:326-436` |
| **G6** | **No Parquet/DuckDB analytical layer:** no `data/lake/` Parquet export or DuckDB query CLI/marts exist (`A4`). | repo tree |
| **G7** | **Legacy identity aliases still split across utilities:** `_collect_row_hashes` / `_collect_suppression_keys` / `_collect_keys_from_db_row` duplicate GSS, HussainSilat, and CatchThatScholarship key heuristics across 3 files (`A5`). | `src/core/store.py:397`, `src/utils/clean_excel.py:95`, `src/utils/reconcile_db.py:39` |
| **G8** | **Unmeasured aggregator portal overlap:** 7 aggregator portals in `data/portal_sources.json` + `data/seed_links.txt` run without provenance/overlap metrics vs. direct/catalog sources; `AGGREGATOR_HOSTS` is hardcoded in `src/main.py:24-44` (`B1–B3`). | `data/portal_sources.json`, `src/main.py:24-44` |
| **G9** | **Single-speed 120B/Gemini evaluation & hardcoded profile:** `config.APPLICANT_PROFILE` is a string constant; `matcher.py` sends every item (after a 10-word check) to `openai/gpt-oss-120b` / Gemini with a `1.5 s` sleep and no calibrated System-1 gate or gold set (`C1–C4`, `D1–D3`, `F1–F4`). | `src/core/config.py:24-43`, `src/core/matcher.py:121-257` |

**What this state enables:** Because SQLite WAL (`store.py`), deterministic dates (`dates.py`), PID locks (`queue_store.py`), and offline tests (`tests/`) are already in place, Phase 0 (`0.1`, `0.2`, `E2`) can land cleanly without touching scraper logic, and Phase 1 (`A1–A5`, `E1`) finishes the cutover from hybrid Excel+JSON to pure SQLite WAL + DuckDB/Parquet.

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

### 3.1 Live canonical DDL (`src/core/store.py` + `src/core/queue_store.py`)

This is the exact schema currently initialized in `data/processed_history.db` (SQLite WAL, `busy_timeout=30000`, `foreign_keys=ON`):

```sql
-- From src/core/store.py (init_store)
CREATE TABLE IF NOT EXISTS opportunities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_key TEXT UNIQUE NOT NULL,
    category TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    opp_type TEXT NOT NULL DEFAULT '',
    deadline TEXT NOT NULL DEFAULT 'Unspecified',
    funding TEXT NOT NULL DEFAULT '',
    fields TEXT NOT NULL DEFAULT '',
    link TEXT NOT NULL DEFAULT '',
    action_items TEXT NOT NULL DEFAULT '',
    institution TEXT NOT NULL DEFAULT '',
    scraped_date TEXT NOT NULL DEFAULT '',
    web_source TEXT NOT NULL DEFAULT '',
    match_score INTEGER,
    ai_rationale TEXT NOT NULL DEFAULT '',
    deep_checked TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'Active',
    archived INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evaluations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_key TEXT NOT NULL,
    evaluator TEXT NOT NULL,
    match_score INTEGER,
    category TEXT NOT NULL DEFAULT '',
    deadline TEXT NOT NULL DEFAULT '',
    funding TEXT NOT NULL DEFAULT '',
    ai_rationale TEXT NOT NULL DEFAULT '',
    action_items TEXT NOT NULL DEFAULT '',
    evaluated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ingest_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_key TEXT UNIQUE NOT NULL,
    link TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    leased_by TEXT,
    leased_at TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_opportunities_archived ON opportunities (archived, status);
CREATE INDEX IF NOT EXISTS idx_evaluations_key ON evaluations (canonical_key, evaluated_at);

-- From src/core/queue_store.py (init_db)
CREATE TABLE IF NOT EXISTS processed_hashes (hash TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS suppressed_hashes (hash TEXT PRIMARY KEY, reason TEXT, created_at TEXT);
```

Phase 1 (`A1`) extends this DDL via idempotent versioned migrations (`schema_migrations`) to add `raw_documents`, `profiles`, `applications`, and `sources` (including provenance/portal metadata for Phase 2) while keeping all column types Postgres-portable.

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
                http_client.py, matcher.py, portal_sources.py  (current foundation; refactored into packages below as phases land)
  store/        schema.sql, migrate.py, writer.py, identity.py, queue.py,
                import_excel.py, export_excel.py                <- single canonical write path (Phase 1)
  sources/      registry.py (+ data/portal_sources.json, data/seed_links.txt)
  scrapers/     portal_feeds.py, opportunitygenie.py, catchthatscholarship.py,
                gradschoolshopper.py, hussainsilat.py, mastersportal.py,
                profellow.py, scholarshipscorner.py, wemakescholars.py
  pipeline/     ingest.py, hydrate.py, evaluate.py, persist.py, export.py
  desktop/      __init__.py, __main__.py, bridge.py, keys.py, runner.py,
                server.py, tracker.py, ui/                      <- pywebview + loopback HTTP UI (live via store.py)
  ai/           registry.py, decisions.py (Laya/Kev/Jev clients), extract.py, embed.py,
                prompts.py (single prompt builder)
  assist/       review.py, applier.py, rubrics/*.yaml
  analytics/    build_marts.py, duck.py, cli.py
  research/     deadlines.py, funnel.py, predict.py, calibration.py
  telemetry.py  run log (JSONL)
  cli.py        subcommands that replace scattered entry points (keeps .bat wrappers working)
tests/
  test_core_pipeline.py, test_desktop.py, test_desktop_live.py,
  test_portal_harvester.py, test_store_and_hardening.py
data/
  lake/         parquet partitions (gitignored)
  gold/         committed labels (small, redacted)
  reports/      generated markdown (gitignored)
```

---

## 4. Phases, tasks, and exit checks

Task IDs match the GitHub issues in [docs/roadmap/issues.md](../roadmap/issues.md) (index in §5).

### Phase 0 — Foundations and measurement
Nothing refactored before it can be measured.

- **0.1** Reproducible env: `pyproject.toml` from the 13 deps in `requirements.txt`, `uv.lock`, `ruff` + `pytest` config, and GitHub Actions CI running the offline `tests/` suite. *(5 offline test suites already exist; packaging/lint/CI remain.)*
- **0.2** Baseline telemetry: JSONL telemetry recording per-stage ms, LLM calls/tokens, Excel projection pass timings, and per-source yield.
- **E2** Split `src/main.py` and `run_all.py` into pipeline stages + one unified CLI (keeping `HunterMenu.bat`, `HunterApp.bat`, and `RunDaily.bat` working).
- **E3** *(Completed in `65009f6` / `run_all.py` / `daily_runner.py`)* Truthful per-source run summary and non-zero exit propagation; `daily_runner.py` no longer updates `last_daily_run.txt` on partial failure.
- **E3 requires E2** for stage-level granularity, though top-level subprocess exit propagation is already live. `0.2` feeds every later before/after claim.

**Exit check:** `uv sync --frozen && ruff check . && pytest -q` green in CI; a baseline table posted with real numbers from a real run; killing or failing any stage makes the orchestrator exit non-zero.

### Phase 1 — Data platform (Excel → SQLite WAL → DuckDB)
- **A1** Canonical schema + idempotent migrations: build on the live `opportunities`, `evaluations`, `ingest_queue`, `processed_hashes`, and `suppressed_hashes` tables in `src/core/store.py` / `queue_store.py` to add `raw_documents`, `profiles`, `applications`, `sources`, and `schema_migrations`.
- **A2** Excel importer: formalize `bootstrap_from_excel_if_empty` into a standalone lossless, dry-run-capable, idempotent CLI importer covering multi-sheet/CSV workbooks, recording legacy score/rationale as `legacy_import` rows in `evaluations` (never invented).
- **A3** Complete Excel demotion to pure projection: `src/desktop/tracker.py` already reads `store.list_opportunities()` and `src/desktop/bridge.py` mutates status/cleanup via `clean_excel.py` → `store.py`; finish removing direct Excel read-modify-write loops in `exporter.py`, `clean_excel.py`, and `deep_evaluator.py` so every mutation lands in SQLite first and calls `store.project_to_excel()`.
- **A4** DuckDB layer: Parquet export of `opportunities`, `evaluations`, and `sources` into `data/lake/` + DuckDB marts (`mart_source_funnel`, `mart_score_distribution`, `mart_deadline_calendar`, `mart_dup_rate`) + query CLI.
- **A5** Identity consolidation: merge the duplicated key/alias heuristics in `store._collect_keys_from_db_row`, `clean_excel._collect_suppression_keys`, and `reconcile_db._collect_row_hashes` into one `identity` module, rewriting `reconcile_db.py` as a non-destructive audit/repair tool.
- **E1** DB-backed leased queue cutover: wire scrapers and `src/main.py` (plus `src/desktop/tracker.py` backlog counts) to claim, heartbeat, retry, and ack rows in `store.py`'s `ingest_queue` table, migrating and retiring `data/scraped_backlog.json`.

**Exit check:** Every sheet row present exactly once with provenance; `grep` proves no `INSERT INTO` / `UPDATE opportunities` outside `src/store/` (currently `src/core/store.py`); a 3-process × 50-item concurrency test acks exactly 150 rows with zero double evaluation; `analytics.cli funnel` answers from Parquet with no Excel in the loop.

### Phase 2 — Source consolidation (aggregator portals → upstream sites)
Live sources consist of **7 aggregator portals** configured in `data/portal_sources.json` (`fullyscholarships`, `globalgleaning`, `brightscholarship`, `scholarshipscorner`, `opportunitiescorners` via `wp_rest`; `premium_essay_writers`, `euromag` via `sitemap_xml`) plus `data/seed_links.txt` harvested by `src/scrapers/portal_feeds.py` (with `scholarshipscorner.py` wrapping it), alongside **direct/catalog/directory scrapers**: `opportunitygenie.py`, `gradschoolshopper.py`, `hussainsilat.py`, `profellow.py`, `wemakescholars.py`, `mastersportal.py`, and `catchthatscholarship.py`.

- **B1** Provenance & overlap audit: measure across all 7 portals in `data/portal_sources.json` + `data/seed_links.txt` vs. direct/catalog sources (`opportunitygenie.py`, `gradschoolshopper.py`, `hussainsilat.py`, `profellow.py`, `wemakescholars.py`, `mastersportal.py`, `catchthatscholarship.py`): item count, % of posts whose `official_link` or canonical URL overlaps an already-crawled domain/catalog, median publication-to-scrape lag, and unique qualified yield existing **only** on that portal.
- **B2** Registry-driven pruning & adapter hygiene: extend `data/portal_sources.json` (already loaded by `src/core/portal_sources.py`) with provenance fields (`origin_type`, `overlap_rate`, `duplicate_of`, `notes`), disable low-signal or redundant aggregator portals via `enabled: false`, and move `AGGREGATOR_HOSTS` out of `src/main.py` into registry data.
- **B3** Backfill upstream direct/catalog sources for any disabled aggregator portals (expanding direct university feeds, `opportunitygenie.py`, `gradschoolshopper.py`, `hussainsilat.py`, `profellow.py`, `wemakescholars.py`, `mastersportal.py`); diff unique coverage before/after using canonical keys (`A5`) and `ingest_queue` (`E1`).
- **B3 depends on B1 + A5 + E1.**

**Exit check:** Published provenance table covering all portals and scrapers; active portal set controlled purely by `data/portal_sources.json`; unique qualified opportunities after cutover ≥ before, at equal or lower AI spend.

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
| 0 — Foundations | [#5 Epic E](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/5) | [#7 0.1 env/CI](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/7), [#8 0.2 baseline](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/8), [#25 E2 modularize](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/25), [#26 E3 truthful exit (done)](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/26), [#32 Desktop GUI (done)](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/32) |
| 1 — Data platform | [#1 Epic A](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/1) | [#9 A1 schema](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/9), [#10 A2 Excel import](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/10), [#11 A3 Excel→projection](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/11), [#12 A4 DuckDB marts](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/12), [#13 A5 identity](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/13), [#24 E1 DB queue](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/24) |
| 2 — Sources | [#2 Epic B](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/2) | [#14 B1 provenance audit](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/14), [#15 B2 registry+prune](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/15), [#16 B3 backfill upstream](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/16) |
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
7. **Hybrid Excel + SQLite writes until `A3` completes.** While `store.py` is canonical and `src/desktop/tracker.py` reads from SQLite, `exporter.py`, `clean_excel.py`, and `deep_evaluator.py` still perform Excel workbook read-merges. Mitigated in the interim by `acquire_file_lock()` + `bootstrap_from_excel_if_empty()`, and closed permanently by `A2`/`A3`.
8. **Decision-model substitution risk.** `Laya`/`Kev`/`Jev` are calibrated and fast but cannot extract fields; mitigated by declared error budgets, probability-band escalation, optional second-opinion checks, and live `C4` health checks before enabling routing.

---

## 7. Decisions

### Resolved

* **D1 — Storage topology (`A1`) — DECIDED (2026-11-03):** DuckDB as the analytical read layer over Parquet (`data/lake/`), transactional store underneath with a Postgres-portable schema, and SQLite (WAL) (`src/core/store.py`) as the initial writer. Revisit only if parallel scraper writes become a bottleneck.
* **D2 — Small-model naming (`C4`) — RESOLVED (2026-11-03):** `Jev` (TypeSafe hosted API), `Kev` (open weights, 0.8B/4B/9B/27B, local), and `Laya` (421M, Apache-2.0, ~33 ms, local) are System-1 decision models (see §2.1). They gate and score; generative extractors handle structured field extraction for survivors.
* **D3 — Desktop UI & canonical store cutover (`#32`) — IMPLEMENTED (`a4d82bd`):** `src/desktop/` exposes the pywebview + token-hardened loopback HTTP UI backed by `src/core/store.py` (`data/processed_history.db`), with `scholarships_tracker.xlsx` synchronized as a projection.

### Deferred decision gates

* **D4 — Aggregator portal pruning thresholds (`B2`, Phase 2 gate):** Decided after `B1`'s provenance table is published. Default rule: disable any portal in `data/portal_sources.json` with high overlap against direct/catalog sources and near-zero unique-only qualified yield.
* **D5 — Gold set location (`C1`, Phase 3 gate — DEFERRED):** Committed redacted in-repo (`data/gold/`, recommended) vs. local-only with evaluation metrics committed. Deferred until Phase 3 (`C1`) begins.
* **D6 — Decision-tier deployment order (`C2`/`C4`, Phase 3 gate — DEFERRED):** `Laya` first (pure `pip install laya`, no PyTorch/Python 3.13 toolchain fight) followed by `Kev-0.8B`/`4B` once a 3.13 `uv` toolchain is pinned, vs. starting directly on `Kev-4B` for accuracy. Deferred until Phase 3 (`C1`/`C4`).
* **D7 — Vector store backend (`D1`, Phase 4 gate — DEFERRED):** `duckdb vss` (reusing the Phase 1 DuckDB layer) vs. `sqlite-vec` (co-located with `data/processed_history.db`). Deferred until Phase 4 (`D1`) begins.
