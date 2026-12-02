import shutil
from datetime import datetime, timedelta, timezone

import polars as pl
import yaml

from clif_etl.config import load_config
from clif_etl.pipeline import run_pipeline
from tests.conftest import REPO

ADMIT = datetime(2014, 1, 1, 14, 0, tzinfo=timezone.utc)  # hospital admission of unit stay 100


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
    rows = {(r["vital_name"], r["recorded_dttm"]): r for r in v.filter(pl.col("hospitalization_id") == "10").iter_rows(named=True)}
    assert rows[("Heart Rate", at(60))]["vital_value"] == 88.0
    assert v.filter((pl.col("vital_category") == "heart_rate")).height == 1  # "--" dropped
    assert rows[("Non-Invasive BP Systolic", at(60))]["meas_site_name"] == "cuff"
    temp = rows[("Temperature (C)", at(120))]
    assert (temp["vital_value"], temp["meas_site_name"]) == (37.5, "Oral")
    assert ("Temperature (F)", at(120)) not in rows  # Fahrenheit duplicate of a Celsius value
    assert abs(rows[("Temperature (F)", at(180))]["vital_value"] - 38.0) < 1e-9
    assert rows[("MAP (mmHg)", at(200))]["vital_category"] == "map"
    assert abs(rows[("Temperature (C)", at(240))]["vital_value"] - 37.0) < 1e-9  # 98.6 charted as "Celsius"
    assert not v.filter(pl.col("vital_name").str.starts_with("vitalPeriodic")).height  # monitor off by default
    weights = v.filter(pl.col("vital_category") == "weight_kg").sort("vital_value")["vital_value"].to_list()
    assert weights == [80.0, 88.0, 90.0]  # the 0 discharge weight of stay 100 is dropped
    assert set(v["vital_category"]) == {"heart_rate", "sbp", "temp_c", "map", "height_cm", "weight_kg"}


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
    assert sorted(monitor["vital_category"]) == ["heart_rate", "respiratory_rate", "spo2"]
    assert set(monitor["recorded_dttm"]) == {at(5)}


def test_labs(project):
    errors, labs = build(project, "labs")
    assert errors == 0
    by = lambda name: labs.filter(pl.col("lab_name") == name).sort("lab_collect_dttm")  # noqa: E731
    sodium = by("sodium").row(0, named=True)
    assert by("sodium").height == 1  # the row reported in mg/dL is excluded
    assert (sodium["lab_value"], sodium["lab_value_numeric"], sodium["reference_unit"]) == ("138", 138.0, "mmol/l")
    assert (sodium["lab_collect_dttm"], sodium["lab_result_dttm"], sodium["lab_order_dttm"]) == (at(30), at(90), at(30))
    assert sodium["lab_order_category"] == "bmp" and sodium["lab_specimen_category"] == "blood/plasma/serum"
    assert by("potassium")["lab_value_numeric"].to_list() == [4.1]  # conflicting draw at 40 dropped
    trop = by("troponin - I").row(0, named=True)
    assert (trop["lab_value"], trop["lab_value_numeric"], trop["reference_unit"]) == ("0.05", 50.0, "ng/l")
    ica = by("ionized calcium")
    assert ica["lab_value"].to_list() == ["1.10", "4.50", "1.12"]  # values as reported
    expected = [1.10 * 4.008, 4.5, 1.12 * 4.008]  # from the reported text, not eICU's converted 4.41
    assert all(abs(a - b) < 1e-9 for a, b in zip(ica["lab_value_numeric"].to_list(), expected))
    creat = by("creatinine").row(0, named=True)
    assert creat["lab_result_dttm"] == creat["lab_collect_dttm"] == at(100)
    trop_t = by("troponin - T").row(0, named=True)
    assert (trop_t["lab_value"], trop_t["lab_value_numeric"]) == ("<0.01", 10.0)
    assert abs(by("magnesium")["lab_value_numeric"][0] - 1.6 * 1.215) < 1e-9
    crp = by("CRP").row(0, named=True)
    assert (crp["lab_category"], crp["lab_value_numeric"], crp["reference_unit"]) == ("crp", 69.0, "mg/l")
    lymphs = dict(by("-lymphs").select("lab_category", "lab_value_numeric").iter_rows())
    assert lymphs == {"lymphocytes_absolute": 1.2, "lymphocytes_percent": 12.0}  # blank unit excluded
    assert by("-lymphs").filter(pl.col("lab_category") == "lymphocytes_absolute")["reference_unit"][0] == "10^3/ul"
    assert by("Total CO2")["lab_value_numeric"].to_list() == [25.0]  # the mm(hg) row is excluded
    assert by("WBC x 1000")["lab_value_numeric"].to_list() == [10.2]
    assert "Hct" not in labs["lab_name"].to_list()
    assert labs.height == 14
