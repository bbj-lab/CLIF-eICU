"""CLIF patient_assessments from eICU nurse charting, nursing assessments, respiratory charting and the
structured physical exam. See mappings/patient_assessments.yaml and DECISIONS.md PA-1 ... PA-13.
"""

import math

import polars as pl

from clif_etl.conform import load_schema
from clif_etl.timeline import offset_to_dttm
from clif_etl.transformers.base import BaseTransformer

STAY, OFFSET, ENTERED, ROW = "patientunitstayid", "_offset", "_entered", "_id"
LABEL, NAME, VALUE, ITEM, SCALE, RULE = (
    "_label",
    "_name",
    "_value",
    "_item",
    "_scale",
    "_rule",
)
KEY = ["hospitalization_id", "recorded_dttm", "assessment_category"]
# Per table: label, name (None: the table has one level), value, offset, entry offset and row id columns.
TABLES = {
    "nurseCharting": (
        "nursingchartcelltypevallabel",
        "nursingchartcelltypevalname",
        "nursingchartvalue",
        "nursingchartoffset",
        "nursingchartentryoffset",
        "nursingchartid",
    ),
    "nurseAssessment": (
        "celllabel",
        "cellattribute",
        "cellattributevalue",
        "nurseassessoffset",
        "nurseassessentryoffset",
        "nurseassessid",
    ),
    "respiratoryCharting": (
        "respchartvaluelabel",
        None,
        "respchartvalue",
        "respchartoffset",
        "respchartentryoffset",
        "respchartid",
    ),
    # An exam item is its path without the last segment, which repeats the picked value. The exam has one time,
    # when it was entered (PA-7).
    "physicalExam": (
        "physicalexampath",
        None,
        "physicalexamvalue",
        "physicalexamoffset",
        "physicalexamoffset",
        "physicalexamid",
    ),
}
KEYS = {"assessments", "estimated_exams"}
VALUE_KEYS = {"number", "map", "categorical", "text", "exclude"}
RESULTS = ("categorical", "text")  # value keys that map a charted text to a text result
MISSING = "missing"  # by_scale key: no scale charted at that minute (G-6)
ORDER = (
    ["_rank", ENTERED, ROW],
    [False, True, True],
)  # listed first, then latest entry, then highest row id


def _number(expr: pl.Expr) -> pl.Expr:
    """Charted text -> float; anything that is not a plain finite number becomes null."""
    x = expr.str.strip_chars().cast(pl.Float64, strict=False)
    return pl.when(x.is_finite()).then(x)


def _is_number_text(text: str) -> bool:
    try:
        return math.isfinite(float(text))
    except ValueError:
        return False


