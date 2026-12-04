# Issue index

> Snapshot and active in-repo checklist for the master plan
> ([`docs/plans/2026-11-03-scholarships-hunter-master-implementation-plan.md`](../plans/2026-11-03-scholarships-hunter-master-implementation-plan.md)).
> This file tracks the in-repo issue checklist in git (`gh` CLI is not present in the local environment to sync GitHub Issues remotely).

**32 issues** · 6 milestones · labels: `area/*`, `phase/*`, `experimental`, `needs-decision` · **Offline verification:** `283` tests across `11` suites in `tests/` (including `tests/test_phase0_foundation.py`, `tests/test_epic_a_platform.py`, `tests/test_epic_b_sources.py`, `tests/test_epic_c_ai_tiering.py`, `tests/test_epic_d_assistants.py`, and `tests/test_post_phase4_hardening.py`) + `ruff check .` (`0` errors).

## At a glance

| Phase | Epic | Task keys |
| :-- | :-- | :--- |
| Phase 0 — Foundations and measurement | [#5 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/5) | [0.1 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/7) · [0.2 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/8) · [E2 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/25) · [E3 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/26) · [#31](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/31) · [#32 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/32) |
| Phase 1 — Data platform | [#1 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/1) | [A1 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/9) · [A2 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/10) · [A3 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/11) · [A4 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/12) · [A5 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/13) · [E1 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/24) |
| Phase 2 — Source consolidation | [#2 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/2) | [B1 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/14) · [B2 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/15) · [B3 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/16) |
| Phase 3 — System-1 decision tier and model tiering | [#3 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/3) | [C1 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/17) · [C2 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/18) · [C3 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/19) · [C4 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/20) |
| Phase 4 — Embeddings and assistants | [#4 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/4) | [D1 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/21) · [D2 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/22) · [D3 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/23) |
| Phase 5 — Statistics and prediction (experimental) | [#6](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/6) | [F1](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/27) · [F2](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/28) · [F3](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/29) · [F4](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/30) |

---

## Phase 0 — Foundations and measurement

- [x] **#5** Epic E — Performance and structure: honest runs, real locks, small modules *(complete; `0.1`, `0.2`, `E1`, `E2`, `E3`, and `#32` all landed; Phases 0, 1, 2, 3, and 4 complete, while Phase 5 remains open under `#31`)*  
      `area/perf`, `phase/0`
- [x] **#7** 0.1: Bootstrap reproducible environment, lint, and CI *(done: `pyproject.toml`, `uv.lock` tracked via `!uv.lock` in `.gitignore`, `[tool.ruff.lint]` passing `ruff check .` with 0 errors, `.github/workflows/ci.yml` running `uv sync --frozen --dev --python 3.12`, `ruff check .`, and `pytest -q` across the offline test suites in `tests/` including `tests/test_phase0_foundation.py`)*  
      `area/infra`, `phase/0`
- [x] **#8** 0.2: Instrument a baseline: per-stage timings, LLM calls, tokens, Excel IO, source yield *(done: `src/telemetry.py` JSONL `RunRecorder` in `data/telemetry/runs.jsonl`, Groq/Gemini/Ollama call & token instrumentation in `src/core/matcher.py`, Excel projection IO timing in `src/store/export_excel.py`, per-source yield & stage timings, and published live baseline report at [`docs/reports/phase-0-baseline-report.md`](../reports/phase-0-baseline-report.md) measuring `967` opportunities, `3,312` evaluations, SQLite read/migration check `771.82 ms`, temp Excel projection `2295.28 ms` / `186,903` bytes, temp Parquet lake build `711.76 ms`, and DuckDB `mart_source_funnel` query `667.42 ms`)*  
      `area/perf`, `phase/0`
- [x] **#25** E2: Split the monolith into pipeline stages with a single CLI *(done: `src/pipeline/` modules `ingest.py`, `hydrate.py`, `evaluate.py`, `persist.py`, `export.py` and unified `src/cli.py` supporting `python -m src.cli <ingest|evaluate|export|run-all|clean|analytics|sources|ai|assist|baseline|desktop>`, with `src/main.py`, `run_all.py`, and `src/utils/daily_runner.py` delegating to the modular pipeline & telemetry recorder while keeping `HunterMenu.bat`, `HunterApp.bat`, and `RunDaily.bat` working)*  
      `area/perf`, `phase/0`
- [x] **#26** E3: Make the run summary and exit status truthful per source *(done in `run_all.py` and `src/utils/daily_runner.py`)*  
      `area/perf`, `phase/0`
- [ ] **#31** Roadmap: SQLite WAL → DuckDB platform, source consolidation, System-1 tiering, assistants, and prediction research *(tracking issue mirrored by this file; Phases 0, 1, 2, 3, and 4 complete; Phase 5 remains open)*  
      `area/data`, `area/infra`, `phase/0`
- [x] **#32** Desktop GUI & HTTP preview (`src/desktop/`): pywebview + token-hardened loopback UI backed by `src/store/` & `store.py` — see [desktop-api.md](../design/desktop-api.md)  
      `area/infra`, `phase/0`

## Phase 1 — Data platform

- [x] **#1** Epic A — Data platform: SQLite WAL canonical store + DuckDB/Parquet analytics *(complete; live `data/processed_history.db` verified with `967` opportunities, `3,312` evaluations, `9,017` processed hashes, `4,524` suppressed hashes exported to `data/lake/`, and `tests/test_epic_a_platform.py` passing)*  
      `area/data`, `phase/1`
- [x] **#9** A1: Canonical schema and migrations *(done in `src/store/schema.sql` & `src/store/migrate.py` with all 11 canonical tables including `raw_documents`, `profiles`, `applications`, `sources`, and `source_observations`)*  
      `area/data`, `phase/1`
- [x] **#10** A2: Import existing Excel sheets into the store, losslessly and idempotently *(done in `src/store/import_excel.py`: multi-sheet `.xlsx`/`.xlsm` + CSV importer with `--dry-run` and `legacy_import` evaluation rows)*  
      `area/data`, `phase/1`
- [x] **#11** A3: Demote Excel to a pure projection *(done in `src/store/writer.py` + `src/store/export_excel.py`, retiring direct Excel read-modify-write paths in `exporter.py`, `clean_excel.py`, `deep_evaluator.py`, and `desktop/tracker.py`)*  
      `area/data`, `area/perf`, `phase/1`
- [x] **#12** A4: DuckDB analytical layer: Parquet marts (`data/lake/`) and a query CLI *(done in `src/analytics/`: `build_marts.py`, `duck.py`, `cli.py` serving `mart_source_funnel`, `mart_score_distribution`, `mart_deadline_calendar`, and `mart_dup_rate`)*  
      `area/data`, `area/perf`, `phase/1`
- [x] **#13** A5: Consolidate identity and deduplication *(done in `src/store/identity.py`, unifying `[GS]`/`[GSS]`/`[HS]`/`[CS]`/`[CTS]`/`[OG]` URL/title alias heuristics out of `reconcile_db.py` & `clean_excel.py`)*  
      `area/data`, `area/perf`, `phase/1`
- [x] **#24** E1: Replace `data/scraped_backlog.json` with a leased database queue *(done in `src/store/queue.py`: leased SQLite `ingest_queue` verified with 3-process × 50-item = 150-row zero-duplicate concurrency test)*  
      `area/data`, `area/perf`, `phase/1`

## Phase 2 — Source consolidation

- [x] **#2** Epic B — Source consolidation: prune redundant aggregator portals, expand upstream direct & catalog sources *(complete; verified via `docs/reports/epic-b-provenance-report.md` and `tests/test_epic_b_sources.py`)*  
      `area/sources`, `phase/2`
- [x] **#14** B1: Measure portal provenance across `data/portal_sources.json` and `data/seed_links.txt` vs. direct/catalog scrapers *(done in `src/sources/provenance.py` & `docs/reports/epic-b-provenance-report.md`: baseline audit across `967` opportunities, `816` direct-source items, and `8` seed links)*  
      `area/sources`, `phase/2`
- [x] **#15** B2: Extend `data/portal_sources.json` with provenance metadata, disable redundant aggregator portals via automated policy, and remove hardcoded `AGGREGATOR_HOSTS` from `src/main.py` *(done in `src/sources/registry.py`, `data/portal_sources.json`, dynamic `_is_aggregator_url()` via `portal_sources.get_aggregator_hosts()`, and `python -m src.sources prune --apply`; live baseline showed `scholarshipscorner` with `26` items / `13` qualified >=70 / `0.00%` overlap and `0` historical rows for the other 6 aggregator portals, so `0` portals met the `>=5 items & >=70% overlap & 0 unique qualified` disable threshold and all remain `enabled: true` until telemetry warrants pruning)*  
      `area/sources`, `phase/2`
- [x] **#16** B3: Backfill upstream direct university & catalog feeds so unique qualified coverage does not drop *(done in `src/sources/backfill.py`, `src/scrapers/portal_feeds.py`, `data/portal_sources.json`, and `src/desktop/runner.py`: added 5 upstream direct sources `inspirehep`, `cern_careers`, `ictp`, `euraxess`, and `daad` — `daad` currently disabled due to HTTP 403 WAF — `source_observations` tracking, and `source_provenance` & `upstream_backfill` desktop tasks)*  
      `area/sources`, `phase/2`

## Phase 3 — System-1 decision tier and model tiering

- [x] **#3** Epic C — System-1 fast path: cheap calibrated decision models first, escalate only on doubt *(complete; verified via [`docs/reports/epic-c-eval-report.md`](../reports/epic-c-eval-report.md), `config/models.yaml`, `src/ai/`, and `tests/test_epic_c_ai_tiering.py`)*  
      `area/ai`, `phase/3`
- [x] **#17** C1: Freeze a ~300-item gold set with decision-tier labels and build the evaluation harness *(done & D5 resolved: committed redacted, leak-free 300-item stratified gold set in-repo at `data/gold/gold_v1.jsonl` + `data/gold/gold_v1.manifest.json`, `sha256: 9c2b59a2570346be97224bf67b56b8459359eedb2d52b50cae39d7925c05e73f`, `Green`: `117`, `Yellow`: `123`, `Red`: `60` across `43` sources; fail-closed harness in `src/ai/gold.py` & `python -m src.ai eval-gold`)*  
      `area/ai`, `area/research`, `phase/3`
- [x] **#18** C2: System-1 decision gate — calibrated `Laya`/`Kev` typed questions (`bool`, `choice`, `score`) decide the easy majority *(done in `src/ai/decisions.py` `DecisionGate`: offline `local_calibrated` baseline without live Laya/Kev/Jev servers reports `reject=15` / `5.00%`, `accept=3` / `1.00%` fast tier, `escalate=282` / `94.00%` strong tier; `Green` FN `0 / 117` = `0.00%` <= `2.00%` budget; `is_opportunity` `0.9767`, `field_fit` `0.7767`, `fully_funded` `0.7967`, Brier `0.2398`, `p50=0.464 ms`, `p95=0.801 ms`)*  
      `area/ai`, `phase/3`
- [x] **#19** C3: Generative extraction for survivors only, with confidence-based escalation and one shared prompt builder *(done: `src/ai/prompts.py` `build_evaluation_prompt`, `clean_scholarship_text`, `SCORING_RULES`, `EXTRACTION_RULES`; `src/ai/extract.py` `evaluate_tiered`; `src/core/matcher.py` `evaluate_opportunity_tiered`; `src/pipeline/evaluate.py` opt-in `--tiered` / `HUNTER_TIERED_AI`; `src/cli.py ai` / `python -m src.ai`; modeled 120B-only vs tiered cost `$0.166560` -> `$0.156715` = `5.91%` reduction under offline `local_calibrated` fallback)*  
      `area/ai`, `phase/3`
- [x] **#20** C4: Model registry (`config/models.yaml`) and per-stage routing for decision models and extractors *(done & D6 resolved: `config/models.yaml` + `src/ai/registry.py` implementing Laya/HTTP-first `laya_local` -> `kev_local` optional -> `jev_api` -> `calibrated_heuristic` offline calibrated fallback, plus `fast_extractors` / `strong_extractors` pools and `backlog_eval` / `deep_eval` / `manual_url` routing, inspected via `python -m src.ai models` & `health`)*  
      `area/ai`, `phase/3`

## Phase 4 — Embeddings and assistants

- [x] **#4** Epic D — Embeddings and small classifiers: paper reviewer, personal-info helper, applier *(complete; Decision `D7` resolved as DuckDB `array_cosine_similarity` over Parquet, verified via [`docs/reports/epic-d-assistants-report.md`](../reports/epic-d-assistants-report.md) and `tests/test_epic_d_assistants.py`)*  
      `area/ai`, `phase/4`
- [x] **#21** D1: Embedding index over opportunities, raw documents, and applicant profiles *(done & D7 resolved: DuckDB `array_cosine_similarity` over Parquet at `data/lake/embeddings.parquet` + `embeddings.manifest.json` with zero new runtime dependencies; `src/ai/embed.py` with `LocalSemanticEmbedder` `local-tfidf-ngram-v1` `dim=256`, pluggable `OllamaEmbedder`/`GeminiEmbedder`, read-only SQLite `?mode=ro`, read-only `find_near_duplicates`, and `python -m src.ai <embed-build|search|near-dups>`; live `data/processed_history.db` check indexed `1,056` opportunities and flagged `Trento Excellence Grants` vs `University of Trento Excellence Grants` at `0.9916`)*  
      `area/data`, `area/ai`, `phase/4`
- [x] **#22** D2: Paper-review assistant with a written YAML rubric and quoted evidence spans *(done: `src/assist/rubrics/{sop_review,paper_review}.yaml` + `src/assist/review.py` `review_document` with verified substring `EvidenceSpan` offsets and cross-check `detect_unsupported_claims` citing both document & opportunity verbatim quotes, verified via `tests/test_epic_d_assistants.py`)*  
      `area/ai`, `phase/4`, `experimental`
- [x] **#23** D3: Personal-info helper and applier assistant: data-driven multi-profile support, checklists, gap analysis, ICS calendar *(done: `config/profiles/{physics_msc_template,cs_phd_template}.yaml`, `src/assist/profiles.py`, `src/assist/applier.py`, `src/assist/cli.py`, and `src/cli.py assist`; hard boundary enforced via `FORBIDDEN_CREDENTIAL_KEYS` raising `ValueError` and zero outbound HTTP/submission imports; verified live on **EPFL Excellence Fellowships 2027** (`deadline: 2026-12-15`) with `physics_msc_template` (`readiness=75`, `MISSING_DOC_SOP`) vs `cs_phd_template` (`readiness=82`, `TARGET_DEGREE_MISMATCH`), plus RFC 5545 ICS export of `15` `VEVENT`s with `-P14D`, `-P7D`, `-P1D` alarms)*  
      `area/ai`, `phase/4`, `experimental`

## Phase 5 — Statistics and prediction (experimental)

- [ ] **#6** Epic F — Methodology, statistics, and prediction (experimental)  
      `area/research`, `phase/5`, `experimental`
- [ ] **#27** F1: Type the deadline and parse it *(done: deterministic normalization & expiry in `src/core/dates.py`; remaining: store `deadline_raw` + parse confidence + cycle clustering + measured parse rate)*  
      `area/data`, `area/research`, `phase/5`
- [ ] **#28** F2: Source funnel and cost analytics: which sources earn their AI spend  
      `area/research`, `phase/5`
- [ ] **#29** F3: Experimental: predict reopening dates and next-cycle deadlines  
      `area/research`, `phase/5`, `experimental`
- [ ] **#30** F4: Experimental: score calibration, ranking quality, user verdict logging, and source-yield prediction  
      `area/research`, `phase/5`, `experimental`

---

## Sequencing constraints (they invert numeric order)

- **C1** (freeze the gold set and its decision-tier labels) must precede any tuning in C2/C3/C4.
- **C4** precedes C2/C3 in practice — the registry is what names the models.
- **B1** must precede **B2** (no portal disabled without provenance numbers).
- **A5** and **E1** must precede **B3** (canonical keys + `ingest_queue` before upstream backfill).
- **A1** precedes everything in Phase 1; **A2** precedes **A3** (lossless import before retiring legacy Excel read-modify-write).

## Standing rules

1. No claim of "faster", "cheaper", or "same quality" without a measurement on the frozen gold set (`C1`) and `0.2` baseline telemetry.
2. No portal or source removed without a published provenance table (`B1` — see [`docs/reports/epic-b-provenance-report.md`](../reports/epic-b-provenance-report.md)).
3. Canonical opportunity writes go through `src/store/writer.py` (and `src/core/store.py` compatibility facade).
4. An experimental issue may close with a recorded negative result — that is success, not failure.
