"""position (PO-1 ... PO-8) and ecmo_mcs (EC-1 ... EC-8) from nurseCare, respiratoryCharting, treatment,
note and nurseAssessment."""

import shutil
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pytest
import yaml

from clif_etl.config import load_config
from clif_etl.pipeline import run_pipeline
from tests.conftest import REPO


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


# Times: unit stay 100 offset o -> 2014-01-01 14:00 UTC + (o + 120) min; stay 101 (same hospitalization 10)
# offset -1940 -> 17:00; stay 200 offset o -> 2015-01-02 05:50 UTC + (o + 30) min; stay 300 -> 2015-01-01 12:00 + o.
def ncare(stay, off, label, value, entry=None):
    return dict(
        patientunitstayid=stay,
        nursecareoffset=off,
        nursecareentryoffset=off + 15 if entry is None else entry,
        celllabel=label,
        cellattribute=label,
        cellattributepath=f"flowsheet|Flowsheet Cell Labels|Nursing Care|{label}|{label}|{label}",
        cellattributevalue=value,
    )


def resp(stay, off, label, value):
    return dict(
        patientunitstayid=stay,
        respchartoffset=off,
        respchartentryoffset=off + 5,
        respcharttypecat="respFlowCareData",
        respchartvaluelabel=label,
        respchartvalue=value,
    )


def treat(stay, off, string, active=False):
    return dict(
        patientunitstayid=stay,
        treatmentoffset=off,
        treatmentstring=string,
        activeupondischarge=active,
    )


def nassess(stay, off, attribute, value):
    return dict(
        patientunitstayid=stay,
        nurseassessoffset=off,
        nurseassessentryoffset=off + 5,
        celllabel="Ventricular Assist Device",
        cellattribute=attribute,
        cellattributepath=f"flowsheet|Flowsheet Cell Labels|Nursing Assessment|Cardiovascular|"
        f"Ventricular Assist Device|{attribute}",
        cellattributevalue=value,
    )


PRONE = "pulmonary|ventilation and oxygenation|prone position"
IABP_SHOCK = "cardiovascular|shock|intraaortic balloon pump"
IABP_PROC = "cardiovascular|non-operative procedures|intraaortic balloon pump"
ASSIST = "notes/Progress Notes/Surgery/Operative Status/Assist Device/"
SOURCES = {
    "nurseCare": [
        ncare(100, 60, "Activity", "prone"),
        ncare(100, 60, "Activity", "on side"),
        ncare(100, 60, "Activity", "HOB 30 degrees"),  # bed position: not mapped
        ncare(101, -1940, "Activity", "supine"),  # other unit stay, same minute
        ncare(100, 120, "Activity", "supine", entry=300),
        ncare(100, 120, "Activity", "HOB 30 degrees", entry=300),
        ncare(100, 180, "Activity", "turn/position"),
        ncare(100, 180, "Activity", "bedrest"),  # no position
        ncare(100, 240, "Treatments", "PP = Prone Positioning"),
        ncare(100, 240, "Treatments", "S = Suctioning"),
        ncare(100, 250, "Treatments", "S = Suctioning"),
        ncare(100, 540, "Activity", "chair"),
        ncare(200, 10, "Activity", "dangle"),
        ncare(200, 20, "Equipment", "prone"),  # another label: not mapped
        ncare(200, 25, "Safety", "low"),  # bed height: not mapped
    ],
    "respiratoryCharting": [
        resp(100, 360, "Patient Position", "Right"),
        resp(100, 420, "Patient Position", "Elevated head of bed"),
        resp(100, 420, "Patient Position", "Flat"),
        resp(100, 430, "Head of Bed Elevation", "Yes"),
    ],
    "treatment": [
        treat(100, 480, PRONE),
        treat(100, 480, PRONE),
        treat(100, 540, PRONE),
        treat(
            100,
            500,
            "pulmonary|ventilation and oxygenation|continuous lateral rotation therapy",
        ),
        treat(300, 5, "pulmonary|ventilation and oxygenation|mechanical ventilation"),
        treat(100, 60, IABP_SHOCK),
        treat(100, 60, IABP_PROC, active=True),
        treat(
            100,
            600,
            "cardiovascular|non-operative procedures|intraaortic balloon pump removal",
        ),
        treat(100, 700, "cardiovascular|cardiac surgery|implantation of LVAD"),
    ],
    "note": [
        dict(
            patientunitstayid=200,
            noteoffset=30,
            noteenteredoffset=90,
            notetype="Admission",
            notepath=ASSIST + device,
            notevalue=device,
            notetext=device,
        )
        for device in ("IABP", "ECMO")
    ],
    "nurseAssessment": [
        nassess(
            300, 10, "Type/Device", "Thoratec HeartMate II,  Software Version 4.16"
        ),
        nassess(300, 10, "Type/Device", " IABP "),
        nassess(300, 20, "Type/Device", "Impella"),  # model unknown: not mapped
        nassess(300, 30, "Type/Device", "single chamber"),  # a pacemaker
        nassess(300, 40, "Settings", "1:1"),
    ],
}

POSITION = [
    (
        "10",
        utc(2014, 1, 1, 17, 0),
        "on side; prone; supine",
        "prone",
    ),  # prone precedence; two unit stays
    (
        "10",
        utc(2014, 1, 1, 18, 0),
        "supine",
        "not_prone",
    ),  # column time, not entry time
    ("10", utc(2014, 1, 1, 20, 0), "PP = Prone Positioning", "prone"),
    ("10", utc(2014, 1, 1, 22, 0), "Right", "not_prone"),
    ("10", utc(2014, 1, 2, 0, 0), PRONE, "prone"),  # duplicate entry merged
    ("10", utc(2014, 1, 2, 1, 0), f"chair; {PRONE}", "prone"),
    ("20", utc(2015, 1, 2, 6, 30), "dangle", "not_prone"),
]

