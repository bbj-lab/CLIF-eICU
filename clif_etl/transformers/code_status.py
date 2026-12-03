"""CLIF code_status from the eICU care plan's "Care Limitation" picklist (carePlanGeneral).

eCareManager writes the whole picklist at every care-plan save, so the rows of one unit stay at one
offset are one saved status (a snapshot). Each change of snapshot within a hospitalization becomes one
row. See mappings/code_status.yaml and DECISIONS.md CS-1 ... CS-15.
"""

import polars as pl

from clif_etl.timeline import offset_to_dttm
from clif_etl.transformers.base import BaseTransformer, blank_to_null

STAY, OFFSET, VALUE, ACTIVE = (
    "patientunitstayid",
    "cplitemoffset",
    "cplitemvalue",
    "activeupondischarge",
)
KEYS = {"cplgroup", "item_roles", "category_rules", "name_separator"}


class CodeStatusTransformer(BaseTransformer):
    """One row per change of the charted Care Limitation snapshot within a hospitalization."""

    name = "code_status"
    sources = ("carePlanGeneral",)

    def _category(self, roles: list[str]) -> pl.Expr:
        """CS-3: the first rule whose roles are all present in the snapshot gives the category."""
        rules = self.mapping["category_rules"]
        bad = [rule for rule in rules if set(rule) != {"roles", "category"}]
        unknown = {r for rule in rules for r in rule.get("roles", [])} - set(roles)
        uncovered = set(roles) - {
            rule["roles"][0] for rule in rules if len(rule.get("roles", [])) == 1
        }
        if bad or unknown or uncovered:
            raise ValueError(
                f"code_status.yaml category_rules: rules without exactly 'roles' and 'category' {bad}, "
                f"unknown roles {sorted(unknown)}, roles without a single-role rule {sorted(uncovered)}"
            )
        expr = None
        for rule in rules:
            present = pl.all_horizontal([pl.col(f"_has_{r}") for r in rule["roles"]])
            expr = (pl.when(present) if expr is None else expr.when(present)).then(
                pl.lit(rule["category"])
            )
        return expr.otherwise(
            pl.lit(None, dtype=pl.String)
        )  # unreachable: every role has a single-role rule

    def transform(self) -> pl.LazyFrame:
        m = self.mapping
        if set(m) != KEYS:
            raise ValueError(
                f"code_status.yaml: expected keys {sorted(KEYS)}, found {sorted(m, key=str)}"
            )
        item_order = {v: i for i, v in enumerate(m["item_roles"]["map"])}
        roles = sorted(set(m["item_roles"]["map"].values()))
        items = (
            self.scan("carePlanGeneral")
            .filter(
                (pl.col("cplgroup") == m["cplgroup"])
                & blank_to_null(VALUE).is_not_null()
            )  # CS-2: selects nothing
            .select(STAY, OFFSET, VALUE, ACTIVE)
            # CS-2/CS-12: two saves in one minute -> keep the later save, whose items are active upon discharge.
            .filter(pl.col(ACTIVE) | ~pl.col(ACTIVE).any().over(STAY, OFFSET))
            .with_columns(
                self.value_map("item_roles", VALUE).alias(
                    "_role"
                ),  # unlisted values raise
                pl.col(VALUE)
                .replace_strict(item_order, return_dtype=pl.Int64)
                .alias("_order"),
            )
        )
        # CS-2: the rows of one unit stay at one offset are one saved snapshot; repeated items collapse.
        snapshots = items.group_by(STAY, OFFSET).agg(
            pl.col(VALUE)
            .sort_by("_order")
            .unique(maintain_order=True)
            .str.join(m["name_separator"])
            .alias("code_status_name"),  # CS-8
            *[(pl.col("_role") == r).any().alias(f"_has_{r}") for r in roles],
        )
        # CS-9/CS-10: one hospitalization timeline; if two unit stays saved at the same minute,
        # the later unit stay's snapshot is kept.
        timeline = (
            snapshots.join(self.stays(), on=STAY, how="inner")
            .with_columns(
                (pl.col(OFFSET) - pl.col("hospitaladmitoffset")).alias("_hosp_minute")
            )
            .group_by("hospitalization_id", "_hosp_minute")
            .agg(pl.all().sort_by("unitvisitnumber", STAY).last())
        )
        # CS-11: keep a snapshot only when it differs from the previous one of the same hospitalization.
        previous = (
            pl.col("code_status_name")
            .shift(1)
            .over("hospitalization_id", order_by="_hosp_minute")
        )
        changes = timeline.filter(
            previous.is_null() | (pl.col("code_status_name") != previous)
        )
        return (
            changes.select(
                "patient_id",
                offset_to_dttm(OFFSET).alias("start_dttm"),
                "code_status_name",
                self._category(roles).alias("code_status_category"),
            )
            .unique()  # CS-13: identical rows from two hospitalizations of one patient
            .sort(
                "patient_id", "start_dttm", "code_status_category", "code_status_name"
            )
        )
