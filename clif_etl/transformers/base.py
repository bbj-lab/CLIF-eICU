from abc import ABC, abstractmethod
from pathlib import Path

import polars as pl
import yaml

from clif_etl.config import PipelineConfig
from clif_etl import timeline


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
        missing = [s for s in ("patient", *self.sources) if not self._staged(s).exists()]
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

    def value_map(self, key: str, column: str | pl.Expr) -> pl.Expr:
        """Map source values with the YAML spec `mapping[key]` = {map: {...}, default: ..., missing: ...}.

        `missing` gives the value for null source values; `default` the value for
        source values not listed in `map`. Without `default`, unlisted values raise.
        """
        spec = self.mapping[key]
        expr = pl.col(column) if isinstance(column, str) else column
        kwargs = {"default": spec["default"]} if "default" in spec else {}
        mapped = expr.replace_strict(spec["map"], return_dtype=pl.String, **kwargs)
        if "missing" in spec:
            mapped = pl.when(expr.is_null()).then(pl.lit(spec["missing"])).otherwise(mapped)
        unknown_keys = set(spec) - {"map", "default", "missing"}
        if unknown_keys:  # e.g. a YAML `null:` key, which parses as None rather than "null"
            raise ValueError(f"{self.name}.yaml {key}: unexpected keys {sorted(unknown_keys, key=str)}")
        return mapped

    @abstractmethod
    def transform(self) -> pl.LazyFrame:
        """Return a LazyFrame with (a subset of) the CLIF columns for this table."""
