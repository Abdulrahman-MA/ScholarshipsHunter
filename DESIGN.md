---
name: Scholarships Hunter
description: Calm daylight Nordic Reading Room desktop workstation for multi-profile graduate scholarship triage, pipeline monitoring, analytics, and SOP auditing.
colors:
  accent: "#0369A1"
  accent-hover: "#075985"
  accent-bright: "#0284C7"
  accent-tint: "#E0F2FE"
  accent-border: "#7DD3FC"
  rail-bg: "#102A3A"
  rail-deep: "#0B202D"
  rail-surface: "#173A4F"
  rail-border: "#224B63"
  rail-ink: "#F1F6FA"
  rail-muted: "#B2D0E0"
  rail-hover: "#193E54"
  ground: "#F0F4F8"
  surface: "#FFFFFF"
  surface-subtle: "#F7FAFC"
  surface-hover: "#F1F6FA"
  surface-selected: "#E6F3FC"
  border: "#D5E0EA"
  border-strong: "#B8C8D8"
  ink: "#0F172A"
  ink-body: "#253345"
  ink-muted: "#475569"
  fit-solid: "#15803D"
  fit-ink: "#166534"
  fit-bg: "#ECFDF5"
  fit-border: "#A7F3D0"
  warn-solid: "#B45309"
  warn-ink: "#92400E"
  warn-bg: "#FFFBEB"
  warn-border: "#FDE68A"
  err-solid: "#B91C1C"
  err-ink: "#991B1B"
  err-bg: "#FEF2F2"
  err-border: "#FECACA"
  log-bg: "#0D1E29"
  log-ink: "#D8E6F0"
  log-muted: "#8EB2C7"
  log-ok: "#6EE7B7"
  log-warn: "#FCD34D"
  log-err: "#FCA5A5"
typography:
  display:
    fontFamily: "JetBrains Mono, Consolas, ui-monospace, monospace"
    fontSize: "24px"
    fontWeight: 600
    lineHeight: 1.1
    letterSpacing: "-0.02em"
    fontFeature: "tnum"
  headline:
    fontFamily: "Figtree, Segoe UI, system-ui, -apple-system, sans-serif"
    fontSize: "22px"
    fontWeight: 700
    lineHeight: 1.2
    letterSpacing: "-0.02em"
  title:
    fontFamily: "Figtree, Segoe UI, system-ui, -apple-system, sans-serif"
    fontSize: "18px"
    fontWeight: 700
    lineHeight: 1.25
    letterSpacing: "-0.015em"
  title-sm:
    fontFamily: "Figtree, Segoe UI, system-ui, -apple-system, sans-serif"
    fontSize: "15.5px"
    fontWeight: 700
    lineHeight: 1.2
    letterSpacing: "-0.01em"
  body:
    fontFamily: "Figtree, Segoe UI, system-ui, -apple-system, sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: 1.5
  label:
    fontFamily: "Figtree, Segoe UI, system-ui, -apple-system, sans-serif"
    fontSize: "12px"
    fontWeight: 600
    lineHeight: 1.4
  mono:
    fontFamily: "JetBrains Mono, Consolas, ui-monospace, monospace"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: 1.65
    fontFeature: "tnum"
rounded:
  xs: "4px"
  sm: "6px"
  md: "8px"
  lg: "10px"
  pill: "99px"
  full: "50%"
spacing:
  xs: "4px"
  sm: "8px"
  md: "12px"
  base: "16px"
  section: "18px"
  lg: "20px"
  xl: "24px"
