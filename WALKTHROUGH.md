# SEC Codex Report Agent — Walkthrough & Improvement Analysis

> Generated: 2026-05-18

---

## 1. Architecture Overview

The repo implements a **deterministic local pipeline** that freezes SEC filings into a structured workspace, then hands that workspace to a headless Codex agent for analysis. The core philosophy:

> Deterministic code fetches, parses, normalizes, validates, and evidence-links filings. Codex acts as the analyst over a frozen local workspace.

This separation is a strong design choice: the LLM never touches the live SEC API, never hallucinates download paths, and every claim it makes can be audited back to a stable local file.

### Pipeline Stages

```
ticker symbol
    │
    ▼
[1] sec_client.py + filings.py  ──▶  workspace/{TICKER}/source/
    • ticker → CIK via company_tickers.json
    • submissions.json from data.sec.gov
    • primary.html (iXBRL/HTML filing)
    • xbrl-instance.xml (extracted XBRL)
    • manifest.json (per-filing provenance)
    │
    ▼
[2] normalizer.py  ──────────────▶  workspace/{TICKER}/normalized/
    • extract_paragraphs()    → paragraphs.jsonl
    • extract_sections()      → sections.jsonl
    • chunk_sections()        → chunks.jsonl
    • extract_tables()        → tables.jsonl, table_cells.jsonl, table_markdown/
    • extract_facts_from_package() → facts.jsonl
    • sections.md (human-readable)
    │
    ▼
[3] validation.py  ─────────────▶  normalized/**/table_reconciliation.json
    • validate_statement_of_operations() — arithmetic cross-check
    • validate_zero_rows() — completeness check
    │
    ▼
[4] spend.py  ──────────────────▶  artifacts/spending_anomaly_report.json
    • compute_spending_features() — extracts metrics via pattern matching
    • Derives: gross_margin_pct, rd_intensity_pct, sga_intensity_pct, sbc_intensity_pct, rough_cash_runway_periods
    • Raises flags: R&D extreme, SGA high, SBC material, restructuring present, fair-value volatility
    │
    ▼
[5] codex_runner.py  ────────────▶  artifacts/codex_review.json
    • Assembles codex exec command with --cd workspace, --sandbox, --output-schema
    • Passes review_runbook.md or compare_runbook.md as prompt
    • Captures stdout as codex_stdout.jsonl, stderr as codex_stderr.log
```

---

## 2. Module-by-Module Walkthrough

### 2.1 `sec_client.py` — HTTP Client

- `SECClient`: thin `requests.Session` wrapper with fair-access user-agent, simple token-bucket rate limiting (default 8 req/s), and SHA-256 provenance tracking for every download.
- Downloads are saved as raw bytes with content hash — enabling re-run idempotence checks.
- **No retry logic** — a transient 503 from EDGAR will hard-fail the whole fetch stage.

### 2.2 `filings.py` — Discovery & Download

- `ticker_to_cik()`: resolves ticker from SEC's flat `company_tickers.json`. Caches the file locally.
- `extract_recent_filings()`: iterates the `submissions.json` recent filings array, filtering by form type and limit.
- `candidate_xbrl_filenames()`: heuristic probing for the extracted XBRL instance (e.g., `nvts-20260331_htm.xml`). Falls back gracefully if not found.
- `download_filing_package()`: downloads primary.html, index, complete-submission.txt, and XBRL instance, writing a `manifest.json` with provenance metadata.
- **Gap**: Only pulls from `filings.recent`. Older filings require paginating `filings.files[]` in the submissions JSON.

### 2.3 `normalizer.py` — HTML to Structured Data

Four main extractions:

**Paragraphs** (`extract_paragraphs`): BeautifulSoup iterates `<p>`, `<div>`, `<span>`; deduplicates by SHA-256; skips container elements with children or short text (<30 chars). Paragraph IDs are sequential (`P000001`).

**Sections** (`extract_sections`): Matches `ITEM_RE` regex against first 250 chars of each paragraph. Concatenates paragraphs into sections. Falls back to a "preamble" section if no Item headers found.

**Chunks** (`chunk_sections`): Sliding window with 4500-char target and 500-char overlap. Chunk IDs encode `{section_id}_CHUNK_{n}`.

