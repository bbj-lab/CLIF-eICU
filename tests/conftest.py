"""Synthetic eICU fixtures (already in the prepared Parquet layout)."""

from pathlib import Path

import polars as pl
import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]

# Two patients, three hospital stays, four ICU unit stays. Offsets are internally consistent:
# hospital LOS and every *time24 clock value agree with the offsets.
PATIENT_ROWS = [
    # patient 001-1, hospital stay 10: two unit stays; hospital admit 2014 at 08:00, died
    dict(
        patientunitstayid=100,
        patienthealthsystemstayid=10,
        uniquepid="001-1",
        gender="Unknown",
        age="> 89",
        ethnicity="Other/Unknown",
        hospitalid=1,
        hospitaladmittime24="08:00:00",
        hospitaladmitoffset=-120,
        hospitaladmitsource="Emergency Department",
        hospitaldischargeyear=2014,
        hospitaldischargetime24="12:00:00",
        hospitaldischargeoffset=3000,
        hospitaldischargelocation="Death",
        hospitaldischargestatus="Expired",
        unittype="MICU",
        unitadmittime24="10:00:00",
        unitvisitnumber=1,
        unitdischargeoffset=1440,
        unitdischargetime24="10:00:00",
    ),
    dict(
        patientunitstayid=101,
        patienthealthsystemstayid=10,
        uniquepid="001-1",
        gender="Female",
        age="> 89",
        ethnicity="African American",
        hospitalid=1,
        hospitaladmittime24="08:00:00",
        hospitaladmitoffset=-2120,
        hospitaladmitsource="Emergency Department",
        hospitaldischargeyear=2014,
        hospitaldischargetime24="12:00:00",
        hospitaldischargeoffset=1000,
        hospitaldischargelocation="Death",
        hospitaldischargestatus="Expired",
        unittype="Neuro ICU",
        unitadmittime24="19:20:00",
        unitvisitnumber=2,
        unitdischargeoffset=500,
        unitdischargetime24="03:40:00",
    ),
    # patient 002-2, hospital stay 20: elective surgery, admitted 23:50 and to the ICU after midnight
    dict(
        patientunitstayid=200,
        patienthealthsystemstayid=20,
        uniquepid="002-2",
        gender="Male",
        age="67",
        ethnicity="Hispanic",
        hospitalid=2,
        hospitaladmittime24="23:50:37",
        hospitaladmitoffset=-30,
        hospitaladmitsource="Operating Room",
        hospitaldischargeyear=2015,
        hospitaldischargetime24="09:40:00",
        hospitaldischargeoffset=2000,
        hospitaldischargelocation="Skilled Nursing Facility",
        hospitaldischargestatus="Alive",
        unittype="CTICU",
        unitadmittime24="00:20:00",
        unitvisitnumber=1,
        unitdischargeoffset=600,
        unitdischargetime24="10:20:00",
    ),
    # patient 002-2, hospital stay 30: no admit source or discharge location
    dict(
        patientunitstayid=300,
        patienthealthsystemstayid=30,
        uniquepid="002-2",
        gender="Male",
        age="68",
        ethnicity="Hispanic",
        hospitalid=2,
        hospitaladmittime24="06:00:00",
        hospitaladmitoffset=0,
        hospitaladmitsource=None,
        hospitaldischargeyear=2015,
        hospitaldischargetime24="07:40:00",
        hospitaldischargeoffset=100,
        hospitaldischargelocation=None,
        hospitaldischargestatus="Alive",
        unittype="Med-Surg ICU",
        unitadmittime24="06:00:00",
        unitvisitnumber=1,
        unitdischargeoffset=100,
        unitdischargetime24="07:40:00",
    ),
]
HOSPITAL_ROWS = [
    dict(hospitalid=1, teachingstatus="t"),
    dict(hospitalid=2, teachingstatus="f"),
]
APACHE_ROWS = [
    dict(patientunitstayid=100, electivesurgery=0),
    dict(patientunitstayid=200, electivesurgery=1),
]
# Height/weight per unit stay (patient table); 0 means "not recorded".
MEASURES = {
    100: (170.0, 80.0, 0.0),
    101: (None, None, None),
    200: (180.0, 90.0, 88.0),
    300: (None, None, None),
}

