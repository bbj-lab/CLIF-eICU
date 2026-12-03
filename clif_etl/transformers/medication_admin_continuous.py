"""CLIF medication_admin_continuous from the rates charted on eICU's infusion flowsheet (infusionDrug).

drugname -> med_category by exact name lists; med_dose_unit from the trailing parentheses of
drugname; med_dose from drugrate. See mappings/medication_admin_continuous.yaml and DECISIONS.md
MC-1 ... MC-21.
"""

import polars as pl

from clif_etl.conform import load_schema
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
        self.require_keys(m, {"dose_units", "off_rates", "medications"})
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
        where: dict[str, str] = {}
        for cat, spec in m["medications"].items():
            self.require_keys(spec, {"group", "units", "names"}, f"medications.{cat}")
            if cat not in categories or cat not in groups:
                raise ValueError(
                    f"{self.name}.yaml: {cat!r} is not a CLIF 2.1 med_category"
                )
            allowed = groups[cat] if isinstance(groups[cat], list) else [groups[cat]]
            if spec["group"] not in allowed:  # MC-16: the schema fixes the group
                raise ValueError(
                    f"{self.name}.yaml medications.{cat}: group {spec['group']!r}, "
                    f"but CLIF 2.1 says {groups[cat]!r}"
                )
            if not (_strings(spec["units"]) and _strings(spec["names"])):
                raise ValueError(
                    f"{self.name}.yaml medications.{cat}: units and names must be lists of texts"
                )
            if set(spec["units"]) - dose_units:
                raise ValueError(
                    f"{self.name}.yaml medications.{cat}: units not in dose_units: "
                    f"{sorted(set(spec['units']) - dose_units)}"
                )
            for drugname in spec["names"]:  # MC-2: each name under exactly one category
                if drugname in where:
                    raise ValueError(
                        f"{self.name}.yaml: {drugname!r} is listed under {where[drugname]} and {cat}"
                    )
                where[drugname] = cat

    def transform(self) -> pl.LazyFrame:
        m = self.mapping
        meds = m["medications"]
        names = _frame(
            [(n, c, s["group"]) for c, s in meds.items() for n in s["names"]],
            ["drugname", "med_category", "med_group"],
        )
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
            )  # MC-2 ... MC-5, MC-18: listed names only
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
