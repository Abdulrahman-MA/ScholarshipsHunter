# Scholarships Hunter

An automated multi-source scholarship hunting and matching pipeline built for graduate candidates (MSc/PhD) in **Physics, Theoretical Physics, High-Energy Physics (HEP), Astrophysics, Computational Physics, and Plasma Physics**.

Scholarships Hunter crawls, extracts, deduplicates, and evaluates academic opportunities across **upstream WP REST / Sitemap / RSS scholarship portals, OpportunityGenie, seed & roundup pages, and specialized academic directories** using a multi-key rotating pool of **Groq (`openai/gpt-oss-120b` via `GROQ_MODEL`)** and **Google Gemini (`GEMINI_MODELS` cascade: `gemini-2.5-flash`, `gemini-2.0-flash`, `gemini-3-flash-preview`)**, with optional local **Ollama (`llama3.1`)**.

---

## Architecture & Capabilities

```
                                   Scholarships Hunter
                                            │
 ┌──────────────┬────────────────┬──────────┴──────────┬────────────────┬──────────────┐
 ▼              ▼                ▼                     ▼                ▼              ▼
Portal Feeds  Upstream Direct  OpportunityGenie /    GradSchoolShopper ProFellow /    Hussain Silat
(7 Portals +  Feeds (5:        CatchThatScholarship  (AIP Directory    WeMakeScholars /(Italy Public
Seed Links)   INSPIRE-HEP,     (JSON Catalogs +      CSV)              MastersPortal  Universities
WP REST /     CERN, ICTP,      Inline JS Fallback)                     (HTTP +        + DSU)
Sitemap / RSS DAAD, EURAXESS)                                          Stealth Browser)
 └──────────────┴────────────────┴──────────┬──────────┴────────────────┴──────────────┘
                                            │
                                            ▼
                        Happy-Eyeballs HTTP Client + Stealth Browser Contexts
                       + Leased SQLite `ingest_queue` (`src/store/queue.py`)
                         (& `data/scraped_backlog.json` compatibility bridge)
                                            │
                                            ▼
                        System-1 Decision Gate (`src/ai/decisions.py` + `config/models.yaml`)
                        (`laya_local` -> `kev_local` -> `jev_api` -> `calibrated_heuristic`)
                                            │
                                            ▼
                        Tiered AI Evaluation Pool (`fast_extractors` -> `strong_extractors`)
                        (Groq + Gemini / Ollama, 1.5s Rate Pacing + `data/dead_letter_queue.jsonl` DLQ)
                                            │
                                            ▼
                 Canonical SQLite WAL Store (`data/processed_history.db` via `src/store/` & `src/core/store.py`)
                 (11 tables: opportunities, evaluations, ingest_queue, sources, source_observations,
                  raw_documents, profiles, applications, processed_hashes, suppressed_hashes, schema_migrations)
                                            │
                       ┌────────────────────┴────────────────────┐
                       ▼                                         ▼
     Pure Excel Projection (`src/store/export_excel.py`)   Parquet Lake & DuckDB Marts (`src/analytics/`)
     (`scholarships_tracker.xlsx` + `Archive_Done_Applied`) (`data/lake/` + `mart_*` SQL marts)
```

