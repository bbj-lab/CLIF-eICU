"""crrt_therapy from eICU's documented CVVH and CVVHD treatments (DECISIONS.md CR-1 ... CR-6)."""

import shutil
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pytest
import yaml

from clif_etl.config import load_config
from clif_etl.pipeline import run_pipeline
from tests.conftest import PATIENT_ROWS, REPO, write_staged

TABLE = "crrt_therapy"
CVVHD, CVVH = "renal|dialysis|C V V H D", "renal|dialysis|C V V H"


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


def treat(i, stay, off, string, active=False):
    return dict(
        treatmentid=i,
        patientunitstayid=stay,
        treatmentoffset=off,
        treatmentstring=string,
        activeupondischarge=active,
    )


# Times: unit stay 100 offset o -> 2014-01-01 14:00 UTC + (o + 120) min; stay 101 (same hospitalization 10)
# offset -1940 -> 17:00; stay 200 offset o -> 2015-01-02 05:50 UTC + (o + 30) min (hospital admission 05:50).
TREATMENTS = [
    treat(1, 100, 60, CVVHD),
    treat(2, 100, 60, CVVHD),  # repeated entry: one row
    treat(3, 101, -1940, CVVHD),  # other unit stay, same minute: same row
    treat(4, 100, 60, CVVH),  # both modes in one minute: two rows
    treat(
        5, 100, 120, "renal|dialysis|hemodialysis|for acute renal failure"
    ),  # intermittent: not read
    treat(
        6, 100, 180, "renal|dialysis|ultrafiltration (fluid removal only)"
    ),  # not mapped (CR-5)
    treat(7, 100, 240, "renal|dialysis|SLED"),  # not mapped (CR-5)
    treat(8, 100, 300, "renal|dialysis|C A V H D"),  # arteriovenous: not read (CR-3)
    treat(9, 100, 330, "renal|dialysis|c v v h d"),  # strings match exactly
    treat(10, 100, 360, CVVH),
    treat(11, 200, -100, CVVHD),  # before hospital admission: kept
    treat(12, 200, 10, CVVHD, active=True),
    treat(13, 999, 10, CVVHD),  # unit stay not in patient
]
EXPECTED = [
    ("10", utc(2014, 1, 1, 17, 0), CVVH, "cvvh"),
    ("10", utc(2014, 1, 1, 17, 0), CVVHD, "cvvhd"),
    ("10", utc(2014, 1, 1, 22, 0), CVVH, "cvvh"),
    ("20", utc(2015, 1, 2, 4, 40), CVVHD, "cvvhd"),
    ("20", utc(2015, 1, 2, 6, 30), CVVHD, "cvvhd"),
]
SETTINGS = [
    "blood_flow_rate",
    "pre_filter_replacement_fluid_rate",
    "post_filter_replacement_fluid_rate",
    "dialysate_flow_rate",
    "ultrafiltration_out",
]


def write_sources(
    config_path: Path, reverse: bool = False, extra: tuple[dict, ...] = ()
) -> None:
    staged = Path(load_config(config_path).staged_path)
    rows = [*TREATMENTS, *extra]
    pl.DataFrame(rows[::-1] if reverse else rows).write_parquet(
        staged / "treatment.parquet"
    )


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


def test_crrt_therapy(project):
    write_sources(project)
    errors, out, issues = build(project)
    assert errors == 0
    assert (
        out.select(
            "hospitalization_id",
            "recorded_dttm",
            "crrt_mode_name",
            "crrt_mode_category",
        ).rows()
        == EXPECTED
    )
    nulls = ["device_id", "dialysis_machine_name", *SETTINGS]
    assert out.select(nulls).null_count().row(0) == (len(EXPECTED),) * len(
        nulls
    )  # CR-4: never recorded
    assert issues.filter(pl.col("severity") == "error").height == 0
    warnings = issues.filter(pl.col("severity") == "warning")
    assert sorted(warnings["column"]) == sorted(SETTINGS)
    assert set(warnings["check"]) == {"required_all_null"}


@pytest.mark.parametrize("reverse", [False, True])
def test_one_mode_from_two_strings_is_one_row(project, tmp_path, reverse):
    cavhd = "renal|dialysis|C A V H D"
    write_sources(project, reverse=reverse, extra=(treat(14, 100, 60, cavhd),))
    with_mapping(
        project, tmp_path, lambda m: {"treatments": {**m["treatments"], cavhd: "cvvhd"}}
    )
    _, out, _ = build(project)
    at_17 = out.filter(pl.col("recorded_dttm") == utc(2014, 1, 1, 17, 0))
    assert at_17.select("crrt_mode_name", "crrt_mode_category").rows() == [
        (CVVH, "cvvh"),
        (f"{cavhd}; {CVVHD}", "cvvhd"),
    ]
    assert out.filter(pl.col("recorded_dttm") == utc(2014, 1, 1, 21, 0))[
        "crrt_mode_name"
    ].to_list() == [cavhd]


def test_results_do_not_depend_on_row_order(project):
    write_sources(project)
    _, out, _ = build(project)
    write_staged(Path(load_config(project).staged_path), list(reversed(PATIENT_ROWS)))
    write_sources(project, reverse=True)
    _, reversed_out, _ = build(project)
    assert reversed_out.equals(out)


@pytest.mark.parametrize(
    "edit",
    [
        lambda m: {**m, "extra": 1},
        lambda m: {},
        lambda m: {"treatments": {}},
        lambda m: {"treatments": [CVVH]},
        lambda m: {"treatments": {"": "cvvh"}},
        lambda m: {"treatments": {"renal|dialysis|SLED": "sled"}},
        lambda m: {"treatments": {CVVH: None}},
    ],
    ids=[
        "unknown top-level key",
        "no treatments key",
        "empty treatments",
        "treatments not a map",
        "empty treatment string",
        "mode not in CLIF 2.1",
        "null mode",
    ],
)
def test_malformed_mapping_raises(project, tmp_path, edit):
    write_sources(project)
    with_mapping(project, tmp_path, edit)
    with pytest.raises(ValueError, match=f"{TABLE}.yaml"):
        run_pipeline(load_config(project), tables=[TABLE])
