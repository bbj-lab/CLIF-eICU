"""patient_assessments from nurse charting, nursing assessments, respiratory charting and the physical exam
(DECISIONS.md PA-1 ... PA-13)."""

import shutil
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pytest
import yaml

from clif_etl.config import load_config
from clif_etl.pipeline import run_pipeline
from tests.conftest import PATIENT_ROWS, REPO, write_staged

TABLE = "patient_assessments"
PE = "notes/Progress Notes/Physical Exam/Physical Exam/Neurologic/GCS"


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


def nc(i, stay, off, label, name, value, entered=None):
    return dict(
        nursingchartid=i,
        patientunitstayid=stay,
        nursingchartoffset=off,
        nursingchartentryoffset=off + 10 if entered is None else entered,
        nursingchartcelltypecat="Scores",
        nursingchartcelltypevallabel=label,
        nursingchartcelltypevalname=name,
        nursingchartvalue=value,
    )


def na(i, stay, off, label, attribute, value):
    return dict(
        nurseassessid=i,
        patientunitstayid=stay,
        nurseassessoffset=off,
        nurseassessentryoffset=off + 15,
        celllabel=label,
        cellattribute=attribute,
        cellattributevalue=value,
        cellattributepath=f"flowsheet|Flowsheet Cell Labels|Nursing Assessment|Scores|{label}|{attribute}",
    )


def rc(i, stay, off, label, value):
    return dict(
        respchartid=i,
        patientunitstayid=stay,
        respchartoffset=off,
        respchartentryoffset=off + 5,
        respcharttypecat="respFlowCareData",
        respchartvaluelabel=label,
        respchartvalue=value,
    )


def pe(i, stay, off, item, value):
    return dict(
        physicalexamid=i,
        patientunitstayid=stay,
        physicalexamoffset=off,
        physicalexampath=f"{PE}{item}/{value}",
        physicalexamvalue=value,
        physicalexamtext=value,
    )


