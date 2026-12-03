import polars as pl

from clif_etl.timeline import offset_to_dttm
from clif_etl.transformers.base import BaseTransformer

KEY = ["hospitalization_id", "in_dttm"]  # clifpy's composite key


class AdtTransformer(BaseTransformer):
    """One ADT row per ICU unit stay (eICU records no ward, ED or OR locations).

    A-3: of unit stays of one hospitalization that start in the same minute, only the longest is kept.
    """

    name = "adt"
    sources = ("hospital",)

    def transform(self) -> pl.LazyFrame:
        m = self.mapping
        p = self.scan("patient").select("patientunitstayid", "hospitalid", "unittype", "unitdischargeoffset")
        hospitals = self.scan("hospital").select(
            "hospitalid", pl.col("teachingstatus").cast(pl.String).alias("_teaching"),
        )
        lf = (
            self.stays()
            .join(p, on="patientunitstayid", how="inner")
            .join(hospitals, on="hospitalid", how="left")
        )
        rows = lf.select(
            "hospitalization_id",
            pl.col("hospitalid").cast(pl.String).alias("hospital_id"),
            self.value_map("hospital_type", "_teaching").alias("hospital_type"),
            offset_to_dttm(pl.lit(0)).alias("in_dttm"),  # offset 0 = this unit stay's admission
            offset_to_dttm("unitdischargeoffset").alias("out_dttm"),
            pl.col("unittype").alias("location_name"),
            pl.lit(m["location_category"]).alias("location_category"),
            self.value_map("location_type", "unittype").alias("location_type"),
            pl.col("unitdischargeoffset").alias("_length"),  # minutes from unit admission to unit discharge
            "unitvisitnumber",
            "patientunitstayid",
        )
        # A-3: one row per (hospitalization_id, in_dttm): the longest unit stay, then the lowest
        # unitvisitnumber and patientunitstayid (G-5).
        return (
            rows.sort(*KEY, "_length", "unitvisitnumber", "patientunitstayid",
                      descending=[False, False, True, False, False], nulls_last=True)
            .unique(subset=KEY, keep="first", maintain_order=True)
            .drop("_length", "unitvisitnumber", "patientunitstayid")
        )
