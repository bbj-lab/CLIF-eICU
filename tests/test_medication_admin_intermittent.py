"""medication_admin_intermittent from eICU medication orders (DECISIONS.md MI-1 ... MI-17)."""

import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import polars as pl
import pytest
import yaml

from clif_etl.config import load_config
from clif_etl.pipeline import run_pipeline
from clif_etl.transformers.medication_admin_intermittent import (
    MedicationAdminIntermittentTransformer,
)
from tests.conftest import PATIENT_ROWS, REPO, write_staged

TABLE = "medication_admin_intermittent"
SCHEMA = {
    "medicationid": pl.Int64,
    "patientunitstayid": pl.Int64,
    "drugorderoffset": pl.Int64,
    "drugstartoffset": pl.Int64,
    "drugivadmixture": pl.String,
    "drugordercancelled": pl.String,
    "drugname": pl.String,
    "drughiclseqno": pl.Int64,
    "dosage": pl.String,
    "routeadmin": pl.String,
    "frequency": pl.String,
    "loadingdose": pl.String,
    "prn": pl.String,
    "drugstopoffset": pl.Int64,
    "gtc": pl.Int64,
}


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


def med(
    i,
    stay,
    start,
    name=None,
    hicl=None,
    dosage="",
    route="IV",
    freq="Q6H",
    prn="No",
    cancelled="No",
    ordered=None,
):
    return dict(
        medicationid=i,
        patientunitstayid=stay,
        drugorderoffset=start if ordered is None else ordered,
        drugstartoffset=start,
        drugivadmixture="No",
        drugordercancelled=cancelled,
        drugname=name,
        drughiclseqno=hicl,
        dosage=dosage,
        routeadmin=route,
        frequency=freq,
        loadingdose="",
        prn=prn,
        drugstopoffset=start + 60,
        gtc=0,
    )