ECMO = [
    ("10", utc(2014, 1, 1, 17, 0), f"{IABP_PROC}; {IABP_SHOCK}", "IABP", "IABP"),
    (
        "20",
        utc(2015, 1, 2, 6, 50),
        ASSIST + "IABP",
        "IABP",
        "IABP",
    ),  # date of service, not entry
    (
        "30",
        utc(2015, 1, 1, 12, 10),
        "Thoratec HeartMate II,  Software Version 4.16",
        "HMII",
        "durable_LVAD",
    ),
    ("30", utc(2015, 1, 1, 12, 10), "IABP", "IABP", "IABP"),
]


def write_sources(
    config_path: Path, reverse: bool = False, skip: tuple[str, ...] = ()
) -> None:
    staged = Path(load_config(config_path).staged_path)
    for table, rows in SOURCES.items():
        if table not in skip:
            pl.DataFrame(rows[::-1] if reverse else rows).write_parquet(
                staged / f"{table}.parquet"
            )


def build(config_path: Path, table: str) -> tuple[int, pl.DataFrame, pl.DataFrame]:
    config = load_config(config_path)
    errors = run_pipeline(config, tables=[table])
    out = pl.read_parquet(config.output_path / f"clif_{table}.parquet")
    issues = pl.read_csv(config.output_path / f"clif_{table}_validation.csv")
    return errors, out, issues


def with_mapping(config_path: Path, tmp_path: Path, table: str, edit) -> None:
    """Point the project at a copy of mappings/ in which mappings/<table>.yaml is edited."""
    mappings = tmp_path / "mappings"
    shutil.copytree(REPO / "mappings", mappings)
    path = mappings / f"{table}.yaml"
    path.write_text(yaml.safe_dump(edit(yaml.safe_load(path.read_text()))))
    cfg = yaml.safe_load(config_path.read_text())
    cfg["mappings_path"] = str(mappings)
    config_path.write_text(yaml.safe_dump(cfg))


def test_position(project):
    write_sources(project)
    errors, out, issues = build(project, "position")
    assert errors == 0
    assert issues.filter(pl.col("severity").is_in(["error", "warning"])).height == 0
    assert out.columns == [
        "hospitalization_id",
        "recorded_dttm",
        "position_name",
        "position_category",
    ]
    assert out.rows() == POSITION
    assert (
        out.select("hospitalization_id", "recorded_dttm").is_unique().all()
    )  # clifpy's composite key


def test_position_without_treatment_entries(project, tmp_path):
    write_sources(project, skip=("treatment",))  # treatment.parquet is then not needed
    with_mapping(
        project,
        tmp_path,
        "position",
        lambda m: {**m, "treatment": {**m["treatment"], "enabled": False}},
    )
    errors, out, _ = build(project, "position")
    assert errors == 0
    expected = [r for r in POSITION if r[2] != PRONE]
    expected[
        expected.index(("10", utc(2014, 1, 2, 1, 0), f"chair; {PRONE}", "prone"))
    ] = ("10", utc(2014, 1, 2, 1, 0), "chair", "not_prone")
    assert out.rows() == expected


def test_ecmo_mcs(project):
    write_sources(project)
    errors, out, issues = build(project, "ecmo_mcs")
    assert errors == 0
    assert (
        out.select(
            "hospitalization_id",
            "recorded_dttm",
            "device_name",
            "device_category",
            "mcs_group",
        ).rows()
        == ECMO
    )
    measures = ["device_metric_name", "device_rate", "sweep", "flow", "fdO2"]
    assert out.select(measures).null_count().row(0) == (len(ECMO),) * len(
        measures
    )  # EC-2: never recorded
    warnings = issues.filter(pl.col("severity") == "warning")
    assert sorted(warnings["column"]) == ["device_rate", "fdO2", "flow", "sweep"]
    assert set(warnings["check"]) == {"required_all_null"}


@pytest.mark.parametrize("table", ["position", "ecmo_mcs"])
def test_results_do_not_depend_on_row_order(project, table):
    write_sources(project)
    _, out, _ = build(project, table)
    write_sources(project, reverse=True)
    _, reversed_out, _ = build(project, table)
    assert reversed_out.equals(out)


@pytest.mark.parametrize(
    "table, edit",
    [
        ("position", lambda m: {**m, "extra": 1}),
        (
            "position",
            lambda m: {**m, "nurse_care": {"Activity": {"supine": "supine"}}},
        ),  # not a CLIF category
        (
            "position",
            lambda m: {**m, "treatment": {**m["treatment"], "enabled": "yes"}},
        ),
        ("ecmo_mcs", lambda m: {**m, "extra": 1}),
        (
            "ecmo_mcs",
            lambda m: {**m, "treatment": {**m["treatment"], "x": "Impella_CP"}},
        ),  # no mcs_group
    ],
    ids=[
        "position unknown key",
        "position bad category",
        "position enabled not bool",
        "ecmo unknown key",
        "ecmo category without group",
    ],
)
def test_malformed_mapping_raises(project, tmp_path, table, edit):
    write_sources(project)
    with_mapping(project, tmp_path, table, edit)
    with pytest.raises(ValueError, match=f"{table}.yaml"):
        run_pipeline(load_config(project), tables=[table])
