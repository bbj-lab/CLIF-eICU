"""code_status from carePlanGeneral "Care Limitation" snapshots (DECISIONS.md CS-1 ... CS-15)."""

import shutil
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pytest
import yaml

from clif_etl.config import load_config
from clif_etl.pipeline import run_pipeline
from tests.conftest import PATIENT_ROWS, REPO, write_staged

CL, OP = "Care Limitation", "Ordered Protocols"
SCHEMA = {"cplgeneralid": pl.Int64, "patientunitstayid": pl.Int64, "activeupondischarge": pl.Boolean,
          "cplitemoffset": pl.Int64, "cplgroup": pl.String, "cplitemvalue": pl.String}


def cpg(stay, off, value, active=False, group=CL):
    return dict(patientunitstayid=stay, activeupondischarge=active, cplitemoffset=off, cplgroup=group,
                cplitemvalue=value)


# Unit stay 100: offset o -> 2014-01-01 14:00 UTC + (o + 120) min; stay 101: 14:00 UTC + (o + 2120) min.
# Unit stay 200: offset o -> 2015-01-02 05:50 UTC + (o + 30) min; stay 300: 2015-01-01 12:00 UTC + o min.
CARE_PLAN_ROWS = [
    cpg(100, -10, "Full therapy"),                                       # a: before unit admission
    cpg(100, 60, "Full therapy"),                                        # b: identical re-save -> dropped
    cpg(100, 60, "End of life", group=OP),                               # b: other group -> ignored
    cpg(100, 300, "No intubation"), cpg(100, 300, "Do not resuscitate"),
    cpg(100, 300, "No intubation"),                                      # c: repeated item -> one item
    cpg(100, 600, "Comfort measures only"), cpg(100, 600, "Do not resuscitate"), cpg(100, 600, "No intubation"),  # d
    cpg(101, -5, "Do not resuscitate"), cpg(101, -5, "No intubation"),
    cpg(101, -5, "Comfort measures only"),                               # e: carried forward -> dropped
    cpg(101, 100, "Do not resuscitate"), cpg(101, 100, "Full therapy"),  # f: limitation beats Full therapy
    cpg(100, 2200, "No CPR"),                                            # g: same hospital minute as the next row;
    cpg(101, 200, "No intubation"),                                      #    the later unit stay (101) wins
    cpg(101, 300, "No cardioversion", active=True),                      # h
    cpg(200, 10, "No CPR"),                                              # i: kept although stay 300 charted No CPR
    cpg(300, 1100, "No CPR"),                                            # p:    10 minutes earlier (CS-13)
    cpg(200, 20, "No cardioversion"), cpg(200, 20, "No CPR"),            # j: same category, new name -> kept
    cpg(200, 30, "No blood products"), cpg(200, 30, "Full therapy"),     # k: blood item does not change Full
    cpg(200, 100, "Do not resuscitate"),                                 # o: same instant as a row of stay 300
    cpg(300, 0, "Full therapy"), cpg(300, 0, "No blood products"),       # l: other hospitalization -> kept
    cpg(300, 60, "Advance directives"), cpg(300, 60, None),              # m: directive only -> Other; null ignored
    cpg(300, 120, "No augmentation of care"), cpg(300, 120, "No vasopressors/inotropes"),  # n
    cpg(300, 1200, "Do not resuscitate", active=True),                   # o: identical row -> one output row
    cpg(200, 150, "Full therapy"), cpg(200, 150, "No blood products"),   # q: same set as k, but after o -> kept
    cpg(200, 200, "Full therapy"), cpg(200, 200, "No cardioversion"),    # r: partial limitation beats Full therapy
    cpg(200, 250, "No intubation"), cpg(200, 250, "No vasopressors/inotropes"),  # s: DNI + partial item -> Other
    cpg(200, 300, "Do not resuscitate"), cpg(200, 300, "Full therapy", active=True),  # t: two saves in one minute;
    cpg(200, 400, None, active=True),                                    # u: null-only snapshot -> no row
]                                                                        #    the active (later) one is kept


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