APAP_OXY = "acetaminophen-oxyCODONE 325 mg-5 mg oral tablet"  # 325 mg + 5 mg per tablet (MI-11)
MDZ, LZP, VAN = "MIDAZOLAM", "Ativan", "VANCOMYCIN"
# Unit stay 100 (hospitalization 10, hospital 1, discharged at offset 3000): offset o -> 2014-01-01
# 14:00 UTC + (o + 120) min; stay 101 (same hospitalization): 14:00 UTC + (o + 2120) min; stay 200
# (hospitalization 20): 2015-01-02 05:50 UTC + (o + 30) min.
ROWS = [
    med(
        1, 100, 60, VAN, hicl=4842, dosage="1,000 MG", route="IVPB"
    ),  # name decides over the code (MI-4)
    med(
        2, 100, 60, "VANCOMYCIN CONSULT TO PHARMACY", dosage="1 g"
    ),  # excluded name (MI-4)
    med(
        3, 100, 60, "PANTOPRAZOLE", hicl=4842, dosage="40 mg"
    ),  # unlisted name; code not used
    med(4, 100, 60, LZP, dosage="1 mg", cancelled="Yes"),  # cancelled (MI-1)
    med(5, 100, 60, hicl=1615, dosage="5 mg", route="PO"),  # nameless, by code (MI-5)
    med(6, 100, 60, hicl=4053, dosage="2 g"),  # code from admissionDrug (MI-12)
    med(7, 100, 60, hicl=4049, dosage="500000 units"),  # vetoed local code (MI-12)
    med(8, 100, 60, dosage="1 g"),  # no name, no code
    med(
        9, 100, 120, APAP_OXY, dosage="2 tab", route="PO", prn="Yes"
    ),  # 650 mg + 10 mg (MI-11, MI-13)
    med(
        10, 100, 180, "PERCOCET", dosage="1 tab", route="PO"
    ),  # no strength in the name
    med(
        11, 100, 240, hicl=1741, dosage="1 tab", route="PO"
    ),  # nameless combination code
    med(12, 100, 300, APAP_OXY, dosage="10 mL", route="PO"),  # not a tablet count
    med(
        13, 100, 360, "PROPOFOL", dosage="200 mg", route=" IV  PUSH "
    ),  # route normalised (MI-7)
    med(14, 100, 420, "PROPOFOL", dosage="500 mg"),  # above the bolus maximum (MI-9)
    med(15, 100, 480, "PROPOFOL", dosage="5 mcg/kg/min"),  # rate unit
    med(16, 100, 540, MDZ, dosage="2 mg", freq=" TITRATE "),  # continuous frequency
    med(
        17, 100, 600, "100 ML  -  PROPOFOL 10 MG/ML IV EMUL", dosage="100 mg"
    ),  # infusion container
    med(18, 100, 660, hicl=22724, dosage="50 mcg"),  # nameless infusion code
    med(19, 100, 720, MDZ, dosage="2 mg", route="PCA"),  # continuous route
    med(20, 100, 600, VAN, dosage="1 g", route="Irrigation"),  # local route (MI-8)
    med(21, 100, 780, MDZ, dosage="2 mg", route="Rectal"),  # no CLIF route: kept, null
    med(22, 100, 840, MDZ, dosage="1-2 mg", route=".ROUTE"),  # range: no dose (MI-10)
    med(
        23, 100, 900, MDZ, dosage="2 3", route="Via Wormhole"
    ),  # unit code; unlisted route
    med(24, 100, 960, MDZ, dosage=".5 MG", route=None),  # no route recorded
    med(25, 100, 1020, MDZ, dosage="10", route="IM"),  # number without a unit
    med(
        26, 100, 1080, "ALTEPLASE 2 MG IJ SOLR", dosage="2 mg"
    ),  # catheter clearance (MI-8)
    med(
        27, 100, 1140, "ALTEPLASE 2 MG IJ SOLR", dosage="1 vl"
    ),  # alteplase without an mg dose
    med(28, 100, 1200, "ALTEPLASE 2 MG IJ SOLR", dosage="50 mg"),  # thrombolysis: kept
    med(29, 100, 3001, VAN, dosage="1 g"),  # after hospital discharge (MI-3)
    med(30, 100, 3000, VAN, dosage="1 g"),  # at discharge: kept
    med(31, 100, -500, VAN, dosage="1 g"),  # before hospital admission: kept
    med(32, 100, 1260, MDZ, dosage="PYXIS"),  # dispensing records (MI-14)
    med(33, 100, 1320, MDZ, dosage="2 mg", route="ZPYXVEND"),
    med(34, 100, 1380, MDZ, dosage="2 mg", freq="Pyxis"),
    # MI-15: one row per hospitalization, minute and category
    med(35, 100, 1440, MDZ, dosage="2 mg", prn="Yes"),
    med(36, 100, 1440, MDZ),  # order before PRN
    med(37, 100, 1500, LZP),
    med(38, 100, 1500, LZP, dosage="1 mg"),  # dose before none
    med(39, 100, 1560, LZP, dosage="1 mg", route=".ROUTE"),
    med(40, 100, 1560, LZP, dosage="1 mg"),  # route
    med(41, 100, 1620, LZP, dosage="2 mg", ordered=1600),
    med(42, 100, 1620, LZP, dosage="1 mg", ordered=1500),
    med(44, 100, 1680, LZP, dosage="2 mg"),
    med(43, 100, 1680, LZP, dosage="1 mg"),  # lowest id
    # the same hospital minute from two unit stays: the order entered first on the hospital timeline wins
    med(45, 100, 1740, LZP, dosage="1 mg", ordered=1700),
    med(46, 101, -260, LZP, dosage="2 mg", ordered=-250),
    med(47, 999, 60, VAN, dosage="1 g"),  # unit stay not in patient
    med(48, 200, 0, VAN, dosage="1 g"),
]

