"""Tests for the population assets of the `cbs-example` project."""

import importlib.util
from pathlib import Path

import polars as pl

REPO_ROOT = Path(__file__).resolve().parents[3]
ASSETS = REPO_ROOT / "projects" / "cbs-example" / "src" / "etl" / "assets" / "example.py"

_spec = importlib.util.spec_from_file_location("cbs_example_assets", ASSETS)
assert _spec is not None
assert _spec.loader is not None
example = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(example)

# A stored table has no fixed order, so the largest row is not the first one here.
PROVINCES = pl.LazyFrame({"province": ["Drenthe", "Noord-Holland", "Zeeland"], "total_population": [30, 300, 100]})
AGE_GROUPS = pl.LazyFrame({"age_bracket": ["80+", "45-65", "0-15"], "total_population": [40, 300, 90]})


def test_top_province_ignores_row_order():
    """The largest province wins, also when it is not the first row."""
    output = example.top_province(PROVINCES)

    assert output.value == "Noord-Holland"
    assert output.metadata["population"].value == 300


def test_executive_summary_ignores_row_order():
    """The summary names the largest province and age group, also when they are not the first rows."""
    summary = example.executive_summary(PROVINCES, AGE_GROUPS).value

    assert "Largest province: Noord-Holland (300)" in summary
    assert "Largest age group: 45-65 (300)" in summary
