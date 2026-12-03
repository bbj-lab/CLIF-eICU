"""CLIF crrt_therapy: documented continuous renal replacement therapy and its mode.

eICU documents that CVVH or CVVHD is in use (treatment entries), never the machine settings, so the flow and
fluid-rate columns stay null. See mappings/crrt_therapy.yaml and DECISIONS.md CR-1 ... CR-7.
"""

import polars as pl

from clif_etl.conform import load_schema
from clif_etl.timeline import offset_to_dttm
from clif_etl.transformers.base import BaseTransformer

STAY = "patientunitstayid"
KEY = ["hospitalization_id", "recorded_dttm", "crrt_mode_category"]


class CrrtTherapyTransformer(BaseTransformer):
    """One row per hospitalization, minute and mode (CR-6)."""

    name = "crrt_therapy"
    sources = ("treatment",)

    def __init__(self, config):
        super().__init__(config)
        m = self.mapping
        self.require_keys(m, {"treatments"})
        modes = set(
            next(
                c
                for c in load_schema(self.name)["columns"]
                if c["name"] == "crrt_mode_category"
            )["permissible_values"]
        )
        strings = m["treatments"]
        if not isinstance(strings, dict) or not strings:
            raise ValueError(
                "crrt_therapy.yaml treatments: must map treatment strings to CRRT modes"
            )
        for text, mode in strings.items():
            if not isinstance(text, str) or not text:
                raise ValueError(
                    f"crrt_therapy.yaml treatments: {text!r} is not a treatment string"
                )
            if mode not in modes:
                raise ValueError(
                    f"crrt_therapy.yaml treatments: {mode!r} is not a CLIF 2.1 crrt_mode_category"
                )

    def transform(self) -> pl.LazyFrame:
        lookup = pl.DataFrame(
            list(self.mapping["treatments"].items()),
            schema={"treatmentstring": pl.String, "crrt_mode_category": pl.String},
            orient="row",
        ).lazy()
        return (
            self.scan("treatment")
            .join(lookup, on="treatmentstring", how="inner")  # CR-2: exact strings
            .join(self.stays(), on=STAY, how="inner")
            .select(
                "hospitalization_id",
                offset_to_dttm("treatmentoffset").alias(
                    "recorded_dttm"
                ),  # CR-6: when the entry was made
                pl.col("treatmentstring").alias("crrt_mode_name"),
                "crrt_mode_category",
            )
            .group_by(
                KEY
            )  # CR-6: repeated entries are one row; both modes in one minute are two
            .agg(pl.col("crrt_mode_name").unique().sort().str.join("; "))
            .sort(KEY)
        )
