# `src/scrapers` — Multi-Source Scholarship Harvesters & Direct Pipelines

## Purpose
Contains source-specific harvesters that ingest scholarships and graduate programs via structured JSON/CSV APIs, WordPress REST / XML sitemaps / RSS feeds, HTML directories, and stealth Playwright browsers, either exporting clear deterministic matches directly or queuing candidates into the backlog for LLM evaluation.

## File Inventory & Public Contracts

| File | Public APIs / Entrypoints | Inputs / Outputs | Side Effects |
| --- | --- | --- | --- |
| `catchthatscholarship.py` | `run() -> int` (CLI entrypoint) | Fetches `catchthatscholarship.com/tools/scholarships/` (`DATA_URL` JSON or legacy JS array via `node -e`), filters STEM/Egypt/deadline, scores deterministically (`85` Green / `65` Yellow; skips `< 50`), returns `0` or `1`. | Exports directly via `exporter.export_to_excel` and calls `queue_store.mark_processed` on export success. |
| `gradschoolshopper.py` | `run() -> int` (CLI entrypoint) | Fetches AIP Physics Master CSV from Google Sheets, filters 10 physics specialty keywords, picks earliest active Fall/Spring deadline (`prefer_month_first=True`), scores `85`/`78` Green, returns `0` or `1`. | Exports directly via `exporter.export_to_excel` and calls `queue_store.mark_processed` on export success. |
| `hussainsilat.py` | `run(argv=None) -> int`<br>CLI: `[--no-eval]` | Fetches `hussainsilat.com/italian-public-universities/` (fallback: `data/hussainsilat.html`), parses HTML `<table>` rows, enriches with Regional DSU metadata, returns `0` or `1`. | Queues unseen active rows via `queue_store.append_to_backlog`; optionally spawns `src/main.py --mode backlog`. |
| `mastersportal.py` | `run(argv=None) -> int`<br>CLI: `[--pages 1] [--discipline physics] [--no-eval]` | Sweeps MastersPortal search results and deep-scrapes unseen `/scholarships/` pages via Playwright Stealth Chromium; returns `0` or `1` if all search pages fail with 0 links. | Uses headed Chromium context `data/mastersportal_session/`; appends items to backlog in `finally`; optionally spawns `src/main.py --mode backlog`. |
| `opportunitygenie.py` | `CATALOG_URL`, `SHARE_BASE_URL`, `UUID_RE`<br>`fetch_catalog(force_refresh=False) -> list[dict]`<br>`extract_uuid(url_or_uuid) -> str \| None`<br>`resolve_opportunitygenie_uuid(url_or_uuid) -> dict \| None`<br>`run(argv=None) -> int`<br>CLI: `[--limit 0] [--mode direct\|queue] [--no-eval]` | Fetches `opportunitygenie.org/scholarships` JSON catalog (or resolves `/s/<uuid>` share links), classifies level/field/funding, exports clear matches in `direct` mode and queues ambiguous/unclear items. | Exports direct matches to Excel + `mark_processed`; queues remaining items via `append_to_backlog`; optionally spawns `src/main.py --mode backlog`. |
| `portal_feeds.py` | `parse_rss_items(xml_text) -> list[dict]`<br>`parse_sitemap_xml(xml_text) -> tuple[str, list[tuple[str, str]]]`<br>`harvest_rss_portal(...)`, `harvest_wp_rest_portal(...)`, `harvest_sitemap_portal(...)`, `harvest_seed_url(...)`<br>`run(argv=None) -> int`<br>CLI: `[--portal ...] [--pages 2] [--per-page 25] [--max-sitemap-urls 40] [--seed-url ...] [--seed-file ...] [--include-seeds] [--no-eval]` | Harvests configured portals (`wp_rest` with RSS fallback on page-1 failure, `sitemap_xml` + section links, or `rss`) and seed/roundup URLs (`max_fanout=15`, including OpportunityGenie `/s/<uuid>`). | Appends harvested items to backlog via `queue_store.append_to_backlog`; optionally spawns `src/main.py --mode backlog`. Returns `1` if all targets fail. |
| `profellow.py` | `run(argv=None) -> int`<br>CLI: `[--pages 1] [--no-eval]` | Sweeps ProFellow science/masters listings and deep-scrapes unseen `/fellowship/` pages via Playwright Stealth Chromium; returns `0` or `1` if all pages fail with 0 links. | Uses headed Chromium context `data/profellow_session/`; appends items to backlog in `finally`; optionally spawns `src/main.py --mode backlog`. |
| `scholarshipscorner.py` | `run(argv=None) -> int`<br>CLI: `[--pages 2] [--per-page 20] [--no-eval]` | Thin wrapper forwarding `--portal scholarshipscorner` arguments to `portal_feeds.run(...)`. | Same as `portal_feeds.run`. |
| `wemakescholars.py` | `run(argv=None) -> int`<br>CLI: `[--pages 1] [--category physics] [--no-eval]` | Sweeps `wemakescholars.com/masters-scholarships-in-<category>-to-study-abroad` via HTTP first with Playwright Stealth fallback on 0 links, then HTTP-scrapes unseen `/scholarship/` pages. | Uses `data/wemakescholars_session/` on browser fallback; appends items to backlog in `finally`; optionally spawns `src/main.py --mode backlog`. |

## Key Invariants
1. **Pre-Enqueue Deduplication & Suppression:** All scrapers call `queue_store.init_db()` and filter candidates against both `queue_store.is_processed_or_suppressed(...)` and existing backlog entries (by canonicalized URL and text) before deep-scraping or queuing.
2. **Direct-Export Commit Ordering:** Direct exporters (`catchthatscholarship.py`, `gradschoolshopper.py`, and `opportunitygenie.py` in `direct` mode) call `queue_store.mark_processed` only after `exporter.export_to_excel` returns `True`; on failure they exit non-zero (`1`) without marking hashes processed.
3. **Anti-Bot & Shutdown Resilience:** Browser scrapers (`profellow.py`, `mastersportal.py`, `wemakescholars.py`) detect Cloudflare/verification titles (`Attention Required`, `Cloudflare`, `Just a moment`) and flush collected `new_items` via `queue_store.append_to_backlog` inside `finally` blocks.
4. **Non-Empty Table Guard (`hussainsilat.py`):** Exits `1` if the HTML table has data rows (`len(rows) > 1`) yet `0` university records parse, guarding against silent layout breakage.

## Verification Command
```powershell
.venv\Scripts\python.exe -m pytest -v
```
