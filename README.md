# eICU-CRD to CLIF ETL Pipeline

![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-blue) ![uv](https://img.shields.io/badge/uv-package%20manager-blueviolet) ![CLIF 2.1](https://img.shields.io/badge/CLIF-2.1-green) ![eICU-CRD 2.0](https://img.shields.io/badge/eICU--CRD-2.0-orange)

This repository converts the [eICU Collaborative Research Database](https://physionet.org/content/eicu-crd/2.0/) v2.0 into the [Common Longitudinal ICU data Format (CLIF)](https://clif-icu.com/) v2.1. It is modeled on the CLIF-AmsterdamUMCdb pipeline.

eICU-CRD v2.0 covers 200,859 ICU unit stays in 166,355 hospital stays of 139,367 patients, at 208 US hospitals in 2014–2015.

**Current status:** 6 of the 18 CLIF 2.1 tables are implemented and validated on the full dataset (`patient`, `hospitalization`, `adt`, `vitals`, `labs`, `code_status`). [PLAN.md](PLAN.md) describes the approach for the rest. Every design and mapping choice is recorded in [DECISIONS.md](DECISIONS.md).

## Table of Contents

-   [Getting Started](#getting-started)
-   [Prerequisites](#prerequisites)
-   [Usage](#usage)
-   [Time Model](#time-model)
-   [Output](#output)
-   [Data Notes](#data-notes)
-   [Project Layout](#project-layout)
-   [Adding a Table](#adding-a-table)
-   [Resources](#resources)
-   [CLIF 2.1 Table Progress](#clif-21-table-progress)

## Getting Started

Check the [Prerequisites](#prerequisites), then follow the [Usage](#usage) steps. Steps 1–3 only need to be done once.

Read the [Time Model](#time-model) before analysing any output: eICU has no calendar dates, so every datetime is placed on a synthetic calendar. [DECISIONS.md](DECISIONS.md) explains every mapping choice. When you change a choice, add or amend its entry.

## Prerequisites

-   **eICU-CRD access**: complete PhysioNet credentialing and the data use agreement, then download the [eICU-CRD v2.0](https://physionet.org/content/eicu-crd/2.0/) files (31 `*.csv.gz` files plus `SHA256SUMS.txt`).
-   **[uv](https://docs.astral.sh/uv/getting-started/installation/) and Git**: uv installs Python 3.12 for the project if you don't already have it.
-   **Disk space**: 5.2 GB for the download, 4.2 GB for the prepared Parquet files, plus temporary space for the largest decompressed file (about 15 GB) while preparing.
-   **Memory**: preparing peaked at 2.9 GB, and building all current tables at about 10 GB.

## Usage

### 1. Install

``` bash
cd CLIF-eICU
uv sync
```

### 2. Link the source data

Point `data/raw` at the folder with the downloaded `*.csv.gz` files. Alternatively, set `raw_path` in `config.yaml`:

``` bash
mkdir -p data
ln -s /path/to/eicu-collaborative-research-database-2.0 data/raw
```

### 3. Prepare the data (once)

``` bash
uv run main.py prepare
```

This checks every file against `SHA256SUMS.txt`, then converts the 31 tables to Parquet in `data/parquet/` and writes `_manifest.json` with row counts and column types. It took under 2 minutes on an Apple M5 Pro. Tables that are already up to date are skipped; use `--force` to redo them, or `--tables` to convert only some.

### 4. Build the CLIF tables

``` bash
uv run main.py run --dry-run    # check that the inputs exist and the query plans build
uv run main.py run              # build all tables enabled in config.yaml
uv run main.py run --tables patient hospitalization
```

Each table is validated against the CLIF 2.1 schema as soon as it is written, and the command exits with an error if any check fails. Unknown table names are rejected. To re-validate existing output:

``` bash
uv run main.py validate
```

### 5. Run the tests

``` bash
uv run pytest
```

The tests build all implemented tables from a small synthetic dataset. They check the time model, the mappings, order independence, and CLIF validation.

## Time Model

eICU records each event as minutes since the admission of one ICU unit stay. It adds the hospital admission offset and clock time, and the year of hospital discharge. The pipeline does the following:

1.  It puts every event of a hospital stay on one timeline: minutes since hospital admission = event offset − `hospitaladmitoffset`. Elapsed times within a hospitalization are exact.
2.  It places the hospital admission on **1 January of the discharge year**, at the recorded admission clock time truncated to the minute (eICU offsets have minute resolution).
3.  It reads those clock times as local time in `Etc/GMT+6` (fixed UTC−6) and stores them in UTC, as CLIF requires. Decoding with the same zone gives back the recorded eICU clock times. On the full data this reproduces 100% of hospital and unit admission and discharge times, to the minute. If you use clifpy, set its site time zone to `Etc/GMT+6`. `US/Central` gives the same result for dates before the March DST change.

Limitations:

-   **Calendar dates are synthetic.** Every hospitalization starts in January. Don't analyse calendar trends, seasons or day-of-week effects.
-   **The time between a patient's hospitalizations is unknown.** For the 15,343 patients with several hospital stays in the same year, the stays overlap. Readmission intervals can't be derived.
-   **Patient-level tables mix overlapping stays.** `code_status` has no `hospitalization_id`, so the rows of a patient's overlapping hospitalizations interleave (14,539 patients). To attribute code status to one hospitalization, exclude patients whose `clif_hospitalization` intervals overlap (CS-13).

The anchor date and time zone are set under `timestamps` in `config.yaml`; see the open decisions in [PLAN.md](PLAN.md).

## Output

Each table produces `output/clif_<table>.parquet`, a descriptive `clif_<table>_summary.csv`, and `clif_<table>_validation.csv` with any validation findings.

| Table | Rows | Size | Description |
|---|---:|---:|---|
| `clif_patient.parquet` | 139,367 | \~0.7 MB | Sex, race, ethnicity and in-hospital death time |
| `clif_hospitalization.parquet` | 166,355 | \~2.3 MB | Hospital stays: admission and discharge, age, admission type, discharge category |
| `clif_adt.parquet` | 200,859 | \~2.0 MB | ICU unit stays with ICU type and hospital teaching status |
| `clif_vitals.parquet` | 105,847,675 | \~470 MB | Charted heart rate, blood pressure, respiratory rate, SpO2 and temperature, plus height and weight |
| `clif_labs.parquet` | 27,748,760 | \~568 MB | 46 CLIF lab categories from 52 eICU lab names, in CLIF reference units |
| `clif_code_status.parquet` | 186,221 | \~1.4 MB | Each change of the care plan's code status, for 134,874 patients |

Validation of all six tables reports no errors, and `code_status` has no warnings. The warnings for the others are:

-   `birth_date` is unavailable in eICU.
-   `death_dttm` is empty for patients who left hospital alive.
-   84 hospitalizations have no age.
-   577 unit stays start in the same minute as another unit stay of the same hospitalization.
-   Small fractions of vitals and labs fall outside clifpy's plausible ranges, e.g. 0.08% of respiratory rates and 0.34% of weights. Values are kept as recorded (decisions V-5, L-10).

Outputs contain patient-level data covered by the PhysioNet data use agreement. `data/` and `output/` are excluded from git; don't commit or share them.

## Data Notes

-   **Identifiers**: `patient_id` = `uniquepid`, `hospitalization_id` = `patienthealthsystemstayid`. Each ICU unit stay (`patientunitstayid`) is one ADT row.
-   **ADT is ICU-only**: eICU records no ward, ED or operating-room stays.
-   **Age**: `> 89` becomes 90.
-   **Race and ethnicity**: eICU records one combined value. `Hispanic` sets ethnicity to Hispanic and race to Unknown; other values set race and leave ethnicity Unknown.
-   **Death**: only in-hospital deaths are recorded (the discharge time of a hospital stay ending in death).
-   **Vitals** are the nurse-charted values in `nurseCharting` (V-1). The unvalidated 5-minute monitor tables `vitalPeriodic` and `vitalAperiodic` can be added with `enabled: true` in `mappings/vitals.yaml`.
-   **Labs** take the value and unit as reported and convert them to the CLIF reference unit (L-3). eICU's own converted value is not used, because its conversions are inconsistent.
-   **Code status** comes from the care plan's "Care Limitation" picklist, the only place eICU records it (CS-1). Each save of the picklist is one snapshot. Its category follows ordered rules, e.g. comfort measures → `AND`, and a limitation beats a Full therapy box left ticked (CS-3). Only changes are kept, timed at the save (CS-9, CS-11).
-   **Mappings**: each table's source values and CLIF categories are in `mappings/<table>.yaml`, with references to the decision IDs in [DECISIONS.md](DECISIONS.md).

## Project Layout

``` text
main.py                 CLI: prepare | run | validate
config.yaml             paths, tables to build, time anchor and zone
DECISIONS.md            every design and mapping choice, with rationale
PLAN.md                 table-by-table plan
mappings/<table>.yaml   source value -> CLIF category maps (all keys are used)
clif_etl/
  prepare.py            *.csv.gz -> Parquet, checksum and UTF-8 checks, manifest
  timeline.py           eICU offsets -> CLIF datetimes (the time model)
  conform.py            CLIF 2.1 column order and dtypes
  validate.py           checks against the CLIF 2.1 schemas
  summary.py            descriptive summaries
  pipeline.py           table registry and run loop
  schemas/clif_2.1/     CLIF 2.1 schemas vendored from clifpy (Apache-2.0)
  transformers/         one module per CLIF table
tests/                  synthetic fixtures and tests
data/                   raw link and prepared Parquet (not committed)
output/                 CLIF tables (not committed)
```

## Adding a Table

1.  Add `mappings/<table>.yaml` with the value maps the transformer uses.
2.  Add `clif_etl/transformers/<table>.py`, a `BaseTransformer` subclass listing its eICU `sources`. Join `self.stays()` and convert offsets with `timeline.offset_to_dttm()`. Produce only CLIF 2.1 columns; missing ones are added as nulls.
3.  Register it in `TRANSFORMER_REGISTRY` in `clif_etl/pipeline.py` and enable it in `config.yaml`.
4.  Add tests with a synthetic fixture, run the table on the full data, and check row counts and validation.
5.  Record each choice you made in [DECISIONS.md](DECISIONS.md), and cite its ID in the YAML or code.

## Resources

-   [CLIF website and data dictionary](https://clif-icu.com/)
-   [clifpy](https://github.com/Common-Longitudinal-ICU-data-Format/clifpy), the source of the vendored 2.1 schemas
-   [eICU-CRD v2.0 on PhysioNet](https://physionet.org/content/eicu-crd/2.0/) and the [eICU documentation](https://eicu-crd.mit.edu/)

## CLIF 2.1 Table Progress

| \# | CLIF Table | Status | eICU Source |
|---:|---|---|---|
| 1 | `patient` | Implemented | patient |
| 2 | `hospitalization` | Implemented | patient, apachePredVar |
| 3 | `adt` | Implemented | patient, hospital |
| 4 | `vitals` | Implemented | nurseCharting, patient (vitalPeriodic, vitalAperiodic optional) |
| 5 | `labs` | Implemented | lab |
| 6 | `medication_admin_continuous` | Planned | infusionDrug |
| 7 | `medication_admin_intermittent` | Planned | medication |
| 8 | `respiratory_support` | Planned | respiratoryCharting, respiratoryCare, nurseCharting |
| 9 | `patient_assessments` | Planned | nurseCharting, physicalExam, nurseAssessment |
| 10 | `code_status` | Implemented | carePlanGeneral |
| 11 | `hospital_diagnosis` | Planned | diagnosis, admissionDx |
| 12 | `microbiology_culture` | Planned | microLab |
| 13 | `microbiology_susceptibility` | Planned | microLab |
| 14 | `microbiology_nonculture` | To assess | lab |
| 15 | `crrt_therapy` | Planned | treatment, intakeOutput |
| 16 | `position` | Planned | treatment (prone only) |
| 17 | `ecmo_mcs` | Planned | treatment (IABP only) |
| 18 | `patient_procedures` | To assess | treatment (no procedure codes) |
