"""respiratory_support from respiratory and nurse charting, lab and respiratoryCare (DECISIONS.md RS-1 ... RS-13)."""

import shutil
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pytest
import yaml

from clif_etl.config import load_config
from clif_etl.pipeline import run_pipeline
from tests.conftest import PATIENT_ROWS, REPO, write_staged

TABLE = "respiratory_support"


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


def rc(i, stay, off, label, value, entered=None):
    return dict(
        respchartid=i,
        patientunitstayid=stay,
        respchartoffset=off,
        respchartentryoffset=off + 10 if entered is None else entered,
        respcharttypecat="respFlowSettings",
        respchartvaluelabel=label,
        respchartvalue=value,
    )


def nc(i, stay, off, label, value, entered=None):
    return dict(
        nursingchartid=i,
        patientunitstayid=stay,
        nursingchartoffset=off,
        nursingchartentryoffset=off + 10 if entered is None else entered,
        nursingchartcelltypecat="Vital Signs",
        nursingchartcelltypevallabel=label,
        nursingchartcelltypevalname=label,
        nursingchartvalue=value,
    )


def lab(i, stay, off, name, text, unit):
    return dict(
        labid=i,
        patientunitstayid=stay,
        labresultoffset=off,
        labname=name,
        labresulttext=text,
        labmeasurenameinterface=unit,
        labresultrevisedoffset=off + 30,
    )


def care(i, stay, off, airway):
    return dict(
        respcareid=i,
        patientunitstayid=stay,
        respcarestatusoffset=off,
        airwaytype=airway,
    )