GCS, SED, PAIN, DEL = (
    "Glasgow coma score",
    "Sedation Scale/Score/Goal",
    "Pain Score/Goal",
    "Delirium Scale/Score",
)
# Unit stay 100: offset o -> 2014-01-01 14:00 UTC + (o + 120) min; stay 101 (same hospitalization 10):
# 14:00 UTC + (o + 2120) min; stay 200: 2015-01-02 05:50 UTC + (o + 30) min.
NURSE = [
    # 17:00
    nc(1, 100, 60, GCS, "GCS Total", "14", entered=70),
    nc(2, 100, 60, GCS, "GCS Total", "15", entered=80),  # latest entry wins
    nc(3, 100, 60, GCS, "Eyes", "4"),
    nc(4, 100, 60, GCS, "Motor", "5", entered=70),  # hospital entry minute 190 ...
    nc(
        5, 101, -1940, GCS, "Motor", "6", entered=-1915
    ),  # ... loses to 205 (stay 101, same minute)
    nc(6, 100, 60, GCS, "Verbal", "5"),
    nc(7, 100, 60, "Eye Opening", "Value", "3"),  # listed after the Scores flowsheet
    nc(8, 100, 60, SED, "Sedation Scale", "RASS"),
    nc(9, 100, 60, SED, "Sedation Score", "-2"),
    nc(10, 100, 60, SED, "Sedation Goal", "0"),  # a goal: not read
    nc(11, 100, 60, "RASS", "Value", "1"),  # listed after the Sedation Score
    nc(12, 100, 60, PAIN, "Pain Score", "6"),
    nc(13, 100, 60, "Pain Assessment", "Value", "CPOT - Adult Critical Care"),
    nc(14, 100, 60, PAIN, "Pain Goal", "2"),  # not read
    nc(15, 100, 60, DEL, "Delirium Scale", "CAM-ICU"),
    nc(16, 100, 60, DEL, "Delirium Score", "YES"),
    # 18:00
    nc(17, 100, 120, GCS, "GCS Total", "Unable to score due to medication"),
    nc(18, 100, 120, GCS, "Eyes", ""),  # empty: not read
    nc(19, 100, 120, "Best Eye Response", "Value", "4-->(E4) spontaneous"),
    nc(20, 100, 120, "Best Verbal Response", "Value", "Trached or intubated"),
    nc(21, 100, 120, PAIN, "Pain Score", "7"),  # no tool charted: NRS
    nc(22, 100, 120, SED, "Sedation Scale", "SAS"),
    nc(23, 100, 120, SED, "Sedation Score", "4"),
    nc(24, 100, 120, DEL, "Delirium Scale", "ICDSC"),
    nc(25, 100, 120, DEL, "Delirium Score", "3"),
    # 19:00
    nc(
        26, 100, 180, "Best Verbal Response", "Value", "Clearly unresponsive"
    ),  # not a GCS response
    nc(27, 100, 180, "Best Motor Response", "Value", "Withdraws"),
    nc(28, 100, 180, PAIN, "Pain Score", "-1"),  # a code, not a score
    nc(29, 100, 180, SED, "Sedation Scale", "MAAS"),  # no CLIF category
    nc(30, 100, 180, SED, "Sedation Score", "3"),
    nc(31, 100, 180, DEL, "Delirium Scale", "CAM-ICU"),
    nc(32, 100, 180, DEL, "Delirium Score", "N/A"),  # no result
    nc(33, 100, 180, "SEDATION SCORE", "Value", "-3"),
    # 20:00
    nc(34, 100, 240, PAIN, "Pain Score", "3"),
    nc(35, 100, 240, "Pain Assessment", "Value", "Faces"),  # no CLIF category
    nc(36, 100, 240, DEL, "Delirium Score", "No"),  # no scale charted
    # 21:00
    nc(37, 100, 300, PAIN, "Pain Score", "2"),
    nc(38, 100, 300, "Pain Assessment", "Value", "0-10"),
    nc(39, 999, 60, GCS, "GCS Total", "15"),  # unit stay not in patient
]
ASSESS = [
    # 06:20
    na(101, 200, 0, "Braden Scale", "Braden Score Total", "15"),
    na(102, 200, 0, "Braden Scale", "Sensory Perception", "3. slightly limited"),
    na(103, 200, 0, "Braden Scale", "Moisture", "3. occasionally moist"),
    na(104, 200, 0, "Braden Scale", "Activity", "1. bedfast"),
    na(105, 200, 0, "Braden Scale", "Mobility", "2. very limited"),
    na(106, 200, 0, "Braden Scale", "Nutrition", "3. adequate"),
    na(107, 200, 0, "Braden Scale", "Friction & Shear", "3. no apparent problem"),
    na(
        108, 200, 0, "Braden Scale", "Pressure Sore Risk", "at risk (15-18)"
    ),  # a band: not read
    na(109, 200, 0, "Morse Fall Risk", "Morse Fall Risk Total", "45"),
    na(110, 200, 0, "Morse Fall Risk", "Fall Risk", "low (25 - 50)"),  # not read
    na(111, 200, 0, "Train of Four", "Number of Twitches", "2/4"),
    # 07:20
    na(112, 200, 60, "Braden Scale", "Braden Score Total", "0"),  # an empty form
    na(113, 200, 60, "Train of Four", "Number of Twitches", "4/4"),
]
RESP = [
    rc(201, 200, 0, "WUA Patient Response/RASS Score", "0"),
    rc(202, 200, 0, "RR Spont", "12"),  # not read
]
EXAM = [
    # 08:20: scored
    pe(301, 200, 120, "/Score", "scored"),
    pe(302, 200, 120, "/Eyes Score", "3"),
    pe(303, 200, 120, "/Motor Score", "5"),
    pe(304, 200, 120, "/Verbal Score", "4"),
    pe(305, 200, 120, "", "12"),
    pe(306, 200, 120, "/Mental Status/Level of Consciousness", "somnolent"),  # not read
    # 09:20: estimated, so no item of the exam is read
    pe(307, 200, 180, "/Score", "estimated due to meds"),
    pe(308, 200, 180, "/Eyes Score", "2"),
    pe(309, 200, 180, "", "8"),
    # 10:20
    pe(310, 200, 240, "/Score", "unable to score due to meds"),
    pe(311, 200, 240, "", "9"),  # the exam's total does not replace "unable" (PA-7)
]
COLUMNS = [
    "hospitalization_id",
    "recorded_dttm",
    "assessment_name",
    "assessment_category",
    "assessment_group",
    "numerical_value",
    "categorical_value",
    "text_value",
]
_ = None
T17, T18, T19, T21 = (
    utc(2014, 1, 1, 17),
    utc(2014, 1, 1, 18),
    utc(2014, 1, 1, 19),
    utc(2014, 1, 1, 21),
)
T06, T07, T08, T10 = (
    utc(2015, 1, 2, 6, 20),
    utc(2015, 1, 2, 7, 20),
    utc(2015, 1, 2, 8, 20),
    utc(2015, 1, 2, 10, 20),
)
EXPECTED = [
    (
        "10",
        T17,
        "Sedation Scale/Score/Goal | Sedation Score | RASS",
        "RASS",
        "Sedation/Agitation",
        -2.0,
        _,
        _,
    ),
    (
        "10",
        T17,
        "Delirium Scale/Score | Delirium Score | CAM-ICU",
        "cam_total",
        "Delirium",
        _,
        "Positive",
        _,
    ),
    (
        "10",
        T17,
        "Pain Score/Goal | Pain Score | CPOT - Adult Critical Care",
        "cpot_total",
        "Pain",
        6.0,
        _,
        _,
    ),
    ("10", T17, "Glasgow coma score | Eyes", "gcs_eye", "Neurological", 4.0, _, _),
    ("10", T17, "Glasgow coma score | Motor", "gcs_motor", "Neurological", 6.0, _, _),
    (
        "10",
        T17,
        "Glasgow coma score | GCS Total",
        "gcs_total",
        "Neurological",
        15.0,
        _,
        _,
    ),
    ("10", T17, "Glasgow coma score | Verbal", "gcs_verbal", "Neurological", 5.0, _, _),
    ("10", T18, "Pain Score/Goal | Pain Score", "NRS", "Pain", 7.0, _, _),
    (
        "10",
        T18,
        "Sedation Scale/Score/Goal | Sedation Score | SAS",
        "SAS",
        "Sedation/Agitation",
        4.0,
        _,
        _,
    ),
    ("10", T18, "Best Eye Response | Value", "gcs_eye", "Neurological", 4.0, _, _),
    (
        "10",
        T18,
        "Glasgow coma score | GCS Total",
        "gcs_total",
        "Neurological",
        _,
        _,
        "Unable to score due to medication",
    ),
    (
        "10",
        T18,
        "Best Verbal Response | Value",
        "gcs_verbal",
        "Neurological",
        _,
        _,
        "Trached or intubated",
    ),
    (
        "10",
        T18,
        "Delirium Scale/Score | Delirium Score | ICDSC",
        "icsdc_total",
        "Delirium",
        3.0,
        _,
        _,
    ),
    ("10", T19, "SEDATION SCORE | Value", "RASS", "Sedation/Agitation", -3.0, _, _),
    ("10", T19, "Best Motor Response | Value", "gcs_motor", "Neurological", 4.0, _, _),
    ("10", T21, "Pain Score/Goal | Pain Score | 0-10", "NRS", "Pain", 2.0, _, _),
    (
        "20",
        T06,
        "Morse Fall Risk | Morse Fall Risk Total",
        "Morse Fall Scale",
        "Nursing Risk",
        45.0,
        _,
        _,
    ),
    (
        "20",
        T06,
        "WUA Patient Response/RASS Score",
        "RASS",
        "Sedation/Agitation",
        0.0,
        _,
        _,
    ),
    ("20", T06, "Train of Four | Number of Twitches", "TOF", "Neurological", 2.0, _, _),
    (
        "20",
        T06,
        "Braden Scale | Activity",
        "braden_activity",
        "Nursing Risk",
        1.0,
        _,
        _,
    ),
    (
        "20",
        T06,
        "Braden Scale | Friction & Shear",
        "braden_friction",
        "Nursing Risk",
        3.0,
        _,
        _,
    ),
    (
        "20",
        T06,
        "Braden Scale | Mobility",
        "braden_mobility",
        "Nursing Risk",
        2.0,
        _,
        _,
    ),
    (
        "20",
        T06,
        "Braden Scale | Moisture",
        "braden_moisture",
        "Nursing Risk",
        3.0,
        _,
        _,
    ),
    (
        "20",
        T06,
        "Braden Scale | Nutrition",
        "braden_nutrition",
        "Nursing Risk",
        3.0,
        _,
        _,
    ),
    (
        "20",
        T06,
        "Braden Scale | Sensory Perception",
        "braden_sensory",
        "Nursing Risk",
        3.0,
        _,
        _,
    ),
    (
        "20",
        T06,
        "Braden Scale | Braden Score Total",
        "braden_total",
        "Nursing Risk",
        15.0,
        _,
        _,
    ),
    ("20", T07, "Train of Four | Number of Twitches", "TOF", "Neurological", 4.0, _, _),
    ("20", T08, f"{PE}/Eyes Score", "gcs_eye", "Neurological", 3.0, _, _),
    ("20", T08, f"{PE}/Motor Score", "gcs_motor", "Neurological", 5.0, _, _),
    ("20", T08, PE, "gcs_total", "Neurological", 12.0, _, _),
    ("20", T08, f"{PE}/Verbal Score", "gcs_verbal", "Neurological", 4.0, _, _),
    (
        "20",
        T10,
        f"{PE}/Score",
        "gcs_total",
        "Neurological",
        _,
        _,
        "Unable to score due to medication",
    ),
]
SCHEMAS = {
    "nurseCharting": {
        "nursingchartid": pl.Int64,
        "patientunitstayid": pl.Int64,
        "nursingchartoffset": pl.Int64,
        "nursingchartentryoffset": pl.Int64,
        "nursingchartcelltypecat": pl.String,
        "nursingchartcelltypevallabel": pl.String,
        "nursingchartcelltypevalname": pl.String,
        "nursingchartvalue": pl.String,
    },
    "nurseAssessment": {
        "nurseassessid": pl.Int64,
        "patientunitstayid": pl.Int64,
        "nurseassessoffset": pl.Int64,
        "nurseassessentryoffset": pl.Int64,
        "celllabel": pl.String,
        "cellattribute": pl.String,
        "cellattributevalue": pl.String,
        "cellattributepath": pl.String,
    },
    "respiratoryCharting": {
        "respchartid": pl.Int64,
        "patientunitstayid": pl.Int64,
        "respchartoffset": pl.Int64,
        "respchartentryoffset": pl.Int64,
        "respcharttypecat": pl.String,
        "respchartvaluelabel": pl.String,
        "respchartvalue": pl.String,
    },
    "physicalExam": {
        "physicalexamid": pl.Int64,
        "patientunitstayid": pl.Int64,
        "physicalexamoffset": pl.Int64,
        "physicalexampath": pl.String,
        "physicalexamvalue": pl.String,
        "physicalexamtext": pl.String,
    },
}


