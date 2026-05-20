from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

_DEFAULT_CONFIG_PATH = Path(__file__).parent.parent / "configs" / "default.yaml"


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """Load YAML config, falling back to the bundled default."""
    p = Path(path) if path else _DEFAULT_CONFIG_PATH
    if not p.exists():
        return {}
    with p.open() as f:
        return yaml.safe_load(f) or {}


def spending_thresholds(config: dict[str, Any] | None = None) -> dict[str, float]:
    """Extract spending flag thresholds from a loaded config dict."""
    cfg = config or {}
    s = cfg.get("analysis", {}).get("spending", {})
    return {
        "high_rd_intensity_pct": float(s.get("high_rd_intensity_pct", 100)),
        "high_sga_intensity_pct": float(s.get("high_sga_intensity_pct", 80)),
        "high_sbc_intensity_pct": float(s.get("high_sbc_intensity_pct", 30)),
        "revenue_decline_flag_pct": float(s.get("revenue_decline_flag_pct", -25)),
        "sga_stickiness_threshold_pct": float(s.get("sga_stickiness_threshold_pct", -10)),
        "inventory_growth_flag_pct": float(s.get("inventory_growth_flag_pct", 10)),
    }