# Unit stay 100: offset o -> 2014-01-01 14:00 UTC + (o + 120) min; stay 101 (same hospitalization 10):
# 14:00 UTC + (o + 2120) min; stay 200: 2015-01-02 05:50 UTC + (o + 30) min.
RESP = [
    # 17:00, a ventilated minute
    rc(1, 100, 60, "FiO2", "40", entered=70),
    rc(2, 100, 60, "FiO2", "50", entered=80),  # latest entry: 0.5
    rc(3, 100, 60, "FIO2 (%)", "60"),  # listed after FiO2
    rc(4, 100, 60, "PEEP", "5", entered=80),  # hospital entry minute 200 ...
    rc(
        5, 101, -1940, "PEEP", "6", entered=-1915
    ),  # ... loses to 205 (stay 101, same minute)
    rc(6, 100, 60, "Tidal Volume (set)", "450"),
    rc(7, 100, 60, "Vent Rate", "14"),
    rc(8, 100, 60, "Total RR", "18"),
    rc(9, 100, 60, "RR (patient)", "4"),  # not read
    rc(10, 100, 60, "Exhaled MV", "8.5"),
    rc(11, 100, 60, "Exhaled TV (patient)", "430"),
    rc(12, 100, 60, "Exhaled TV (machine)", "460"),  # listed first
    rc(13, 100, 60, "O2 Device", "Ventilator"),  # outranks the nurse's device
    rc(14, 100, 60, "Mechanical Ventilator Mode", "AC/CMV"),
    rc(15, 100, 60, "Ventilator Support Mode", "SIMV"),  # listed second
    rc(16, 100, 60, "Ventilator Type", "G5"),
    rc(17, 100, 60, "Endotracheal Tube Placement", "Teeth"),  # tracheostomy 0
    # 18:00: settings, no device -> IMV
    rc(18, 100, 120, "Tidal Volume (set)", "500"),
    rc(19, 100, 120, "Set Vt (Drager)", "0.6"),  # listed after Tidal Volume (set)
    rc(20, 100, 120, "PEEP", "8"),
    # 19:00: litres -> mL
    rc(21, 100, 180, "Set Vt (Drager)", "0.5"),
    # 21:00
    rc(22, 100, 300, "LPM O2", "40"),
    # 23:00
    rc(23, 100, 420, "B1: IPAP", "12"),
    rc(24, 100, 420, "B2: EPAP", "5"),
    # 01:00: an unclassified device with a pressure-control setting
    rc(25, 100, 540, "Pressure Control", "20"),
    # hospitalization 20
    rc(26, 200, 60, "FiO2", "15"),  # neither a fraction nor a percentage: dropped
    rc(
        27, 200, 120, "Ventilator Support Mode", "SIMV"
    ),  # an invasive mode, no device -> IMV
    rc(28, 200, 150, "Ventilator Support Mode", "Documentation undone"),
    rc(29, 200, 300, "Tracheostomy Type", "Cuffed"),
    rc(30, 999, 60, "FiO2", "40"),  # unit stay not in patient
    # RS-6: charted text
    rc(31, 200, 600, "FiO2", "45%"),  # marked "%": 0.45
    rc(32, 200, 600, "NIV Setting Set_RR", "(12)"),  # brackets removed
    rc(33, 200, 600, "PEEP", "100%"),  # a percentage outside the O2 columns: not read
    rc(34, 200, 660, "LPM O2", "50%"),  # an FiO2 charted as a flow -> fio2_set
    rc(35, 200, 720, "FiO2", "0"),  # below 0.21: dropped
    rc(36, 200, 720, "O2 Percentage", "0.15"),  # below 0.21: dropped
    rc(37, 200, 720, "Vent Rate", "12"),
]
NURSE = [
    nc(101, 100, 60, "O2 Admin Device", "nasal cannula"),
    nc(102, 100, 60, "O2 L/%", "35"),  # ranked after FiO2
    nc(103, 100, 240, "O2 Admin Device", " Nasal  Cannula "),
    nc(
        104, 100, 240, "O2 Admin Device", "vapor", entered=999
    ),  # unclassified: the classified text wins
    nc(105, 100, 240, "O2 L/%", "3"),  # a flow
    nc(106, 100, 300, "O2 Admin Device", "nasal cannula"),
    nc(107, 100, 300, "O2 Admin Device", "HFNC"),  # same entry: the higher row id wins
    nc(108, 100, 300, "O2 L/%", "40"),  # not read with high-flow nasal cannula
    nc(109, 100, 360, "O2 Admin Device", "2l"),  # not a device
    nc(
        110, 100, 360, "O2 L/%", "18"
    ),  # neither a flow nor a percentage: no row at 22:00
    nc(111, 100, 420, "O2 Admin Device", "bipap/cpap"),
    nc(112, 100, 480, "O2 Admin Device", "Trach Collar"),
    nc(113, 100, 540, "O2 Admin Device", "Ventilator/CPAP"),
    nc(114, 100, 600, "Heart Rate", "88"),  # not respiratory
    nc(115, 200, 780, "O2 Admin Device", "HFNC"),
    nc(116, 200, 780, "O2 L/%", "10"),  # a flow, read with HFNC (RS-7)
]
LABS = [
    lab(201, 200, 0, "FiO2", "60", "%"),
    lab(202, 200, 0, "FiO2", "4", "lpm"),  # reported in lpm -> lpm_set
    lab(203, 200, 0, "PEEP", "5", ""),
    lab(204, 200, 0, "TV", "0.5", "L"),  # litres -> 500 mL -> IMV
    lab(205, 200, 0, "TV", "0.4", "L/min"),  # unit not listed
    lab(206, 200, 60, "FiO2", "4", "%/L"),  # a flow or a percentage: a flow
    lab(207, 200, 60, "sodium", "140", "mmol/L"),
    lab(208, 200, 660, "LPM O2", ">15.00", "L/min"),  # censored: not read
    lab(209, 200, 780, "FiO2", "60%", "%/L"),  # marked "%": an FiO2, even with HFNC
]
CARE = [
    care(301, 100, 480, "Oral ETT"),  # 1 (trach collar) wins at 00:00
    care(302, 200, 180, "Tracheostomy"),
    care(303, 200, 240, "No Artificial Airway"),
    care(304, 200, 270, ""),
]

