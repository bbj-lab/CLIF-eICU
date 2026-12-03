"""microbiology_susceptibility from eICU's microLab antibiotic rows (DECISIONS.md MS-1 ... MS-6)."""

import shutil
from pathlib import Path

import polars as pl
import pytest
import yaml

from clif_etl.config import load_config
from clif_etl.pipeline import run_pipeline
from tests.conftest import PATIENT_ROWS, REPO, write_staged
from tests.test_microbiology_culture import (
    MICROLAB,
    micro,
    with_mapping as culture_mapping,
)

TABLE = "microbiology_susceptibility"
TABLES = ["microbiology_culture", TABLE]

ROWS = [
    *MICROLAB,
    micro(
        20,
        100,
        60,
        "Blood, Central Line",
        "Staphylococcus aureus",
        "vancomycin",
        "Resistant",
    ),  # vs Sensitive
    micro(
        21,
        100,
        60,
        "Blood, Venipuncture",
        "Staphylococcus aureus",
        "imipenem/cilastatin",
        "",
    ),  # no result
    micro(
        22,
        100,
        60,
        "Blood, Venipuncture",
        "Staphylococcus aureus",
        "oxacillin",
        "Intermediate",
    ),
    micro(
        23, 200, 20, "Bronchial Lavage", "Candida glabrata", "meropenam", "Sensitive"
    ),
    micro(
        24,
        999,
        10,
        "Blood, Venipuncture",
        "Escherichia coli",
        "ampicillin",
        "Sensitive",
    ),  # stay not in patient
]
# (organism_id, antimicrobial_name, antimicrobial_category, susceptibility_name, susceptibility_category)
EXPECTED = [
    ("1", "imipenem/cilastatin", "imipenem", None, "NA"),
    ("1", "oxacillin", "oxacillin", "Intermediate; Resistant", "non_susceptible"),
    (
        "1",
        "vancomycin",
        "vancomycin",
        "Resistant",
        "non_susceptible",
    ),  # most resistant result (MS-4)
    ("14", "penicillin G", "penicillin", "Intermediate", "non_susceptible"),
    (
        "16",
        "ampicillin",
        "ampicillin",
        "Resistant",
        "non_susceptible",
    ),  # antibiotic "Other" not read
    ("19", "meropenam", "meropenem", "Sensitive", "susceptible"),
]
COLUMNS = [
    "organism_id",
    "antimicrobial_name",
    "antimicrobial_category",
    "susceptibility_name",
    "susceptibility_category",
]


def write_sources(config_path: Path, rows=ROWS, reverse: bool = False) -> None:
    staged = Path(load_config(config_path).staged_path)
    pl.DataFrame(rows[::-1] if reverse else rows).write_parquet(
        staged / "microLab.parquet"
    )


def build(config_path: Path) -> tuple[int, pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    config = load_config(config_path)
    errors = run_pipeline(config, tables=TABLES)
    out = pl.read_parquet(config.output_path / f"clif_{TABLE}.parquet")
    cultures = pl.read_parquet(config.output_path / "clif_microbiology_culture.parquet")
    issues = pl.read_csv(config.output_path / f"clif_{TABLE}_validation.csv")
    return errors, out, cultures, issues


def with_mapping(config_path: Path, tmp_path: Path, edit) -> None:
    """Point the project at a copy of mappings/ in which microbiology_susceptibility.yaml is edited."""
    mappings = tmp_path / "mappings"
    shutil.copytree(REPO / "mappings", mappings)
    path = mappings / f"{TABLE}.yaml"
    path.write_text(yaml.safe_dump(edit(yaml.safe_load(path.read_text()))))
    cfg = yaml.safe_load(config_path.read_text())
    cfg["mappings_path"] = str(mappings)
    config_path.write_text(yaml.safe_dump(cfg))


def test_microbiology_susceptibility(project):
    write_sources(project)
    errors, out, cultures, issues = build(project)
    assert errors == 0
    assert out.select(COLUMNS).rows() == EXPECTED
    assert out["sensitivity_name"].null_count() == len(EXPECTED)  # MS-5: no MIC values
    assert (
        out.select("organism_id", "antimicrobial_category").is_unique().all()
    )  # clifpy's composite key
    assert (
        out.join(cultures, on="organism_id", how="anti").height == 0
    )  # MS-1: every organism is a culture row
    assert issues.filter(pl.col("severity").is_in(["error", "warning"])).height == 0


def test_results_do_not_depend_on_row_order(project):
    write_sources(project)
    _, out, cultures, _ = build(project)
    write_staged(Path(load_config(project).staged_path), list(reversed(PATIENT_ROWS)))
    write_sources(project, reverse=True)
    _, reversed_out, reversed_cultures, _ = build(project)
    assert reversed_out.equals(out) and reversed_cultures.equals(cultures)


def test_culture_mapping_is_shared(project, tmp_path):
    """Excluding an organism-site pair in microbiology_culture.yaml removes its susceptibilities too (MS-1)."""
    write_sources(project)

    def drop_abscess(m):
        m["not_cultures"]["Proteus mirabilis (indole +)"] = ["Abscess"]
        return m

    culture_mapping(project, tmp_path, drop_abscess)
    _, out, _, _ = build(project)
    assert "16" not in out["organism_id"].to_list()


@pytest.mark.parametrize(
    "row",
    [
        micro(
            25,
            100,
            60,
            "Blood, Venipuncture",
            "Staphylococcus aureus",
            "dalbavancin",
            "Sensitive",
        ),
        micro(
            25,
            100,
            60,
            "Blood, Venipuncture",
            "Staphylococcus aureus",
            "linezolid",
            "Susceptible-dose dependent",
        ),
    ],
    ids=["antibiotic", "sensitivity level"],
)
def test_unlisted_value_raises(project, row):
    write_sources(project, rows=[*ROWS, row])
    with pytest.raises(pl.exceptions.InvalidOperationError):
        run_pipeline(load_config(project), tables=TABLES)


def _set(key, value):
    def edit(m):
        m[key] = value
        return m

    return edit


@pytest.mark.parametrize(
    "edit",
    [
        _set("extra", 1),
        _set("antimicrobials", {"vancomycin": "vanco"}),
        _set("antimicrobials", {}),
        _set("not_read", ["vancomycin"]),
        _set("not_read", "Other"),
        _set("susceptibility", {"Sensitive": "susceptible"}),
        _set("susceptibility", {"Sensitive": "sensitive", "missing": "NA"}),
        _set("precedence", ["non_susceptible", "susceptible", "NA"]),
    ],
    ids=[
        "unknown top-level key",
        "antimicrobial not in CLIF 2.1",
        "empty antimicrobials",
        "mapped and not read",
        "not_read not a list",
        "no missing result",
        "susceptibility not in CLIF 2.1",
        "precedence incomplete",
    ],
)
def test_malformed_mapping_raises(project, tmp_path, edit):
    write_sources(project)
    with_mapping(project, tmp_path, edit)
    with pytest.raises(ValueError, match=f"{TABLE}.yaml"):
        run_pipeline(load_config(project), tables=TABLES)
