# SEC Codex Report Agent

A local, deterministic SEC 10-K/10-Q ingestion and analysis pipeline with an interactive Streamlit dashboard and optional Claude-powered filing review.

> **Core principle:** Deterministic code fetches, parses, normalizes, and validates filings. Claude acts as the analyst over a frozen local workspace.

## Installation

```bash
conda activate exp
pip install -e ".[dev,viz,review]"
```

Set a SEC user-agent (required by SEC fair-access policy):

```bash
export SEC_AGENT_USER_AGENT="YourName your.email@example.com"
```

## Full pipeline — one ticker end to end

```bash
TICKER=NVTS
WS=workspace

# 1. Fetch recent filings (HTML + XBRL)
sec-agent --workspace $WS fetch $TICKER --forms 10-Q,10-K,10-Q/A,10-K/A --limit 8 --historical

# 2. Normalize: extract sections, tables, cells, facts
sec-agent --workspace $WS normalize $TICKER

# 3. Validate table extraction quality
sec-agent --workspace $WS validate $TICKER

# 4. Spending anomaly report (per-filing ratios + flags)
sec-agent --workspace $WS spend $TICKER

# 5. Fetch EDGAR companyfacts time-series (all XBRL concepts, all periods)
sec-agent --workspace $WS companyfacts $TICKER

# 6. Cross-filing diff (trend + QoQ/YoY classification)
sec-agent --workspace $WS compare $TICKER

# 7. Launch interactive dashboard
sec-agent --workspace $WS viz $TICKER
```

Or run steps 1–4 in one shot:

```bash
sec-agent --workspace $WS pipeline $TICKER \
  --forms 10-Q,10-K,10-Q/A,10-K/A --limit 8 --historical \
  --companyfacts   # also runs companyfacts + compare
```

## Individual commands

### `fetch` — download filings

```bash
sec-agent --workspace workspace fetch NVTS \
  --forms 10-Q,10-K,10-Q/A,10-K/A \
  --limit 6 \
  --historical    # paginate older submissions
```

### `normalize` — extract sections, tables, facts

```bash
sec-agent --workspace workspace normalize NVTS
```

Produces per-filing `sections.md`, `table_cells.jsonl`, `facts.jsonl`, etc.

### `validate` — check table extraction quality

```bash
sec-agent --workspace workspace validate NVTS
```

### `spend` — spending anomaly report

```bash
sec-agent --workspace workspace spend NVTS
```

Outputs `artifacts/spending_anomaly_report.json` with per-filing R&D intensity,
SG&A intensity, SBC intensity, gross margin, cash runway, flags, and cross-filing
ratio trends (QoQ/YoY deltas).

### `companyfacts` — fetch EDGAR concept time-series

```bash
sec-agent --workspace workspace companyfacts NVTS
```

Downloads all XBRL concepts for the ticker from the EDGAR companyfacts API
(~393 concepts for a typical company). Required before `compare`.

### `frames` — peer universe for one concept × one period

```bash
# Fetch revenue for every public filer in CY2024
sec-agent --workspace workspace frames NVTS --tag Revenues --unit USD --period CY2024
sec-agent --workspace workspace frames NVTS --tag ResearchAndDevelopmentExpense --unit USD --period CY2024
```

Saves `artifacts/frames_<tag>_<unit>_<period>.json`. Loaded by the **Peer Comparison** dashboard tab.

Period formats: `CY2024` (annual), `CY2024Q1` (quarterly), `CY2024Q1I` (instant/balance-sheet).

### `compare` — cross-filing diff

```bash
sec-agent --workspace workspace compare NVTS
```

Writes `artifacts/cross_filing_facts.jsonl` (per-concept QoQ/YoY trend) and
`artifacts/cross_filing_cells.jsonl`. Requires `companyfacts` to have been run for
best coverage; falls back to iXBRL-extracted facts otherwise.

### `viz` — interactive Streamlit dashboard

```bash
sec-agent --workspace workspace viz NVTS
```

Opens a 6-tab dashboard:

| Tab | Contents |
|-----|----------|
| **Overview** | Key metrics, spend flags, latest filing summary |
| **Revenue & Growth** | Quarterly/annual revenue time-series, QoQ/YoY trend |
| **Opex Intensity** | R&D, SG&A, SBC intensity % over time; gross margin; cash runway; ratio trend deltas |
| **Concept Explorer** | Free-form search across any of the ~393 XBRL concepts |
| **Narrative** | Full MD&A and risk-factor sections, selectable by filing |
| **Peer Comparison** | Rank the ticker vs the entire EDGAR filer universe (requires `frames` data) |

### `codex-review` — AI filing review

```bash
# Via Anthropic SDK (recommended — no external binary required)
sec-agent --workspace workspace codex-review NVTS \
  --sdk \
  --prompt examples/prompts/review_runbook.md \
  --schema schemas/filing_review.schema.json \
  --model claude-sonnet-4-6

# Dry-run (print command without executing)
sec-agent --workspace workspace codex-review NVTS --dry-run --sdk
```

Writes `artifacts/claude_review.json`.

## Workspace layout

```text
workspace/NVTS/
  source/
    ticker.json                         # CIK + ticker
    submissions.json                    # SEC filing index
    companyfacts_timeseries.jsonl       # EDGAR XBRL concept time-series (after companyfacts)
    filings/
      2026-05-05_10-Q_0001628280-26-030524/
        manifest.json
        primary.html
        complete-submission.txt
        xbrl-instance.xml
  normalized/
    2026-05-05_10-Q_0001628280-26-030524/
      filing_meta.json
      sections.md
      sections.jsonl
      paragraphs.jsonl
      chunks.jsonl
      tables.jsonl
      table_cells.jsonl
      facts.jsonl
      table_reconciliation.json
  artifacts/
    spending_anomaly_report.json        # per-filing ratios, flags, ratio_trends
    cross_filing_facts.jsonl            # per-concept QoQ/YoY time-series
    cross_filing_cells.jsonl            # per-row-label cell time-series
    cross_filing_summary.json
    frames_Revenues_USD_CY2024.json     # peer universe data (after frames)
    claude_review.json                  # AI review output (after codex-review)
    validation_report.json
```

## Development

```bash
conda activate exp
conda run -n exp python -m pytest -q         # 123 tests
conda run -n exp python -m pytest tests/test_spend.py tests/test_viz.py -v
ruff check .
python -m compileall sec_agent
```

## Design notes

### Why local-first?

Filing analysis needs repeatability. The pipeline freezes a local evidence package — Codex or Claude reviews the same content every time. This makes evidence references, audits, and historical comparisons reliable.

### Why table extraction is first-class

Filings contain several distinct table types: XBRL-backed financial statements, footnote schedules, and MD&A operating-metric tables. The pipeline emits both `facts.jsonl` (XBRL-aligned) and `table_cells.jsonl` (HTML-extracted). The AI reviewer cites `fact_id` or `cell_id` for every numeric claim.

### Spending anomaly objective

The spending layer distinguishes:

- **Growth investment**: R&D, product development
- **Go-to-market**: sales, marketing
- **Maintenance overhead**: G&A, legal, accounting
- **Owner-dilutive**: stock-based compensation, equity-linked items
- **Anomaly / transition**: restructuring, impairment, fair-value changes

For AI-adjacent stocks the goal is not merely to find high spending, but to infer whether spending is likely to create future revenue capacity, margin durability, or strategic option value.

### Safety boundary

This is an analysis system, not financial advice. Parsers are intentionally conservative: tables that cannot be confidently normalized are preserved with `confidence < 0.8` and flagged for review rather than silently coerced.