ORDER, PRN, DISP = (
    "eICU order start (administration not recorded)",
    "eICU PRN order start (administration not recorded)",
    "eICU dispensing record (administration not recorded)",
)
ABX, AN = "CMS_sepsis_qualifying_antibiotics", "analgesia"
D1, D2 = utc(2014, 1, 1), utc(2014, 1, 2)
H = lambda base, h, m=0: base + timedelta(hours=h, minutes=m)  # noqa: E731
APAP_OXY_ROWS = lambda i, t, name, doses, label=ORDER: [  # noqa: E731
    (
        "10",
        i,
        t,
        name,
        "acetaminophen",
        AN,
        "PO",
        "enteral",
        doses[0],
        doses[0] and "mg",
        label,
    ),
    (
        "10",
        i,
        t,
        name,
        "oxycodone",
        AN,
        "PO",
        "enteral",
        doses[1],
        doses[1] and "mg",
        label,
    ),
]
EXPECTED = [
    ("10", "31", H(D1, 7, 40), VAN, "vancomycin", ABX, "IV", "iv", 1.0, "g", ORDER),
    ("10", "6", H(D1, 17), None, "aztreonam", ABX, "IV", "iv", 2.0, "g", ORDER),
    (
        "10",
        "5",
        H(D1, 17),
        None,
        "diazepam",
        "anxiolytic",
        "PO",
        "enteral",
        5.0,
        "mg",
        ORDER,
    ),
    ("10", "1", H(D1, 17), VAN, "vancomycin", ABX, "IVPB", "iv", 1000.0, "mg", ORDER),
    *APAP_OXY_ROWS("9", H(D1, 18), APAP_OXY, (650.0, 10.0), PRN),
    *APAP_OXY_ROWS("10", H(D1, 19), "PERCOCET", (None, None)),
    *APAP_OXY_ROWS("11", H(D1, 20), None, (None, None)),
    *APAP_OXY_ROWS("12", H(D1, 21), APAP_OXY, (None, None)),
    (
        "10",
        "13",
        H(D1, 22),
        "PROPOFOL",
        "propofol",
        "sedation",
        " IV  PUSH ",
        "iv",
        200.0,
        "mg",
        ORDER,
    ),
    (
        "10",
        "21",
        H(D2, 5),
        MDZ,
        "midazolam",
        "sedation",
        "Rectal",
        None,
        2.0,
        "mg",
        ORDER,
    ),
    (
        "10",
        "22",
        H(D2, 6),
        MDZ,
        "midazolam",
        "sedation",
        ".ROUTE",
        None,
        None,
        None,
        ORDER,
    ),
    (
        "10",
        "23",
        H(D2, 7),
        MDZ,
        "midazolam",
        "sedation",
        "Via Wormhole",
        None,
        None,
        None,
        ORDER,
    ),
    ("10", "24", H(D2, 8), MDZ, "midazolam", "sedation", None, None, 0.5, "mg", ORDER),
    ("10", "25", H(D2, 9), MDZ, "midazolam", "sedation", "IM", "im", None, None, ORDER),
    (
        "10",
        "28",
        H(D2, 12),
        "ALTEPLASE 2 MG IJ SOLR",
        "alteplase",
        "other",
        "IV",
        "iv",
        50.0,
        "mg",
        ORDER,
    ),
    ("10", "32", H(D2, 13), MDZ, "midazolam", "sedation", "IV", "iv", None, None, DISP),
    (
        "10",
        "33",
        H(D2, 14),
        MDZ,
        "midazolam",
        "sedation",
        "ZPYXVEND",
        None,
        2.0,
        "mg",
        DISP,
    ),
    ("10", "34", H(D2, 15), MDZ, "midazolam", "sedation", "IV", "iv", 2.0, "mg", DISP),
    (
        "10",
        "36",
        H(D2, 16),
        MDZ,
        "midazolam",
        "sedation",
        "IV",
        "iv",
        None,
        None,
        ORDER,
    ),
    (
        "10",
        "38",
        H(D2, 17),
        LZP,
        "lorazepam",
        "anxiolytic",
        "IV",
        "iv",
        1.0,
        "mg",
        ORDER,
    ),
    (
        "10",
        "40",
        H(D2, 18),
        LZP,
        "lorazepam",
        "anxiolytic",
        "IV",
        "iv",
        1.0,
        "mg",
        ORDER,
    ),
    (
        "10",
        "42",
        H(D2, 19),
        LZP,
        "lorazepam",
        "anxiolytic",
        "IV",
        "iv",
        1.0,
        "mg",
        ORDER,
    ),
    (
        "10",
        "43",
        H(D2, 20),
        LZP,
        "lorazepam",
        "anxiolytic",
        "IV",
        "iv",
        1.0,
        "mg",
        ORDER,
    ),
    (
        "10",
        "45",
        H(D2, 21),
        LZP,
        "lorazepam",
        "anxiolytic",
        "IV",
        "iv",
        1.0,
        "mg",
        ORDER,
    ),
    (
        "10",
        "30",
        H(utc(2014, 1, 3), 18),
        VAN,
        "vancomycin",
        ABX,
        "IV",
        "iv",
        1.0,
        "g",
        ORDER,
    ),
    (
        "20",
        "48",
        utc(2015, 1, 2, 6, 20),
        VAN,
        "vancomycin",
        ABX,
        "IV",
        "iv",
        1.0,
        "g",
        ORDER,
    ),
]
COLUMNS = [
    "hospitalization_id",
    "med_order_id",
    "admin_dttm",
    "med_name",
    "med_category",
    "med_group",
    "med_route_name",
    "med_route_category",
    "med_dose",
    "med_dose_unit",
    "mar_action_name",
]
KEY = ["hospitalization_id", "admin_dttm", "med_category", "mar_action_category"]


