"""CLIF medication_admin_continuous from the rates charted on eICU's infusion flowsheet (infusionDrug).

drugname -> med_category by the patterns in the YAML; med_dose_unit from the trailing parentheses of
drugname; med_dose from drugrate. See mappings/medication_admin_continuous.yaml and DECISIONS.md
MC-1 ... MC-21.
"""

import re
from typing import NamedTuple

import polars as pl

from clif_etl.conform import load_schema
from clif_etl.name_patterns import (
    collapse,
    compile_groups,
    compile_patterns,
    first_group_match,
    first_match,
)
from clif_etl.timeline import offset_to_dttm
from clif_etl.transformers.base import BaseTransformer

STAY = "patientunitstayid"
UNIT_IN_NAME = (
    r"\(([^()]*)\)\s*$"  # MC-6: the text in the trailing parentheses, e.g. "mcg/kg/min"
)
KEY = [
    "hospitalization_id",
    "admin_dttm",
    "med_category",
    "mar_action_category",
]  # clifpy's composite key
TOP_KEYS = {"dose_units", "off_rates", "exceptions", "exclude", "medications", "fluids"}
# MC-3: a base fluid is classified by the components its name mentions, not by category patterns.
FLUID_COMPONENTS = (
    "dextrose",
    "sodium_chloride",
    "lactated_ringers_solution",
    "plasma_lyte",
)
DEXTROSE_BY_STRENGTH = {"5": "dextrose_5_water", "10": "dextrose_10_water"}
DEXTROSE_OTHER = "dextrose_other"  # any other strength, or dextrose with another fluid
FLUID_CATEGORIES = {
    *FLUID_COMPONENTS[1:],
    *DEXTROSE_BY_STRENGTH.values(),
    DEXTROSE_OTHER,
}


def base_name(drugname: str) -> str:
    """MC-2: a drugname as the patterns see it: without the trailing "(unit)", in lower case, spaces collapsed."""
    return collapse(re.sub(UNIT_IN_NAME, "", drugname))


class Match(NamedTuple):
    """How a drugname was classified (MC-2).

    `category` is None if the name is not mapped. `step` is the step that decided: exception, exclude,
    medication, fluid or unmatched. `rules` are the (YAML section, pattern) pairs that decided, e.g.
    ("exclude.bolus", "bolus") or ("medications.heparin", "heparin"); for an exception the pattern is
    the name itself. An unmatched name lists the fluid components it mentions, if any.
    """

    category: str | None
    step: str
    rules: tuple[tuple[str, str], ...] = ()


def _strings(value) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def _frame(rows: list[tuple], columns: list[str]) -> pl.LazyFrame:
    return pl.DataFrame(
        rows, schema={c: pl.String for c in columns}, orient="row"
    ).lazy()