### 1. Multi-Source Crawlers, Provenance Registry & Upstream Backfill
- **Source Registry & Provenance (`src/sources/`, `data/portal_sources.json`):** Centralizes portal and upstream feed metadata (`origin_type`, `is_aggregator_host`, `overlap_rate`, `duplicate_of`, `unique_qualified_yield`, `median_lag_days`), drives `_is_aggregator_url()` dynamically via `portal_sources.get_aggregator_hosts()`, measures cross-source overlap (`src/sources/provenance.py`), and enforces automated pruning (`python -m src.sources prune --apply`) once telemetry crosses redundancy thresholds.
- **Upstream Portal Feeds (`src/scrapers/portal_feeds.py`):** Multi-adapter harvester covering **FullyScholarships**, **GlobalGleaning**, **BrightScholarship**, **ScholarshipsCorner** (also exposed via `src/scrapers/scholarshipscorner.py`), **OpportunitiesCorners** (WP REST API + RSS fallback), **Premium-Essay-Writers**, and **EuroMag** (XML Sitemap + section discovery), plus recursive seed/roundup listicle fan-out (`data/seed_links.txt`) and shortener (`tinyurl.com`, `bit.ly`, etc.) unrolling.
- **Upstream Direct Backfill (`src/sources/backfill.py`):** Direct-source adapters for **INSPIRE-HEP Jobs** (`inspirehep`), **CERN Careers** (`cern_careers`), **ICTP** (`ictp`), **EURAXESS Physics & Research Jobs** (`euraxess`), and **DAAD** (`daad`, currently `enabled: false` in `data/portal_sources.json` due to upstream HTTP 403 WAF blocking), recording `source_observations` and enqueueing new candidates directly into `ingest_queue`.
- **OpportunityGenie (`src/scrapers/opportunitygenie.py`):** JSON catalog ingestion with `/s/<uuid>` share-link resolution and official application link extraction.
- **Catch That Scholarship (`src/scrapers/catchthatscholarship.py`):** `DATA_URL` JSON catalog extraction (with legacy inline `scholarshipDatabase` JS fallback) and deterministic profile scoring.
- **GradSchoolShopper (`src/scrapers/gradschoolshopper.py`):** AIP (American Institute of Physics) graduate program CSV ingestion filtered for theoretical, particle, cosmology, computational, plasma, and quantum tracks.
- **ProFellow (`src/scrapers/profellow.py`):** Stealth Chromium crawler with persistent session handling (`data/profellow_session/`) for fellowship search cards.
- **WeMakeScholars (`src/scrapers/wemakescholars.py`):** HTTP-first pagination scraper with Stealth Chromium fallback (`data/wemakescholars_session/`) for Physics and Applied Sciences.
- **MastersPortal (`src/scrapers/mastersportal.py`):** Stealth Chromium directory sweep (`data/mastersportal_session/`) extracting university-funded MSc degree programs.
- **Hussain Silat (`src/scrapers/hussainsilat.py`):** Italian public university directory parser pairing entries with Regional DSU funding metadata.

### 2. System-1 Decision Gate, Multi-Key Rotating AI Pool & Leased SQLite Queue
- **System-1 Decision Gate & Model Registry (`config/models.yaml`, `src/ai/`):** Opt-in (`--tiered` / `HUNTER_TIERED_AI=1`) Laya/HTTP-first calibrated decision gating (`laya_local` -> optional `kev_local` -> `jev_api` -> `calibrated_heuristic` offline fallback) scores typed questions (`is_opportunity`, `field_fit`, `fully_funded`, `egypt_eligible`, `gpa_clear`, `priority_score`) before generative extraction, routing survivors to `fast_extractors` / `strong_extractors` (`src/ai/extract.py`, `src/ai/prompts.py`, `src/core/matcher.py` `evaluate_opportunity_tiered()`, `src/pipeline/evaluate.py`). Verified offline with `local_calibrated` (`heuristic-v1`, without live Laya/Kev/Jev servers) on the frozen, leak-free 300-item stratified gold set (`data/gold/gold_v1.jsonl` + `data/gold/gold_v1.manifest.json`, `sha256: 9c2b59a2570346be97224bf67b56b8459359eedb2d52b50cae39d7925c05e73f`) with `0 / 117` (`0.00%`) `Green` false negatives, Brier `0.2398`, and `5.91%` modeled cost reduction (`docs/reports/epic-c-eval-report.md`).
- **Key Rotation & Cascade:** Cycles through comma-separated `GROQ_API_KEYS` (`openai/gpt-oss-120b` by default) on HTTP `429`/`503`/quota errors, then cascades to `GEMINI_API_KEYS` across `GEMINI_MODELS` (`gemini-2.5-flash`, `gemini-2.0-flash`, `gemini-3-flash-preview`). Local evaluation via Ollama (`USE_OLLAMA=True`, default `OLLAMA_MODEL=llama3.1`) is also supported.
- **Leased SQLite Queue & Transient Error Preservation:** `src/store/queue.py` provides atomic, multi-process-safe leasing, heartbeats, retries, and acknowledgements over `ingest_queue` (with `src/core/queue_store.py` preserving `data/scraped_backlog.json` compatibility and PID lock `data/backlog_evaluation.lock`). Repeated validation/parse failures are recorded in `data/dead_letter_queue.jsonl`.
- **Normalized ISO Dates & Staleness Protection:** Deadlines and scraped dates are normalized to `YYYY-MM-DD` (plus `Rolling`, `Closed`, `Unspecified`) via `src/core/dates.py`.