# Unit stay 100: hospital admission 2014-01-01 14:00 UTC, unit admission 120 minutes later,
# so a nurseCharting/lab offset o is at 14:00 UTC + (o + 120) minutes.
NC = lambda stay, off, label, name, value: dict(
    patientunitstayid=stay,
    nursingchartoffset=off,  # noqa: E731
    nursingchartcelltypevallabel=label,
    nursingchartcelltypevalname=name,
    nursingchartvalue=value,
)
NURSE_CHARTING_ROWS = [
    NC(100, 60, "Heart Rate", "Heart Rate", "88"),
    NC(100, 60, "Heart Rate", "Heart Rate", "--"),  # not a number: dropped
    NC(100, 60, "Non-Invasive BP", "Non-Invasive BP Systolic", "120"),
    NC(100, 90, "SpO2", "Value", "97"),  # the second SpO2 item (V-2)
    NC(100, 120, "Temperature", "Temperature (C)", "37.5"),
    NC(
        100, 120, "Temperature", "Temperature (F)", "99.5"
    ),  # duplicate of the Celsius value
    NC(100, 120, "Temperature", "Temperature Location", " Oral "),
    NC(100, 120, "Temperature", "Temperature Location", ""),  # empty: no site (G-8)
    NC(100, 180, "Temperature", "Temperature (F)", "100.4"),  # Fahrenheit only: 38.0 C
    NC(100, 200, "MAP (mmHg)", "Value", "70"),
    NC(100, 200, "Glasgow coma score", "GCS Total", "15"),  # not a vital
    NC(
        100, 240, "Temperature", "Temperature (C)", "98.6"
    ),  # Fahrenheit in the Celsius field: 37.0 C
]
IO = lambda stay, off, label, value: dict(  # noqa: E731
    patientunitstayid=stay,
    intakeoutputoffset=off,
    cellpath=f"flowsheet|Flowsheet Cell Labels|I&O|{label}",
    celllabel=label.rsplit("|", 1)[-1],
    cellvaluenumeric=value,
)
INTAKE_OUTPUT_ROWS = [
    IO(100, 300, "Weight|Bodyweight (kg)", 81.5),
    IO(
        100, 300, "Weight|Bodyweight (lb)", 179.7
    ),  # the same weight in pounds: not read
    IO(100, 900, "Weight|Bodyweight (kg)", 0.0),  # "not recorded": dropped
    IO(100, 60, "Output (ml)|Urine", 300.0),  # not a vital
    IO(
        200, 400, "Weight|Bodyweight (kg)", 88.0
    ),  # stay 200's discharge weight, as charted
]
VITAL_PERIODIC_ROWS = [
    dict(
        patientunitstayid=100,
        observationoffset=5,
        heartrate=90,
        sao2=97,
        respiration=18,
        temperature=None,
        systemicsystolic=None,
        systemicdiastolic=None,
        systemicmean=None,
    )
]

