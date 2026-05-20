"""Streamlit dashboard for SEC filing analysis workspace.

Launch via CLI:
    sec-agent viz TICKER --workspace /path/to/workspace

Or directly:
    streamlit run sec_agent/viz.py
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


# ---------------------------------------------------------------------------
# Pure data helpers — importable without streamlit / plotly
# ---------------------------------------------------------------------------

def _safe_read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return out


def _safe_read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return {}


def load_narrative_artifacts(workspace: str | Path, ticker: str) -> list[dict[str, Any]]:
    """Return per-filing narrative entries: {filing_date, form, accession, sections_md, chunks}.

    Loads sections.md and a sample of chunks.jsonl from each normalized filing,
    sorted newest-first.
    """
    root = Path(workspace) / ticker.upper() / "normalized"
    entries: list[dict[str, Any]] = []
    if not root.exists():
        return entries
    for nd in sorted(root.iterdir(), reverse=True):
        if not nd.is_dir():
            continue
        meta_path = nd / "filing_meta.json"
        if not meta_path.exists():
            continue
        meta = json.loads(meta_path.read_text(encoding="utf-8", errors="replace"))
        sections_md = ""
        sec_path = nd / "sections.md"
        if sec_path.exists():
            sections_md = sec_path.read_text(encoding="utf-8", errors="replace")
        chunks: list[dict[str, Any]] = []
        chunks_path = nd / "chunks.jsonl"
        if chunks_path.exists():
            for line in chunks_path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if line:
                    try:
                        chunks.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass
        entries.append({
            "filing_date": meta.get("filing_date", ""),
            "form": meta.get("form", ""),
            "accession": meta.get("accession", ""),
            "report_date": meta.get("report_date", ""),
            "sections_md": sections_md,
            "chunks": chunks,
        })
    return entries


def load_workspace_artifacts(workspace: str | Path, ticker: str) -> dict[str, Any]:
    """Load all analysis artifacts for a ticker from the workspace.

    Safe: returns empty dicts/lists for missing files so callers need no existence checks.
    """
    root = Path(workspace) / ticker.upper()
    artifacts = root / "artifacts"
    return {
        "ticker": ticker.upper(),
        "artifacts_dir": str(artifacts),
        "facts_ts": _safe_read_jsonl(artifacts / "cross_filing_facts.jsonl"),
        "cells_ts": _safe_read_jsonl(artifacts / "cross_filing_cells.jsonl"),
        "spend": _safe_read_json(artifacts / "spending_anomaly_report.json"),
        "summary": _safe_read_json(artifacts / "cross_filing_summary.json"),
    }


def load_frames_artifacts(workspace: str | Path, ticker: str) -> list[dict[str, Any]]:
    """Load any saved EDGAR frames JSON files from the workspace artifacts directory."""
    artifact_dir = Path(workspace) / ticker.upper() / "artifacts"
    frames: list[dict[str, Any]] = []
    if not artifact_dir.exists():
        return frames
    for fpath in sorted(artifact_dir.glob("frames_*.json")):
        raw = _safe_read_json(fpath)
        if raw:
            frames.append({"_filename": fpath.name, **raw})
    return frames


def load_ticker_cik(workspace: str | Path, ticker: str) -> int | None:
    """Read the CIK integer for a ticker from workspace source/ticker.json."""
    ticker_json = Path(workspace) / ticker.upper() / "source" / "ticker.json"
    d = _safe_read_json(ticker_json)
    raw = d.get("cik")
    try:
        return int(raw) if raw is not None else None
    except (ValueError, TypeError):
        return None


def parse_frames_data(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalise EDGAR frames data[] — may be list-of-lists or list-of-dicts."""
    items = raw.get("data") or []
    result: list[dict[str, Any]] = []
    for row in items:
        if isinstance(row, (list, tuple)) and len(row) >= 5:
            result.append({
                "cik": row[0],
                "entity_name": row[1],
                "loc": row[2],
                "accn": row[3],
                "val": row[4],
            })
        elif isinstance(row, dict):
            result.append(row)
    return result


def find_concept_series(
    facts_ts: list[dict[str, Any]], pattern: str
) -> dict[str, Any] | None:
    """Return the first concept time-series whose concept name contains *pattern* (case-insensitive)."""
    pat = pattern.lower()
    for series in facts_ts:
        if pat in (series.get("concept") or "").lower():
            return series
    return None


