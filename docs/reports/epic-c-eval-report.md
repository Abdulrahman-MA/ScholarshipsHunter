# Gold Set Evaluation Report (C1)

- **Total Items:** `300`
- **Backends Used:** `local_calibrated=300`
- **Backend Mode:** Ran offline with `local_calibrated` (`heuristic-v1`) only; live Laya/Kev/Jev decision backends were not exercised.
- **Routes:** `reject=15`, `accept=3`, `escalate=282`
- **Escalation Rate:** `94.00%`
- **Within Error Budget:** `True` (FNR `0.00%` <= budget `2.00%`)

## Tier Shares

- **Decision Reject (%):** `5.00%`
- **Fast Tier (%):** `1.00%`
- **Strong Tier / Escalate (%):** `94.00%`

## Accuracy, Calibration & Error Budget

| Metric | Value |
| --- | ---: |
| Green False Negatives | 0 / 117 |
| Qualified/Opportunity False Negatives | 2 / 141 |
| False Negative Rate (Green) | 0.0000 |
| `is_opportunity` Accuracy | 0.9767 |
| `field_fit` Accuracy | 0.7767 |
| `fully_funded` Accuracy | 0.7967 |
| Brier Score (`qualified_prob`) | 0.2398 |

## Latency & Cost Comparison

- **Latency (ms):** `mean=0.495`, `p50=0.464`, `p95=0.801`
- **Estimated 120B-Only Cost (USD):** `$0.166560`
- **Estimated Tiered Cost (USD):** `$0.156715`
- **Estimated Cost Reduction:** `5.91%`
- **Cost Modeling Note:** Cost estimates use fixed per-item token modeling (`700` prompt / `180` completion tokens from `models.yaml`) with no live generative calls (no `extract_fn` was run).