components:
  button-primary:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.surface}"
    typography: "{typography.label}"
    rounded: "{rounded.md}"
    padding: "7px 14px"
  button-primary-hover:
    backgroundColor: "{colors.accent-hover}"
    textColor: "{colors.surface}"
  button-secondary:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.label}"
    rounded: "{rounded.md}"
    padding: "7px 14px"
  button-secondary-hover:
    backgroundColor: "{colors.surface-hover}"
    textColor: "{colors.accent-hover}"
  button-danger:
    backgroundColor: "{colors.err-bg}"
    textColor: "{colors.err-ink}"
    typography: "{typography.label}"
    rounded: "{rounded.md}"
    padding: "7px 14px"
  button-ghost:
    backgroundColor: "transparent"
    textColor: "{colors.accent}"
    typography: "{typography.label}"
    rounded: "{rounded.sm}"
    padding: "5px 9px"
  button-ghost-hover:
    backgroundColor: "{colors.accent-tint}"
    textColor: "{colors.accent}"
  chip:
    backgroundColor: "{colors.surface-subtle}"
    textColor: "{colors.ink-body}"
    typography: "{typography.label}"
    rounded: "{rounded.pill}"
    padding: "4px 10px"
  chip-active:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.surface}"
  input:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    rounded: "{rounded.sm}"
    padding: "7px 10px"
  command-trigger:
    backgroundColor: "{colors.ground}"
    textColor: "{colors.ink-muted}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: "7px 12px"
  nav-item:
    backgroundColor: "transparent"
    textColor: "{colors.rail-muted}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: "9px 11px"
  nav-item-hover:
    backgroundColor: "{colors.rail-hover}"
    textColor: "{colors.surface}"
  nav-item-active:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.surface}"
  panel:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.lg}"
    padding: "18px 20px"
  kpi-strip:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.lg}"
    padding: "12px 16px"
  badge-fit:
    backgroundColor: "{colors.fit-bg}"
    textColor: "{colors.fit-ink}"
    typography: "{typography.mono}"
    rounded: "{rounded.sm}"
    padding: "3px 8px"
  badge-warn:
    backgroundColor: "{colors.warn-bg}"
    textColor: "{colors.warn-ink}"
    typography: "{typography.mono}"
    rounded: "{rounded.sm}"
    padding: "3px 8px"
  badge-err:
    backgroundColor: "{colors.err-bg}"
    textColor: "{colors.err-ink}"
    typography: "{typography.mono}"
    rounded: "{rounded.sm}"
    padding: "3px 8px"
  live-pill:
    backgroundColor: "{colors.fit-bg}"
    textColor: "{colors.fit-ink}"
    typography: "{typography.label}"
    rounded: "{rounded.pill}"
    padding: "6px 12px"
  live-pill-running:
    backgroundColor: "{colors.accent-tint}"
    textColor: "{colors.accent-hover}"
  log-console:
    backgroundColor: "{colors.log-bg}"
    textColor: "{colors.log-ink}"
    typography: "{typography.mono}"
    rounded: "{rounded.md}"
    padding: "12px 14px"
  rail:
    backgroundColor: "{colors.rail-bg}"
    textColor: "{colors.rail-ink}"
    width: "236px"
    padding: "18px 14px 14px"
  topbar:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    height: "58px"
    padding: "0 20px"
  inspector:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    width: "410px"
    padding: "16px 20px"
  log-drawer:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    height: "196px"
---

# Design System: Scholarships Hunter

## Overview

**Creative North Star: "Nordic Reading Room"**

Scholarships Hunter is a daylight three-zone research workstation built for high-density graduate funding triage, pipeline supervision, local DuckDB/vector analytics, and rubric-verified SOP auditing. A committed deep fjord-slate navigation rail (`#102A3A`) anchors the left edge while crisp porcelain working surfaces (`#FFFFFF`) sit over a cool ice-birch structural ground (`#F0F4F8`), keeping hundreds of deadlines, match scores, and long-form rationales calm and legible during daily triage and deep preparation sessions.

The system deliberately refuses both generic dark-mode neon/indigo SaaS dashboards and dark amber-serif editorial tables. Instead, it treats the application like an archival instrument: single-pixel birch rules separate data without nested cards, Nordic cerulean (`#0369A1` fill, `#0284C7` focus ring) carries interactive authority without competing against semantic match indicators, and self-hosted `Figtree` pairs strictly with tabular `JetBrains Mono` for scores, dates, counts, and streaming logs. Where the build refined the initial direction contract, it tightened contrast—lifting rail inks to `#F1F6FA` and `#B2D0E0` and separating Deep Cerulean (`#0369A1`) for filled controls from brighter Cerulean Focus (`#0284C7`) for keyboard outlines.

**Key Characteristics:**
- Daylight porcelain surfaces (`#FFFFFF`) over cool ice-birch ground (`#F0F4F8`), anchored by a dark fjord-slate navigation rail (`#102A3A`) and midnight-fjord log consoles (`#0D1E29`).
- Single brand accent in Nordic cerulean (`#0369A1` primary fill, `#075985` hover/tinted ink, `#0284C7` focus outline) leaving emerald, ochre, and crimson exclusively for factual status and match tiers.
- Local zero-CDN WOFF2 typography pairing geometric sans (`Figtree`, 400–700) with tabular monospace (`JetBrains Mono`, 400–600) under strict CSP (`script-src 'self'`).
- Keyboard-first triage grammar (`Ctrl+K`, `/`, `J`/`K`, `A`, `D`, `O`, `R`, `L`, `?`) with ranked four-dot magnitude glyphs and a dockable bottom live log drawer reachable from every view.
- Flat hairline elevation across resting workspaces, reserving soft shadows strictly for floating command palettes, modal dialogs, and toasts.

## Colors

