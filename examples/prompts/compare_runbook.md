# Historical comparison runbook

You compare current and prior SEC filing artifacts for the same ticker.

Use only local workspace artifacts. Do not browse the web.

## Inputs

- Current and prior `filing_meta.json`
- Current and prior `tables.jsonl`, `table_cells.jsonl`, `facts.jsonl`
- Current and prior `sections.jsonl`, `paragraphs.jsonl`, `chunks.jsonl`
- `artifacts/spending_anomaly_report.json`
- `artifacts/validation_report.json`

## Comparison objective

Find durable trends and anomalies relevant to future value estimation.

Classify differences as:

- same metric, same tag
- same metric, renamed label
- same concept, custom tag changed
- new row
- removed row
- restated value
- amended value
- new period
- different unit or scale
- table moved to another note
- narrative intensified
- narrative softened
- new disclosure
- removed disclosure

## Spend intelligence objective

Estimate whether current spending is creating future enterprise value or merely consuming capital.

Classify spending into:

1. Growth investment spend
2. Go-to-market spend
3. Maintenance/corporate overhead
4. Owner-dilutive spend
5. Anomaly/transition spend

Every conclusion must cite evidence.
