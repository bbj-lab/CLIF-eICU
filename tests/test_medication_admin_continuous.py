"""medication_admin_continuous from infusionDrug charted rates (DECISIONS.md MC-1 ... MC-21)."""

import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import polars as pl
import pytest
import yaml

from clif_etl.config import load_config
from clif_etl.pipeline import run_pipeline
from clif_etl.transformers.medication_admin_continuous import (
    MedicationAdminContinuousTransformer,
)
from tests.conftest import PATIENT_ROWS, REPO, write_staged

TABLE = "medication_admin_continuous"


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


def inf(stay, off, drugname, drugrate):
    return dict(
        patientunitstayid=stay,
        infusionoffset=off,
        drugname=drugname,
        drugrate=drugrate,
        infusionrate="",
        drugamount="",
        volumeoffluid="",
        patientweight="",
    )


# Unit stay 100: offset o -> 2014-01-01 14:00 UTC + (o + 120) min; stay 101 (same hospitalization 10):
# 14:00 UTC + (o + 2120) min; stay 200: 2015-01-02 05:50 UTC + (o + 30) min.
ROWS = [
    inf(100, 60, "Norepinephrine (mcg/min)", "8"),
    inf(100, 120, "Norepinephrine (mcg/min)", "OFF"),  # stop, dose 0 (MC-8)
    inf(100, 180, "Norepinephrine (mcg/min)", " 0 "),  # stop, dose 0
    inf(
        100, 240, "Norepinephrine (mcg/min)", "8"
    ),  # dropped: the next row is higher (MC-14)
    inf(100, 240, "Levophed (mcg/min)", "10"),
    inf(100, 300, "Norepinephrine (ml/hr)", "0"),  # a stop and a running rate at one
    inf(100, 300, "Norepinephrine (mcg/min)", "5"),  #   time are both kept
    inf(100, 60, "Heparin (ml/hr)", "12"),  # dropped: a dose unit is preferred
    inf(100, 60, "Heparin (units/hr)", "1200"),
    inf(100, 60, "Propofol (mcg/kg/min)", "30"),
    inf(100, 60, "Propofol (mcg/kg/min)", "30"),  # one row
    inf(100, 120, "Propofol (mg/kg/min)", "30"),  # unit rejected (MC-7)
    inf(100, 60, "Fentanyl ()", "10"),  # empty unit (MC-17)
    inf(100, 60, "Norepinephrine", ""),  # no unit, no rate (MC-6)
    inf(100, 60, "Vancomycin (ml/hr)", "100"),  # not listed (MC-5)
    inf(100, 60, "bolus (ml/hr)", "500"),  # not listed (MC-4)
    inf(100, 400, "Insulin (units/hr)", "see note"),  # text rate
    inf(100, 420, "Insulin (units/hr)", "-2"),  # negative rate
    inf(100, 60, "Insulin (units/hr)", "2"),  # dropped: stay 101 charted 3 at the
    inf(101, -1940, "Insulin (units/hr)", "3"),  #   same hospital minute
    inf(100, 60, "Flolan (nanograms/kg/min)", "12"),  # unit re-spelled ng/kg/min (MC-6)
    inf(100, 60, "NS (ml/hr)", "75"),
    inf(200, 0, "Precedex (mcg/kg/hr)", "0.5"),
    inf(200, 60, "Precedex (mcg/kg/hr)", "0.7"),  # same unit and dose:
    inf(200, 60, "Dexmedetomidine (mcg/kg/hr)", "0.7"),  #   the first name is kept
    inf(999, 60, "Precedex (mcg/kg/hr)", "0.7"),  # unit stay not in patient
]

