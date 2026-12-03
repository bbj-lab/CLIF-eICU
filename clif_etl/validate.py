"""Validate a CLIF output table against the vendored CLIF 2.1 (clifpy) schema.

Checks: required columns present, column data types, null rates of required
columns, permissible category values, duplicate composite keys, plausible
ranges, lab reference units, and end times before start times. This is a
fast built-in check; clifpy itself can be run on the output for its full
validation suite.
"""

from pathlib import Path

import polars as pl

from clif_etl.conform import column_dtype, load_schema

SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}


def validate(path: Path, table: str) -> pl.DataFrame:
    schema = load_schema(table)
    lf = pl.scan_parquet(path)
    have = lf.collect_schema()
    total = lf.select(pl.len()).collect().item()
    issues: list[dict] = []

    def add(severity, check, column, count, detail):
        issues.append(
            {
                "table": table,
                "severity": severity,
                "check": check,
                "column": column,
                "count": count,
                "detail": detail,
            }
        )

    cols = [c for c in schema["columns"] if c["name"] in have]
    for c in schema["columns"]:
        if c["name"] not in have:
            add(
                "error" if c.get("required") else "info",
                "missing_column",
                c["name"],
                None,
                "column absent",
            )
    nulls = (
        lf.select([pl.col(c["name"]).null_count() for c in cols])
        .collect()
        .row(0, named=True)
        if cols
        else {}
    )

    for c in cols:
        name = c["name"]
        expected = column_dtype(c)
        if have[name] != expected:
            add("error", "dtype", name, None, f"is {have[name]}, expected {expected}")
        n_null = nulls[name]
        if c.get("required") and n_null:
            if n_null == total:
                add(
                    "warning",
                    "required_all_null",
                    name,
                    n_null,
                    "required column is entirely null (not available in eICU)",
                )
            else:
                add(
                    "warning",
                    "required_nulls",
                    name,
                    n_null,
                    f"{n_null / total:.2%} of rows are null",
                )
        allowed = c.get("permissible_values")
        if allowed and n_null < total:
            bad = (
                lf.group_by(name)
                .agg(pl.len().alias("n"))
                .drop_nulls(name)
                .filter(~pl.col(name).is_in(allowed))
                .sort(["n", name], descending=[True, False])
                .collect()
            )
            if bad.height:
                listed = ", ".join(f"{v!r}×{n:,}" for v, n in bad.head(10).iter_rows())
                add("error", "not_permissible", name, int(bad["n"].sum()), listed)

    _check_ranges(lf, schema, add)
    _check_lab_units(lf, schema, have, add)
    _check_time_order(lf, have, add)

    keys = schema.get("composite_keys") or []
    if keys and all(
        isinstance(k, str) for k in keys
    ):  # clifpy lists one key as a flat list of columns
        keys = [keys]
    for key in keys:
        key = [key] if isinstance(key, str) else list(key)
        if all(k in have for k in key):
            dups = (
                lf.group_by(key)
                .agg(pl.len().alias("n"))
                .filter(pl.col("n") > 1)
                .select((pl.col("n") - 1).sum())
                .collect()
                .item()
                or 0
            )
            if dups:
                add(
                    "warning",
                    "duplicate_key",
                    ",".join(key),
                    dups,
                    f"{dups:,} extra rows share a composite key",
                )

    df = pl.DataFrame(
        issues,
        schema={
            "table": pl.String,
            "severity": pl.String,
            "check": pl.String,
            "column": pl.String,
            "count": pl.Int64,
            "detail": pl.String,
        },
    )
    # G-9: a stable sort, so that issues of one severity and column keep the order in which they were found
    return df.sort(
        pl.col("severity").replace_strict(SEVERITY_ORDER, return_dtype=pl.Int8),
        "column",
        maintain_order=True,
    )


# clifpy publishes plausible ranges for vitals and some labs. Values outside them are reported,
# not removed: the pipeline keeps values as recorded (DECISIONS.md V-5, L-10).
RANGE_SPECS = {
    "vital_ranges": ("vital_category", "vital_value"),
    "lab_outlier_ranges": ("lab_category", "lab_value_numeric"),
}


def _check_ranges(lf: pl.LazyFrame, schema: dict, add) -> None:
    for key, (cat_col, val_col) in RANGE_SPECS.items():
        ranges = schema.get(key)
        if not ranges:
            continue
        lo = pl.col(cat_col).replace_strict(
            {k: v["min"] for k, v in ranges.items()},
            default=None,
            return_dtype=pl.Float64,
        )
        hi = pl.col(cat_col).replace_strict(
            {k: v["max"] for k, v in ranges.items()},
            default=None,
            return_dtype=pl.Float64,
        )
        out = (
            lf.filter(
                pl.col(cat_col).is_in(list(ranges)) & pl.col(val_col).is_not_null()
            )
            .group_by(cat_col)
            .agg(
                ((pl.col(val_col) < lo) | (pl.col(val_col) > hi)).sum().alias("out"),
                pl.len().alias("n"),
            )
            .filter(pl.col("out") > 0)
            .sort(cat_col)
            .collect()
        )
        for cat, n_out, n in out.iter_rows():
            r = ranges[cat]
            add(
                "warning",
                "outside_range",
                f"{val_col}[{cat}]",
                n_out,
                f"{n_out / n:.3%} of {n:,} values outside clifpy range [{r['min']}, {r['max']}]",
            )


# Times that must not run backwards. Rows that do are reported, not changed (DECISIONS.md G-3, H-5).
TIME_ORDER = [
    ("admission_dttm", "discharge_dttm"),
    ("in_dttm", "out_dttm"),
    ("lab_order_dttm", "lab_collect_dttm"),
    ("lab_collect_dttm", "lab_result_dttm"),
    ("order_dttm", "collect_dttm"),
    ("collect_dttm", "result_dttm"),
]


def _check_time_order(lf: pl.LazyFrame, have, add) -> None:
    for start, end in TIME_ORDER:
        if start in have and end in have:
            n = lf.select((pl.col(end) < pl.col(start)).sum()).collect().item() or 0
            if n:
                add(
                    "warning",
                    "end_before_start",
                    end,
                    n,
                    f"{n:,} rows have {end} before {start}",
                )


def _check_lab_units(lf: pl.LazyFrame, schema: dict, have, add) -> None:
    ref = schema.get("lab_reference_units")
    if not ref or "reference_unit" not in have:
        return
    variants = schema.get("allowed_unit_variants", {})
    pairs = (
        lf.group_by("lab_category", "reference_unit")
        .agg(pl.len().alias("n"))
        .sort("lab_category", "reference_unit", nulls_last=True)
        .collect()
    )  # G-9
    for cat, unit, n in pairs.iter_rows():
        expected = ref.get(cat)
        ok = (
            expected is not None
            and unit is not None
            and (unit.lower() == expected or unit.lower() in variants.get(expected, []))
        )
        if not ok:
            add(
                "error",
                "reference_unit",
                f"reference_unit[{cat}]",
                n,
                f"{unit!r}; expected {expected!r}",
            )