### 3. Canonical Store, Analytics Lake, Lifecycle & Desktop UI
- **SQLite WAL Canonical Store (`src/store/`, `src/core/store.py`):** `src/store/schema.sql` and `src/store/migrate.py` manage 11 versioned tables in `data/processed_history.db` (`schema_migrations`, `opportunities`, `evaluations`, `ingest_queue`, `processed_hashes`, `suppressed_hashes`, `sources`, `source_observations`, `raw_documents`, `profiles`, `applications`). `src/store/identity.py` unifies URL/title alias deduplication (`[GS]`/`[GSS]`/`[HS]`/`[CS]`/`[CTS]`/`[OG]`), `src/store/import_excel.py` provides idempotent multi-sheet `.xlsx`/CSV import with `--dry-run` and `legacy_import` evaluations, and `src/store/writer.py` + `src/store/export_excel.py` project `scholarships_tracker.xlsx` strictly from SQLite (with `scholarships_tracker.xlsx.lock` and `data/pending_exports.csv` fallback when Excel is open).
- **Parquet Lake & DuckDB Analytical Marts (`src/analytics/`):** `python -m src.analytics build` exports canonical SQLite tables to `data/lake/*.parquet`, and DuckDB SQL marts (`mart_source_funnel`, `mart_score_distribution`, `mart_deadline_calendar`, `mart_dup_rate`) query the lake directly with no Excel in the loop.
- **Lexical/Semantic Embeddings & Read-Only Near-Duplicate Scan (`src/ai/embed.py`, `src/ai/cli.py`):** `LocalSemanticEmbedder` (`local-tfidf-ngram-v1`, `dim=256`, deterministic lexical TF-IDF character/word n-gram projection with zero extra runtime dependencies, plus pluggable neural `OllamaEmbedder`/`GeminiEmbedder`) indexes opportunities, `raw_documents`, and `profiles` from read-only SQLite (`?mode=ro`) into `data/lake/embeddings.parquet` (+ `embeddings.manifest.json`) and queries via DuckDB `array_cosine_similarity` (`python -m src.ai <embed-build|search|near-dups>`). Live `data/processed_history.db` verification indexed `1,056` opportunities and flagged read-only near-duplicates (`Trento Excellence Grants` vs `University of Trento Excellence Grants` at `0.9916`, zero auto-merges).
- **Paper/SOP Review & Multi-Profile Applier Assistant (`src/assist/`, `config/profiles/`):** Rubric-driven YAML document reviewer (`src/assist/rubrics/{sop_review,paper_review}.yaml`, `src/assist/review.py` `review_document` with verified substring `EvidenceSpan` offsets and `detect_unsupported_claims` citing both document and opportunity verbatim quotes), data-driven multi-profile support (`config/profiles/{physics_msc_template,cs_phd_template}.yaml`, `src/assist/profiles.py`), readiness checklists & RFC 5545 ICS deadline calendar export (`src/assist/applier.py`, `src/assist/cli.py`, `python -m src.cli assist`). Enforces hard security boundaries (`FORBIDDEN_CREDENTIAL_KEYS` raises `ValueError`, zero outbound HTTP/submission imports).
- **Modular Pipeline, Unified CLI & Telemetry (`src/pipeline/`, `src/cli.py`, `src/telemetry.py`):** Stages are split into `src/pipeline/` (`ingest.py`, `hydrate.py`, `evaluate.py`, `persist.py`, `export.py`) behind `python -m src.cli` (`ingest`, `evaluate`, `export`, `run-all`, `clean`, `analytics`, `sources`, `ai`, `assist`, `baseline`, `desktop`), while `src/main.py`, `run_all.py`, and `src/utils/daily_runner.py` delegate to the modular pipeline and `RunRecorder` (`data/telemetry/runs.jsonl`, tracking per-stage ms, Groq/Gemini/Ollama call & token usage, Excel IO timings, and per-source yield).
- **Suppression & Archiving (`src/utils/clean_excel.py`):** Deletes expired deadlines and low-fit (`Red`, `< 50`) rows from SQLite, moves `Done`/`Applied`/`Completed`/`Submitted` rows to `Archive_Done_Applied`, records suppressed keys in `suppressed_hashes`, and re-projects Excel via `src/store/export_excel.py`.
- **Desktop Application (`python -m src.desktop` / `HunterApp.bat`):** pywebview desktop window (and `--serve` browser preview) for inspecting SQLite-backed opportunities, marking rows `Active`/`Applied`/`Done`, running scrapers, harvesting seed/roundup URLs, running `source_provenance` and `upstream_backfill` tasks, cleaning the tracker, checking API keys, and configuring Windows Task Scheduler daily sweeps (`RunDaily.bat`).

