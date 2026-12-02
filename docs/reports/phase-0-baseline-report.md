# Baseline Telemetry & Performance Report

- **Generated (UTC):** `2026-12-02T07:54:45.829216+00:00`
- **Canonical DB Present:** `True`
- **Logged Telemetry Runs:** `2`

## Store Counts

- **Total Opportunities:** `967`
- **Active Opportunities:** `967`
- **Archived Opportunities:** `0`
- **Evaluations:** `3312`
- **Processed Hashes:** `9017`
- **Suppressed Hashes:** `4524`
- **Ingest Queue:** empty

## Measured I/O & Analytics Latencies

| Operation | Latency (ms) | Status / Output |
| --- | ---: | --- |
| SQLite read & migration check | 771.82 | ok=True |
| Temporary Excel projection | 2295.28 | ok=True, bytes=186903 |
| Temporary Parquet lake build | 711.76 | `opportunities`=967, `evaluations`=3312, `ingest_queue`=0, `sources`=0, `source_observations`=0, `processed_hashes`=9017, `suppressed_hashes`=4524 |
| DuckDB `mart_source_funnel` query | 667.42 | in-memory over Parquet |

## LLM Telemetry Summary

- **Logged Runs:** `2`
- **LLM Calls:** `0` (`ok=0`, `error=0`)
- **Tokens:** `prompt=0`, `completion=0`, `total=0`
- **Total LLM Latency (ms):** `0.00`

## Per-Source Yield

| source | total_items | qualified_items (>=70) | avg_score |
| --- | ---: | ---: | ---: |
| OpportunityGenie | 417 | 271 | 72.42 |
| Catch That Scholarship | 167 | 56 | 72.60 |
| GradSchoolShopper | 125 | 125 | 90.00 |
| ProFellow | 45 | 16 | 66.56 |
| World Scholarship Opportunities (WhatsApp) | 41 | 13 | 64.51 |
| MastersPortal | 39 | 32 | 68.85 |
| Bright Scholarship (WhatsApp) | 34 | 8 | 66.76 |
| Scholarships Corner | 26 | 13 | 74.62 |
| Fully Scholarships (WhatsApp) | 22 | 3 | 64.09 |
| Hussain Silat (Italy Universities) | 20 | 20 | 71.50 |
| Scholarships Corner (WhatsApp) | 20 | 7 | 74.00 |
| World Scholarship Opportunities | 5 | 2 | 64.00 |
| WeMakeScholars | 3 | 3 | 80.00 |
| Acadimia Italia (WhatsApp) | 2 | 0 | 60.00 |
| World Scholarship Opportunities(WhatsApp) | 1 | 1 | 100.00 |