A daylight-first cool-slate neutral architecture paired with a single Nordic cerulean interactive voice, calibrated four-step semantic indicators, and deep fjord surfaces reserved for global navigation and streaming logs.

### Primary
- **Deep Cerulean** (`#0369A1`): Primary action buttons, active navigation rail items, selected quick-filter chips, active analytics/assistant subtabs, brand mark tile, inline links, active column sort triangles, default progress/bar fills, and native input accent color.
- **Cerulean Deep** (`#075985`): Hover fill on primary buttons, hover text on secondary buttons/chips/quick actions, high-contrast ink inside tinted running pills, profile readiness headings, verbatim evidence quote span offsets, and active command palette items.
- **Cerulean Focus** (`#0284C7`): Reserved strictly for `:focus-visible` keyboard outlines (`2px solid`) and focused input/search field borders so focus remains distinct from resting primary fills.
- **Sky Wash** (`#E0F2FE`): Text selection highlight, ghost button hover wash, row quick-action hover fill, and running/informational status pills.
- **Sky Border** (`#7DD3FC`): Perimeter stroke on running/informational pills, hover highlight border on dark-rail controls (profile selector and pipeline trigger), and task identifier labels inside dark log streams.

### Neutral
- **Fjord Slate** (`#102A3A`): Left navigation rail canvas and default notification toast background.
- **Abyssal Slate** (`#0B202D`): Right perimeter rule of the navigation rail, profile selector input surface, pipeline status trigger background, and active navigation count chip tint.
- **Harbor Slate** (`#173A4F`): Elevated dark container holding the interactive applicant profile switcher inside the rail.
- **Sound Divider** (`#224B63`): Hairline structural borders inside the navigation rail (profile card, profile dropdown, pipeline footer trigger, log shortcut badge) and toast borders.
- **Frost White** (`#F1F6FA`): Primary foreground text on fjord-slate rail controls (with pure `#FFFFFF` reserved for brand name, active nav items, hovered nav labels, and pipeline status title).
- **Mist Slate** (`#B2D0E0`): Inactive navigation labels, brand subtitle, profile metadata, field labels, and pipeline secondary timestamps on dark rail surfaces.
- **Fjord Hover** (`#193E54`): Hover background fill on inactive navigation rail buttons.
- **Ice Birch** (`#F0F4F8`): Structural viewport background beneath all working panels, resting command-trigger and search-field fills, horizontal bar tracks, and calm/idle badge backgrounds.
- **Porcelain White** (`#FFFFFF`): Primary daylight working canvas across the topbar, KPI strip, filter bar, data table container, dossier inspector, workspace panels, secondary buttons, form controls, and modal dialogs.
- **Snow Veil** (`#F7FAFC`): Subtle recessed daylight fill for sticky table headers, unselected filter chips, inspector specification grids, SOP verbatim quote callouts, and the dockable log drawer header.
- **Frost Wash** (`#F1F6FA`): Light hover surface for table rows, interactive KPI strip cells, secondary buttons, icon buttons, and inactive subtabs.
- **Glacier Tint** (`#E6F3FC`): Active selection wash for the currently inspected table row, active KPI filter cell, and highlighted command-palette row.
- **Birch Hairline** (`#D5E0EA`): Standard `1px` structural divider for the topbar bottom rule, panel frames, KPI strip dividers, sticky table headers, inspector left border, and section separators.
- **Slate Rule** (`#B8C8D8`): Higher-contrast `1px` control stroke for inputs, selects, secondary buttons, filter chips, command trigger, keyboard keycaps, floating overlays, and the log drawer top edge.
- **Nordic Slate Ink** (`#0F172A`): Primary headings, opportunity titles, KPI figures, specification values, and primary control text.
- **Reading Slate** (`#253345`): Long-form AI rationale prose, preparation steps, table funding descriptions, chip labels, keycap text, and checklist detail lines.
- **Muted Slate** (`#475569`): Page subtitles, table column headers, form labels, secondary row metadata, placeholder text, empty states, and unscored match labels.