### 4. Reproducible Environment, Lint & CI
- **Packaging & Lockfile (`pyproject.toml`, `uv.lock`):** Managed via `uv` (`uv.lock` is tracked in git via `!uv.lock` in `.gitignore`) with `[tool.ruff.lint]` (`select = ["E", "F"]`, `ignore = ["E402", "E501"]`) and `[tool.pytest.ini_options]`.
- **Continuous Integration (`.github/workflows/ci.yml`):** Runs `uv sync --frozen --dev --python 3.12`, `ruff check .`, and `pytest -q` across the offline test suite (`tests/`).

---

## Quickstart Guide

### 1. Prerequisites & Clone
- **Python 3.11+** (`requires-python = ">=3.11"` in `pyproject.toml`; CI uses Python `3.12` via `uv`)
- Node.js (optional, only required for legacy inline JS fallback in `catchthatscholarship.py` if `DATA_URL` is absent)

```bash
git clone https://github.com/Abdulrahman-MA/ScholarshipsHunter.git
cd ScholarshipsHunter
```

### 2. Set Up Virtual Environment & Dependencies

Using `uv` (recommended — uses `pyproject.toml` and `uv.lock`):
```powershell
uv sync --frozen --dev --python 3.12
.venv\Scripts\Activate.ps1
playwright install chromium
```

Or using standard `pip`:
```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
playwright install chromium
```

### 3. Configure Environment & Evaluation Profile
Copy `.env.example` to `.env`:
```bash
cp .env.example .env
```
Open `.env` and set your API keys and optional model overrides:
```env
GROQ_API_KEYS=gsk_your_key_1,gsk_your_key_2
GEMINI_API_KEYS=your_gemini_key_1,your_gemini_key_2

# Optional overrides
# GROQ_MODEL=openai/gpt-oss-120b
# GEMINI_MODELS=gemini-2.5-flash,gemini-2.0-flash,gemini-3-flash-preview
USE_OLLAMA=False
OLLAMA_MODEL=llama3.1
```

> **Note:** The high-level applicant evaluation summary constant (`APPLICANT_PROFILE`) used inside LLM prompts lives in `src/core/config.py`. Full local CV/dossier files (`*PROFILE*.md`) are gitignored and never tracked.

---

## Running Scholarships Hunter

- **Primary interactive UI:** Desktop App (`python -m src.desktop` / `HunterApp.bat`)
- **Primary CLI entrypoint:** Unified CLI (`python -m src.cli <command>`, opt-in System-1 tiering via `--tiered` or `HUNTER_TIERED_AI=1`)
- **Legacy Windows convenience wrappers:** `HunterMenu.bat` (interactive menu) and `RunDaily.bat` (scheduled daily sweep)

### Option A: Desktop Application (`HunterApp.bat`)
Double-click `HunterApp.bat` or launch via Python:
```bash
python -m src.desktop
```
Available flags on `python -m src.desktop`:
- `--debug`: Enable pywebview developer tools.
- `--serve`: Serve the UI over loopback HTTP (`127.0.0.1`) to a normal browser using live data (authenticated via a per-launch `#token=` fragment).
- `--port <port>`: Port for `--serve` (default `8765`).
- `--no-browser`: With `--serve`, print the tokenized URL without opening a browser tab automatically.

