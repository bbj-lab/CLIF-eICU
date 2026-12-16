"""Respiratory rule summaries use the hospitals eligible for each rule."""

import polars as pl
import pytest

from tests.test_mapping_spreadsheet import spreadsheet


@pytest.mark.parametrize(
    ("site_rule", "count", "median"),
    [({"hospitals": [243]}, 2, "500"), ({"not_hospitals": [243]}, 1, "7.5")],
)
def test_site_evidence_uses_same_population_for_count_and_distribution(
    site_rule, count, median
):
    tables = {
        "patient": pl.LazyFrame({"patientunitstayid": [1, 2], "hospitalid": [243, 1]}),
        "respiratoryCharting": pl.LazyFrame(
            {
                "patientunitstayid": [1, 1, 2, 2],
                "respchartvaluelabel": ["TV/kg IBW", "TV/kg IBW", "TV/kg IBW", "Other"],
                "respchartvalue": ["500", "520", "7.5", "700"],
            }
        ),
    }

    class Context:
        scan = staticmethod(tables.__getitem__)

    n, distribution = spreadsheet._respiratory_site_evidence(
        Context(), {"label": "TV/kg IBW", **site_rule}
    )
    assert n == count
    assert f"Median: {median}," in distribution
