"""G-3: clifpy's composite keys, plausible ranges and hospitalization window, as clifpy's
assessment reads them from the vendored validation_rules.yaml and outlier_config.yaml."""

from datetime import UTC, datetime

import polars as pl

from clif_etl.config import load_config
from clif_etl.conform import conform
from clif_etl.pipeline import run_pipeline
from clif_etl.validate import validate
from tests.conftest import PATIENT_ROWS, write_staged

NOTE = "; over 10%, which clifpy reports as an error"


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=UTC)


def write(tmp_path, table: str, **columns):
    """A table with the given columns and typed nulls elsewhere, as the pipeline writes it."""
    path = tmp_path / f"clif_{table}.parquet"
    conform(pl.LazyFrame(columns), table).collect().write_parquet(path)
    return path


def found(issues: pl.DataFrame, check: str) -> list[tuple]:
    return (
        issues.filter(pl.col("check") == check)
        .select("severity", "column", "count", "detail")
        .rows()
    )


def test_clifpy_composite_key(tmp_path):
    """The vitals schema declares no key; clifpy's key comes from validation_rules.yaml."""
    path = write(
        tmp_path,
        "vitals",
        hospitalization_id=["1", "1", "1"],
        recorded_dttm=[utc(2020, 1, 1, 8)] * 3,
        vital_category=["heart_rate", "heart_rate", "map"],
        vital_value=[80.0, 82.0, 70.0],
    )
    assert found(validate(path, "vitals"), "duplicate_key") == [
        (
            "warning",
            "hospitalization_id,recorded_dttm,vital_category",
            1,
            "1 extra rows share a composite key (33.333% of rows)" + NOTE,
        )
    ]


def test_clifpy_ranges(tmp_path):
    """One range per column, ranges by category, and by category and unit, matched in lower case."""
    resp = write(
        tmp_path,
        "respiratory_support",
        hospitalization_id=["1"] * 3,
        fio2_set=[0.5, 0.15, 1.0],
    )
    assert found(validate(resp, "respiratory_support"), "outside_range") == [
        (
            "warning",
            "fio2_set",
            1,
            "33.333% of 3 values outside clifpy range [0.21, 1]" + NOTE,
        )
    ]
    scores = write(
        tmp_path,
        "patient_assessments",
        assessment_category=["gcs_total"] * 10 + ["braden_total"],
        numerical_value=[3.0] * 8 + [15.0, 16.0, 40.0],
    )
    assert found(validate(scores, "patient_assessments"), "outside_range") == [
        (
            "warning",
            "numerical_value[braden_total]",
            1,
            "100.000% of 1 values outside clifpy range [6, 23]" + NOTE,
        ),
        # 1 of 10 is not over 10%: clifpy reports a warning
        (
            "warning",
            "numerical_value[gcs_total]",
            1,
            "10.000% of 10 values outside clifpy range [3, 15]",
        ),
    ]
    doses = write(
        tmp_path,
        "medication_admin_continuous",
        med_category=["norepinephrine"] * 4,
        med_dose_unit=["mcg/kg/min", "MCG/KG/MIN ", "mcg/min", "ml/hr"],
        med_dose=[0.1, 5.0, 250.0, 9999.0],  # no range for ml/hr
    )
    assert found(validate(doses, "medication_admin_continuous"), "outside_range") == [
        (
            "warning",
            "med_dose[norepinephrine, mcg/kg/min]",
            1,
            "50.000% of 2 values outside clifpy range [0, 3]" + NOTE,
        ),
        (
            "warning",
            "med_dose[norepinephrine, mcg/min]",
            1,
            "100.000% of 1 values outside clifpy range [0, 200]" + NOTE,
        ),
    ]


def test_times_outside_the_hospitalization(tmp_path):
    hosp = write(
        tmp_path,
        "hospitalization",
        hospitalization_id=["1", "2"],
        admission_dttm=[utc(2020, 1, 1, 10), utc(2020, 1, 1, 10)],
        discharge_dttm=[utc(2020, 1, 1, 20), None],
    )
    vitals = write(
        tmp_path,
        "vitals",
        hospitalization_id=["1", "1", "1", "1", "2", "9"],
        recorded_dttm=[
            utc(2020, 1, 1, h) for h in (9, 10, 20, 21, 5, 5)
        ],  # stay 2 has no discharge, 9 no stay
        vital_category=["heart_rate"] * 6,
        vital_value=[80.0] * 6,
    )
    assert found(validate(vitals, "vitals", hosp), "outside_hospitalization") == [
        (
            "warning",
            "recorded_dttm",
            2,
            "1 before admission_dttm and 1 after discharge_dttm (50.000% of 4 rows)"
            + NOTE,
        )
    ]
    assert found(validate(vitals, "vitals"), "outside_hospitalization") == [
        ("info", None, None, "not checked: no hospitalization table")
    ]


def test_pipeline_checks_times_against_its_hospitalization(project, tmp_path):
    """x.2: a unit stay that starts before the hospital admission is kept and reported."""
    rows = [dict(r) for r in PATIENT_ROWS]
    rows[3].update(
        hospitaladmitoffset=30
    )  # hospitalization 30 is admitted 30 minutes into its unit stay
    write_staged(tmp_path / "staged", patient_rows=rows)
    config = load_config(project)
    assert run_pipeline(config, tables=["patient", "hospitalization", "adt"]) == 0
    issues = pl.read_csv(config.output_path / "clif_adt_validation.csv")
    assert found(issues, "outside_hospitalization") == [
        (
            "warning",
            "in_dttm",
            1,
            "1 before admission_dttm and 0 after discharge_dttm (25.000% of 4 rows)"
            + NOTE,
        )
    ]
