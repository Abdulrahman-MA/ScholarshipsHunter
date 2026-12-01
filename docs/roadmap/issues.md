# Issue index

> Snapshot of the GitHub issue set for the master plan
> ([`docs/plans/2026-11-03-scholarships-hunter-master-implementation-plan.md`](../plans/2026-11-03-scholarships-hunter-master-implementation-plan.md)).
> The live tracker is the GitHub issue list; this file tracks current repo status alongside the plan in git.

**32 issues** · 6 milestones · labels: `area/*`, `phase/*`, `experimental`, `needs-decision`

## At a glance

| Phase | Epic | Task keys |
| :-- | :-- | :--- |
| Phase 0 — Foundations and measurement | [#5](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/5) | [0.1](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/7) · [0.2](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/8) · [E2](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/25) · [E3 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/26) · [#31](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/31) · [#32 ✓](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/32) |
| Phase 1 — Data platform | [#1](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/1) | [A1](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/9) · [A2](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/10) · [A3](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/11) · [A4](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/12) · [A5](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/13) · [E1](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/24) |
| Phase 2 — Source consolidation | [#2](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/2) | [B1](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/14) · [B2](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/15) · [B3](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/16) |
| Phase 3 — System-1 decision tier and model tiering | [#3](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/3) | [C1](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/17) · [C2](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/18) · [C3](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/19) · [C4](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/20) |
| Phase 4 — Embeddings and assistants | [#4](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/4) | [D1](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/21) · [D2](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/22) · [D3](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/23) |
| Phase 5 — Statistics and prediction (experimental) | [#6](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/6) | [F1](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/27) · [F2](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/28) · [F3](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/29) · [F4](https://github.com/Abdulrahman-MA/ScholarshipsHunter/issues/30) |

---

## Phase 0 — Foundations and measurement

- [ ] **#5** Epic E — Performance and structure: honest runs, real locks, small modules *(PID-checked file locks in `queue_store.py`, truthful exits `#26`, and desktop UI `#32` landed; remaining: `0.1`, `0.2`, `E2`)*  
      `area/perf`, `phase/0`
- [ ] **#7** 0.1: Bootstrap reproducible environment, lint, and CI *(5 offline pytest suites in `tests/` and `requirements.txt` landed; remaining: `pyproject.toml`, `uv.lock`, `ruff`, and GitHub Actions CI)*  
      `area/infra`, `phase/0`
- [ ] **#8** 0.2: Instrument a baseline: per-stage timings, LLM calls, tokens, Excel IO, source yield  
      `area/perf`, `phase/0`
- [ ] **#25** E2: Split the monolith into pipeline stages with a single CLI  
      `area/perf`, `phase/0`
- [x] **#26** E3: Make the run summary and exit status truthful per source *(done in `run_all.py` and `src/utils/daily_runner.py`)*  
      `area/perf`, `phase/0`
- [ ] **#31** Roadmap: SQLite WAL → DuckDB platform, source consolidation, System-1 tiering, assistants, and prediction research *(tracking issue mirrored by this file)*  
      `area/data`, `area/infra`, `phase/0`
- [x] **#32** Desktop GUI & HTTP preview (`src/desktop/`): pywebview + token-hardened loopback UI backed by `store.py` — see [desktop-api.md](../design/desktop-api.md)  
      `area/infra`, `phase/0`

## Phase 1 — Data platform

- [ ] **#1** Epic A — Data platform: SQLite WAL canonical store + DuckDB/Parquet analytics  
      `area/data`, `phase/1`
- [ ] **#9** A1: Canonical schema and migrations *(done: `opportunities`, `evaluations`, `ingest_queue`, `processed_hashes`, `suppressed_hashes` in `src/core/store.py` & `queue_store.py`; remaining: `raw_documents`, `profiles`, `applications`, `sources`, and versioned migrations)*  
      `area/data`, `phase/1`
- [ ] **#10** A2: Import existing Excel sheets into the store, losslessly and idempotently *(done: `bootstrap_from_excel_if_empty` auto-seed; remaining: multi-sheet/CSV CLI importer with `--dry-run` and `legacy_import` evaluation rows)*  
      `area/data`, `phase/1`
- [ ] **#11** A3: Demote Excel to a pure projection *(done: `store.project_to_excel()`, file locks, and `src/desktop/tracker.py` reading SQLite; remaining: retire direct Excel read-modify-write paths in `exporter.py`, `clean_excel.py`, and `deep_evaluator.py`)*  
      `area/data`, `area/perf`, `phase/1`
- [ ] **#12** A4: DuckDB analytical layer: Parquet marts (`data/lake/`) and a query CLI  
      `area/data`, `area/perf`, `phase/1`
- [ ] **#13** A5: Consolidate identity and deduplication *(done: `store.canonical_key_for_row()`, `queue_store.get_hash()`, `suppressed_hashes`, and `http_client.canonicalize_url()`; remaining: unify legacy GSS/HussainSilat/CatchThatScholarship alias heuristics out of `reconcile_db.py` & `clean_excel.py`)*  
      `area/data`, `area/perf`, `phase/1`
- [ ] **#24** E1: Replace `data/scraped_backlog.json` with a leased database queue *(done: `ingest_queue` DDL in `store.py` and atomic PID-locked `queue_store.py`; remaining: wire scrapers, `src/main.py`, and `desktop/tracker.py` to lease/heartbeat/ack rows in `ingest_queue`)*  
      `area/data`, `area/perf`, `phase/1`

## Phase 2 — Source consolidation

- [ ] **#2** Epic B — Source consolidation: prune redundant aggregator portals, expand upstream direct & catalog sources  
      `area/sources`, `phase/2`
- [ ] **#14** B1: Measure portal provenance across `data/portal_sources.json` (7 portals) and `data/seed_links.txt` vs. direct/catalog scrapers (`opportunitygenie.py`, `gradschoolshopper.py`, `hussainsilat.py`, `profellow.py`, `wemakescholars.py`, `mastersportal.py`, `catchthatscholarship.py`)  
      `area/sources`, `phase/2`
- [ ] **#15** B2: Extend `data/portal_sources.json` with provenance metadata (`origin_type`, `overlap_rate`, `duplicate_of`), disable redundant aggregator portals, and remove hardcoded `AGGREGATOR_HOSTS` from `src/main.py`  
      `area/sources`, `phase/2`, `needs-decision`
- [ ] **#16** B3: Backfill upstream direct university & catalog feeds for disabled portals so unique qualified coverage does not drop  
      `area/sources`, `phase/2`

## Phase 3 — System-1 decision tier and model tiering

- [ ] **#3** Epic C — System-1 fast path: cheap calibrated decision models first, escalate only on doubt  
      `area/ai`, `phase/3`
- [ ] **#17** C1: Freeze a ~300-item gold set with decision-tier labels and build the evaluation harness *(deferred gate: in-repo redacted vs. local-only)*  
      `area/ai`, `area/research`, `phase/3`, `needs-decision`
- [ ] **#18** C2: System-1 decision gate — calibrated `Laya`/`Kev` typed questions (`bool`, `choice`, `score`) decide the easy majority  
      `area/ai`, `phase/3`
- [ ] **#19** C3: Generative extraction for survivors only, with confidence-based escalation and one shared prompt builder  
      `area/ai`, `phase/3`
- [ ] **#20** C4: Model registry (`config/models.yaml`) and per-stage routing for decision models and extractors *(deferred gate: Laya-first vs. Kev-4B)*  
      `area/ai`, `phase/3`, `needs-decision`

## Phase 4 — Embeddings and assistants

- [ ] **#4** Epic D — Embeddings and small classifiers: paper reviewer, personal-info helper, applier  
      `area/ai`, `phase/4`
- [ ] **#21** D1: Embedding index over opportunities, raw documents, and applicant profiles *(deferred gate: `duckdb vss` vs. `sqlite-vec`)*  
      `area/data`, `area/ai`, `phase/4`, `needs-decision`
- [ ] **#22** D2: Paper-review assistant with a written YAML rubric and quoted evidence spans  
      `area/ai`, `phase/4`, `experimental`
- [ ] **#23** D3: Personal-info helper and applier assistant: data-driven multi-profile support, checklists, gap analysis, ICS calendar  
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
2. No portal or source removed without a published provenance table (`B1`).
3. Canonical opportunity writes go through `src/core/store.py` (target: `src/store/writer.py`).
4. An experimental issue may close with a recorded negative result — that is success, not failure.