def period_duration_months(period: dict[str, Any]) -> int | None:
    """Compute duration months from period_start / period_end."""
    pe = period.get("period_end")
    ps = period.get("period_start")
    if not pe or not ps:
        return None
    try:
        from datetime import date
        a = date.fromisoformat(ps)
        b = date.fromisoformat(pe)
        return (b.year - a.year) * 12 + (b.month - a.month) + 1
    except ValueError:
        return None


def spend_trend_rows(spend: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten the spend report into per-filing feature rows suitable for charting."""
    rows: list[dict[str, Any]] = []
    for report in spend.get("reports", []):
        filing = report.get("filing") or {}
        features = report.get("features") or {}
        filing_date = filing.get("filing_date") or filing.get("report_date", "")
        if not filing_date:
            continue
        rows.append({
            "filing_date": filing_date,
            "report_date": filing.get("report_date", ""),
            "period_end": features.get("period_end", ""),
            "form": filing.get("form", ""),
            "accession": filing.get("accession", ""),
            "rd_intensity_pct": features.get("rd_intensity_pct"),
            "sga_intensity_pct": features.get("sga_intensity_pct"),
            "sbc_intensity_pct": features.get("sbc_intensity_pct"),
            "gross_margin_pct": features.get("gross_margin_pct"),
            "rough_cash_runway_periods": features.get("rough_cash_runway_periods"),
            "flag_count": len(report.get("flags", [])),
        })
    return sorted(rows, key=lambda r: r["filing_date"])


def all_flags(spend: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect every flag across all filings, annotated with filing metadata."""
    result: list[dict[str, Any]] = []
    for report in spend.get("reports", []):
        filing = report.get("filing") or {}
        for flag in report.get("flags", []):
            result.append({
                "filing_date": filing.get("filing_date", ""),
                "form": filing.get("form", ""),
                **flag,
            })
    return sorted(result, key=lambda f: f.get("filing_date", ""), reverse=True)


# ---------------------------------------------------------------------------
# Streamlit rendering
# ---------------------------------------------------------------------------

_SEVERITY_ICON = {
    "high": "🔴",
    "medium_high": "🟠",
    "medium": "🟡",
    "low": "🟢",
    "low_for_operations_high_for_net_income_noise": "🟡",
}


def _plotly():
    try:
        import plotly.graph_objects as go
        return go
    except ImportError:
        import streamlit as st  # type: ignore[import]
        st.error("plotly is required for charts. Install it: `pip install plotly`")
        st.stop()


def render_overview(data: dict[str, Any]) -> None:
    import streamlit as st  # type: ignore[import]
    spend = data["spend"]
    reports = spend.get("reports", [])

    # Most recent report that actually has features
    latest = next((r for r in reversed(reports) if r.get("features")), None)

    if latest:
        filing = latest.get("filing") or {}
        features = latest.get("features") or {}
        flags = latest.get("flags") or []

        st.subheader(f"Latest: {filing.get('form', '?')} — {filing.get('filing_date', '?')}")

        c1, c2, c3, c4 = st.columns(4)
        runway = features.get("rough_cash_runway_periods")
        with c1:
            if runway is not None:
                icon = "🔴" if runway < 4 else "🟡" if runway < 8 else "🟢"
                st.metric("Cash Runway", f"{icon} {runway:.1f} qtrs")
            else:
                st.metric("Cash Runway", "N/A")
        with c2:
            rd = features.get("rd_intensity_pct")
            st.metric("R&D / Revenue", f"{rd:.0f}%" if rd is not None else "N/A")
        with c3:
            gm = features.get("gross_margin_pct")
            st.metric("Gross Margin", f"{gm:.1f}%" if gm is not None else "N/A")
        with c4:
            sbc = features.get("sbc_intensity_pct")
            st.metric("SBC / Revenue", f"{sbc:.0f}%" if sbc is not None else "N/A")

        st.divider()

        if flags:
            st.subheader(f"Active Flags — {filing.get('form', '')} {filing.get('filing_date', '')}")
            for flag in flags:
                sev = flag.get("severity", "")
                icon = _SEVERITY_ICON.get(sev, "⚪")
                header = f"{icon} {flag.get('flag', '?')}  —  {flag.get('metric', '')}"
                with st.expander(header):
                    val = flag.get("value")
                    thr = flag.get("threshold")
                    if val is not None:
                        st.write(f"**Value:** {val:.1f}%" if isinstance(val, float) else f"**Value:** {val}")
                    if thr is not None:
                        st.write(f"**Threshold:** {thr:.1f}%")
                    st.write(flag.get("interpretation", ""))
        else:
            st.success("No flags on the latest filing.")

    # All-time flag table
    flaglist = all_flags(spend)
    if flaglist:
        import pandas as pd  # type: ignore[import]
        st.subheader("All Flags Across Filings")
        df = pd.DataFrame(flaglist)
        show = ["filing_date", "form", "flag", "metric", "value", "threshold", "severity"]
        df = df[[c for c in show if c in df.columns]]
        st.dataframe(df, use_container_width=True, hide_index=True)

    with st.expander("Pipeline summary"):
        st.json(data["summary"])


def render_revenue(data: dict[str, Any]) -> None:
    import streamlit as st  # type: ignore[import]
    go = _plotly()

    facts_ts = data["facts_ts"]
    for pat in [
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "RevenueFromContractWithCustomer",
        "Revenues",
        "Revenue",
    ]:
        series = find_concept_series(facts_ts, pat)
        if series:
            break
    else:
        series = None

    if not series:
        st.warning("No revenue concept found. Run `companyfacts` + `compare` first.")
        return

    periods = series.get("periods", [])
    if not periods:
        st.warning("Revenue series has no periods.")
        return

    unit = series.get("unit") or "USD"
    max_val = max((abs(p["value"]) for p in periods if p.get("value") is not None), default=0)
    scale = 1_000_000 if max_val > 1_000_000 else 1_000 if max_val > 1_000 else 1
    unit_label = f"{'$' if 'USD' in unit else ''}{'M' if scale == 1_000_000 else 'K' if scale == 1_000 else ''}"

    def _pts(n_months: int) -> tuple[list, list]:
        x, y = [], []
        for p in periods:
            if period_duration_months(p) == n_months and p.get("value") is not None and p.get("period_end"):
                x.append(p["period_end"])
                y.append(round(p["value"] / scale, 3))
        return x, y

    fig = go.Figure()
    xq, yq = _pts(3)
    if xq:
        fig.add_trace(go.Bar(x=xq, y=yq, name="Quarterly", marker_color="steelblue", opacity=0.75))

    xa, ya = _pts(12)
    if xa:
        fig.add_trace(go.Scatter(
            x=xa, y=ya, name="Annual",
            mode="lines+markers",
            line=dict(color="darkorange", width=2),
            marker=dict(size=8),
        ))

    fig.update_layout(
        title=f"{data['ticker']} Revenue — {series.get('concept', '')}",
        xaxis_title="Period End",
        yaxis_title=f"Revenue ({unit_label})",
        legend=dict(orientation="h"),
        hovermode="x unified",
        barmode="overlay",
    )
    st.plotly_chart(fig, use_container_width=True)

    # QoQ / YoY tables
    trend = series.get("trend", [])
    qoq = [t for t in trend if t.get("change_type") == "QoQ"]
    yoy = [t for t in trend if t.get("change_type") == "YoY"]
    if qoq or yoy:
        import pandas as pd  # type: ignore[import]
        c1, c2 = st.columns(2)
        if qoq:
            with c1:
                st.write("**QoQ**")
                st.dataframe(pd.DataFrame([{
                    "Period": t["to_period_end"],
                    f"Value ({unit_label})": round(t["to_value"] / scale, 2),
                    "QoQ %": round(t.get("change_pct") or 0, 1),
                } for t in qoq[-8:]]), hide_index=True, use_container_width=True)
        if yoy:
            with c2:
                st.write("**YoY**")
                st.dataframe(pd.DataFrame([{
                    "Period": t["to_period_end"],
                    f"Value ({unit_label})": round(t["to_value"] / scale, 2),
                    "YoY %": round(t.get("change_pct") or 0, 1),
                } for t in yoy[-8:]]), hide_index=True, use_container_width=True)


def render_opex(data: dict[str, Any]) -> None:
    import streamlit as st  # type: ignore[import]
    go = _plotly()
    import pandas as pd  # type: ignore[import]

    rows = spend_trend_rows(data["spend"])
    if not rows:
        st.warning("No spend data. Run `spend` first.")
        return

    df = pd.DataFrame(rows)
    labels = [f"{r.filing_date} ({r.form})" for r in df.itertuples()]

    # Opex intensity multi-line
    fig = go.Figure()
    for col, name, color in [
        ("rd_intensity_pct",  "R&D / Revenue",   "royalblue"),
        ("sga_intensity_pct", "SG&A / Revenue",  "tomato"),
        ("sbc_intensity_pct", "SBC / Revenue",   "gold"),
        ("gross_margin_pct",  "Gross Margin",    "mediumseagreen"),
    ]:
        mask = df[col].notna()
        fig.add_trace(go.Scatter(
            x=[labels[i] for i in df.index[mask]],
            y=df.loc[mask, col].tolist(),
            name=name, mode="lines+markers",
            line=dict(color=color),
            connectgaps=True,
        ))
    fig.add_hline(y=100, line_dash="dash", line_color="gray", annotation_text="100%")
    fig.update_layout(
        title=f"{data['ticker']} Opex Intensity (% of Revenue)",
        xaxis_title="Filing",
        yaxis_title="% of Revenue",
        xaxis_tickangle=-45,
        legend=dict(orientation="h"),
        hovermode="x unified",
    )
    st.plotly_chart(fig, use_container_width=True)

    # Cash runway bar
    df_run = df.dropna(subset=["rough_cash_runway_periods"])
    if not df_run.empty:
        run_labels = [f"{r.filing_date} ({r.form})" for r in df_run.itertuples()]
        run_vals = df_run["rough_cash_runway_periods"].tolist()
        colors = ["red" if v < 4 else "orange" if v < 8 else "green" for v in run_vals]
        fig2 = go.Figure(go.Bar(x=run_labels, y=run_vals, marker_color=colors))
        fig2.add_hline(y=4, line_dash="dash", line_color="red",    annotation_text="4 qtrs (danger)")
        fig2.add_hline(y=8, line_dash="dash", line_color="orange", annotation_text="8 qtrs (caution)")
        fig2.update_layout(
            title=f"{data['ticker']} Estimated Cash Runway (quarters)",
            xaxis_title="Filing",
            yaxis_title="Quarters",
            xaxis_tickangle=-45,
            showlegend=False,
        )
        st.plotly_chart(fig2, use_container_width=True)

    # Flag count over time
    fig3 = go.Figure(go.Bar(
        x=labels,
        y=df["flag_count"].tolist(),
        marker_color=["red" if v > 2 else "orange" if v > 0 else "green" for v in df["flag_count"]],
    ))
    fig3.update_layout(
        title=f"{data['ticker']} Flag Count per Filing",
        xaxis_title="Filing", yaxis_title="# Flags",
        xaxis_tickangle=-45, showlegend=False,
    )
    st.plotly_chart(fig3, use_container_width=True)

    # Ratio trend delta table
    ratio_trends = data["spend"].get("ratio_trends") or {}
    if ratio_trends:
        st.subheader("Latest ratio deltas")
        _RATIO_LABELS = {
            "rd_intensity_pct":  "R&D / Revenue",
            "sga_intensity_pct": "SG&A / Revenue",
            "sbc_intensity_pct": "SBC / Revenue",
            "gross_margin_pct":  "Gross Margin",
        }

        def _latest_step(steps: list[dict], change_type: str) -> dict | None:
            return next((s for s in reversed(steps) if s.get("change_type") == change_type), None)

        delta_rows = []
        for key, label in _RATIO_LABELS.items():
            steps = ratio_trends.get(key) or []
            qoq = _latest_step(steps, "QoQ")
            yoy = _latest_step(steps, "YoY")
            delta_rows.append({
                "Metric": label,
                "Latest QoQ Δ": f"{qoq['change_pct']:+.1f}%" if qoq and qoq.get("change_pct") is not None else "—",
                "Latest YoY Δ": f"{yoy['change_pct']:+.1f}%" if yoy and yoy.get("change_pct") is not None else "—",
                "Latest value": f"{steps[-1]['to_value']:.1f}%" if steps else "—",
            })
        st.dataframe(pd.DataFrame(delta_rows), use_container_width=True, hide_index=True)


def render_concept_explorer(data: dict[str, Any]) -> None:
    import streamlit as st  # type: ignore[import]
    go = _plotly()
    facts_ts = data["facts_ts"]

    if not facts_ts:
        st.warning("No concept time-series. Run `companyfacts` + `compare` first.")
        return

    concepts = sorted({s.get("concept", "") for s in facts_ts if s.get("concept")})
    selected = st.selectbox("Select concept", concepts)
    if not selected:
        return

    series = next((s for s in facts_ts if s.get("concept") == selected), None)
    if not series:
        return

    periods = [p for p in series.get("periods", []) if p.get("value") is not None and p.get("period_end")]
    trend = series.get("trend", [])

    max_val = max((abs(p["value"]) for p in periods), default=0)
    unit = series.get("unit") or ""
    scale = 1_000_000 if max_val > 1_000_000 else 1_000 if max_val > 1_000 else 1
    unit_label = ("$M" if "USD" in unit else "M") if scale == 1_000_000 else ("$K" if "USD" in unit else "K") if scale == 1_000 else unit

    fig = go.Figure()
    for n_months, name, color, mode in [
        (3,  "Quarterly", "steelblue",  "lines+markers"),
        (12, "Annual",    "darkorange", "lines+markers"),
        (None, "Other",   "gray",       "markers"),
    ]:
        pts = [
            (p["period_end"], round(p["value"] / scale, 4))
            for p in periods
            if (period_duration_months(p) == n_months if n_months else period_duration_months(p) not in (3, 12))
        ]
        if pts:
            x, y = zip(*pts)
            fig.add_trace(go.Scatter(
                x=x, y=y, name=name, mode=mode,
                line=dict(color=color) if "lines" in mode else None,
                marker=dict(color=color, size=7),
            ))

    fig.update_layout(
        title=selected,
        xaxis_title="Period End",
        yaxis_title=unit_label or "value",
        hovermode="x unified",
        legend=dict(orientation="h"),
    )
    st.plotly_chart(fig, use_container_width=True)

    import pandas as pd  # type: ignore[import]
    if trend:
        st.write("**Trend steps**")
        st.dataframe(pd.DataFrame([{
            "From":        t["from_period_end"],
            "To":          t["to_period_end"],
            f"From ({unit_label})": round(t["from_value"] / scale, 3),
            f"To ({unit_label})":   round(t["to_value"] / scale, 3),
            "Change %":    round(t.get("change_pct") or 0, 1),
            "Type":        t.get("change_type", ""),
        } for t in trend]), hide_index=True, use_container_width=True)

    with st.expander("Raw periods"):
        st.dataframe(pd.DataFrame([{
            "period_end":   p.get("period_end"),
            "period_start": p.get("period_start"),
            "value":        p.get("value"),
            "form":         p.get("form"),
            "filing_date":  p.get("filing_date"),
            "accession":    p.get("accession"),
        } for p in periods]), hide_index=True, use_container_width=True)


def render_narrative(workspace: str, ticker: str) -> None:
    """Narrative tab: sections.md viewer + chunk search across all filings."""
    import streamlit as st  # type: ignore[import]

    @st.cache_data(show_spinner="Loading narrative artifacts…")
    def _load_narrative(ws: str, tk: str) -> list[dict[str, Any]]:
        return load_narrative_artifacts(ws, tk)

    entries = _load_narrative(workspace, ticker)
    if not entries:
        st.warning("No normalized narrative found. Run `normalize` first.")
        return

    # Filing selector
    filing_options = [
        f"{e['filing_date']} — {e['form']} ({e['accession'][:20]})"
        for e in entries
    ]
    chosen_idx = st.selectbox("Select filing", range(len(filing_options)),
                              format_func=lambda i: filing_options[i])
    entry = entries[chosen_idx]

    # Section text viewer
    if entry["sections_md"]:
        st.subheader(f"Sections — {entry['form']} {entry['filing_date']}")
        # Section navigation
        lines = entry["sections_md"].split("\n")
        headers = [(i, l.lstrip("#").strip()) for i, l in enumerate(lines) if l.startswith("#")]
        if headers:
            selected_header = st.selectbox(
                "Jump to section",
                range(len(headers)),
                format_func=lambda i: headers[i][1],
            )
            start_line = headers[selected_header][0]
            end_line = headers[selected_header + 1][0] if selected_header + 1 < len(headers) else len(lines)
            section_text = "\n".join(lines[start_line:end_line])
        else:
            section_text = entry["sections_md"]
        st.markdown(section_text[:15_000])
        if len(section_text) > 15_000:
            st.caption("… (truncated at 15 000 chars)")
    else:
        st.info("No sections.md for this filing.")

    # Chunk search across all filings
    st.divider()
    st.subheader("Chunk search")
    query = st.text_input("Search chunks (case-insensitive)", placeholder="e.g. revenue, risk factor, China")
    if query:
        import pandas as pd  # type: ignore[import]
        hits: list[dict[str, Any]] = []
        for e in entries:
            for chunk in e.get("chunks", []):
                text = chunk.get("text", "")
                if query.lower() in text.lower():
                    hits.append({
                        "filing_date": e["filing_date"],
                        "form": e["form"],
                        "chunk_id": chunk.get("chunk_id", ""),
                        "section": chunk.get("section", ""),
                        "text": text[:300],
                    })
        if hits:
            st.write(f"**{len(hits)} hits** across {len({h['filing_date'] for h in hits})} filings")
            st.dataframe(pd.DataFrame(hits), use_container_width=True, hide_index=True)
        else:
            st.info("No chunks matched.")


def render_peer_comparison(workspace: str, ticker: str) -> None:
    """Peer comparison tab: rank the current ticker vs EDGAR universe using cached frames files."""
    import streamlit as st  # type: ignore[import]

    @st.cache_data(show_spinner="Loading frames data…")
    def _load_frames(ws: str, tk: str) -> list[dict[str, Any]]:
        return load_frames_artifacts(ws, tk)

    frames_list = _load_frames(workspace, ticker)
    ticker_cik = load_ticker_cik(workspace, ticker)

    if not frames_list:
        st.info(
            "No peer frames data found. Fetch it first — for example:\n\n"
            "```bash\n"
            f"sec-agent --workspace {workspace} frames {ticker} --tag Revenues --unit USD --period CY2024\n"
            f"sec-agent --workspace {workspace} frames {ticker} --tag ResearchAndDevelopmentExpense --unit USD --period CY2024\n"
            "```\n\n"
            "Each call saves a `frames_<tag>_<unit>_<period>.json` file in the artifacts directory."
        )
        return

    file_options = [f["_filename"] for f in frames_list]
    chosen_idx = st.selectbox(
        "Select frames file",
        range(len(file_options)),
        format_func=lambda i: file_options[i],
    )
    frames = frames_list[chosen_idx]

    tag = frames.get("tag", "?")
    period = frames.get("ccp", "?")
    unit = frames.get("uom", "USD")
    label = frames.get("label", tag)

    rows = parse_frames_data(frames)
    if not rows:
        st.warning("No data points in this frames file.")
        return

    rows_sorted = sorted(rows, key=lambda r: (r.get("val") or 0), reverse=True)
    n = len(rows_sorted)

    # Locate current ticker in universe
    ticker_row: dict[str, Any] | None = None
    ticker_rank: int | None = None
    for i, r in enumerate(rows_sorted):
        if ticker_cik is not None and int(r.get("cik") or 0) == ticker_cik:
            ticker_row = r
            ticker_rank = i + 1
            break

    vals = [r["val"] for r in rows_sorted if r.get("val") is not None]
    max_val = max(vals, default=0)
    scale = (
        1_000_000_000 if max_val > 1e9
        else 1_000_000 if max_val > 1e6
        else 1_000 if max_val > 1e3
        else 1
    )
    unit_label = (
        ("$B" if scale == 1_000_000_000 else "$M" if scale == 1_000_000 else "$K" if scale == 1_000 else "")
        if "USD" in unit else ""
    )

    st.subheader(f"{label} — {period}")
    c1, c2, c3 = st.columns(3)
    c1.metric("Filers in universe", f"{n:,}")
    if ticker_row and ticker_rank is not None:
        ticker_val = ticker_row.get("val")
        pct = round(100 * (n - ticker_rank) / max(n - 1, 1), 1)
        c2.metric(f"{ticker} rank", f"#{ticker_rank} of {n:,}")
        c3.metric(
            f"{ticker} value",
            f"{unit_label}{ticker_val / scale:.2f}" if ticker_val is not None else "N/A",
            delta=f"{pct}th percentile",
        )
    elif ticker_cik is None:
        c2.caption("Run `companyfacts` to enable ticker highlight.")

    go = _plotly()
    n_show = min(50, n)
    display_rows = rows_sorted[:n_show]

    colors = [
        "crimson" if (ticker_cik is not None and int(r.get("cik") or 0) == ticker_cik) else "steelblue"
        for r in display_rows
    ]
    x_names = [
        (r.get("entity_name") or str(r.get("cik", i)))[:35]
        for i, r in enumerate(display_rows)
    ]
    y_vals = [round((r.get("val") or 0) / scale, 3) for r in display_rows]

    fig = go.Figure(go.Bar(
        x=x_names, y=y_vals,
        marker_color=colors,
        hovertext=[
            f"{r.get('entity_name', '')}<br>{unit_label}{(r.get('val') or 0)/scale:.2f}"
            for r in display_rows
        ],
        hoverinfo="text",
    ))
    fig.update_layout(
        title=f"Top {n_show} by {label} ({period})  —  red = {ticker}",
        xaxis_title="Company",
        yaxis_title=unit_label or "Value",
        xaxis_tickangle=-55,
        showlegend=False,
        height=520,
    )
    st.plotly_chart(fig, use_container_width=True)

    import pandas as pd  # type: ignore[import]
    top100 = rows_sorted[:100]
    st.write(f"Top {len(top100)} of {n:,} filers")
    st.dataframe(pd.DataFrame([{
        "Rank": i + 1,
        "Entity": r.get("entity_name", ""),
        "CIK": r.get("cik", ""),
        f"Value ({unit_label or unit})": round((r.get("val") or 0) / scale, 3),
        "Loc": r.get("loc", ""),
    } for i, r in enumerate(top100)]), use_container_width=True, hide_index=True)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    import streamlit as st  # type: ignore[import]

    st.set_page_config(
        page_title="SEC Filing Dashboard",
        page_icon="📊",
        layout="wide",
    )

    with st.sidebar:
        st.title("📊 SEC Dashboard")
        workspace = st.text_input(
            "Workspace path",
            value=os.environ.get("SEC_VIZ_WORKSPACE", "workspace"),
        )
        ticker = st.text_input(
            "Ticker symbol",
            value=os.environ.get("SEC_VIZ_TICKER", ""),
        ).upper().strip()
        if not ticker:
            st.info("Enter a ticker symbol to begin.")
            st.stop()
        if st.button("Reload data"):
            st.cache_data.clear()

    @st.cache_data(show_spinner="Loading artifacts…")
    def _load(ws: str, tk: str) -> dict[str, Any]:
        return load_workspace_artifacts(ws, tk)

    data = _load(workspace, ticker)

    if not data["facts_ts"] and not data["spend"]:
        st.error(
            f"No artifacts found for **{ticker}** in `{workspace}`.\n\n"
            "Run the pipeline first:\n"
            "```\n"
            f"sec-agent --workspace {workspace} fetch {ticker} --historical\n"
            f"sec-agent --workspace {workspace} normalize {ticker}\n"
            f"sec-agent --workspace {workspace} companyfacts {ticker}\n"
            f"sec-agent --workspace {workspace} compare {ticker}\n"
            f"sec-agent --workspace {workspace} spend {ticker}\n"
            "```"
        )
        return

    st.title(f"📊 {ticker} — SEC Filing Analysis")
    st.caption(f"Artifacts: `{data['artifacts_dir']}`")

    tab1, tab2, tab3, tab4, tab5, tab6 = st.tabs(
        ["Overview", "Revenue & Growth", "Opex Intensity", "Concept Explorer", "Narrative", "Peer Comparison"]
    )
    with tab1:
        render_overview(data)
    with tab2:
        render_revenue(data)
    with tab3:
        render_opex(data)
    with tab4:
        render_concept_explorer(data)
    with tab5:
        render_narrative(workspace, ticker)
    with tab6:
        render_peer_comparison(workspace, ticker)


if __name__ == "__main__":
    main()