### Semantic
- **Emerald Solid** (`#15803D`): Strong-fit (`75+`) KPI numerals, filled magnitude score dots, high-score histogram bars, ready progress fills, and the resting topbar live-status dot.
- **Emerald Ink** (`#166534`): Text inside strong-fit score badges, `OK`/`Applied`/`Done` state pills, resting live-status pill, and tracker-clean summary notes.
- **Emerald Wash** (`#ECFDF5`): Tinted background for strong-fit badges, positive state pills, and the resting live-status pill.
- **Emerald Rule** (`#A7F3D0`): `1px` perimeter stroke pairing with Emerald Wash on positive badges and live pills.
- **Ochre Solid** (`#B45309`): Closing-in-30d KPI numerals, second-look (`50–74`) magnitude dots, mid-band score bars, and caution readiness fills.
- **Ochre Ink** (`#92400E`): Text inside closing-soon deadline badges, second-look score badges, warning state pills, and checklist gap callouts.
- **Ochre Wash** (`#FFFBEB`): Tinted fill for closing-soon deadline badges, second-look score badges, warning state pills, and non-blocking checklist gap boxes.
- **Ochre Rule** (`#FDE68A`): `1px` perimeter stroke pairing with Ochre Wash.
- **Crimson Solid** (`#B91C1C`): Low-fit (`<50`) magnitude dots, overdue/7-day deadline bucket counts, low-score bars, blocker readiness fills, and error toast border.
- **Crimson Ink** (`#991B1B`): Text for expired/urgent (`<=7d`) deadline badges, failed/blocker state pills, danger buttons, inline view alerts, SOP contradiction boxes, modal errors, and error toast backgrounds.
- **Crimson Wash** (`#FEF2F2`): Tinted surface for danger buttons (`Stop`), urgent/expired badges, view alert banners, blocker gap boxes, and SOP factual contradiction panels.
- **Crimson Rule** (`#FECACA`): `1px` perimeter stroke pairing with Crimson Wash.
- **Midnight Fjord** (`#0D1E29`): Dedicated dark terminal canvas for live scraper/evaluator log streams in both `Sources & Logs` and the dockable bottom log drawer.
- **Console Frost** (`#D8E6F0`): Default streaming log message ink on Midnight Fjord.
- **Console Slate** (`#8EB2C7`): Timestamp prefix ink and empty-log hint text inside log streams.
- **Console Mint** (`#6EE7B7`): Success (`ok`) log line ink on Midnight Fjord.
- **Console Amber** (`#FCD34D`): Warning (`warn`) log line ink on Midnight Fjord.
- **Console Coral** (`#FCA5A5`): Error (`error`) log line ink on Midnight Fjord.

### Named Rules
**The One Accent Voice Rule.** Deep Cerulean (`#0369A1`) is the sole interactive brand color across all six workspaces; emerald, ochre, and crimson are strictly reserved for factual match tiers, deadline urgency, API/task health, and destructive stop controls—never decorative chrome.

**The Calibrated Semantic Four-Step Rule.** Every light-surface semantic indicator pairs an ink, wash background, `1px` border rule, and solid chart/dot token from the same hue family (`fit-*`, `warn-*`, `err-*`) so badges stay legible without heavy saturated blocks.

**The Daylight Canvas, Fjord Anchor Rule.** Working research surfaces remain daylight porcelain (`#FFFFFF`) over ice-birch ground (`#F0F4F8`); dark fjord surfaces are restricted strictly to the global navigation rail (`#102A3A`), live terminal log streams (`#0D1E29`), and transient confirmation toasts (`#102A3A`).

## Typography

**Display / Metric Font:** `JetBrains Mono` (local WOFF2 variable `400–600`, fallback `Consolas, ui-monospace, monospace`)
**Body / UI Font:** `Figtree` (local WOFF2 variable `400–700`, fallback `"Segoe UI", system-ui, -apple-system, sans-serif`)

**Character:** Clean geometric humanist sans (`Figtree`) paired with high-legibility tabular monospace (`JetBrains Mono`) so reading-heavy rationales and dense numerical scores never blur into one texture. All four font subsets (`figtree-latin.woff2`, `figtree-latin-ext.woff2`, `jetbrains-mono-latin.woff2`, `jetbrains-mono-latin-ext.woff2`) are self-hosted in `src/desktop/ui/fonts/` with `font-display: swap` to satisfy strict loopback CSP without external font requests.

