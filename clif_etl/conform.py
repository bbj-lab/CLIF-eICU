"""CLIF 2.1 table schemas (vendored from clifpy) and output conformance."""

from functools import cache
from pathlib import Path

import polars as pl
import yaml

SCHEMA_DIR = Path(__file__).parent / "schemas" / "clif_2.1"

DTYPES: dict[str, pl.DataType] = {
    "VARCHAR": pl.String(),
    "DATETIME": pl.Datetime("us", "UTC"),
    "DATE": pl.Date(),
    "INT": pl.Int64(),
    "FLOAT": pl.Float64(),
    "DOUBLE": pl.Float64(),
}


@cache
def load_schema(table: str) -> dict:
    path = SCHEMA_DIR / f"{table}_schema.yaml"
    if not path.exists():
        raise FileNotFoundError(f"No CLIF 2.1 schema for table '{table}' ({path})")
    with open(path) as f:
        return yaml.safe_load(f)


@cache
def load_rules(name: str) -> dict:
    """One of clifpy's rule files vendored beside the schemas: validation_rules or outlier_config."""
    with open(SCHEMA_DIR / f"{name}.yaml") as f:
        return yaml.safe_load(f)


def column_dtype(col: dict) -> pl.DataType:
    try:
        return DTYPES[col["data_type"]]
    except KeyError as e:
        raise ValueError(
            f"Unsupported CLIF data type {col['data_type']!r} for column {col['name']}"
        ) from e


def conform(lf: pl.LazyFrame, table: str) -> pl.LazyFrame:
    """Return exactly the CLIF schema's columns, in schema order, with CLIF dtypes.

    Columns the transformer did not produce are added as typed nulls. Columns that
    are not part of the CLIF schema are an error, so that no ad-hoc extras leak out.
    """
    schema = load_schema(table)
    names = [c["name"] for c in schema["columns"]]
    produced = lf.collect_schema().names()
    extra = [c for c in produced if c not in names]
    if extra:
        raise ValueError(f"{table}: columns not in the CLIF 2.1 schema: {extra}")
    exprs = []
    for col in schema["columns"]:
        dtype = column_dtype(col)
        if col["name"] in produced:
            exprs.append(pl.col(col["name"]).cast(dtype))
        else:
            exprs.append(pl.lit(None, dtype=dtype).alias(col["name"]))
    return lf.select(exprs)
