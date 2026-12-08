"""Validate a CLIF output table against the vendored CLIF 2.1 (clifpy) schema and rules.

Checks: required columns present, column data types, null rates of required
columns, permissible category values, lab reference units, duplicate composite
keys, plausible ranges, end times before start times, and times outside the
hospitalization. Composite keys and ranges are clifpy's (validation_rules.yaml
and outlier_config.yaml), read as clifpy's data-quality assessment reads them.
This is a fast built-in check; clifpy itself can be run on the output for its
full assessment.
"""

from pathlib import Path

import polars as pl

from clif_etl.conform import column_dtype, load_rules, load_schema

SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}

# clifpy's assessment reports a duplicate key, a value outside its range or a time outside the
# hospitalization as a warning, and as an error when more than 10% of the rows it checks are
# affected. Here they are always warnings, because values are kept as recorded (DECISIONS.md G-3);
# the detail says when clifpy would report an error.
CLIFPY_ERROR_SHARE = 0.10


def validate(
    path: Path, table: str, hospitalization: Path | None = None
) -> pl.DataFrame:
    """Issues found in one output table. `hospitalization` is the CLIF hospitalization table, for
    the check that times fall within each stay; without it that check is skipped."""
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

    _check_ranges(lf, table, have, add)
    _check_lab_units(lf, schema, have, add)
    _check_time_order(lf, have, add)
    _check_window(lf, table, have, hospitalization, add)

    for key in _composite_keys(table, schema):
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
                    f"{dups:,} extra rows share a composite key ({dups / total:.3%} of rows)"
                    + _clifpy_error(dups, total),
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


def _clifpy_error(n: int, total: int) -> str:
    """The note added to a warning that clifpy's assessment would report as an error."""
    return (
        "; over 10%, which clifpy reports as an error"
        if total and n / total > CLIFPY_ERROR_SHARE
        else ""
    )


def _composite_keys(table: str, schema: dict) -> list[list[str]]:
    """The schema's composite keys and clifpy's key for the table (validation_rules.yaml)."""
    keys = schema.get("composite_keys") or []
    if keys and all(
        isinstance(k, str) for k in keys
    ):  # clifpy lists one key as a flat list of columns
        keys = [keys]
    keys = [[k] if isinstance(k, str) else list(k) for k in keys]
    rule = (
        load_rules("validation_rules")
        .get("composite_keys", {})
        .get(table, {})
        .get("keys")
    )
    if rule and list(rule) not in keys:
        keys.append(list(rule))
    return keys


# Ranges come from clifpy's outlier_config.yaml. A column either has one range, or ranges by the
# values of the columns listed here, as clifpy's assessment reads them (validator._CATEGORY_COLUMN_MAP);
# names are matched in lower case, as there. Values outside are reported, not removed: the pipeline
# keeps values as recorded (DECISIONS.md V-5, L-10).
RANGE_BY = {
    "labs": {"lab_value_numeric": ("lab_category",)},
    "vitals": {"vital_value": ("vital_category",)},
    "patient_assessments": {"numerical_value": ("assessment_category",)},
    "medication_admin_continuous": {"med_dose": ("med_category", "med_dose_unit")},
    "medication_admin_intermittent": {"med_dose": ("med_category", "med_dose_unit")},
    "ecmo_mcs": {c: ("device_category",) for c in ("sweep", "flow", "fdO2")},
}


def _is_range(spec) -> bool:
    return isinstance(spec, dict) and "min" in spec and "max" in spec


def _ranges(spec: dict, depth: int):
    """(names, range) for each range `depth` levels down, e.g. (("propofol", "mg"), {min, max})."""
    if depth == 0:
        if _is_range(spec):
            yield (), spec
        return
    for name, sub in spec.items():
        if isinstance(sub, dict):
            for names, r in _ranges(sub, depth - 1):
                yield (str(name), *names), r


def _number(x: float) -> str:
    return str(int(x)) if x.is_integer() else str(x)


