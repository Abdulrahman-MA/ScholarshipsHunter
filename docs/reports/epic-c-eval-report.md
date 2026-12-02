# Gold Set Evaluation Report (C1)

- **Total Items:** `300`
- **Routes:** `reject=3`, `accept=114`, `escalate=183`
- **Escalation Rate:** `61.00%`
- **Within Error Budget:** `True` (FNR `0.00%` <= budget `2.00%`)

## Tier Shares

- **Decision Reject (%):** `1.00%`
- **Fast Tier (%):** `38.00%`
- **Strong Tier / Escalate (%):** `61.00%`

## Accuracy, Calibration & Error Budget

| Metric | Value |
| --- | ---: |
| Green False Negatives | 0 / 117 |
| Qualified/Opportunity False Negatives | 1 / 143 |
| False Negative Rate (Green) | 0.0000 |
| `is_opportunity` Accuracy | 1.0000 |
| `field_fit` Accuracy | 0.9400 |
| `fully_funded` Accuracy | 0.7867 |
| Brier Score (`qualified_prob`) | 0.3148 |

## Latency & Cost Comparison

- **Latency (ms):** `mean=0.810`, `p50=0.748`, `p95=1.351`
- **Estimated 120B-Only Cost (USD):** `$0.166560`
- **Estimated Tiered Cost (USD):** `$0.107233`
- **Estimated Cost Reduction:** `35.62%`
