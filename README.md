# 🎓 Scholarships Hunter: Autonomous Multi-Source Scholarship & Fellowship Intelligence Engine

An enterprise-grade, autonomous scholarship hunting and matching engine built for graduate candidates (MSc/PhD) in **Physics, Theoretical Physics, High-Energy Physics (HEP), Astrophysics, Computational & Plasma Physics**.

Scholarships Hunter continuously crawls, extracts, deduplicates, and evaluates academic opportunities across **upstream WP REST / Sitemap / RSS scholarship portals, OpportunityGenie, seed & roundup pages, and specialized academic directories** using a multi-key rotating pool of **Groq LPUs (Llama 3.3 70B/120B)** and **Google Gemini Flash**.

---

## 🌟 Key Architecture & Capabilities

```
                                  Scholarships Hunter
                                          │
     ┌──────────────────┬─────────────────┼─────────────────┬──────────────────┐
     ▼                  ▼                 ▼                 ▼                  ▼
Portal Feeds       OpportunityGenie  CatchThatScholarship GradSchoolShopper  ProFellow /
(7 Portals + Seeds) (Fast JSON API)    (Fast JSON)       (AIP Directory)   WeMakeScholars /
WP REST/Sitemap/RSS                                                        MastersPortal
     │                  │                 │                 │                  │
     └──────────────────┴─────────────────┼─────────────────┴──────────────────┘
                                          │
                           ┌──────────────┴──────────────┐
                           ▼                             ▼
                   Scholarships Corner        Hussain Silat (Italy DSU) &
                   (WordPress REST API)       Seed / Roundup Link Harvester
                                          │
                                          ▼
                      Happy-Eyeballs HTTP Client + Stealth Browser Contexts
                     + Atomic Queue Store & File Lock Concurrency Shield
                                          │
                                          ▼
                      Multi-Key AI Rotation Engine (Groq + Gemini Pools)
                     (SQLite processed/suppressed dedup + 1.5s Rate Pacing)
                                          │
                                          ▼
                       Excel: scholarships_tracker.xlsx
                  (15-Column Schema + Archive_Done_Applied Worksheet)
```

### 1. Multi-Source Crawlers & Seed Harvesters
- **Upstream Portal Feeds (`portal_feeds.py`):** Multi-adapter harvester covering **FullyScholarships**, **GlobalGleaning**, **BrightScholarship**, **ScholarshipsCorner**, **OpportunitiesCorners** (WP REST API + RSS fallback), **Premium-Essay-Writers**, and **EuroMag** (XML Sitemap + section discovery), plus recursive seed/roundup listicle fan-out and shortener (`tinyurl.com`, `bit.ly`, etc.) unrolling.
- **OpportunityGenie (`opportunitygenie.py`):** Fast JSON catalog ingestion with direct `/s/<uuid>` share-link resolution and official application link extraction.
- **Catch That Scholarship:** High-speed internal JavaScript database extraction with deterministic scoring.
- **GradSchoolShopper:** Live AIP (American Institute of Physics) directory ingestion across graduate programs, pre-filtered for theoretical, particle, cosmology, and quantum tracks.
- **ProFellow:** Stealth Chromium crawler equipped to handle protected fellowship search cards.
- **WeMakeScholars:** Multi-page pagination scraper with dynamic lazy-load hydration for Physics and Applied Sciences.
- **Scholarships Corner:** High-throughput WordPress REST API extractor pulling verified scholarship posts.
- **MastersPortal (Physics & Astronomy):** Automated search directory sweep extracting university-funded MSc degree programs.
- **Hussain Silat (Italy Public Universities):** Directory parser binding Italian public universities to Regional DSU Full-Ride grant metadata.

### 2. Multi-Key Rotating AI Pool & Safe Queueing
- **Zero Rate-Limit Bottlenecks:** Configured with an auto-cycling pool of API keys (Groq LPU + Google Gemini). If a key encounters a `429: Rate Limit Exceeded`, the system fails over to the next healthy key in the pool.
- **Transient Error Preservation:** If API keys are missing or exhausted, items remain safely in `data/scraped_backlog.json` without losing data.
- **Normalized ISO Dates & Staleness Protection:** Deadlines and scraped dates are normalized to `YYYY-MM-DD` (plus `Rolling`, `Closed`, `Unspecified`), and expired opportunities are filtered and archived cleanly.

### 3. Concurrency, Lifecycle & Desktop UI
- **Atomic Queue & File Locks:** Thread-safe SQLite (`processed_hashes`, `suppressed_hashes`) and file-level `.lock` synchronization prevent collisions during parallel `run_all.py` sweeps.
- **Zombie Suppression & Archiving:** `clean_excel.py` purges expired deadlines and low-fit rows, moves `Done`/`Applied` rows to the `Archive_Done_Applied` worksheet, and records suppressed keys in SQLite so removed entries are never re-scraped.
- **Desktop Dashboard (`python -m src.desktop`):** Native pywebview window (and `--serve` browser preview) for inspecting opportunities, marking rows `Applied`/`Done`, running sources, harvesting seed/roundup URLs, cleaning the tracker, checking API keys, and scheduling daily sweeps.

