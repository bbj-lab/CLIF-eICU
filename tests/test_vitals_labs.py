import shutil
from datetime import datetime, timedelta, timezone

import polars as pl
import pytest
import yaml

from clif_etl.config import load_config
from clif_etl.pipeline import run_pipeline
from tests import conftest
from tests.conftest import REPO

ADMIT = datetime(
    2014, 1, 1, 14, 0, tzinfo=timezone.utc
)  # hospital admission of unit stay 100


def at(offset: int) -> datetime:
    """UTC time of an offset of unit stay 100 (unit admission is 120 minutes after hospital admission)."""
    return ADMIT + timedelta(minutes=offset + 120)


def build(config_path, table):
    config = load_config(config_path)
    errors = run_pipeline(config, tables=[table])
    return errors, pl.read_parquet(config.output_path / f"clif_{table}.parquet")


def test_vitals(project):
    errors, v = build(project, "vitals")
    assert errors == 0
    rows = {
        (r["vital_name"], r["recorded_dttm"]): r
        for r in v.filter(pl.col("hospitalization_id") == "10").iter_rows(named=True)
    }
    assert rows[("Heart Rate", at(60))]["vital_value"] == 88.0
    assert (
        v.filter((pl.col("vital_category") == "heart_rate")).height == 1
    )  # "--" dropped
    assert rows[("Non-Invasive BP Systolic", at(60))]["meas_site_name"] == "cuff"
    spo2 = rows[("SpO2", at(90))]  # V-2: the label, since the value name is "Value"
    assert (spo2["vital_category"], spo2["vital_value"]) == ("spo2", 97.0)
    temp = rows[("Temperature (C)", at(120))]
    assert (temp["vital_value"], temp["meas_site_name"]) == (37.5, "Oral")
    assert (
        "Temperature (F)",
        at(120),
    ) not in rows  # Fahrenheit duplicate of a Celsius value
    assert abs(rows[("Temperature (F)", at(180))]["vital_value"] - 38.0) < 1e-9
    assert rows[("MAP (mmHg)", at(200))]["vital_category"] == "map"
    assert (
        abs(rows[("Temperature (C)", at(240))]["vital_value"] - 37.0) < 1e-9
    )  # 98.6 charted as "Celsius"
    assert not v.filter(
        pl.col("vital_name").str.starts_with("vitalPeriodic")
    ).height  # monitor off by default
    weights = v.filter(pl.col("vital_category") == "weight_kg").sort("vital_value")
    # V-6: admission weights at unit admission, intake/output weights at their charting time; values <= 0
    # and the patient table's discharge weight are not read
    assert weights.select("vital_name", "vital_value").rows() == [
        ("admissionweight", 80.0),
        ("Bodyweight (kg)", 81.5),
        ("Bodyweight (kg)", 88.0),
        ("admissionweight", 90.0),
    ]
    assert rows[("Bodyweight (kg)", at(300))]["vital_value"] == 81.5
    assert set(v["vital_category"]) == {
        "heart_rate",
        "sbp",
        "spo2",
        "temp_c",
        "map",
        "height_cm",
        "weight_kg",
    }


def test_vitals_monitor_source_can_be_enabled(project, tmp_path):
    mappings = tmp_path / "mappings"
    shutil.copytree(REPO / "mappings", mappings)
    spec = yaml.safe_load((mappings / "vitals.yaml").read_text())
    spec["monitor"]["vitalPeriodic"]["enabled"] = True
    (mappings / "vitals.yaml").write_text(yaml.safe_dump(spec))
    cfg = yaml.safe_load(project.read_text())
    cfg["mappings_path"] = str(mappings)
    project.write_text(yaml.safe_dump(cfg))
    errors, v = build(project, "vitals")
    monitor = v.filter(pl.col("vital_name").str.starts_with("vitalPeriodic"))
    assert errors == 0
    assert sorted(monitor["vital_category"]) == [
        "heart_rate",
        "respiratory_rate",
        "spo2",
    ]
    assert set(monitor["recorded_dttm"]) == {at(5)}


def test_labs(project):
    errors, labs = build(project, "labs")
    assert errors == 0
    by = lambda name: labs.filter(pl.col("lab_name") == name).sort("lab_collect_dttm")  # noqa: E731
    sodium = by("sodium").row(0, named=True)
    assert by("sodium").height == 1  # the row reported in mg/dL is excluded
    assert (
        sodium["lab_value"],
        sodium["lab_value_numeric"],
        sodium["reference_unit"],
    ) == ("138", 138.0, "mmol/l")
    assert (
        sodium["lab_collect_dttm"],
        sodium["lab_result_dttm"],
        sodium["lab_order_dttm"],
    ) == (at(30), at(90), at(30))
    assert (
        sodium["lab_order_category"] == "bmp"
        and sodium["lab_specimen_category"] == "blood/plasma/serum"
    )
    assert by("potassium")["lab_value_numeric"].to_list() == [
        4.1
    ]  # conflicting draw at 40 dropped
    trop = by("troponin - I").row(0, named=True)
    assert (trop["lab_value"], trop["lab_value_numeric"], trop["reference_unit"]) == (
        "0.05",
        50.0,
        "ng/l",
    )
    ica = by("ionized calcium")
    assert ica["lab_value"].to_list() == ["1.10", "4.50", "1.12"]  # values as reported
    expected = [
        1.10 * 4.008,
        4.5,
        1.12 * 4.008,
    ]  # from the reported text, not eICU's converted 4.41
    assert all(
        abs(a - b) < 1e-9 for a, b in zip(ica["lab_value_numeric"].to_list(), expected)
    )
    creat = by("creatinine").row(0, named=True)
    assert creat["lab_result_dttm"] == creat["lab_collect_dttm"] == at(100)
    trop_t = by("troponin - T").row(0, named=True)
    assert (trop_t["lab_value"], trop_t["lab_value_numeric"]) == ("<0.01", 10.0)
    assert abs(by("magnesium")["lab_value_numeric"][0] - 1.6 * 1.215) < 1e-9
    crp = by("CRP").row(0, named=True)
    assert (crp["lab_category"], crp["lab_value_numeric"], crp["reference_unit"]) == (
        "crp",
        69.0,
        "mg/l",
    )
    lymphs = dict(by("-lymphs").select("lab_category", "lab_value_numeric").iter_rows())
    assert lymphs == {
        "lymphocytes_absolute": 1.2,
        "lymphocytes_percent": 12.0,
    }  # blank unit excluded
    assert (
        by("-lymphs").filter(pl.col("lab_category") == "lymphocytes_absolute")[
            "reference_unit"
        ][0]
        == "10^3/ul"
    )
    assert by("Total CO2")["lab_value_numeric"].to_list() == [
        25.0
    ]  # mm(hg) and with a blood gas: excluded
    assert by("HCO3").height == 0 and by("pH")["lab_category"].to_list() == [
        "ph_arterial"
    ]
    assert by("WBC x 1000")["lab_value_numeric"].to_list() == [10.2]
    assert "Hct" not in labs["lab_name"].to_list()
    assert by("chloride").height == 0  # empty result (G-8)
    assert labs.height == 15


