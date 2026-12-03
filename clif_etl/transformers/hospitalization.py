import polars as pl

from clif_etl.timeline import HOSP_ADMIT, offset_to_dttm
from clif_etl.transformers.base import BaseTransformer, blank_to_null


class HospitalizationTransformer(BaseTransformer):
    name = "hospitalization"
    sources = ("apachePredVar",)

    def transform(self) -> pl.LazyFrame:
        m = self.mapping
        p = self.scan("patient").select(
            "patientunitstayid",
            "age",
            blank_to_null("hospitaladmitsource").alias(
                "hospitaladmitsource"
            ),  # G-8: an empty value is missing
            blank_to_null("hospitaldischargelocation").alias(
                "hospitaldischargelocation"
            ),
            "hospitaldischargeoffset",
        )
        elective = self.scan("apachePredVar").select(
            "patientunitstayid",
            pl.col("electivesurgery").cast(pl.Int64, strict=False).alias("_elective"),
        )
        # Hospital-level fields agree across a hospital stay's unit stays; take the first unit stay.
        first_stay = (
            self.stays()
            .join(p, on="patientunitstayid", how="inner")
            .join(elective, on="patientunitstayid", how="left")
            .group_by("hospitalization_id")
            .agg(pl.all().sort_by("unitvisitnumber", "patientunitstayid").first())
        )

        age = pl.col("age").cast(pl.String).str.strip_chars()
        age_at_admission = (
            pl.when(age == "> 89")
            .then(pl.lit(m["age_over_89"]))
            .otherwise(age.cast(pl.Int64, strict=False))
        )
        admission_type = self.value_map(
            "admission_type_category", "hospitaladmitsource"
        )
        if m.get("elective_surgery_overrides"):
            admission_type = (
                pl.when(pl.col("_elective") == 1)
                .then(pl.lit("elective"))
                .otherwise(admission_type)
            )

        return first_stay.select(
            "patient_id",
            "hospitalization_id",
            pl.col(HOSP_ADMIT).alias("admission_dttm"),
            offset_to_dttm("hospitaldischargeoffset").alias("discharge_dttm"),
            age_at_admission.alias("age_at_admission"),
            pl.col("hospitaladmitsource").alias("admission_type_name"),
            admission_type.alias("admission_type_category"),
            pl.col("hospitaldischargelocation").alias("discharge_name"),
            self.value_map("discharge_category", "hospitaldischargelocation").alias(
                "discharge_category"
            ),
        ).sort("hospitalization_id")