COLUMNS = [
    "hospitalization_id",
    "recorded_dttm",
    "device_name",
    "device_category",
    "mode_name",
    "mode_category",
    "vent_brand_name",
    "tracheostomy",
    "fio2_set",
    "lpm_set",
    "tidal_volume_set",
    "resp_rate_set",
    "pressure_control_set",
    "peak_inspiratory_pressure_set",
    "peep_set",
    "tidal_volume_obs",
    "resp_rate_obs",
    "minute_vent_obs",
]
_ = None
EXPECTED = [
    (
        "10",
        utc(2014, 1, 1, 17),
        "Ventilator",
        "IMV",
        "AC/CMV",
        "Assist Control-Volume Control",
        "G5",
        0,
        0.5,
        _,
        450.0,
        14.0,
        _,
        _,
        6.0,
        460.0,
        18.0,
        8.5,
    ),
    (
        "10",
        utc(2014, 1, 1, 18),
        _,
        "IMV",
        _,
        _,
        _,
        _,
        _,
        _,
        500.0,
        _,
        _,
        _,
        8.0,
        _,
        _,
        _,
    ),
    ("10", utc(2014, 1, 1, 19), _, "IMV", _, _, _, _, _, _, 500.0, _, _, _, _, _, _, _),
    (
        "10",
        utc(2014, 1, 1, 20),
        "Nasal  Cannula",
        "Nasal Cannula",
        _,
        _,
        _,
        _,
        _,
        3.0,
        _,
        _,
        _,
        _,
        _,
        _,
        _,
        _,
    ),
    (
        "10",
        utc(2014, 1, 1, 21),
        "HFNC",
        "High Flow NC",
        _,
        _,
        _,
        _,
        _,
        40.0,
        _,
        _,
        _,
        _,
        _,
        _,
        _,
        _,
    ),
    (
        "10",
        utc(2014, 1, 1, 23),
        "bipap/cpap",
        "NIPPV",
        _,
        "Pressure Support/CPAP",
        _,
        _,
        _,
        _,
        _,
        _,
        _,
        12.0,
        5.0,
        _,
        _,
        _,
    ),
    (
        "10",
        utc(2014, 1, 2, 0),
        "Trach Collar",
        "Trach Collar",
        _,
        _,
        _,
        1,
        _,
        _,
        _,
        _,
        _,
        _,
        _,
        _,
        _,
        _,
    ),
    (
        "10",
        utc(2014, 1, 2, 1),
        "Ventilator/CPAP",
        "IMV",
        _,
        _,
        _,
        _,
        _,
        _,
        _,
        _,
        20.0,
        _,
        _,
        _,
        _,
        _,
    ),
    (
        "20",
        utc(2015, 1, 2, 6, 20),
        _,
        "IMV",
        _,
        _,
        _,
        _,
        0.6,
        4.0,
        500.0,
        _,
        _,
        _,
        5.0,
        _,
        _,
        _,
    ),
    ("20", utc(2015, 1, 2, 7, 20), _, _, _, _, _, _, _, 4.0, _, _, _, _, _, _, _, _),
    (
        "20",
        utc(2015, 1, 2, 8, 20),
        _,
        "IMV",
        "SIMV",
        "SIMV",
        _,
        _,
        _,
        _,
        _,
        _,
        _,
        _,
        _,
        _,
        _,
        _,
    ),
    ("20", utc(2015, 1, 2, 9, 20), _, _, _, _, _, 1, _, _, _, _, _, _, _, _, _, _),
    ("20", utc(2015, 1, 2, 10, 20), _, _, _, _, _, 0, _, _, _, _, _, _, _, _, _, _),
    ("20", utc(2015, 1, 2, 11, 20), _, _, _, _, _, 1, _, _, _, _, _, _, _, _, _, _),
    (
        "20",
        utc(2015, 1, 2, 16, 20),
        _,
        _,
        _,
        _,
        _,
        _,
        0.45,
        _,
        _,
        12.0,
        _,
        _,
        _,
        _,
        _,
        _,
    ),
    ("20", utc(2015, 1, 2, 17, 20), _, _, _, _, _, _, 0.5, _, _, _, _, _, _, _, _, _),
    ("20", utc(2015, 1, 2, 18, 20), _, _, _, _, _, _, _, _, _, 12.0, _, _, _, _, _, _),
    (
        "20",
        utc(2015, 1, 2, 19, 20),
        "HFNC",
        "High Flow NC",
        _,
        _,
        _,
        _,
        0.6,
        10.0,
        _,
        _,
        _,
        _,
        _,
        _,
        _,
        _,
    ),
]
SCHEMAS = {
    "respiratoryCharting": {
        "respchartid": pl.Int64,
        "patientunitstayid": pl.Int64,
        "respchartoffset": pl.Int64,
        "respchartentryoffset": pl.Int64,
        "respcharttypecat": pl.String,
        "respchartvaluelabel": pl.String,
        "respchartvalue": pl.String,
    },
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
    "lab": {
        "labid": pl.Int64,
        "patientunitstayid": pl.Int64,
        "labresultoffset": pl.Int64,
        "labname": pl.String,
        "labresulttext": pl.String,
        "labmeasurenameinterface": pl.String,
        "labresultrevisedoffset": pl.Int64,
    },
    "respiratoryCare": {
        "respcareid": pl.Int64,
        "patientunitstayid": pl.Int64,
        "respcarestatusoffset": pl.Int64,
        "airwaytype": pl.String,
    },
}


