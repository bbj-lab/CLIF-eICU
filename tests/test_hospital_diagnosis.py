"""hospital_diagnosis from the ICD codes of eICU's documented diagnoses (DECISIONS.md DX-1 ... DX-9)."""

import shutil
from pathlib import Path

import polars as pl
import pytest
import yaml

from clif_etl.config import load_config
from clif_etl.pipeline import run_pipeline
from tests.conftest import PATIENT_ROWS, REPO, write_staged

TABLE = "hospital_diagnosis"


def dx(i, stay, codes, priority, offset=60, string="system|group|diagnosis"):
    return dict(
        diagnosisid=i,
        patientunitstayid=stay,
        activeupondischarge=False,
        diagnosisoffset=offset,
        diagnosisstring=string,
        icd9code=codes,
        diagnosispriority=priority,
    )


DIAGNOSES = [
    dx(1, 100, "518.81, J96.00", "Primary"),
    dx(2, 100, "276.1, E87.0, E87.1", "Major"),  # one ICD-9 code, two ICD-10 codes
    dx(3, 100, "486, 486, J18.9", "Other"),  # repeated code: one row
    dx(4, 100, "", "Other"),  # no code: not read
    dx(5, 100, None, "Major"),  # no code: not read
    dx(6, 100, "31.1", "Other"),  # a procedure code: not read
    dx(7, 100, "V08, Z21", "Other"),  # V-code: ICD-9
    dx(
        8, 101, "518.81, J96.00", "Major"
    ),  # same hospitalization: still primary from entry 1
    dx(9, 101, "E980.2, 965.00, T40.60", "Primary"),  # external-cause E-code: ICD-9
    dx(10, 200, "J45", "Other"),
    dx(11, 200, " 038.9 ", "Major"),  # spaces are trimmed
    dx(12, 999, "250.00", "Primary"),  # unit stay not in patient
    dx(
        13,
        200,
        "276.1, E87.0",
        "Primary",  # DX-9: E87.0 (hypernatremia) -> E87.1
        string="renal|electrolyte imbalance|hyponatremia|due to diuretics",
    ),
]
SCHEMA = {
    "diagnosisid": pl.Int64,
    "patientunitstayid": pl.Int64,
    "activeupondischarge": pl.Boolean,
    "diagnosisoffset": pl.Int64,
    "diagnosisstring": pl.String,
    "icd9code": pl.String,
    "diagnosispriority": pl.String,
}
EXPECTED = [
    ("10", "276.1", "ICD9CM", 0),
    ("10", "486", "ICD9CM", 0),
    ("10", "518.81", "ICD9CM", 1),
    ("10", "965.00", "ICD9CM", 1),
    ("10", "E87.0", "ICD10CM", 0),
    ("10", "E87.1", "ICD10CM", 0),
    ("10", "E980.2", "ICD9CM", 1),
    ("10", "J18.9", "ICD10CM", 0),
    ("10", "J96.00", "ICD10CM", 1),
    ("10", "T40.60", "ICD10CM", 1),
    ("10", "V08", "ICD9CM", 0),
    ("10", "Z21", "ICD10CM", 0),
    ("20", "038.9", "ICD9CM", 0),
    ("20", "276.1", "ICD9CM", 1),
    ("20", "E87.1", "ICD10CM", 1),
    ("20", "J45", "ICD10CM", 0),
]


def write_sources(config_path: Path, reverse: bool = False) -> None:
    staged = Path(load_config(config_path).staged_path)
    pl.DataFrame(
        DIAGNOSES[::-1] if reverse else DIAGNOSES, schema=SCHEMA, orient="row"
    ).write_parquet(staged / "diagnosis.parquet")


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


def test_hospital_diagnosis(project):
    write_sources(project)
    errors, out, issues = build(project)
    assert errors == 0
    assert issues.filter(pl.col("severity") == "error").height == 0
    assert (
        out.select(
            "hospitalization_id",
            "diagnosis_code",
            "diagnosis_code_format",
            "diagnosis_primary",
        ).rows()
        == EXPECTED
    )
    assert out["poa_present"].null_count() == len(EXPECTED)  # DX-6
    assert issues.filter(pl.col("column") == "poa_present").height == 1


def test_results_do_not_depend_on_row_order(project):
    write_sources(project)
    _, out, _ = build(project)
    write_staged(Path(load_config(project).staged_path), list(reversed(PATIENT_ROWS)))
    write_sources(project, reverse=True)
    _, reversed_out, _ = build(project)
    assert reversed_out.equals(out)


def test_unlisted_priority_raises(project, tmp_path):
    write_sources(project)

    def drop_other(m):
        del m["primary"]["Other"]
        return m

    with_mapping(project, tmp_path, drop_other)
    with pytest.raises(pl.exceptions.InvalidOperationError):
        run_pipeline(load_config(project), tables=[TABLE])


def _set(path: str, value):
    def edit(m):
        node, *keys = m, *path.split(".")
        for k in keys[:-1]:
            node = node[int(k)] if isinstance(node, list) else node[k]
        node[int(keys[-1]) if isinstance(node, list) else keys[-1]] = value
        return m

    return edit


@pytest.mark.parametrize(
    "edit",
    [
        _set("extra", 1),
        _set("code_formats.0.format", "ICD10PCS"),
        _set("code_formats.0.pattern", r"\d{3}"),
        _set("code_formats.0.pattern", "^[$"),
        _set("code_formats.1.pattern", r"^\d{3}(\.\d{1,2})?$"),
        _set("code_formats.0.group", 1),
        _set("primary.Major", 2),
        _set("primary", {}),
        _set("code_corrections", ["E87.0"]),
        _set("code_corrections", {"renal|x": {"E87.0": "276.1"}}),
        _set("code_corrections", {"renal|x": {"E87.0": "E87.0"}}),
        _set("code_corrections", {"renal|x": {}}),
    ],
    ids=[
        "unknown top-level key",
        "format not in CLIF 2.1",
        "pattern not anchored",
        "pattern does not compile",
        "pattern listed twice",
        "unknown key in a format rule",
        "primary flag not 0 or 1",
        "empty primary map",
        "corrections not a map",
        "correction changes the format",
        "correction changes nothing",
        "correction without codes",
    ],
)
def test_malformed_mapping_raises(project, tmp_path, edit):
    write_sources(project)
    with_mapping(project, tmp_path, edit)
    with pytest.raises(ValueError, match=f"{TABLE}.yaml"):
        run_pipeline(load_config(project), tables=[TABLE])