### Hierarchy
- **Display (`display`):** Tabular `JetBrains Mono` (`600`, `24px`, line-height `1.1`, letter-spacing `-0.02em`, `tabular-nums`; compacts to `20px` below `560px`; `22px` on analytics deadline bucket counts). Reserved for top-level KPI strip metrics and quantitative bucket totals.
- **Headline (`headline`):** `Figtree` (`700`, `22px`, line-height `1.2`, letter-spacing `-0.02em`). Primary page title in workspace headers on Overview, Sources & Logs, Analytics & Search, Application Assistant, and Tools & Settings.
- **Title (`title`):** `Figtree` (`700`, `18px`, line-height `1.25`, letter-spacing `-0.015em`, `text-wrap: balance`). Selected opportunity headline in the dossier inspector (`17px` in modal headers).
- **Title-Sm (`title-sm`):** `Figtree` (`700`, `15.5px`, line-height `1.2`, letter-spacing `-0.01em`). Workspace panel headers and rail brand lockup (`-0.015em` on brand lockup).
- **Body (`body`):** `Figtree` (`400`, `14px` root base, line-height `1.5`; `13.5px` in table rows, sidebar nav, page subtitles, and prose blocks). Long-form AI rationales and SOP text areas lift to `1.6` line-height and cap reading measure at `65ch–68ch`.
- **Label (`label`):** `Figtree` (`600`, `12px`, line-height `1.4`; `13px` on standard buttons and command placeholder; `500` on KPI captions and inactive nav buttons). Sentence-case table column headers, filter labels, chips, specification keys, and status pills.
- **Mono (`mono`):** `JetBrains Mono` (`400` in log streams / `600` in scores and badges, `12px`, line-height `1.65` in console logs, `tabular-nums`; `13px` on magnitude scores, `11.5px` on keyboard keycaps, `11px` on SOP character offset spans). Used for scores, ISO deadlines, counts, PIDs/timers, masked API keys, live telemetry, and console logs.

### Named Rules
**The Strict Tabular Mono Rule.** Every score, deadline date, countdown, row count, elapsed timer, masked key, character span, and console line uses `JetBrains Mono` with `font-variant-numeric: tabular-nums` so columns align vertically and live polling updates never jitter horizontally.

**The Zero-Eyebrow Hierarchy Rule.** Establish hierarchy through weight, size, and spatial separation in natural sentence case (`12px`–`22px`); never stack all-caps micro-kickers or tracked eyebrow labels above headings.

## Layout

Scholarships Hunter uses a locked three-zone desktop shell (`100vh`, `overflow: hidden`) calibrated for the `pywebview` default window (`1280×820`) and minimum desktop footprint (`1024×680`), plus narrow loopback preview widths.

- **Primary Shell Grid:** Fixed left navigation rail (`236px`) paired with a flexible main column (`minmax(0, 1fr)`). Inside the main column sit a fixed `58px` top command bar (`0 20px` padding), a flexible scrolling/split workspace stage, and an optional dockable bottom live log drawer (`196px` height) accessible from every view.
- **Default Triage Split (Opportunities):** Two-pane horizontal split (`minmax(0, 1fr)` main triage column + `410px` pinned right-hand contextual dossier inspector separated by a `1px` birch hairline). The triage column stacks four flat bands with `12px` vertical rhythm (`16px 20px` outer padding): the 4-cell KPI strip, reactive filter bar, single-line live telemetry bar, and flex-filling scrollable data table (`50` rows per page).
- **Secondary Workspace Grids:** Standard scrolling canvas (`22px 24px 36px` padding, `18px` vertical and grid gap) using balanced asymmetric or two-column grids: Overview `1.45fr / 1fr`, Sources & Logs vertical split `1.35fr` ledger over `0.85fr` live stream (`20px 24px 18px` padding, `14px` gap), Analytics & Settings `2` equal columns with `span-2` full-width tables and `3`-column deadline urgency grid, Checklist `1.3fr / 1fr`, and SOP Review `1.05fr / 1fr`.
- **Spacing Rhythm:** Grounded in a compact utility scale—`4px` tight inline groups, `8px` control clusters and form rows, `12px` triage bands and table cell rhythm, `16px` rail and inspector sections, `18px` panel vertical padding and multi-column workspace gaps, `20px` horizontal container padding, and `24px` page-view margins.
- **Responsive Breakpoints:**
  - `<= 1260px` (Compact Desktop / `1024×680` minimum window): Rail narrows to `204px`, inspector narrows to `334px`, the Opportunity table hides the `Funding` column and hover quick actions, keyboard shortcut hints hide from the telemetry bar, and expanded secondary filters shift from `4` columns to `2`.
  - `<= 960px` (Stacked Split): Opportunities layout switches to a single scrolling column with the table capped at `390px` above the full-width inspector; all multi-column workspace grids (`Overview`, `Analytics`, `Checklist`, `SOP`, `Settings`) collapse to `1` column, and `Sources & Logs` stacks ledger (`400px` max) over log stream (`220px`).
  - `<= 860px` (Off-Canvas Rail): Shell becomes single-column; the rail detaches as a fixed `248px` slide-out drawer (`200ms` ease) behind a `rgba(15, 23, 42, 0.42)` backdrop triggered by the topbar menu button; topbar hides the live status pill, `Run Daily Sweep` button, and command keycap; KPI strip and deadline buckets shift to `2` columns.
  - `<= 560px` (Narrow Preview): Main triage padding tightens to `12px`, KPI values step down to `20px`, table match/deadline columns compact to `76px` / `92px`, magnitude dots shrink to `5px`, and cell padding tightens to `8px 6px`.

