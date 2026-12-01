# Graph Report - ScholarshipsHunter  (2026-12-01)

## Corpus Check
- 46 files · ~40,589 words
- Verdict: corpus is large enough that graph structure adds value.

## Summary
- 483 nodes · 909 edges · 33 communities (22 shown, 2 thin omitted)
- Extraction: 98% EXTRACTED · 2% INFERRED · 0% AMBIGUOUS · INFERRED: 20 edges (avg confidence: 0.86)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `05a89f57`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- Api
- app.js
- runner.py
- test_desktop.py
- Issue index
- matcher.py
- 🎓 Scholarships Hunter: Autonomous Multi-Source Scholarship & Fellowship Intelligence Engine
- exporter.py
- test_desktop_live.py
- Desktop app: JS ⇄ Python contract (issue #32)
- ScholarshipsHunter Workspace Guidelines & Privacy Invariants
- manual_login.py
- run_all.py
- http_client.py
- daily_runner.py
- save_df_safely
- reconcile_db.py
- clean_tracker
- opportunitygenie.py
- queue_store.py
- test_core_pipeline.py
- portal_feeds.py
- parse_deadline
- Handler

## God Nodes (most connected - your core abstractions)
1. `Api` - 28 edges
2. `bind()` - 17 edges
3. `_safe()` - 16 edges
4. `call()` - 16 edges
5. `OpportunityExtraction` - 13 edges
6. `parse_deadline()` - 11 edges
7. `evaluate_opportunity()` - 11 edges
8. `Handler` - 11 edges
9. `load_rows()` - 11 edges
10. `clean_tracker()` - 11 edges

## Surprising Connections (you probably didn't know these)
- `test_mask_key_shows_only_edges()` --calls--> `mask_key()`  [EXTRACTED]
  tests/test_desktop.py → src/desktop/bridge.py
- `test_bridge_check_keys_masks_and_never_leaks()` --calls--> `Api`  [EXTRACTED]
  tests/test_desktop_live.py → src/desktop/bridge.py
- `test_bridge_set_daily_rejects_non_bool()` --calls--> `Api`  [EXTRACTED]
  tests/test_desktop_live.py → src/desktop/bridge.py
- `test_set_daily_runs_schtasks_and_surfaces_failure()` --calls--> `set_daily()`  [EXTRACTED]
  tests/test_desktop_live.py → src/desktop/runner.py
- `test_bridge_mark_status_clean_tracker_and_archive_preservation()` --calls--> `Api`  [EXTRACTED]
  tests/test_desktop_live.py → src/desktop/bridge.py

## Import Cycles
- None detected.

## Communities (33 total, 2 thin omitted)

### Community 0 - "Api"
Cohesion: 0.13
Nodes (13): Api, _daily_view(), _key_pairs(), mask_key(), Any, _safe(), main(), Open the Scholarships Hunter window: python -m src.desktop [--debug] Browser… (+5 more)

### Community 1 - "app.js"
Cohesion: 0.14
Nodes (44): bind(), evaluateLink(), harvestSeed(), call(), checkKeys(), clearError(), currentFilters(), currentRow() (+36 more)

### Community 2 - "runner.py"
Cohesion: 0.09
Nodes (23): Popen, Scholarships Hunter desktop app (pywebview). Run with: python -m src.desktop, Arg, _count_rows(), daily_schedule(), _kill_tree(), _load_state(), LogBuffer (+15 more)

### Community 3 - "test_desktop.py"
Cohesion: 0.11
Nodes (40): guess_level(), _backlog_count(), _dlq_entries(), _empty_frame(), levels_of(), _load_frame(), load_rows(), map_row() (+32 more)

### Community 4 - "Issue index"
Cohesion: 0.07
Nodes (25): 1. Verified starting point (evidence), 2. Honest technical position on the storage choice, 2b. Model tiering — resolved: these are System One *decision* models, 3. Target layout, 4. Phases, tasks, and exit checks, 5. Issue index, 6. Risks and trade-offs, 7. Decisions — status as of 2026-11-03 (+17 more)

### Community 5 - "matcher.py"
Cohesion: 0.14
Nodes (25): BaseModel, model_validator, build_evaluation_prompt(), clean_scholarship_text(), EligibilityVerdict, evaluate_opportunity(), evaluate_with_gemini(), evaluate_with_groq() (+17 more)

### Community 6 - "🎓 Scholarships Hunter: Autonomous Multi-Source Scholarship & Fellowship Intelligence Engine"
Cohesion: 0.12
Nodes (16): 1. Clone the Repository, 1. Multi-Source Crawlers & Seed Harvesters, 2. Multi-Key Rotating AI Pool & Safe Queueing, 2. Set Up Virtual Environment & Dependencies, 3. Concurrency, Lifecycle & Desktop UI, 3. Configure Your Environment Variables, 📊 Excel Output Structure (`scholarships_tracker.xlsx`), 🌟 Key Architecture & Capabilities (+8 more)

### Community 7 - "exporter.py"
Cohesion: 0.30
Nodes (11): Series, apply_excel_formatting(), _dedupe_key_for_series(), export_to_excel(), _normalize_frame_columns(), Any, DataFrame, date (+3 more)

### Community 8 - "test_desktop_live.py"
Cohesion: 0.06
Nodes (33): build_request(), check_all(), classify(), probe(), Request, Live health check for the model API keys in .env. Each key is probed with one…, Map an HTTP status (and error body) from a list-models probe to a key state., Probe every (provider, key) pair concurrently; results keep input order. (+25 more)

### Community 9 - "Desktop app: JS ⇄ Python contract (issue #32)"
Cohesion: 0.29
Nodes (6): Browser preview (real data), Desktop app: JS ⇄ Python contract (issue #32), Methods, Opportunity object, Re-evaluate semantics, Task keys

### Community 10 - "ScholarshipsHunter Workspace Guidelines & Privacy Invariants"
Cohesion: 0.40
Nodes (4): 1. Zero Secret & Dossier Leaks to Git, 2. API Key Management, 3. Data Integrity & Concurrency, ScholarshipsHunter Workspace Guidelines & Privacy Invariants

### Community 12 - "run_all.py"
Cohesion: 0.70
Nodes (4): _has_ai_backend(), main(), run_pipeline(), stream_output()

### Community 13 - "http_client.py"
Cohesion: 0.09
Nodes (30): BeautifulSoup, HTTPResponse, socket, canonicalize_url(), extract_article_content_and_links(), _extract_title(), _fetch_aiohttp(), fetch_json() (+22 more)

### Community 19 - "save_df_safely"
Cohesion: 0.67
Nodes (3): DataFrame, run(), save_df_safely()

### Community 20 - "reconcile_db.py"
Cohesion: 0.70
Nodes (4): _add_key_hashes(), _cell_str(), _raw_md5(), reconcile()

### Community 21 - "clean_tracker"
Cohesion: 0.41
Nodes (11): _align_columns(), _cell_str(), clean_tracker(), _collect_suppression_keys(), _dedupe_key(), mark_row_status(), _parse_score(), DataFrame (+3 more)

### Community 23 - "opportunitygenie.py"
Cohesion: 0.24
Nodes (16): _as_text(), _classify_field(), _extract_fields_list(), extract_uuid(), fetch_catalog(), _format_item_details(), _is_fully_funded(), _is_level_eligible() (+8 more)

### Community 26 - "queue_store.py"
Cohesion: 0.25
Nodes (20): Lock, acquire_file_lock(), append_to_backlog(), _atomic_write_json(), _backlog_lock_path(), _candidate_hashes(), get_hash(), _get_thread_lock() (+12 more)

### Community 27 - "test_core_pipeline.py"
Cohesion: 0.14
Nodes (6): _make_opp(), _mp_append_worker(), parametrize, test_exporter_dedup_unspecified_links_pending_csv_and_archive_preservation(), test_normalize_deadline_25_plus_formats(), test_queue_store_concurrent_threads_and_processes_zero_loss()

### Community 28 - "portal_feeds.py"
Cohesion: 0.34
Nodes (13): _build_article_message(), _fetch_and_build_article(), harvest_rss_portal(), harvest_seed_url(), harvest_sitemap_portal(), harvest_wp_rest_portal(), _has_explicit_expired_deadline(), _infer_source_name() (+5 more)

### Community 29 - "parse_deadline"
Cohesion: 0.48
Nodes (11): _infer_cycle_date(), is_deadline_expired(), _is_missing(), _make_date(), normalize_deadline(), normalize_scraped_date(), parse_deadline(), _preclean() (+3 more)

### Community 30 - "Handler"
Cohesion: 0.33
Nodes (3): SimpleHTTPRequestHandler, Handler, Consume the request body (so rejections don't abort the socket); None if too…

## Knowledge Gaps
- **43 isolated node(s):** `Arg`, `1. Zero Secret & Dossier Leaks to Git`, `2. API Key Management`, `3. Data Integrity & Concurrency`, `1. Multi-Source Crawlers & Seed Harvesters` (+38 more)
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 116 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **2 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `Api` connect `Api` to `test_desktop_live.py`, `test_desktop.py`, `Handler`?**
  _High betweenness centrality (0.032) - this node is a cross-community bridge._
- **Why does `resolve_opportunitygenie_uuid()` connect `opportunitygenie.py` to `http_client.py`?**
  _High betweenness centrality (0.021) - this node is a cross-community bridge._
- **Why does `Handler` connect `Handler` to `Api`?**
  _High betweenness centrality (0.015) - this node is a cross-community bridge._
- **Are the 2 inferred relationships involving `Api` (e.g. with `Handler` and `public_methods()`) actually correct?**
  _`Api` has 2 INFERRED edges - model-reasoned connections that need verification._
- **Are the 5 inferred relationships involving `bind()` (e.g. with `evaluateLink()` and `harvestSeed()`) actually correct?**
  _`bind()` has 5 INFERRED edges - model-reasoned connections that need verification._
- **What connects `Arg`, `1. Zero Secret & Dossier Leaks to Git`, `2. API Key Management` to the rest of the system?**
  _43 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `Api` be split into smaller, more focused modules?**
  _Cohesion score 0.12688172043010754 - nodes in this community are weakly interconnected._