VERIFY, STOP = ("verify", "administered"), ("stop", "not_administered")
NE, PRESSOR = "norepinephrine", "vasoactives"
EXPECTED = [
    (
        "10",
        utc(2014, 1, 1, 17, 0),
        "Flolan (nanograms/kg/min)",
        "epoprostenol",
        "pulmonary vasodilators (IV)",
        12.0,
        "ng/kg/min",
        *VERIFY,
    ),
    (
        "10",
        utc(2014, 1, 1, 17, 0),
        "Heparin (units/hr)",
        "heparin",
        "anticoagulation",
        1200.0,
        "units/hr",
        *VERIFY,
    ),
    (
        "10",
        utc(2014, 1, 1, 17, 0),
        "Insulin (units/hr)",
        "insulin",
        "endocrine",
        3.0,
        "units/hr",
        *VERIFY,
    ),
    (
        "10",
        utc(2014, 1, 1, 17, 0),
        "Norepinephrine (mcg/min)",
        NE,
        PRESSOR,
        8.0,
        "mcg/min",
        *VERIFY,
    ),
    (
        "10",
        utc(2014, 1, 1, 17, 0),
        "Propofol (mcg/kg/min)",
        "propofol",
        "sedation",
        30.0,
        "mcg/kg/min",
        *VERIFY,
    ),
    (
        "10",
        utc(2014, 1, 1, 17, 0),
        "NS (ml/hr)",
        "sodium_chloride",
        "fluids_electrolytes",
        75.0,
        "ml/hr",
        *VERIFY,
    ),
    (
        "10",
        utc(2014, 1, 1, 18, 0),
        "Norepinephrine (mcg/min)",
        NE,
        PRESSOR,
        0.0,
        "mcg/min",
        *STOP,
    ),
    (
        "10",
        utc(2014, 1, 1, 19, 0),
        "Norepinephrine (mcg/min)",
        NE,
        PRESSOR,
        0.0,
        "mcg/min",
        *STOP,
    ),
    (
        "10",
        utc(2014, 1, 1, 20, 0),
        "Levophed (mcg/min)",
        NE,
        PRESSOR,
        10.0,
        "mcg/min",
        *VERIFY,
    ),
    (
        "10",
        utc(2014, 1, 1, 21, 0),
        "Norepinephrine (ml/hr)",
        NE,
        PRESSOR,
        0.0,
        "ml/hr",
        *STOP,
    ),
    (
        "10",
        utc(2014, 1, 1, 21, 0),
        "Norepinephrine (mcg/min)",
        NE,
        PRESSOR,
        5.0,
        "mcg/min",
        *VERIFY,
    ),
    (
        "20",
        utc(2015, 1, 2, 6, 20),
        "Precedex (mcg/kg/hr)",
        "dexmedetomidine",
        "sedation",
        0.5,
        "mcg/kg/hr",
        *VERIFY,
    ),
    (
        "20",
        utc(2015, 1, 2, 7, 20),
        "Dexmedetomidine (mcg/kg/hr)",
        "dexmedetomidine",
        "sedation",
        0.7,
        "mcg/kg/hr",
        *VERIFY,
    ),
]
COLUMNS = [
    "hospitalization_id",
    "admin_dttm",
    "med_name",
    "med_category",
    "med_group",
    "med_dose",
    "med_dose_unit",
    "mar_action_category",
    "mar_action_group",
]
KEY = ["hospitalization_id", "admin_dttm", "med_category", "mar_action_category"]


def write_infusions(config_path: Path, rows) -> None:
    staged = Path(load_config(config_path).staged_path)
    rows = [dict(infusiondrugid=i, **r) for i, r in enumerate(rows, start=1)]
    pl.DataFrame(rows).write_parquet(staged / "infusionDrug.parquet")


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


def test_medication_admin_continuous(project):
    write_infusions(project, ROWS)
    errors, out, issues = build(project)
    assert errors == 0
    assert issues.filter(pl.col("severity").is_in(["error", "warning"])).height == 0
    assert out.select(COLUMNS).rows() == EXPECTED
    assert set(out["med_route_category"]) == {"iv"}  # MC-10
    assert (
        out.select("med_order_id", "med_route_name", "mar_action_name")
        .null_count()
        .row(0)
        == (len(EXPECTED),) * 3
    )
    assert out.select(KEY).is_unique().all()  # clifpy's composite key (MC-14)