```bash
python -m src.desktop --serve --port 8765 --no-browser
```

### Option B: Interactive Windows Control Panel (`HunterMenu.bat`)
Double-click `HunterMenu.bat` (or run it in a terminal) to open the menu:

```text
==================================================
      SCHOLARSHIPS HUNTER - CONTROL PANEL
==================================================

[1]  Run All Upstream Portals & Seed Links (FullyScholarships, GlobalGleaning, Bright, PEW, EuroMag)
[2]  Run Catch That Scholarship (Fast JSON)
[3]  Run GradSchoolShopper (Fast CSV)
[4]  Run ProFellow (Hybrid Browser/AI)
[5]  Run WeMakeScholars (Hybrid Browser/AI)
[6]  Run Scholarships Corner (Fast REST API)
[7]  Run MastersPortal (Hybrid Browser/AI)
[8]  Run Hussain Silat (Italian Public Universities Directory)
[9]  Process Pending Backlog Queue (Ultra-Fast Groq AI)
[10] Run ALL Scrapers Concurrently (Async Orchestrator)
[11] Launch Browser for Auto-Preload and Manual Logins (ProFellow, WeMakeScholars, MastersPortal)
[12] Clean Excel Sheet (Purge Stale Deadlines, Archive Done/Applied & Low-Fit)
[13] Manual Link Evaluator (Paste a URL for instant AI assessment)
[14] Run Deep AI Website Evaluator (Ultra-Fast 120B Model)
[15] Run OpportunityGenie Catalog (Fast JSON API)
[16] Harvest a Seed / Roundup URL (Multi-link spider)
[17] Exit
```

### Option C: Automated Daily Sweep, Unified CLI & Targeted Runs
Run the full 3-step daily pipeline (`run_all.py` -> `deep_evaluator.py --auto --all-sources --limit 100` -> `clean_excel.py --auto`) via `RunDaily.bat` or Python directly:
```bash
RunDaily.bat
python src/utils/daily_runner.py --force
```
`daily_runner.py` enforces a date-gate (`data/last_daily_run.txt`) so repeated runs on the same day exit cleanly unless `--force` is passed.

Unified modular CLI (`python -m src.cli`) backed by `src/pipeline/` (`ingest.py`, `hydrate.py`, `evaluate.py`, `persist.py`, `export.py`) and `src/telemetry.py` (`data/telemetry/runs.jsonl`), while `src/main.py`, `run_all.py`, `HunterMenu.bat`, `HunterApp.bat`, and `RunDaily.bat` remain compatible:
```bash
# Unified CLI (Phase 0 / Epic E & Epic C; tiered System-1 gating is opt-in via --tiered)
python -m src.cli run-all
python -m src.cli run-all --tiered
python -m src.cli ingest --sources all
python -m src.cli evaluate --mode backlog --limit 0
python -m src.cli evaluate --mode backlog --limit 0 --tiered
python -m src.cli export --lake
python -m src.cli clean --auto
python -m src.cli baseline --output data/reports/baseline-report.md

# System-1 Decision Gate, Model Registry & Gold Set Evaluation (Epic C)
python -m src.ai models
python -m src.ai health
python -m src.ai decide --text "Fully funded PhD fellowship in theoretical physics at CERN"
python -m src.ai eval-gold --output data/reports/epic-c-eval-report.md
python -m src.cli ai eval-gold --output data/reports/epic-c-eval-report.md

# Semantic Embeddings & Read-Only Near-Duplicate Scan (Epic D / D1)
python -m src.ai embed-build
python -m src.ai search --query "fully funded theoretical physics graduate fellowship" --top-k 5
python -m src.ai near-dups --threshold 0.90

# Paper/SOP Review, Multi-Profile Checklists & ICS Calendar (Epic D / D2 & D3)
python -m src.assist rubrics
python -m src.assist review --doc sop.txt --key <canonical_key> --rubric sop_review
python -m src.assist profiles --sync-store
python -m src.assist checklist --profile physics_msc_template --key <canonical_key>
python -m src.assist ics --limit 15 --days 14,7,1 --output data/reports/deadlines.ics
python -m src.cli assist profiles

# Compatibility & direct scraper invocations
python run_all.py
python src/scrapers/portal_feeds.py --portal all --pages 2 --include-seeds
python src/scrapers/portal_feeds.py --seed-url https://brightscholarship.com/top-10-scholarships-in-france/
python src/scrapers/opportunitygenie.py
python src/utils/clean_excel.py --auto
python src/main.py --mode backlog

# Canonical SQLite Store & Excel Projection (Epic A)
python -m src.store.import_excel --input scholarships_tracker.xlsx --dry-run
python -m src.store.export_excel --output scholarships_tracker.xlsx

# Parquet Lake & DuckDB Analytical Marts (Epic A)
python -m src.analytics build
python -m src.analytics funnel
python -m src.analytics scores
python -m src.analytics deadlines
python -m src.analytics dups

# Source Provenance, Pruning Policy & Upstream Direct Backfill (Epic B)
python -m src.sources list
python -m src.sources provenance --output data/reports/source_provenance.md
python -m src.sources prune
python -m src.sources backfill --source all --limit 25 --enqueue
```