def test_exact_duplicates_are_dropped(project, monkeypatch):
    """V-8, L-13: a second unit stay starting with unit stay 100 repeats its admission measures, a heart rate and
    a sodium draw. The copies are exact duplicates and give no rows; a different value at the same time is kept."""
    monkeypatch.setitem(conftest.MEASURES, 99, conftest.MEASURES[100])
    twin = {
        **conftest.PATIENT_ROWS[0],
        "patientunitstayid": 99,
        "unitdischargeoffset": 0,
        "unitdischargetime24": "10:00:00",
    }
    staged = load_config(project).staged_path
    conftest.write_staged(staged, patient_rows=[twin, *conftest.PATIENT_ROWS])
    charted = [
        conftest.NC(
            99, 60, "Heart Rate", "Heart Rate", "88"
        ),  # as charted in unit stay 100
        conftest.NC(99, 60, "Heart Rate", "Heart Rate", "90"),
    ]  # another value: kept
    pl.DataFrame([*conftest.NURSE_CHARTING_ROWS, *charted]).write_parquet(
        staged / "nurseCharting.parquet"
    )
    sodium = {
        **conftest.LAB(30, "sodium", 138.0, "138", "mmol/L", 90),
        "patientunitstayid": 99,
    }
    pl.DataFrame([*conftest.LAB_ROWS, sodium]).write_parquet(staged / "lab.parquet")
    errors, v = build(project, "vitals")
    assert errors == 0
    h10 = v.filter(pl.col("hospitalization_id") == "10")
    admission = h10.filter(pl.col("vital_name").str.starts_with("admission")).sort(
        "vital_category"
    )
    assert admission.select("vital_category", "vital_value").rows() == [
        ("height_cm", 170.0),
        ("weight_kg", 80.0),
    ]
    assert sorted(
        h10.filter(pl.col("vital_category") == "heart_rate")["vital_value"]
    ) == [88.0, 90.0]
    errors, labs = build(project, "labs")
    assert errors == 0
    assert labs.filter(pl.col("lab_name") == "sodium")["lab_value"].to_list() == ["138"]
    assert labs.height == 15


def test_vitals_and_labs_do_not_depend_on_row_order(project):
    """G-9: rows are sorted by every column, so reversed input gives the same output, row for row."""
    first = {table: build(project, table)[1] for table in ("vitals", "labs")}
    staged = load_config(project).staged_path
    for name in ("patient", "nurseCharting", "intakeOutput", "lab"):
        pl.read_parquet(staged / f"{name}.parquet").reverse().write_parquet(
            staged / f"{name}.parquet"
        )
    for table, out in first.items():
        assert build(project, table)[1].equals(out), table


def _lab_item(name, **change):
    def edit(m):
        item = next(it for it in m["labs"] if it["labname"] == name)
        item.update(change)
        return m

    return edit


@pytest.mark.parametrize(
    "edit",
    [
        _lab_item("sodium", extra=1),
        _lab_item("sodium", below=2.5),
        _lab_item("Total CO2", not_drawn_with="pH"),
        _lab_item("Total CO2", not_drawn_with=[]),
        _lab_item("Total CO2", not_drawn_with=["Total CO2"]),
        _lab_item("-lymphs", not_drawn_with=["pH"]),
    ],
    ids=[
        "unknown item key",
        "below without below_factor",
        "not_drawn_with not a list",
        "not_drawn_with empty",
        "not_drawn_with itself",
        "not_drawn_with on a lab listed twice",
    ],
)
def test_malformed_lab_mapping_raises(project, tmp_path, edit):
    mappings = tmp_path / "mappings"
    shutil.copytree(REPO / "mappings", mappings)
    path = mappings / "labs.yaml"
    path.write_text(yaml.safe_dump(edit(yaml.safe_load(path.read_text()))))
    cfg = yaml.safe_load(project.read_text())
    cfg["mappings_path"] = str(mappings)
    project.write_text(yaml.safe_dump(cfg))
    with pytest.raises(ValueError, match="labs.yaml"):
        run_pipeline(load_config(project), tables=["labs"])
