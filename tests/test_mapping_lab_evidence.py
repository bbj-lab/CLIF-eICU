from types import SimpleNamespace

import polars as pl

from tests.conftest import REPO
from tests.test_mapping_spreadsheet import spreadsheet


def test_lab_counts_and_distributions_follow_rule_population(tmp_path):
    records = [
        (1, "Total CO2", "mmol/l", "999"),
        (1, "pH", "", "7"),
        (2, "Total CO2", "mmol/l", "22"),
        (3, "Total CO2", "mm(hg)", "800"),
        (4, "troponin - I", "ng/ml", "<0.01"),
        (5, "ionized calcium", "mg/dl", "4"),
        (6, "ionized calcium", "mmol/l", "1"),
    ]
    lab = pl.DataFrame(
        records,
        schema=[
            "labresultoffset",
            "labname",
            "labmeasurenameinterface",
            "labresulttext",
        ],
        orient="row",
    ).with_columns(pl.lit(1).alias("patientunitstayid"), pl.lit(1).alias("labtypeid"))
    lab.write_parquet(tmp_path / "lab.parquet")
    ctx = spreadsheet.Context(
        SimpleNamespace(staged_path=tmp_path, mappings_path=REPO / "mappings")
    )
    ctx.nurse = pl.DataFrame(schema={"label": pl.String, "n": pl.UInt32})
    (sheet,) = spreadsheet.labs(ctx)
    rows = [dict(zip([*sheet.columns, "note"], row)) for row in sheet.rows]
    assert sum(r["source_count"] or 0 for r in rows) == len(records)
    co2 = next(r for r in rows if r["labname"] == "Total CO2")
    assert [co2[k] for k in ("source_count", "unit_match_count", "eligible_count")] == [
        3,
        2,
        1,
    ]
    assert "22" in co2["value_instances"]
    assert "999" not in co2["value_instances"]
    troponin = next(r for r in rows if r["labname"] == "troponin - I")
    assert "10" in troponin["value_instances"]
    assert "<10 ng/L" in troponin["note"]
