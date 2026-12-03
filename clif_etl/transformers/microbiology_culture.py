"""CLIF microbiology_culture: organisms found in eICU's microLab cultures.

See mappings/microbiology_culture.yaml and DECISIONS.md MB-1 ... MB-10. `isolates()` is shared with
microbiology_susceptibility, so both tables use the same rows and the same `organism_id`.
"""

import polars as pl

from clif_etl.conform import load_schema
from clif_etl.timeline import offset_to_dttm
from clif_etl.transformers.base import BaseTransformer

STAY = "patientunitstayid"
# MB-2: one CLIF row per organism found at one collection time in one fluid category. The group is part of the
# key because "Other" has no category (MB-7).
KEY = [
    "hospitalization_id",
    "collect_dttm",
    "fluid_category",
    "organism_category",
    "organism_group",
]


def _permissible(schema: dict, column: str) -> set[str]:
    return set(
        next(c for c in schema["columns"] if c["name"] == column)["permissible_values"]
    )


class MicrobiologyCultureTransformer(BaseTransformer):
    """One row per hospitalization, collection time, fluid category and organism (MB-2)."""

    name = "microbiology_culture"
    sources = ("microLab",)

    def __init__(self, config):
        super().__init__(config)
        self._check_mapping()

    def _fail(self, where: str, problem: str):
        raise ValueError(f"{self.name}.yaml {where}: {problem}")

    def _check_mapping(self) -> None:
        """G-6: exact keys and CLIF 2.1 values only."""
        m = self.mapping
        self.require_keys(
            m,
            {
                "method_category",
                "fluids",
                "organisms",
                "groups_by_fluid",
                "not_cultures",
            },
        )
        schema = load_schema(self.name)
        if m["method_category"] not in _permissible(schema, "method_category"):
            self._fail(
                "method_category",
                f"{m['method_category']!r} is not a CLIF 2.1 method_category",
            )
        fluids, categories = (
            _permissible(schema, "fluid_category"),
            _permissible(schema, "organism_category"),
        )
        groups = _permissible(schema, "organism_group")
        for key in ("fluids", "organisms", "groups_by_fluid", "not_cultures"):
            if not isinstance(m[key], dict) or not m[key]:
                self._fail(key, "must be a non-empty map")
        for site, fluid in m["fluids"].items():
            if not isinstance(site, str) or fluid not in fluids:
                self._fail(
                    "fluids", f"{site!r}: {fluid!r} is not a CLIF 2.1 fluid_category"
                )
        for organism, pair in m["organisms"].items():
            if (
                not isinstance(organism, str)
                or not isinstance(pair, list)
                or len(pair) != 2
            ):
                self._fail(
                    "organisms",
                    f"{organism!r} must map to [organism_category, organism_group]",
                )
            category, group = pair
            if category is not None and category not in categories:
                self._fail(
                    "organisms",
                    f"{organism!r}: {category!r} is not a CLIF 2.1 organism_category",
                )
            if group not in groups:
                self._fail(
                    "organisms",
                    f"{organism!r}: {group!r} is not a CLIF 2.1 organism_group",
                )
        for organism, by_fluid in m["groups_by_fluid"].items():  # MB-7
            if organism not in m["organisms"]:
                self._fail(
                    "groups_by_fluid", f"{organism!r} is not listed under organisms"
                )
            if not isinstance(by_fluid, dict) or not by_fluid:
                self._fail(
                    "groups_by_fluid",
                    f"{organism!r} must map fluid categories to organism groups",
                )
            for fluid, group in by_fluid.items():
                if fluid not in fluids or group not in groups:
                    self._fail(
                        "groups_by_fluid",
                        f"{organism!r}: {fluid!r} -> {group!r} must map a CLIF 2.1 "
                        "fluid_category to a CLIF 2.1 organism_group",
                    )
        for organism, sites in m["not_cultures"].items():
            if organism not in m["organisms"]:
                self._fail(
                    "not_cultures", f"{organism!r} is not listed under organisms"
                )
            if (
                not isinstance(sites, list)
                or not sites
                or any(s not in m["fluids"] for s in sites)
            ):
                self._fail(
                    "not_cultures", f"{organism!r} must list culture sites from fluids"
                )

    def isolates(self) -> pl.LazyFrame:
        """microLab rows that are culture results, with their CLIF categories and organism_id (MB-2, MB-3).

        One row per microLab row, so the antibiotic columns stay available to microbiology_susceptibility.
        Unlisted culture sites and organisms raise (replace_strict).
        """
        m = self.mapping
        not_cultures = pl.DataFrame(
            [(o, s) for o, sites in m["not_cultures"].items() for s in sites],
            schema={"organism": pl.String, "culturesite": pl.String},
            orient="row",
        ).lazy()
        by_fluid = pl.DataFrame(
            [
                (o, f, g)
                for o, fl in m["groups_by_fluid"].items()
                for f, g in fl.items()
            ],
            schema={
                "organism": pl.String,
                "fluid_category": pl.String,
                "_group": pl.String,
            },
            orient="row",
        ).lazy()
        organism = pl.col("organism")
        return (
            self.scan("microLab")
            .join(
                not_cultures, on=["organism", "culturesite"], how="anti"
            )  # MB-8: urinary antigen tests
            .join(self.stays(), on=STAY, how="inner")
            .with_columns(
                offset_to_dttm("culturetakenoffset").alias("collect_dttm"),  # MB-4
                pl.col("culturesite")
                .replace_strict(m["fluids"], return_dtype=pl.String)
                .alias("fluid_category"),
                organism.replace_strict(
                    {k: v[0] for k, v in m["organisms"].items()}, return_dtype=pl.String
                ).alias("organism_category"),
                organism.replace_strict(
                    {k: v[1] for k, v in m["organisms"].items()}, return_dtype=pl.String
                ).alias("organism_group"),
            )
            # MB-7: in the listed fluid categories, the organism's group is replaced
            .join(by_fluid, on=["organism", "fluid_category"], how="left")
            .with_columns(
                pl.coalesce("_group", "organism_group").alias("organism_group")
            )
            .drop("_group")
            .with_columns(
                pl.col("microlabid")
                .min()
                .over(KEY)
                .cast(pl.String)
                .alias("organism_id")
            )  # MB-3
        )

    def transform(self) -> pl.LazyFrame:
        return (
            self.isolates()
            .group_by(*KEY, "organism_id", "patient_id")  # both are constant within KEY
            .agg(
                pl.col("culturesite").unique().sort().str.join("; ").alias("fluid_name")
            )
            .with_columns(
                pl.lit(self.mapping["method_category"]).alias("method_category")
            )
            .sort(KEY, nulls_last=True)
        )
