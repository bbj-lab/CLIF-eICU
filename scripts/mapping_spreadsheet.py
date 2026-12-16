"""Write the eICU-to-CLIF mapping spreadsheet for clinical review.

It follows the layout of the CLIF-MIMIC project's "MIMIC-to-CLIF Mapping Spreadsheet": one tab per
mapping, one row per eICU source value or item with the CLIF value the pipeline gives it and its count in
eICU-CRD v2.0. Source values that are not mapped are listed too, and CLIF values that no eICU value gives
appear as NOT AVAILABLE. Reviewers record a status, proposed change, note and initials alongside
the current rule. ISSUES LOG prioritizes the open questions in mapping_spreadsheet_issues.yaml.

The workbook holds values and counts from eICU-CRD: share it only with people credentialed for it. Text
after a standalone "per" in an eICU free-text value is withheld (MC-2). To review it in Google Sheets,
upload the file to Google Drive and open it with Google Sheets.

    uv run --with openpyxl python scripts/mapping_spreadsheet.py [--config config.yaml] [--output file.xlsx]

writes <output_path>/review/eicu_to_clif_mappings.xlsx.
"""

import argparse
import math
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

import polars as pl
import yaml

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import review_medication_mappings as meds  # also puts the repository on sys.path

from clif_etl.config import load_config
from clif_etl.conform import load_schema
from clif_etl.transformers.base import blank_to_null
from clif_etl.transformers.code_status import CodeStatusTransformer
from clif_etl.transformers.labs import normalize_unit, reported_number
from clif_etl.transformers.medication_admin_continuous import (
    UNIT_IN_NAME,
    MedicationAdminContinuousTransformer,
)
from clif_etl.transformers.medication_admin_intermittent import (
    DOSE,
    MedicationAdminIntermittentTransformer,
    _norm,
)
from clif_etl.transformers.respiratory_support import _number as _charted_number
from clif_etl.transformers.respiratory_support import normalise
from clif_etl.transformers.vitals import _number as _plain_number


def plain_number(_: pl.Expr) -> pl.Expr:
    """vitals' parser of a charted text, applied to the frequency tables' "value" column."""
    return _plain_number("value")


def charted_number(_: pl.Expr) -> pl.Expr:
    """respiratory_support's parser of a charted text, applied to the "value" column."""
    return _charted_number("value")


STATUSES = ("pending", "validated", "change requested", "needs discussion")
# The CLIF-MIMIC sheet's decision vocabulary, with what each means here.
DECISIONS = {
    "TO MAP, AS IS": "The pipeline keeps the recorded value.",
    "TO MAP, CONVERT UOM": "The pipeline converts numeric values to the CLIF unit.",
    "SPECIAL": "mapped by a rule beyond a one-to-one map, explained in the AI note",
    "MAPPED ELSEWHERE": "read for another CLIF table or column, named in the AI note",
    "NO MAPPING": "recorded in eICU but not read",
    "NOT AVAILABLE": "a CLIF category that no eICU source gives",
    "UNSURE": "The correct mapping is uncertain.",
}
NO_MAPPING = (
    "NO MAPPING"  # added to every category dropdown, as in the CLIF-MIMIC sheet
)
MISSING = "(missing)"  # a null or blank source value
TOP = 5  # values shown in value_instances and similar lists
ISSUES = SCRIPTS / "mapping_spreadsheet_issues.yaml"
UNATTACHED = re.compile(r"(Not read|Not mapped|Not CRRT|Excluded)\b")
NURSE_CATEGORIES = [  # nurseCharting.nursingchartcelltypecat holding vitals, scores and devices
    "Vital Signs",
    "Other Vital Signs and Infusions",
    "Vital Signs and Infusions",
    "Scores",
    "Invasive",
    "SVO2",
    "ECG",
    "Ventricular Assist Device",
]


# ---------------------------------------------------------------------------------------------------
# The notes recorded in the mapping files


def _comments(lines: list[str]) -> dict[int, tuple[int, str, bool]]:
    """line number -> (indent, comment, whether the line is only a comment)."""
    out = {}
    for i, line in enumerate(lines):
        text, indent = line.strip(), len(line) - len(line.lstrip())
        if text.startswith("#"):
            out[i] = (indent, text.lstrip("#").strip(), True)
        else:
            comment = meds._split_comment(line)[1]
            if comment:
                out[i] = (indent, comment, False)
    return out


HEADING = re.compile(r"^(?:[─━]+|-{2,})\s*(.*?)\s*[─━-]*$")  # "── Pain (PA-4) ──"
_N = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?: rows?| entries)?"  # "1,868,666", "6,005 rows"
COUNT = re.compile(rf"^{_N}(?:[.;:,](?!\d)\s*|\s*$)")  # "1,868,666: no tool charted"
COUNTED = re.compile(rf"^{_N} \((.+)\)$")  # "33,085 (sitting in a chair)"
SUM = re.compile(r"^[\d,]+(?:\s*[+=]\s*[\d,]+)+\.?$")  # "214,819 + 135,965 + 8"
IDS = re.compile(r"^[A-Z]{1,3}-\d+(?:,? [A-Z]{1,3}-\d+)*$")  # "CS-5, CS-6"
CONNECTOR = re.compile(  # a word that leaves a phrase unfinished
    r"\b(?:and|or|but|of|the|a|an|to|with|by|in|for|from|at|on|as|is|are|than|that)$"
)


def _heading(comment: str) -> str | None:
    """A section heading's title, "" for one that only names its section ("--- chemistry ---"), and
    None for a comment that is not a heading."""
    m = HEADING.match(comment)
    if not m:
        return None
    return "" if re.fullmatch(r"[A-Za-z ]*", m.group(1)) else m.group(1)


def _continues(prev: str, prev_whole: bool, comment: str, whole: bool) -> bool:
    """Whether a comment on the line after another carries on its sentence: comment lines in a block do,
    and so does a comment after an unfinished phrase, or a comment line that starts in lower case."""
    if prev_whole and whole:
        return True
    if (
        prev.count('"') % 2
        or prev.count("(") > prev.count(")")
        or CONNECTOR.search(prev)
    ):
        return True
    return whole and bool(comment) and (comment[0] == "(" or comment[0].islower())


def _note(block: list[str]) -> str:
    """A block of comment lines as one note, without a leading row count (the sheet has a count column)
    or a sum of counts."""
    text = re.sub(r"\s+", " ", " ".join(block)).strip()
    while COUNT.match(text):  # "34,061; 205,306"
        text = COUNT.sub("", text, count=1)
    text = COUNTED.sub(r"\1", text)
    return "" if SUM.match(text) else text


def yaml_notes(path: Path) -> dict[tuple, tuple[str, str]]:
    """The comments of a mapping file for each entry, keyed by its path of keys and list indices, e.g.
    ("labs", 3) or ("fluids", "Blood, Venipuncture"): (head, full).

    `head` is the section heading the entry falls under, the comment block directly above it and the
    comment on its first line; `full` adds the comments on its other lines, nested entries included. A
    comment line at the entry's indent or less, after it, belongs to what follows. Comment lines that
    follow each other form one sentence; separate comments become separate sentences."""
    text = path.read_text()
    lines = text.splitlines()
    comments = _comments(lines)
    notes = {}

    def walk(node, path, end):
        if isinstance(node, yaml.MappingNode):
            children = [
                (k.value, k.start_mark, k.start_mark.column) for k, _ in node.value
            ]
            values = [v for _, v in node.value]
        elif isinstance(node, yaml.SequenceNode):
            dash = 0 if node.flow_style else 2
            children = [
                (i, v.start_mark, v.start_mark.column - dash)
                for i, v in enumerate(node.value)
            ]
            values = node.value
        else:
            return
        heading = ""  # the latest section heading among these siblings
        for j, ((key, mark, level), value) in enumerate(
            zip(children, values, strict=True)
        ):
            first = mark.line
            last = children[j + 1][1].line - 1 if j + 1 < len(children) else end
            last = max(first, last)
            above, i = [], first - 1
            while (
                i >= 0 and i in comments and comments[i][2] and comments[i][0] <= level
            ):
                above.insert(0, comments[i][1])
                i -= 1
            titles = [(k, _heading(c)) for k, c in enumerate(above)]
            titles = [(k, t) for k, t in titles if t is not None]
            if titles:
                k, heading = titles[-1]
                above = above[k + 1 :]
            if above and UNATTACHED.match(above[0]):
                above = []  # a note on values left out, not on this entry
            # blocks: [(first line, comment lines)]; prev: (line, whole line?)
            blocks, prev = [], None
            for i in range(first, last + 1):
                if i not in comments:
                    continue
                indent, comment, whole = comments[i]
                if whole and indent <= level:
                    continue
                if (
                    blocks
                    and prev[0] == i - 1
                    and _continues(blocks[-1][1][-1], prev[1], comment, whole)
                ):
                    blocks[-1][1].append(comment)
                else:
                    blocks.append((i, [comment]))
                prev = (i, whole)
            start = [heading, _note(above)]
            notes[(*path, key)] = (
                join(*start, *(_note(b) for i, b in blocks if i == first)),
                join(*start, *(_note(b) for _, b in blocks)),
            )
            walk(value, (*path, key), last)

    walk(yaml.compose(text), (), len(lines) - 1)
    return notes


# ---------------------------------------------------------------------------------------------------
# Tabs


@dataclass
class Sheet:
    """One tab of mapping evidence. The writer adds the response fields and review IDs."""

    title: str
    about: str  # one line for the README tab
    columns: list[str]
    vocab: dict[str, str] = field(default_factory=dict)  # column -> dropdown list
    review: bool = True  # False for lookup-only evidence
    rows: list[list] = field(default_factory=list)
    keys: list[str | None] = field(default_factory=list)

    def add(self, *values, note: str = "", key: str | None = None) -> None:
        if len(values) != len(self.columns):
            raise ValueError(
                f"{self.title}: {len(values)} values for {len(self.columns)} columns"
            )
        self.rows.append([*values, join(note)])
        self.keys.append(key)


def join(*parts) -> str:
    """Notes joined into one AI note, each as a sentence, without empty or repeated parts."""
    out = []
    for p in parts:
        p = (p or "").strip().rstrip(",;:").strip()
        if IDS.match(p):  # a bare decision ID
            p = f"({p})"
        if p and not (p.endswith((".", "?", "!", "…")) or IDS.match(p.strip("()"))):
            p += "."
        if p and p not in out:
            out.append(p)
    return " ".join(out)


def shown(value) -> str:
    """A source value as the sheet shows it."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return MISSING
    return meds.redact(str(value))


def fmt(x: float) -> str:
    if math.isnan(x):
        return "NaN"
    x += 0.0  # -0.0 -> 0.0
    if abs(x) >= 1000 or x == int(x):
        return f"{x:,.0f}" if abs(x) < 1e15 else f"{x:.3g}"
    return f"{x:.4g}"


def frequencies(lf: pl.LazyFrame, keys: list[str], value: pl.Expr) -> pl.DataFrame:
    """Rows per (keys, value): the value frequencies everything else is computed from."""
    return (
        lf.group_by(*keys, value.alias("value"))
        .agg(pl.len().alias("n"))
        .collect(engine="streaming")
    )


def instances(freq: pl.DataFrame, keys: list[str], parse) -> dict[tuple, str]:
    """value_instances for each key: Min, P1, Median, P99 and Max of the values `parse` reads as numbers
    (weighted by their counts), when at least half are numbers; otherwise the most frequent values."""
    f = freq.with_columns(parse(pl.col("value")).alias("x"))
    num = (
        f.filter(pl.col("x").is_not_null() & pl.col("x").is_finite())
        .group_by(*keys, "x")
        .agg(pl.col("n").sum())
        .sort(*keys, "x")
        .with_columns(
            pl.col("n").cum_sum().over(keys).alias("cum"),
            pl.col("n").sum().over(keys).alias("tot"),
        )
    )

    def q(p):
        return pl.col("x").filter(pl.col("cum") >= p * pl.col("tot")).min()

    stats = {
        tuple(r[k] for k in keys): r
        for r in num.group_by(keys)
        .agg(
            pl.col("x").min().alias("min"),
            q(0.01).alias("p1"),
            q(0.5).alias("p50"),
            q(0.99).alias("p99"),
            pl.col("x").max().alias("max"),
            pl.col("n").sum().alias("numbers"),
        )
        .iter_rows(named=True)
    }
    texts = top_values(f.filter(pl.col("x").is_null()), keys)  # those not numbers
    everything = top_values(f, keys)
    out = {}
    for r in f.group_by(keys).agg(pl.col("n").sum()).iter_rows(named=True):
        k = tuple(r[c] for c in keys)
        s = stats.get(k)
        if s and s["numbers"] * 2 >= r["n"]:
            text = (
                f"Min: {fmt(s['min'])}, P1: {fmt(s['p1'])}, Median: {fmt(s['p50'])}, "
                f"P99: {fmt(s['p99'])}, Max: {fmt(s['max'])}"
            )
            if s["numbers"] < r["n"]:
                text += (
                    f"; not a number: {r['n'] - s['numbers']:,} [{texts.get(k, '')}]"
                )
            out[k] = text
        else:
            out[k] = everything.get(k, "")
    return out


def top_values(freq: pl.DataFrame, keys: list[str], top: int = TOP) -> dict[tuple, str]:
    """The most frequent values for each key, with their counts."""
    value = pl.col("value")
    if (
        freq.schema["value"] == pl.String
    ):  # a blank text and a null are both "(missing)"
        value = pl.when(value.str.strip_chars() != "").then(value)
    g = (
        freq.group_by(*keys, value.alias("value"))
        .agg(pl.col("n").sum())
        .sort(
            [*keys, "n", "value"],
            descending=[*[False] * len(keys), True, False],
            nulls_last=True,
        )
    )
    ranked = g.with_columns(
        pl.int_range(pl.len()).over(keys).alias("rank"),
        (pl.len().over(keys).cast(pl.Int64) - top).alias("more"),
    ).filter(pl.col("rank") < top)
    found, more = defaultdict(list), {}
    for r in ranked.iter_rows(named=True):
        k = tuple(r[c] for c in keys)
        found[k].append(f"{shown(r['value'])}: {r['n']:,}")
        more[k] = r["more"]
    return {
        k: "; ".join(vs) + (f"; … {more[k]:,} more" if more[k] > 0 else "")
        for k, vs in found.items()
    }


class Context:
    """The configuration, mapping files, CLIF vocabularies and prepared eICU tables."""

    def __init__(self, config):
        self.config = config
        self._notes = {}

    def scan(self, table: str) -> pl.LazyFrame:
        return pl.scan_parquet(self.config.staged_path / f"{table}.parquet")

    def mapping(self, name: str) -> dict:
        return yaml.safe_load((self.config.mappings_path / f"{name}.yaml").read_text())

    def notes(self, name: str, *path, head: bool = False) -> str:
        """The comments recorded with an entry of mappings/<name>.yaml."""
        if name not in self._notes:
            self._notes[name] = yaml_notes(self.config.mappings_path / f"{name}.yaml")
        found = self._notes[name].get(
            tuple(p if isinstance(p, int) else str(p) for p in path)
        )
        return found[0 if head else 1] if found else ""

    @cached_property
    def nurse(self) -> pl.DataFrame:
        """nurseCharting value frequencies by (category, label, name), in the categories that hold vitals,
        scores and oxygen devices."""
        lf = self.scan("nurseCharting").filter(
            pl.col("nursingchartcelltypecat").is_in(NURSE_CATEGORIES)
        )
        return frequencies(
            lf.rename(
                {
                    "nursingchartcelltypecat": "category",
                    "nursingchartcelltypevallabel": "label",
                    "nursingchartcelltypevalname": "name",
                }
            ),
            ["category", "label", "name"],
            pl.col("nursingchartvalue"),
        )

    @cached_property
    def respiratory(self) -> pl.DataFrame:
        """respiratoryCharting value frequencies by (type, label)."""
        lf = self.scan("respiratoryCharting").rename(
            {"respcharttypecat": "category", "respchartvaluelabel": "label"}
        )
        return frequencies(lf, ["category", "label"], pl.col("respchartvalue"))

    @cached_property
    def lab(self) -> pl.DataFrame:
        """lab result frequencies by (labname, lab type, reported unit as recorded, blank as "")."""
        lf = self.scan("lab").with_columns(
            pl.col("labmeasurenameinterface").fill_null("").alias("unit")
        )
        return frequencies(
            lf, ["labname", "labtypeid", "unit"], pl.col("labresulttext")
        )


def vocabularies() -> dict[str, list[str]]:
    """Dropdown lists: each CLIF 2.1 permissible-value list, as "<table>.<column>", and the review lists."""
    tables = [
        "patient",
        "hospitalization",
        "adt",
        "vitals",
        "labs",
        "medication_admin_continuous",
        "medication_admin_intermittent",
        "respiratory_support",
        "patient_assessments",
        "position",
        "code_status",
        "hospital_diagnosis",
        "microbiology_culture",
        "microbiology_susceptibility",
        "crrt_therapy",
        "ecmo_mcs",
    ]
    out = {"decision": list(DECISIONS), "status": list(STATUSES)}
    for t in tables:
        schema = load_schema(t)
        for c in schema["columns"]:
            if c.get("permissible_values"):
                out[f"{t}.{c['name']}"] = [str(v) for v in c["permissible_values"]] + [
                    NO_MAPPING
                ]
        if t == "respiratory_support":
            out["respiratory_support.column"] = [
                c["name"] for c in schema["columns"]
            ] + [  # the respiratory_support tab's rows for columns read together
                "lpm_set / fio2_set",
                "device_name / device_category",
                "mode_name / mode_category",
            ]
    return out


def value_map(spec: dict, value):
    """The CLIF value a {map, default, missing} spec gives a source value, and why."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return spec.get("missing"), "missing"
    if value in spec["map"]:
        return spec["map"][value], "map"
    return spec.get("default"), "default"


