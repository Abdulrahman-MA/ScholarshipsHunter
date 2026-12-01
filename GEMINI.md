# ScholarshipsHunter Workspace Guidelines & Privacy Invariants

## 1. Zero Secret & Dossier Leaks to Git
* **Never Commit Personal Dossiers:** Any full applicant CV or master dossier matching `*PROFILE*.md` or `*Profile*.md` contains private personal history, grades, and phone/email contacts. Keep those files strictly local and excluded via `.gitignore` (only the high-level evaluation summary constant in `src/core/config.py` is intentionally tracked for prompt execution).
* **Never Commit Active Trackers:** `*.xlsx` and `*.xls` files (such as `scholarships_tracker.xlsx`) represent user output and private applicant shortlists. Never track them in version control.
* **Never Commit Browser Sessions:** Caches in `data/*_session/` (`profellow_session`, `mastersportal_session`, `wemakescholars_session`, `deep_evaluator_session`, `manual_evaluator_session`) contain live authentication cookies and must remain untracked.
* **Purge Committed Secrets:** If sensitive files or personal spreadsheets are ever committed by mistake, untrack them with `git rm --cached <path>`; run `git commit --amend` if only `HEAD` is affected, or rewrite earlier commits with `git filter-repo` before pushing.

## 2. API Key Management
* Never hardcode Groq or Gemini API keys in source files (`src/core/config.py`, `src/core/matcher.py`).
* Load keys exclusively from environment variables or `.env`; configure LLM clients to cycle through multi-key pools on HTTP `429` rate limits.
* Commit only `.env.example` with dummy placeholders.

## 3. Data Integrity & Concurrency
* Adhere to the pipeline rules in `.agent/skills/SCRAPING_PLAYBOOK.md`.
* Use `data/processed_history.db` (SQLite WAL canonical store via `src/core/store.py`) as the transactional source of truth and `scholarships_tracker.xlsx` as its synchronized projection. Never mark an item processed in `processed_hashes` before it has been durably persisted (and projected when Excel is the active target).
* Before evaluating the backlog queue, acquire the PID lock in `data/backlog_evaluation.lock` and exit if an active holder PID exists.
