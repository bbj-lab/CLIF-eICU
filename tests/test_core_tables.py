from datetime import datetime, timezone

import polars as pl
import pytest

from clif_etl.config import load_config
from clif_etl.pipeline import run_pipeline
from tests.conftest import PATIENT_ROWS, write_staged

LOCAL_TZ = "Etc/GMT+6"


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)


def build(config_path):
    config = load_config(config_path)
    errors = run_pipeline(config, tables=["patient", "hospitalization", "adt"])
    read = lambda t: pl.read_parquet(config.output_path / f"clif_{t}.parquet")  # noqa: E731
    return errors, read("patient"), read("hospitalization"), read("adt")


def test_outputs_pass_clif_validation(project):
    errors, *_ = build(project)
    assert errors == 0


def test_hospitalization_anchor_and_length(project):
    _, _, hosp, _ = build(project)
    h10 = hosp.filter(pl.col("hospitalization_id") == "10").row(0, named=True)
    # Jan 1 of the discharge year at 08:00 local (UTC-6) -> 14:00 UTC; LOS = 3000 + 120 minutes
    assert h10["admission_dttm"] == utc(2014, 1, 1, 14, 0)
    assert h10["discharge_dttm"] == utc(2014, 1, 3, 18, 0)
    assert h10["age_at_admission"] == 90
    assert (h10["admission_type_category"], h10["discharge_category"]) == ("ed", "Expired")
    h20 = hosp.filter(pl.col("hospitalization_id") == "20").row(0, named=True)
    assert (h20["age_at_admission"], h20["admission_type_category"]) == (67, "elective")
    assert h20["discharge_category"] == "Skilled Nursing Facility (SNF)"
    h30 = hosp.filter(pl.col("hospitalization_id") == "30").row(0, named=True)
    assert (h30["admission_type_category"], h30["discharge_category"]) == ("other", "Missing")


def test_recorded_clock_times_are_reproduced(project):
    """Decoding with the configured zone gives back every eICU *time24 value, to the minute."""
    _, _, hosp, adt = build(project)
    src = pl.DataFrame(PATIENT_ROWS)
    clock = lambda c: pl.col(c).dt.convert_time_zone(LOCAL_TZ).dt.strftime("%H:%M")  # noqa: E731
    src = src.with_columns(pl.col("^.*time24$").str.slice(0, 5))
    adt_clock = adt.select("hospitalization_id", clock("in_dttm").alias("in"), clock("out_dttm").alias("out"))
    assert sorted(adt_clock.select("in", "out").rows()) == sorted(src.select("unitadmittime24", "unitdischargetime24").rows())
    hosp_clock = hosp.select(clock("admission_dttm"), clock("discharge_dttm")).rows()
    assert sorted(hosp_clock) == sorted(src.unique("patienthealthsystemstayid").select(
        "hospitaladmittime24", "hospitaldischargetime24").rows())


def test_unit_stays_share_one_hospital_timeline(project):
    _, _, _, adt = build(project)
    stays = adt.filter(pl.col("hospitalization_id") == "10").sort("in_dttm")
    assert stays["location_type"].to_list() == ["medical_icu", "mixed_neuro_icu"]  # A-2
    # second unit stay starts 2,120 minutes after the hospital admission at 14:00 UTC
    assert stays["in_dttm"][1] == utc(2014, 1, 3, 1, 20)
    assert set(adt["hospital_type"]) == {"academic", "community"}


def test_unit_stays_starting_together_keep_the_longest(project, tmp_path):
    """A-3: a zero-length unit stay that starts in the same minute as another of its hospitalization is dropped."""
    blip = {**PATIENT_ROWS[0], "patientunitstayid": 99, "unittype": "SICU", "unitdischargeoffset": 0,
            "unitdischargetime24": "10:00:00"}  # lower ID, same visit number, same start as unit stay 100
    write_staged(tmp_path / "staged", patient_rows=[blip, *PATIENT_ROWS])
    errors, _, _, adt = build(project)
    assert errors == 0
    stays = adt.filter(pl.col("hospitalization_id") == "10").sort("in_dttm")
    assert stays.select("location_name", "in_dttm", "out_dttm").rows() == [
        ("MICU", utc(2014, 1, 1, 16, 0), utc(2014, 1, 2, 16, 0)),
        ("Neuro ICU", utc(2014, 1, 3, 1, 20), utc(2014, 1, 3, 9, 40)),
    ]
    issues = pl.read_csv(load_config(project).output_path / "clif_adt_validation.csv")
    assert issues.filter(pl.col("check") == "duplicate_key").height == 0


