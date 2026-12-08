"""microbiology_culture from eICU's microLab (DECISIONS.md MB-1 ... MB-10)."""

import shutil
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pytest
import yaml

from clif_etl.config import load_config
from clif_etl.pipeline import run_pipeline
from tests.conftest import PATIENT_ROWS, REPO, write_staged

TABLE = "microbiology_culture"


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


def micro(i, stay, off, site, organism, antibiotic="", level=""):
    return dict(
        microlabid=i,
        patientunitstayid=stay,
        culturetakenoffset=off,
        culturesite=site,
        organism=organism,
        antibiotic=antibiotic,
        sensitivitylevel=level,
    )


TRACHEAL = "Sputum, Tracheal Specimen"
# Times: unit stay 100 offset o -> 2014-01-01 14:00 UTC + (o + 120) min; stay 101 (same hospitalization 10)
# offset -1940 -> 17:00; stay 200 offset o -> 2015-01-02 05:50 UTC + (o + 30) min (hospital admission 05:50).
MICROLAB = [
    micro(
        1,
        100,
        60,
        "Blood, Venipuncture",
        "Staphylococcus aureus",
        "oxacillin",
        "Resistant",
    ),
    micro(
        2,
        100,
        60,
        "Blood, Venipuncture",
        "Staphylococcus aureus",
        "vancomycin",
        "Sensitive",
    ),
    micro(
        3, 100, 60, "Blood, Central Line", "Staphylococcus aureus"
    ),  # same fluid category: same row
    micro(4, 100, 60, "Urine, Catheter Specimen", "no growth"),  # other fluid: own row
    micro(5, 100, 60, "Blood, Venipuncture", "no growth"),  # other organism: own row
    micro(
        6, 101, -1940, "Blood, Venipuncture", "no growth"
    ),  # other unit stay, same minute
    micro(7, 100, 120, TRACHEAL, "gram positive cocci - in clusters"),
    micro(8, 100, 120, TRACHEAL, "gram positive cocci"),  # same category: same row
    micro(9, 100, 120, TRACHEAL, "mixed flora"),
    micro(10, 100, 120, TRACHEAL, "Other"),  # no category (MB-7)
    micro(11, 100, 120, TRACHEAL, "gram negative cocci"),  # bacteria_other, other group
    micro(
        12, 100, 180, "Urine, Voided Specimen", "Legionella"
    ),  # urinary antigen: not read
    micro(
        13, 100, 180, "Urine, Voided Specimen", "Streptococcus pneumoniae"
    ),  # urinary antigen: not read
    micro(
        14,
        100,
        180,
        "Sputum, Expectorated",
        "Streptococcus pneumoniae",
        "penicillin G",
        "Intermediate",
    ),
    micro(15, 200, 10, "Stool", "Clostridium difficile"),
    micro(
        16,
        200,
        -100,
        "Abscess",
        "Proteus mirabilis (indole +)",
        "ampicillin",
        "Resistant",
    ),  # before admission
    micro(
        17, 200, -100, "Abscess", "Proteus mirabilis (indole +)", "Other", "Sensitive"
    ),
    micro(
        18, 999, 10, "Blood, Venipuncture", "Escherichia coli"
    ),  # unit stay not in patient
    micro(19, 200, 20, "Bronchial Lavage", "Candida glabrata"),
    micro(
        26, 100, 180, "Wound, Decubitus", "mixed flora"
    ),  # not respiratory flora (MB-7)
]
# (hospitalization, collect_dttm, fluid_name, fluid_category, organism_category, organism_group, organism_id)
EXPECTED = [
    (
        "10",
        utc(2014, 1, 1, 17, 0),
        "Blood, Venipuncture",
        "blood_buffy",
        "no_growth",
        "no_growth",
        "5",
    ),
    (
        "10",
        utc(2014, 1, 1, 17, 0),
        "Blood, Central Line; Blood, Venipuncture",
        "blood_buffy",
        "staphylococcus_aureus",
        "staphylococcus_coag_pos",
        "1",
    ),
    (
        "10",
        utc(2014, 1, 1, 17, 0),
        "Urine, Catheter Specimen",
        "genito_urinary_tract",
        "no_growth",
        "no_growth",
        "4",
    ),
    (
        "10",
        utc(2014, 1, 1, 18, 0),
        TRACHEAL,
        "respiratory_tract",
        "bacteria_other",
        "bacteria_other",
        "11",
    ),
    (
        "10",
        utc(2014, 1, 1, 18, 0),
        TRACHEAL,
        "respiratory_tract",
        "bacteria_other",
        "pharyngeal_respiratory_flora",
        "9",
    ),
    (
        "10",
        utc(2014, 1, 1, 18, 0),
        TRACHEAL,
        "respiratory_tract",
        "gram_positive_cocci",
        "gram_positive_cocci",
        "7",
    ),
    (
        "10",
        utc(2014, 1, 1, 18, 0),
        TRACHEAL,
        "respiratory_tract",
        None,
        "other_organism",
        "10",
    ),
    (
        "10",
        utc(2014, 1, 1, 19, 0),
        "Sputum, Expectorated",
        "respiratory_tract",
        "streptococcus_pneumoniae",
        "streptococcus",
        "14",
    ),
    (
        "10",
        utc(2014, 1, 1, 19, 0),
        "Wound, Decubitus",
        "woundsite",
        "bacteria_other",
        "bacteria_other",
        "26",
    ),
    (
        "20",
        utc(2015, 1, 2, 4, 40),
        "Abscess",
        "skin_rash_pustules_abscesses",
        "proteus_mirabilis",
        "bacteria_other",
        "16",
    ),
    (
        "20",
        utc(2015, 1, 2, 6, 30),
        "Stool",
        "feces_stool",
        "clostridioides_difficile",
        "clostridium_difficile",
        "15",
    ),
    (
        "20",
        utc(2015, 1, 2, 6, 40),
        "Bronchial Lavage",
        "respiratory_tract_lower",
        "candida_glabrata",
        "torulopsis_galbrata",
        "19",
    ),
]
COLUMNS = [
    "hospitalization_id",
    "collect_dttm",
    "fluid_name",
    "fluid_category",
    "organism_category",
    "organism_group",
    "organism_id",
]


