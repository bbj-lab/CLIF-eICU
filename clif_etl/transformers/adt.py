import polars as pl

from clif_etl.timeline import offset_to_dttm
from clif_etl.transformers.base import BaseTransformer

KEY = ["hospitalization_id", "in_dttm"]  # clifpy's composite key
LOCATION = [
    "hospital_id",
    "hospital_type",
    "location_name",
    "location_category",
    "location_type",
]


class AdtTransformer(BaseTransformer):
    """ICU unit stays as ADT rows (eICU records no ward, ED or OR locations).

    A-3: zero-length unit stays are dropped, and of unit stays of one hospitalization that start in the
    same minute only the longest is kept. A-5: consecutive unit stays in the same location are merged.
    """

    name = "adt"
    sources = ("hospital",)

    def transform(self) -> pl.LazyFrame:
        m = self.mapping
        p = self.scan("patient").select(
            "patientunitstayid", "hospitalid", "unittype", "unitdischargeoffset"
        )
        hospitals = self.scan("hospital").select(
            "hospitalid",
            pl.col("teachingstatus").cast(pl.String).alias("_teaching"),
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
            offset_to_dttm(pl.lit(0)).alias(
                "in_dttm"
            ),  # offset 0 = this unit stay's admission
            offset_to_dttm("unitdischargeoffset").alias("out_dttm"),
            pl.col("unittype").alias("location_name"),
            pl.lit(m["location_category"]).alias("location_category"),
            self.value_map("location_type", "unittype").alias("location_type"),
            pl.col("unitdischargeoffset").alias(
                "_length"
            ),  # minutes from unit admission to unit discharge
            "unitvisitnumber",
            "patientunitstayid",
        )
        # A-3: zero-length stays are dropped (ETL guide, step 4a). Then one row per (hospitalization_id,
        # in_dttm): the longest unit stay, then the lowest unitvisitnumber and patientunitstayid (G-5).
        stays = (
            rows.filter(
                pl.col("out_dttm").is_null() | (pl.col("out_dttm") != pl.col("in_dttm"))
            )
            .sort(
                *KEY,
                "_length",
                "unitvisitnumber",
                "patientunitstayid",
                descending=[False, False, True, False, False],
                nulls_last=True,
            )
            .unique(subset=KEY, keep="first", maintain_order=True)
            .drop("_length", "unitvisitnumber", "patientunitstayid")
        )
        return merge_consecutive(stays)


def merge_consecutive(stays: pl.LazyFrame) -> pl.LazyFrame:
    """A-5: merge a stay into the previous stay of its hospitalization if it starts at the minute that stay ends
    and every location column is the same (ETL guide, step 4c).

    Stays separated by a gap stay apart, because the patient was somewhere eICU does not record (A-1), and a
    stay that ends before it starts is never merged (H-5).
    """
    prev = lambda c: pl.col(c).shift(1).over("hospitalization_id")  # noqa: E731
    continues = (
        (pl.col("in_dttm") == prev("out_dttm"))
        & (pl.col("out_dttm") > pl.col("in_dttm"))
        & (prev("out_dttm") > prev("in_dttm"))
        & pl.all_horizontal([pl.col(c).eq_missing(prev(c)) for c in LOCATION])
    ).fill_null(False)
    return (
        stays.sort(*KEY)
        .with_columns((~continues).cum_sum().alias("_run"))
        .group_by("_run")
        .agg(
            pl.col("hospitalization_id").first(),
            *[pl.col(c).first() for c in LOCATION],  # equal within a run
            pl.col(
                "in_dttm"
            ).min(),  # in a run of several stays every stay ends after it starts, so these
            pl.col("out_dttm").max(),  # are its first start and its last end
        )
        .drop("_run")
        .sort(*KEY)  # KEY is unique, so the order is fully determined (G-9)
    )