def _mapped(ctx: Context, name: str, path: list, spec: dict, value):
    """The CLIF value a value map gives, and its AI note."""
    category, how = value_map(spec, value)
    if how == "map":
        note = ctx.notes(name, *path, "map", value)
    elif how == "default":
        note = join(
            "Not listed in the mapping, so it takes the default",
            ctx.notes(name, *path, "default"),
        )
    else:
        note = join("A missing or blank value", ctx.notes(name, *path, "missing"))
    return category, note


def _ordered(counts: dict, listed) -> list:
    """Source values by count, then the values a mapping lists that eICU never records (count 0)."""
    zero = tuple(0 for _ in next(iter(counts.values()), (0,)))
    found = sorted(counts.items(), key=lambda kv: (-kv[1][0], str(kv[0])))
    return found + [(v, zero) for v in listed if v not in counts]


def _absent(n: int) -> str:
    return "Not recorded in eICU v2.0" if n == 0 else ""


# ---------------------------------------------------------------------------------------------------
# patient, hospitalization, adt


def demographics(ctx: Context) -> list[Sheet]:
    m = ctx.mapping("patient")
    patient = ctx.scan("patient")

    def counts(col: str) -> dict:
        g = (
            patient.group_by(blank_to_null(col).alias("v"))
            .agg(
                pl.len().alias("stays"),
                pl.col("uniquepid").n_unique().alias("patients"),
            )
            .collect()
        )
        return {r["v"]: (r["stays"], r["patients"]) for r in g.iter_rows(named=True)}

    sex = Sheet(
        "sex",
        "patient.gender → sex_category; informative values win when a patient's unit stays disagree (P-1)",
        ["gender", "unit_stays", "patients", "sex_category", "informative"],
        vocab={"sex_category": "patient.sex_category"},
    )
    spec = m["sex_category"]
    for v, (stays, patients) in _ordered(counts("gender"), spec["map"]):
        category, note = _mapped(ctx, "patient", ["sex_category"], spec, v)
        informative = "yes" if v in m["sex_informative"] else "no"
        sex.add(
            shown(v),
            stays,
            patients,
            category,
            informative,
            note=join(note, _absent(stays)),
        )

    race = Sheet(
        "race_ethnicity",
        "patient.ethnicity, eICU's one race and ethnicity field → race_category and ethnicity_category (P-2, P-3)",
        [
            "ethnicity",
            "unit_stays",
            "patients",
            "race_category",
            "ethnicity_category",
            "informative",
        ],
        vocab={
            "race_category": "patient.race_category",
            "ethnicity_category": "patient.ethnicity_category",
        },
    )
    rspec, espec = m["race_category"], m["ethnicity_category"]
    for v, (stays, patients) in _ordered(counts("ethnicity"), rspec["map"]):
        r, rnote = _mapped(ctx, "patient", ["race_category"], rspec, v)
        e, enote = _mapped(ctx, "patient", ["ethnicity_category"], espec, v)
        informative = "yes" if v in m["race_informative"] else "no"
        race.add(
            shown(v),
            stays,
            patients,
            r,
            e,
            informative,
            note=join(
                f"race: {rnote}" if rnote else "",
                f"ethnicity: {enote}" if enote else "",
                _absent(stays),
            ),
        )
    return [sex, race]


def adt(ctx: Context) -> list[Sheet]:
    m = ctx.mapping("adt")
    patient = ctx.scan("patient")
    units = (
        patient.group_by(blank_to_null("unittype").alias("v"))
        .agg(
            pl.len().alias("stays"), pl.col("hospitalid").n_unique().alias("hospitals")
        )
        .collect()
    )
    sheet = Sheet(
        "adt",
        "patient.unittype → location_category and location_type; eICU records ICU stays only (A-1, A-2)",
        ["unittype", "unit_stays", "hospitals", "location_category", "location_type"],
        vocab={
            "location_category": "adt.location_category",
            "location_type": "adt.location_type",
        },
    )
    found = {r["v"]: (r["stays"], r["hospitals"]) for r in units.iter_rows(named=True)}
    spec = m["location_type"]["map"]
    for v, (stays, hospitals) in _ordered(found, spec):
        note = (
            ctx.notes("adt", "location_type", "map", v)
            if v in spec
            else "Not listed: the run stops"
        )
        sheet.add(
            shown(v),
            stays,
            hospitals,
            m["location_category"],
            spec.get(v),
            note=join(note, _absent(stays)),
        )

    hosp = (
        ctx.scan("hospital")
        .select("hospitalid", pl.col("teachingstatus").cast(pl.String).alias("v"))
        .join(
            patient.group_by("hospitalid").agg(pl.len().alias("stays")),
            on="hospitalid",
            how="left",
        )
        .group_by("v")
        .agg(pl.len().alias("hospitals"), pl.col("stays").sum())
        .collect()
    )
    types = Sheet(
        "hospital_type",
        "hospital.teachingstatus → hospital_type (A-1)",
        ["teachingstatus", "hospitals", "unit_stays", "hospital_type"],
        vocab={"hospital_type": "adt.hospital_type"},
    )
    spec = m["hospital_type"]["map"]
    found = {r["v"]: (r["hospitals"], r["stays"]) for r in hosp.iter_rows(named=True)}
    for v, (hospitals, stays) in _ordered(found, spec):
        types.add(
            shown(v),
            hospitals,
            stays,
            spec.get(v),
            note=join(ctx.notes("adt", "hospital_type", "map", v), _absent(hospitals)),
        )
    return [sheet, types]


def hospitalization(ctx: Context) -> list[Sheet]:
    from clif_etl.transformers.hospitalization import HospitalizationTransformer

    m = ctx.mapping("hospitalization")
    h = HospitalizationTransformer(ctx.config).transform().collect()
    admission = Sheet(
        "admission",
        "patient.hospitaladmitsource of a hospitalization's first unit stay → admission_type_category; "
        "elective_surgery counts those that APACHE elective surgery makes elective (H-3)",
        [
            "hospitaladmitsource",
            "hospitalizations",
            "elective_surgery",
            "admission_type_category",
        ],
        vocab={"admission_type_category": "hospitalization.admission_type_category"},
    )
    spec = m["admission_type_category"]
    g = h.group_by("admission_type_name").agg(
        pl.len().alias("n"),
        (pl.col("admission_type_category") == "elective").sum().alias("elective"),
    )
    found = {
        r["admission_type_name"]: (r["n"], r["elective"])
        for r in g.iter_rows(named=True)
    }
    for v, (n, elective) in _ordered(found, spec["map"]):
        category, note = _mapped(
            ctx, "hospitalization", ["admission_type_category"], spec, v
        )
        admission.add(shown(v), n, elective, category, note=join(note, _absent(n)))
    if m["elective_surgery_overrides"]:
        admission.add(
            "(APACHE electivesurgery = 1 on the first unit stay)",
            int((h["admission_type_category"] == "elective").sum()),
            int((h["admission_type_category"] == "elective").sum()),
            "elective",
            note=join(
                ctx.notes("hospitalization", "elective_surgery_overrides"),
                "Replaces the category the source gives, whatever the source. Open question: see ISSUES LOG (H-3)",
            ),
        )

    discharge = Sheet(
        "discharge",
        "patient.hospitaldischargelocation → discharge_category (H-4); hospitaldischargestatus Expired sets "
        "death_dttm (P-4)",
        ["hospitaldischargelocation", "hospitalizations", "discharge_category"],
        vocab={"discharge_category": "hospitalization.discharge_category"},
    )
    spec = m["discharge_category"]
    g = h.group_by("discharge_name").agg(pl.len().alias("n"))
    found = {r["discharge_name"]: (r["n"],) for r in g.iter_rows(named=True)}
    for v, (n,) in _ordered(found, spec["map"]):
        category, note = _mapped(
            ctx, "hospitalization", ["discharge_category"], spec, v
        )
        discharge.add(
            shown(v),
            n,
            category,
            note=join(
                note,
                _absent(n),
                "eICU does not identify long-term acute care hospitals. A long-term care plan cannot establish the discharge destination"
                if v in {"Other Hospital", "Other External", "Nursing Home"}
                else "",
            ),
        )
    status = ctx.mapping("patient")["death_status"]
    died = (
        ctx.scan("patient")
        .filter(pl.col("hospitaldischargestatus") == status)
        .select(pl.col("patienthealthsystemstayid").n_unique())
        .collect()
        .item()
    )
    discharge.add(
        f"(hospitaldischargestatus: {status})",
        died,
        None,
        note=join(
            "Not a discharge location: this status sets patient.death_dttm to the hospital discharge time",
            ctx.notes("patient", "death_status"),
            "See ISSUES LOG (T-3, P-4)",
        ),
    )
    return [admission, discharge]


# ---------------------------------------------------------------------------------------------------
# vitals and patient_assessments

NOT_VITALS = {  # AI notes on nurseCharting items that no table reads
    "Bedside Glucose": 'Not read: labs takes glucose_fingerstick from the lab table\'s "bedside glucose"',
    "Pulse Ox  Mode": "The pulse oximeter's setting, not a measurement",
    "CVP": "No CLIF 2.1 vital_category for central venous pressure",
    "CVP (mmHg)": "No CLIF 2.1 vital_category for central venous pressure",
    "SVO2": "No CLIF 2.1 vital_category. Not read as the lab so2_mixed_venous either: see that row on "
    "the labs tab",
}


def _read_elsewhere(ctx: Context) -> dict[tuple, str]:
    """nurseCharting (label, name) -> the other table that reads it; name None matches any name."""
    out = {}
    for it in ctx.mapping("patient_assessments")["assessments"]:
        if it["table"] != "nurseCharting":
            continue
        cats = it.get("category") or ", ".join(
            sorted({s["category"] for s in it["by_scale"].values()})
        )
        out[(it["label"], it["name"])] = f"patient_assessments: {cats}"
        if "scale" in it:
            out[(it["scale"]["label"], it["scale"]["name"])] = (
                f'patient_assessments: names the scale of "{it["name"]}" ({cats})'
            )
    rs = ctx.mapping("respiratory_support")
    for src in rs["devices"]["sources"]:
        if src["table"] == "nurseCharting":
            out[(src["label"], None)] = (
                "respiratory_support: device_name and device_category (RS-4)"
            )
    for src in rs["o2_flow_or_percent"]["sources"]:
        if src["table"] == "nurseCharting":
            out[(src["label"], None)] = (
                "respiratory_support uses the value, percent sign and device to select lpm_set or fio2_set (RS-7)"
            )
    return out


