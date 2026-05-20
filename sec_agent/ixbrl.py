from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup
from lxml import etree as _lxml_etree

from .utils import sha256_text


def _tag_local_name(tag: Any) -> str:
    name = getattr(tag, "name", "") or ""
    return name.split(":")[-1].lower()


def parse_ixbrl_number(raw: str | None, scale: str | int | None = None, sign: str | None = None) -> float | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text or text in {"—", "-", "–", ""}:
        return None
    neg = False
    if text.startswith("(") and text.endswith(")"):
        neg = True
    text = text.replace("$", "").replace(",", "").replace("%", "")
    text = text.replace("(", "").replace(")", "")
    try:
        value = float(text)
    except ValueError:
        return None
    if sign == "-" or neg:
        value = -abs(value)
    try:
        scale_i = int(scale or 0)
    except Exception:
        scale_i = 0
    # Inline XBRL scale indicates the power of 10 to apply to the displayed number.
    value *= 10**scale_i
    return value


def extract_inline_ixbrl_facts(html: str, accession: str = "") -> list[dict[str, Any]]:
    """Extract facts embedded as ix:nonFraction / ix:nonNumeric from Inline XBRL HTML.

    This is intentionally conservative: it does not try to fully interpret contexts. If an extracted
    XBRL instance is available, use `extract_xbrl_instance_facts` to enrich contexts and units.
    """
    soup = BeautifulSoup(html, "lxml")
    facts: list[dict[str, Any]] = []
    for idx, tag in enumerate(soup.find_all(lambda t: _tag_local_name(t) in {"nonfraction", "nonnumeric"})):
        attrs = {k.lower(): v for k, v in dict(tag.attrs).items()}
        name = attrs.get("name") or attrs.get("contextref")
        raw = tag.get_text(" ", strip=True)
        local = _tag_local_name(tag)
        value = None
        if local == "nonfraction":
            value = parse_ixbrl_number(raw, attrs.get("scale"), attrs.get("sign"))
        fact_id = attrs.get("id") or f"ixfact_{idx:06d}"
        facts.append(
            {
                "fact_id": fact_id,
                "accession": accession,
                "name": name,
                "concept": attrs.get("name"),
                "context_ref": attrs.get("contextref"),
                "unit_ref": attrs.get("unitref"),
                "decimals": attrs.get("decimals"),
                "scale": attrs.get("scale"),
                "format": attrs.get("format"),
                "raw_text": raw,
                "value": value,
                "is_numeric": local == "nonfraction",
                "source": "inline_ixbrl_html",
                "text_sha256": sha256_text(raw),
            }
        )
    return facts


def _strip_ns(tag: str) -> str:
    return tag.split("}")[-1] if "}" in tag else tag


def _build_prefix_map(root: Any) -> dict[str, str]:
    """Walk the lxml element tree and collect URI → prefix from all xmlns declarations."""
    prefix_map: dict[str, str] = {}
    for elem in root.iter():
        for prefix, uri in (elem.nsmap or {}).items():
            if prefix and uri and uri not in prefix_map:
                prefix_map[uri] = prefix
    return prefix_map


def _concept_prefixed(clark_tag: str, prefix_map: dict[str, str]) -> str:
    """Convert Clark-notation tag '{uri}LocalName' to 'prefix:LocalName'."""
    m = re.match(r"^\{(.+?)\}(.+)$", clark_tag)
    if not m:
        return clark_tag
    uri, local = m.group(1), m.group(2)
    prefix = prefix_map.get(uri, "")
    return f"{prefix}:{local}" if prefix else local


def _parse_contexts_lxml(root: Any) -> dict[str, dict[str, Any]]:
    contexts: dict[str, dict[str, Any]] = {}
    for ctx in root.iter():
        if _strip_ns(ctx.tag) != "context":
            continue
        cid = ctx.attrib.get("id")
        if not cid:
            continue
        item: dict[str, Any] = {"context_ref": cid, "period": {}, "dimensions": []}
        for child in ctx.iter():
            local = _strip_ns(child.tag)
            if local in {"startDate", "endDate", "instant"}:
                item["period"][local] = (child.text or "").strip()
            elif local in {"explicitMember", "typedMember"}:
                item["dimensions"].append(
                    {
                        "dimension": child.attrib.get("dimension"),
                        "value": (child.text or "").strip(),
                    }
                )
        contexts[cid] = item
    return contexts