class MedicationAdminContinuousTransformer(BaseTransformer):
    """One row per charted rate; at most one per hospitalization, minute, category and action (MC-14)."""

    name = "medication_admin_continuous"
    sources = ("infusionDrug",)

    def __init__(self, config):
        super().__init__(config)
        m = self.mapping
        self.require_keys(m, TOP_KEYS)
        if not (
            isinstance(m["dose_units"], dict)
            and _strings([*m["dose_units"], *m["dose_units"].values()])
        ):
            raise ValueError(
                f"{self.name}.yaml dose_units: must map eICU unit text to a med_dose_unit"
            )
        if not _strings(m["off_rates"]):
            raise ValueError(f"{self.name}.yaml off_rates: must be a list of texts")
        schema = load_schema(self.name)
        categories = next(c for c in schema["columns"] if c["name"] == "med_category")[
            "permissible_values"
        ]
        groups = schema["med_category_to_group_mapping"]
        dose_units = set(m["dose_units"].values())
        self.patterns = {}
        for cat, spec in m["medications"].items():
            where = f"{self.name}.yaml medications.{cat}"
            self.require_keys(
                spec, {"group", "units", "patterns"}, f"medications.{cat}"
            )
            if cat not in categories or cat not in groups:
                raise ValueError(
                    f"{self.name}.yaml: {cat!r} is not a CLIF 2.1 med_category"
                )
            allowed = groups[cat] if isinstance(groups[cat], list) else [groups[cat]]
            if spec["group"] not in allowed:  # MC-16: the schema fixes the group
                raise ValueError(
                    f"{where}: group {spec['group']!r}, but CLIF 2.1 says {groups[cat]!r}"
                )
            if not _strings(spec["units"]):
                raise ValueError(f"{where}: units must be a list of texts")
            if set(spec["units"]) - dose_units:
                raise ValueError(
                    f"{where}: units not in dose_units: "
                    f"{sorted(set(spec['units']) - dose_units)}"
                )
            # MC-3: base fluids come from `fluids`, every other category from its own patterns
            fluid = cat in FLUID_CATEGORIES
            patterns = compile_patterns(spec["patterns"], where, allow_empty=fluid)
            if fluid and patterns:
                raise ValueError(
                    f"{where}: a base fluid is matched by `fluids`, not by patterns"
                )
            if not fluid:
                self.patterns[cat] = patterns
        missing = FLUID_CATEGORIES - set(m["medications"])
        if missing:
            raise ValueError(
                f"{self.name}.yaml medications: base fluid categories missing: {sorted(missing)}"
            )
        exceptions = m["exceptions"]
        if not (isinstance(exceptions, dict) and _strings(list(exceptions))):
            raise ValueError(
                f"{self.name}.yaml exceptions: must map names to categories"
            )
        for name, cat in exceptions.items():
            if name != collapse(name):
                raise ValueError(
                    f"{self.name}.yaml exceptions: {name!r} must be in lower case, spaces collapsed"
                )
            if cat is not None and cat not in m["medications"]:
                raise ValueError(
                    f"{self.name}.yaml exceptions: {name!r} maps to {cat!r}, which is not under medications"
                )
        self.exclude = compile_groups(m["exclude"], f"{self.name}.yaml exclude")
        fluids = m["fluids"]
        self.require_keys(
            fluids, {"components", "dextrose_strength", "exclude"}, "fluids"
        )
        self.require_keys(
            fluids["components"], set(FLUID_COMPONENTS), "fluids.components"
        )
        self.components = {
            c: compile_patterns(
                fluids["components"][c], f"{self.name}.yaml fluids.components.{c}"
            )
            for c in FLUID_COMPONENTS
        }
        self.strength = compile_patterns(
            fluids["dextrose_strength"], f"{self.name}.yaml fluids.dextrose_strength"
        )
        for p, rx in self.strength:
            if rx.groups != 1:
                raise ValueError(
                    f"{self.name}.yaml fluids.dextrose_strength: {p!r} must capture the strength in one group"
                )
        self.fluid_exclude = compile_groups(
            fluids["exclude"], f"{self.name}.yaml fluids.exclude"
        )

    def classify(self, drugname: str) -> Match:
        """MC-2, MC-3: the YAML's steps, in order; the first that applies decides."""
        name = base_name(drugname)
        if name in self.mapping["exceptions"]:  # 1. names decided one by one
            return Match(
                self.mapping["exceptions"][name], "exception", (("exceptions", name),)
            )
        hit = first_group_match(self.exclude, name)  # 2. excluded by pattern
        if hit:
            reason, p = hit
            return Match(None, "exclude", ((f"exclude.{reason}", p),))
        found = {}  # 3. the categories whose patterns match
        for cat, patterns in self.patterns.items():
            p = first_match(patterns, name)
            if p is not None:
                found[cat] = p
        if len(found) > 1:
            raise ValueError(
                f"{self.name}.yaml: {drugname!r} matches the patterns of several categories {found}; "
                "list it under exceptions or narrow a pattern"
            )
        if found:
            ((cat, p),) = found.items()
            return Match(cat, "medication", ((f"medications.{cat}", p),))
        return self._fluid(name)  # 4. base fluids

    def _fluid(self, name: str) -> Match:
        """MC-3: a name that mentions no medication is classified by the fluids it mentions."""
        hit = first_group_match(self.fluid_exclude, name)
        if hit:
            reason, p = hit
            return Match(None, "exclude", ((f"fluids.exclude.{reason}", p),))
        parts = {}
        for component, patterns in self.components.items():
            p = first_match(patterns, name)
            if p is not None:
                parts[component] = p
        rules = tuple((f"fluids.components.{c}", p) for c, p in parts.items())
        if "dextrose" in parts:
            if len(parts) > 1:
                return Match(DEXTROSE_OTHER, "fluid", rules)
            for p, rx in self.strength:
                found = rx.search(name)
                if found:
                    category = DEXTROSE_BY_STRENGTH.get(found.group(1), DEXTROSE_OTHER)
                    return Match(
                        category, "fluid", (*rules, ("fluids.dextrose_strength", p))
                    )
            return Match(None, "unmatched", rules)  # dextrose of no stated strength
        if len(parts) == 1:
            return Match(next(iter(parts)), "fluid", rules)
        # no fluid, or more than one besides dextrose
        return Match(None, "unmatched", rules)

    def transform(self) -> pl.LazyFrame:
        m = self.mapping
        meds = m["medications"]
        drugnames = (
            self.scan("infusionDrug")
            .select(pl.col("drugname").drop_nulls().unique())
            .collect()["drugname"]
        )
        rows = []
        for drugname in sorted(drugnames):  # MC-2: each distinct name once
            cat = self.classify(drugname).category
            if cat is not None:
                rows.append((drugname, cat, meds[cat]["group"]))
        names = _frame(rows, ["drugname", "med_category", "med_group"])
        units = _frame(list(m["dose_units"].items()), ["_unit", "med_dose_unit"])
        accepted = _frame(
            [(c, u) for c, s in meds.items() for u in s["units"]],
            ["med_category", "med_dose_unit"],
        )
        rate = pl.col("drugrate").str.strip_chars()
        running = pl.col("med_dose") > 0
        return (
            self.scan("infusionDrug")
            .select(STAY, "infusionoffset", "drugname", "drugrate")
            .join(
                names, on="drugname", how="inner"
            )  # MC-2 ... MC-5, MC-18: classified names only
            .with_columns(
                pl.col("drugname")
                .str.extract(UNIT_IN_NAME)
                .str.strip_chars()
                .alias("_unit")
            )
            .join(
                units, on="_unit", how="inner"
            )  # MC-6, MC-17: a rate unit in the name
            .join(
                accepted, on=["med_category", "med_dose_unit"], how="semi"
            )  # MC-7: unit screen
            # MC-8: OFF texts are a zero rate; other text, empty and negative rates are dropped.
            .with_columns(
                pl.when(
                    rate.str.to_lowercase().is_in([t.lower() for t in m["off_rates"]])
                )
                .then(pl.lit(0.0))
                .otherwise(rate.cast(pl.Float64, strict=False))
                .alias("med_dose")
            )
            .filter(pl.col("med_dose") >= 0)
            .join(self.stays(), on=STAY, how="inner")
            .select(
                "hospitalization_id",
                offset_to_dttm("infusionoffset").alias("admin_dttm"),  # MC-13
                pl.col("drugname").alias("med_name"),  # MC-15
                "med_category",
                "med_group",
                pl.lit("iv").alias("med_route_category"),  # MC-10
                "med_dose",
                "med_dose_unit",
                # MC-9: a charted rate is a verification; a zero rate a stop.
                pl.when(running)
                .then(pl.lit("verify"))
                .otherwise(pl.lit("stop"))
                .alias("mar_action_category"),
                pl.when(running)
                .then(pl.lit("administered"))
                .otherwise(pl.lit("not_administered"))
                .alias("mar_action_group"),
            )
            # MC-14: one row per key, preferring a dose unit over ml/hr, then the unit name, the higher
            # dose and the name. Rows that tie on all of these are identical, so the choice is
            # independent of input order (G-5).
            .group_by(KEY)
            .agg(
                pl.all()
                .sort_by(
                    [
                        pl.col("med_dose_unit") == "ml/hr",
                        "med_dose_unit",
                        "med_dose",
                        "med_name",
                    ],
                    descending=[False, False, True, False],
                )
                .first()
            )
            .sort(KEY)
        )
