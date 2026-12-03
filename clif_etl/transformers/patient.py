import polars as pl

from clif_etl.timeline import offset_to_dttm
from clif_etl.transformers.base import BaseTransformer, blank_to_null

# Deterministic order of a patient's unit stays when picking one value per patient.
STAY_ORDER = ["hospitaldischargeyear", "unitvisitnumber", "patientunitstayid"]


def _first(column: str, informative: list[str] | None = None) -> pl.Expr:
    """First non-null value in STAY_ORDER, optionally restricted to informative values."""
    expr = pl.col(column)
    if informative:
        expr = pl.when(pl.col(column).is_in(informative)).then(pl.col(column))
    return expr.sort_by(STAY_ORDER).drop_nulls().first()


class PatientTransformer(BaseTransformer):
    name = "patient"

    def transform(self) -> pl.LazyFrame:
        m = self.mapping
        p = self.scan("patient").select(
            "patientunitstayid",
            blank_to_null("gender").alias("gender"),  # G-8: an empty value is missing
            blank_to_null("ethnicity").alias("ethnicity"),
            "hospitaldischargeyear",
            "hospitaldischargestatus",
            "hospitaldischargeoffset",
        )
        died = pl.col("hospitaldischargestatus") == m["death_status"]
        per_patient = (
            self.stays()
            .join(p, on="patientunitstayid", how="inner")
            .group_by("patient_id")
            .agg(
                pl.coalesce(
                    _first("gender", m["sex_informative"]), _first("gender")
                ).alias("sex_name"),
                pl.coalesce(
                    _first("ethnicity", m["race_informative"]), _first("ethnicity")
                ).alias("race_name"),
                # In-hospital death only: the discharge time of a hospital stay that ended in death.
                pl.when(died)
                .then(offset_to_dttm("hospitaldischargeoffset"))
                .max()
                .alias("death_dttm"),
            )
        )
        return per_patient.with_columns(
            self.value_map("sex_category", "sex_name").alias("sex_category"),
            self.value_map("race_category", "race_name").alias("race_category"),
            pl.col("race_name").alias("ethnicity_name"),
            self.value_map("ethnicity_category", "race_name").alias(
                "ethnicity_category"
            ),
            pl.lit(m["language_category"]).alias("language_category"),
        ).sort("patient_id")