def vitals(ctx: Context) -> list[Sheet]:
    m = ctx.mapping("vitals")
    nc = m["nurse_charting"]
    keys = ["category", "label", "name"]
    values = instances(ctx.nurse, keys, plain_number)
    counts = {
        tuple(r[:3]): r[3]
        for r in ctx.nurse.group_by(keys).agg(pl.col("n").sum()).iter_rows()
    }
    items = {(it["label"], it["name"]): i for i, it in enumerate(nc["items"])}
    fahrenheit = (
        nc["temperature_fahrenheit"]["label"],
        nc["temperature_fahrenheit"]["name"],
    )
    location = (nc["temperature_location"]["label"], nc["temperature_location"]["name"])
    elsewhere = _read_elsewhere(ctx)
    sheet = Sheet(
        "vitals",
        "nurseCharting items (all but the Scores category, which is on patient_assessments), patient "
        "height and weight, intake/output body weight and the bedside-monitor tables → vital_category (V-1 ... V-8)",
        [
            "vital_category",
            "meas_site_name",
            "decision",
            "table",
            "category",
            "label",
            "name",
            "count",
            "value_instances",
        ],
        vocab={"vital_category": "vitals.vital_category", "decision": "decision"},
    )
    order = {c: i for i, c in enumerate(NURSE_CATEGORIES)}
    for (cat, label, name), n in sorted(
        counts.items(), key=lambda kv: (order[kv[0][0]], -kv[1], kv[0])
    ):
        if cat == "Scores":
            continue
        k = (label, name)
        if k in items:
            it = nc["items"][items[k]]
            decision = "SPECIAL" if "fahrenheit_between" in it else "TO MAP, AS IS"
            row = (it["vital_category"], it.get("meas_site_name"), decision)
            note = ctx.notes("vitals", "nurse_charting", "items", items[k])
            if "fahrenheit_between" in it:
                lo, hi = it["fahrenheit_between"]
                note = join(
                    note,
                    f"Values from {lo} to {hi} are taken as Fahrenheit and converted",
                )
        elif k == fahrenheit:
            row = ("temp_c", None, "SPECIAL")
            note = ctx.notes("vitals", "nurse_charting", "temperature_fahrenheit")
        elif k == location:
            row = (None, "(the charted location)", "SPECIAL")
            note = ctx.notes("vitals", "nurse_charting", "temperature_location")
        elif k in elsewhere or (label, None) in elsewhere:
            row = (None, None, "MAPPED ELSEWHERE")
            note = elsewhere.get(k) or elsewhere[(label, None)]
        else:
            row = (None, None, "NO MAPPING")
            note = NOT_VITALS.get(label) or (
                "A nursing assessment, not a vital sign"
                if "Assessment" in label
                else "No CLIF 2.1 vital_category"
            )
        sheet.add(
            *row,
            "nurseCharting",
            cat,
            label,
            name,
            n,
            values.get((cat, label, name), ""),
            note=note,
        )

    measures = m["patient_measures"]
    columns = [x["column"] for x in measures] + ["dischargeweight"]
    freq = (
        ctx.scan("patient")
        .select(pl.col(c).cast(pl.Float64, strict=False) for c in columns)
        .unpivot(variable_name="column", value_name="value")
        .filter(pl.col("value") > 0)
        .group_by("column", "value")
        .agg(pl.len().alias("n"))
        .collect()
    )
    stats = instances(freq, ["column"], lambda e: e)
    n_by = dict(freq.group_by("column").agg(pl.col("n").sum()).iter_rows())
    for i, x in enumerate(measures):
        sheet.add(
            x["vital_category"],
            None,
            "TO MAP, AS IS",
            "patient",
            None,
            x["column"],
            None,
            n_by.get(x["column"], 0),
            stats.get((x["column"],), ""),
            note=join(
                f"Timed at {x['time'].replace('_', ' ')}; values of 0 or less are not recorded (V-6)",
                ctx.notes("vitals", "patient_measures", i),
            ),
        )
    sheet.add(
        None,
        None,
        NO_MAPPING,
        "patient",
        None,
        "dischargeweight",
        None,
        n_by.get("dischargeweight", 0),
        stats.get(("dischargeweight",), ""),
        note="Not read: it is the unit stay's last intake/output body weight, which is read at its own time (V-6)",
    )

    paths = {x["cellpath"]: (i, x) for i, x in enumerate(m["intake_output"])}
    io = (
        ctx.scan("intakeOutput")
        .filter(pl.col("cellpath").str.contains(r"\|Weight\|"))
        .filter(pl.col("cellvaluenumeric") > 0)
        .group_by("cellpath", pl.col("cellvaluenumeric").alias("value"))
        .agg(pl.len().alias("n"))
        .collect(engine="streaming")
    )
    stats = instances(io, ["cellpath"], lambda e: e)
    for path, n in sorted(io.group_by("cellpath").agg(pl.col("n").sum()).iter_rows()):
        if path in paths:
            i, x = paths[path]
            row = (x["vital_category"], None, "TO MAP, AS IS")
            note = join(
                "Values of 0 or less are not recorded (V-6)",
                ctx.notes("vitals", "intake_output", i),
            )
        else:
            row = (None, None, NO_MAPPING)
            note = (
                "Not read: the same weight in pounds, charted at the same time (V-6)"
                if "(lb)" in path
                else ""
            )
        sheet.add(
            *row, "intakeOutput", None, path, None, n, stats.get((path,), ""), note=note
        )

    for table, spec in m["monitor"].items():
        cols = list(spec["columns"])
        n = (
            ctx.scan(table)
            .select(pl.col(c).is_not_null().sum() for c in cols)
            .collect(engine="streaming")
            .row(0)
        )
        for c, count in zip(cols, n, strict=True):
            x = spec["columns"][c]
            on = spec["enabled"]
            target = x["vital_category"] + (
                f" ({x['meas_site_name']})" if x.get("meas_site_name") else ""
            )
            sheet.add(
                x["vital_category"] if on else None,
                x.get("meas_site_name") if on else None,
                "TO MAP, AS IS" if on else NO_MAPPING,
                table,
                None,
                c,
                None,
                count,
                "",
                note=join(
                    "" if on else f"Off (enabled: false); would be {target} if enabled",
                    ctx.notes("vitals", "monitor", head=True),
                    ctx.notes("vitals", "monitor", table, "columns", c),
                ),
            )
    return [sheet]


def _assessment_review_rules(t, pa):
    """Extend the review lookup to count scores whose selected scale the ETL drops."""
    from copy import copy

    review = copy(t)
    review.rules = list(t.rules)
    configured = {(i, scale) for i, scale, _, _ in t.rules}
    for i, item in enumerate(t.mapping["assessments"]):
        if "scale" not in item:
            continue
        tool = item["scale"]
        observed = (
            t._rows(item["table"], {tool["label"]})
            .filter(pl.col(pa.NAME).eq_missing(pl.lit(tool.get("name"))))
            .select(pa.VALUE)
            .unique()
            .collect(engine="streaming")
        )
        for scale in sorted(
            set(observed[pa.VALUE]) | {None}, key=lambda v: (v is not None, v or "")
        ):
            if (i, scale) not in configured:
                review.rules.append((i, scale, None, None))
    return review


def patient_assessments(ctx: Context) -> list[Sheet]:
    from clif_etl.transformers import patient_assessments as pa

    t = pa.PatientAssessmentsTransformer(ctx.config)
    items = t.mapping["assessments"]
    review = _assessment_review_rules(t, pa)
    freq = (
        review._charted()
        .group_by(pl.col(pa.RULE).alias("rule"), pl.col(pa.VALUE).alias("value"))
        .agg(pl.len().alias("n"))
        .collect(engine="streaming")
    )
    stats = instances(freq, ["rule"], pa._number)
    found = defaultdict(dict)
    for r, v, n in freq.iter_rows():
        found[r][v] = n
    sheet = Sheet(
        "patient_assessments",
        "Assessment items → assessment_category; scaled items take the category of the scale charted at "
        "the same minute (PA-1 ... PA-13)",
        [
            "assessment_category",
            "assessment_group",
            "decision",
            "table",
            "label",
            "name",
            "scale",
            "count",
            "value_instances",
        ],
        vocab={
            "assessment_category": "patient_assessments.assessment_category",
            "decision": "decision",
        },
    )
    values = Sheet(
        "assessment_values",
        "Counts of charted entries before duplicate scores are resolved. Physical exam counts exclude estimated exams.",
        [
            "assessment_category",
            "item",
            "charted_value",
            "count",
            "numerical_value",
            "categorical_value",
            "text_value",
        ],
        vocab={"assessment_category": "patient_assessments.assessment_category"},
    )
    used = set()
    for r, (i, scale, rule, _) in enumerate(t.rules):
        it, spec = items[i], rule["values"]
        cat = rule["category"]
        used.add(cat)
        scaled = "scale" in it
        key = scale if scale is not None else pa.MISSING
        scale_text = (
            f"{it['scale']['label']} | {it['scale'].get('name') or ''} = "
            + (scale if scale is not None else "(no scale charted)")
            if scaled
            else None
        )
        decision = (
            "SPECIAL"
            if scaled or any(k in spec for k in ("map", "categorical", "text"))
            else "TO MAP, AS IS"
        )
        note = (
            join(
                ctx.notes("patient_assessments", "assessments", i, head=True),
                ctx.notes("patient_assessments", "assessments", i, "by_scale", key),
            )
            if scaled
            else ctx.notes("patient_assessments", "assessments", i)
        )
        if it["table"] == "physicalExam":
            note = "Count after excluding estimated exams and before resolving duplicate scores."
        if scaled and it["label"] == "Pain Score/Goal":
            note = (
                "NRS assigned because the instrument was missing or a placeholder."
                if cat == "NRS" and scale != "0-10"
                else "The companion entry identifies this instrument."
            )
        rows = found.get(r, {})
        sheet.add(
            cat,
            t.groups.get(cat),
            decision,
            it["table"],
            it["label"],
            it.get("name"),
            scale_text,
            sum(rows.values()),
            stats.get((r,), ""),
            note=note,
        )
        item = f"{it['table']}: {it['label']}" + (
            f" | {it['name']}" if it.get("name") else ""
        )
        if scaled:
            item += f" [scale: {scale if scale is not None else 'none charted'}]"
        listed = set()
        for v, x in spec.get("map", {}).items():
            values.add(cat, item, shown(v), rows.get(str(v), 0), x, None, None)
            listed.add(str(v))
        for kind in ("categorical", "text"):
            for v, x in spec.get(kind, {}).items():
                result = (x, None) if kind == "categorical" else (None, x)
                values.add(cat, item, shown(v), rows.get(str(v), 0), None, *result)
                listed.add(str(v))
        for v in spec.get("exclude", []):
            values.add(
                cat,
                item,
                shown(v),
                rows.get(str(v), 0),
                None,
                None,
                None,
                note="Excluded: not a result",
            )
            listed.add(str(v))
        numbers = {
            v: n
            for v, n in rows.items()
            if v is not None and v not in listed and pa._is_number_text(v)
        }
        if spec.get("number"):
            eligible = freq.filter(
                (pl.col("rule") == r) & pl.col("value").is_in(list(numbers))
            )
            summary = instances(eligible, ["rule"], pa._number).get((r,), "")
            values.add(
                cat,
                item,
                "(any number)",
                sum(numbers.values()),
                "the number",
                None,
                None,
                note=summary,
            )
        others = sorted(
            (
                (v, n)
                for v, n in rows.items()
                if v not in listed and not (spec.get("number") and v in numbers)
            ),
            key=lambda vn: (-vn[1], str(vn[0])),
        )
        for v, n in others[:10]:
            values.add(cat, item, shown(v), n, None, None, None, note="Not read")
        if len(others) > 10:
            rest = others[10:]
            values.add(
                cat,
                item,
                f"({len(rest):,} other texts)",
                sum(n for _, n in rest),
                None,
                None,
                None,
                note="Not read",
            )

    for r in range(len(t.rules), len(review.rules)):
        if r not in found:
            continue
        i, scale, _, _ = review.rules[r]
        it = items[i]
        sheet.add(
            None,
            None,
            NO_MAPPING,
            it["table"],
            it["label"],
            it.get("name"),
            scale or "(no scale charted)",
            sum(found[r].values()),
            stats.get((r,), ""),
            note="No scale was recorded for this score."
            if scale is None
            else "The recorded scale has no configured CLIF mapping.",
        )

    # Items charted beside the listed ones but not read
    listed_items = {(it["table"], it["label"], it.get("name")) for it in items} | {
        (it["table"], it["scale"]["label"], it["scale"].get("name"))
        for it in items
        if "scale" in it
    }
    scores = (
        ctx.nurse.filter(pl.col("category") == "Scores")
        .group_by("label", "name")
        .agg(pl.col("n").sum())
    )
    for label, name, n in sorted(scores.iter_rows(), key=lambda r: (-r[2], r[0], r[1])):
        if ("nurseCharting", label, name) not in listed_items:
            sheet.add(
                None,
                None,
                NO_MAPPING,
                "nurseCharting",
                label,
                name,
                None,
                n,
                "",
                note="Not read: not a score",
            )
    labels = sorted({it["label"] for it in items if it["table"] == "nurseAssessment"})
    na = (
        ctx.scan("nurseAssessment")
        .filter(pl.col("celllabel").is_in(labels))
        .group_by("celllabel", "cellattribute")
        .agg(pl.len().alias("n"))
        .collect(engine="streaming")
    )
    for label, name, n in sorted(na.iter_rows(), key=lambda r: (r[0], -r[2], r[1])):
        if ("nurseAssessment", label, name) not in listed_items:
            sheet.add(
                None,
                None,
                NO_MAPPING,
                "nurseAssessment",
                label,
                name,
                None,
                n,
                "",
                note="Not read: no CLIF 2.1 assessment_category (PA-6)",
            )
    column = next(
        c
        for c in load_schema("patient_assessments")["columns"]
        if c["name"] == "assessment_category"
    )
    for cat in column["permissible_values"]:
        if cat not in used:
            sheet.add(
                cat,
                t.groups.get(cat),
                "NOT AVAILABLE",
                None,
                None,
                None,
                None,
                None,
                "",
                note="",
            )
    return [sheet, values]


# ---------------------------------------------------------------------------------------------------
# labs

NOT_LABS = {  # AI notes on lab names that no table reads
    "HCO3": "Not read: the blood gas's calculated bicarbonate; CLIF's bicarbonate is the chemistry value, "
    "and 97.9% of HCO3 draws come with a pH, paO2 or paCO2 (L-6)",
    "Device": "Not read: numbers (median 840) with no unit, not device names. L-11 lists Device among the "
    "lab table's ventilator settings kept for respiratory_support, but respiratory_support has no lab "
    "source for it",
    "Mode": "Not read: numbers (median 0) with no unit, not mode names. L-11 lists Mode among the lab "
    "table's ventilator settings kept for respiratory_support, but respiratory_support has no lab source "
    "for it",
}
NOT_AVAILABLE_LABS = {  # AI notes on CLIF lab categories that no eICU lab gives
    "ph_venous": "eICU records no specimen type, and its blood gases are taken as arterial (L-8)",
    "pco2_venous": "eICU records no specimen type, and its blood gases are taken as arterial (L-8)",
    "so2_mixed_venous": "No eICU lab. nurseCharting charts SVO2 ({svo2:,} rows; vitals tab), which may be "
    "continuous catheter oximetry rather than a blood test, without saying whether it is mixed or central "
    "venous: not read. For the reviewer",
    "so2_central_venous": "No eICU lab. See so2_mixed_venous on the nurseCharting SVO2 items",
}


def _lab_note(name: str, labtype) -> str:
    """The AI note on a lab name that no table reads (L-11)."""
    if name in NOT_LABS:
        return NOT_LABS[name]
    if re.search(r"\burin|CSF|cerebrospinal|fluid", name, re.IGNORECASE):
        return "Not a blood test (L-11)"
    if labtype == 2:
        return "A drug or toxin level: no CLIF 2.1 lab_category (L-11)"
    if labtype == 7:
        return (
            "Reported with the blood gas (eICU lab type 7): no CLIF 2.1 lab_category, and "
            "respiratory_support does not read it (L-11)"
        )
    return "No CLIF 2.1 lab_category (L-11)"