---

## 🚀 Quickstart Guide

### 1. Clone the Repository
```bash
git clone https://github.com/your-username/ScholarshipsHunter.git
cd ScholarshipsHunter
```

### 2. Set Up Virtual Environment & Dependencies
```bash
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
playwright install chromium
```

### 3. Configure Your Environment Variables
Copy `.env.example` to `.env`:
```bash
cp .env.example .env
```
Open `.env` and add your API keys:
```env
GROQ_API_KEYS=gsk_your_key_1,gsk_your_key_2
GEMINI_API_KEYS=your_gemini_key_1,your_gemini_key_2

USE_OLLAMA=False
OLLAMA_MODEL=llama3.1
```

---

## 🖥️ Running Scholarships Hunter

### Option A: Desktop Application
```bash
python -m src.desktop
```
Or serve the real-data browser preview locally:
```bash
python -m src.desktop --serve --no-browser
```

### Option B: Interactive Windows Control Panel
Double-click `HunterMenu.bat` (or run it in your terminal) to open the control panel:

```
==================================================
      SCHOLARSHIPS HUNTER - CONTROL PANEL
==================================================
 [1]  Run All Upstream Portals & Seed Links (7 Portals + Seeds)
 [2]  Run Catch That Scholarship (Fast JSON)
 [3]  Run GradSchoolShopper (Fast CSV)
 [4]  Run ProFellow (Hybrid Browser/AI)
 [5]  Run WeMakeScholars (Hybrid Browser/AI)
 [6]  Run Scholarships Corner (Fast REST API)
 [7]  Run MastersPortal (Hybrid Browser/AI)
 [8]  Run Hussain Silat (Italian Public Universities Directory)
 [9]  Process Pending Backlog Queue (Ultra-Fast Groq AI)
 [10] Run ALL Scrapers Concurrently (Async Orchestrator)
 [11] Launch Browser for Auto-Preload and Manual Logins (Portals)
 [12] Clean Excel Sheet (Purge Stale Deadlines, Archive Done/Applied & Low-Fit)
 [13] Manual Link Evaluator (Paste a URL for instant AI assessment)
 [14] Run Deep AI Website Evaluator (Ultra-Fast 120B Model)
 [15] Run OpportunityGenie Catalog (Fast JSON API)
 [16] Harvest a Seed / Roundup URL (Multi-link spider)
 [17] Exit
```

### Option C: Automated Orchestrator & Targeted CLI Sweeps
```bash
python run_all.py

python src/scrapers/portal_feeds.py --portal all --pages 2 --include-seeds
python src/scrapers/portal_feeds.py --seed-url https://brightscholarship.com/top-10-scholarships-in-france/
python src/scrapers/opportunitygenie.py
python src/utils/clean_excel.py --auto
python src/main.py --mode backlog
```

---

## 📊 Excel Output Structure (`scholarships_tracker.xlsx`)

Evaluated opportunities are exported and styled with automatic conditional formatting (`Archive_Done_Applied` holds completed/applied entries):

| Column | Description |
| :--- | :--- |
| **Category** | 🟢 `Green` (Score $\ge 75$, Top Fit) \| 🟡 `Yellow` (Score $50-74$) \| 🔴 `Red` (Score $< 50$) |
| **Title** | Opportunity / Fellowship Name |
| **Type** | Degree level (MSc, PhD, Research Fellowship, Internship) |
| **Deadline** | Normalized `YYYY-MM-DD`, `Rolling`, `Closed`, or `Unspecified` |
| **Funding** | Fully Funded (Tuition + Stipend + Airfare) / Partial / DSU Regional |
| **Fields** | Extracted academic specialties |
| **Link** | Clickable hyperlink to official application portal |
| **Action Items** | Immediate next step required from the applicant |
| **Institution/Country**| Host university or country |
| **Scraped Date** | Normalized `YYYY-MM-DD` date of capture |
| **Web Source** | Platform origin |
| **Match Score** | Fit score from $0$ to $100$ |
| **AI Rationale** | Concise explanation of match score and funding guarantee |
| **Deep Checked** | Full-page deep verification indicator |
| **Status** | Lifecycle state (`Active`, `Applied`, `Done`) |

---

## 🔒 Privacy & Security

- **Zero Hardcoded Secrets:** All API keys are loaded strictly from `.env` or system environment variables.
- **Session Protection:** All browser cache directories (`data/*_session/`) are strictly excluded via `.gitignore`.
- **Concurrency Locks:** Distributed `.lock` files prevent conflicting read/writes between processes.

---

## 📄 License
MIT License. Free for academic, personal, and open-source use.