def write_meds(config_path: Path, rows) -> None:
    staged = Path(load_config(config_path).staged_path)
    pl.DataFrame(rows, schema=SCHEMA).write_parquet(staged / "medication.parquet")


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


def test_medication_admin_intermittent(project):
    write_meds(project, ROWS)
    errors, out, issues = build(project)
    assert errors == 0
    assert out.select(COLUMNS).rows() == EXPECTED
    assert set(out["mar_action_category"]) == {"other"} and set(
        out["mar_action_group"]
    ) == {"other"}  # MI-2
    assert out.select(KEY).is_unique().all()  # clifpy's composite key (MI-15)
    # Null routes and doses are kept (MI-7, MI-10): validation warns, nothing else.
    assert issues.filter(pl.col("severity") == "error").height == 0
    warned = set(issues.filter(pl.col("severity") == "warning")["column"])
    assert warned == {"med_route_category", "med_dose", "med_dose_unit"}


def test_results_do_not_depend_on_row_order(project):
    write_meds(project, ROWS)
    _, out, _ = build(project)
    write_staged(Path(load_config(project).staged_path), list(reversed(PATIENT_ROWS)))
    write_meds(project, ROWS[::-1])
    _, reversed_out, _ = build(project)
    assert reversed_out.equals(out)


def test_hospital_exclusion(project, tmp_path):
    """A code is not used at a hospital whose named rows with it are another drug (MI-5)."""
    write_meds(
        project,
        [
            med(1, 100, 60, hicl=1615, dosage="5 mg"),
            med(2, 200, 60, hicl=1615, dosage="5 mg"),
        ],
    )
    with_mapping(
        project, tmp_path, lambda m: {**m, "hicl_excluded_hospitals": {1615: [2]}}
    )
    _, out, _ = build(project)
    assert out.select("hospitalization_id", "med_category").rows() == [
        ("10", "diazepam")
    ]


def test_bolus_maximum_in_any_mass_unit(project):
    """MI-9: a dose is compared with clifpy's bolus maximum after conversion to the maximum's unit."""
    write_meds(
        project,
        [
            med(1, 100, 60, "FENTANYL", dosage="2.5 mg"),  # 2,500 mcg > 500 mcg: a bag
            med(2, 100, 120, "FENTANYL", dosage="0.1 mg"),  # 100 mcg: kept as written
            med(3, 100, 180, "FENTANYL", dosage="100 mcg"),
            med(4, 100, 240, "FENTANYL", dosage="0.5 mg"),  # the maximum itself: kept
            med(5, 100, 300, MDZ, dosage="2000 mcg"),  # 2 mg: kept
            med(6, 100, 360, MDZ, dosage="25000 mcg"),  # 25 mg > 20 mg
            med(7, 100, 420, "PROPOFOL", dosage="1 g"),  # 1,000 mg > 400 mg
            med(8, 100, 480, "FENTANYL", dosage="2 ml"),  # not a mass: not compared
        ],
    )
    errors, out, _ = build(project)
    assert errors == 0
    assert out.sort("admin_dttm").select(
        "med_order_id", "med_dose", "med_dose_unit"
    ).rows() == [
        ("2", 0.1, "mg"),
        ("3", 100.0, "mcg"),
        ("4", 0.5, "mg"),
        ("5", 2000.0, "mcg"),
        ("8", 2.0, "ml"),
    ]