def write_sources(config_path: Path, reverse: bool = False) -> None:
    staged = Path(load_config(config_path).staged_path)
    for table, rows in {
        "nurseCharting": NURSE,
        "nurseAssessment": ASSESS,
        "respiratoryCharting": RESP,
        "physicalExam": EXAM,
    }.items():
        pl.DataFrame(
            rows[::-1] if reverse else rows, schema=SCHEMAS[table], orient="row"
        ).write_parquet(staged / f"{table}.parquet")


def build(config_path: Path) -> tuple[int, pl.DataFrame, pl.DataFrame]:
    config = load_config(config_path)
    errors = run_pipeline(config, tables=[TABLE])
    out = pl.read_parquet(config.output_path / f"clif_{TABLE}.parquet")
    issues = pl.read_csv(config.output_path / f"clif_{TABLE}_validation.csv")
    return errors, out, issues


def with_mapping(config_path: Path, tmp_path: Path, edit) -> None:
    """Point the project at a copy of mappings/ in which this table's YAML is edited."""
    mappings = tmp_path / "mappings"
    shutil.copytree(REPO / "mappings", mappings)
    path = mappings / f"{TABLE}.yaml"
    path.write_text(yaml.safe_dump(edit(yaml.safe_load(path.read_text()))))
    cfg = yaml.safe_load(config_path.read_text())
    cfg["mappings_path"] = str(mappings)
    config_path.write_text(yaml.safe_dump(cfg))