def write_sources(config_path: Path, rows=MICROLAB, reverse: bool = False) -> None:
    staged = Path(load_config(config_path).staged_path)
    pl.DataFrame(rows[::-1] if reverse else rows).write_parquet(
        staged / "microLab.parquet"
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


def test_microbiology_culture(project):
    write_sources(project)
    errors, out, issues = build(project)
    assert errors == 0
    assert out.select(COLUMNS).rows() == EXPECTED
    assert out["patient_id"].to_list() == ["001-1"] * 9 + ["002-2"] * 3
    assert set(out["method_category"]) == {"culture"} and out[
        "method_name"
    ].null_count() == len(EXPECTED)
    assert (
        out.select("order_dttm", "result_dttm").null_count().row(0)
        == (len(EXPECTED),) * 2
    )  # MB-4
    assert issues.filter(pl.col("severity") == "error").height == 0
    warnings = (
        issues.filter(pl.col("severity") == "warning")
        .select("check", "column")
        .sort("column")
        .rows()
    )
    assert warnings == [
        # clifpy's key omits the fluid: blood and urine without growth at 17:00 share it (MB-10)
        (
            "duplicate_key",
            "hospitalization_id,collect_dttm,organism_category,result_dttm",
        ),
        ("required_all_null", "order_dttm"),
        ("required_nulls", "organism_category"),
        ("required_all_null", "result_dttm"),
    ]


def test_results_do_not_depend_on_row_order(project):
    write_sources(project)
    _, out, _ = build(project)
    write_staged(Path(load_config(project).staged_path), list(reversed(PATIENT_ROWS)))
    write_sources(project, reverse=True)
    _, reversed_out, _ = build(project)
    assert reversed_out.equals(out)


@pytest.mark.parametrize(
    "row",
    [
        micro(20, 100, 60, "Throat", "no growth"),
        micro(20, 100, 60, "Stool", "Salmonella"),
    ],
    ids=["site", "organism"],
)
def test_unlisted_value_raises(project, row):
    write_sources(project, rows=[*MICROLAB, row])
    with pytest.raises(pl.exceptions.InvalidOperationError):
        run_pipeline(load_config(project), tables=[TABLE])


def _set(key, value):
    def edit(m):
        m[key] = value
        return m

    return edit


def _organism(name, pair):
    def edit(m):
        m["organisms"][name] = pair
        return m

    return edit


@pytest.mark.parametrize(
    "edit",
    [
        _set("extra", 1),
        _set("method_category", "pcr"),
        _set("fluids", {"Stool": "stool"}),
        _set("fluids", {}),
        _organism("yeast", ["yeast_sp", "yeast"]),
        _organism("yeast", ["yeast", "yeasts"]),
        _organism("yeast", ["yeast", None]),
        _organism("yeast", "yeast"),
        _set("not_cultures", {"Salmonella": ["Stool"]}),
        _set("not_cultures", {"Legionella": ["Urine"]}),
        _set("not_cultures", {"Legionella": []}),
        _set("groups_by_fluid", {"Salmonella": {"feces_stool": "salmonella"}}),
        _set(
            "groups_by_fluid",
            {"mixed flora": {"sputum": "pharyngeal_respiratory_flora"}},
        ),
        _set("groups_by_fluid", {"mixed flora": {"respiratory_tract": "flora"}}),
        _set("groups_by_fluid", {"mixed flora": {}}),
    ],
    ids=[
        "unknown top-level key",
        "method not a culture method",
        "fluid not in CLIF 2.1",
        "empty fluids",
        "organism category not in CLIF 2.1",
        "organism group not in CLIF 2.1",
        "organism without group",
        "organism not a pair",
        "not_cultures organism not listed",
        "not_cultures site not listed",
        "not_cultures without sites",
        "groups_by_fluid organism not listed",
        "groups_by_fluid fluid not in CLIF 2.1",
        "groups_by_fluid group not in CLIF 2.1",
        "groups_by_fluid without fluids",
    ],
)
def test_malformed_mapping_raises(project, tmp_path, edit):
    write_sources(project)
    with_mapping(project, tmp_path, edit)
    with pytest.raises(ValueError, match=f"{TABLE}.yaml"):
        run_pipeline(load_config(project), tables=[TABLE])
