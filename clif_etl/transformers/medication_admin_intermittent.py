"""CLIF medication_admin_intermittent from eICU medication orders.

eICU has no medication administration record: the medication table holds pharmacy orders. Each output
row is one non-cancelled order of a CLIF intermittent drug, at the order's start time, with
mar_action_category `other` and a mar_action_name saying what the row is. Drugs are identified by
patterns in the drug name, or by HICL code where the name is suppressed. See
mappings/medication_admin_intermittent.yaml and DECISIONS.md MI-1 ... MI-17.
"""

import polars as pl

from clif_etl.conform import load_schema
from clif_etl.name_patterns import collapse, compile_patterns, first_match
from clif_etl.timeline import offset_to_dttm
from clif_etl.transformers.base import BaseTransformer

STAY = "patientunitstayid"
KEY = [
    "hospitalization_id",
    "admin_dttm",
    "med_category",
    "mar_action_category",
]  # clifpy's composite key
ROUTE_CLASSES = {"no_category", "unknown", "local", "continuous"}  # MI-7 ... MI-9
UNIT_CLASSES = {"rate", "unparsed"}  # MI-9, MI-10
# MI-9: a dose in one mass unit is compared with a bolus maximum given in another
MASS_IN_MCG = {"mcg": 1.0, "mg": 1_000.0, "g": 1_000_000.0}
NUM = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+"  # 650, 1,000, 0.5, .5
DOSE = (
    rf"^({NUM})(?: ?- ?({NUM}))? ?(.*)$"  # MI-10: number, the end of a range, unit text
)
LABEL_RANK = {
    "order": 0,
    "prn_order": 1,
    "dispensing": 2,
}  # MI-15: preference within a key
KEYS = {
    "labels",
    "mar_action_category",
    "mar_action_group",
    "med_group",
    "drug_patterns",
    "excluded_drug_patterns",
    "hicl",
    "hicl_excluded_hospitals",
    "hicl_other_tables",
    "combinations",
    "continuous",
    "catheter_clearance",
    "dispensing",
    "routes",
    "dose_units",
}


def _norm(col: str) -> pl.Expr:
    """Free-text picklist values compared stripped, with whitespace collapsed, in lower case (MI-7)."""
    return pl.col(col).str.strip_chars().str.replace_all(r"\s+", " ").str.to_lowercase()


def _strings(value) -> bool:
    return (
        isinstance(value, list)
        and all(isinstance(v, str) for v in value)
        and len(set(value)) == len(value)
    )


def _ints(value) -> bool:
    return (
        isinstance(value, list)
        and all(isinstance(v, int) for v in value)
        and len(set(value)) == len(value)
    )


def _permissible(schema: dict, column: str) -> set:
    return set(
        next(c for c in schema["columns"] if c["name"] == column)["permissible_values"]
    )


