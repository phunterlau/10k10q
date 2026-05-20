from sec_agent.ixbrl import extract_inline_ixbrl_facts, extract_xbrl_instance_facts

_SAMPLE_XBRL = """<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
                             xmlns:us-gaap="http://fasb.org/us-gaap/2024"
                             xmlns:dei="http://xbrl.sec.gov/dei/2024">
  <xbrli:context id="c1">
    <xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier></xbrli:entity>
    <xbrli:period>
      <xbrli:startDate>2026-01-01</xbrli:startDate>
      <xbrli:endDate>2026-03-31</xbrli:endDate>
    </xbrli:period>
  </xbrli:context>
  <xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
  <us-gaap:Revenues contextRef="c1" unitRef="usd" decimals="-3">8598000</us-gaap:Revenues>
  <dei:EntityCommonStockSharesOutstanding contextRef="c1" unitRef="usd" decimals="0">100000000</dei:EntityCommonStockSharesOutstanding>
</xbrli:xbrl>"""


def test_inline_ixbrl_fact():
    html = """<html><body><ix:nonFraction name=\"us-gaap:Revenues\" contextRef=\"c1\" unitRef=\"usd\" scale=\"3\">8,598</ix:nonFraction></body></html>"""
    facts = extract_inline_ixbrl_facts(html, accession="a")
    assert facts[0]["concept"] == "us-gaap:Revenues"
    assert facts[0]["value"] == 8598000


def test_xbrl_instance_fact():
    facts = extract_xbrl_instance_facts(_SAMPLE_XBRL, accession="a")
    revenue = [f for f in facts if f["concept"] == "Revenues"][0]
    assert revenue["value"] == 8598000
    assert revenue["period"]["startDate"] == "2026-01-01"


def test_xbrl_instance_concept_prefixed():
    """lxml namespace recovery: concept_prefixed should be 'us-gaap:Revenues'."""
    facts = extract_xbrl_instance_facts(_SAMPLE_XBRL, accession="a")
    revenue = [f for f in facts if f["concept"] == "Revenues"][0]
    assert revenue["concept_prefixed"] == "us-gaap:Revenues"


def test_xbrl_instance_dei_prefixed():
    """dei taxonomy prefix is recovered from xmlns declarations."""
    facts = extract_xbrl_instance_facts(_SAMPLE_XBRL, accession="a")
    shares = [f for f in facts if f["concept"] == "EntityCommonStockSharesOutstanding"][0]
    assert shares["concept_prefixed"] == "dei:EntityCommonStockSharesOutstanding"


def test_xbrl_instance_source_field():
    facts = extract_xbrl_instance_facts(_SAMPLE_XBRL, accession="a")
    assert all(f["source"] == "xbrl_instance_xml" for f in facts)
