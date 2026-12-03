"""CLIF microbiology_susceptibility: antibiotic results of the organisms in microbiology_culture.

See mappings/microbiology_susceptibility.yaml and DECISIONS.md MS-1 ... MS-6.
"""

import polars as pl

from clif_etl.conform import load_schema
from clif_etl.transformers.base import BaseTransformer
from clif_etl.transformers.microbiology_culture import MicrobiologyCultureTransformer

KEY = ["organism_id", "antimicrobial_category"]  # clifpy's composite key


def _permissible(schema: dict, column: str) -> set[str]:
    return set(
        next(c for c in schema["columns"] if c["name"] == column)["permissible_values"]
    )


class MicrobiologySusceptibilityTransformer(BaseTransformer):
    """One row per organism_id and antimicrobial category (MS-4)."""

    name = "microbiology_susceptibility"
    sources = ("microLab",)

    def __init__(self, config):
        super().__init__(config)
        self.cultures = MicrobiologyCultureTransformer(
            config
        )  # MS-1: the same rows and organism_id
        self._check_mapping()

    def _fail(self, where: str, problem: str):
        raise ValueError(f"{self.name}.yaml {where}: {problem}")

    def _check_mapping(self) -> None:
        """G-6: exact keys and CLIF 2.1 values only."""
        m = self.mapping
        self.require_keys(
            m, {"antimicrobials", "not_read", "susceptibility", "precedence"}
        )
        schema = load_schema(self.name)
        drugs, results = (
            _permissible(schema, "antimicrobial_category"),
            _permissible(schema, "susceptibility_category"),
        )
        if not isinstance(m["antimicrobials"], dict) or not m["antimicrobials"]:
            self._fail(
                "antimicrobials",
                "must map antibiotic names to antimicrobial categories",
            )
        for name, category in m["antimicrobials"].items():
            if not isinstance(name, str) or category not in drugs:
                self._fail(
                    "antimicrobials",
                    f"{name!r}: {category!r} is not a CLIF 2.1 antimicrobial_category",
                )
        if not isinstance(m["not_read"], list) or not all(
            isinstance(n, str) for n in m["not_read"]
        ):
            self._fail("not_read", "must be a list of antibiotic names")
        if set(m["not_read"]) & set(m["antimicrobials"]):
            self._fail("not_read", "an antibiotic is both mapped and not read")
        levels = m["susceptibility"]
        if not isinstance(levels, dict) or "missing" not in levels:
            self._fail(
                "susceptibility",
                "must map sensitivity levels, including `missing`, to categories",
            )
        for level, category in levels.items():
            if category not in results:
                self._fail(
                    "susceptibility",
                    f"{level!r}: {category!r} is not a CLIF 2.1 susceptibility_category",
                )
        if not isinstance(m["precedence"], list) or sorted(m["precedence"]) != sorted(
            results
        ):
            self._fail("precedence", f"must list each of {sorted(results)} once")

    def transform(self) -> pl.LazyFrame:
        m = self.mapping
        levels = {k: v for k, v in m["susceptibility"].items() if k != "missing"}
        rank = {c: i for i, c in enumerate(m["precedence"])}
        name = pl.col("sensitivitylevel").replace("", None)
        rows = (
            self.cultures.isolates()
            .filter(
                pl.col("antibiotic") != "", ~pl.col("antibiotic").is_in(m["not_read"])
            )  # MS-2
            .select(
                "organism_id",
                pl.col("antibiotic").alias("antimicrobial_name"),
                pl.col("antibiotic")
                .replace_strict(m["antimicrobials"], return_dtype=pl.String)
                .alias("antimicrobial_category"),
                name.alias("susceptibility_name"),
                name.replace_strict(levels, return_dtype=pl.String)
                .fill_null(m["susceptibility"]["missing"])
                .alias("susceptibility_category"),
            )  # MS-3
            .with_columns(
                pl.col("susceptibility_category")
                .replace_strict(rank, return_dtype=pl.Int32)
                .alias("_rank")
            )
        )
        first = rows.group_by(KEY).agg(pl.col("_rank").min())
        return (
            rows.join(
                first, on=[*KEY, "_rank"], how="inner"
            )  # MS-4: the most resistant result
            .group_by(*KEY, "susceptibility_category")
            .agg(
                pl.col("antimicrobial_name").unique().sort().str.join("; "),
                pl.col("susceptibility_name")
                .drop_nulls()
                .unique()
                .sort()
                .str.join("; "),
            )
            .with_columns(
                pl.when(pl.col("susceptibility_name") != "").then(
                    pl.col("susceptibility_name")
                )
            )
            .sort(KEY)
        )