def labs(ctx: Context) -> list[Sheet]:
    m = ctx.mapping("labs")
    reference = load_schema("labs")["lab_reference_units"]
    f = ctx.lab.with_columns(
        normalize_unit("unit").alias("norm"), reported_number("value").alias("x")
    )
    by_name = f.group_by("labname").agg(
        pl.col("n").sum(), pl.col("labtypeid").sort_by("n", descending=True).first()
    )
    totals = {
        r["labname"]: (r["n"], r["labtypeid"]) for r in by_name.iter_rows(named=True)
    }
    units = f.group_by("labname", "norm").agg(pl.col("n").sum())
    uom = defaultdict(list)
    for name, unit, n in units.sort(
        "labname", "n", "norm", descending=[False, True, False]
    ).iter_rows():
        uom[name].append((unit, n))

    def uom_text(name):
        vs = uom.get(name, [])
        return "; ".join(f"{u or '(blank)'}: {n:,}" for u, n in vs[:8]) + (
            f"; … {len(vs) - 8} more" if len(vs) > 8 else ""
        )

    sheet = Sheet(
        "labs",
        "Source counts appear once per lab name. Eligible counts apply the unit and same-minute rules "
        "before revision selection and deduplication. Mapped value distributions use eligible rows "
        "and converted numeric magnitudes.",
        [
            "lab_category",
            "decision",
            "lab_order_category",
            "labname",
            "labtypeid",
            "source_count",
            "unit_match_count",
            "eligible_count",
            "value_instances",
            "uom_instances",
            "target_uom",
            "conversion_multiplier",
        ],
        vocab={
            "lab_category": "labs.lab_category",
            "decision": "decision",
            "lab_order_category": "labs.lab_order_category",
        },
    )
    accepted = defaultdict(set)  # labname -> reported units some entry reads
    for it in m["labs"]:
        accepted[it["labname"]] |= set(map(str, it["units"]))
    seen = set()
    for j, it in enumerate(m["labs"]):
        name, cat, spec = (
            it["labname"],
            it["lab_category"],
            {str(k): float(v) for k, v in it["units"].items()},
        )
        rows = f.filter(pl.col("labname") == name)
        if "*" not in spec:
            rows = rows.filter(pl.col("norm").is_in(list(spec)))
            factor = pl.col("norm").replace_strict(spec, return_dtype=pl.Float64)
        else:
            factor = pl.lit(spec["*"])
        unit_count = int(rows["n"].sum())
        if "not_drawn_with" in it:
            source = ctx.scan("lab")
            minute = ["patientunitstayid", "labresultoffset"]
            blocked = (
                source.filter(pl.col("labname").is_in(it["not_drawn_with"]))
                .select(minute)
                .unique()
            )
            eligible = source.filter(pl.col("labname") == name).join(
                blocked, on=minute, how="anti"
            )
            eligible = eligible.with_columns(
                normalize_unit("labmeasurenameinterface").alias("norm")
            )
            if "*" not in spec:
                eligible = eligible.filter(pl.col("norm").is_in(list(spec)))
            rows = frequencies(
                eligible, ["norm"], pl.col("labresulttext")
            ).with_columns(reported_number("value").alias("x"))
        if "below" in it:
            factor = (
                pl.when(pl.col("x") < it["below"])
                .then(pl.lit(float(it["below_factor"])))
                .otherwise(factor)
            )
        converted = (pl.col("x") * factor).cast(pl.String)
        rows = rows.with_columns(
            pl.when(pl.col("x").is_not_null())
            .then(converted)
            .otherwise(pl.col("value"))
            .alias("value"),
            pl.lit(1).alias("k"),
        )
        stats = instances(rows, ["k"], lambda e: e.cast(pl.Float64, strict=False)).get(
            (1,), ""
        )
        conversion = "; ".join(
            f"{u or '(blank)'} ×{x:g}" if u != "*" else f"any unit ×{x:g}"
            for u, x in spec.items()
        )
        if "below" in it:
            conversion += f"; values below {it['below']:g}: ×{it['below_factor']:g}"
        convert = any(x != 1 for x in spec.values()) or "below" in it
        decision = (
            "SPECIAL"
            if "not_drawn_with" in it
            else ("TO MAP, CONVERT UOM" if convert else "TO MAP, AS IS")
        )
        note = ctx.notes("labs", "labs", j)
        if "not_drawn_with" in it:
            note = join(
                note,
                f"Read only when none of {', '.join(it['not_drawn_with'])} was drawn in the same unit stay at "
                "the same minute. The audit found 58,729 Total CO2 results after all exclusions and deduplication",
            )
        if name not in seen and "*" not in accepted[name]:
            left = [(u, n) for u, n in uom.get(name, []) if u not in accepted[name]]
            if left:
                note = join(
                    note,
                    "Units not read: "
                    + "; ".join(f"{u or '(blank)'} ({n:,})" for u, n in left[:6])
                    + (f"; … {len(left) - 6} more" if len(left) > 6 else ""),
                )
        if convert:
            examples = {
                "troponin_i": "<0.01 ng/mL represents <10 ng/L",
                "troponin_t": "<0.01 ng/mL represents <10 ng/L",
                "calcium_ionized": "1 mmol/L represents 4.008 mg/dL",
                "magnesium": "1 mEq/L represents 1.215 mg/dL",
                "crp": "1 mg/dL represents 10 mg/L",
            }
            discrepancies = {
                "troponin_i": (189040, 45191),
                "troponin_t": (39743, 12507),
                "calcium_ionized": (108099, 186),
                "magnesium": (13400, 18),
                "crp": (9084, 209),
            }
            note = join(
                note,
                "Only the numeric magnitude is converted. The text retains the source magnitude "
                "and any inequality sign beside the new unit.",
                examples.get(cat),
            )
            if cat in discrepancies:
                different, qualified = discrepancies[cat]
                note = join(
                    note,
                    f"Across this category, the audit found {different:,} final results with "
                    f"different text and numeric magnitudes. Of these, {qualified:,} contained < or >",
                )
        if name in {"potassium", "bicarbonate"}:
            evidence = {
                "potassium": "2,768 rows, median 3.9",
                "bicarbonate": "1,795 rows, median 25",
            }
            note = join(
                note,
                f"The multiplier of 1 assumes meq/ml is a source labeling error "
                f"({evidence[name]} in the audit). Please confirm the intended unit",
            )
        if cat.endswith("_absolute") and name in {
            "-lymphs",
            "-monos",
            "-eos",
            "-basos",
        }:
            evidence = {
                "-lymphs": "707 labeled x 10",
                "-monos": "709 labeled x 10",
                "-eos": "722 labeled 10",
                "-basos": "847 labeled 10",
            }
            note = join(
                note,
                f"Review the excluded results ({evidence[name]}). Each had a "
                "same-minute WBC count at least as high. Could these be absolute counts?",
                "The median ratio to WBC was 0.143 versus 0.139 for accepted 1000/µL results"
                if name == "-lymphs"
                else "",
            )
        first_rule = name not in seen
        seen.add(name)
        total, labtype = totals.get(name, (0, None))
        sheet.add(
            cat,
            decision,
            m["order_category"].get(cat),
            name,
            labtype,
            total if first_rule else None,
            unit_count,
            int(rows["n"].sum()),
            stats,
            uom_text(name),
            reference.get(cat),
            conversion,
            note=join(note, _absent(total)),
        )

    rs = ctx.mapping("respiratory_support")
    elsewhere = defaultdict(list)  # lab name -> (respiratory_support column, units)
    for col, sources in rs["numeric"].items():
        for src in sources:
            if src["table"] == "lab":
                elsewhere[src["label"]].append((col, src["units"]))
    for src in rs["o2_flow_or_percent"]["sources"]:
        if src["table"] == "lab":
            elsewhere[src["label"]].append(
                (
                    "lpm_set or fio2_set by value, percent sign and device (RS-7)",
                    src["units"],
                )
            )

    def read_for(targets) -> str:
        if len({col for col, _ in targets}) == 1:
            return f"Read by respiratory_support for {targets[0][0]} (RS-3)"
        return (
            "Read by respiratory_support by reported unit: "
            + "; ".join(
                f"{col} when in "
                + ", ".join(str(u) if str(u) else "(blank)" for u in units)
                for col, units in targets
            )
            + " (RS-3)"
        )

    raw = instances(f, ["labname"], reported_number_expr)
    rest = sorted((n, name) for name, (n, _) in totals.items() if name not in accepted)
    for n, name in sorted(rest, key=lambda x: (-x[0], x[1])):
        if name in elsewhere:
            decision = "MAPPED ELSEWHERE"
            note = read_for(elsewhere[name])
        else:
            decision = NO_MAPPING
            note = _lab_note(name, totals[name][1])
        sheet.add(
            None,
            decision,
            None,
            name,
            totals[name][1],
            n,
            None,
            None,
            raw.get((name,), ""),
            uom_text(name),
            None,
            None,
            note=note,
        )
    used = {it["lab_category"] for it in m["labs"]}
    svo2 = int(ctx.nurse.filter(pl.col("label") == "SVO2")["n"].sum())
    for cat in reference:
        if cat not in used:
            sheet.add(
                cat,
                "NOT AVAILABLE",
                None,
                None,
                None,
                None,
                None,
                None,
                "",
                "",
                reference[cat],
                None,
                note=join(NOT_AVAILABLE_LABS.get(cat, "No eICU lab").format(svo2=svo2)),
            )
    return [sheet]


def reported_number_expr(e: pl.Expr) -> pl.Expr:
    """reported_number for an expression: '1.17' -> 1.17, '<0.01' -> 0.01, 'see note' -> null."""
    return (
        e.str.replace_all(",", "")
        .str.extract(r"([-+]?\d*\.?\d+)", 1)
        .cast(pl.Float64, strict=False)
    )


# ---------------------------------------------------------------------------------------------------
# respiratory_support

NOT_RESPIRATORY = {  # AI notes on respiratoryCharting labels that no table reads (RS-3)
    "RR (patient)": "Not read: the spontaneous rate, also charted for patients on nasal cannula or room air; "
    "vitals has respiratory rate (RS-3). Open question: see ISSUES LOG",
    "Vti": "Not read: an inspired volume (RS-3)",
    "Adult Con Pt/Vent InspiratorTV": "Not read: an inspired volume (RS-3)",
    "Tidal Volume, Delivered": "Not read: an inspired volume (RS-3)",
    "Inspiratory Pressure, Set": "Not read: 78% of its values are zeros (RS-3)",
}
CONVERSIONS = {
    "fraction_or_percent": "0.21-1 kept as a fraction, 21-100 divided by 100, other values dropped (RS-6)",
    "litres_or_ml": "values in (0, 3] are litres and multiplied by 1000 (RS-6)",
}
DEVICE_NOTES = [  # (pattern, AI note) on device texts, in the vocabulary RS-4 adopted
    (
        r"\bventuri|\bventi\b|\bvm\b",
        "Venturi masks are Other (mCIDE 2.1 example, RS-4)",
    ),
    (r"t-?piece", "T-pieces are Trach Collar (mCIDE 2.1 example, RS-4)"),
    (r"oxymi[sz]er", "Oxymizer is Face Mask (mCIDE vocabulary, RS-4)"),
]


def _respiratory_site_evidence(ctx, src):
    label = src["label"]
    hospitals = ctx.scan("patient").select("patientunitstayid", "hospitalid")
    rows = ctx.scan("respiratoryCharting").filter(
        pl.col("respchartvaluelabel") == label
    )
    rows = rows.join(hospitals, on="patientunitstayid", how="left")
    if "hospitals" in src:
        rows = rows.filter(pl.col("hospitalid").is_in(src["hospitals"]))
    else:
        rows = rows.filter(
            ~pl.col("hospitalid").is_in(src["not_hospitals"]).fill_null(False)
        )
    freq = frequencies(rows, ["respchartvaluelabel"], pl.col("respchartvalue"))
    stats = instances(freq, ["respchartvaluelabel"], charted_number)
    return int(freq["n"].sum()), stats.get((label,), "")


def respiratory_support(ctx: Context) -> list[Sheet]:
    rs = ctx.mapping("respiratory_support")
    rc = ctx.respiratory.group_by("label", "value").agg(pl.col("n").sum())
    rc_stats = instances(rc, ["label"], charted_number)
    rc_counts = dict(rc.group_by("label").agg(pl.col("n").sum()).iter_rows())
    sheet = Sheet(
        "respiratory_support",
        "Each respiratory_support column and its eICU sources in precedence order (rank), and every other "
        "respiratoryCharting label (RS-1 ... RS-13). Numeric rules show source records and records meeting site and unit criteria before parsing or precedence. Value distributions use the latter population.",
        [
            "variable",
            "decision",
            "table",
            "label",
            "units",
            "rank",
            "source_count",
            "eligible_count",
            "value_instances",
        ],
        vocab={"variable": "respiratory_support.column", "decision": "decision"},
    )
    used = set()

    def lab_source(src):
        units = [str(u) for u in src["units"]]
        rows = ctx.lab.filter(
            (pl.col("labname") == src["label"]) & pl.col("unit").is_in(units)
        )
        stats = instances(
            rows.with_columns(pl.lit(1).alias("k")), ["k"], charted_number
        ).get((1,), "")
        return int(rows["n"].sum()), stats, ", ".join(u or "(blank)" for u in units)

    def counts(src):
        if src["table"] == "lab":
            return lab_source(src)
        if src["table"] == "respiratoryCharting":
            used.add(src["label"])
            return (
                rc_counts.get(src["label"], 0),
                rc_stats.get((src["label"],), ""),
                None,
            )
        rows = (
            ctx.nurse.filter(pl.col("label") == src["label"])
            .group_by("label", "value")
            .agg(pl.col("n").sum())
        )
        stats = instances(rows, ["label"], charted_number).get((src["label"],), "")
        return int(rows["n"].sum()), stats, None

    for col, sources in rs["numeric"].items():
        for rank, src in enumerate(sources, 1):
            n, stats, units = counts(src)
            eligible = n
            if src["table"] == "lab":
                n = int(ctx.lab.filter(pl.col("labname") == src["label"])["n"].sum())
            if "hospitals" in src or "not_hospitals" in src:
                eligible, stats = _respiratory_site_evidence(ctx, src)
            decision = (
                "TO MAP, CONVERT UOM"
                if "convert" in src
                else "SPECIAL"
                if "hospitals" in src or "not_hospitals" in src
                else "TO MAP, AS IS"
            )
            extra = []
            if "convert" in src:
                extra.append(CONVERSIONS[src["convert"]])
            if "hospitals" in src:
                extra.append(
                    f"Read only at hospitals {', '.join(map(str, src['hospitals']))} (RS-13)"
                )
            if "not_hospitals" in src:
                extra.append(
                    f"Not read at hospitals {', '.join(map(str, src['not_hospitals']))} (RS-13)"
                )
            if src["table"] == "respiratoryCharting" and src["label"] == "LPM O2":
                extra.append(
                    "The audit found 5,938 final flows above 60 L/min, including 2,892 at 100. Of 702 distinct stay-minute-value combinations with unmarked LPM O2 above 60 through 100 and simultaneous usable charted FiO₂, 424 matched the percentage."
                )
            if col == "fio2_set" and src["label"] == "FiO2":
                extra.append(
                    "After parsing, rank 1 charting covered 67,888 hospitalizations and rank 5 lab data covered 77,185. The current order favors charted settings at shared minutes."
                )
            sheet.add(
                col,
                decision,
                src["table"],
                src["label"],
                units,
                rank,
                n,
                eligible,
                stats,
                note=join(
                    *extra, ctx.notes("respiratory_support", "numeric", col, rank - 1)
                ),
            )
    o2 = rs["o2_flow_or_percent"]
    rule = (
        f"Unmarked values from 0 through {o2['flow_max']} supply flow. Values from "
        f"{o2['percent_min']} through 100 supply FiO₂ after division by 100. "
        f"At {', '.join(o2['flow_only_with_device'])}, FiO₂ requires a percent mark. "
        "Other values are discarded, including 10% and an unmarked 40 on High Flow NC. "
        "These sources rank after the dedicated fields."
    )
    for rank, src in enumerate(o2["sources"], 1):
        n, stats, units = counts(src)
        total = (
            int(ctx.lab.filter(pl.col("labname") == src["label"])["n"].sum())
            if src["table"] == "lab"
            else n
        )
        evidence = (
            "The audit found 820 flow and 6,402 FiO₂ candidates before source selection"
            if src["table"] == "lab"
            else "The audit found 1,436,168 flow and 538,218 FiO₂ candidates after excluding 5,718 unmarked values on High Flow NC"
        )
        sheet.add(
            "lpm_set / fio2_set",
            "SPECIAL",
            src["table"],
            src["label"],
            units,
            rank,
            total,
            n,
            stats,
            note=join(
                rule,
                evidence,
                ctx.notes(
                    "respiratory_support", "o2_flow_or_percent", "sources", rank - 1
                ),
            ),
        )
    for rank, src in enumerate(rs["devices"]["sources"], 1):
        n, _, _ = counts(src)
        sheet.add(
            "device_name / device_category",
            "SPECIAL",
            src["table"],
            src["label"],
            None,
            rank,
            n,
            None,
            "see the device_category tab",
            note=join(
                ctx.notes("respiratory_support", "devices", "sources", rank - 1),
                "Texts on device_category (RS-4)",
            ),
        )
    for rank, label in enumerate(rs["modes"]["labels"], 1):
        used.add(label)
        sheet.add(
            "mode_name / mode_category",
            "SPECIAL",
            "respiratoryCharting",
            label,
            None,
            rank,
            rc_counts.get(label, 0),
            None,
            "see the mode_category tab",
            note=join(
                ctx.notes("respiratory_support", "modes", "labels", rank - 1),
                "Texts on mode_category (RS-9)",
            ),
        )
    for rank, label in enumerate(rs["vent_brand"]["labels"], 1):
        used.add(label)
        sheet.add(
            "vent_brand_name",
            "TO MAP, AS IS",
            "respiratoryCharting",
            label,
            None,
            rank,
            rc_counts.get(label, 0),
            None,
            rc_stats.get((label,), ""),
            note=join(
                ctx.notes("respiratory_support", "vent_brand", head=True),
                "Not read: " + ", ".join(rs["vent_brand"]["not_brands"]),
            ),
        )
    for label in rs["tracheostomy"]["respiratoryCharting"]:
        used.add(label)
        sheet.add(
            "tracheostomy",
            "SPECIAL",
            "respiratoryCharting",
            label,
            None,
            None,
            rc_counts.get(label, 0),
            None,
            rc_stats.get((label,), ""),
            note="Values on the tracheostomy tab (RS-10)",
        )
    care = (
        ctx.scan("respiratoryCare")
        .select(pl.col("airwaytype").is_not_null().sum())
        .collect()
        .item()
    )
    sheet.add(
        "tracheostomy",
        "SPECIAL",
        "respiratoryCare",
        "airwaytype",
        None,
        None,
        care,
        None,
        "see the tracheostomy tab",
        note="Values on the tracheostomy tab (RS-10)",
    )
    imv = rs["imv_inference"]
    sheet.add(
        "device_category",
        "SPECIAL",
        "(rule)",
        "IMV inferred from settings",
        None,
        None,
        None,
        None,
        "",
        note=join(
            f"At a minute with no classified device: IMV if tidal_volume_set >= {imv['tidal_volume_set_min']} mL, "
            f"pressure_control_set > {imv['pressure_control_set_above']}, or the mode is one of "
            f"{', '.join(imv['mode_categories'])} (RS-8). The audit counted 1,314,028 inferred IMV rows, including 33 with a device name. Only inferred IMV appeared in 34,266 admissions. In 45 rows, set tidal volume was at least 100 mL alongside room air, nasal cannula, high-flow cannula or face mask.",
        ),
    )
    for device, mode in rs["device_modes"].items():
        sheet.add(
            "mode_category",
            "SPECIAL",
            "(rule)",
            f"device_category {device} with no mode charted",
            None,
            None,
            None,
            None,
            "",
            note=f"mode_category {mode}, mode_name empty (CLIF guide step 8, RS-9). Open question: see ISSUES LOG",
        )

    elsewhere = {
        it["label"]: f"patient_assessments: {it['category']}"
        for it in ctx.mapping("patient_assessments")["assessments"]
        if it["table"] == "respiratoryCharting"
    }
    elsewhere |= {
        label: "position (PO-1)"
        for label in ctx.mapping("position")["respiratory_charting"]
    }
    audit_notes = {
        "NIV Setting Total RR_5": "In the audit trial this last-ranked source supplied 2,169 additional rates across 395 stays. The maximum charted rate was 916.",
        "NIV Setting Spont Exp Vt_5": "With the existing volume conversion this last-ranked source supplied 2,161 additional tidal volumes across 391 stays in the audit trial.",
        "RT Vent On/Off": "In the audit, 58,316 of 60,101 entries shared a minute with usable charted FiO₂.",
    }
    for label, n in sorted(rc_counts.items(), key=lambda kv: (-kv[1], kv[0])):
        if label in used:
            continue
        if label in elsewhere:
            sheet.add(
                None,
                "MAPPED ELSEWHERE",
                "respiratoryCharting",
                label,
                None,
                None,
                n,
                None,
                rc_stats.get((label,), ""),
                note=elsewhere[label],
            )
        else:
            sheet.add(
                None,
                NO_MAPPING,
                "respiratoryCharting",
                label,
                None,
                None,
                n,
                None,
                rc_stats.get((label,), ""),
                note=audit_notes.get(label) or NOT_RESPIRATORY.get(label, "Not read"),
            )
    return [sheet, *devices_and_modes(ctx, rs)]


