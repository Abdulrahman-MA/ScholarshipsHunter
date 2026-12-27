---
version: 1
slug: "src-desktop-ui-index-html"
primary_target: "src/desktop/ui/index.html"
related_targets: ["src/desktop/ui/styles.css","src/desktop/ui/app.js"]
---

# Surface Brief: Scholarships Hunter Desktop App

- **Scope:** Full ground-up UI/UX redesign of the pywebview + loopback web desktop workstation (`src/desktop/ui/index.html`, `src/desktop/ui/styles.css`, `src/desktop/ui/app.js`) backed by extended `src/desktop/bridge.py`.
- **Visitor mode:** Operate
- **Audience:** Graduate scholarship and fellowship applicants (MSc, PhD, Direct PhD, internships, summer schools) across academic disciplines using switchable applicant profiles.
- **Job & primary tasks:** Daily triage of active opportunities and closing deadlines; one-click or keyboard-driven status updates (`Applied`, `Done`, `Re-evaluate`); running and monitoring multi-source scrapers and live streaming logs; inspecting DuckDB analytical marts, semantic search, and read-only near-duplicates; auditing SOP/paper drafts against YAML rubrics with verbatim evidence and contradiction flags; checking profile-tailored readiness checklists and exporting RFC 5545 `.ics` deadline calendars; managing API keys and Windows daily sweep schedules.
- **Proof & real content:** Live SQLite WAL store (`data/processed_history.db`), Parquet lake (`data/lake/*.parquet`), local vector index (`data/lake/embeddings.parquet`), profile templates (`config/profiles/*.yaml`), and review rubrics (`src/assist/rubrics/*.yaml`).
- **Constraints:** Zero-build vanilla HTML/CSS/JS inside `src/desktop/ui/`; preserve `http-bridge.js` and strict CSP (`script-src 'self'`, `connect-src 'self'`, no `mock.js`); responsive from `1440×900` down to minimum desktop `1024×680` and narrow preview widths; zero hardcoded discipline lock-in; zero credential/secret leaks; preserve existing desktop test suite.
- **Signature interaction & motion grammar:** Persistent top command bar with instant `/` & `Ctrl+K` quick-search/command palette, live-reactive filter telemetry with zero layout jump, keyboard row triage (`j`/`k` navigate, `a` Applied, `d` Done, `o` Open link, `r` Re-evaluate), ranked dot-and-bar score magnitude glyphs, and a dockable bottom Live Activity & Log Drawer reachable from every view. Motion uses crisp `160–200ms` `cubic-bezier(0.16, 1, 0.3, 1)` transitions for state changes, inspector refreshes, and drawer reveal, honoring `prefers-reduced-motion`.

## Direction contract

THESIS: Nordic Reading Room turns Scholarships Hunter into a calm, daylight three-zone research workstation for multi-profile graduate triage—refusing both generic dark-mode neon/indigo SaaS dashboards and the rejected dark-styx amber serif editorial table.

OWN-WORLD: Committed deep Nordic fjord-slate navigation rail (`#102A3A`) with high-contrast slate-tinted foregrounds (`#E2EDF3`, `#A9C6D8`), crisp porcelain working canvases (`#FFFFFF`) resting on cool ice-birch structural ground (`#F0F4F8`), slate-navy ink (`#0F172A`), Nordic cerulean primary action and focus (`#0284C7` / `#0369A1`), and calibrated semantic indicators (emerald `#15803D`, ochre `#B45309`, crimson `#B91C1C`); `Figtree` UI sans paired strictly with `JetBrains Mono` for tabular scores, dates, counts, and logs, clean inline SVG stroke icons, zero nested cards, and zero heading eyebrows.

STORY: Within seconds of opening, the applicant sees their active profile, upcoming closing deadlines, strong-fit counts, and pipeline health; they filter and triage opportunities at keyboard speed, inspect fit rationale alongside live profile readiness, monitor scrapers and streaming logs from any screen, query DuckDB marts and semantic search, and audit SOP drafts for contradictions before submitting.

FIRST VIEWPORT: Matches `.impeccable/mocks/decision/assigned.html`—a `236px` fjord-slate left rail (brand, interactive applicant profile switcher, 6 workspace views with live counts, and pipeline status footer), a `58px` crisp white top command bar (`Ctrl+K` global search trigger, live active-jobs/fit pill opening the dockable log drawer, quick `Run Daily Sweep` and `Evaluate URL` actions), and the primary workspace opening directly onto live operational triage with the 4-figure strip, reactive filter bar with live result telemetry, sortable tabular list carrying ranked magnitude dot-glyphs, and a `410px` pinned contextual dossier inspector with profile readiness bar and primary `Open Official Portal` + `Applied` / `Done` / `Re-evaluate` controls.

FORM: Nordic Reading Room (position 3 of 7 on the grounded list; raised by live reactive filter telemetry from variable-font-specimen, ranked magnitude score glyphs from notation-diagram-systems-star-atlas, and high-contrast positional state pills from aww2-zoo-gardens-guide-map), seed:c4c6f72a27c2199e.

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance.