def _parse_units_lxml(root: Any) -> dict[str, str]:
    units: dict[str, str] = {}
    for unit in root.iter():
        if _strip_ns(unit.tag) != "unit":
            continue
        uid = unit.attrib.get("id")
        if not uid:
            continue
        measures = []
        for m in unit.iter():
            if _strip_ns(m.tag) == "measure" and m.text:
                measures.append(m.text.strip())
        units[uid] = "*".join(measures) if measures else uid
    return units


def extract_xbrl_instance_facts(xml_text: str, accession: str = "") -> list[dict[str, Any]]:
    """Extract numeric and text facts from an XBRL instance XML file.

    Uses lxml to recover the xmlns prefix map so that concepts are stored as
    'us-gaap:Revenues' rather than bare 'Revenues', matching the companyfacts convention.
    """
    try:
        root = _lxml_etree.fromstring(xml_text.encode("utf-8"))
    except _lxml_etree.XMLSyntaxError:
        root = _lxml_etree.fromstring(xml_text.encode("utf-8", errors="replace"))
    prefix_map = _build_prefix_map(root)
    contexts = _parse_contexts_lxml(root)
    units = _parse_units_lxml(root)
    facts: list[dict[str, Any]] = []
    skip = {"context", "unit", "schemaRef", "roleRef", "arcroleRef"}
    idx = 0
    for elem in root.iter():
        local = _strip_ns(elem.tag)
        if local in skip:
            continue
        context_ref = elem.attrib.get("contextRef") or elem.attrib.get("contextref")
        if not context_ref:
            continue
        text = (elem.text or "").strip()
        if text == "":
            continue
        concept = local                                          # bare name (backward compat)
        concept_pref = _concept_prefixed(elem.tag, prefix_map)  # "us-gaap:Revenues"
        unit_ref = elem.attrib.get("unitRef") or elem.attrib.get("unitref")
        decimals = elem.attrib.get("decimals")
        value = parse_ixbrl_number(text, scale=0)
        is_numeric = unit_ref is not None and value is not None
        fact_id = elem.attrib.get("id") or f"xbrl_fact_{idx:06d}"
        idx += 1
        ctx = contexts.get(context_ref, {})
        facts.append(
            {
                "fact_id": fact_id,
                "accession": accession,
                "concept": concept,
                "concept_prefixed": concept_pref,
                "context_ref": context_ref,
                "unit_ref": unit_ref,
                "unit": units.get(unit_ref or ""),
                "decimals": decimals,
                "raw_text": text,
                "value": value if is_numeric else None,
                "is_numeric": is_numeric,
                "period": ctx.get("period", {}),
                "dimensions": ctx.get("dimensions", []),
                "source": "xbrl_instance_xml",
                "text_sha256": sha256_text(text),
            }
        )
    return facts


def extract_facts_from_package(package_dir: str | Path, accession: str = "") -> list[dict[str, Any]]:
    package = Path(package_dir)
    html_path = package / "primary.html"
    xml_path = package / "xbrl-instance.xml"
    facts: list[dict[str, Any]] = []
    if xml_path.exists():
        facts.extend(extract_xbrl_instance_facts(xml_path.read_text(encoding="utf-8", errors="replace"), accession=accession))
    if html_path.exists():
        inline = extract_inline_ixbrl_facts(html_path.read_text(encoding="utf-8", errors="replace"), accession=accession)
        # Append inline-only facts not already in XML by fact_id.
        existing = {f.get("fact_id") for f in facts}
        facts.extend([f for f in inline if f.get("fact_id") not in existing])
    return facts