def devices_and_modes(ctx: Context, rs: dict) -> list[Sheet]:
    sources = rs["devices"]["sources"]
    parts = []
    for table, freq in (
        ("respiratoryCharting", ctx.respiratory),
        ("nurseCharting", ctx.nurse),
    ):
        labels = [s["label"] for s in sources if s["table"] == table]
        parts.append(
            freq.filter(pl.col("label").is_in(labels))
            .select("label", "value", "n")
            .with_columns(pl.lit(table).alias("table"))
        )
    texts = (
        pl.concat(parts)
        .with_columns(normalise(pl.col("value")).alias("text"))
        .filter(pl.col("text").is_not_null() & (pl.col("text") != ""))
        .group_by("table", "label", "text")
        .agg(pl.col("n").sum())
    )
    category = {t: c for c, ts in rs["devices"]["categories"].items() for t in ts}
    not_devices = set(rs["devices"]["not_devices"])
    trach = rs["tracheostomy"]["device_texts"]
    trach_of = {t: 1 for t in trach["present"]} | {t: 0 for t in trach["absent"]}
    by_text = defaultdict(
        lambda: {"n": 0, "rc": 0, "nc": 0, "labels": defaultdict(int)}
    )
    for table, label, text, n in texts.iter_rows():
        d = by_text[text]
        d["n"] += n
        d["rc" if table == "respiratoryCharting" else "nc"] += n
        d["labels"][label] += n
    sheet = Sheet(
        "device_category",
        "Device texts (trimmed, spaces collapsed, lower case) from the device labels → device_category, "
        "and whether a text names a tracheostomy (RS-4, RS-10)",
        ["label", "device_name", "count", "device_category", "tracheostomy"],
        vocab={"device_category": "respiratory_support.device_category"},
    )
    rest = [0, 0]
    for text, d in sorted(by_text.items(), key=lambda kv: (-kv[1]["n"], kv[0])):
        reviewed = d["rc"] > 0 or d["nc"] >= 20
        if text not in category and text not in not_devices and not reviewed:
            rest[0] += 1
            rest[1] += d["n"]
            continue
        labels = "; ".join(
            f"{lab} ({n:,})"
            for lab, n in sorted(d["labels"].items(), key=lambda kv: (-kv[1], kv[0]))
        )
        if text in category:
            cat = category[text]
            note = next((nt for p, nt in DEVICE_NOTES if re.search(p, text)), "")
        elif text in not_devices:
            cat, note = (
                NO_MAPPING,
                "A number or flow, which names no device: not read (RS-4)",
            )
        else:
            cat, note = (
                None,
                "Reviewed and left unclassified: device_name kept, device_category null (RS-4)",
            )
        sheet.add(labels, shown(text), d["n"], cat, trach_of.get(text), note=note)
    if rest[0]:
        sheet.add(
            "nurseCharting: O2 Admin Device",
            f"({rest[0]:,} other texts, each charted fewer than 20 times)",
            rest[1],
            None,
            None,
            note="Not reviewed: device_name kept, device_category null (RS-4)",
        )

    modes = rs["modes"]
    mode_of = {t: c for c, ts in modes["categories"].items() for t in ts}
    mt = (
        ctx.respiratory.filter(pl.col("label").is_in(modes["labels"]))
        .with_columns(normalise(pl.col("value")).alias("text"))
        .filter(pl.col("text").is_not_null() & (pl.col("text") != ""))
        .group_by("label", "text")
        .agg(pl.col("n").sum())
        .sort("n", "label", "text", descending=[True, False, False])
    )
    mode_sheet = Sheet(
        "mode_category",
        "Ventilator mode texts (trimmed, spaces collapsed, lower case) → mode_category (RS-9)",
        ["label", "mode_name", "count", "mode_category"],
        vocab={"mode_category": "respiratory_support.mode_category"},
    )
    for label, text, n in mt.iter_rows():
        if text in mode_of:
            cat, note = mode_of[text], ""
        elif text in modes["not_modes"]:
            cat, note = NO_MAPPING, "A retracted entry: not read"
        else:
            cat, note = None, "Not listed: mode_name kept, mode_category null"
        mode_sheet.add(label, shown(text), n, cat, note=note)
    for device, mode in rs["device_modes"].items():
        mode_sheet.add(
            "(no mode charted)",
            f"(device_category {device})",
            None,
            mode,
            note="mode_name empty (CLIF guide step 8, RS-9). Open question: see ISSUES LOG",
        )

    tr = rs["tracheostomy"]
    trach_sheet = Sheet(
        "tracheostomy",
        "Airway values → tracheostomy (1 present, 0 absent); 1 wins at a minute (RS-10)",
        ["table", "label", "value", "count", "tracheostomy"],
    )
    care = (
        ctx.scan("respiratoryCare")
        .group_by(blank_to_null("airwaytype").alias("v"))
        .agg(pl.len().alias("n"))
        .collect()
        .sort("n", "v", descending=[True, False], nulls_last=True)
    )
    spec = tr["respiratoryCare"]
    for v, n in care.iter_rows():
        flag = 1 if v in spec["present"] else 0 if v in spec["absent"] else None
        trach_sheet.add(
            "respiratoryCare",
            "airwaytype",
            shown(v),
            n,
            flag,
            note=(
                "The current rule counts cricothyrotomy as tracheostomy. Removing this source reduced positive flags by nine in the audit trial."
                if v == "Cricothyrotomy"
                else ""
                if flag is not None
                else "Not read"
            ),
        )
    for label, spec in tr["respiratoryCharting"].items():
        vals = (
            ctx.respiratory.filter(pl.col("label") == label)
            .with_columns(normalise(pl.col("value")).alias("text"))
            .group_by("text")
            .agg(pl.col("n").sum())
            .sort("n", "text", descending=[True, False])
        )
        for text, n in vals.iter_rows():
            flag = (
                1 if text in spec["present"] else 0 if text in spec["absent"] else None
            )
            trach_sheet.add(
                "respiratoryCharting",
                label,
                shown(text),
                n,
                flag,
                note=join(
                    ctx.notes(
                        "respiratory_support",
                        "tracheostomy",
                        "respiratoryCharting",
                        label,
                        head=True,
                    )
                )
                if flag is not None
                else "Not read",
            )
    for text in trach["present"] + trach["absent"]:
        trach_sheet.add(
            "(device texts)",
            "device labels",
            text,
            by_text[text]["n"] if text in by_text else 0,
            trach_of[text],
            note="A device text that names the airway (CLIF guide step 5)",
        )
    return [sheet, mode_sheet, trach_sheet]


# ---------------------------------------------------------------------------------------------------
# medication_admin_continuous and medication_admin_intermittent

ROUTE_OUTCOMES = {  # route class -> what happens to the order (MI-7 ... MI-9)
    "no_category": "Passes the route test with no CLIF category",
    "unknown": "Passes the route test with an unknown or ambiguous route",
    "local": "Excluded as a local route (MI-8)",
    "continuous": "Excluded from intermittent orders by route (MI-9). Infusions come independently from infusionDrug",
}
UNIT_OUTCOMES = {
    "rate": "excluded: a rate, so a continuous order (MI-9)",
    "unparsed": "dose and unit left empty (MI-10)",
}


def _why(n) -> str:
    """The patterns that decided a name, or why it is not mapped."""
    if n.step != meds.UNMATCHED:
        return "; ".join(f"{s}: {p}" for s, p in n.rules if s != "composition")
    composition = dict(n.rules).get("composition")
    return {
        "dextrose none": "dextrose without a strength",
        "several": "more than one base fluid",
    }.get(composition, "no rule matched")


def _rules_sheet(title: str, about: str, rules, compared) -> Sheet:
    sheet = Sheet(
        title,
        about,
        [
            "rule",
            "step",
            "result",
            "pattern_or_name",
            "reading",
            "names",
            "count",
            "most_frequent_names",
        ],
    )
    for r in rules:
        sheet.add(
            r.id,
            r.step,
            (
                f"{r.result}. Multiply by the documented tablet count for each component dose"
                if r.step == "3 Combination" and r.result.endswith("per tablet")
                else r.result
            ),
            r.pattern,
            r.reading,
            len(r.names),
            sum(n.rows for n in r.names),
            meds.examples(r, compared),
            note=r.note,
        )
    return sheet


def _names_sheet(title: str, about: str, names) -> Sheet:
    sheet = Sheet(
        title,
        about,
        ["drugname", "result", "step", "rules", "patterns_or_why_not", "count"],
        review=False,
    )
    for n in sorted(
        names, key=lambda n: (n.result == meds.NOT_MAPPED, n.result, -n.rows, n.raw)
    ):
        sheet.add(
            n.shown or MISSING,
            n.result,
            n.step,
            ", ".join(n.ids),
            _why(n),
            n.rows,
            note=n.notes,
        )
    return sheet


def _top_names(names, top: int = TOP) -> str:
    names = sorted(names, key=lambda n: (-n.rows, n.raw))
    return "; ".join(f"{n.shown} ({n.rows:,})" for n in names[:top]) + (
        f"; … {len(names) - top:,} more" if len(names) > top else ""
    )


def medications(ctx: Context) -> tuple[list[Sheet], list]:
    path = ctx.config.mappings_path
    cont = MedicationAdminContinuousTransformer(ctx.config)
    inter = MedicationAdminIntermittentTransformer(ctx.config)
    c_rules, c_names = meds.continuous(cont, path / "medication_admin_continuous.yaml")
    i_rules, i_names = meds.intermittent(
        inter, path / "medication_admin_intermittent.yaml"
    )
    meds.number(c_rules, "C")
    meds.number(i_rules, "I")
    sheets = [
        _continuous_categories(ctx, cont, c_names),
        _rules_sheet(
            "med_rules_continuous",
            "The name rules of medication_admin_continuous in the order they apply, each with the infusionDrug "
            "names it decides; count = infusionDrug rows (MC-2, MC-3)",
            c_rules,
            meds.base_name,
        ),
        _names_sheet(
            "med_names_continuous",
            "Every infusionDrug name, its result and the rules (med_rules_continuous) that decided it",
            c_names,
        ),
        _intermittent_categories(ctx, inter, i_names),
        _rules_sheet(
            "med_rules_intermittent",
            "The name rules of medication_admin_intermittent in the order they apply, each with the medication "
            "names it decides; count = non-cancelled orders (MI-4, MI-9, MI-11)",
            i_rules,
            meds.collapse,
        ),
        _names_sheet(
            "med_names_intermittent",
            "Every medication name, its result and the rules (med_rules_intermittent) that decided it",
            i_names,
        ),
        _hicl(ctx, inter),
        *_medication_evidence(ctx, cont, inter),
        *_routes_and_units(ctx, cont, inter, c_names),
    ]
    return sheets, c_names