#### Development Verification (CI & Local)
```bash
ruff check .
pytest -q
```

---

## Excel Output Structure (`scholarships_tracker.xlsx`)

Evaluated opportunities are projected to `scholarships_tracker.xlsx` with conditional formatting (`Archive_Done_Applied` stores rows marked `Done`, `Applied`, `Completed`, or `Submitted`):

| Column | Description |
| :--- | :--- |
| **Category** | `Green` (>= 75, Top Fit) \| `Yellow` (50-74) \| `Red` (< 50) |
| **Title** | Opportunity / Fellowship Name |
| **Type** | Degree level (MSc, PhD, Research Fellowship, Internship) |
| **Deadline** | Normalized `YYYY-MM-DD`, `Rolling`, `Closed`, or `Unspecified` |
| **Funding** | Funding terms (e.g., Fully Funded, Tuition + Stipend, Partial, DSU Regional) |
| **Fields** | Extracted academic specialties |
| **Link** | Clickable hyperlink to official application portal |
| **Action Items** | Immediate next step required from the applicant |
| **Institution/Country** | Host university or country |
| **Scraped Date** | Normalized `YYYY-MM-DD` date of capture |
| **Web Source** | Platform origin |
| **Match Score** | Fit score from 0-100 |
| **AI Rationale** | Concise explanation of match score and funding details |
| **Deep Checked** | Full-page deep evaluation indicator |
| **Status** | Lifecycle state (`Active`, `Applied`, `Done`) |

---

## Privacy & Security

- **Zero Hardcoded Secrets:** All API keys are loaded from `.env` or system environment variables.
- **Session Protection:** Browser cache directories (`data/*_session/`) are excluded via `.gitignore`.
- **Concurrency Locks:** Local `.lock` files (`data/backlog_io.lock`, `data/backlog_evaluation.lock`, `data/daily_runner.lock`, `scholarships_tracker.xlsx.lock`) and SQLite WAL mode coordinate concurrent access across processes.

---

## Documentation

- [Documentation Sitemap](docs/SITEMAP.md)
- [Desktop API Contract](docs/design/desktop-api.md)
- [Master Implementation Plan](docs/plans/2026-11-03-scholarships-hunter-master-implementation-plan.md)
- [Roadmap & Issue Index](docs/roadmap/issues.md)
- [Phase 0 Baseline Telemetry Report](docs/reports/phase-0-baseline-report.md)
- [Epic B Source Provenance Report](docs/reports/epic-b-provenance-report.md)
- [Epic C Gold-Set Evaluation Report](docs/reports/epic-c-eval-report.md)
- [Epic D Assistants & Verification Report](docs/reports/epic-d-assistants-report.md)
- [Model & Tiering Registry](config/models.yaml)
- [Workspace Guidelines & Privacy Invariants](GEMINI.md)
- [Source Package Overview](src/README.md)

---

## License
MIT License. Free for academic, personal, and open-source use.
