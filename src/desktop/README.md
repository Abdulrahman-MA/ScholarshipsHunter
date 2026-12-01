# `src/desktop` — Desktop Window, Local HTTP Preview & UI Bridge Contracts

## Purpose
Provides the local desktop dashboard (`pywebview`) and browser-preview HTTP server (`--serve`), exposing tracker analytics, scraper/evaluator task execution with live logs, API key health probes, row lifecycle mutations, and Windows Task Scheduler management.

## File Inventory & Public Contracts

| File | Public APIs / Entrypoints | Inputs / Outputs | Side Effects |
| --- | --- | --- | --- |
| `__init__.py` | Package marker | None. | None. |
| `__main__.py` | `main(argv=None) -> int`<br>CLI: `python -m src.desktop [--debug] [--serve] [--port 8765] [--no-browser]` | Parses CLI flags; launches either `pywebview` window over `ui/index.html` or `server.serve(...)`. | Opens OS desktop window or local HTTP server + browser tab. |
| `bridge.py` | `mask_key(key) -> str`<br>`Api` methods (`@_safe`): `get_overview()`, `list_opportunities(filters=None)`, `get_sources()`, `run_task(key, args=None)`, `stop_task(key)`, `get_logs(since=0)`, `get_status()`, `get_settings()`, `check_keys()`, `set_daily(enabled, time=None)`, `mark_opportunity_status(row_id, status="Done", expected_key=None)`, `clean_tracker_now(remove_stale=True, archive_done=True, remove_red=True)`, `open_link(url)`, `open_tracker()` | Wraps backend calls for `window.pywebview.api`; catches exceptions and returns `{"error": ...}` payloads. | Spawns background task subprocesses, mutates SQLite/Excel via `clean_excel`, updates Windows Task Scheduler, or opens browser/Excel. |
| `keys.py` | `HEALTHY`, `RATE_LIMITED`, `INVALID`, `UNREACHABLE`<br>`classify(status, body="") -> str`<br>`build_request(provider, key) -> urllib.request.Request`<br>`probe(provider, key, timeout=10, opener=urlopen) -> str`<br>`check_all(pairs, probe_fn=probe) -> list[str]` | Accepts `(provider, key)` pairs (`"groq"` or `"gemini"`); returns ordered status labels. | Sends read-only `list-models` HTTPS requests with key in header only (`Authorization` / `x-goog-api-key`). |
| `runner.py` | `Arg`, `Task`, `TASKS` (17 tasks)<br>`guess_level(text) -> str`<br>`validate_args(task, args) -> dict[str, str]`<br>`LogBuffer(cap=5000)`<br>`TaskManager`: `start`, `stop`, `stop_all`, `logs`, `status`, `sources`<br>`daily_schedule(force=False)`, `parse_schedule_csv(text)`, `to_hhmm(value)`, `schedule_command(...)`, `set_daily(enabled, at=None, run=subprocess.run)` | Validates task args (`int`, `slug`, `url` via `http_client.validate_public_http_url`), spawns `.venv` Python subprocesses, streams logs, and manages `schtasks` on Windows. | Spawns/terminates child processes (`taskkill /T /F` on Windows), writes `data/desktop_state.json`, queries/updates Windows Task Scheduler (`ScholarshipsHunter Daily Sweep` -> `RunDaily.bat`). |
| `server.py` | `UI_DIR`, `MAX_BODY`<br>`public_methods(api) -> dict`<br>`Handler(SimpleHTTPRequestHandler)`<br>`make_server(port=8765, api=None, token=None) -> tuple[ThreadingHTTPServer, str]`<br>`serve(port=8765, open_browser=True) -> int` | Serves static assets from `ui/` and dispatches `POST /api/<method>` JSON `{"args": [...]}` to `Api` public methods. | Binds `127.0.0.1:<port>`, logs nothing to console, optionally opens `#token=...` URL in browser. |
| `tracker.py` | `TRACKER_PATH`, `BACKLOG_PATH`, `DLQ_PATH`, `LAST_RUN_PATH`, `COLUMN_MAP`<br>`parse_deadline(...)`, `score_to_int(...)`, `tier_for(score)`<br>`invalidate_cache()`, `row_count(path=None) -> int`<br>`map_row(rec, row_id, today) -> dict`<br>`load_rows(path=None, today=None) -> list[dict]`<br>`levels_of(row) -> set[str]`<br>`query(rows, filters=None) -> dict`<br>`source_yield(rows, dlq_path, today) -> list[dict]`<br>`overview(...) -> dict` | Loads active rows (from `src.core.store` for canonical `TRACKER_PATH`, or mtime+size-cached `pd.read_excel` for custom paths), filters/sorts up to `MAX_ROWS = 2500`, and computes 30-day closing & 7-day source yield metrics. | Reads SQLite (`data/processed_history.db`), Excel workbook, `data/scraped_backlog.json`, `data/dead_letter_queue.jsonl`, and `data/last_daily_run.txt`; bootstraps SQLite from Excel if empty. |

### `src/desktop/ui/` Frontend Contract Summary
- **`ui/index.html` & `ui/styles.css`**: Five-view single-page layout (`dash` Overview, `opps` Opportunities table + detail inspector, `runs` Sources ledger + live log console, `tools` URL evaluator / seed harvester / manual login / cleaner / Excel opener, `settings` masked API keys + daily sweep scheduler).
- **`ui/http-bridge.js`**: Browser-preview shim active only when `window.pywebview` is undefined and `location.hash` contains `#token=<token>` over `http:`/`https:`. Installs a `window.pywebview.api` `Proxy` that forwards `api.<method>(...args)` as `POST /api/<method>` with `X-Hunter-Token: <token>` and `{"args": args}`.
- **`ui/app.js`**: Waits for `pywebviewready` (or existing `window.pywebview.api`), polls `get_logs(cursor)` every `1000ms` (capped at `1000` DOM lines) and `get_status()` every `2000ms`, passes `r.canonical_key` to `mark_opportunity_status` for optimistic concurrency checking, and surfaces `{"error": ...}` responses per view.

## Key Invariants
1. **Loopback & Token Isolation (`server.py`):** Browser preview binds strictly to `127.0.0.1`, rejects non-loopback `Host` headers, disables directory listings and path traversal outside `ui/`, caps `POST` bodies at `64 KiB`, and authenticates every `/api/*` `POST` against the per-launch `secrets.token_urlsafe(24)` via `hmac.compare_digest` on `X-Hunter-Token` (kept in `#token=` fragment so browsers never send it on page GETs).
2. **Secret-Safe Key Handling:** `bridge.get_settings` and `bridge.check_keys` return only `mask_key()` (`first4····last4`); `keys.py` transmits raw keys exclusively in HTTP headers and never logs or persists them.
3. **Single Run Per Task Key & Argument Validation:** `TaskManager.start` validates integer bounds, slugs, and public HTTP(S) URLs (`allow_loopback=False`) before spawning, and rejects duplicate concurrent runs for the same `key`.
4. **Canonical Store Read/Write Consistency:** `tracker.load_rows` and `tracker.row_count` read from `src.core.store` for the canonical `scholarships_tracker.xlsx` path, and `bridge.mark_opportunity_status` / `bridge.clean_tracker_now` invalidate `tracker` cache immediately after mutation.

## Verification Command
```powershell
.venv\Scripts\python.exe -m pytest -v
```