def _continuous_categories(ctx: Context, t, names) -> Sheet:
    m = t.mapping
    schema = load_schema("medication_admin_continuous")
    groups = schema["med_category_to_group_mapping"]
    cats = next(c for c in schema["columns"] if c["name"] == "med_category")[
        "permissible_values"
    ]
    by_cat = defaultdict(list)
    for n in names:
        by_cat[n.result].append(n)
    exceptions = defaultdict(list)
    for name, cat in m["exceptions"].items():
        if cat:
            exceptions[cat].append(name)
    sheet = Sheet(
        "med_category_continuous",
        "Each CLIF continuous med_category: the name patterns that give it, the dose units it accepts, and "
        "the infusionDrug names and rows mapped to it (MC-2 ... MC-7)",
        [
            "med_category",
            "med_group",
            "decision",
            "patterns",
            "dose_units",
            "names",
            "count",
            "most_frequent_names",
        ],
        vocab={
            "med_category": "medication_admin_continuous.med_category",
            "decision": "decision",
        },
    )
    for cat in cats:
        spec = m["medications"].get(cat, {})
        patterns = " | ".join(spec.get("patterns", []))
        if not spec.get("patterns") and spec:
            patterns = "(base fluid: by the fluids the name mentions, MC-3)"
        if exceptions[cat]:
            patterns = join(
                patterns,
                "exceptions: " + "; ".join(meds.redact(x) for x in exceptions[cat]),
            )
        found = by_cat.get(cat, [])
        decision = "TO MAP, AS IS" if found else "NOT AVAILABLE"
        note = ctx.notes("medication_admin_continuous", "medications", cat)
        if "group" in spec:
            note = join(
                note,
                f"Permissible groups include {groups.get(cat)}. The configured group is {spec['group']}.",
            )
        if spec and not found:
            note = join("Listed in the mapping, but no eICU name maps to it", note)
        sheet.add(
            cat,
            spec.get("group", groups.get(cat)),
            decision,
            patterns or None,
            ", ".join(spec.get("units", [])) or None,
            len(found),
            sum(n.rows for n in found),
            _top_names(found),
            note=note,
        )
    return sheet


def _nameless_orders(ctx: Context, codes: list[int]) -> pl.DataFrame:
    hospitals = ctx.scan("patient").select("patientunitstayid", "hospitalid")
    return (
        ctx.scan("medication")
        .filter(
            pl.col("drugname").is_null()
            & (pl.col("drugordercancelled") == "No")
            & pl.col("drughiclseqno").is_in(codes)
        )
        .join(hospitals, on="patientunitstayid", how="inner")
        .group_by("drughiclseqno", "hospitalid")
        .agg(pl.len().alias("n"))
        .collect(engine="streaming")
    )


def _intermittent_categories(ctx: Context, t, names) -> Sheet:
    m = t.mapping
    cats = next(
        c
        for c in load_schema("medication_admin_intermittent")["columns"]
        if c["name"] == "med_category"
    )["permissible_values"]
    retained = dict(
        t.transform()
        .group_by("med_category")
        .agg(pl.col("med_name").is_null().sum())
        .collect()
        .iter_rows()
    )
    codes = defaultdict(list)
    for section in ("hicl", "hicl_other_tables"):
        for cat, cs in m[section].items():
            codes[cat] += cs
    nameless = _nameless_orders(ctx, sorted({c for cs in codes.values() for c in cs}))
    excluded = {(c, h) for c, hs in m["hicl_excluded_hospitals"].items() for h in hs}
    by_code = defaultdict(int)
    for code, hospital, n in nameless.iter_rows():
        if (code, hospital) not in excluded:
            by_code[code] += n
    by_cat = defaultdict(list)
    for n in names:
        if n.result != meds.NOT_MAPPED:
            for cat in n.result.split(" + "):
                by_cat[cat].append(n)
    sheet = Sheet(
        "med_category_intermittent",
        "Intermittent orders identified by name or HICL code. The last HICL count shows final rows after all filters and deduplication (MI-4 to MI-6, MI-12).",
        [
            "med_category",
            "med_group",
            "decision",
            "patterns",
            "hicl_codes",
            "names",
            "count_by_name",
            "identified_by_hicl",
            "final_rows_by_hicl",
            "most_frequent_names",
        ],
        vocab={
            "med_category": "medication_admin_intermittent.med_category",
            "decision": "decision",
        },
    )
    for cat in cats:
        found = by_cat.get(cat, [])
        hicl = sum(by_code[c] for c in codes.get(cat, []))
        vetoes = [
            f"{code} ({by_code[code]:,} orders)"
            for code in codes.get(cat, [])
            if code in m["continuous"]["hicl"] and by_code[code]
        ]
        decision = "TO MAP, AS IS" if found or hicl else "NOT AVAILABLE"
        sheet.add(
            cat,
            m["med_group"].get(cat),
            decision,
            " | ".join(m["drug_patterns"].get(cat, [])) or None,
            ", ".join(map(str, codes.get(cat, []))) or None,
            len(found),
            sum(n.rows for n in found),
            hicl,
            retained.get(cat, 0),
            _top_names(found),
            note=join(
                ctx.notes("medication_admin_intermittent", "drug_patterns", cat),
                "The identified count includes infusion containers excluded from final rows under HICL "
                + ", ".join(vetoes)
                if vetoes
                else "",
            ),
        )
    return sheet


def _hicl(ctx: Context, t) -> Sheet:
    m = t.mapping
    entries = [  # (code, category, list); a combination product's code is under each component
        (c, cat, section)
        for section in ("hicl", "hicl_other_tables")
        for cat, cs in m[section].items()
        for c in cs
    ]
    candidates = {4014: "doxycycline", 2871: "prednisolone"}
    configured = {c for c, _, _ in entries}
    entries.extend(
        (code, cat, "candidate")
        for code, cat in candidates.items()
        if code not in configured
    )
    codes = {c for c, _, _ in entries}
    infusions, combinations = (
        set(m["continuous"]["hicl"]),
        set(m["combinations"]["hicl"]),
    )
    nameless = _nameless_orders(ctx, sorted(codes))
    excluded = defaultdict(set)
    for c, hs in m["hicl_excluded_hospitals"].items():
        excluded[c] |= set(hs)
    named = (
        ctx.scan("medication")
        .filter(
            pl.col("drugname").is_not_null()
            & pl.col("drughiclseqno").is_in(sorted(codes))
        )
        .group_by("drughiclseqno", "drugname")
        .agg(pl.len().alias("n"))
        .collect(engine="streaming")
    )
    other = (
        pl.concat(
            [
                ctx.scan(table)
                .filter(
                    pl.col("drugname").is_not_null()
                    & pl.col("drughiclseqno").is_in(sorted(codes))
                )
                .group_by("drughiclseqno", "drugname")
                .agg(pl.len().alias("n"))
                .collect()
                for table in ("admissionDrug", "allergy")
            ]
        )
        .group_by("drughiclseqno", "drugname")
        .agg(pl.col("n").sum())
    )

    orders = (
        ctx.scan("medication")
        .filter(pl.col("drugname").is_null())
        .select(
            pl.col("medicationid").cast(pl.String).alias("med_order_id"),
            "drughiclseqno",
        )
    )
    kept_counts = (
        t.transform()
        .filter(pl.col("med_name").is_null())
        .join(orders, on="med_order_id", how="inner")
        .group_by("drughiclseqno", "med_category")
        .len()
        .collect()
    )
    final = {(code, cat): n for code, cat, n in kept_counts.iter_rows()}

    def names_of(freq, code):
        rows = freq.filter(pl.col("drughiclseqno") == code).sort(
            "n", "drugname", descending=[True, False]
        )
        top = [
            f"{shown(name.strip())} ({n:,})" for _, name, n in rows.head(3).iter_rows()
        ]
        return "; ".join(top) + (
            f"; … {rows.height - 3} more" if rows.height > 3 else ""
        )

    sheet = Sheet(
        "med_hicl",
        "HICL codes (drughiclseqno) that identify orders whose drug name is suppressed: the category each "
        "gives, and the names recorded with the code elsewhere (MI-5, MI-12)",
        [
            "drughiclseqno",
            "med_category",
            "list",
            "unnamed_orders_after_hospital_veto",
            "names_with_this_code",
            "final_rows",
        ],
        vocab={"med_category": "medication_admin_intermittent.med_category"},
    )
    lists = {
        "candidate": "Unmapped candidate. Confirm identity and local routes using the external name evidence.",
        "hicl": "named with this code in the medication table",
        "hicl_other_tables": "named only in admissionDrug and allergy (MI-12)",
    }
    for code, cat, section in sorted(entries, key=lambda e: (e[2], e[1], e[0])):
        rows = nameless.filter(pl.col("drughiclseqno") == code)
        kept = rows.filter(~pl.col("hospitalid").is_in(sorted(excluded[code])))
        notes = [lists[section]]
        if excluded[code]:
            dropped = int(rows["n"].sum() - kept["n"].sum())
            notes.append(
                f"Not mapped at hospitals {', '.join(map(str, sorted(excluded[code])))}, where its named rows are "
                f"mostly another drug ({dropped:,} orders, MI-5)"
            )
        if code in combinations:
            notes.append(
                "Each component is identified separately. A nameless order lacks a named tablet strength (MI-11)."
            )
        if code in infusions:
            notes.append(
                f"Not mapped: listed under {cat}, but also under continuous.hicl, so its nameless orders are "
                "excluded as infusion containers (MI-9). The continuous table reads infusionDrug independently."
            )
        freq = named if section == "hicl" else other
        sheet.add(
            code,
            NO_MAPPING if code in infusions or section == "candidate" else cat,
            section + ("; continuous.hicl" if code in infusions else ""),
            int(kept["n"].sum()),
            names_of(freq, code),
            final.get((code, cat), 0),
            note=join(
                *notes, f"Candidate category {cat}" if section == "candidate" else ""
            ),
        )
    return sheet


def _medication_evidence(ctx, cont, inter):
    mapping = inter.mapping
    rules = Sheet(
        "med_order_rules",
        "Downstream intermittent eligibility and dispensing rules. Counts are identified order–category pairs satisfying each test before exclusions and may overlap.",
        ["field", "source_value", "current_rule", "matching_pairs"],
    )
    tests = []

    def add(field, value, rule, expr):
        tests.append(expr.fill_null(False).sum().alias(str(len(tests))))
        rules.add(field, value, rule, None)

    for label in mapping["continuous"]["frequencies"]:
        add(
            "frequency",
            label,
            "Exclude continuous frequency",
            _norm("frequency") == label,
        )
    for cat, limit in mapping["continuous"]["max_bolus_dose"].items():
        mass = pl.col("_unit").replace_strict(
            {"mg": 1.0, "mcg": 0.001, "g": 1000.0},
            default=None,
            return_dtype=pl.Float64,
        )
        threshold = limit["max"] * {"mg": 1.0, "mcg": 0.001, "g": 1000.0}[limit["unit"]]
        add(
            "max_bolus_dose",
            cat,
            f"Exclude parsed single-agent mass doses above {limit['max']} {limit['unit']}",
            (pl.col("med_category") == cat)
            & pl.col("_parsed")
            & ~pl.col("_combo")
            & (pl.col("_number") * mass > threshold),
        )
    cc = mapping["catheter_clearance"]
    add(
        "catheter_clearance",
        cc["med_category"],
        f"Exclude unless a single-agent dose exceeds {cc['max']} {cc['unit']}. Count excludes orders already local by route.",
        (pl.col("med_category") == cc["med_category"])
        & pl.col("_local")
        & (pl.col("_route") != "local"),
    )
    for source_field, labels in mapping["dispensing"].items():
        for label in labels:
            add(
                source_field,
                label,
                "Label dispensing if the order survives",
                _norm(source_field) == label,
            )
    counts = inter.annotated().select(tests).collect().row(0)
    for row, count in zip(rules.rows, counts, strict=True):
        row[3] = count

    coverage = Sheet(
        "med_hicl_coverage",
        "Coverage of all noncancelled unnamed inpatient orders before hospital and infusion exclusions.",
        ["code_status", "distinct_codes", "orders"],
        review=False,
    )
    codes = {
        code
        for section in ("hicl", "hicl_other_tables")
        for values in mapping[section].values()
        for code in values
    }
    code = pl.col("drughiclseqno")
    counts = (
        ctx.scan("medication")
        .filter(pl.col("drugname").is_null() & (pl.col("drugordercancelled") == "No"))
        .group_by(
            pl.when(code.is_null())
            .then(pl.lit("Missing"))
            .when(code.is_in(sorted(codes)))
            .then(pl.lit("Configured"))
            .otherwise(pl.lit("Unlisted"))
            .alias("status")
        )
        .agg(code.drop_nulls().n_unique(), pl.len())
        .sort("status")
        .collect()
    )
    for row in counts.iter_rows():
        coverage.add(*row)

    rates = Sheet(
        "med_infusion_rates",
        "All final rows and positive doses by drug and unit. The distribution uses positive doses only. P05 and P95 are the 5th and 95th percentiles.",
        [
            "med_category",
            "med_dose_unit",
            "all_rows",
            "positive_rows",
            "minimum",
            "p05",
            "median",
            "p95",
            "maximum",
        ],
        review=False,
    )
    dose = pl.col("med_dose").filter(pl.col("med_dose") > 0)
    groups = ["med_category", "med_dose_unit"]
    counts = (
        cont.transform()
        .group_by(groups)
        .agg(
            pl.len(),
            dose.len().alias("positive_rows"),
            dose.min().alias("min"),
            dose.quantile(0.05).alias("p05"),
            dose.median().alias("median"),
            dose.quantile(0.95).alias("p95"),
            dose.max().alias("max"),
        )
        .sort(groups)
        .collect()
    )
    for row in counts.iter_rows():
        note = ""
        if row[:2] == ("fentanyl", "mcg/kg/min"):
            note = "Check the recorded unit. The audit found 540 entries above 5 mcg/kg/min. See ISSUES LOG (MC-7)."
        elif row[1] == "ml/hr":
            note = "Pump volume requires a documented concentration to calculate active drug mass (MC-11)."
        rates.add(*row, note=note)
    return [rules, coverage, rates]


