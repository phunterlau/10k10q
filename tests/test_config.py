from __future__ import annotations

from pathlib import Path

import pytest

from sec_agent.config import load_config, spending_thresholds


def test_load_default_config():
    cfg = load_config()
    assert "analysis" in cfg
    assert "spending" in cfg["analysis"]


def test_spending_thresholds_defaults():
    t = spending_thresholds({})
    assert t["high_rd_intensity_pct"] == 100.0
    assert t["high_sga_intensity_pct"] == 80.0
    assert t["high_sbc_intensity_pct"] == 30.0


def test_spending_thresholds_from_config():
    cfg = {"analysis": {"spending": {"high_rd_intensity_pct": 50, "high_sga_intensity_pct": 60}}}
    t = spending_thresholds(cfg)
    assert t["high_rd_intensity_pct"] == 50.0
    assert t["high_sga_intensity_pct"] == 60.0
    assert t["high_sbc_intensity_pct"] == 30.0  # fallback to default


def test_load_config_missing_path(tmp_path: Path):
    cfg = load_config(tmp_path / "nonexistent.yaml")
    assert cfg == {}


def test_load_config_custom(tmp_path: Path):
    p = tmp_path / "custom.yaml"
    p.write_text("analysis:\n  spending:\n    high_rd_intensity_pct: 75\n")
    cfg = load_config(p)
    assert spending_thresholds(cfg)["high_rd_intensity_pct"] == 75.0