class PatientAssessmentsTransformer(BaseTransformer):
    """One row per hospitalization, minute and assessment category, as charted (PA-9)."""

    name = "patient_assessments"
    sources = (
        "nurseCharting",
        "nurseAssessment",
        "respiratoryCharting",
        "physicalExam",
    )

    def __init__(self, config):
        super().__init__(config)
        schema = load_schema(self.name)
        column = next(
            c for c in schema["columns"] if c["name"] == "assessment_category"
        )
        self.categories = set(column["permissible_values"])
        self.groups = schema["assessment_category_to_group_mapping"]
        self._check_mapping()

    def _fail(self, where: str, problem: str):
        raise ValueError(f"{self.name}.yaml {where}: {problem}")

    def _check_mapping(self) -> None:
        """G-6: exact keys, CLIF categories, and every text listed once (PA-11)."""
        m = self.mapping
        self.require_keys(m, KEYS)
        items = m["assessments"]
        if not isinstance(items, list) or not items:
            self._fail("assessments", "must be a non-empty list")
        rules, seen = [], set()
        for i, it in enumerate(items):
            where = f"assessments[{i}]"
            if not isinstance(it, dict) or it.get("table") not in TABLES:
                self._fail(where, f"table must be one of {sorted(TABLES)}")
            has_name = TABLES[it["table"]][1] is not None
            how = {"scale", "by_scale"} if "scale" in it else {"category", "values"}
            self.require_keys(
                it, {"table", "label", *({"name"} if has_name else set()), *how}, where
            )
            ident = (it["table"], it["label"], it.get("name"))
            if not all(
                isinstance(x, str) and x
                for x in ([it["label"], it["name"]] if has_name else [it["label"]])
            ):
                self._fail(where, "label and name must be non-empty texts")
            if ident in seen:
                self._fail(where, f"item listed twice: {ident}")
            seen.add(ident)
            if "scale" in it:
                self.require_keys(
                    it["scale"],
                    {"label", *({"name"} if has_name else set())},
                    f"{where}.scale",
                )
                if not all(isinstance(x, str) and x for x in it["scale"].values()):
                    self._fail(
                        f"{where}.scale", "label and name must be non-empty texts"
                    )
                if not isinstance(it["by_scale"], dict) or not it["by_scale"]:
                    self._fail(
                        f"{where}.by_scale",
                        "must map charted scales to {category, values}",
                    )
                for scale, rule in it["by_scale"].items():
                    if not isinstance(scale, str) or not scale:
                        self._fail(
                            f"{where}.by_scale",
                            f"scale {scale!r} must be a non-empty text",
                        )
                    self.require_keys(
                        rule, {"category", "values"}, f"{where}.by_scale.{scale}"
                    )
                    rules.append(
                        (
                            i,
                            None if scale == MISSING else scale,
                            rule,
                            f"{where}.by_scale.{scale}",
                        )
                    )
            else:
                rules.append((i, None, it, where))
        for i, scale, rule, where in rules:
            if rule["category"] not in self.categories:
                self._fail(
                    where,
                    f"category {rule['category']!r} is not a CLIF 2.1 assessment_category",
                )
            self._check_values(rule["values"], f"{where}.values")
        est = m["estimated_exams"]
        self.require_keys(est, {"label", "values"}, "estimated_exams")
        if (
            not isinstance(est["label"], str)
            or not isinstance(est["values"], list)
            or not est["values"]
            or not all(isinstance(v, str) and v for v in est["values"])
        ):
            self._fail("estimated_exams", "needs a label and a non-empty list of texts")
        self.rules = rules

    def _check_values(self, spec, where: str) -> None:
        if not isinstance(spec, dict) or not spec or set(spec) - VALUE_KEYS:
            self._fail(where, f"must have some of the keys {sorted(VALUE_KEYS)}")
        if not {"number", "map", *RESULTS} & set(spec):
            self._fail(where, "reads no value: give number, map, categorical or text")
        if "number" in spec and spec["number"] is not True:
            self._fail(where, "number must be true (or left out)")
        texts: list = []
        for key, kind in (("map", "number"), *((r, "text") for r in RESULTS)):
            if key in spec:
                if not isinstance(spec[key], dict) or not spec[key]:
                    self._fail(f"{where}.{key}", "must be a non-empty map")
                for text, out in spec[key].items():
                    ok = (
                        (
                            isinstance(out, (int, float))
                            and not isinstance(out, bool)
                            and math.isfinite(out)
                        )
                        if kind == "number"
                        else (isinstance(out, str) and bool(out))
                    )
                    if not isinstance(text, str) or not ok:
                        self._fail(
                            f"{where}.{key}",
                            f"{text!r}: {out!r} must map a text to a {kind}",
                        )
                texts += list(spec[key])
        if "exclude" in spec:
            if not isinstance(spec["exclude"], list) or not all(
                isinstance(t, str) for t in spec["exclude"]
            ):
                self._fail(f"{where}.exclude", "must be a list of texts")
            texts += spec["exclude"]
        if len(texts) != len(set(texts)):
            self._fail(where, "a text is listed twice")
        for key in RESULTS:
            if spec.get("number") and any(
                _is_number_text(t) for t in spec.get(key, {})
            ):
                self._fail(f"{where}.{key}", f"a number cannot be a {key} result")

    def _rows(self, table: str, labels: set) -> pl.LazyFrame:
        """Rows of `table` with one of `labels`, in uniform columns."""
        label, name, value, offset, entered, row = TABLES[table]
        lab = (
            pl.col(label).str.replace(r"/[^/]*$", "")
            if table == "physicalExam"
            else pl.col(label)
        )
        return (
            self.scan(table)
            .with_columns(lab.alias(LABEL))
            .filter(pl.col(LABEL).is_in(sorted(labels)))
            .select(
                STAY,
                pl.col(offset).cast(pl.Int64).alias(OFFSET),
                pl.col(entered).cast(pl.Int64).alias(ENTERED),
                pl.col(row).cast(pl.Int64).alias(ROW),
                LABEL,
                (pl.col(name) if name else pl.lit(None, pl.String)).alias(NAME),
                pl.col(value).alias(VALUE),
            )
        )

    def _charted(self) -> pl.LazyFrame:
        """Every charted value of a listed item, with its rule (item and scale), before parsing."""
        items, est = self.mapping["assessments"], self.mapping["estimated_exams"]
        parts = []
        for table in TABLES:
            mine = [i for i, it in enumerate(items) if it["table"] == table]
            if not mine:
                continue
            scaled = [i for i in mine if "scale" in items[i]]
            labels = {items[i]["label"] for i in mine} | {
                items[i]["scale"]["label"] for i in scaled
            }
            if table == "physicalExam":
                labels.add(est["label"])
            rows = self._rows(table, labels)
            lookup = pl.DataFrame(
                {
                    LABEL: [items[i]["label"] for i in mine],
                    NAME: [items[i].get("name") for i in mine],
                    ITEM: mine,
                },
                schema={LABEL: pl.String, NAME: pl.String, ITEM: pl.Int64},
            ).lazy()
            lf = rows.join(lookup, on=[LABEL, NAME], how="inner", nulls_equal=True)
            if scaled:  # PA-3 ... PA-5: the scale or tool charted at the same minute; latest entry, highest id
                companions = pl.DataFrame(
                    {
                        LABEL: [items[i]["scale"]["label"] for i in scaled],
                        NAME: [items[i]["scale"].get("name") for i in scaled],
                        ITEM: scaled,
                    },
                    schema={LABEL: pl.String, NAME: pl.String, ITEM: pl.Int64},
                ).lazy()
                scales = (
                    rows.join(
                        companions, on=[LABEL, NAME], how="inner", nulls_equal=True
                    )
                    .group_by(STAY, OFFSET, ITEM)
                    .agg(
                        pl.col(VALUE)
                        .sort_by([ENTERED, ROW], descending=True, nulls_last=True)
                        .first()
                        .alias(SCALE)
                    )
                )
                lf = lf.join(scales, on=[STAY, OFFSET, ITEM], how="left")
            else:
                lf = lf.with_columns(pl.lit(None, pl.String).alias(SCALE))
            if (
                table == "physicalExam"
            ):  # PA-7: an exam whose GCS was estimated is not read
                estimated = rows.filter(
                    (pl.col(LABEL) == est["label"]) & pl.col(VALUE).is_in(est["values"])
                )
                lf = lf.join(
                    estimated.select(STAY, OFFSET).unique(),
                    on=[STAY, OFFSET],
                    how="anti",
                )
            parts.append(lf.select(STAY, OFFSET, ENTERED, ROW, ITEM, SCALE, VALUE))
        rule_keys = pl.DataFrame(
            {
                ITEM: [r[0] for r in self.rules],
                SCALE: [r[1] for r in self.rules],
                RULE: list(range(len(self.rules))),
            },
            schema={ITEM: pl.Int64, SCALE: pl.String, RULE: pl.Int64},
        ).lazy()
        return (
            pl.concat(parts, how="vertical")
            .join(
                rule_keys, on=[ITEM, SCALE], how="inner", nulls_equal=True
            )  # unlisted scales are not read
            .select(STAY, OFFSET, ENTERED, ROW, RULE, VALUE)
        )

    def _values(self, charted: pl.LazyFrame) -> pl.LazyFrame:
        """numerical_value, categorical_value and text_value from each rule's value spec (PA-10); rows with none
        of them are dropped."""
        texts = [
            (j, text, float(n), None, None, False)
            for j, (_, _, r, _) in enumerate(self.rules)
            for text, n in r["values"].get("map", {}).items()
        ]
        texts += [
            (j, text, None, c, None, False)
            for j, (_, _, r, _) in enumerate(self.rules)
            for text, c in r["values"].get("categorical", {}).items()
        ]
        texts += [
            (j, text, None, None, t, False)
            for j, (_, _, r, _) in enumerate(self.rules)
            for text, t in r["values"].get("text", {}).items()
        ]
        texts += [
            (j, text, None, None, None, True)
            for j, (_, _, r, _) in enumerate(self.rules)
            for text in r["values"].get("exclude", [])
        ]
        lookup = pl.DataFrame(
            texts,
            schema={
                RULE: pl.Int64,
                VALUE: pl.String,
                "_map": pl.Float64,
                "_cat": pl.String,
                "_text": pl.String,
                "_excluded": pl.Boolean,
            },
            orient="row",
        ).lazy()
        numeric = [
            j for j, (_, _, r, _) in enumerate(self.rules) if r["values"].get("number")
        ]
        excluded = pl.col("_excluded").fill_null(False)
        return (
            charted.join(lookup, on=[RULE, VALUE], how="left")
            .with_columns(
                pl.when(~excluded)
                .then(
                    pl.coalesce(
                        "_map",
                        pl.when(pl.col(RULE).is_in(numeric)).then(
                            _number(pl.col(VALUE))
                        ),
                    )
                )
                .alias("numerical_value"),
                pl.when(~excluded).then(pl.col("_cat")).alias("categorical_value"),
                pl.when(~excluded).then(pl.col("_text")).alias("text_value"),
            )
            .filter(
                pl.col("numerical_value").is_not_null()
                | pl.col("categorical_value").is_not_null()
                | pl.col("text_value").is_not_null()
            )
        )

    def transform(self) -> pl.LazyFrame:
        items = self.mapping["assessments"]

        def name(i: int, scale) -> str:
            it = items[i]
            return " | ".join(
                x for x in (it["label"], it.get("name"), scale) if x is not None
            )

        rules = pl.DataFrame(
            {
                RULE: list(range(len(self.rules))),
                "assessment_category": [r[2]["category"] for r in self.rules],
                "assessment_name": [name(i, scale) for i, scale, _, _ in self.rules],
                "_rank": [i for i, _, _, _ in self.rules],
            },
            schema={
                RULE: pl.Int64,
                "assessment_category": pl.String,
                "assessment_name": pl.String,
                "_rank": pl.Int64,
            },
        ).lazy()
        values = (
            self._values(self._charted())
            .join(rules, on=RULE, how="inner")
            .join(self.stays(), on=STAY, how="inner")
            .with_columns(
                offset_to_dttm(OFFSET).alias("recorded_dttm"),
                (pl.col(ENTERED) - pl.col("hospitaladmitoffset")).alias(ENTERED),
            )
        )
        out = ["assessment_name", "numerical_value", "categorical_value", "text_value"]
        return (
            values.group_by(
                KEY
            )  # PA-9: one value per hospitalization, minute and category
            .agg(
                pl.col(c)
                .sort_by(ORDER[0], descending=ORDER[1], nulls_last=True)
                .first()
                for c in out
            )
            .select(
                "hospitalization_id",
                "recorded_dttm",
                "assessment_name",
                "assessment_category",
                pl.col("assessment_category")
                .replace_strict(self.groups, return_dtype=pl.String)
                .alias("assessment_group"),
                "numerical_value",
                "categorical_value",
                "text_value",
            )
            .sort(KEY)
        )