**Tables** — delegated to `table_extractor.py`.

**Facts** — delegated to `ixbrl.py`.

### 2.4 `table_extractor.py` — Table Reconstruction

This is the most complex module:

- `reconstruct_table_grid()`: Handles `rowspan`/`colspan` correctly using a `spans` dict tracking carry-forward cells.
- `parse_number()`: Detects negatives (parenthetical accounting notation), strips currency symbols, removes footnote markers, handles percentages.
- `infer_scale()`: Regex against surrounding text for "in thousands"/"in millions".
- `classify_table()`: Keyword heuristic → one of three types: `xbrl_backed_financial_statement`, `footnote_schedule`, `narrative_or_other_table`.
- `table_to_markdown()`: Produces pipe-delimited markdown per table for agent consumption.
- Assigns `confidence = 0.85` for named/typed tables, `0.7` for unclassified.
- Each data cell gets a stable `cell_id` (`TABLE_0001_R003_C002`) usable as evidence pointer.

### 2.5 `ixbrl.py` — Fact Extraction

Two sources, merged by fact_id:

1. **XBRL instance XML** (`extract_xbrl_instance_facts`): Parses `_htm.xml` using `xml.etree.ElementTree`. Extracts contexts (period, dimensions), units, and all fact elements. Resolves period dates and dimensional axes per fact.

2. **Inline iXBRL HTML** (`extract_inline_ixbrl_facts`): BeautifulSoup finds `ix:nonFraction` / `ix:nonNumeric` tags, extracts scale/sign/contextref attributes and applies `parse_ixbrl_number()`.

Merge strategy: XML facts take precedence (they carry richer context); inline-only facts are appended if their `fact_id` is not already present.

### 2.6 `validation.py` — Table Arithmetic Checks

- `validate_statement_of_operations()`: For each column group in a statement table, tries to re-derive gross profit, total opex, and operating income/loss from component cells. Reports `pass`/`fail`/`derived_ok`.
- `validate_zero_rows()`: Flags explicitly-zero cells (retained for completeness tracking).
- Persists results to `table_reconciliation.json` which the Codex review prompt is instructed to respect.

### 2.7 `spend.py` — Spending Feature Extraction

- Pattern-matches `table_cells.jsonl` with regex against `row_path` strings for 12 canonical metrics.
- Derives ratio features: gross_margin_pct, rd_intensity_pct, sga_intensity_pct, sbc_intensity_pct.
- Derives rough_cash_runway_periods from cash / |operating burn + capex|.
- `compare_metric_series()`: Takes a list of `(period, value)` tuples, sorts by period, returns pct_change. Currently unused by the pipeline — it's a stub for cross-filing comparison.
- Writes `spending_anomaly_report.json` to artifacts.

### 2.8 `codex_runner.py` — Headless Codex Orchestration

- Assembles `codex exec --cd {workspace} --sandbox workspace-write --ask-for-approval never --output-schema {schema} {prompt}` as a subprocess.
- Captures stdout/stderr to artifact files for auditability.
- Supports `--dry-run` mode to emit the command without executing.
- The workspace directory is the `--cd` target, so Codex can read all normalized files via relative paths.

### 2.9 Prompts & Schemas

**`review_runbook.md`**: Instructs Codex to:
- Only use local workspace files (no web browsing)
- Cite `fact_id` or `cell_id` for every numeric claim
- Cite `paragraph_id` / `chunk_id` for narrative claims
- Respect `table_reconciliation.json` validation results
- Review 12 focus areas (business model, revenue, margins, cash, R&D, SG&A, SBC, risk factors, etc.)

**`compare_runbook.md`**: Cross-filing comparison with a 13-category change taxonomy and 5-category spend classification.

**JSON schemas**: Three schemas constrain Codex output — `filing_review.schema.json`, `spending_anomaly.schema.json`, `table_reconciliation.schema.json`.

---

## 3. What the Pipeline Does Well

