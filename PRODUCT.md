# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Graduate scholarship and fellowship applicants (MSc, PhD, Direct PhD, research internships, and summer schools) across academic disciplines—initially built for Physics candidates and now designed as a shareable, multi-profile local workspace supporting different fields and applicant profiles (e.g., Physics MSc/Direct PhD, CS/ML PhD, and custom SQLite-stored profiles).

Primary jobs when opening the desktop app:
- Triage active opportunities, upcoming deadlines, and AI match scores with minimal friction (filter, inspect rationale/action items, open links, mark Applied/Done, or re-evaluate).
- Run and monitor multi-source scrapers, upstream direct backfills, backlog evaluation, and live streaming logs without losing workspace context.
- Explore analytical marts (source funnel, score distribution, deadline calendar, duplicate/suppression rates) and run local semantic search or read-only near-duplicate scans.
- Audit application readiness via profile-aware checklists, rubric-verified SOP/paper reviews (with verbatim evidence spans and contradiction flags), and RFC 5545 `.ics` deadline calendar exports.
- Maintain tracker hygiene (clean stale/low-fit/done rows, open Excel projection, verify API key health, configure Windows Task Scheduler daily sweeps).

## Product Purpose

Scholarships Hunter is an autonomous, local-first multi-source scholarship hunting, AI evaluation, and application-preparation workstation. It replaces scattered spreadsheets and CLI scripts with a single desktop workspace where applicants can discover, evaluate, prioritize, audit, and act on graduate funding opportunities backed by a canonical SQLite store.

Success means an applicant can scan hundreds of opportunities effortlessly, act on status/re-evaluation in one click or keyboard shortcut, monitor scraper runs and live logs clearly, and prepare tailored, contradiction-free applications across profiles.

## Positioning

Unlike generic bookmark trackers or cloud scholarship aggregators, Scholarships Hunter combines an automated local multi-source harvester (WP REST/Sitemap/RSS portals, direct feeds like INSPIRE-HEP/CERN/ICTP/EURAXESS, hybrid stealth crawlers), a rotating multi-key LLM evaluation pipeline (Groq/Gemini/Ollama + System-1 decision gate), a DuckDB/Parquet analytics & local semantic-embedding engine, and a rubric-verified SOP contradiction detector and eligibility checklist generator—all running locally with strict privacy and zero credential storage.

## Operating Context

- Runs locally as a `pywebview` desktop window (`python -m src.desktop` / `HunterApp.bat`, default `1280×820`, minimum `1024×680`) and as a loopback browser preview (`python -m src.desktop --serve`, `127.0.0.1` with per-launch `#token=` authentication).
- Canonical source of truth is SQLite WAL (`data/processed_history.db`); `scholarships_tracker.xlsx` is a synchronized Excel projection (`Archive_Done_Applied` holds archived Done/Applied rows).
- Analytical marts and local vector search run over `data/lake/*.parquet` via DuckDB (`src/analytics/`, `src/ai/embed.py`).
- Applicant profiles live in `config/profiles/*.yaml` and the SQLite `profiles` table (`src/assist/profiles.py`); rubrics live in `src/assist/rubrics/*.yaml`.
- Used in focused daily triage sessions (checking closing deadlines, newly scraped fits, and backlog counts) as well as deeper preparation sessions (running scrapers, analyzing source yield, checking near-duplicates, reviewing SOP drafts, and exporting deadline reminders).

## Capabilities and Constraints

- **UI architecture:** Zero-build vanilla HTML/CSS/JS served from `src/desktop/ui/` (`index.html`, `styles.css`, `app.js`, `http-bridge.js`) communicating with `src/desktop/bridge.py` (`window.pywebview.api.*` / `POST /api/<method>`). Must not reintroduce `mock.js`; must preserve `http-bridge.js`.
- **Security & CSP:** Loopback server enforces strict CSP (`script-src 'self'`, `connect-src 'self'`, `frame-ancestors 'none'`, `object-src 'none'`), DNS-rebinding host checks, 64 KiB POST body cap, and `X-Hunter-Token`. Never expose raw API keys (always masked as `gsk_····a91f`); never store credentials/PII in profiles (`FORBIDDEN_CREDENTIAL_KEYS`); never auto-merge near-duplicates (read-only review).
- **Privacy & Git hygiene:** Personal applicant dossiers (`*PROFILE*.md`), active `.xlsx` trackers, `.env`, and browser sessions (`data/*_session/`) are strictly local and never committed.
- **Compatibility:** Preserve all existing `Api` method contracts and offline test suites (`tests/test_desktop.py`, `tests/test_desktop_live.py`, `ruff check .`, `pytest -q`) while extending `src/desktop/bridge.py` cleanly for Analytics marts, Semantic Search / Near-Duplicates, Profiles, SOP/Paper Review, Checklists, and ICS Export.
- **Existing pain points to eliminate:** Hard-to-scan dense tables and detail views; high-friction navigation, filtering, and status updates; awkward source/argument controls and cramped live log monitoring; lack of keyboard ergonomics and clear loading/empty/error/running states.

## Evidence on Hand

- Live local SQLite store (`data/processed_history.db`), Parquet analytical lake (`data/lake/*.parquet`), semantic embeddings index (`data/lake/embeddings.parquet`), and run telemetry (`data/telemetry/runs.jsonl`) are present locally for live testing via `--serve`.
- Shipped multi-profile templates: `config/profiles/physics_msc_template.yaml` and `config/profiles/cs_phd_template.yaml`.
- Shipped document review rubrics: `src/assist/rubrics/sop_review.yaml` and `src/assist/rubrics/paper_review.yaml`.
- Real API contract documented in `docs/design/desktop-api.md`.
- Absence to respect: No cloud sync, no automated portal submission, no fake/mock-data mode, and no personal applicant PII embedded in UI chrome.

## Product Principles

1. **Instant operational clarity:** Surface closing deadlines, fit distribution, active profile context, and running jobs cleanly without visual clutter or multi-step hunting.
2. **Low-friction triage at keyboard speed:** Filtering, inspecting details, marking Applied/Done, opening links, and switching views should take one click or keystroke with unambiguous state feedback.
3. **Unified local workstation:** Bring discovery (Sources & Logs), triage (Opportunities), intelligence (Analytics & Semantic Search), and preparation (Checklists, SOP Review, ICS Export) into one coherent grammar rather than bolted-on tabs.
4. **Trustworthy, transparent states:** Every async action, long-running scraper, missing lake/index, API probe, or validation error communicates clearly without blocking unrelated work.
5. **Field-agnostic & privacy-safe by default:** Support multiple applicant profiles cleanly with zero hardcoded discipline lock-in and strict local secret boundaries.

## Accessibility & Inclusion

- Full keyboard navigability across navigation, opportunity list triage, filter controls, detail actions, and modal/drawer overlays with clear visible focus states.
- Readable typography, tabular numerals for scores/dates/counts, high text contrast, and responsive structure down to the minimum `1024×680` desktop window (and narrower preview widths).
