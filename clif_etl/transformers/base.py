from abc import ABC, abstractmethod
from pathlib import Path

import polars as pl
import yaml

from clif_etl.config import PipelineConfig
from clif_etl import timeline


def blank_to_null(column: str | pl.Expr) -> pl.Expr:
    """G-8: eICU writes a missing text value as an empty string; empty or all-blank text reads as null."""
    expr = pl.col(column) if isinstance(column, str) else column
    return pl.when(expr.cast(pl.String).str.strip_chars() != "").then(expr)


def sort_all(lf: pl.LazyFrame, *first: str) -> pl.LazyFrame:
    """G-9: sort by the columns `first`, then by every other column, for tables whose rows can repeat a key.

    Rows that tie on every column are identical, so the row order is fully determined by the data.
    """
    rest = [c for c in lf.collect_schema().names() if c not in first]
    return lf.sort(*first, *rest, nulls_last=True)


def sort_distinct(lf: pl.LazyFrame, *first: str) -> pl.LazyFrame:
    """`sort_all`, then drop exact duplicate rows (V-8, L-13).

    Sorting by every column puts identical rows next to each other, so a row equal to the one before it is a
    duplicate. On vitals this costs almost nothing, where `unique()` would take 2.5 times as long. Note that
    -0.0 equals 0.0 and NaN equals NaN here; vitals and labs hold neither -0.0 nor NaN.
    """
    lf = sort_all(lf, *first)
    columns = lf.collect_schema().names()
    repeats = pl.all_horizontal(
        [pl.col(c).eq_missing(pl.col(c).shift(1)) for c in columns]
    )
    return lf.filter(~(repeats & (pl.int_range(pl.len()) > 0)))


class BaseTransformer(ABC):
    """One CLIF table. Subclasses set `name` and `sources` and implement `transform()`.

    `sources` lists the prepared eICU tables the transformer reads, so that a
    missing input is reported before any work starts.
    """

    name: str = ""
    sources: tuple[str, ...] = ()

    def __init__(self, config: PipelineConfig):
        self.config = config
        path = config.mappings_path / f"{self.name}.yaml"
        self.mapping: dict = yaml.safe_load(path.read_text()) if path.exists() else {}

    def check_inputs(self) -> None:
        missing = [
            s for s in ("patient", *self.sources) if not self._staged(s).exists()
        ]
        if missing:
            raise FileNotFoundError(
                f"{self.name}: prepared eICU table(s) missing in {self.config.staged_path}: {', '.join(missing)}. "
                "Run `uv run main.py prepare` first."
            )

    def _staged(self, table: str) -> Path:
        return self.config.staged_path / f"{table}.parquet"

    def scan(self, table: str) -> pl.LazyFrame:
        return pl.scan_parquet(self._staged(table))

    def stays(self) -> pl.LazyFrame:
        """Unit-stay lookup with CLIF ids and the hospitalization time anchor (see timeline.py)."""
        return timeline.stays(self.config.staged_path, self.config.timestamps)

    def require_keys(
        self, spec: dict, keys: set[str], where: str = "top level"
    ) -> None:
        """G-6: a mapping section must have exactly the keys the transformer reads."""
        unknown, missing = set(spec) - keys, keys - set(spec)
        if unknown or missing:
            raise ValueError(
                f"{self.name}.yaml {where}: unexpected keys {sorted(unknown, key=str)}, "
                f"missing keys {sorted(missing)}"
            )

    def value_map(self, key: str, column: str | pl.Expr) -> pl.Expr:
        """Map source values with the YAML spec `mapping[key]` = {map: {...}, default: ..., missing: ...}.

        `missing` gives the value for missing source values: null, empty or all-blank (G-8);
        `default` the value for source values not listed in `map`. Without `default`, unlisted
        values raise.
        """
        spec = self.mapping[key]
        source = blank_to_null(column)
        kwargs = {"default": spec["default"]} if "default" in spec else {}
        mapped = source.replace_strict(spec["map"], return_dtype=pl.String, **kwargs)
        if "missing" in spec:
            mapped = (
                pl.when(source.is_null())
                .then(pl.lit(spec["missing"]))
                .otherwise(mapped)
            )
        unknown_keys = set(spec) - {"map", "default", "missing"}
        if (
            unknown_keys
        ):  # e.g. a YAML `null:` key, which parses as None rather than "null"
            raise ValueError(
                f"{self.name}.yaml {key}: unexpected keys {sorted(unknown_keys, key=str)}"
            )
        return mapped

    @abstractmethod
    def transform(self) -> pl.LazyFrame:
        """Return a LazyFrame with (a subset of) the CLIF columns for this table."""