### Named Rules
**The Zero Nested Cards Rule.** Never place bordered cards inside bordered cards; inside any panel or inspector, partition secondary sections using `1px` horizontal rules (`#D5E0EA`), subtle recessed strips (`#F7FAFC` spec grids), or divided bands (the single 4-cell KPI strip).

**The Three-Zone Viewport Lock Rule.** On desktop viewports (`> 960px`), keep the left rail, top command bar, table header, inspector action footer, and dockable log drawer anchored while only the table body, inspector narrative, and log stream scroll independently.

## Elevation & Depth

Surfaces are flat by default. Depth and hierarchy come from structural surface contrast—the dark fjord-slate rail (`#102A3A`) against the cool ice-birch ground (`#F0F4F8`) carrying crisp white porcelain panels (`#FFFFFF`) framed by `1px` birch hairlines (`#D5E0EA`) and slate control rules (`#B8C8D8`). Resting panels, KPI bands, tables, buttons, and the dossier inspector carry zero drop shadows.

### Shadow Vocabulary
- **Floating Overlay (`--shadow-float`):** `box-shadow: 0 12px 32px rgba(15, 23, 42, 0.14), 0 2px 8px rgba(15, 23, 42, 0.08)` — Applied exclusively to transient top-layer overlays that detach from the flat grid: the Command Palette (`580px`), Modal Dialogs (`480px`), and bottom-right Toast notifications (`380px` max).
- **Overlay Backdrop Scrim:** `background: rgba(15, 23, 42, 0.42)` — Dims the workspace behind native `<dialog>` overlays and the mobile slide-out navigation rail without blur filters.

### Named Rules
**The Hairline-First, Float-Only Shadow Rule.** Resting workspace containers use `1px` borders and surface stepping (`#F0F4F8` -> `#FFFFFF`) instead of shadows; drop shadows appear strictly on floating overlays (`--shadow-float`).

## Shapes

Every interactive control and container follows a restrained, instrument-like corner hierarchy with uniform `1px` borders and clean inline stroke SVG icons (`stroke="currentColor"`, round caps/joins, `1.75–2px` stroke weight at `14px`, `17px`, `20px`, or `34px`):

- **Micro (`4px`):** Keyboard keycaps, inline row quick-action buttons, rail log shortcut hints, and skeleton shimmer bars.
- **Small (`6px`, `--radius-sm`):** Text inputs, search boxes, selects, textareas, compact buttons, icon buttons, ghost buttons, score/deadline/status badges, subtabs, command-palette rows, and SOP evidence quote boxes.
- **Medium (`8px`, `--radius-md`):** Standard buttons, navigation rail links, brand mark square, rail profile/pipeline cards, command trigger, alert banners, inspector spec grid and readiness strip, log stream consoles, subtab tracks, gap/contradiction callouts, and toast notifications.
- **Large (`10px`, `--radius-lg`):** Top-level structural containers—KPI strip, filter bar, data table surface, workspace panels, empty-state panels, command palette shell, and modal boxes.
- **Pill (`99px`) & Circle (`50%`):** Full pill ends strictly on toggle filter chips, topbar live status pill, rail count pills, horizontal bar/progress tracks, and thin scrollbars; `50%` circles strictly on live status dots (`7px`–`8px`) and ranked magnitude score dots (`6px`).
- **Motion & Focus Shape:** Keyboard focus draws a crisp `2px solid` `#0284C7` ring (`2px` offset, or `-2px` inset on focused table rows). Transitions share `--ease: cubic-bezier(0.16, 1, 0.3, 1)` across `120ms` row hovers, `130ms` hover quick-action reveals, `150ms` button/nav/chip/input states, `180ms` drawer/toast entrances, `200ms` mobile rail slide, and `220ms` readiness meter fills; `prefers-reduced-motion: reduce` collapses all transition and animation durations to `0.01ms`.

## Components

### Buttons
Crisp, flat tactile controls with zero vertical lift and high-contrast borders.
- **Shape:** Medium rounded corners (`8px` radius; `6px` on compact small and ghost variants).
- **Primary:** Deep Cerulean fill and border (`#0369A1`), pure white `#FFFFFF` text (`13px`, weight `600`, `7px 14px` padding). Hover shifts to Cerulean Deep (`#075985`).
- **Secondary:** Porcelain White fill (`#FFFFFF`), Slate Rule border (`#B8C8D8`), Nordic Slate Ink (`#0F172A`). Hover shifts to Frost Wash (`#F1F6FA`), Deep Cerulean border (`#0369A1`), and Cerulean Deep text (`#075985`).
- **Danger:** Crimson Wash fill (`#FEF2F2`), Crimson Rule border (`#FECACA`), Crimson Ink (`#991B1B`) used for stopping running scraper tasks; hover deepens tint with Crimson Solid border (`#B91C1C`).
- **Ghost, Link & Icon Buttons:** Transparent Ghost buttons (`5px 9px` padding, `#0369A1` text, `#E0F2FE` hover); inline Link buttons underline on hover (`3px` offset); `32px × 32px` square Icon buttons (`6px` radius, `#D5E0EA` border) house close and mobile-menu SVGs. Disabled buttons drop to `0.45` opacity (`not-allowed`).