def test_patient_prefers_informative_values_and_records_death(project):
    _, pat, _, _ = build(project)
    p1 = pat.filter(pl.col("patient_id") == "001-1").row(0, named=True)
    assert (p1["sex_name"], p1["sex_category"]) == ("Female", "Female")  # first stay says "Unknown"
    assert (p1["race_category"], p1["ethnicity_category"]) == ("Black or African American", "Unknown")
    assert p1["death_dttm"] == utc(2014, 1, 3, 18, 0)
    p2 = pat.filter(pl.col("patient_id") == "002-2").row(0, named=True)
    assert (p2["race_category"], p2["ethnicity_category"], p2["death_dttm"]) == ("Unknown", "Hispanic", None)
    assert pat["language_category"].unique().to_list() == ["Unknown or NA"]


def test_results_do_not_depend_on_row_order(project, tmp_path):
    first = build(project)[1:]
    write_staged(tmp_path / "staged", patient_rows=list(reversed(PATIENT_ROWS)))
    second = build(project)[1:]
    for a, b in zip(first, second):
        assert a.equals(b)


def test_unknown_table_names_are_rejected(project):
    with pytest.raises(SystemExit, match="patinet"):
        run_pipeline(load_config(project), tables=["patinet"])


@pytest.mark.parametrize("table, decision", [("patient_procedures", "PP-1"), ("microbiology_nonculture", "MN-1")])
def test_unavailable_tables_say_why(project, table, decision):
    with pytest.raises(SystemExit, match=f"not available from eICU.*{decision}"):
        run_pipeline(load_config(project), tables=[table])


def test_empty_text_is_missing(project, tmp_path):
    """G-8: eICU writes a missing text value as an empty string."""
    rows = [dict(r) for r in PATIENT_ROWS]
    rows[0].update(gender="", ethnicity="")                                # unit stay 100, first of patient 001-1
    rows[1].update(gender="Unknown", ethnicity="Other/Unknown")             # unit stay 101
    rows[3].update(hospitaladmitsource="", hospitaldischargelocation="")    # hospitalization 30
    write_staged(tmp_path / "staged", patient_rows=rows)
    errors, pat, hosp, _ = build(project)
    assert errors == 0
    p1 = pat.filter(pl.col("patient_id") == "001-1").row(0, named=True)
    assert (p1["sex_name"], p1["race_name"], p1["ethnicity_name"]) == ("Unknown", "Other/Unknown", "Other/Unknown")
    h30 = hosp.filter(pl.col("hospitalization_id") == "30").row(0, named=True)
    assert (h30["admission_type_name"], h30["discharge_name"]) == (None, None)
    assert (h30["admission_type_category"], h30["discharge_category"]) == ("other", "Missing")


def test_end_before_start_is_reported(project, tmp_path):
    """H-5: a hospital or unit stay that ends before it starts is kept and reported."""
    rows = [dict(r) for r in PATIENT_ROWS]
    rows[3].update(hospitaldischargeoffset=-10, unitdischargeoffset=-10)  # hospitalization 30 ends 10 minutes early
    write_staged(tmp_path / "staged", patient_rows=rows)
    errors, _, hosp, adt = build(project)
    assert errors == 0 and hosp.height == 3 and adt.height == 4
    output = load_config(project).output_path
    for table, column in [("hospitalization", "discharge_dttm"), ("adt", "out_dttm")]:
        issues = pl.read_csv(output / f"clif_{table}_validation.csv")
        assert issues.filter(pl.col("check") == "end_before_start").select("severity", "column", "count").rows() == [
            ("warning", column, 1)]
