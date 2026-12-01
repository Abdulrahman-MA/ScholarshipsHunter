# `src` — ScholarshipsHunter Application Blueprint

## Purpose
Top-level source tree for ScholarshipsHunter: multi-source scholarship scraping, backlog queuing, LLM fit evaluation, canonical SQLite WAL storage + Excel projection, lifecycle maintenance utilities, and the local desktop/browser UI.

## Child Subsystem Contracts (Peanuts)
| Subsystem | Contract | Responsibility |
| --- | --- | --- |
| `src/core/` | [core/README.md](core/README.md) | Environment config, date parsing/normalization, SSRF-safe HTTP & HTML extraction, Groq/Gemini/Ollama scoring (`OpportunityExtraction`), portal registry, PID file locks, SQLite WAL store (`opportunities`, `evaluations`, `processed_hashes`, `suppressed_hashes`), backlog JSON I/O, and Excel projection/export. |
| `src/desktop/` | [desktop/README.md](desktop/README.md) | `pywebview` desktop window (`python -m src.desktop`), token-authenticated loopback HTTP preview (`--serve`), task runner (`TaskManager`), API key health probes, tracker query/overview, and `ui/` 5-view frontend. |
| `src/scrapers/` | [scrapers/README.md](scrapers/README.md) | Source harvesters: deterministic direct exporters (`catchthatscholarship.py`, `gradschoolshopper.py`), hybrid direct/queue (`opportunitygenie.py`), WP REST/sitemap/RSS/seed spider (`portal_feeds.py`, `scholarshipscorner.py`), HTML table (`hussainsilat.py`), and Playwright Stealth scrapers (`profellow.py`, `mastersportal.py`, `wemakescholars.py`). |
| `src/utils/` | [utils/README.md](utils/README.md) | Tracker cleaning & row status transitions (`clean_excel.py`), 3-step daily sweep (`daily_runner.py`), live-URL deep re-evaluation (`deep_evaluator.py`), interactive portal login (`manual_login.py`), single-URL manual evaluation (`manual_url_evaluator.py`), and hash/DB reconciliation (`reconcile_db.py`). |

## `src/main.py` — Backlog & Portal Evaluation Entrypoint
- **CLI:** `python src/main.py [--mode backlog|portals] [--limit N]`
  - `--mode backlog` (default): evaluates pending items from `data/scraped_backlog.json`.
  - `--mode portals`: runs `src/scrapers/portal_feeds.py --portal all --pages 2 --include-seeds --no-eval` before evaluating the backlog; aborts with its non-zero exit code if harvesting fails.
  - `--limit N` (default `0` = all): caps the number of LLM evaluation attempts in the run.
- **Locking & Pre-Filtering:** Acquires `data/backlog_evaluation.lock` (timeout `5.0s`; exits `0` cleanly if already held). Drops `< 10`-word entries, drops items matching `queue_store.is_processed_or_suppressed`, and suppresses (`expired_pre_eval`) expired deadlines before calling the LLM.
- **Hydration & Link Enrichment:** Entries with `< 75` words attempt live HTTP hydration via `http_client.fetch_url` + `extract_article_content_and_links`; `_enrich_application_link` replaces missing or aggregator-hosted (`AGGREGATOR_HOSTS`) links with extracted `official_link` when available.
- **Batch Flush & Error Handling:** Auto-saves every `5` evaluated items (and in `finally`) via `_flush_evaluated`, which exports to Excel/SQLite before calling `queue_store.mark_processed` and `queue_store.remove_from_backlog`. Transient API/rate-limit errors preserve remaining backlog items and exit; permanent content errors append to `data/dead_letter_queue.jsonl` and dequeue the item.

## High-Level Dataflow
```
  [src/scrapers/*] ──(direct match)──────────────────────────┐
         │                                                   ▼
   (needs LLM eval)                                 [core/exporter.py]
         │                                                   │
         ▼                                                   ▼
  data/scraped_backlog.json ──▶ [src/main.py] ──▶ [core/store.py] (SQLite WAL)
         ▲                         │                         │
         │                (permanent error)                  ▼
   [../run_all.py]                 ▼               scholarships_tracker.xlsx
   (async orchestrator)   dead_letter_queue.jsonl            ▲
                                                             │
  [src/desktop/] ◀── reads/mutates via store & utils ────────┘
```

## Related Repository Entrypoints
- Async multi-scraper + backlog orchestrator: [../run_all.py](../run_all.py)
- Automated test suite directory: [../tests/](../tests/) (`test_core_pipeline.py`, `test_desktop.py`, `test_desktop_live.py`, `test_portal_harvester.py`)

## Verification Command
```powershell
.venv\Scripts\python.exe -m pytest -v
```
