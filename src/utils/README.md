# `src/utils` — Lifecycle Maintenance, Deep Verification & Operational Utilities

## Purpose
Provides operational utilities for tracker lifecycle cleaning and row status transitions, scheduled daily sweeps, deep website re-evaluation of existing tracker rows, single-URL manual evaluation, interactive portal login persistence, and SQLite/Excel hash reconciliation.

## File Inventory & Public Contracts

| File | Public APIs / Entrypoints | Inputs / Outputs | Side Effects |
| --- | --- | --- | --- |
| `clean_excel.py` | `DONE_STATUSES`, `VALID_ROW_STATUSES`, `DEFAULT_COLUMNS`<br>`clean_tracker(excel_path=None, remove_stale=True, archive_done=True, remove_red=True, today=None) -> dict`<br>`mark_row_status(row_id, status, excel_path=None, archive_done=False, expected_key=None) -> dict`<br>`run(argv=None) -> int`<br>CLI: `[--auto] [--keep-red] [--keep-stale] [--no-archive] [--excel PATH]` | Cleans expired, Red (`score < 50`), deleted, and duplicate rows; archives `Done`/`Applied`/`Completed`/`Submitted` rows; updates individual row status with optimistic `expected_key` check. Returns counts or updated row metadata. | Acquires `<excel>.lock`, writes `suppressed_hashes` in SQLite, atomically rewrites `.xlsx` preserving extra sheets, and syncs canonical SQLite `store` when targeting `config.OUTPUT_EXCEL_FILE`. |
| `daily_runner.py` | `log(msg: str)`<br>`main() -> int`<br>CLI: `[--force]` | Orchestrates daily sweep (`run_all.py` -> `deep_evaluator.py --auto --all-sources --limit 100` -> `clean_excel.py --auto`); skips if `last_daily_run.txt` matches today unless `--force`. | Acquires `data/daily_runner.lock` (exits `0` if already locked), appends `data/daily_scheduler.log`, spawns 3 subprocesses, updates `data/last_daily_run.txt` only when all steps succeed. |
| `deep_evaluator.py` | `SKIP_STATUSES`, `MERGED_COLUMNS`<br>`save_df_safely(updates_or_df, excel_path) -> bool`<br>`run(limit=None, all_sources=True, auto=False) -> bool`<br>CLI: `[--limit N] [--all-sources] [--auto]` | Filters active, non-expired rows with `Match Score >= 50`, blank `Deep Checked`, and `http*` `Link` (Green before Yellow, descending score); visits live URLs and re-evaluates via `matcher.evaluate_opportunity(..., allow_ollama=False)`. | Uses headless Playwright Stealth context `data/deep_evaluator_session/`; merges updates atomically into Excel (`<excel>.lock`) every 5 dirty rows and in `finally`; syncs canonical `store`. |
| `manual_login.py` | `PORTALS`<br>`launch_scrapers_session(portal="all")`<br>`run(argv=None)`<br>CLI: `[--auto] [--portal all\|profellow\|wemakescholars\|mastersportal]` | Opens headed Playwright Stealth Chromium windows sequentially for manual authentication / verification. | Creates and persists browser session profiles under `data/*_session/`. |
| `manual_url_evaluator.py` | `RE_OG_SHARE`<br>`evaluate_manual_url(raw_url) -> int`<br>`run(argv=None) -> int`<br>CLI: `[--url URL]` | Validates public HTTP(S) URL (`allow_loopback=False`), resolves OpportunityGenie `/s/<uuid>` or fetches HTML (headless Playwright fallback if `< 250` chars), evaluates via `matcher.evaluate_opportunity`. | Uses `data/manual_evaluator_session/` on fallback; exports via `exporter.export_to_excel(..., replace_links=...)` and marks links processed in SQLite on export `True`. |
| `reconcile_db.py` | `reconcile(excel_path=None, db_path=None, backlog_path=None) -> dict` | Recomputes authoritative MD5 hashes from Excel (active + `Archive_Done_Applied`), `pending_exports.csv`, optional GSS/CTS caches, SQLite `opportunities`, and `suppressed_hashes`; returns `{kept, removed, suppressed, pruned_backlog}`. | Acquires `data/backlog_evaluation.lock` and `<excel>.lock`, checkpoints WAL and backs up DB to `<db>.bak`, syncs `processed_hashes`, and prunes matched items from `scraped_backlog.json`. |

## Key Invariants
1. **Atomic & Synchronized Tracker Mutations (`clean_excel.py`, `deep_evaluator.py`):** All Excel reads/writes hold `<excel>.lock`, write via `.tmp.xlsx` + `os.replace`, preserve extra sheets, and update canonical SQLite `store` only when operating on `config.OUTPUT_EXCEL_FILE`.
2. **All-or-Nothing Daily Marker (`daily_runner.py`):** `data/last_daily_run.txt` is written only when all three sweep steps (`run_all.py`, `deep_evaluator.py`, `clean_excel.py`) return exit code `0`.
3. **Single-Pass Concurrency Guards:** `daily_runner.py` exits cleanly (`0`) if `data/daily_runner.lock` is held; `reconcile_db.py` locks `data/backlog_evaluation.lock` and `<excel>.lock` before mutating hashes or pruning `scraped_backlog.json`.
4. **SSRF & Optimistic Row Safety:** `manual_url_evaluator.py` enforces `validate_public_http_url(..., allow_loopback=False)`, and `clean_excel.mark_row_status` validates `expected_key` against the live row before mutating.

## Verification Command
```powershell
.venv\Scripts\python.exe -m pytest -v
```