def _routes_and_units(ctx: Context, cont, inter, c_names) -> list[Sheet]:
    m = inter.mapping
    dosage = pl.col("dosage").str.strip_chars().str.replace_all(r"\s+", " ")
    a = (
        inter.annotated()
        .group_by(
            _norm("routeadmin").alias("route"),
            dosage.str.extract(DOSE, 3)
            .str.strip_chars()
            .str.to_lowercase()
            .alias("unit"),
        )
        .agg(
            pl.len().alias("n"),
            (pl.col("_combo") & pl.col("med_dose").is_not_null())
            .sum()
            .alias("calculated"),
            (
                pl.col("_range_end").is_not_null()
                & ~pl.col("_unit").is_in(["rate", "unparsed"])
            )
            .sum()
            .alias("range_withheld"),
        )
        .collect(engine="streaming")
    )
    clif_routes = set(inter.clif_routes)
    routes = Sheet(
        "med_route_category",
        "medication.routeadmin (trimmed, spaces collapsed, lower case) → med_route_category, or the class "
        "tested before other exclusions. Counts are identified order–category pairs (MI-7 ... MI-9)",
        ["routeadmin", "count", "med_route_category", "outcome"],
        vocab={
            "med_route_category": "medication_admin_intermittent.med_route_category"
        },
    )
    counts = dict(a.group_by("route").agg(pl.col("n").sum()).iter_rows())
    spec = m["routes"]
    for route, cat in spec["map"].items():
        routes.add(
            route,
            counts.get(route, 0),
            cat if cat in clif_routes else None,
            "mapped" if cat in clif_routes else ROUTE_OUTCOMES[cat],
        )
    other = sum(
        n
        for r, n in counts.items()
        if r is not None and r != "" and r not in spec["map"]
    )
    routes.add("(any other spelling)", other, None, ROUTE_OUTCOMES[spec["default"]])
    routes.add(
        MISSING,
        counts.get(None, 0) + counts.get("", 0),
        None,
        ROUTE_OUTCOMES[spec["missing"]],
    )

    units = Sheet(
        "med_dose_unit",
        "Dose units: the unit in an infusion name's trailing parentheses (continuous, count = rows of mapped "
        "names) and the unit in an order's dosage (intermittent, counts are identified order–category pairs). "
        "Ranges withhold dose and unit. Known combination tablet strengths yield component mg (MC-6, MI-10)",
        [
            "table",
            "eicu_unit",
            "count",
            "med_dose_unit",
            "outcome",
            "component_mg_calculated",
            "listed_unit_range_withheld",
        ],
    )
    by_unit = defaultdict(int)
    for n in c_names:
        if n.result == meds.NOT_MAPPED:
            continue
        found = re.search(UNIT_IN_NAME, n.raw or "")
        by_unit[found.group(1).strip() if found else None] += n.rows
    dose_units = cont.mapping["dose_units"]
    for unit, n in sorted(by_unit.items(), key=lambda kv: (-kv[1], str(kv[0]))):
        if unit in dose_units:
            out = (
                dose_units[unit],
                "mapped; kept only if listed for the drug's category (MC-7)",
            )
        elif unit is None:
            out = (None, "excluded: no unit in the name (MC-6)")
        elif unit == "":
            out = (None, 'excluded: empty "()" (MC-17)')
        else:
            out = (None, "excluded: not a listed rate unit (MC-6)")
        units.add(
            "medication_admin_continuous",
            "(none)" if unit is None else unit or "()",
            n,
            *out,
            None,
            None,
        )
    for unit in dose_units:
        if unit not in by_unit:
            units.add(
                "medication_admin_continuous",
                unit,
                0,
                dose_units[unit],
                "Mapped spelling absent from mapped names",
                None,
                None,
            )
    counts = dict(a.group_by("unit").agg(pl.col("n").sum()).iter_rows())
    calculated = {
        unit: (calc, ranges)
        for unit, calc, ranges in a.group_by("unit")
        .agg(pl.col("calculated", "range_withheld").sum())
        .iter_rows()
    }
    spec = m["dose_units"]
    for unit, value in spec["map"].items():
        outcome = UNIT_OUTCOMES.get(
            value, "Normalized for a single dose. Ranges withhold dose and unit."
        )
        if value in m["combinations"]["tablet_units"]:
            outcome += " Known combination tablet strengths yield component mg."
        units.add(
            "medication_admin_intermittent",
            unit,
            counts.get(unit, 0),
            value if value not in UNIT_OUTCOMES else None,
            outcome,
            *calculated.get(unit, (0, 0)),
        )
    other = sum(n for u, n in counts.items() if u and u not in spec["map"])
    units.add(
        "medication_admin_intermittent",
        "(any other unit)",
        other,
        None,
        UNIT_OUTCOMES[spec["default"]],
        0,
        0,
    )
    units.add(
        "medication_admin_intermittent",
        "(no unit, or not a dose)",
        counts.get(None, 0) + counts.get("", 0),
        None,
        UNIT_OUTCOMES[spec["missing"]],
        0,
        0,
    )
    return [routes, units]


# ---------------------------------------------------------------------------------------------------
# position, code_status, microbiology, crrt_therapy, ecmo_mcs, hospital_diagnosis


def position(ctx: Context) -> list[Sheet]:
    m = ctx.mapping("position")
    sheet = Sheet(
        "position",
        "Charted body positions → position_category (prone or not_prone); only values that name a body "
        "position are read (PO-1 ... PO-8)",
        ["table", "label", "value", "count", "position_category"],
        vocab={"position_category": "position.position_category"},
    )
    care = (
        ctx.scan("nurseCare")
        .filter(pl.col("celllabel").is_in(list(m["nurse_care"])))
        .group_by("celllabel", "cellattributevalue")
        .agg(pl.len().alias("n"))
        .collect(engine="streaming")
        .sort("celllabel", "n", descending=[False, True])
    )
    for label, value, n in care.iter_rows():
        spec = m["nurse_care"][label]
        cat = spec.get(value)
        note = (
            ctx.notes("position", "nurse_care", label, value)
            if cat
            else "Not read: not a body position (PO-2)"
        )
        sheet.add("nurseCare", label, shown(value), n, cat or NO_MAPPING, note=note)
    for label, spec in m["respiratory_charting"].items():
        vals = (
            ctx.respiratory.filter(pl.col("label") == label)
            .group_by("value")
            .agg(pl.col("n").sum())
            .sort("n", "value", descending=[True, False])
        )
        for value, n in vals.iter_rows():
            cat = spec.get(value)
            note = (
                ctx.notes("position", "respiratory_charting", label, value)
                if cat
                else "Not read: describes the bed or retracts an entry (PO-2)"
            )
            sheet.add(
                "respiratoryCharting",
                label,
                shown(value),
                n,
                cat or NO_MAPPING,
                note=note,
            )
    tr = m["treatment"]
    strings = (
        ctx.scan("treatment")
        .filter(pl.col("treatmentstring").str.contains(r"(?i)prone|lateral rotation"))
        .group_by("treatmentstring")
        .agg(pl.len().alias("n"))
        .collect(engine="streaming")
        .sort("n", "treatmentstring", descending=[True, False])
    )
    for value, n in strings.iter_rows():
        cat = tr["strings"].get(value) if tr["enabled"] else None
        if cat:
            note = join(
                ctx.notes("position", "treatment", "strings", value),
                "Open question: see ISSUES LOG (PO-5)",
            )
        elif value in tr["strings"]:
            note = "Off: treatment.enabled is false in the mapping"
        else:
            note = "Not read: a bed therapy that records no body position (PO-7)"
        sheet.add(
            "treatment", "treatmentstring", value, n, cat or NO_MAPPING, note=note
        )
    return [sheet]


def code_status(ctx: Context) -> list[Sheet]:
    m = ctx.mapping("code_status")
    roles = m["item_roles"]["map"]
    rules = m["category_rules"]

    def rule_for(present: set) -> int | None:
        return next(
            (i for i, r in enumerate(rules) if set(r["roles"]) <= present), None
        )

    items = (
        ctx.scan("carePlanGeneral")
        .filter(pl.col("cplgroup") == m["cplgroup"])
        .group_by(blank_to_null("cplitemvalue").alias("v"))
        .agg(pl.len().alias("n"), pl.col("patientunitstayid").n_unique().alias("stays"))
        .collect()
    )
    sheet = Sheet(
        "code_status",
        'carePlanGeneral "Care Limitation" items → a role; a snapshot\'s roles give code_status_category by '
        "the rules on code_status_rules (CS-1 ... CS-15)",
        ["cplitemvalue", "rows", "unit_stays", "role", "category_if_alone"],
        vocab={"category_if_alone": "code_status.code_status_category"},
    )
    found = {r["v"]: (r["n"], r["stays"]) for r in items.iter_rows(named=True)}
    for v, (n, stays) in _ordered(found, roles):
        role = roles.get(v)
        i = rule_for({role}) if role else None
        sheet.add(
            shown(v),
            n,
            stays,
            role,
            rules[i]["category"] if i is not None else None,
            note=ctx.notes("code_status", "item_roles", "map", v)
            if role
            else "Not listed: the run stops",
        )
    out = (
        CodeStatusTransformer(ctx.config)
        .transform()
        .group_by("code_status_name", "code_status_category")
        .agg(pl.len().alias("n"))
        .collect()
    )
    by_rule = defaultdict(int)
    combos = Sheet(
        "code_status_combinations",
        "Every combination of Care Limitation items saved together (code_status_name) in the output, and the "
        "code_status_category it gets (CS-3 ... CS-8)",
        ["code_status_name", "rows", "code_status_category", "rule"],
        vocab={"code_status_category": "code_status.code_status_category"},
    )
    for name, cat, n in sorted(out.iter_rows(), key=lambda r: (-r[2], r[0])):
        present = {roles[x] for x in name.split(m["name_separator"])}
        i = rule_for(present)
        by_rule[i] += n
        combos.add(name, n, cat, i + 1 if i is not None else None)
    rule_sheet = Sheet(
        "code_status_rules",
        "The rules, in order: the first whose roles are all present in a snapshot gives code_status_category "
        "(CS-3 ... CS-7); rows = output rows decided by the rule",
        ["rule", "roles", "code_status_category", "rows"],
        vocab={"code_status_category": "code_status.code_status_category"},
    )
    for i, r in enumerate(rules):
        rule_sheet.add(
            i + 1,
            " + ".join(r["roles"]),
            r["category"],
            by_rule.get(i, 0),
            note=ctx.notes("code_status", "category_rules", i),
        )
    return [sheet, rule_sheet, combos]


def microbiology(ctx: Context) -> list[Sheet]:
    mc = ctx.mapping("microbiology_culture")
    ms = ctx.mapping("microbiology_susceptibility")
    lab = ctx.scan("microLab")

    def counts(col, *filters):
        lf = lab
        for f in filters:
            lf = lf.filter(f)
        g = lf.group_by(blank_to_null(col).alias("v")).agg(
            pl.len().alias("n"), pl.col("patientunitstayid").n_unique().alias("stays")
        )
        return {r["v"]: (r["n"], r["stays"]) for r in g.collect().iter_rows(named=True)}

    fluids = Sheet(
        "fluid_category",
        "microLab.culturesite → fluid_category; method_category is culture for every row (MB-5, MB-9)",
        ["culturesite", "rows", "unit_stays", "fluid_category"],
        vocab={"fluid_category": "microbiology_culture.fluid_category"},
    )
    for v, (n, stays) in _ordered(counts("culturesite"), mc["fluids"]):
        fluids.add(
            shown(v),
            n,
            stays,
            mc["fluids"].get(v),
            note=ctx.notes("microbiology_culture", "fluids", v)
            if v in mc["fluids"]
            else "Not listed: the run stops",
        )
    organisms = Sheet(
        "organism_category",
        "microLab.organism → organism_category and organism_group; some groups depend on the fluid (MB-6 ... MB-8)",
        [
            "organism",
            "rows",
            "unit_stays",
            "organism_category",
            "organism_group",
            "group_by_fluid",
        ],
        vocab={
            "organism_category": "microbiology_culture.organism_category",
            "organism_group": "microbiology_culture.organism_group",
        },
    )
    for v, (n, stays) in _ordered(counts("organism"), mc["organisms"]):
        cat, group = mc["organisms"].get(v, (None, None))
        by_fluid = mc["groups_by_fluid"].get(v, {})
        note = (
            ctx.notes("microbiology_culture", "organisms", v)
            if v in mc["organisms"]
            else "Not listed: the run stops"
        )
        if v in mc["not_cultures"]:
            note = join(
                note,
                f"Excluded at {', '.join(mc['not_cultures'][v])} as presumed urinary antigen testing (MB-8). "
                "The test method is unavailable. See ISSUES LOG",
            )
        if v == "Other":
            note = join(
                note,
                "The category stays empty. Of 1,561 organism IDs, 166 link to 1,867 final susceptibility results (MS-6)",
            )
        if cat == "bacteria_other":
            note = join(
                note,
                "The category spans two groups in the final data. There are 354 respiratory flora rows and 37 in the bacteria_other group. CLIF checks for one group per category (MB-7)",
            )
        if by_fluid:
            note = join(
                note, ctx.notes("microbiology_culture", "groups_by_fluid", v, head=True)
            )
        organisms.add(
            shown(v),
            n,
            stays,
            cat,
            group,
            "; ".join(f"{f}: {g}" for f, g in by_fluid.items()) or None,
            note=note,
        )
    antimicrobials = Sheet(
        "antimicrobial_category",
        "microLab.antibiotic → antimicrobial_category (MS-2)",
        ["antibiotic", "rows", "unit_stays", "antimicrobial_category"],
        vocab={
            "antimicrobial_category": "microbiology_susceptibility.antimicrobial_category"
        },
    )
    for v, (n, stays) in _ordered(
        counts("antibiotic", pl.col("antibiotic").is_not_null()), ms["antimicrobials"]
    ):
        if v in ms["antimicrobials"]:
            cat, note = (
                ms["antimicrobials"][v],
                ctx.notes("microbiology_susceptibility", "antimicrobials", v),
            )
        elif v in ms["not_read"]:
            cat, note = (
                NO_MAPPING,
                join(
                    "Not read: " + ctx.notes("microbiology_susceptibility", "not_read"),
                ),
            )
        elif v is None:
            cat, note = (
                NO_MAPPING,
                "No antibiotic: an organism without susceptibility results",
            )
        else:
            cat, note = None, "Not listed: the run stops"
        antimicrobials.add(shown(v), n, stays, cat, note=note)
    results = Sheet(
        "susceptibility",
        "microLab.sensitivitylevel → susceptibility_category; for several results the first in the precedence "
        "wins (MS-3, MS-4)",
        ["sensitivitylevel", "rows", "unit_stays", "susceptibility_category"],
        vocab={
            "susceptibility_category": "microbiology_susceptibility.susceptibility_category"
        },
    )
    spec = ms["susceptibility"]
    found = counts(  # the rows microbiology_susceptibility reads (MS-2)
        "sensitivitylevel",
        blank_to_null("antibiotic").is_not_null(),
        ~pl.col("antibiotic").is_in(ms["not_read"]),
    )
    listed = [k if k != "missing" else None for k in spec]
    for v, (n, stays) in _ordered(found, listed):
        key = v if v is not None else "missing"
        results.add(
            shown(v),
            n,
            stays,
            spec.get(key),
            note=join(
                ctx.notes("microbiology_susceptibility", "susceptibility", key),
                "Open question: see ISSUES LOG (MS-3)" if key == "Intermediate" else "",
                "None among the rows read" if n == 0 else "",
            ),
        )
    results.add(
        "(precedence)",
        None,
        None,
        None,
        note=join(
            "Precedence: " + " > ".join(ms["precedence"]),
            ctx.notes("microbiology_susceptibility", "precedence", head=True),
        ),
    )
    return [fluids, organisms, antimicrobials, results]


def crrt_therapy(ctx: Context) -> list[Sheet]:
    m = ctx.mapping("crrt_therapy")
    strings = (
        ctx.scan("treatment")
        .filter(
            pl.col("treatmentstring").str.contains(
                r"(?i)dialysis|c v v h|c a v h|crrt|hemofiltration|ultrafiltration|sled\b"
            )
        )
        .group_by("treatmentstring")
        .agg(pl.len().alias("n"), pl.col("patientunitstayid").n_unique().alias("stays"))
        .collect(engine="streaming")
        .sort("n", "treatmentstring", descending=[True, False])
    )
    sheet = Sheet(
        "crrt_therapy",
        "treatment.treatmentstring → crrt_mode_category, matched exactly; eICU records the mode only, never "
        "settings (CR-1 ... CR-7)",
        ["treatmentstring", "entries", "unit_stays", "crrt_mode_category"],
        vocab={"crrt_mode_category": "crrt_therapy.crrt_mode_category"},
    )
    for s, n, stays in strings.iter_rows():
        cat = m["treatments"].get(s)
        if cat:
            note = ctx.notes("crrt_therapy", "treatments", s)
        elif re.search(r"(?i)ultrafiltration|sled", s):
            note = "Not mapped, for the project owner to confirm (CR-5): see ISSUES LOG"
        elif "C A V H" in s:
            note = "Not read: arteriovenous, not a CLIF CRRT mode (CR-3)"
        elif re.search(r"(?i)catheter|access|shunt", s):
            note = "Not CRRT: a dialysis access procedure (CR-3)"
        elif re.search(r"(?i)hyperkalemia|hyperphosphatemia", s):
            note = "Not CRRT: dialysis of unstated type (CR-3)"
        elif re.search(r"(?i)peritoneal", s):
            note = "Not CRRT: peritoneal dialysis (CR-3)"
        elif re.search(r"(?i)hemodialysis", s):
            note = "Not CRRT: intermittent hemodialysis (CR-3)"
        else:
            note = "Not CRRT (CR-3)"
        sheet.add(s, n, stays, cat or NO_MAPPING, note=note)
    return [sheet]