def test_results_do_not_depend_on_row_order(project):
    write_infusions(project, ROWS)
    _, out, _ = build(project)
    write_staged(Path(load_config(project).staged_path), list(reversed(PATIENT_ROWS)))
    write_infusions(project, ROWS[::-1])
    _, reversed_out, _ = build(project)
    assert reversed_out.equals(out)


def test_off_texts(project):
    rates = [
        "OFF\\.br\\",
        " Off ",
        "off per protocol",
        "0ff",
        "UD",
    ]  # UD is not a rate: excluded
    write_infusions(
        project,
        [
            inf(200, 10 * i, "Precedex (mcg/kg/hr)", r)
            for i, r in enumerate(rates, start=1)
        ],
    )
    _, out, _ = build(project)
    assert out.select("admin_dttm", "med_dose", "mar_action_category").rows() == [
        (utc(2015, 1, 2, 6, 30) + timedelta(minutes=10 * i), 0.0, "stop")
        for i in range(4)
    ]


# MC-2, MC-3: infusionDrug drugnames and the categories the reviewed name lists gave them, which the
# patterns must keep (None: excluded). They cover look-alike drugs, the exclusions and the base fluids.
CLASSIFIED = [
    ("Levophed (mcg/min)", "norepinephrine"),
    ("Norepinephrine (mcg/min)", "norepinephrine"),
    ("Epinephrine (mcg/min)", "epinephrine"),
    ("Neo-Synephrine (mcg/min)", "phenylephrine"),
    ("Vasopressin (units/min)", "vasopressin"),
    ("Desmopressin (ml/hr)", None),
    ("Hydromorphone (mg/hr)", "hydromorphone"),
    ("Morphine (mg/hr)", "morphine"),
    ("MSO4 (mg/hr)", "morphine"),
    ("Nitroglycerin (mcg/min)", "nitroglycerin"),
    ("Nitroprusside (mcg/kg/min)", "nitroprusside"),
    ("Levothyroxine (mcg/hr)", "levothyroxine"),
    ("Oxytocin (units/hr)", "oxytocin"),  # CLIF 2.1 keeps both (MC-2)
    ("Pitocin (ml/hr)", "pitocin"),
    ("Precedex (mcg/kg/hr)", "dexmedetomidine"),
    ("Bicarb drip (ml/hr)", "sodium_bicarbonate"),
    ("Vancomycin (ml/hr)", None),  # no CLIF category (MC-5)
    ("Dilaudid PCA (mg/hr)", "hydromorphone"),  # IV PCA (MC-21)
    ("fent epi (ml/hr)", None),  # epidural, not epinephrine (MC-18)
    ("Fentanyl epidural (ml/hr)", None),
    ("Fent/Bupiv Epidural (ml/hr)", None),
    ("bolus (ml/hr)", None),  # MC-4
    ("ALBUMIN/BUMEX (ml/hr)", None),  # combination product (MC-4)
    ("NSS w/ precedex/fent (ml/hr)", None),  # carrier lines (MC-4)
    ("NSS carrier heparin (ml/hr)", None),
    ("NSS carrier (ml/hr)", "sodium_chloride"),
    ("NS w/ 20 mEq KCL (ml/hr)", "sodium_chloride"),  # additives ignored (MC-3)
    ("NS KVO (ml/hr)", "sodium_chloride"),  # MC-21
    ("KVO (ml/hr)", None),  # no fluid named (MC-5)
    ("NS + ABX (ml/hr)", None),  # another product in the fluid (MC-5)
    ("3% Saline (ml/hr)", "sodium_chloride"),
    ("LR (ml/hr)", "lactated_ringers_solution"),
    ("Normosol (ml/hr)", "plasma_lyte"),
    ("IVF (ml/hr)", None),
    ("NS for Blood Administration (ml/hr)", "sodium_chloride"),
    ("TPN w/insulin (ml/hr)", "tpn"),
    ("D5W (ml/hr)", "dextrose_5_water"),
    ("D10W (ml/hr)", "dextrose_10_water"),
    ("D50 (ml/hr)", "dextrose_other"),
    # dextrose with saline or LR is dextrose_other, with bicarbonate sodium_bicarbonate (MC-3)
    ("D5 1/2 (ml/hr)", "dextrose_other"),
    ("D5N (ml/hr)", "dextrose_other"),
    ("D5LR20K (ml/hr)", "dextrose_other"),
    ("D10/0.45 (ml/hr)", "dextrose_other"),
    ("D5 w/ 150mEq (ml/hr)", "sodium_bicarbonate"),
    ("D5W+150meqSodiumBicarm (ml/hr)", "sodium_bicarbonate"),
    ("D5 Barcrbonate (150 meq) (ml/hr)", "sodium_bicarbonate"),
]