1. **Reproducibility**: Frozen workspace + SHA-256 provenance means every run is auditable.
2. **Evidence linking**: `fact_id`, `cell_id`, `paragraph_id`, `chunk_id` create a four-level citation graph that Codex can reference.
3. **Conservative table parsing**: `confidence < 0.8` tables are flagged for review rather than silently coerced.
4. **Dual iXBRL sources**: XML instance (richer context) + inline HTML (visual fidelity) merged correctly.
5. **Spend taxonomy**: The 5-category spend classification (growth investment / GTM / overhead / dilutive / anomaly) is analytically meaningful, especially for pre-revenue AI stocks.
6. **Schema-constrained output**: Codex is forced into structured JSON with required evidence refs, not free-form prose.

---

## 4. Gaps, Weaknesses & Improvement Opportunities

### 4.1 Artifact Extraction — Known Gaps

#### 4.1.1 No Cross-Filing Comparison Engine
`compare_metric_series()` in `spend.py` exists but is **never called** by the pipeline. The `compare_runbook.md` prompt instructs Codex to do cross-filing comparison, but Codex must do the diff itself by reading multiple `normalized/` subdirectories. There is no pre-computed diff artifact that Codex can verify arithmetic against.

**What's missing**: A deterministic comparison layer that:
- Aligns metrics across filings by XBRL concept name (not just regex on row labels)
- Detects label renames, unit changes, restatements
- Produces a `cross_filing_diff.jsonl` with typed change records matching the 13-category taxonomy in compare_runbook.md

#### 4.1.2 Taxonomy is Hard-Coded and Narrow
The spend extraction (`spend.py`) uses ~12 hardcoded regex patterns for metric selection. This covers income statement basics but misses:

- Balance sheet items (goodwill, intangibles, deferred revenue, PPE)
- Cash flow statement items (working capital changes, debt draws/repayments)
- Operating metrics tables (units shipped, ASP, bookings, backlog, headcount)
- Footnote disclosures (segment revenue, geographic breakdown, lease obligations, debt covenants, related-party transactions)
- Non-standard line items (e.g., "Product development" vs "R&D", "Field application engineering" embedded in SG&A)

#### 4.1.3 Section Detection is Fragile
`ITEM_RE` only matches `Item 1`, `Item 1A`, etc. through `Item 16`. This covers 10-K/10-Q standard Items, but:
- Many filings use custom subsection numbering within Items
- Some filers number items differently in amendments (10-K/A may only include select items)
- The preamble catch-all section can swallow significant cover-page disclosures
- No detection of exhibit indexes, signature pages, or Part II vs Part I boundaries

#### 4.1.4 Table Classification is Too Coarse
Three table types (`xbrl_backed_financial_statement`, `footnote_schedule`, `narrative_or_other_table`) cannot distinguish:
- Segment tables (crucial for multi-segment companies)
- Geographic revenue tables
- Contractual obligation / off-balance-sheet tables
- EPS computation tables
- Share-based compensation vesting schedules
- Capital allocation summary tables

#### 4.1.5 No MD&A Quantitative Extraction
MD&A sections contain management's own period-over-period comparisons with inline percentages and dollar changes. These are currently ingested as plain paragraphs. There's no extraction of the embedded numbers, making it hard for Codex to cross-check MD&A narrative against financial statements.

#### 4.1.6 Risk Factor Change Detection Missing
The pipeline extracts risk factors as paragraphs, but there is no:
- Risk factor deduplication across filings (to detect new/removed/modified risks)
- Semantic similarity comparison (a risk renamed but substantively unchanged should be identified as stable)
- Materiality scoring for risk factor length/emphasis changes

#### 4.1.7 No Exhibit or Supplemental Data Extraction
SEC filings include exhibits (EX-31.1 certifications, EX-32, material contracts, press releases as EX-99.1). These contain audit committee chair certifications, material contract terms, and guidance data that is currently invisible to the pipeline.

### 4.2 Analysis Quality Gaps

#### 4.2.1 Spend Pattern Matching is Noisy
`pick_metric()` returns the first regex-matching cell sorted by unit/label length. For companies with non-standard line item names, this will pick wrong cells silently. No confidence score is attached to individual metric picks.

#### 4.2.2 Scale Inference can Silently Misfire
`infer_scale()` looks for "in thousands"/"in millions" in nearby text. If the scale note appears in a table header two rows above (common in multi-page tables), it may be outside the "nearby" scan window.

