"""CLIF position from charted body positions and prone-positioning treatment entries.

Sources: nurseCare "Activity" and "Treatments", respiratoryCharting "Patient Position" and, optionally,
the treatment "prone position". See mappings/position.yaml and DECISIONS.md PO-1 ... PO-8.
"""

import polars as pl

from clif_etl.timeline import offset_to_dttm
from clif_etl.transformers.base import BaseTransformer

STAY, OFFSET = "patientunitstayid", "_offset"
CATEGORIES = {"prone", "not_prone"}


def _lookup(rows: list[tuple], columns: list[str]) -> pl.LazyFrame:
    """A YAML map as a join table: one row per entry (YAML keys are unique, so joins cannot multiply rows)."""
    return pl.DataFrame(
        rows, schema={c: pl.String for c in columns}, orient="row"
    ).lazy()


class PositionTransformer(BaseTransformer):
    """One row per hospitalization and minute; prone if any value charted then is prone (PO-6)."""

    name = "position"

    def __init__(self, config):
        super().__init__(config)
        m = self.mapping
        self.require_keys(m, {"nurse_care", "respiratory_charting", "treatment"})
        self.require_keys(m["treatment"], {"enabled", "strings"}, "treatment")
        if not isinstance(m["treatment"]["enabled"], bool):
            raise ValueError("position.yaml treatment.enabled must be true or false")
        maps = [
            *m["nurse_care"].values(),
            *m["respiratory_charting"].values(),
            m["treatment"]["strings"],
        ]
        bad = {c for values in maps for c in values.values()} - CATEGORIES
        if bad:
            raise ValueError(
                f"position.yaml: categories not in CLIF 2.1: {sorted(bad, key=str)}"
            )
        self.use_treatment = m["treatment"]["enabled"]
        self.sources = (
            "nurseCare",
            "respiratoryCharting",
            *(("treatment",) if self.use_treatment else ()),
        )

    def _flowsheet(
        self, table: str, label: str, value: str, offset: str, section: dict
    ) -> pl.LazyFrame:
        """Rows whose (label, value) is listed in the YAML section, timed at the column time (PO-4)."""
        lookup = _lookup(
            [(lab, v, c) for lab, values in section.items() for v, c in values.items()],
            [label, value, "position_category"],
        )
        return (
            self.scan(table)
            .filter(pl.col(label).is_in(list(section)))
            .select(STAY, pl.col(offset).alias(OFFSET), label, value)
            .join(lookup, on=[label, value], how="inner")  # PO-8: exact match
            .select(
                STAY, OFFSET, pl.col(value).alias("position_name"), "position_category"
            )
        )

    def transform(self) -> pl.LazyFrame:
        m = self.mapping
        parts = [
            self._flowsheet(
                "nurseCare",
                "celllabel",
                "cellattributevalue",
                "nursecareoffset",
                m["nurse_care"],
            ),
            self._flowsheet(
                "respiratoryCharting",
                "respchartvaluelabel",
                "respchartvalue",
                "respchartoffset",
                m["respiratory_charting"],
            ),
        ]
        if (
            self.use_treatment
        ):  # PO-5: a prone-positioning entry, at the time it was entered
            strings = m["treatment"]["strings"]
            parts.append(
                self.scan("treatment")
                .filter(pl.col("treatmentstring").is_in(list(strings)))
                .select(
                    STAY, pl.col("treatmentoffset").alias(OFFSET), "treatmentstring"
                )
                .join(
                    _lookup(
                        list(strings.items()), ["treatmentstring", "position_category"]
                    ),
                    on="treatmentstring",
                    how="inner",
                )
                .select(
                    STAY,
                    OFFSET,
                    pl.col("treatmentstring").alias("position_name"),
                    "position_category",
                )
            )
        return (
            pl.concat(parts, how="vertical")
            .join(self.stays(), on=STAY, how="inner")
            .with_columns(offset_to_dttm(OFFSET).alias("recorded_dttm"))
            # PO-6: one row per hospitalization and minute; prone takes precedence; names sorted (G-5).
            .group_by("hospitalization_id", "recorded_dttm")
            .agg(
                (pl.col("position_category") == "prone").any().alias("_prone"),
                pl.col("position_name").unique().sort().str.join("; "),
            )
            .select(
                "hospitalization_id",
                "recorded_dttm",
                "position_name",
                pl.when(pl.col("_prone"))
                .then(pl.lit("prone"))
                .otherwise(pl.lit("not_prone"))
                .alias("position_category"),
            )
            .sort("hospitalization_id", "recorded_dttm")
        )
