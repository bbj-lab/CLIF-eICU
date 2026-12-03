"""CLIF ecmo_mcs: documented presence of mechanical circulatory support devices.

eICU documents that a device is in use (treatment entries, operative notes, nursing assessment), never
its settings, so the measurement columns stay null. See mappings/ecmo_mcs.yaml and DECISIONS.md
EC-1 ... EC-8.
"""

import polars as pl

from clif_etl.timeline import offset_to_dttm
from clif_etl.transformers.base import BaseTransformer

STAY, OFFSET = "patientunitstayid", "_offset"


def _lookup(rows: list[tuple], key: str) -> pl.LazyFrame:
    """A YAML map as a join table: one row per (source value, device_category)."""
    return pl.DataFrame(
        rows, schema={key: pl.String, "device_category": pl.String}, orient="row"
    ).lazy()


def _normalised(col: str) -> pl.Expr:
    """Free text matched in lower case with runs of whitespace collapsed (EC-4)."""
    return pl.col(col).str.strip_chars().str.to_lowercase().str.replace_all(r"\s+", " ")


class EcmoMcsTransformer(BaseTransformer):
    """One row per hospitalization, minute and device (EC-6)."""

    name = "ecmo_mcs"
    sources = ("treatment", "note", "nurseAssessment")

    def __init__(self, config):
        super().__init__(config)
        m = self.mapping
        self.require_keys(m, {"mcs_group", "treatment", "note", "nurse_assessment"})
        self.require_keys(
            m["nurse_assessment"],
            {"celllabel", "cellattribute", "values"},
            "nurse_assessment",
        )
        used = {
            *m["treatment"].values(),
            *m["note"].values(),
            *(c for cats in m["nurse_assessment"]["values"].values() for c in cats),
        }
        if used - set(m["mcs_group"]):
            raise ValueError(
                f"ecmo_mcs.yaml: device categories without an mcs_group: {sorted(used - set(m['mcs_group']))}"
            )

    def transform(self) -> pl.LazyFrame:
        m = self.mapping
        na = m["nurse_assessment"]
        parts = [
            # EC-3: treatment at its entry time; note at its date of service; assessment at its column time.
            self.scan("treatment")
            .filter(pl.col("treatmentstring").is_in(list(m["treatment"])))
            .join(
                _lookup(list(m["treatment"].items()), "treatmentstring"),
                on="treatmentstring",
                how="inner",
            )
            .select(
                STAY,
                pl.col("treatmentoffset").alias(OFFSET),
                pl.col("treatmentstring").alias("device_name"),
                "device_category",
            ),
            self.scan("note")
            .filter(pl.col("notepath").is_in(list(m["note"])))
            .join(
                _lookup(list(m["note"].items()), "notepath"), on="notepath", how="inner"
            )
            .select(
                STAY,
                pl.col("noteoffset").alias(OFFSET),
                pl.col("notepath").alias("device_name"),
                "device_category",
            ),
            self.scan("nurseAssessment")
            .filter(
                (pl.col("celllabel") == na["celllabel"])
                & (pl.col("cellattribute") == na["cellattribute"])
            )
            .with_columns(_normalised("cellattributevalue").alias("_value"))
            .join(
                _lookup(
                    [(v, c) for v, cats in na["values"].items() for c in cats], "_value"
                ),
                on="_value",
                how="inner",
            )
            .select(
                STAY,
                pl.col("nurseassessoffset").alias(OFFSET),
                pl.col("cellattributevalue").str.strip_chars().alias("device_name"),
                "device_category",
            ),
        ]
        return (
            pl.concat(parts, how="vertical")
            .join(self.stays(), on=STAY, how="inner")
            .with_columns(offset_to_dttm(OFFSET).alias("recorded_dttm"))
            # EC-6: merge the source strings documented for one device at one minute, sorted (G-5).
            .group_by("hospitalization_id", "recorded_dttm", "device_category")
            .agg(pl.col("device_name").unique().sort().str.join("; "))
            .select(
                "hospitalization_id",
                "recorded_dttm",
                "device_name",
                "device_category",
                pl.col("device_category")
                .replace_strict(m["mcs_group"], return_dtype=pl.String)
                .alias("mcs_group"),
            )
            .sort("hospitalization_id", "recorded_dttm", "device_category")
        )