#### 4.2.3 No Period Alignment
A cell from Q1 2025 and a cell from Q1 2026 have no alignment enforced. The `col_path` strings are raw text from table headers (e.g., "Three Months Ended March 31, 2025") — no normalization to ISO dates. This makes YoY and QoQ computation brittle.

#### 4.2.4 XBRL Concept Namespace Stripping
`extract_xbrl_instance_facts()` strips the XML namespace from concept names (`us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax` → `RevenueFromContractWithCustomerExcludingAssessedTax`). This loses the taxonomy namespace, making it impossible to distinguish `us-gaap` from `ifrs-full` or company-specific extension concepts.

#### 4.2.5 Single-Period Spend Features Only
`compute_spending_features()` picks one cell per metric (first match). It does not extract the period comparison columns that appear in every income statement (current period vs. prior period). The result is a single-snapshot report, not a trend.

#### 4.2.6 No Peer Benchmarking
All analysis is single-company. There's no mechanism to compare NVTS metrics against sector peers, even using locally cached filings for other tickers.

### 4.3 Infrastructure Gaps

#### 4.3.1 No Retry / Rate-Limit Recovery
`SECClient._wait()` is a simple token bucket. EDGAR responds with 429 or 503 for burst traffic. There's no exponential backoff or jitter.

#### 4.3.2 Older Filings Not Accessible
`filings.extract_recent_filings()` only reads `submissions.recent`. For tickers with many filings, older ones live in `submissions.files[]` (paginated). Fetching 5+ years of filings (needed for longitudinal analysis) requires pagination that doesn't exist.

#### 4.3.3 Config Not Wired
`configs/default.yaml` defines thresholds that are hardcoded in `spend.py` (e.g., `high_rd_intensity_pct: 100`). The config is never loaded by the pipeline.

#### 4.3.4 No Incremental Refresh
Every run of `fetch` re-downloads everything. There's no "skip if manifest.json already exists" logic. For a 6-filing run, this means 6 × ~4 HTTP requests every time.

#### 4.3.5 Codex CLI Flags Unverified
`codex_runner.py` assembles a command with `--output-schema` and `--json` flags. These flags must exist on the installed `codex exec` CLI or the Codex stage will silently fail (the dry-run mode will emit the command but not catch the error). **Verify** `codex exec --help` exposes both `--output-schema` and `--json` on the version actually installed — the current code has no validation of this and the failure mode (exit code != 0) discards the artifact path without a clear error message.

---

## 5. Research-Grounded Improvement Directions

### 5.1 Artifact Extraction Without Predefined Taxonomy

The core challenge: financial filings contain hundreds of distinct metric types, but companies use non-standard labels. Three research directions address this:

#### 5.1.1 XBRL Taxonomy as Ground Truth (Structured Path)
The US-GAAP XBRL taxonomy (available from FASB) defines ~18,000 concepts in a hierarchy. Every iXBRL filing maps its line items to these concepts. The pipeline already extracts concept names from `_htm.xml` — the missing step is:
1. Load the US-GAAP taxonomy hierarchy
2. Map each extracted fact to its taxonomy concept
3. Infer roll-up relationships (e.g., `OperatingExpenses` = sum of children via calculation linkbase)
4. Detect extension concepts (company-specific, with namespace != `us-gaap`)

**EDGAR XBRL APIs** — three complementary endpoints, all free:
- **companyfacts** (`data.sec.gov/api/xbrl/companyfacts/CIK{n}.json`): All reported facts for one company, across all filings, pre-mapped to US-GAAP concepts with period and unit.
- **companyconcept** (`data.sec.gov/api/xbrl/companyconcept/CIK{n}/us-gaap/{Tag}.json`): Single concept time-series for one company.
- **frames** (`data.sec.gov/api/xbrl/frames/us-gaap/{Tag}/{unit}/{period}.json`): One concept's value **across all companies** for a single period — peer benchmarking for free. Neither companyfacts nor frames is currently used by this pipeline.

