"""Opt-in regression checks against the credentialed eICU-CRD v2.0 release."""

import os

import polars as pl
import pytest

from clif_etl.config import load_config
from clif_etl.transformers.patient_assessments import PatientAssessmentsTransformer
from tests.conftest import REPO

pytestmark = pytest.mark.skipif(
    os.environ.get("CLIF_REVIEW_DATA") != "1",
    reason="Set CLIF_REVIEW_DATA=1 to use local credentialed staged data",
)
GCS = "notes/Progress Notes/Physical Exam/Physical Exam/Neurologic/GCS"


def test_pain_instrument_documentation():
    config = load_config(REPO / "config.yaml")
    chart = pl.scan_parquet(config.staged_path / "nurseCharting.parquet")
    stays = pl.scan_parquet(config.staged_path / "patient.parquet")
    keys = ["patientunitstayid", "nursingchartoffset"]
    label = pl.col("nursingchartcelltypevallabel")
    name = pl.col("nursingchartcelltypevalname")
    tools = (
        chart.filter((label == "Pain Assessment") & (name == "Value"))
        .group_by(keys)
        .agg(
            pl.col("nursingchartvalue")
            .sort_by(
                ["nursingchartentryoffset", "nursingchartid"],
                descending=True,
                nulls_last=True,
            )
            .first()
            .alias("tool")
        )
    )
    scores = (
        chart.filter((label == "Pain Score/Goal") & (name == "Pain Score"))
        .select(keys)
        .join(tools, on=keys, how="left")
        .join(stays.select("patientunitstayid", "hospitalid"), on="patientunitstayid")
    )
    named = pl.col("tool").is_in(
        [
            "0-10",
            "CPOT - Adult Critical Care",
            "Adult Nonverbal",
            "Faces",
            "FLACC",
            "NIPS",
        ]
    )
    counts = scores.select(
        pl.col("hospitalid").n_unique().alias("all_sites"),
        pl.col("hospitalid")
        .filter(pl.col("tool").is_not_null())
        .n_unique()
        .alias("companion_sites"),
        pl.col("hospitalid").filter(named).n_unique().alias("named_sites"),
        named.sum().alias("named_scores"),
    ).collect(engine="streaming")
    assert counts.row(0) == (112, 13, 1, 193873)


@pytest.fixture(scope="module")
def final_assessments():
    config = load_config(REPO / "config.yaml")
    category = pl.col("assessment_category")
    return (
        PatientAssessmentsTransformer(config)
        .transform()
        .filter((category == "NRS") | category.str.starts_with("gcs_"))
        .group_by("hospitalization_id", "recorded_dttm")
        .agg(
            pl.col("assessment_name").filter(category == "NRS").first().alias("nrs"),
            pl.col("text_value")
            .filter(
                (category == "gcs_total")
                & pl.col("assessment_name").str.starts_with(GCS)
            )
            .first()
            .alias("exam_text"),
            *(
                pl.col("numerical_value")
                .filter(
                    (category == f"gcs_{component}")
                    & pl.col("assessment_name").str.starts_with(GCS)
                )
                .first()
                .alias(component)
                for component in ("total", "eye", "motor", "verbal")
            ),
        )
        .collect(engine="streaming")
    )


def test_final_nrs_counts(final_assessments):
    nrs = final_assessments["nrs"].drop_nulls()
    assert len(nrs) == 2318934
    assert (~nrs.str.ends_with(" | 0-10")).sum() == 2196119


def test_physical_exam_totals(final_assessments):
    config = load_config(REPO / "config.yaml")
    exams = pl.scan_parquet(config.staged_path / "physicalExam.parquet").with_columns(
        pl.col("physicalexampath").str.replace(r"/[^/]*$", "").alias("item")
    )
    item, value = pl.col("item"), pl.col("physicalexamvalue")
    score = item == GCS + "/Score"
    keys = ["patientunitstayid", "physicalexamoffset"]
    estimated = exams.filter(score & (value == "estimated due to meds")).select(keys)
    eligible = (
        exams.join(estimated, on=keys, how="anti")
        .select(
            (score & (value == "unable to score due to meds")).sum().alias("text"),
            ((item == GCS) & value.cast(pl.Float64, strict=False).is_finite())
            .sum()
            .alias("numeric"),
        )
        .collect(engine="streaming")
    )
    assert eligible.row(0) == (13324, 76275)
    assert final_assessments["exam_text"].count() == 13151
    assert final_assessments["total"].count() == 73974
    complete = final_assessments.drop_nulls(["total", "eye", "motor", "verbal"])
    assert complete.height == 73574
    assert (
        complete.filter(
            pl.col("total") != pl.sum_horizontal("eye", "motor", "verbal")
        ).height
        == 5070
    )
