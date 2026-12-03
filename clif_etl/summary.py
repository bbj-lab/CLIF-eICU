"""Descriptive summary of a CLIF output table, computed lazily from its Parquet file."""

from pathlib import Path

import polars as pl

CATEGORY_SUFFIXES = ("_category", "_group", "_type", "_unit", "_format", "_name")
MAX_VALUES = 200  # value counts listed per string column


def summarize(path: Path) -> pl.DataFrame:
    """Long-format summary: one row per metric (column, value, count, pct, min, max, mean)."""
    lf = pl.scan_parquet(path)
    schema = lf.collect_schema()
    total = lf.select(pl.len()).collect().item()
    rows: list[dict] = [_row("_overview", "total_rows", count=total)]

    nulls = (
        lf.select(pl.all().null_count()).collect().row(0, named=True) if schema else {}
    )
    for col, dtype in schema.items():
        n_null = nulls[col]
        if n_null:
            rows.append(_row(col, "null", count=n_null, pct=_pct(n_null, total)))
        if n_null == total:
            continue
        if col.endswith("_id"):
            rows.append(
                _row(
                    col,
                    "unique",
                    count=lf.select(pl.col(col).n_unique()).collect().item(),
                )
            )
        elif dtype.is_temporal():
            mn, mx = (
                lf.select(
                    pl.col(col).min().alias("min"), pl.col(col).max().alias("max")
                )
                .collect()
                .row(0)
            )
            rows.append(_row(col, "range", min_val=str(mn), max_val=str(mx)))
        elif dtype.is_numeric():
            # G-9: one contiguous chunk. A float sum over the engine's batches, which vary from run to run,
            # differs in its last digits.
            s = pl.read_parquet(path, columns=[col]).to_series().rechunk()
            rows.append(
                _row(
                    col,
                    "numeric",
                    count=s.count(),
                    min_val=_fmt(s.min()),
                    max_val=_fmt(s.max()),
                    mean_val=_fmt(s.mean()),
                )
            )
        elif dtype == pl.String and col.endswith(CATEGORY_SUFFIXES):
            vc = (
                lf.group_by(col)
                .agg(pl.len().alias("n"))
                .drop_nulls(col)
                .sort(["n", col], descending=[True, False])
                .head(MAX_VALUES)
                .collect()
            )  # G-9: ties by value
            for value, n in vc.iter_rows():
                rows.append(_row(col, str(value), count=n, pct=_pct(n, total)))

    return pl.DataFrame(
        rows,
        schema={
            "column": pl.String,
            "value": pl.String,
            "count": pl.Int64,
            "pct": pl.Float64,
            "min": pl.String,
            "max": pl.String,
            "mean": pl.String,
        },
    )


def _pct(n: int, total: int) -> float:
    return round(n / total * 100, 3) if total else 0.0


def _fmt(v) -> str | None:
    if v is None:
        return None
    return f"{v:.4f}" if isinstance(v, float) else str(v)


def _row(
    column, value, *, count=None, pct=None, min_val=None, max_val=None, mean_val=None
) -> dict:
    return {
        "column": column,
        "value": value,
        "count": count,
        "pct": pct,
        "min": min_val,
        "max": max_val,
        "mean": mean_val,
    }