def _check_ranges(lf: pl.LazyFrame, table: str, have, add) -> None:
    config = load_rules("outlier_config")["tables"].get(table) or {}
    for col, spec in config.items():
        by = () if _is_range(spec) else RANGE_BY.get(table, {}).get(col)
        if col not in have or by is None or any(b not in have for b in by):
            continue
        ranges = list(_ranges(spec, len(by)))
        if not ranges:
            continue
        keys = [f"_by{i}" for i in range(len(by))]
        limits = pl.DataFrame(
            [
                (
                    *(n.lower().strip() for n in names),
                    ", ".join(names),
                    float(r["min"]),
                    float(r["max"]),
                )
                for names, r in ranges
            ],
            schema={
                **dict.fromkeys(keys, pl.String),
                "_label": pl.String,
                "_min": pl.Float64,
                "_max": pl.Float64,
            },
            orient="row",
        ).lazy()
        values = lf.filter(pl.col(col).is_not_null()).select(
            *(
                pl.col(b).cast(pl.String).str.to_lowercase().str.strip_chars().alias(k)
                for b, k in zip(by, keys)
            ),
            pl.col(col).cast(pl.Float64).alias("_value"),
        )
        joined = (
            values.join(limits, on=keys, how="inner")
            if keys
            else values.join(limits, how="cross")
        )
        outside = (pl.col("_value") < pl.col("_min")) | (
            pl.col("_value") > pl.col("_max")
        )
        out = (
            joined.group_by("_label", "_min", "_max")
            .agg(pl.len().alias("n"), outside.sum().alias("out"))
            .filter(pl.col("out") > 0)
            .sort("_label")
            .collect()
        )  # G-9
        for label, lo, hi, n, n_out in out.iter_rows():
            add(
                "warning",
                "outside_range",
                f"{col}[{label}]" if label else col,
                n_out,
                f"{n_out / n:.3%} of {n:,} values outside clifpy range [{_number(lo)}, {_number(hi)}]"
                + _clifpy_error(n_out, n),
            )


# The times that clifpy's assessment compares with the hospitalization's admission and discharge
# (validator._CROSS_TABLE_TIME_COLUMNS). Rows outside are kept and reported (DECISIONS.md G-3).
WINDOW_TIMES = {
    "adt": ("in_dttm", "out_dttm"),
    "labs": ("lab_order_dttm", "lab_collect_dttm", "lab_result_dttm"),
    "vitals": ("recorded_dttm",),
    "respiratory_support": ("recorded_dttm",),
    "medication_admin_continuous": ("admin_dttm",),
    "medication_admin_intermittent": ("admin_dttm",),
    "patient_assessments": ("recorded_dttm",),
    "position": ("recorded_dttm",),
    "microbiology_culture": ("order_dttm", "collect_dttm", "result_dttm"),
    "microbiology_nonculture": ("order_dttm", "collect_dttm", "result_dttm"),
    "crrt_therapy": ("recorded_dttm",),
    "ecmo_mcs": ("recorded_dttm",),
}


def _check_window(
    lf: pl.LazyFrame, table: str, have, hospitalization: Path | None, add
) -> None:
    times = [c for c in WINDOW_TIMES.get(table, ()) if c in have]
    if not times or "hospitalization_id" not in have:
        return
    if hospitalization is None or not Path(hospitalization).exists():
        add(
            "info",
            "outside_hospitalization",
            None,
            None,
            "not checked: no hospitalization table",
        )
        return
    stays = pl.scan_parquet(hospitalization).select(
        "hospitalization_id", "admission_dttm", "discharge_dttm"
    )
    known = (
        pl.col("admission_dttm").is_not_null() & pl.col("discharge_dttm").is_not_null()
    )
    # As in clifpy, rows of a hospitalization not in the table, or without both times, are not counted.
    counts = (
        lf.select("hospitalization_id", *times)
        .join(stays, on="hospitalization_id", how="inner")
        .select(
            expr
            for c in times
            for expr in (
                (known & pl.col(c).is_not_null()).sum().alias(f"{c}:n"),
                (known & (pl.col(c) < pl.col("admission_dttm")))
                .sum()
                .alias(f"{c}:before"),
                (known & (pl.col(c) > pl.col("discharge_dttm")))
                .sum()
                .alias(f"{c}:after"),
            )
        )
        .collect()
        .row(0, named=True)
    )
    for c in times:
        n, before, after = (counts[f"{c}:{k}"] or 0 for k in ("n", "before", "after"))
        if before or after:
            add(
                "warning",
                "outside_hospitalization",
                c,
                before + after,
                f"{before:,} before admission_dttm and {after:,} after discharge_dttm "
                f"({(before + after) / n:.3%} of {n:,} rows)"
                + _clifpy_error(before + after, n),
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
