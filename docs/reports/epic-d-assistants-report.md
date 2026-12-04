# Phase 4 — Epic D Verification & Near-Duplicate Report

- **Generated (UTC):** `2026-12-04T05:30:26Z`
- **Vector Backend (Decision D7):** DuckDB `array_cosine_similarity` over Parquet (`data/lake/embeddings.parquet`)
- **Embedding Model ID:** `local-tfidf-ngram-v1` (`dim=256`, deterministic lexical TF-IDF character/word n-gram projection with zero extra runtime dependencies; pluggable neural `OllamaEmbedder` / `GeminiEmbedder` adapters available when local Ollama or Gemini API keys are configured)

## `D1` Embedding Index & Read-Only Near-Duplicate Scan

- **Indexed Opportunities (`data/processed_history.db`):** `1,056` rows exported read-only to `data/lake/embeddings.parquet` and `data/lake/embeddings.manifest.json`.
- **Lexical Similarity Query (`"fully funded theoretical physics graduate fellowship"` Top 5):**
  1. `Post Career Break Fellowship (CERN)` — `Scholarships Corner` (`0.5852`)
  2. `University of Manitoba Graduate Fellowship (UMGF) 2027–2028` — `World Scholarship Opportunities (WhatsApp)` (`0.5074`)
  3. `ICTP Postgraduate Diploma Programme` — `OpportunityGenie` (`0.4983`)
  4. `MEXT IGPAS Scholarship 2027 in Japan` — `World Scholarship Opportunities (WhatsApp)` (`0.4912`)
  5. `University of Geneva Excellence Masters Fellowship 2027` — `Fully Scholarships (WhatsApp)` (`0.4905`)

- **Top Read-Only Near-Duplicate Pairs (`similarity >= 0.90`, zero auto-merges performed):**

| Similarity | Item A | Source A | Item B | Source B |
| ---: | :--- | :--- | :--- | :--- |
| `0.9916` | `Trento Excellence Grants` | `OpportunityGenie` | `University of Trento Excellence Grants` | `OpportunityGenie` |
| `0.9773` | `University of Messina Incentives` | `OpportunityGenie` | `University of Messina Student Incentives` | `OpportunityGenie` |
| `0.9763` | `University of Siena Grants` | `OpportunityGenie` | `University of Siena Merit Grants` | `OpportunityGenie` |
| `0.9715` | `University of Genoa Awards` | `OpportunityGenie` | `University of Genoa Performance Awards` | `OpportunityGenie` |
| `0.9492` | `EMSSE Scholarship in Europe` | `OpportunityGenie` | `EMJM EUROCULTURE SCHOLARSHIP IN EUROPE` | `OpportunityGenie` |
| `0.9485` | `Astronomy and Astrophysics Program` | `GradSchoolShopper` | `Astronomy & Astrophysics Program` | `GradSchoolShopper` |

> **Advisory-only note:** Pair #5 (`EMSSE Scholarship in Europe` vs `EMJM EUROCULTURE SCHOLARSHIP IN EUROPE` at `0.9492`) is a lexical false positive caused by shared `OpportunityGenie` boilerplate around `"Scholarship in Europe"`. This directly validates keeping `find_near_duplicates` strictly read-only and advisory (zero automatic merges in SQLite).

## `D2` YAML Rubric Review & Unsupported-Claim Audit

- **Built-in Rubrics (`src/assist/rubrics/`):** `sop_review.yaml` (5 SOP criteria) and `paper_review.yaml` (5 manuscript criteria), verified via `python -m src.assist rubrics` and `tests/test_epic_d_assistants.py`.
- **Verbatim Evidence Verification:** `review_document()` enforces `document_text[start_char:end_char] == quote` (`verified_in_document=True`) on every returned `EvidenceSpan`, falling back to deterministic local span extraction if an injected `llm_review_fn` returns unverified or hallucinated quotes.
- **Unsupported-Claim Cross-Check:** `detect_unsupported_claims(document_text, opportunity_text)` flags planted contradictions (funding/airfare claims, deadline mismatches, IELTS/TOEFL band requirements, degree/citizenship restrictions, duration, and FX-aware stipend claims) citing verified verbatim spans from both the applicant document and opportunity text.

## `D3` Real Open Opportunity Checklist & Multi-Profile Check

Verified read-only against **EPFL Excellence Fellowships 2027** (`deadline: 2026-12-15`, `EPFL, Switzerland`, `Funding: Full`, required documents `CV, Transcript, SOP`):

| Profile Config (`config/profiles/`) | Eligible | Readiness Score | Key Tailored Gaps Flagged |
| :--- | :---: | ---: | :--- |
| `physics_msc_template` (Profile #1) | `True` | `75` | `MISSING_DOC_SOP`, `FIELD_MISMATCH` (`All disciplines`) |
| `cs_phd_template` (Profile #2, zero code change) | `True` | `82` | `TARGET_DEGREE_MISMATCH` (`msc` vs `PhD`/`Postdoc`), `FIELD_MISMATCH` |

*(Score note: `cs_phd_template` scores `82` vs `physics_msc_template`'s `75` because `cs_phd_template` already marks its Statement of Purpose as ready whereas `physics_msc_template` carries a missing required `SOP` document penalty; `TARGET_DEGREE_MISMATCH` is surfaced as a non-blocking warning while `eligible` remains `True`.)*

- **RFC 5545 ICS Export (`python -m src.assist ics --limit 15`):** Generated `15` valid `VEVENT` calendar items with `-P14D`, `-P7D`, and `-P1D` `VALARM` reminders (`data/reports/deadlines_preview.ics`, gitignored runtime preview).
- **Hard Security Boundaries:** `src/assist/` contains zero outbound HTTP/browser imports, rejects credential keys (`password`, `token`, `cookie`, `api_key`, `passport_number`, `ssn`), and never performs external form submissions.