def test_patient_assessments(project):
    write_sources(project)
    errors, out, issues = build(project)
    assert errors == 0
    assert issues.filter(pl.col("severity") == "error").height == 0
    assert out.select(COLUMNS).rows() == EXPECTED
    assert (
        out.select("hospitalization_id", "recorded_dttm", "assessment_category")
        .is_unique()
        .all()
    )  # PA-9


def test_results_do_not_depend_on_row_order(project):
    write_sources(project)
    _, out, _ = build(project)
    write_staged(Path(load_config(project).staged_path), list(reversed(PATIENT_ROWS)))
    write_sources(project, reverse=True)
    _, reversed_out, _ = build(project)
    assert reversed_out.equals(out)


def _set(path: str, value):
    """An edit that sets mapping[path] (dot-separated; list indices as numbers)."""

    def edit(m):
        node, *keys = m, *path.split(".")
        for k in keys[:-1]:
            node = node[int(k)] if isinstance(node, list) else node[k]
        last = keys[-1]
        if isinstance(node, list):
            node[int(last)] = value
        else:
            node[last] = value
        return m

    return edit


def _duplicate_first(m):
    m["assessments"].append(dict(m["assessments"][0]))
    return m


def _drop_name(m):
    del m["assessments"][0]["name"]
    return m