**EDGAR Financial Statement Data Sets (FSDS)** — the SEC publishes quarterly bulk ZIP files (`data.sec.gov/structured-data/financial-statements/`) containing pre-parsed `num.tsv`, `sub.tsv`, `tag.tsv`, and `pre.tsv` files for all XBRL-tagged filings. This is the highest-leverage unmentioned resource for "comprehensive artifacts with predefined taxonomy": it delivers all reported facts for all companies in a single download, no filing-by-filing scraping required.

**Arelle** (`arelle.org`) is the canonical open-source XBRL processor. The pipeline's `ixbrl.py` is a hand-rolled minimal parser via `ElementTree` that misses calculation linkbase validation (do reported roll-ups sum correctly?), definition linkbase (dimensional relationships), and label linkbase (human-readable labels per locale). Arelle can be embedded as a library and would replace `ixbrl.py` with a standards-compliant implementation.

#### 5.1.2 Genuinely No-Taxonomy Extraction (Unstructured Path)

The truly "no predefined taxonomy" problem applies to tables the current pipeline classifies as `narrative_or_other_table`: operating metric dashboards, customer cohort tables, technology roadmap timelines, headcount tables, and guidance ranges. These have no XBRL tags.

Three research-backed approaches:

**Schema induction across filings**: Cluster column headers and row labels from all tables in a corpus using embedding similarity. Emergent clusters reveal company-specific "shadow taxonomy" concepts (e.g., "AI revenue" as a recurring operating metric across semicon filings). This requires no predefined schema — the taxonomy is discovered.

**Tabular pre-trained models**: TAPAS (Herzig et al., Google 2020, ACL 2020) and TaBERT (Yin et al., Facebook 2020, ACL 2020) are transformer models that jointly encode table structure and natural language. They can answer questions like "what was guidance for Q3?" directly over raw table HTML without any schema. Both have open-source implementations.

**Zero-shot LLM structured extraction**: Pass the table markdown + surrounding paragraph to a fast model (Claude Haiku) with a structured output instruction:
```
Extract all metrics from this table. For each: concept_name, period, value, unit, confidence (0-1).
Return JSON array.
```
This produces ad-hoc schema per table. Store as `inferred_table_facts.jsonl`. Quality is higher than regex, cost is ~$0.001/table at Haiku pricing.

Key references:
- **FinTabNet dataset** (Zheng et al., WACV 2021): 112k annotated financial tables from S&P 500 filings with cell-level structure labels — useful for training/eval of table structure models.
- **EDGAR-CORPUS** (Loukas et al., 2021): 6.5M SEC filings as a pre-training corpus for domain-adapted language models.
- **FinanceBench** (Islam et al., 2023): Benchmark for LLM financial document QA showing evidence retrieval (not generation) is the primary bottleneck — supports the pipeline's "freeze then analyze" design.
- **Loughran-McDonald Sentiment Dictionary** (Loughran & McDonald, J Finance 2011): Standard negative/positive/uncertain/litigious/strong-modal word lists for 10-K tone analysis. Freely available.

#### 5.1.3 Hybrid: XBRL Backbone + LLM Gap-Fill
The strongest approach: use XBRL facts (from `_htm.xml` or the companyfacts API) as high-confidence anchors for financial statement items, then use zero-shot LLM extraction for non-XBRL tables (operating metrics, guidance, segment detail). The backbone gives you 80% of the analytically critical numbers with verified taxonomy; the LLM layer recovers the differentiated operating metrics that analysts actually use for alpha.

### 5.2 Cross-Filing Comparison and Artifact Diffing

#### 5.2.1 XBRL Concept Alignment
Because XBRL concept names are standardized, YoY comparison is straightforward for tagged facts:
- Group `facts.jsonl` by `concept` + `dimensions`
- Align by `period.instant` or `period.startDate/endDate`
- Compute delta, flag sign changes, unit changes

The hard cases are extension concepts (company-defined tags) that change names between filings. Research approach: fuzzy match on label text + parent concept in hierarchy.

#### 5.2.2 Text Diff for Narrative Sections
Risk factor and MD&A changes are analytically important:
- **Cosine similarity** on TF-IDF or embedding vectors detects paraphrased risk factors.
- **BERTScore** (Zhang et al., 2020) provides semantic similarity robust to paraphrase.
- **Sentence-level diff** using the Myers diff algorithm (used by `diff-match-patch`) gives inline change tracking.