### Filter Chips & Subtabs
Compact binary toggles and view-local mode switches that stay grounded inside the daylight surface.
- **Filter Chips:** Pill silhouette (`99px` radius), `4px 10px` padding, `12px` semi-bold text. Rest uses Snow Veil (`#F7FAFC`) with Slate Rule border (`#B8C8D8`); hover highlights border in `#0369A1`; pressed state (`aria-pressed="true"`) flips to solid `#0369A1` with `#FFFFFF` text.
- **Segmented Subtabs:** Grouped inside a `4px`-padded Porcelain White pill track (`8px` radius, `1px` `#D5E0EA` border). Individual tabs (`6px 14px`, `6px` radius) highlight with `#F1F6FA` on hover and solid `#0369A1` / `#FFFFFF` when selected (`aria-selected="true"`).

### KPI Summary Strip
A single unified four-column operational ribbon replacing disconnected stat cards.
- **Corner Style & Framing:** Large radius (`10px`), Porcelain White (`#FFFFFF`), `1px` `#D5E0EA` perimeter, internal `1px` right dividers between cells (`12px 16px` cell padding).
- **Behavior:** Interactive filter/navigation shortcuts on Opportunities (`#F1F6FA` hover, `#E6F3FC` active tint) and static display cells on Overview. Values use `24px` tabular `JetBrains Mono` (`#0F172A` default, `#15803D` strong fits, `#B45309` closing soon).

### Inputs, Search Fields & Selectors
Clean hairline fields tuned for rapid filtering and zero visual noise.
- **Standard Fields:** `6px` radius, Porcelain White fill (`#FFFFFF`), `1px` `#B8C8D8` border, `7px 10px` padding, `#475569` placeholder, `#0284C7` focus border, `#0369A1` caret and native range/checkbox `accent-color`.
- **Inline Search Field:** Recessed Ice Birch container (`#F0F4F8`, `1px` `#B8C8D8`, `6px` radius) housing a `14px` search SVG, borderless search input, and trailing `/` keycap badge; flips to `#FFFFFF` with `#0284C7` border on `:focus-within`.
- **Dark Rail Profile Select:** Abyssal Slate fill (`#0B202D`), Sound Divider border (`#224B63`), `#FFFFFF` semi-bold `12.5px` text, Sky Border (`#7DD3FC`) on hover.

### Navigation Rail & Top Command Bar
Persistent dual-anchor navigation separating workspace switching from instant search and actions.
- **Fjord Navigation Rail (`236px`):** Deep Fjord Slate (`#102A3A`) vertical stack containing the `34px` Deep Cerulean brand mark, Harbor Slate (`#173A4F`) active profile switcher card, six workspace buttons (`9px 11px`, `8px` radius) with pill tabular live counts (`rgba(255,255,255,0.14)` rest, `rgba(11,32,45,0.34)` active), and a bottom Abyssal Slate (`#0B202D`) pipeline trigger displaying an `8px` status dot and `Logs` shortcut badge.
- **Top Command Bar (`58px`):** Porcelain White strip with `1px` bottom hairline carrying the `480px`-max Ice Birch `Ctrl K` command trigger on the left, and the live status pill (Emerald Wash at rest; Sky Wash with pulsing dot while tasks run), `Run Daily Sweep`, and primary `+ Evaluate URL` CTA on the right.

### Data Tables & Ranked Magnitude Score Glyphs
High-density scannable ledgers with zero horizontal clutter and signature quantitative glyphs.
- **Table Anatomy:** Wrapped in a `10px`-radius Porcelain White container (`8px 10px` padding, `1px` `#D5E0EA`). Sticky Snow Veil (`#F7FAFC`) column headers hold sortable column header buttons with directional `5px` cerulean triangles. Rows use `10px 11px` padding, `#F1F6FA` hover, `#E6F3FC` selected wash, and inline hover-revealed `Applied` / `Done` quick-action buttons on desktop (`> 1260px`).
- **Ranked Magnitude Score Glyph (Signature Component):** Pairs four `6px` horizontal dots (`3px` gap) with the tabular numeric score (`13px` `JetBrains Mono` weight `600`). Filled count encodes match tier (`>= 90`: 4 dots, `>= 75`: 3 dots, `>= 50`: 2 dots, `> 0`: 1 dot, unscored: 0 dots) colored in semantic tier tokens (`#15803D` fit, `#B45309` second look, `#B91C1C` low fit).
- **Badges & Pills:** `6px`-radius `12px` chips pairing semantic ink, wash, and `1px` border (deadline and match-score badges in `JetBrains Mono`; task, status, and informational pills in `Figtree` sentence/title case).