# Items: 0 GCS Total, 6 Best Eye Response, 16 Sedation Score (with scale), 19 WUA RASS (respiratoryCharting).
@pytest.mark.parametrize(
    "edit",
    [
        _set("extra", 1),
        _set("assessments.0.table", "nurseNotes"),
        _set("assessments.0.category", "gcs"),
        _duplicate_first,
        _drop_name,
        _set("assessments.19.name", "Value"),
        _set("assessments.0.scale", {"label": "Glasgow coma score", "name": "Scale"}),
        _set("assessments.0.values.range", [3, 15]),
        _set("assessments.0.values.number", "yes"),
        _set("assessments.0.values.categorical", {"16": "sixteen"}),
        _set("assessments.0.values.text", {"16": "sixteen"}),
        _set("assessments.0.values.text", {"Unable to score due to medication": 0}),
        _set(
            "assessments.0.values.categorical",
            {"Unable to score due to medication": "Unable"},
        ),
        _set("assessments.6.values.map.4", "four"),
        _set("assessments.6.values.exclude", ["4"]),
        _set(
            "assessments.16.by_scale.MAAS",
            {"category": "MAAS", "values": {"number": True}},
        ),
        _set("estimated_exams.values", []),
    ],
    ids=[
        "unknown top-level key",
        "unknown table",
        "category not in CLIF 2.1",
        "item listed twice",
        "name missing",
        "name for a one-level table",
        "both a category and a scale",
        "unknown value key",
        "number not true",
        "a number as a categorical result",
        "a number as a text result",
        "text result not a text",
        "text both categorical and text",
        "map to a text",
        "text listed twice",
        "scale category not in CLIF 2.1",
        "no estimated values",
    ],
)
def test_malformed_mapping_raises(project, tmp_path, edit):
    write_sources(project)
    with_mapping(project, tmp_path, edit)
    with pytest.raises(ValueError, match=f"{TABLE}.yaml"):
        run_pipeline(load_config(project), tables=[TABLE])