LAB = lambda off, name, result, text, unit, revised: dict(  # noqa: E731
    patientunitstayid=100,
    labresultoffset=off,
    labname=name,
    labresult=result,
    labresulttext=text,
    labmeasurenameinterface=unit,
    labresultrevisedoffset=revised,
)
LAB_ROWS = [
    LAB(30, "sodium", 140.0, "140", "mmol/L", 60),
    LAB(30, "sodium", 138.0, "138", "mmol/L", 90),  # latest revision of the draw: kept
    LAB(40, "potassium", 4.0, "4.0", "mmol/L", 50),
    LAB(
        40, "potassium", 4.4, "4.4", "mmol/L", 50
    ),  # same revision disagrees: draw dropped
    LAB(45, "potassium", 4.1, "4.1", "mEq/L", 50),
    LAB(45, "potassium", 4.1, "4.1", "mEq/L", 50),  # identical duplicate: one row
    LAB(50, "troponin - I", 0.05, "0.05", "ng/mL", 80),  # -> 50 ng/l
    LAB(
        60, "ionized calcium", 4.41, "1.10", " MMOL/L ", 70
    ),  # reported mmol/L -> 4.4088 mg/dl
    LAB(61, "ionized calcium", 4.5, "4.50", "mg/dL", 70),
    LAB(
        62, "ionized calcium", 1.12, "1.12", "mg/dL", 70
    ),  # below 2.5 "mg/dL": mmol/L -> 4.48896
    LAB(
        70, "sodium", 141.0, "141", "mg/dL", 80
    ),  # unit not listed for sodium: excluded
    LAB(80, "Hct", 30.0, "30", "%", 90),  # no CLIF 2.1 category
    LAB(
        100, "creatinine", 1.0, "1.0", "mg/dL", 90
    ),  # revised before drawn: result = collect
    LAB(
        110, "troponin - T", None, "<0.01", "ng/mL", 130
    ),  # censored: numeric part 0.01 -> 10 ng/l
    LAB(120, "magnesium", 1.6, "1.6", "mEq/L", 140),  # x 1.215 -> 1.944 mg/dl
    LAB(130, "CRP", 6.9, "6.9", "mg/dL", 150),  # x 10 -> 69 mg/l
    LAB(140, "-lymphs", 1.2, "1.2", "TH/uL", 160),  # absolute count
    LAB(141, "-lymphs", 12.0, "12", "%", 160),  # percentage
    LAB(142, "-lymphs", 1.1, "1.1", None, 160),  # blank unit: ambiguous, excluded
    LAB(150, "Total CO2", 40.0, "40", "mm(hg)", 170),  # a pCO2 value: excluded
    LAB(151, "Total CO2", 25.0, "25", None, 170),  # blank unit accepted for Total CO2
    LAB(
        155, "Total CO2", 24.0, "24", "mmol/L", 175
    ),  # drawn with a blood gas: excluded (L-6)
    LAB(155, "pH", 7.4, "7.40", None, 175),
    LAB(
        155, "HCO3", 23.0, "23", "mmol/L", 175
    ),  # blood-gas bicarbonate: not read (L-6)
    LAB(160, "WBC x 1000", 10.2, "10.2", "K/mm cu", 180),  # any spelling accepted ("*")
    LAB(170, "chloride", None, "", "mmol/L", 190),  # empty result: no row (G-8)
]


def write_staged(staged: Path, patient_rows=PATIENT_ROWS) -> None:
    staged.mkdir(parents=True, exist_ok=True)
    patient = pl.DataFrame(patient_rows).with_columns(
        pl.col("patientunitstayid")
        .replace_strict(
            {k: v[i] for k, v in MEASURES.items()},
            default=None,
            return_dtype=pl.Float64,
        )
        .alias(col)
        for i, col in enumerate(
            ["admissionheight", "admissionweight", "dischargeweight"]
        )
    )
    patient.write_parquet(staged / "patient.parquet")
    pl.DataFrame(HOSPITAL_ROWS).write_parquet(staged / "hospital.parquet")
    pl.DataFrame(APACHE_ROWS).write_parquet(staged / "apachePredVar.parquet")
    pl.DataFrame(NURSE_CHARTING_ROWS).write_parquet(staged / "nurseCharting.parquet")
    pl.DataFrame(VITAL_PERIODIC_ROWS).write_parquet(staged / "vitalPeriodic.parquet")
    pl.DataFrame(INTAKE_OUTPUT_ROWS).write_parquet(staged / "intakeOutput.parquet")
    pl.DataFrame(LAB_ROWS).write_parquet(staged / "lab.parquet")


def write_config(root: Path) -> Path:
    cfg = yaml.safe_load((REPO / "config.yaml").read_text())
    cfg.update(
        raw_path=str(root / "raw"),
        staged_path=str(root / "staged"),
        output_path=str(root / "output"),
        mappings_path=str(REPO / "mappings"),
    )
    path = root / "config.yaml"
    path.write_text(yaml.safe_dump(cfg))
    return path


@pytest.fixture
def project(tmp_path: Path) -> Path:
    write_staged(tmp_path / "staged")
    return write_config(tmp_path)