def write_sources(config_path: Path, reverse: bool = False, resp: list = RESP) -> None:
    staged = Path(load_config(config_path).staged_path)
    for table, rows in {
        "respiratoryCharting": resp,
        "nurseCharting": NURSE,
        "lab": LABS,
        "respiratoryCare": CARE,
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


def test_respiratory_support(project):
    write_sources(project)
    errors, out, issues = build(project)
    assert errors == 0
    assert issues.filter(pl.col("severity") == "error").height == 0
    assert out.select(COLUMNS).rows() == EXPECTED
    assert (
        out.select("device_id", "inspiratory_time_set", "peep_obs").null_count().row(0)
        == (len(EXPECTED),) * 3
    )
    assert (
        out.select("hospitalization_id", "recorded_dttm").is_unique().all()
    )  # clifpy's composite key (RS-2)


def test_results_do_not_depend_on_row_order(project):
    write_sources(project)
    _, out, _ = build(project)
    write_staged(Path(load_config(project).staged_path), list(reversed(PATIENT_ROWS)))
    write_sources(project, reverse=True)
    _, reversed_out, _ = build(project)
    assert reversed_out.equals(out)


def test_hospital_specific_labels(project):
    """RS-13: at hospitals 243-245 Exhaled MV is a tidal volume and TV/kg IBW the set tidal volume."""
    rows = [
        dict(r, hospitalid=243) if r["patientunitstayid"] == 200 else r
        for r in PATIENT_ROWS
    ]
    write_staged(Path(load_config(project).staged_path), rows)
    write_sources(
        project,
        resp=[
            *RESP,
            rc(40, 200, 400, "Exhaled MV", "520"),  # a tidal volume: not read
            rc(41, 200, 400, "TV/kg IBW", "500"),  # the set tidal volume
            rc(42, 200, 400, "Total RR", "16"),
            rc(43, 100, 400, "TV/kg IBW", "7.5"),  # hospital 1: a ratio, not read
            rc(44, 100, 400, "Total RR", "15"),
        ],
    )
    errors, out, _ = build(project)
    assert errors == 0
    cols = ["tidal_volume_set", "minute_vent_obs", "resp_rate_obs"]
    at = lambda h, t: out.filter(
        (pl.col("hospitalization_id") == h) & (pl.col("recorded_dttm") == t)
    ).select(cols)  # noqa: E731
    assert at("20", utc(2015, 1, 2, 13, 0)).rows() == [(500.0, None, 16.0)]
    assert at("10", utc(2014, 1, 1, 22, 40)).rows() == [(None, None, 15.0)]
    assert at("10", utc(2014, 1, 1, 17)).rows() == [
        (450.0, 8.5, 18.0)
    ]  # Exhaled MV elsewhere: minute ventilation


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


@pytest.mark.parametrize(
    "edit",
    [
        _set("extra", 1),
        _set(
            "numeric.fio2_obs",
            [{"table": "respiratoryCharting", "label": "FiO2 measured"}],
        ),
        _set("numeric.lpm_set.1", {"table": "respiratoryCharting", "label": "FiO2"}),
        _set("numeric.fio2_set.0.convert", "percent"),
        _set("numeric.fio2_set.4", {"table": "lab", "label": "FiO2"}),
        _set("devices.categories.Ventilator", ["vent"]),
        _set("devices.categories.Room Air", ["ventilator"]),
        _set("devices.not_devices", ["Nasal Cannula"]),
        _set("modes.categories.Bilevel", ["bipap"]),
        _set("tracheostomy.device_texts.absent", ["trach collar"]),
        _set("imv_inference.mode_categories", ["IMV"]),
        _set("o2_flow_or_percent.flow_max", 30),
        _set("numeric.minute_vent_obs.0.hospitals", [243]),
        _set("numeric.minute_vent_obs.0.not_hospitals", "243"),
        _set("numeric.minute_vent_obs.0.not_hospitals", []),
        _set("o2_flow_or_percent.sources.0.hospitals", [243]),
    ],
    ids=[
        "unknown top-level key",
        "column not in CLIF 2.1",
        "source listed twice",
        "unknown conversion",
        "lab source without units",
        "device category not in CLIF 2.1",
        "device text listed twice",
        "text not normalised",
        "mode category not in CLIF 2.1",
        "airway text both present and absent",
        "inference mode not in CLIF 2.1",
        "flow range overlaps the percentage range",
        "hospitals and not_hospitals",
        "hospitals not a list",
        "hospitals empty",
        "hospital filter on an O2 source",
    ],
)
def test_malformed_mapping_raises(project, tmp_path, edit):
    write_sources(project)
    with_mapping(project, tmp_path, edit)
    with pytest.raises(ValueError, match=f"{TABLE}.yaml"):
        run_pipeline(load_config(project), tables=[TABLE])