Research: **10-K Risk Factor Analysis** (Bao & Datta, 2014, Management Science): textual similarity of risk factors predicts future stock return volatility. This suggests risk factor delta has alpha signal.

#### 5.2.3 Restatement Detection
A restated value is when a prior-period number changes between filings (the Q2 filing shows Q1 actuals that differ from the original Q1 filing). Detecting this requires:
- Storing all extracted facts keyed by `(concept, period, dimensions)`
- On each new filing, comparing prior-period facts against stored values
- Flagging discrepancies above a materiality threshold

This is the same logic as SEC's own EDGAR restatement database (but done locally).

### 5.3 Known Research on SEC Filing Analysis

Citations marked ✓ are well-established; citations marked ~ should be independently verified before citing externally.

| Area | Reference | Takeaway |
|------|-----------|----------|
| XBRL extraction quality | SEC OEA XBRL Quality Studies (~2014–2018) ✓ | Extension misuse and calculation linkbase errors common; do not trust XBRL alone |
| Table structure | **FinTabNet** (Zheng et al., WACV 2021) ✓ | 112k financial tables with cell-level labels |
| Tabular models | **TAPAS** (Herzig et al., ACL 2020) ✓ | Transformer for table QA without schema |
| Tabular models | **TaBERT** (Yin et al., ACL 2020) ✓ | Joint text+table pre-training |
| Document QA | **FinanceBench** (Islam et al., 2023) ~ | LLMs fail on cross-table retrieval; retrieval is the bottleneck |
| Risk factor NLP | Textual risk disclosure and returns literature (~2010s) ~ | Risk factor text correlated with future volatility; Bao & Datta cited widely |
| 10-K tone analysis | **Loughran & McDonald** (J Finance 2011) ✓ | Standard word lists; negative word frequency predicts risk |
| Earnings quality | Accruals-based quality literature (Dechow et al.) ✓ | Accrual decomposition from balance sheet changes |
| Pre-training corpus | **EDGAR-CORPUS** (Loukas et al., 2021) ✓ | 6.5M filings; useful for domain-adapted models |
| Bulk structured data | **EDGAR FSDS quarterly ZIPs** ✓ | Free all-company XBRL facts; no per-filing scraping needed |
| Single-company API | **EDGAR companyfacts** API ✓ | Full concept time-series per company |
| Cross-company API | **EDGAR frames** API ✓ | One concept × all companies × one period |
| Full-text search | **EDGAR EFTS** (launched 2023) ✓ | Full-text keyword search across all EDGAR filings |
| XBRL processor | **Arelle** open-source library ✓ | Standards-compliant; validates calculation/definition/label linkbases |

---

## 6. Prioritized Improvement Roadmap

### Priority 1 — High Impact, Moderate Effort

**1A. Wire the EDGAR companyfacts API as a secondary fact source**
`data.sec.gov/api/xbrl/companyfacts/CIK{n}.json` returns all reported facts for a company with concept, period, unit, and accession — already aligned to US-GAAP taxonomy. Adding this as a fact source would:
- Give taxonomy-aware concept names (not regex-matched row labels)
- Enable multi-period time-series without reparsing older filings
- Provide pre-aligned YoY values for free

**1B. Pre-compute cross-filing diffs**
Add a `compare.py` module that:
- Loads `facts.jsonl` for all normalized filings
- Groups by `(concept, dimensions)`, aligns by period
- Produces `cross_filing_facts.jsonl` with delta records
- Produces `narrative_diffs.jsonl` with section-level change records

This gives Codex deterministic diff artifacts to cite rather than re-deriving them.

**1C. Period normalization for table cells**
Parse `col_path` strings like "Three Months Ended March 31, 2025" into ISO date ranges. Store `period_start` / `period_end` on each `table_cell`. This makes `compare_metric_series()` actually work reliably.

### Priority 2 — Medium Impact, Lower Effort

**2A. Add exponential backoff to SECClient**
Wrap `_wait()` + `get()` with 3-retry exponential backoff (0.5s, 2s, 8s) and jitter. One EDGAR 429 currently kills the whole fetch.