def ecmo_mcs(ctx: Context) -> list[Sheet]:
    m = ctx.mapping("ecmo_mcs")
    sheet = Sheet(
        "ecmo_mcs",
        "Treatment entries, note paths and nursing-assessment device texts → device_category and mcs_group; "
        "eICU records device presence only, never settings (EC-1 ... EC-8)",
        ["table", "source_value", "count", "device_category", "mcs_group"],
        vocab={
            "device_category": "ecmo_mcs.device_category",
            "mcs_group": "ecmo_mcs.mcs_group",
        },
    )
    groups = m["mcs_group"]
    strings = (
        ctx.scan("treatment")
        .filter(
            pl.col("treatmentstring").str.contains(
                r"(?i)balloon pump|vad\b|ecmo|extracorporeal|impella|bypass"
            )
        )
        .group_by("treatmentstring")
        .agg(pl.len().alias("n"))
        .collect(engine="streaming")
        .sort("n", "treatmentstring", descending=[True, False])
    )
    for s, n in strings.iter_rows():
        cat = m["treatment"].get(s)
        note = ctx.notes("ecmo_mcs", "treatment", s) if cat else _unnamed_device(s)
        sheet.add("treatment", s, n, cat or NO_MAPPING, groups.get(cat), note=note)
    notes = (
        ctx.scan("note")
        .filter(pl.col("notepath").str.contains("Assist Device"))
        .group_by("notepath")
        .agg(pl.len().alias("n"))
        .collect(engine="streaming")
        .sort("n", "notepath", descending=[True, False])
    )
    for s, n in notes.iter_rows():
        cat = m["note"].get(s)
        note = ctx.notes("ecmo_mcs", "note", s) if cat else _unnamed_device(s)
        sheet.add("note", s, n, cat or NO_MAPPING, groups.get(cat), note=note)
    na = m["nurse_assessment"]
    values = (
        ctx.scan("nurseAssessment")
        .filter(
            (pl.col("celllabel") == na["celllabel"])
            & (pl.col("cellattribute") == na["cellattribute"])
        )
        .group_by(
            pl.col("cellattributevalue")
            .str.strip_chars()
            .str.to_lowercase()
            .str.replace_all(r"\s+", " ")
            .alias("v")
        )
        .agg(pl.len().alias("n"))
        .collect(engine="streaming")
        .sort("n", "v", descending=[True, False])
    )
    for v, n in values.iter_rows():
        cats = na["values"].get(v)
        note = (
            ctx.notes("ecmo_mcs", "nurse_assessment", "values", v)
            if cats
            else _unnamed_device(v)
        )
        cat = ", ".join(cats) if cats else NO_MAPPING
        sheet.add(
            f"nurseAssessment: {na['celllabel']} | {na['cellattribute']}",
            shown(v),
            n,
            cat,
            ", ".join(groups[c] for c in cats) if cats else None,
            note=note,
        )
    vad = (
        ctx.nurse.filter(pl.col("category") == "Ventricular Assist Device")
        .group_by("label", "name")
        .agg(pl.col("n").sum())
    )
    for label, name, n in vad.sort(
        "n", "label", "name", descending=[True, False, False]
    ).iter_rows():
        sheet.add(
            "nurseCharting",
            f"{label} | {name}",
            n,
            NO_MAPPING,
            None,
            note="Not read: a setting, charted at most twice (EC-4)",
        )
    return [sheet]


def _unnamed_device(text: str) -> str:
    """The AI note on a device text that ecmo_mcs does not read."""
    t = text.lower()
    if "removal" in t:
        return "Not read: the end of support (EC-5)"
    if "ecmo" in t:
        return "Not read: the ECMO configuration (VA, VV, ...) is not recorded (EC-4)"
    if re.search(r"aicd|ddd|vvi|aai|chamber", t):
        return "Not read: a pacemaker or defibrillator, not circulatory support (EC-4)"
    if re.search(r"medtronic|st\. jude|thoratech", t):
        return "Not read: names a maker (of pumps or pacemakers), not a device (EC-4)"
    if re.search(r"impella|lvad|bivad|rvad|temporary", t):
        return "Not read: the device model is not recorded (EC-4)"
    if t == "d/c":
        return "Not read: discontinued, with no device named"
    return "Not read: not mechanical circulatory support (EC-4)"


def hospital_diagnosis(ctx: Context) -> list[Sheet]:
    m = ctx.mapping("hospital_diagnosis")
    dx = ctx.scan("diagnosis")
    codes = (
        dx.select(pl.col("icd9code").str.split(",").alias("code"))
        .explode("code")
        .select(pl.col("code").str.strip_chars())
        .filter(pl.col("code").is_not_null() & (pl.col("code") != ""))
        .group_by("code")
        .agg(pl.len().alias("n"))
        .collect(engine="streaming")
    )
    formats = [(f["format"], re.compile(f["pattern"])) for f in m["code_formats"]]
    by_format, unread = defaultdict(int), defaultdict(int)
    for code, n in codes.iter_rows():
        i = next((i for i, (_, p) in enumerate(formats) if p.match(code)), None)
        if i is None:
            unread[code] += n
        else:
            by_format[i] += n
    sheet = Sheet(
        "hospital_diagnosis",
        "diagnosis.icd9code codes → diagnosis_code_format, diagnosispriority → diagnosis_primary, and code "
        "corrections; these are diagnoses documented in the ICU, not billing codes (DX-1 ... DX-9)",
        ["clif_column", "decision", "eicu_column", "eicu_value", "count", "clif_value"],
        vocab={"decision": "decision"},
    )
    for i, (fmt_, p) in enumerate(formats):
        sheet.add(
            "diagnosis_code_format",
            "TO MAP, AS IS",
            "icd9code",
            f"pattern {p.pattern}",
            by_format.get(i, 0),
            fmt_,
            note=ctx.notes("hospital_diagnosis", "code_formats", i),
        )
    for code, n in sorted(unread.items(), key=lambda kv: (-kv[1], str(kv[0])))[:10]:
        sheet.add(
            "diagnosis_code_format",
            NO_MAPPING,
            "icd9code",
            code,
            n,
            None,
            note="Matches no code format: not read"
            + (" (an ICD-9 procedure code, tracheostomy)" if code == "31.1" else ""),
        )
    if len(unread) > 10:
        rest = sorted(unread.items(), key=lambda kv: (-kv[1], str(kv[0])))[10:]
        sheet.add(
            "diagnosis_code_format",
            NO_MAPPING,
            "icd9code",
            f"({len(rest)} other codes)",
            sum(n for _, n in rest),
            None,
            note="Match no code format: not read",
        )
    priority = (
        dx.group_by(blank_to_null("diagnosispriority").alias("v"))
        .agg(pl.len().alias("n"))
        .collect()
    )
    found = {r["v"]: (r["n"],) for r in priority.iter_rows(named=True)}
    for v, (n,) in _ordered(found, m["primary"]):
        sheet.add(
            "diagnosis_primary",
            "TO MAP, AS IS" if v in m["primary"] else NO_MAPPING,
            "diagnosispriority",
            shown(v),
            n,
            m["primary"].get(v),
            note=ctx.notes("hospital_diagnosis", "primary", v)
            if v in m["primary"]
            else "",
        )
    for s, fixes in m["code_corrections"].items():
        for old, new in fixes.items():
            n = (
                dx.filter(
                    (pl.col("diagnosisstring") == s)
                    & pl.col("icd9code").str.contains(old, literal=True)
                )
                .select(pl.len())
                .collect()
                .item()
            )
            sheet.add(
                "diagnosis_code",
                "SPECIAL",
                "diagnosisstring",
                s,
                n,
                f"{old} → {new}",
                note=join(
                    ctx.notes("hospital_diagnosis", "code_corrections", head=True),
                    ctx.notes("hospital_diagnosis", "code_corrections", s),
                ),
            )
    sheet.add(
        "poa_present",
        "NOT AVAILABLE",
        None,
        None,
        None,
        None,
        note="Present-on-admission is not recorded in eICU: null in every row (DX-6). Open question: see ISSUES LOG",
    )
    return [sheet]


def fixed_values(ctx: Context) -> list[Sheet]:
    p, h = ctx.mapping("patient"), ctx.mapping("hospitalization")
    lab, mc = ctx.mapping("labs"), ctx.mapping("microbiology_culture")
    cont, inter = (
        ctx.mapping("medication_admin_continuous"),
        ctx.mapping("medication_admin_intermittent"),
    )
    patient = ctx.scan("patient")
    sheet = Sheet(
        "fixed_values",
        "Values the pipeline writes without a source value to map",
        ["clif_table", "clif_column", "value", "count"],
    )
    patients = patient.select(pl.col("uniquepid").n_unique()).collect().item()
    old = (
        patient.filter(pl.col("age").cast(pl.String).str.strip_chars() == "> 89")
        .select(pl.len())
        .collect()
        .item()
    )
    sheet.add(
        "patient",
        "language_category",
        p["language_category"],
        patients,
        note=ctx.notes("patient", "language_category"),
    )
    sheet.add(
        "hospitalization",
        "age_at_admission",
        f'{h["age_over_89"]} for patient.age "> 89"',
        old,
        note=join(ctx.notes("hospitalization", "age_over_89"), "count = unit stays"),
    )
    sheet.add(
        "adt",
        "location_category",
        ctx.mapping("adt")["location_category"],
        None,
        note="eICU records ICU stays only (A-1)",
    )
    sheet.add(
        "labs",
        "lab_specimen_category",
        lab["specimen_category"],
        None,
        note=ctx.notes("labs", "specimen_category"),
    )
    sheet.add(
        "microbiology_culture",
        "method_category",
        mc["method_category"],
        None,
        note=ctx.notes("microbiology_culture", "method_category"),
    )
    sheet.add(
        "medication_admin_continuous",
        "med_route_category",
        "iv",
        None,
        note="Every infusionDrug rate is an IV infusion (MC-10)",
    )
    sheet.add(
        "medication_admin_continuous",
        "mar_action_category",
        f"stop for a drugrate of 0 or one of: {', '.join(cont['off_rates'])}; verify otherwise",
        None,
        note=join(
            ctx.notes("medication_admin_continuous", "off_rates", head=True),
            "(MC-8, MC-9)",
        ),
    )
    for col in ("mar_action_category", "mar_action_group"):
        sheet.add(
            "medication_admin_intermittent",
            col,
            inter[col],
            None,
            note=ctx.notes("medication_admin_intermittent", col),
        )
    for kind, label in inter["labels"].items():
        sheet.add(
            "medication_admin_intermittent",
            "mar_action_name",
            label,
            None,
            note=join(
                f"For {kind.replace('_', ' ')} rows",
                ctx.notes("medication_admin_intermittent", "labels", head=True),
            ),
        )
    return [sheet]


def issues_sheet(c_names) -> Sheet:
    sheet = Sheet(
        "ISSUES LOG",
        "Start with First, then Next. Project team covers data handling and release decisions.",
        ["priority", "decision", "issue", "current", "table"],
    )
    rows = yaml.safe_load(ISSUES.read_text())
    results = {meds.base_name(n.raw): n.result for n in c_names}
    for text, names in meds.QUESTIONS:
        current = ". ".join(
            f"“{name}” maps to {results[name]}"
            if name in results
            else f"“{name}” is absent"
            for name in names
        )
        rows.append(
            {
                "priority": "Next",
                "decision": "MC-2, MC-21",
                "issue": text,
                "current": current + ".",
                "table": "medication_admin_continuous",
                "key": names[0],
            }
        )
    priorities = ["First", "Next", "Project team"]
    for row in sorted(rows, key=lambda r: priorities.index(r["priority"])):
        sheet.add(
            *(row[col] for col in sheet.columns),
            note=where(row["decision"]),
            key=row["key"],
        )
    return sheet


def where(decisions: str) -> str:
    """Where DECISIONS.md records each decision ID in a text such as "T-3, P-4"."""
    found = {}
    for i, line in enumerate((meds.REPO / "DECISIONS.md").read_text().splitlines(), 1):
        m = re.match(r"\*\*([A-Z]{1,3}-\d+) ", line)
        if m:
            found.setdefault(m.group(1), i)
    ids = re.findall(r"[A-Z]{1,3}-\d+", decisions)
    missing = [d for d in ids if d not in found]
    if missing or not ids:
        raise SystemExit(f"{ISSUES.name}: {missing or decisions} not in DECISIONS.md")
    return "DECISIONS.md: " + ", ".join(f"{d} at line {found[d]}" for d in ids)


# ---------------------------------------------------------------------------------------------------
# The workbook


def write(
    out: Path, issues: Sheet, sheets: list[Sheet], vocab: dict, version: str
) -> None:
    import hashlib

    from mapping_review import write_workbook

    # Include the actual review implementation, not just the mapping revision.
    digest = hashlib.sha256()
    for source in (
        Path(__file__),
        SCRIPTS / "mapping_review.py",
        Path(meds.__file__),
        ISSUES,
        meds.REPO / "DECISIONS.md",
    ):
        digest.update(source.read_bytes())
    write_workbook(
        out,
        issues,
        sheets,
        vocab,
        f"Mapping {version}. Review {digest.hexdigest()[:12]}",
        DECISIONS,
    )


def main(argv=None) -> int:
    from tempfile import TemporaryDirectory

    from mapping_review import check_destination

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=meds.REPO / "config.yaml")
    parser.add_argument("--output", type=Path, help="Path to a new .xlsx review")
    parser.add_argument(
        "--replace-unreviewed",
        action="store_true",
        help="Replace an existing worksheet only if its response fields are untouched",
    )
    args = parser.parse_args(argv)
    ctx = Context(load_config(args.config))
    out = (
        args.output or ctx.config.output_path / "review" / "eicu_to_clif_mappings.xlsx"
    )
    check_destination(out, args.replace_unreviewed)
    med_sheets, c_names = medications(ctx)
    sheets = [
        *demographics(ctx),
        *adt(ctx),
        *hospitalization(ctx),
        *vitals(ctx),
        *labs(ctx),
        *respiratory_support(ctx),
        *med_sheets,
        *patient_assessments(ctx),
        *position(ctx),
        *code_status(ctx),
        *microbiology(ctx),
        *crrt_therapy(ctx),
        *ecmo_mcs(ctx),
        *hospital_diagnosis(ctx),
        *fixed_values(ctx),
    ]
    issues = issues_sheet(c_names)
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent) as scratch:
        new = Path(scratch) / out.name
        write(new, issues, sheets, vocabularies(), meds._version())
        check_destination(out, args.replace_unreviewed)
        new.replace(out)
    print(f"wrote {out}: {len(sheets) + 1} tabs and README")
    for s in [issues, *sheets]:
        print(f"  {s.title}: {len(s.rows):,} rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
