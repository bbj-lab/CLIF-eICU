import polars as pl

from clif_etl.conform import load_schema
from clif_etl.timeline import offset_to_dttm
from clif_etl.transformers.base import BaseTransformer, blank_to_null, sort_distinct

DRAW = ["patientunitstayid", "labname", "labresultoffset"]
ANY_UNIT = "*"
UNIT_SCHEMA = {
    "labname": pl.String,
    "_unit": pl.String,
    "lab_category": pl.String,
    "_factor": pl.Float64,
    "_below": pl.Float64,
    "_below_factor": pl.Float64,
}


def normalize_unit(col: str) -> pl.Expr:
    """Reported unit as compared with the YAML: lower case, trimmed, inner spaces collapsed."""
    return (
        pl.col(col)
        .fill_null("")
        .str.strip_chars()
        .str.to_lowercase()
        .str.replace_all(r"\s+", " ")
    )


def reported_number(col: str) -> pl.Expr:
    """The number in a reported result: '1.17' -> 1.17, '<0.01' -> 0.01, 'see note' -> null."""
    return (
        pl.col(col)
        .str.replace_all(",", "")
        .str.extract(r"([-+]?\d*\.?\d+)", 1)
        .cast(pl.Float64, strict=False)
    )


ITEM_KEYS = {"labname", "lab_category", "units"}
OPTIONAL_ITEM_KEYS = {"below", "below_factor", "not_drawn_with"}


def check_items(items: list[dict]) -> None:
    """G-6: each lab item has exactly the keys the transformer reads."""
    if not isinstance(items, list) or not items:
        raise ValueError("labs.yaml labs: must be a non-empty list")
    for i, it in enumerate(items):
        where = (
            f"labs.yaml labs[{i}] ({it.get('labname')!r})"
            if isinstance(it, dict)
            else f"labs.yaml labs[{i}]"
        )
        if not isinstance(it, dict):
            raise ValueError(f"{where}: must be a mapping")
        unknown, missing = set(it) - ITEM_KEYS - OPTIONAL_ITEM_KEYS, ITEM_KEYS - set(it)
        if unknown or missing:
            raise ValueError(
                f"{where}: unexpected keys {sorted(unknown, key=str)}, missing keys {sorted(missing)}"
            )
        if ("below" in it) != ("below_factor" in it):
            raise ValueError(f"{where}: `below` and `below_factor` go together")
        if "not_drawn_with" in it:
            others = it["not_drawn_with"]
            if (
                not isinstance(others, list)
                or not others
                or not all(
                    isinstance(o, str) and o and o != it["labname"] for o in others
                )
            ):
                raise ValueError(
                    f"{where}: not_drawn_with must be a non-empty list of other lab names"
                )
    blocked = [it["labname"] for it in items if "not_drawn_with" in it]
    shared = {
        name for name in blocked if sum(it["labname"] == name for it in items) > 1
    }
    if shared:
        raise ValueError(
            f"labs.yaml: not_drawn_with on a lab listed more than once: {sorted(shared)}"
        )