# MI-4, MI-11: medication drug names and the categories the reviewed name lists gave them, which the
# patterns must keep. Combination products match several categories; some names match none.
CLASSIFIED = [
    ("HYDROmorphone", {"hydromorphone"}),  # not morphine
    ("DILAUDID", {"hydromorphone"}),
    ("MORPHINE SULFATE", {"morphine"}),
    ("SOLU-MEDROL", {"methylprednisolone"}),
    ("METHYLPREDNISOLONE SOD SUCC", {"methylprednisolone"}),  # not prednisone
    ("PREDNISONE 20 MG PO TABS", {"prednisone"}),
    ("LORazepam 2 MG/1 ML 1 ML INJ", {"lorazepam"}),
    ("VALIUM", {"diazepam"}),
    ("PERCOCET 5/325 TAB", {"acetaminophen", "oxycodone"}),
    ("NORCO", {"acetaminophen"}),  # hydrocodone has no CLIF category
    ("OXYCODONE IR", {"oxycodone"}),
    ("VANCOmycin 1 GM in NS 250 mL IVPB", {"vancomycin"}),
    ("VANCOMYCIN CONSULT TO PHARMACY", set()),  # a pharmacy consult, not a dose
    ("PANTOPRAZOLE SODIUM 40 MG IV SOLR", set()),  # not an intermittent category
]


@pytest.fixture(scope="module")
def rules():
    """The transformer of the repository's mapping, for its drug-name rules; it reads no data."""
    return MedicationAdminIntermittentTransformer(load_config(REPO / "config.yaml"))


@pytest.mark.parametrize("drugname, categories", CLASSIFIED)
def test_drugname_categories(rules, drugname, categories):
    assert set(rules.classify(drugname)) == categories


def _pattern_in_two(m):
    """Give midazolam a lorazepam pattern too, so "Ativan" matches both and is no combination."""
    m["drug_patterns"]["midazolam"].append("ativan")
    return m


def _code_in_both(m):
    m["hicl_other_tables"]["propofol"] = [4842]
    return m


@pytest.mark.parametrize(
    "edit",
    [
        lambda m: {**m, "extra": 1},
        lambda m: {**m, "mar_action_category": "given_maybe"},
        lambda m: {**m, "med_group": {**m["med_group"], "propofol": "analgesics"}},
        lambda m: {**m, "drug_patterns": {**m["drug_patterns"], "foo": ["foo"]}},
        _pattern_in_two,
        _code_in_both,
        lambda m: {**m, "excluded_drug_patterns": ["consult("]},
        lambda m: {
            **m,
            "drug_patterns": {**m["drug_patterns"], "midazolam": ["MIDAZOLAM"]},
        },
        lambda m: {
            **m,
            "combinations": {
                **m["combinations"],
                "strengths": {
                    **m["combinations"]["strengths"],
                    "percocet 5/325 tab": {"acetaminophen": 325, "morphine": 5},
                },
            },
        },
        lambda m: {
            **m,
            "combinations": {**m["combinations"], "no_strength_names": ["PERCOCET"]},
        },
        lambda m: {
            **m,
            "continuous": {**m["continuous"], "drug_names": ["not a listed name"]},
        },
        lambda m: {
            **m,
            "catheter_clearance": {**m["catheter_clearance"], "route": "iv"},
        },
        lambda m: {
            **m,
            "routes": {
                **m["routes"],
                "map": {**m["routes"]["map"], "iv": "intravenous"},
            },
        },
        lambda m: {**m, "dose_units": {**m["dose_units"], "default": "mg"}},
    ],
    ids=[
        "unknown top-level key",
        "action not in CLIF 2.1",
        "group not in CLIF 2.1",
        "category without a group",
        "name matching two categories",
        "code in both code lists",
        "excluded pattern not a regular expression",
        "pattern in upper case",
        "strength for another category",
        "listed name not in lower case",
        "continuous name matching no drug",
        "unknown catheter_clearance key",
        "route value not a category or class",
        "unit default not a class",
    ],
)
def test_malformed_mapping_raises(project, tmp_path, edit):
    write_meds(project, ROWS)
    with_mapping(project, tmp_path, edit)
    with pytest.raises(ValueError, match=f"{TABLE}.yaml"):
        run_pipeline(load_config(project), tables=[TABLE])
