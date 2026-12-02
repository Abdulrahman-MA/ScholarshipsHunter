# Epic B Source Provenance & Consolidation Report

- **Measurement Timestamp (UTC):** `2026-12-02T06:00:45Z`
- **Canonical Store Snapshot:** `967` opportunities (`816` from direct-catalog scrapers), `8` configured seed links, `12` registered feeds (`7` aggregator portals + `5` upstream direct feeds)
- **Pruning Policy (`B2`):** A portal in `data/portal_sources.json` is disabled (`enabled: false`) only when `origin_type == "aggregator_portal"`, `total_items >= 5`, `overlap_rate >= 0.70`, and `unique_qualified_yield <= 0`.

## Executive Decision (`B1 -> B2`)

| Finding | Count | Decision |
| --- | ---: | --- |
| Direct-catalog scraper sources active in DB | 7 | Keep all direct sources (`opportunitygenie`, `catchthatscholarship`, `gradschoolshopper`, `profellow`, `mastersportal`, `hussainsilat`, `wemakescholars`). |
| Observed aggregator portals meeting keep criteria | 1 | Keep `scholarshipscorner` enabled (`26` items, `13` qualified >=70, `0.00%` overlap with direct scrapers). |
| Unobserved aggregator portals (`0` historical items in DB) | 6 | Keep `enabled: true` until portal runs record >=5 `source_observations`; auto-prune via `python -m src.sources prune --apply` once telemetry confirms redundancy. |
| Redundant aggregator portals disabled in baseline run | 0 | No portal met `total_items >= 5` + `overlap_rate >= 0.70` + `unique_qualified_yield <= 0`. |
| Upstream direct sources added (`B3`) | 5 | Added `inspirehep`, `cern_careers`, `ictp`, `daad`, `euraxess` in `data/portal_sources.json` & `src/sources/backfill.py`. |

## Aggregate Source Provenance Table (`B1`)

| Source Key | Name | Origin Type | Enabled | Total Items | Qualified (>=70) | Avg Score | Overlap Rate | Unique Qualified | Duplicate Of | Recommendation |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | --- | --- |
| `opportunitygenie` | OpportunityGenie | `direct_catalog` | yes | 417 | 271 | 72.42 | 0.48% | 269 | `catchthatscholarship` | `keep_direct` |
| `catchthatscholarship` | Catch That Scholarship | `direct_catalog` | yes | 167 | 56 | 72.60 | 0.60% | 55 | `opportunitygenie` | `keep_direct` |
| `gradschoolshopper` | GradSchoolShopper | `direct_catalog` | yes | 125 | 125 | 90.00 | 0.00% | 125 | - | `keep_direct` |
| `legacy_whatsapp_world_scholarship_opportunities` | World Scholarship Opportunities (WhatsApp) | `legacy_whatsapp` | no | 47 | 16 | 65.21 | 0.00% | 16 | - | `disabled` |
| `profellow` | ProFellow | `direct_catalog` | yes | 45 | 16 | 66.56 | 2.22% | 15 | `catchthatscholarship` | `keep_direct` |
| `mastersportal` | MastersPortal | `direct_catalog` | yes | 39 | 32 | 68.85 | 2.56% | 32 | `catchthatscholarship` | `keep_direct` |
| `legacy_whatsapp_bright_scholarship` | Bright Scholarship (WhatsApp) | `legacy_whatsapp` | no | 34 | 8 | 66.76 | 0.00% | 8 | - | `disabled` |
| `scholarshipscorner` | Scholarships Corner | `aggregator_portal` | yes | 26 | 13 | 74.62 | 0.00% | 13 | - | `keep_portal` |
| `legacy_whatsapp_fully_scholarships` | Fully Scholarships (WhatsApp) | `legacy_whatsapp` | no | 22 | 3 | 64.09 | 0.00% | 3 | - | `disabled` |
| `hussainsilat` | Hussain Silat (Italy Universities) | `direct_catalog` | yes | 20 | 20 | 71.50 | 0.00% | 20 | - | `keep_direct` |
| `legacy_whatsapp_scholarships_corner` | Scholarships Corner (WhatsApp) | `legacy_whatsapp` | no | 20 | 7 | 74.00 | 0.00% | 7 | - | `disabled` |
| `wemakescholars` | WeMakeScholars | `direct_catalog` | yes | 3 | 3 | 80.00 | 0.00% | 3 | - | `keep_direct` |
| `legacy_whatsapp_acadimia_italia` | Acadimia Italia (WhatsApp) | `legacy_whatsapp` | no | 2 | 0 | 60.00 | 0.00% | 0 | - | `disabled` |
| `brightscholarship` | Bright Scholarship | `aggregator_portal` | yes | 0 | 0 | - | 0.00% | 0 | - | `unobserved` |
| `fullyscholarships` | Fully Scholarships | `aggregator_portal` | yes | 0 | 0 | - | 0.00% | 0 | - | `unobserved` |
| `globalgleaning` | Global Gleaning | `aggregator_portal` | yes | 0 | 0 | - | 0.00% | 0 | - | `unobserved` |
| `opportunitiescorners` | Opportunities Corners | `aggregator_portal` | yes | 0 | 0 | - | 0.00% | 0 | - | `unobserved` |
| `premium_essay_writers` | Premium Essay Writers | `aggregator_portal` | yes | 0 | 0 | - | 0.00% | 0 | - | `unobserved` |
| `euromag` | EuroMag Opportunities | `aggregator_portal` | yes | 0 | 0 | - | 0.00% | 0 | - | `unobserved` |

## Upstream Direct Feed Backfill Registry (`B3`)

| Source Key | Name | Origin Type | Adapter Mode | Base URL |
| --- | --- | --- | --- | --- |
| `inspirehep` | INSPIRE-HEP Jobs | `direct_funding_agency` | `inspirehep_json` | `https://inspirehep.net` |
| `cern_careers` | CERN Careers | `direct_funding_agency` | `smartrecruiters_json` | `https://careers.cern` |
| `ictp` | ICTP Education & Opportunities | `direct_university` | `direct_html_index` | `https://www.ictp.it` |
| `daad` | DAAD Scholarship Database | `direct_funding_agency` | `direct_html_index` | `https://www2.daad.de` |
| `euraxess` | EURAXESS Physics & Research Jobs | `direct_funding_agency` | `direct_html_index` | `https://euraxess.ec.europa.eu` |

## Re-Evaluation Workflow

Once portals accumulate live `source_observations` in `data/processed_history.db`, regenerate metrics and enforce policy with:

```bash
python -m src.sources provenance --output data/reports/source_provenance.md
python -m src.sources prune --apply
python -m src.sources backfill --enqueue
```
