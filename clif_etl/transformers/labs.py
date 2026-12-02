import polars as pl

from clif_etl.conform import load_schema
from clif_etl.timeline import offset_to_dttm
from clif_etl.transformers.base import BaseTransformer

DRAW = ["patientunitstayid", "labname", "labresultoffset"]
ANY_UNIT = "*"
UNIT_SCHEMA = {"labname": pl.String, "_unit": pl.String, "lab_category": pl.String, "_factor": pl.Float64,
               "_below": pl.Float64, "_below_factor": pl.Float64}


def normalize_unit(col: str) -> pl.Expr:
    """Reported unit as compared with the YAML: lower case, trimmed, inner spaces collapsed."""
    return pl.col(col).fill_null("").str.strip_chars().str.to_lowercase().str.replace_all(r"\s+", " ")


def reported_number(col: str) -> pl.Expr:
    """The number in a reported result: '1.17' -> 1.17, '<0.01' -> 0.01, 'see note' -> null."""
    return pl.col(col).str.replace_all(",", "").str.extract(r"([-+]?\d*\.?\d+)", 1).cast(pl.Float64, strict=False)


def unit_table(items: list[dict]) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Expand the YAML lab list into (labname, reported unit) rows and labname-wide ("*") rows."""
    explicit, any_unit = [], []
    for it in items:
        for unit, factor in it["units"].items():
            row = {"labname": it["labname"], "_unit": str(unit), "lab_category": it["lab_category"],
                   "_factor": float(factor), "_below": it.get("below"), "_below_factor": it.get("below_factor")}
            (any_unit if unit == ANY_UNIT else explicit).append(row)
    explicit_df = pl.DataFrame(explicit, schema=UNIT_SCHEMA)
    any_df = pl.DataFrame(any_unit, schema=UNIT_SCHEMA).drop("_unit")
    dup = explicit_df.group_by("labname", "_unit").len().filter(pl.col("len") > 1)
    if dup.height:
        raise ValueError(f"labs.yaml lists a reported unit twice for: {dup.rows()}")
    both = set(any_df["labname"]) & set(explicit_df["labname"])
    if both or any_df["labname"].is_duplicated().any():
        raise ValueError(f"labs.yaml: a '*' unit must be the only entry for its lab: {sorted(both)}")
    return explicit_df, any_df


class LabsTransformer(BaseTransformer):
    """CLIF labs from the eICU lab table (see mappings/labs.yaml and DECISIONS.md L-1 ... L-12)."""

    name = "labs"
    sources = ("lab",)

    def transform(self) -> pl.LazyFrame:
        m = self.mapping
        explicit, any_unit = unit_table(m["labs"])
        names = sorted(set(explicit["labname"]) | set(any_unit["labname"]))

        lab = (
            self.scan("lab")
            .filter(pl.col("labname").is_in(names))
            .select(*DRAW, "labresultrevisedoffset", "labresult", "labresulttext",
                    normalize_unit("labmeasurenameinterface").alias("_unit"))
        )
        # L-2: rows of one draw entered at the same revision time must agree; if they do not,
        # that revision is dropped. Of the remaining revisions, the latest one is kept.
        revisions = (
            lab.group_by(*DRAW, "labresultrevisedoffset")
            .agg(
                pl.col("labresulttext").first(),
                pl.col("_unit").first(),
                (pl.col("labresult").n_unique() + pl.col("labresulttext").n_unique()
                 + pl.col("_unit").n_unique()).alias("_distinct"),
            )
            .filter(pl.col("_distinct") == 3)
        )
        latest = revisions.group_by(DRAW).agg(pl.all().sort_by("labresultrevisedoffset").last())

        # L-3: convert from the reported unit; unlisted units drop out in the inner joins.
        mapped = pl.concat([
            latest.join(explicit.lazy(), on=["labname", "_unit"], how="inner"),
            latest.join(any_unit.lazy(), on="labname", how="inner"),
        ], how="diagonal")
        value = reported_number("labresulttext")
        converted = (
            pl.when(pl.col("_below").is_not_null() & (value < pl.col("_below")))
            .then(value * pl.col("_below_factor"))
            .otherwise(value * pl.col("_factor"))
        )
        ref_units = load_schema("labs")["lab_reference_units"]
        collected = offset_to_dttm("labresultoffset")
        return (
            mapped.join(self.stays(), on="patientunitstayid", how="inner")
            .select(
                "hospitalization_id",
                collected.alias("lab_order_dttm"),  # L-1: eICU has no order time
                collected.alias("lab_collect_dttm"),
                offset_to_dttm(pl.max_horizontal("labresultoffset", "labresultrevisedoffset")).alias("lab_result_dttm"),
                pl.col("lab_category").replace_strict(m["order_category"], return_dtype=pl.String)
                .alias("lab_order_category"),
                pl.col("labname").alias("lab_name"),
                "lab_category",
                pl.col("labresulttext").str.strip_chars().alias("lab_value"),
                converted.alias("lab_value_numeric"),
                pl.col("lab_category").replace_strict(ref_units, return_dtype=pl.String).alias("reference_unit"),
                pl.lit(m["specimen_category"]).alias("lab_specimen_category"),
            )
            .filter(pl.col("lab_value").is_not_null())
        )