class MedicationAdminIntermittentTransformer(BaseTransformer):
    """One row per order start; at most one per hospitalization, minute and category (MI-15)."""

    name = "medication_admin_intermittent"
    sources = ("medication",)

    def __init__(self, config):
        super().__init__(config)
        self._names = None  # computed by names() on first use
        self._check_mapping()

    def _fail(self, where: str, problem: str):
        raise ValueError(f"{self.name}.yaml {where}: {problem}")

    def _check_mapping(
        self,
    ) -> None:  # G-6: every key is read, and the values are consistent
        m = self.mapping
        self.require_keys(m, KEYS)
        schema = load_schema(self.name)
        self.require_keys(m["labels"], set(LABEL_RANK), "labels")
        if m["mar_action_category"] not in _permissible(schema, "mar_action_category"):
            self._fail(
                "mar_action_category",
                f"{m['mar_action_category']!r} is not a CLIF 2.1 value",
            )
        if m["mar_action_group"] not in _permissible(schema, "mar_action_group"):
            self._fail(
                "mar_action_group", f"{m['mar_action_group']!r} is not a CLIF 2.1 value"
            )
        groups = m["med_group"]
        if set(groups) - _permissible(schema, "med_category"):
            self._fail(
                "med_group",
                f"categories not in CLIF 2.1: {sorted(set(groups) - _permissible(schema, 'med_category'))}",
            )
        if set(groups.values()) - _permissible(schema, "med_group"):
            self._fail(
                "med_group",
                f"groups not in CLIF 2.1: {sorted(set(groups.values()) - _permissible(schema, 'med_group'))}",
            )

        def categories_of(section: str, check) -> dict:
            """{value: [categories]} of a {category: [values]} section."""
            out: dict = {}
            for cat, values in m[section].items():
                if cat not in groups:
                    self._fail(section, f"{cat!r} has no med_group")
                if not check(values):
                    self._fail(f"{section}.{cat}", "must be a list of distinct values")
                for v in values:
                    out.setdefault(v, []).append(cat)
            return out

        if not (isinstance(m["drug_patterns"], dict) and m["drug_patterns"]):
            self._fail("drug_patterns", "must map categories to lists of patterns")
        for cat in m["drug_patterns"]:
            if cat not in groups:
                self._fail("drug_patterns", f"{cat!r} has no med_group")
        self.drug_patterns = {
            cat: compile_patterns(ps, f"{self.name}.yaml drug_patterns.{cat}")
            for cat, ps in m["drug_patterns"].items()
        }
        self.excluded_patterns = compile_patterns(
            m["excluded_drug_patterns"], f"{self.name}.yaml excluded_drug_patterns"
        )
        codes = categories_of("hicl", _ints)
        other_codes = categories_of("hicl_other_tables", _ints)
        if set(codes) & set(other_codes):
            self._fail(
                "hicl_other_tables",
                f"codes also in hicl: {sorted(set(codes) & set(other_codes))}",
            )
        all_codes = {**codes, **other_codes}
        excluded = m["hicl_excluded_hospitals"]
        if set(excluded) - set(codes) or not all(_ints(h) for h in excluded.values()):
            self._fail(
                "hicl_excluded_hospitals",
                "must map hicl codes to lists of hospital ids",
            )

        combos = m["combinations"]
        self.require_keys(
            combos,
            {"tablet_units", "strengths", "no_strength_names", "hicl"},
            "combinations",
        )
        if not (
            isinstance(combos["strengths"], dict)
            and _strings(list(combos["strengths"]))
            and _strings(combos["no_strength_names"])
        ):
            self._fail(
                "combinations", "strengths and no_strength_names must list drug names"
            )
        combo_names = set(combos["strengths"]) | set(combos["no_strength_names"])
        self._check_names("combinations", combo_names)
        if not _ints(combos["hicl"]) or set(combos["hicl"]) - set(all_codes):
            self._fail("combinations", "codes must be listed under their categories")
        for drugname, strengths in combos["strengths"].items():
            if set(strengths) - set(self.classify(drugname)):
                self._fail(
                    "combinations.strengths",
                    f"{drugname!r}: {sorted(strengths)} not all its categories",
                )
        # MI-11: a product with two components never gets a whole-product dose. A drug name matching two
        # categories is checked when the names are read (`names`).
        multi_codes = {c for c, cats in all_codes.items() if len(cats) > 1} - set(
            combos["hicl"]
        )
        if multi_codes:
            self._fail(
                "combinations",
                f"codes listed under two categories but not a combination: {sorted(multi_codes)}",
            )

        cont = m["continuous"]
        self.require_keys(
            cont, {"frequencies", "drug_names", "hicl", "max_bolus_dose"}, "continuous"
        )
        if not (
            _strings(cont["frequencies"])
            and _strings(cont["drug_names"])
            and _ints(cont["hicl"])
        ) or set(cont["hicl"]) - set(all_codes):
            self._fail(
                "continuous", "frequencies, drug names and listed codes expected"
            )
        self._check_names("continuous.drug_names", cont["drug_names"])
        for cat, spec in cont["max_bolus_dose"].items():
            self.require_keys(spec, {"unit", "max"}, f"continuous.max_bolus_dose.{cat}")
            if cat not in groups:
                self._fail("continuous.max_bolus_dose", f"{cat!r} has no med_group")
            if spec["unit"] not in MASS_IN_MCG:
                self._fail(
                    "continuous.max_bolus_dose",
                    f"{cat!r} unit must be one of {sorted(MASS_IN_MCG)}",
                )
        self.require_keys(
            m["catheter_clearance"],
            {"med_category", "unit", "max"},
            "catheter_clearance",
        )
        if m["catheter_clearance"]["med_category"] not in groups:
            self._fail("catheter_clearance", "med_category has no med_group")
        self.require_keys(
            m["dispensing"], {"dosage", "frequency", "routeadmin"}, "dispensing"
        )
        if not all(_strings(v) for v in m["dispensing"].values()):
            self._fail("dispensing", "must be lists of normalised texts")

        routes = _permissible(schema, "med_route_category") | ROUTE_CLASSES
        self.require_keys(m["routes"], {"map", "default", "missing"}, "routes")
        used = {
            *m["routes"]["map"].values(),
            m["routes"]["default"],
            m["routes"]["missing"],
        }
        if used - routes:
            self._fail(
                "routes",
                f"values that are neither a CLIF route nor a class: {sorted(used - routes, key=str)}",
            )
        self.require_keys(m["dose_units"], {"map", "default", "missing"}, "dose_units")
        if (
            m["dose_units"]["default"] not in UNIT_CLASSES
            or m["dose_units"]["missing"] not in UNIT_CLASSES
        ):
            self._fail("dose_units", "default and missing must be rate or unparsed")
        if set(combos["tablet_units"]) - set(m["dose_units"]["map"].values()):
            self._fail("combinations.tablet_units", "must be dose_units values")
        self.clif_routes = sorted(_permissible(schema, "med_route_category"))

    def _check_names(self, where: str, names) -> None:
        """Drug names listed in the YAML: compared as written, so lower case, spaces collapsed, and a drug."""
        for name in names:
            if name != collapse(name):
                self._fail(where, f"{name!r} must be in lower case, spaces collapsed")
            if not self.classify(name):
                self._fail(where, f"{name!r} matches no drug_patterns")

    def classify(self, drugname: str) -> dict[str, str]:
        """MI-4: {med_category: the pattern that matched} for a drug name; empty if none or excluded."""
        name = collapse(drugname)
        if self.excluded_by(name):
            return {}
        found = {}
        for cat, patterns in self.drug_patterns.items():
            p = first_match(patterns, name)
            if p is not None:
                found[cat] = p
        return found

    def excluded_by(self, drugname: str) -> str | None:
        """The excluded_drug_patterns pattern a drug name matches, or None (MI-4)."""
        return first_match(self.excluded_patterns, collapse(drugname))

    def names(self) -> dict[str, list]:
        """What the drug name decides, for each distinct drug name of the medication table (MI-4, MI-9, MI-11).

        `categories` (drugname, med_category) for every category the name matches; `combinations` the names
        of combination products; `strengths` (drugname, med_category, mg per tablet); `containers` the
        names of ready-to-infuse containers. All hold the names as recorded, to be joined to the rows.
        """
        if self._names is None:
            m = self.mapping
            combos, cont = m["combinations"], m["continuous"]
            combo_names = set(combos["strengths"]) | set(combos["no_strength_names"])
            drugnames = (
                self.scan("medication")
                .select(pl.col("drugname").drop_nulls().unique())
                .collect()["drugname"]
            )
            out = {
                "categories": [],
                "combinations": [],
                "strengths": [],
                "containers": [],
            }
            for drugname in sorted(drugnames):
                cats, name = self.classify(drugname), collapse(drugname)
                if len(cats) > 1 and name not in combo_names:
                    self._fail(
                        "combinations",
                        f"{drugname!r} matches the drug_patterns of {sorted(cats)} but is not listed "
                        "as a combination product",
                    )
                out["categories"] += [(drugname, cat) for cat in sorted(cats)]
                if name in combo_names:
                    out["combinations"].append(drugname)
                out["strengths"] += [
                    (drugname, cat, float(mg))
                    for cat, mg in combos["strengths"].get(name, {}).items()
                ]
                if name in cont["drug_names"]:
                    out["containers"].append(drugname)
            self._names = out
        return self._names

    # -------------------------------------------------------------------------------------------------
    def _identified(self) -> pl.LazyFrame:
        """Non-cancelled orders with their CLIF categories, one row per (order, category) (MI-1, MI-4, MI-5, MI-12)."""
        m = self.mapping

        def lookup(sections: list[str], key: str, dtype) -> pl.LazyFrame:
            rows = [
                (v, cat)
                for s in sections
                for cat, values in m[s].items()
                for v in values
            ]
            return pl.DataFrame(
                rows, schema={key: dtype, "med_category": pl.String}, orient="row"
            ).lazy()

        hospitals = pl.scan_parquet(self.config.staged_path / "patient.parquet").select(
            STAY, "hospitalid", "hospitaldischargeoffset"
        )
        excluded = pl.DataFrame(
            [(c, h) for c, hs in m["hicl_excluded_hospitals"].items() for h in hs],
            schema={"drughiclseqno": pl.Int64, "hospitalid": pl.Int64},
            orient="row",
        ).lazy()
        orders = (
            self.scan("medication")
            .filter(pl.col("drugordercancelled") == "No")  # MI-1
            .join(hospitals, on=STAY, how="inner")
        )
        by_name = pl.DataFrame(
            self.names()["categories"],
            schema={"drugname": pl.String, "med_category": pl.String},
            orient="row",
        ).lazy()
        named = orders.filter(pl.col("drugname").is_not_null()).join(
            by_name, on="drugname", how="inner"
        )  # MI-4: the name decides
        nameless = (
            orders.filter(pl.col("drugname").is_null())
            .join(excluded, on=["drughiclseqno", "hospitalid"], how="anti")  # MI-5
            .join(
                lookup(["hicl", "hicl_other_tables"], "drughiclseqno", pl.Int64),
                on="drughiclseqno",
                how="inner",
            )
        )
        return pl.concat([named, nameless], how="vertical")

    def annotated(self) -> pl.LazyFrame:
        """Every identified order with the classes that decide whether and how it is output."""
        m = self.mapping
        combos, cont, cc = m["combinations"], m["continuous"], m["catheter_clearance"]
        dosage = pl.col("dosage").str.strip_chars().str.replace_all(r"\s+", " ")
        unit_text = dosage.str.extract(DOSE, 3).str.strip_chars().str.to_lowercase()
        names = self.names()
        strengths = pl.DataFrame(
            names["strengths"],
            schema={
                "drugname": pl.String,
                "med_category": pl.String,
                "_strength": pl.Float64,
            },
            orient="row",
        ).lazy()
        # MI-9: the bolus maximum, with the size of its unit in mcg
        bolus = pl.DataFrame(
            [
                (c, MASS_IN_MCG[s["unit"]], float(s["max"]))
                for c, s in cont["max_bolus_dose"].items()
            ],
            schema={
                "med_category": pl.String,
                "_max_bolus_unit": pl.Float64,
                "_max_bolus": pl.Float64,
            },
            orient="row",
        ).lazy()
        mass = pl.col("_unit").replace_strict(
            MASS_IN_MCG, default=None, return_dtype=pl.Float64
        )
        disp = m["dispensing"]
        lf = (
            self._identified()
            .with_columns(
                dosage.str.extract(DOSE, 1)
                .str.replace_all(",", "")
                .cast(pl.Float64)
                .alias("_number"),
                dosage.str.extract(DOSE, 2).alias("_range_end"),
                self.value_map(
                    "dose_units", pl.when(unit_text != "").then(unit_text)
                ).alias("_unit"),
                self.value_map("routes", _norm("routeadmin")).alias("_route"),
                (
                    pl.col("drugname").is_in(names["combinations"]).fill_null(False)
                    | (
                        pl.col("drugname").is_null()
                        & pl.col("drughiclseqno").is_in(combos["hicl"])
                    )
                ).alias("_combo"),
            )
            .join(strengths, on=["drugname", "med_category"], how="left")
            .join(bolus, on="med_category", how="left")
            .with_columns(
                # MI-10: a single number with a listed unit; ranges, codes and other units give no dose
                (
                    pl.col("_number").is_not_null()
                    & pl.col("_range_end").is_null()
                    & ~pl.col("_unit").is_in(list(UNIT_CLASSES))
                ).alias("_parsed"),
            )
        )
        tablets = (
            pl.col("_parsed")
            & pl.col("_unit").is_in(combos["tablet_units"])
            & pl.col("_strength").is_not_null()
        )
        dose_ok = pl.col("_parsed") & ~pl.col("_combo")
        return lf.with_columns(
            # MI-11: n tablets of a combination product -> n x the component's strength in mg; otherwise no dose
            pl.when(pl.col("_combo") & tablets)
            .then(pl.col("_number") * pl.col("_strength"))
            .when(dose_ok)
            .then(pl.col("_number"))
            .alias("med_dose"),
            pl.when(pl.col("_combo") & tablets)
            .then(pl.lit("mg"))
            .when(dose_ok)
            .then(pl.col("_unit"))
            .alias("med_dose_unit"),
            # MI-9: an order belonging to medication_admin_continuous
            (
                (pl.col("_unit") == "rate")
                | (pl.col("_route") == "continuous")
                | _norm("frequency").is_in(cont["frequencies"]).fill_null(False)
                | pl.col("drugname").is_in(names["containers"]).fill_null(False)
                | (
                    pl.col("drugname").is_null()
                    & pl.col("drughiclseqno").is_in(cont["hicl"])
                )
                | (  # a dose in a mass unit, converted to the maximum's unit
                    dose_ok
                    & (
                        pl.col("_number") * mass / pl.col("_max_bolus_unit")
                        > pl.col("_max_bolus")
                    ).fill_null(False)
                )
            ).alias("_continuous"),
            # MI-8: local routes, and alteplase at a catheter-clearance dose or without a dose in mg
            (
                (pl.col("_route") == "local")
                | (
                    (pl.col("med_category") == cc["med_category"])
                    & ~(
                        dose_ok
                        & (pl.col("_unit") == cc["unit"])
                        & (pl.col("_number") > cc["max"])
                    )
                )
            ).alias("_local"),
            # MI-2, MI-13, MI-14: what the row is
            pl.when(
                _norm("dosage").is_in(disp["dosage"])
                | _norm("frequency").is_in(disp["frequency"])
                | _norm("routeadmin").is_in(disp["routeadmin"])
            )
            .then(pl.lit("dispensing"))
            .when(pl.col("prn") == "Yes")
            .then(pl.lit("prn_order"))
            .otherwise(pl.lit("order"))
            .alias("_label"),
        )

    def transform(self) -> pl.LazyFrame:
        m = self.mapping
        has = lambda col: pl.col(col).is_not_null()  # noqa: E731
        return (
            self.annotated()
            .filter(
                ~pl.col("_continuous")
                & ~pl.col("_local")
                & (pl.col("drugstartoffset") <= pl.col("hospitaldischargeoffset"))
            )  # MI-3
            .join(self.stays(), on=STAY, how="inner")
            .select(
                "hospitalization_id",
                pl.col("medicationid").cast(pl.String).alias("med_order_id"),  # MI-16
                offset_to_dttm("drugstartoffset").alias("admin_dttm"),  # MI-3
                pl.col("drugname").alias("med_name"),
                "med_category",
                pl.col("med_category")
                .replace_strict(m["med_group"], return_dtype=pl.String)
                .alias("med_group"),
                pl.col("routeadmin").alias("med_route_name"),
                pl.when(pl.col("_route").is_in(self.clif_routes))
                .then(pl.col("_route"))
                .alias("med_route_category"),
                "med_dose",
                "med_dose_unit",
                pl.col("_label")
                .replace_strict(m["labels"], return_dtype=pl.String)
                .alias("mar_action_name"),
                pl.lit(m["mar_action_category"]).alias("mar_action_category"),  # MI-2
                pl.lit(m["mar_action_group"]).alias("mar_action_group"),
                pl.col("_label")
                .replace_strict(LABEL_RANK, return_dtype=pl.Int8)
                .alias("_rank"),
                (pl.col("drugorderoffset") - pl.col("hospitaladmitoffset")).alias(
                    "_ordered"
                ),  # hospital timeline
                "medicationid",
            )
            # MI-15: one row per key, preferring a scheduled order, then a PRN order, then a dispensing
            # record; then a row with a dose; with a route; the first order entered; the lowest id.
            .group_by(KEY)
            .agg(
                pl.all()
                .sort_by(
                    [
                        "_rank",
                        ~has("med_dose"),
                        ~has("med_route_category"),
                        "_ordered",
                        "medicationid",
                    ]
                )
                .first()
            )
            .drop("_rank", "_ordered", "medicationid")
            .sort(KEY)
        )
