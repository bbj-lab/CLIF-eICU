"""G-9: the same input gives the same files, whatever the engine's batches, thread count or input order."""

import polars as pl

from clif_etl import summary
from clif_etl.pipeline import write_parquet
from clif_etl.transformers.base import sort_distinct
from clif_etl.validate import validate


def test_parquet_layout_does_not_depend_on_batches(tmp_path):
    """Row groups have a fixed size, so the same rows give the same file however they arrive."""
    rows = pl.DataFrame(
        {"a": range(300_000), "b": [f"v{i % 7}" for i in range(300_000)]}
    )
    batches = pl.concat([rows.slice(0, 50_000), rows.slice(50_000)], rechunk=False)
    write_parquet(rows.lazy(), tmp_path / "whole.parquet")
    write_parquet(batches.lazy(), tmp_path / "batches.parquet")
    assert (tmp_path / "whole.parquet").read_bytes() == (
        tmp_path / "batches.parquet"
    ).read_bytes()


def test_sort_distinct_drops_exact_duplicates_only():
    """V-8, L-13: one row of each set of identical rows is kept, nulls included; rows differing anywhere stay."""
    lf = pl.LazyFrame(
        {
            "k": ["b", "a", None, "a", "a", None],
            "v": [1.0, 2.0, None, 2.0, 2.5, None],
            "s": ["x", None, None, None, None, None],
        }
    )
    assert sort_distinct(lf, "k").collect().rows() == [
        ("a", 2.0, None),
        ("a", 2.5, None),
        ("b", 1.0, "x"),
        (None, None, None),
    ]
    only_nulls = pl.LazyFrame(
        {"k": [None, None], "v": [None, None]}, schema={"k": pl.String, "v": pl.Float64}
    )
    assert (
        sort_distinct(only_nulls, "k").collect().height == 1
    )  # the first row has no row before it


def test_summary_lists_tied_values_by_value(tmp_path, monkeypatch):
    """Values with equal counts are listed by value, so the same values are listed and cut at MAX_VALUES."""
    monkeypatch.setattr(summary, "MAX_VALUES", 2)
    path = tmp_path / "t.parquet"
    pl.DataFrame({"x_category": ["c", "b", "c", "b", "a", "a", "d"]}).write_parquet(
        path
    )
    listed = summary.summarize(path).filter(pl.col("column") == "x_category")
    assert listed.select("value", "count").rows() == [("a", 2), ("b", 2)]


def test_validation_lists_ties_in_order(tmp_path):
    """Not-permissible values with equal counts are listed by value; wrong lab units by category, then unit."""
    path = tmp_path / "labs.parquet"
    pl.DataFrame(
        {
            "lab_category": ["sodium", "sodium", "potassium", "bogus_b", "bogus_a"],
            "reference_unit": ["mg/dl", "g/l", "mmol/l", "mmol/l", "mmol/l"],
            "lab_value_numeric": [140.0, 3.2, 4.0, 1.0, 1.0],
        }
    ).write_parquet(path)
    issues = validate(path, "labs")
    listed = issues.filter(pl.col("check") == "not_permissible")["detail"].to_list()
    assert listed == ["'bogus_a'×1, 'bogus_b'×1"]
    units = (
        issues.filter(pl.col("check") == "reference_unit")
        .select("column", "detail")
        .rows()
    )
    assert units == [
        ("reference_unit[bogus_a]", "'mmol/l'; expected None"),
        ("reference_unit[bogus_b]", "'mmol/l'; expected None"),
        ("reference_unit[sodium]", "'g/l'; expected 'mmol/l'"),
        ("reference_unit[sodium]", "'mg/dl'; expected 'mmol/l'"),
    ]