@pytest.fixture(scope="module")
def rules():
    """The transformer of the repository's mapping, for its drugname rules; it reads no data."""
    return MedicationAdminContinuousTransformer(load_config(REPO / "config.yaml"))


@pytest.mark.parametrize("drugname, category", CLASSIFIED)
def test_drugname_category(rules, drugname, category):
    assert rules.classify(drugname).category == category


def _pattern_in_two(m):
    """Give epinephrine a norepinephrine pattern too, so "Levophed (mcg/min)" matches both."""
    m["medications"]["epinephrine"]["patterns"].append("levophe")
    return m


def _edit(m, cat, **spec):
    return {
        **m,
        "medications": {**m["medications"], cat: {**m["medications"][cat], **spec}},
    }


@pytest.mark.parametrize(
    "edit",
    [
        lambda m: {**m, "extra": 1},
        lambda m: _edit(m, "heparin", route="iv"),
        _pattern_in_two,
        lambda m: _edit(m, "heparin", units=["units/day"]),
        lambda m: _edit(m, "heparin", group="cardiac"),
        lambda m: {
            **m,
            "medications": {
                **m["medications"],
                "alteplase": {
                    "group": "others",
                    "units": ["ml/hr"],
                    "patterns": ["alteplase"],
                },
            },
        },
        lambda m: _edit(m, "heparin", patterns=["hepar("]),
        lambda m: _edit(m, "heparin", patterns=["Heparin"]),
        lambda m: _edit(m, "heparin", patterns=[]),
        lambda m: _edit(m, "sodium_chloride", patterns=["saline"]),
        lambda m: {**m, "exceptions": {**m["exceptions"], "alteplase": "alteplase"}},
        lambda m: {**m, "exceptions": {**m["exceptions"], "Fent Epi": None}},
        lambda m: {**m, "exclude": {**m["exclude"], "bolus": "bolus"}},
        lambda m: {**m, "fluids": {**m["fluids"], "dextrose_strength": ["d5"]}},
        lambda m: {**m, "fluids": {**m["fluids"], "extra": []}},
    ],
    ids=[
        "unknown top-level key",
        "unknown per-category key",
        "name matching two categories",
        "unit not in dose_units",
        "group differs from the schema",
        "category not in CLIF 2.1",
        "pattern not a regular expression",
        "pattern in upper case",
        "category without patterns",
        "base fluid with patterns",
        "exception to a category not listed",
        "exception not in lower case",
        "exclusions not a list",
        "dextrose strength not captured",
        "unknown fluids key",
    ],
)
def test_malformed_mapping_raises(project, tmp_path, edit):
    write_infusions(project, ROWS)
    with_mapping(project, tmp_path, edit)
    with pytest.raises(ValueError, match=f"{TABLE}.yaml"):
        run_pipeline(load_config(project), tables=[TABLE])
