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
Portal Feeds  OpportunityGenie  CatchThatScholarship  GradSchoolShopper ProFellow /    Hussain Silat
(7 Portals +  (JSON Catalog     (DATA_URL JSON /      (AIP Directory    WeMakeScholars /(Italy Public
Seed Links)   + /s/<uuid>)      Inline JS Fallback)   CSV)              MastersPortal  Universities
WP REST /                                                               (HTTP +        + DSU)
Sitemap / RSS                                                           Stealth Browser)
 └──────────────┴────────────────┴──────────┬──────────┴────────────────┴──────────────┘
                                            │
                                            ▼
                        Happy-Eyeballs HTTP Client + Stealth Browser Contexts
                       + Atomic Queue Store (`data/scraped_backlog.json`) & File Locks
                                            │
                                            ▼
                        Rotating AI Evaluation Pool (Groq + Gemini / Ollama)
                       (1.5s Rate Pacing + `data/dead_letter_queue.jsonl` DLQ)
                                            │
                                            ▼
                    Canonical SQLite WAL Store (`data/processed_history.db` via `src/core/store.py`)
                    (opportunities, evaluations, ingest_queue, processed_hashes, suppressed_hashes)
                                            │
                                            ▼
                     Synchronized Excel Projection (`scholarships_tracker.xlsx`)
                        (15-Column Schema + `Archive_Done_Applied` Worksheet)
```

### 1. Multi-Source Crawlers & Seed Harvesters
- **Upstream Portal Feeds (`src/scrapers/portal_feeds.py`):** Multi-adapter harvester covering **FullyScholarships**, **GlobalGleaning**, **BrightScholarship**, **ScholarshipsCorner** (also exposed via `src/scrapers/scholarshipscorner.py`), **OpportunitiesCorners** (WP REST API + RSS fallback), **Premium-Essay-Writers**, and **EuroMag** (XML Sitemap + section discovery), plus recursive seed/roundup listicle fan-out and shortener (`tinyurl.com`, `bit.ly`, etc.) unrolling.
- **OpportunityGenie (`src/scrapers/opportunitygenie.py`):** JSON catalog ingestion with `/s/<uuid>` share-link resolution and official application link extraction.
- **Catch That Scholarship (`src/scrapers/catchthatscholarship.py`):** `DATA_URL` JSON catalog extraction (with legacy inline `scholarshipDatabase` JS fallback) and deterministic profile scoring.
- **GradSchoolShopper (`src/scrapers/gradschoolshopper.py`):** AIP (American Institute of Physics) graduate program CSV ingestion filtered for theoretical, particle, cosmology, computational, plasma, and quantum tracks.
- **ProFellow (`src/scrapers/profellow.py`):** Stealth Chromium crawler with persistent session handling (`data/profellow_session/`) for fellowship search cards.
- **WeMakeScholars (`src/scrapers/wemakescholars.py`):** HTTP-first pagination scraper with Stealth Chromium fallback (`data/wemakescholars_session/`) for Physics and Applied Sciences.
- **MastersPortal (`src/scrapers/mastersportal.py`):** Stealth Chromium directory sweep (`data/mastersportal_session/`) extracting university-funded MSc degree programs.
- **Hussain Silat (`src/scrapers/hussainsilat.py`):** Italian public university directory parser pairing entries with Regional DSU funding metadata.

### 2. Multi-Key Rotating AI Pool & Safe Queueing
- **Key Rotation & Cascade:** Cycles through comma-separated `GROQ_API_KEYS` (`openai/gpt-oss-120b` by default) on HTTP `429`/`503`/quota errors, then cascades to `GEMINI_API_KEYS` across `GEMINI_MODELS` (`gemini-2.5-flash`, `gemini-2.0-flash`, `gemini-3-flash-preview`). Local evaluation via Ollama (`USE_OLLAMA=True`, default `OLLAMA_MODEL=llama3.1`) is also supported.
- **Transient Error Preservation:** When API keys are missing or exhausted, items remain in `data/scraped_backlog.json` under file-locked atomic I/O (`src/core/queue_store.py`) and PID lock (`data/backlog_evaluation.lock`). Repeated validation/parse failures are recorded in `data/dead_letter_queue.jsonl`.
- **Normalized ISO Dates & Staleness Protection:** Deadlines and scraped dates are normalized to `YYYY-MM-DD` (plus `Rolling`, `Closed`, `Unspecified`) via `src/core/dates.py`.

### 3. Canonical Store, Lifecycle & Desktop UI
- **SQLite WAL Canonical Store (`src/core/store.py`):** `data/processed_history.db` stores `opportunities`, `evaluations`, `ingest_queue`, `processed_hashes`, and `suppressed_hashes`. `scholarships_tracker.xlsx` acts as a synchronized Excel projection protected by `scholarships_tracker.xlsx.lock` (with `data/pending_exports.csv` fallback when Excel is locked by another program).
- **Suppression & Archiving (`src/utils/clean_excel.py`):** Deletes expired deadlines and low-fit (`Red`, `< 50`) rows from active rows, moves `Done`/`Applied`/`Completed`/`Submitted` rows to the `Archive_Done_Applied` worksheet, and records suppressed keys in `suppressed_hashes` so removed entries are not re-ingested.
- **Desktop Application (`python -m src.desktop` / `HunterApp.bat`):** pywebview desktop window (and `--serve` browser preview) for inspecting opportunities, marking rows `Active`/`Applied`/`Done`, running sources, harvesting seed/roundup URLs, cleaning the tracker, checking API keys, and configuring Windows Task Scheduler daily sweeps (`RunDaily.bat`).

---

## Quickstart Guide

### 1. Prerequisites & Clone
- **Python 3.12+** (`uv` or `pip`)
- Node.js (optional, only required for legacy inline JS fallback in `catchthatscholarship.py` if `DATA_URL` is absent)

```bash
git clone https://github.com/Abdulrahman-MA/ScholarshipsHunter.git
cd ScholarshipsHunter
```

### 2. Set Up Virtual Environment & Dependencies

Using `uv`:
```powershell
uv venv .venv
.venv\Scripts\Activate.ps1
uv pip install -r requirements.txt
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

### Option C: Automated Daily Sweep & Targeted CLI Runs
Run the full 3-step daily pipeline (`run_all.py` -> `deep_evaluator.py --auto --all-sources --limit 100` -> `clean_excel.py --auto`) via `RunDaily.bat` or Python directly:
```bash
RunDaily.bat
python src/utils/daily_runner.py --force
```
`daily_runner.py` enforces a date-gate (`data/last_daily_run.txt`) so repeated runs on the same day exit cleanly unless `--force` is passed.

Targeted CLI commands:
```bash
python run_all.py
python src/scrapers/portal_feeds.py --portal all --pages 2 --include-seeds
python src/scrapers/portal_feeds.py --seed-url https://brightscholarship.com/top-10-scholarships-in-france/
python src/scrapers/opportunitygenie.py
python src/utils/clean_excel.py --auto
python src/main.py --mode backlog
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
- [Workspace Guidelines & Privacy Invariants](GEMINI.md)
- [Source Package Overview](src/README.md)

---

## License
MIT License. Free for academic, personal, and open-source use.