def unit_table(items: list[dict]) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Expand the YAML lab list into (labname, reported unit) rows and labname-wide ("*") rows."""
    check_items(items)
    explicit, any_unit = [], []
    for it in items:
        for unit, factor in it["units"].items():
            row = {
                "labname": it["labname"],
                "_unit": str(unit),
                "lab_category": it["lab_category"],
                "_factor": float(factor),
                "_below": it.get("below"),
                "_below_factor": it.get("below_factor"),
            }
            (any_unit if unit == ANY_UNIT else explicit).append(row)
    explicit_df = pl.DataFrame(explicit, schema=UNIT_SCHEMA)
    any_df = pl.DataFrame(any_unit, schema=UNIT_SCHEMA).drop("_unit")
    dup = explicit_df.group_by("labname", "_unit").len().filter(pl.col("len") > 1)
    if dup.height:
        raise ValueError(f"labs.yaml lists a reported unit twice for: {dup.rows()}")
    both = set(any_df["labname"]) & set(explicit_df["labname"])
    if both or any_df["labname"].is_duplicated().any():
        raise ValueError(
            f"labs.yaml: a '*' unit must be the only entry for its lab: {sorted(both)}"
        )
    return explicit_df, any_df


class LabsTransformer(BaseTransformer):
    """CLIF labs from the eICU lab table (see mappings/labs.yaml and DECISIONS.md L-1 ... L-13)."""

    name = "labs"
    sources = ("lab",)

    def transform(self) -> pl.LazyFrame:
        m = self.mapping
        self.require_keys(m, {"specimen_category", "order_category", "labs"})
        explicit, any_unit = unit_table(m["labs"])
        names = sorted(set(explicit["labname"]) | set(any_unit["labname"]))

        lab = (
            self.scan("lab")
            .filter(pl.col("labname").is_in(names))
            .select(
                *DRAW,
                "labresultrevisedoffset",
                "labresult",
                "labresulttext",
                normalize_unit("labmeasurenameinterface").alias("_unit"),
            )
        )
        # L-6: `not_drawn_with` drops a lab's draws when one of the listed labs was drawn in the same
        # unit stay at the same minute (Total CO2 with a blood gas).
        exclusions = [
            (it["labname"], other)
            for it in m["labs"]
            for other in it.get("not_drawn_with", [])
        ]
        if exclusions:
            pairs = pl.DataFrame(
                exclusions,
                schema={"labname": pl.String, "_other": pl.String},
                orient="row",
            ).lazy()
            others = (
                self.scan("lab")
                .filter(pl.col("labname").is_in(sorted({o for _, o in exclusions})))
                .select(
                    "patientunitstayid",
                    pl.col("labname").alias("_other"),
                    "labresultoffset",
                )
                .unique()
            )
            blocked = pairs.join(others, on="_other", how="inner").select(DRAW).unique()
            lab = lab.join(blocked, on=DRAW, how="anti")
        # L-2: rows of one draw entered at the same revision time must agree; if they do not,
        # that revision is dropped. Of the remaining revisions, the latest one is kept.
        revisions = (
            lab.group_by(*DRAW, "labresultrevisedoffset")
            .agg(
                pl.col("labresulttext").first(),
                pl.col("_unit").first(),
                (
                    pl.col("labresult").n_unique()
                    + pl.col("labresulttext").n_unique()
                    + pl.col("_unit").n_unique()
                ).alias("_distinct"),
            )
            .filter(pl.col("_distinct") == 3)
        )
        latest = revisions.group_by(DRAW).agg(
            pl.all().sort_by("labresultrevisedoffset").last()
        )

        # L-3: convert from the reported unit; unlisted units drop out in the inner joins.
        mapped = pl.concat(
            [
                latest.join(explicit.lazy(), on=["labname", "_unit"], how="inner"),
                latest.join(any_unit.lazy(), on="labname", how="inner"),
            ],
            how="diagonal",
        )
        value = reported_number("labresulttext")
        converted = (
            pl.when(pl.col("_below").is_not_null() & (value < pl.col("_below")))
            .then(value * pl.col("_below_factor"))
            .otherwise(value * pl.col("_factor"))
        )
        ref_units = load_schema("labs")["lab_reference_units"]
        collected = offset_to_dttm("labresultoffset")
        rows = (
            mapped.join(self.stays(), on="patientunitstayid", how="inner")
            .select(
                "hospitalization_id",
                collected.alias("lab_order_dttm"),  # L-1: eICU has no order time
                collected.alias("lab_collect_dttm"),
                offset_to_dttm(
                    pl.max_horizontal("labresultoffset", "labresultrevisedoffset")
                ).alias("lab_result_dttm"),
                pl.col("lab_category")
                .replace_strict(m["order_category"], return_dtype=pl.String)
                .alias("lab_order_category"),
                pl.col("labname").alias("lab_name"),
                "lab_category",
                blank_to_null(pl.col("labresulttext").str.strip_chars()).alias(
                    "lab_value"
                ),  # G-8
                converted.alias("lab_value_numeric"),
                pl.col("lab_category")
                .replace_strict(ref_units, return_dtype=pl.String)
                .alias("reference_unit"),
                pl.lit(m["specimen_category"]).alias("lab_specimen_category"),
            )
            .filter(pl.col("lab_value").is_not_null())
        )
        # G-9, L-13: sorted by every column, without exact duplicates.
        return sort_distinct(
            rows, "hospitalization_id", "lab_collect_dttm", "lab_category"
        )
