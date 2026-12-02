# `src/pipeline` — Modular 5-Stage Pipeline & Orchestration Contracts

## Purpose
Provides the modular 5-stage scholarship discovery, hydration, AI evaluation, canonical persistence, and export pipeline shared by `src/cli.py`, `src/main.py`, and `run_all.py`.

## Stage Flow
```
  [1. ingest.py] ──▶ [2. hydrate.py] ──▶ [3. evaluate.py] ──▶ [4. persist.py] ──▶ [5. export.py]
  (async scrapers)    (<75-word fetch)    (LLM + lock + DLQ)    (Excel/SQLite ack)   (Excel + Parquet)
```

## File Inventory & Public Contracts

| File | Public APIs / Entrypoints | Inputs / Outputs | Side Effects |
| --- | --- | --- | --- |
| `__init__.py` | Re-exports `PIPELINE_SPECS`, `PipelineSpec`, `TRANSIENT_ERROR_TOKENS`, `collect_msg_keys`, `enrich_application_link`, `evaluate_backlog`, `flush_evaluated_batch`, `has_ai_backend`, `hydrate_message`, `is_aggregator_url`, `run_export`, `run_ingest`, `run_pipeline`, `stream_output` | Package facade for all 5 pipeline stages. | None on import. |
| `ingest.py` | `PIPELINE_TIMEOUT_S` (`HUNTER_PIPELINE_TIMEOUT_S`, default `900`)<br>`STREAM_LIMIT` (`1 MiB`)<br>`PipelineSpec`, `PIPELINE_SPECS` (8 sources)<br>`stream_output(name, stream, is_stderr=False)`<br>`run_pipeline(name, command, timeout_s=PIPELINE_TIMEOUT_S, root_dir=None) -> tuple[str, int]`<br>`run_ingest(sources=None, timeout_s=None, python_exe=None, root_dir=None, recorder=None, runner_fn=None) -> dict` | Resolves source keys (`portal_feeds`, `opportunitygenie`, `catchthatscholarship`, `gradschoolshopper`, `profellow`, `wemakescholars`, `mastersportal`, `hussainsilat`), executes scrapers concurrently via `asyncio.gather` (or a single-worker `ThreadPoolExecutor` when inside a running loop), and returns `{exit_code, results, passed, failed, duration_ms, pending_after}`. | Initializes SQLite via `queue_store.init_db()`, spawns scraper subprocesses with UTF-8 env, reads backlog before/after, and records `source_yield` + `ingest` stage telemetry. |
| `hydrate.py` | `hydrate_message(msg, fetch_fn=None, extract_fn=None) -> tuple[str, dict]` | Passes through messages with `>= 75` words (setting `deep_checked="Yes"`). For `< 75` words, resolves `msg["link"]` or first HTTP(S)/`www.` URL in `text`, fetches HTML (`timeout=20.0`), and appends up to `10000` extracted chars if `len(extracted_text) > 200`. | Performs outbound HTTP fetch via `http_client.fetch_url` (unless injected); sets `official_link` and appends redirected `final_url` to `extra_hashes`. |
| `evaluate.py` | `TRANSIENT_ERROR_TOKENS`<br>`has_ai_backend(cfg=None, matcher_mod=None) -> bool`<br>`evaluate_backlog(limit=0, sleep_s=2.0, flush_size=5, evaluate_fn=None, sleep_fn=None, fetch_fn=None, cfg=None, qs_mod=None, exp_mod=None, recorder=None, use_decision_gate=None, stage="backlog_eval", tiered_eval_fn=None) -> dict` | Acquires `data/backlog_evaluation.lock` (`timeout=5.0`), drops `< 10`-word entries and `is_processed_or_suppressed` items, suppresses expired deadlines (`expired_pre_eval`), hydrates via `hydrate.hydrate_message`, scores via `matcher.evaluate_opportunity` (or `matcher.evaluate_opportunity_tiered` / `tiered_eval_fn` when `use_decision_gate=True`, `tiered_eval_fn` is passed, or `HUNTER_TIERED_AI` is truthy), suppresses System-1 `"reject"` outcomes (`system1_reject`), and returns `{exit_code, evaluated, flushed, dlq, skipped, rejected_system1, transient_stop}`. | Auto-flushes every `flush_size` (default `5`) and in `finally` via `persist.flush_evaluated_batch`; marks `system1_reject` / `expired_pre_eval` in `suppressed_hashes` and dequeues; appends permanent failures to `DLQ_FILE` and dequeues them; emits `evaluate` stage telemetry (`ok`/`partial`/`error`/`skipped`). |
| `persist.py` | `is_aggregator_url(url, hosts_fn=None) -> bool`<br>`enrich_application_link(opp, msg, is_agg_fn=None) -> None`<br>`collect_msg_keys(msg) -> list[str]`<br>`flush_evaluated_batch(evaluated_opps, excel_path=None, cfg=None, exp_mod=None, qs_mod=None, recorder=None) -> bool` | Prefers `official_link` over missing, aggregator (`portal_sources.get_aggregator_hosts`), or source-identical `application_link`; extracts deduplication keys; persists batch via `exporter.export_to_excel`. | Mutates SQLite/Excel via `exporter.export_to_excel`, then marks `processed_hashes` and removes backlog items only on `True`; clears `evaluated_opps` and records `persist` stage telemetry. |
| `export.py` | `run_export(excel_path=None, db_path=None, build_lake=False, lake_dir=None, recorder=None) -> dict` | Runs `export_excel.export_projection` and optionally `build_marts.export_parquet_lake`; returns `{exit_code, projected, lake_counts, duration_ms}`. | Rewrites `.xlsx` projection under `<excel>.lock`, optionally writes Parquet marts, and records `export` stage telemetry. |

## Key Invariants
1. **Persistence Before Hash & Backlog Ack:** `flush_evaluated_batch` invokes `queue_store.mark_processed` and `queue_store.remove_from_backlog` only after `exporter.export_to_excel` returns `True`; on failure, items stay in the backlog.
2. **Transient vs. Permanent Error Handling:** Errors matching `TRANSIENT_ERROR_TOKENS` (or empty error strings) flush any completed batch, preserve remaining backlog items, and record stage status `"partial"`; deterministic content errors append to `data/dead_letter_queue.jsonl` (`DLQ_FILE`) and dequeue the item.
3. **Lock Contention Safety:** `evaluate_backlog` exits cleanly (`exit_code=0`, telemetry status `"skipped"`) if `data/backlog_evaluation.lock` is already held.
4. **Telemetry Propagation:** Every stage accepts an optional `recorder: telemetry.RunRecorder | None` and falls back to `telemetry.current_recorder()` when invoked inside an active `RunRecorder` context.

## Verification Command
```powershell
.venv\Scripts\python.exe -m pytest -v
```