EXPECTED = [
    ("001-1", utc(2014, 1, 1, 15, 50), "Full therapy", "Full"),
    ("001-1", utc(2014, 1, 1, 21, 0), "Do not resuscitate; No intubation", "DNR/DNI"),
    ("001-1", utc(2014, 1, 2, 2, 0), "Do not resuscitate; No intubation; Comfort measures only", "AND"),
    ("001-1", utc(2014, 1, 3, 3, 0), "Full therapy; Do not resuscitate", "DNR"),
    ("001-1", utc(2014, 1, 3, 4, 40), "No intubation", "DNI_only"),
    ("001-1", utc(2014, 1, 3, 6, 20), "No cardioversion", "Other"),
    ("002-2", utc(2015, 1, 1, 12, 0), "Full therapy; No blood products", "Full"),
    ("002-2", utc(2015, 1, 1, 13, 0), "Advance directives", "Other"),
    ("002-2", utc(2015, 1, 1, 14, 0), "No vasopressors/inotropes; No augmentation of care", "Other"),
    ("002-2", utc(2015, 1, 2, 6, 20), "No CPR", "DNR"),
    ("002-2", utc(2015, 1, 2, 6, 30), "No CPR", "DNR"),
    ("002-2", utc(2015, 1, 2, 6, 40), "No CPR; No cardioversion", "DNR"),
    ("002-2", utc(2015, 1, 2, 6, 50), "Full therapy; No blood products", "Full"),
    ("002-2", utc(2015, 1, 2, 8, 0), "Do not resuscitate", "DNR"),
    ("002-2", utc(2015, 1, 2, 8, 50), "Full therapy; No blood products", "Full"),
    ("002-2", utc(2015, 1, 2, 9, 40), "Full therapy; No cardioversion", "Other"),
    ("002-2", utc(2015, 1, 2, 10, 30), "No intubation; No vasopressors/inotropes", "Other"),
    ("002-2", utc(2015, 1, 2, 11, 20), "Full therapy", "Full"),
]


def write_care_plan(config_path: Path, rows) -> None:
    staged = Path(load_config(config_path).staged_path)
    rows = [dict(cplgeneralid=i, **r) for i, r in enumerate(rows, start=1)]
    pl.DataFrame(rows, schema=SCHEMA).write_parquet(staged / "carePlanGeneral.parquet")


def build(config_path: Path) -> tuple[int, pl.DataFrame, pl.DataFrame]:
    config = load_config(config_path)
    errors = run_pipeline(config, tables=["code_status"])
    out = pl.read_parquet(config.output_path / "clif_code_status.parquet")
    issues = pl.read_csv(config.output_path / "clif_code_status_validation.csv")
    return errors, out, issues


def with_mapping(config_path: Path, tmp_path: Path, edit) -> None:
    """Point the project at a copy of mappings/ whose code_status.yaml text is edited."""
    mappings = tmp_path / "mappings"
    shutil.copytree(REPO / "mappings", mappings)
    path = mappings / "code_status.yaml"
    path.write_text(edit(path.read_text()))
    cfg = yaml.safe_load(config_path.read_text())
    cfg["mappings_path"] = str(mappings)
    config_path.write_text(yaml.safe_dump(cfg))


def test_code_status(project):
    write_care_plan(project, CARE_PLAN_ROWS)
    errors, out, issues = build(project)
    assert errors == 0
    assert issues.filter(pl.col("severity").is_in(["error", "warning"])).height == 0
    assert out.columns == ["patient_id", "start_dttm", "code_status_name", "code_status_category"]
    assert out.rows() == EXPECTED


def test_code_status_does_not_depend_on_row_order(project):
    write_care_plan(project, CARE_PLAN_ROWS)
    _, out, _ = build(project)
    write_staged(Path(load_config(project).staged_path), list(reversed(PATIENT_ROWS)))
    write_care_plan(project, list(reversed(CARE_PLAN_ROWS)))
    _, reversed_out, _ = build(project)
    assert reversed_out.equals(out)


def test_unlisted_care_limitation_value_raises(project):
    write_care_plan(project, CARE_PLAN_ROWS + [cpg(100, 900, "Partial code")])
    with pytest.raises(pl.exceptions.PolarsError):
        run_pipeline(load_config(project), tables=["code_status"])


@pytest.mark.parametrize("edit", [
    lambda t: t + "\nextra_key: 1\n",
    lambda t: t.replace("{roles: [full], category: Full}", "{roles: [full], category: Full, note: x}"),
    lambda t: t.replace("  - {roles: [full], category: Full}\n", ""),  # a role without a single-role rule
], ids=["unknown top-level key", "unknown rule key", "uncovered role"])
def test_malformed_mapping_raises(project, tmp_path, edit):
    write_care_plan(project, CARE_PLAN_ROWS)
    with_mapping(project, tmp_path, edit)
    with pytest.raises(ValueError, match="code_status.yaml"):
        run_pipeline(load_config(project), tables=["code_status"])