**2B. Incremental fetch**
In `download_filing_package()`, check if `manifest.json` already exists and all files are present (verify SHA-256). Skip re-download if so.

**2C. Paginate submissions.files for historical filings**
Add a `--historical` flag that also reads `submissions.files[]` entries to access older filings beyond the `recent` window.

**2D. Preserve XBRL namespace**
In `extract_xbrl_instance_facts()`, store the full prefixed concept (`us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax`) as `concept_prefixed` alongside the stripped `concept`. This enables extension concept detection.

**2E. Load config from YAML**
Wire `configs/default.yaml` into the pipeline so thresholds are configurable without code changes.

### Priority 3 — High Impact, High Effort

**3A. LLM-assisted table schema inference (no predefined taxonomy)**
For `narrative_or_other_table` type tables, run a fast LLM pass (Claude Haiku) to extract `{concept, period, value, unit}` triples. Store as `inferred_table_facts.jsonl`. This covers operating metrics, guidance tables, and segment detail.

**3B. Risk factor change detection**
Add a `risk_diff.py` module that:
- Embeds each risk factor paragraph (or uses TF-IDF for speed)
- Runs cross-filing cosine similarity
- Produces `risk_factor_changes.jsonl` with `{risk_id, change_type: new|removed|modified, similarity_score}`

**3C. Narrative sentiment / tone tracking**
Apply Loughran-McDonald word lists to MD&A and risk sections per filing. Track positive/negative/uncertain/litigious/strong-modal word frequency over time. These features have documented alpha signal in academic literature.

**3D. Multi-company peer comparison workspace**
Support a `sec-agent fetch-peers {ticker} --peers NVTS,MRVL,SMCI` command that populates a shared `peer_workspace/` with normalized data for all peers, enabling cross-company ratio comparison by Codex.

---

## 7. What the Compare Runbook Overlooks

The `compare_runbook.md` lists 13 change categories, but is missing:

1. **Segment reconfiguration** — when a company changes reportable segments, prior-period comparisons become incomparable (not just "table moved to another note")
2. **Accounting policy changes** — new ASC 842 lease treatment, revenue recognition changes; these are disclosed in accounting policies note and require separate handling
3. **Non-GAAP metric changes** — companies define and redefine non-GAAP metrics. These appear in MD&A and press releases but not in XBRL
4. **Guidance changes** — forward-looking statements in press releases (EX-99.1) vs. management commentary in MD&A
5. **Auditor changes** — change of auditor between filings is a material event not in the current taxonomy
6. **Going concern language** — specific flag for appearance/removal of going-concern language
7. **8-K and Form 4 cross-reference** — the pipeline fetches only 10-K/10-Q. Material events disclosed between annual/quarterly filings — M&A, leadership changes, guidance updates (8-K), and insider buying/selling (Form 4) — are fully EDGAR-accessible but invisible to the current compare runbook. A comprehensive artifact comparison system must include 8-K item codes (Item 2.02 = earnings release, Item 5.02 = executive change, Item 8.01 = other material event) as an event timeline aligned to the quarterly filing calendar.

---

## 8. Summary Assessment

The pipeline is architecturally sound and implements the right separation between deterministic extraction and LLM analysis. The main structural gaps are:

1. **Extraction breadth**: ~12 hardcoded metrics vs. the 100+ analytically relevant line items in a 10-K. EDGAR companyfacts API + XBRL taxonomy lookup would close this without fragile regex.

2. **Cross-filing comparison**: Exists only as Codex's job. Needs a deterministic pre-computation layer so Codex can cite computed diffs rather than derive them.

3. **Period alignment**: No ISO date normalization on table columns. This is the single highest-leverage fix for making `compare_metric_series()` useful.

4. **Infrastructure resilience**: No retry, no incremental fetch, no historical filing pagination.

5. **Narrative analysis**: Text sections are extracted as raw chunks. The missing layer is structured change detection (risk factor diffs, MD&A sentiment, disclosure additions/removals).

The spending taxonomy (5 categories) is analytically strong and differentiated from generic financial analysis. The evidence-linking architecture (fact_id, cell_id, paragraph_id) is the right foundation for a high-integrity agentic analysis system.