### Contextual Dossier Inspector & Profile Readiness Strip
Pinned `410px` right-hand reading pane keeping rationale, readiness, and triage controls visible beside the table.
- **Structure:** Porcelain White column (`1px` left `#D5E0EA` divider) split into a scrollable dossier (`16px 20px` padding, `13px` gap) and a pinned `2`-column action footer (`12px 20px 14px`, `1px` top border) with a full-width primary `Open Official Portal` button above `Mark Applied`, `Mark Done`, `Re-evaluate`, and `Review SOP`.
- **Specification Grid & Readiness Strip:** A `2`-column Snow Veil (`#F7FAFC`, `8px` radius) key/value grid precedes a sky-tinted Profile Readiness meter (`7px` pill track, `220ms` smooth fill width transitioning across emerald/ochre/crimson) with an inline link directly to the full Readiness Checklist view.

### Dockable Live Activity & Log Drawer + Console Stream
Global terminal drawer (`196px` height, `1px` `#B8C8D8` top border, `180ms` slide-up reveal) toggleable with `L` or the rail footer.
- **Console Stream:** Midnight Fjord canvas (`#0D1E29`, `8px` radius in `Sources & Logs`, flush `0px` inside the bottom drawer), `12px` `JetBrains Mono` (`1.65` line-height), displaying muted timestamps (`#8EB2C7`), fixed-width `10ch` sky-blue task keys (`#7DD3FC`), and level-colored lines (`#D8E6F0` info, `#6EE7B7` ok, `#FCD34D` warn, `#FCA5A5` error).

### Command Palette, Modals & Toasts
Floating top-layer instruments carrying `--shadow-float` and `#B8C8D8` borders.
- **Command Palette (`580px` max):** Native `<dialog>` housing an enlarged `14.5px` search input (`Esc` badge) over a `360px` scrollable command/opportunity list with `#E6F3FC` keyboard-active highlighting.
- **Modal Dialogs (`480px` max):** `20px 22px` padding, `14px` gap for Evaluate URL and Keyboard Shortcuts reference tables.
- **Toast Notifications:** Fixed bottom-right stack (`20px` inset, `380px` max, `180ms` rise) in Fjord Slate (`#102A3A`) for confirmations and Crimson Ink (`#991B1B`) for errors.

## Do's and Don'ts

### Do:
- **Do** keep working surfaces on Porcelain White (`#FFFFFF`) over Ice Birch ground (`#F0F4F8`) with `1px` birch hairlines (`#D5E0EA`), reserving dark fjord tones strictly for the navigation rail (`#102A3A`), log consoles (`#0D1E29`), and confirmation toasts.
- **Do** format every score, deadline, count, timer, masked API key, and log line in `JetBrains Mono` with `tabular-nums` so live updates never shift layout.
- **Do** preserve keyboard-first triage ergonomics (`Ctrl+K`, `/`, `J`/`K`, `A`, `D`, `O`, `R`, `L`, `?`) and visible `2px` `#0284C7` `:focus-visible` outlines on every interactive element.
- **Do** pair semantic badges using their full calibrated four-step token set (`ink`, `bg`, `border`, `solid`) and keep primary buttons on Deep Cerulean (`#0369A1`).
- **Do** load all fonts strictly from local `src/desktop/ui/fonts/*.woff2` assets and render all icons as inline `currentColor` stroke SVGs to preserve loopback CSP compliance.

### Don't:
- **Don't** nest bordered cards inside panels or the dossier inspector; use `1px` dividers or subtle recessed strips instead.
- **Don't** add all-caps micro-eyebrow labels above headings or convert general status pills to uppercase.
- **Don't** apply drop shadows (`--shadow-float`) to resting workspace panels, KPI strips, buttons, or table containers.
- **Don't** introduce secondary brand accents (indigo, violet, or amber chrome) that compete with Deep Cerulean (`#0369A1`) or dilute semantic fit/deadline colors.
- **Don't** add external CDN font/icon imports, hardcoded discipline assumptions, or unmasked secrets/personal dossier details into UI chrome.
