![](clif_construction_worker.jpeg)

# eICU to CLIF-2.1 ETL Pipeline

This repository converts the
[eICU Collaborative Research Database](https://physionet.org/content/eicu-crd/2.0/)
v2.0 into the [Common Longitudinal ICU data Format (CLIF)](https://clif-icu.com/)
v2.1. It is modeled on the CLIF-AmsterdamUMCdb pipeline.

eICU-CRD v2.0 covers 200,859 ICU unit stays in 166,355 hospital stays of 139,367
patients, at 208 US hospitals in 2014–2015.

The full eICU v2.0 build produces files for 16 of the 18 CLIF 2.1 tables
(`patient`, `hospitalization`, `adt`, `vitals`, `labs`,
`medication_admin_continuous`, `medication_admin_intermittent`,
`respiratory_support`, `patient_assessments`, `code_status`,
`hospital_diagnosis`, `microbiology_culture`, `microbiology_susceptibility`,
`crrt_therapy`, `position`, `ecmo_mcs`). The other two, `microbiology_nonculture`
and `patient_procedures`, are not available from eICU (MN-1, PP-1).
[PLAN.md](PLAN.md) summarises each table. Every design and mapping choice is
recorded in [DECISIONS.md](DECISIONS.md), and choices still for the project owner
to confirm are marked there. The intermittent medication and hospital diagnosis
tables contain documented proxies. Lab text and numeric values use different
units on some rows. [Open release decisions](DECISIONS.md#open-release-decisions)
describes the proposed changes.

## Table of Contents

- [Getting Started](#getting-started)
- [Prerequisites](#prerequisites)
- [Usage](#usage)
- [Time Model](#time-model)
- [Output](#output)
- [Data Notes](#data-notes)
- [Project Layout](#project-layout)
- [Adding a Table](#adding-a-table)
- [Resources](#resources)
- [CLIF 2.1 Table Progress](#clif-21-table-progress)

## Getting Started

Check the [Prerequisites](#prerequisites), then follow the [Usage](#usage) steps.
Steps 1–3 only need to be done once.

Read the [Time Model](#time-model) before analysing any output: eICU has no
calendar dates, so every datetime is placed on a synthetic calendar.
[DECISIONS.md](DECISIONS.md) explains every mapping choice. When you change a
choice, add or amend its entry.

## Prerequisites

- **eICU-CRD access**: complete PhysioNet credentialing and the data use
  agreement, then download the
  [eICU-CRD v2.0](https://physionet.org/content/eicu-crd/2.0/) files (31
  `*.csv.gz` files plus `SHA256SUMS.txt`).
- **[uv](https://docs.astral.sh/uv/getting-started/installation/) and Git**: uv
  installs Python 3.12 for the project if you don't already have it.
- **Disk space**: 5.2 GB for the download, 4.2 GB for the prepared Parquet files,
  plus temporary space for the largest decompressed file (about 15 GB) while
  preparing.
- **Memory**: preparing peaked at 2.9 GB. Building all 16 tables in one run took
  42–46 seconds and peaked at 11.5 GB (maximum resident set size), with
  `POLARS_MAX_THREADS=4`.

## Usage

### 1. Install

```bash
cd CLIF-eICU
uv sync
```

### 2. Link the source data

Point `data/raw` at the folder with the downloaded `*.csv.gz` files.
Alternatively, set `raw_path` in `config.yaml`:

```bash
mkdir -p data
ln -s /path/to/eicu-collaborative-research-database-2.0 data/raw
```

### 3. Prepare the data (once)

```bash
uv run main.py prepare
```

This checks every file against `SHA256SUMS.txt`, then converts the 31 tables to
Parquet in `data/parquet/` and writes `_manifest.json` with row counts and column
types. It took under 2 minutes on an Apple M5 Pro. Tables that are already up to
date are skipped; use `--force` to redo them, or `--tables` to convert only some.

### 4. Build the CLIF tables

```bash
uv run main.py run --dry-run    # check that the inputs exist and the query plans build
uv run main.py run              # build all tables enabled in config.yaml
uv run main.py run --tables patient hospitalization
```

Each table is validated against the CLIF 2.1 schema as soon as it is written, and
the command exits with an error if any check fails. Unknown table names are
rejected. To re-validate existing output:

```bash
uv run main.py validate
```

### 5. Run the tests

```bash
uv run pytest
```

The tests build all implemented tables from a small synthetic dataset. They check
the time model, the mappings, order independence, reproducible files, and CLIF
validation.

`tests/test_medication_name_lists_preserved.py` also checks that the medication
name patterns give every drug name the decision of the reviewed name lists they
replaced. It reads those lists from commit e28bcf3 in the git history. It also
reads the distinct drug names of the prepared eICU tables in `data/parquet`, and
skips that part when they are absent.

### 6. Review the mappings (optional)

```bash
uv run --with openpyxl python scripts/mapping_spreadsheet.py --output output/review/eicu_to_clif_mappings.xlsx
```

Use `eicu_to_clif_mappings.xlsx` for the physician review. Begin on **ISSUES LOG**
and filter `priority` to **First**, then **Next**. **Project team** marks questions
for the ETL team. Consult the mapping tabs for the current choice and
supporting counts. The workbook README explains the review statuses and tracks
progress. Rows marked **NO MAPPING** show an unmapped source value or item.
**NOT AVAILABLE** marks a target category or field that the current source
cannot supply. The `med_names_*`, `med_hicl_coverage` and `med_infusion_rates`
tabs provide reference evidence and are outside the review denominator.

For a proposed revision, enter the new value or rule in `proposed change` and
give the rationale in `note`. Set `status` and add your initials in `reviewer`.
Keep the current mapping for comparison and use the stable `review ID` to
refer to a decision when sorting or reconciling feedback.

The command reads the prepared Parquet files. Use a different `--output` path
to generate a fresh copy alongside an existing review. Use
`--replace-unreviewed` to replace an unreviewed copy at the same path. The
generator checks for review responses before replacing it. Keep
`scripts/mapping_spreadsheet_issues.yaml` in sync with the decision log.
[DECISIONS.md](DECISIONS.md)

The main workbook includes the medication rules. The standalone generator,
`scripts/review_medication_mappings.py`, is available for internal comparison.
Generated workbooks contain eICU values and counts and are for credentialed
eICU-CRD users. Text after a standalone "per" in an eICU free-text value is
withheld because it can name a clinician (MC-2).

## Time Model

eICU records each event as minutes since the admission of one ICU unit stay. It
adds the hospital admission offset and clock time, and the year of hospital
discharge. The pipeline does the following:

1.  It puts every event of a hospital stay on one timeline: minutes since
    hospital admission = event offset − `hospitaladmitoffset`. Elapsed times
    within a hospitalization are exact.
2.  It places the hospital admission on **1 January of the discharge year**, at
    the recorded admission clock time truncated to the minute (eICU offsets have
    minute resolution).
3.  It reads those clock times as local time in `Etc/GMT+6` (fixed UTC−6) and
    stores them in UTC, as CLIF requires. Decoding with the same zone gives back
    the recorded eICU clock times. On the full data this reproduces 100% of
    hospital and unit admission and discharge times, to the minute. If you use
    clifpy, set its site time zone to `Etc/GMT+6`. `US/Central` gives the same
    result for dates before the March DST change.

Limitations:

- **Calendar dates are synthetic.** Every hospitalization starts in January.
  Don't analyse calendar trends, seasons or day-of-week effects.
- **The time between a patient's hospitalizations is unknown.** For the 15,343
  patients with several hospital stays in the same year, the stays overlap.
  Readmission intervals can't be derived.
- **Patient-level tables mix overlapping stays.** `code_status` has no
  `hospitalization_id`, so the rows of a patient's overlapping hospitalizations
  interleave (14,539 patients). To attribute code status to one hospitalization,
  exclude patients whose `clif_hospitalization` intervals overlap (CS-13).

The anchor date and time zone are set under `timestamps` in `config.yaml`; see
T-3 and T-5 in [DECISIONS.md](DECISIONS.md).

## Output

Each table produces `output/clif_<table>.parquet`, a descriptive
`clif_<table>_summary.csv`, and `clif_<table>_validation.csv` with any validation
findings. Rows are sorted, so a rerun on the same data with the same Polars
version writes identical files, at any thread count (G-9).

| Table                                        |        Rows |     Size | Description                                                                                                                                                            |
| -------------------------------------------- | ----------: | -------: | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `clif_patient.parquet`                       |     139,367 | \~0.7 MB | Sex, race, ethnicity and in-hospital death time                                                                                                                        |
| `clif_hospitalization.parquet`               |     166,355 | \~2.3 MB | Hospital stays: admission and discharge, age, admission type, discharge category                                                                                       |
| `clif_adt.parquet`                           |     178,949 | \~1.7 MB | ICU stays with ICU type and hospital teaching status; consecutive unit stays in one unit type are merged                                                               |
| `clif_vitals.parquet`                        | 106,434,049 | \~319 MB | Charted heart rate, blood pressure, respiratory rate, SpO2 and temperature; admission height and weight; charted body weights                                          |
| `clif_labs.parquet`                          |  27,237,977 | \~239 MB | 46 CLIF lab categories from 43 eICU lab names, with numeric values in CLIF reference units and text in the source units                                                |
| `clif_medication_admin_continuous.parquet`   |   4,401,876 |  \~12 MB | Infusion rates charted on the flowsheet: 60 drug and fluid categories for 56,544 hospitalizations, in the charted unit (56% ml/hr)                                     |
| `clif_medication_admin_intermittent.parquet` |   1,403,362 |  \~16 MB | Pharmacy order starts and dispensing records for 99 intermittent drug categories across 130,350 hospitalizations                                                      |
| `clif_respiratory_support.parquet`           |   8,046,917 |  \~35 MB | Charted O2 devices and ventilator settings and observations across 141,011 hospitalizations. IMV is inferred from ventilator evidence where no device is classified. |
| `clif_patient_assessments.parquet`           |  20,027,479 |  \~42 MB | GCS (components and total), RASS, SAS, pain scores (NRS, CPOT, NVPS), CAM-ICU, ICDSC, Braden, Morse fall scale and train-of-four, for 164,753 hospitalizations         |
| `clif_code_status.parquet`                   |     186,221 | \~1.4 MB | Each change of the care plan's code status, for 134,874 patients                                                                                                       |
| `clif_hospital_diagnosis.parquet`            |   1,008,830 | \~2.5 MB | ICD-9-CM and ICD-10-CM codes of the diagnoses documented in the ICU (not billing codes), for 141,452 hospitalizations                                                  |
| `clif_microbiology_culture.parquet`          |       8,399 | \~117 kB | Organisms (or no growth) per culture time and fluid, for 2,797 hospitalizations at the 22 hospitals with microbiology data                                             |
| `clif_microbiology_susceptibility.parquet`   |       6,832 |  \~17 kB | Antibiotic results of 732 organisms, linked by `organism_id`                                                                                                           |
| `clif_crrt_therapy.parquet`                  |       6,977 |  \~49 kB | Documented CVVHD and CVVH for 1,344 hospitalizations at 79 hospitals; no CRRT settings                                                                                 |
| `clif_position.parquet`                      |     177,361 | \~0.5 MB | Charted body positions (prone or not) for 8,734 hospitalizations at 14 hospitals, plus prone-positioning treatment entries                                             |
| `clif_ecmo_mcs.parquet`                      |       4,344 |  \~34 kB | Documented IABP (1,262 hospitalizations) and HeartMate II (1) use; no device settings                                                                                  |

Validation of all sixteen tables reports no errors, and `code_status` and
`microbiology_susceptibility` have no warnings. The warnings for the others are:

- `birth_date` is unavailable in eICU.
- `death_dttm` is empty for patients who left hospital alive.
- 84 hospitalizations have no age.
- 13 hospital stays and 2 ICU unit stays end before they start in the source
  data. They are kept as recorded (H-5, A-3).
- Times fall outside the hospitalization, from `admission_dttm` to
  `discharge_dttm`, in 11 tables, mostly before admission: for example 1.2% of
  vitals, 6.4% of lab collections and 7.1% of intermittent medication orders.
  They are kept as recorded (MC-13, MI-3, MB-4).
- clifpy's composite keys repeat in three tables. In `vitals` (3.6% of rows), a
  blood pressure from two sources (mostly invasive and non-invasive), or Heart
  Rate and Pulse, is charted at the same minute. In `microbiology_culture` (272
  rows) the key omits the fluid (MB-10). In `labs` (434 rows) two eICU labs give
  one category, or copies of a draw differ (L-6, L-13).
- Small fractions of values fall outside clifpy's plausible ranges, e.g. 0.08% of
  respiratory rates, 0.82% of weights (mostly charted weights below 30 kg), 7.5%
  of troponin I results and 1.1% of tidal volumes. Values are kept as recorded
  (decisions V-5, L-10). The infusion rates outside the ranges are listed below.
- `ecmo_mcs`'s required `device_rate`, `sweep`, `flow` and `fdO2` columns are
  entirely null, because eICU records no device settings (EC-2).
- `crrt_therapy`'s five required flow, fluid-rate and ultrafiltration columns are
  entirely null, because eICU records no CRRT settings (CR-4).
- `microbiology_culture`'s required `order_dttm` and `result_dttm` are entirely
  null, because eICU records only the collection time (MB-4). `organism_category`
  is null in 18.6% of rows, where eICU's organism is "Other" (MB-7).
- `medication_admin_intermittent` has no dose in 24.9% of rows (empty or text
  dosage, ranges, numeric unit codes, combination products) and no CLIF route in
  9.5% (MI-7, MI-10).
- `respiratory_support` has missing-value warnings for 20 of the columns clifpy
  requires: each row holds only what was charted at that minute, and most
  settings apply only to ventilated rows. `inspiratory_time_set` and `peep_obs`
  are entirely null, because eICU records neither (RS-3). `device_category` is
  null in 61% of rows, mostly an O2 flow or FiO2 charted without a device at that
  minute.
- `patient_assessments` holds scores in `numerical_value`, CAM-ICU results in
  `categorical_value`, and the GCS non-scores ("Unable to score due to
  medication", "Trached or intubated") in `text_value`, so each of these columns
  is null in most rows (PA-10).
- `hospital_diagnosis`'s required `poa_present` is entirely null, because eICU
  does not record present-on-admission (DX-6).

clifpy's own data-quality assessment (clifpy 2.1.0, `run_full_dqa` with every
table) reports 39 errors on the full output. Each is expected:

- **Permissible values that never occur** (26 errors, in 13 tables). clifpy
  reports an error for each category column in which some permissible value is
  absent. eICU covers ICU stays only and does not record many CLIF categories,
  e.g. ward and ED locations (A-1), languages, or most of the organisms in the
  list.
- **Required columns at least 50% null** (8 errors). eICU does not record
  `patient.birth_date`, `hospital_diagnosis.poa_present` (DX-6),
  `microbiology_culture.order_dttm` and `result_dttm` (MB-4), or `ecmo_mcs`'s
  `device_rate`, `sweep` and `flow` (EC-2). `respiratory_support.tracheostomy` is
  98% null, because it is set only where a source documents the airway (RS-10).
- **`ecmo_mcs.fdO2` missing** (1 error). The column is present and entirely null
  (EC-2). clifpy lowercases column names before it looks for `fdO2`, so it does
  not find it.
- **Infusion rates outside clifpy's range in more than 10% of rows** (3 errors):
  ketamine in mg/hr (41% above 20 mg/hr; median 20, at 72 hospitalizations),
  pentobarbital in mg/hr (99% above 50 mg/hr; median 240, at 2 hospitalizations)
  and propofol in mg/kg/hr (1 of 3 rows). Rates are kept as charted (MC-8).
- **Culture collections outside the hospitalization** (1 error): 22.4% of
  `microbiology_culture` rows, 1,869 of them before admission, mostly within a
  day (cultures taken before admission, e.g. in the ED; MB-4).

Its warnings include the composite keys, ranges and times above, and
`respiratory_support` rows that lack settings clifpy expects for the device: each
row holds only what was charted at that minute (RS-2).

[CLIF-TableOne](https://github.com/Common-Longitudinal-ICU-data-Format/CLIF-TableOne)
runs on this output with `"clif_version": "2.1"` (its template defaults to 3.0)
and `"timezone": "Etc/GMT+6"` (the zone in `config.yaml`) in its
`config/config.json`, and with `--no-ward`. On 2026-12-09, on a 1-in-7 sample of
patients, TableOne a90950c and a8e7f1d completed validation (reported as
partial), the critically ill Table One with SOFA, and the ECDFs:

- **GCS**: its SOFA reads `gcs_total` from `numerical_value`, or from
  `categorical_value` cast to a number, so the GCS non-scores are kept in
  `text_value` (PA-10).
- **Ward step**: eICU covers ICU stays only (A-1), so the ward cohort is empty,
  and the ward step fails on an empty cohort
  (`Must pass non-zero number of levels/codes`). `--no-ward` skips it.
- **SOFA** needs a TableOne version that keeps `mode_name`: commit a90950c, or
  the branch `fix/sofa-3.0-resp-creatinine` (a8e7f1d). On `main` (bf2c321), SOFA
  fails with `unable to find column "mode_name"` whatever the data, and the
  critically ill Table One fails with it.
- **Sepsis (ASE)** rows are missing. TableOne runs clifpy's ASE in batches of
  20,000 hospitalizations, clifpy fails on a batch with no blood culture
  (`-(INTEGER, INTERVAL)`), and TableOne then skips ASE. Cultures come from 22
  hospitals, and blood cultures cover 1,024 hospitalizations (MB-10).

Outputs contain patient-level data covered by the PhysioNet data use agreement.
`data/` and `output/` are excluded from git; don't commit or share them.

## Data Notes

- **Identifiers**: `patient_id` = `uniquepid`, `hospitalization_id` =
  `patienthealthsystemstayid`. ADT rows come from the ICU unit stays
  (`patientunitstayid`). The 1,211 zero-length unit stays are dropped (A-3), and
  a unit stay that starts when the previous one ends, in the same unit type, is
  merged into it (A-5). 71 hospitalizations whose only unit stay is zero-length
  therefore have no ADT row, but they keep their rows in the other tables.
- **Missing text**: eICU writes a missing text value as an empty string. Empty or
  blank text is read as missing (G-8).
- **ADT is ICU-only**: eICU records no ward, ED or operating-room stays.
  Step-down unit stays (eICU's "stepdown/other", 12.6% of unit stays) remain ICU
  rows of their unit (A-4). Most of them continue the previous stay in the same
  unit type and are merged into it, as are transfers between two units of the
  same type (A-5). Neuro ICU is `mixed_neuro_icu`, because 27% of its unit stays
  are operative admissions (A-2).
- **Age**: `> 89` becomes 90. 476 hospitalizations (437 patients) are under 18.
  The ETL guide drops them, but they are kept here; to exclude them, filter on
  `age_at_admission < 18` (H-6).
- **Race and ethnicity**: eICU records one combined value. `Hispanic` sets
  ethnicity to Hispanic and race to Unknown; other values set race and leave
  ethnicity Unknown.
- **Death**: only in-hospital deaths are recorded (the discharge time of a
  hospital stay ending in death).
- **Vitals** are the nurse-charted values in `nurseCharting` (V-1). Admission
  height and weight come from the patient table, and charted body weights from
  the intake/output flowsheet; the patient table's discharge weight repeats the
  last charted weight and is not read (V-6). Exact duplicate rows are dropped
  (V-8). The unvalidated 5-minute monitor tables `vitalPeriodic` and
  `vitalAperiodic` can be added with `enabled: true` in `mappings/vitals.yaml`.
- **Labs** use the reported text and its source unit to compute
  `lab_value_numeric` in the CLIF reference unit (L-3). `lab_value` preserves
  the source text. The two fields therefore give different magnitudes in
  359,366 final rows. Converting the text to the reference unit while preserving
  inequality signs is an open change (L-9). Use the numeric field with the
  reference unit. `bicarbonate` is the chemistry value: blood-gas
  HCO3 is not read, and Total CO2 only when no blood gas was drawn at the same
  minute (L-6). Exact duplicate rows are dropped (L-13).
- **Continuous medications** are the rates charted on the infusion flowsheet
  (`infusionDrug`), one row per charted rate (MC-1). Drug names map to categories
  by name patterns, checked against every distinct eICU name; unmatched names,
  boluses, epidurals, names with an empty unit "()" and unit labels whose doses
  are off by about 1000× are excluded (MC-2, MC-4, MC-7, MC-17, MC-18). The unit
  is the one in the drug name, and ml/hr rates stay ml/hr because eICU rarely
  records the concentration (MC-6, MC-11). Using these rates for active-drug
  dosing requires the concentration and any weight or time information needed
  for the conversion. A charted rate is `verify` and a zero
  or OFF rate is `stop`. Starts and dose changes are not derived (MC-9).
- **Intermittent medications** represent pharmacy order starts and dispensing
  records (MI-1, MI-2). Every row has `mar_action_category` = `other`.
  `mar_action_name` labels 772,496 ordinary order starts, 565,463 PRN order starts
  and 65,403 dispensing records (MI-13, MI-14). These rows cannot establish
  treatment receipt, actual administration times or cumulative administered
  doses. Drugs are identified by name patterns
  or, where eICU suppressed the name, by HICL code (MI-4, MI-5, MI-12). Infusion
  orders, local routes (eye, topical, catheter lock) and catheter-clearance
  alteplase are excluded (MI-8, MI-9). Single-ingredient doses keep the ordered
  magnitude with normalized unit spelling, and ranges have no dose or unit
  (MI-10). Combination products give one row per mapped component. For tablets
  of known strength, the component dose is calculated in mg (MI-11). There is one
  row per hospitalization, minute and category (MI-15).
- **Respiratory support** has one row per hospitalization and minute at which a
  device, setting, observation, mode or airway was charted, with no
  forward-filling; clifpy's waterfall does that (RS-2). Device texts are mapped
  by exact, hand-reviewed lists (RS-4). At minutes without a classified device,
  IMV is inferred when the set tidal volume is at least 100 mL, the
  pressure-control setting is above zero or the mode is invasive. This accounts
  for 1,314,028 IMV rows (67.9%), including 33 with an unclassified device text
  (RS-8). The mixed "O2 L/%" field supplies flow for unmarked values from
  0 to 15 and FiO2 for values from 21 to 100. When the device is High Flow NC,
  the FiO2 value must carry a percent sign (RS-7). Dedicated FiO2 sources also
  accept fractions from 0.21 to 1 (RS-6). Tidal volumes charted in litres are
  converted to mL (RS-6). `tracheostomy` is set only where an airway is
  documented (RS-10). At hospitals 243, 244 and 245, "TV/kg IBW" holds the set
  tidal volume and is read as `tidal_volume_set`. "Exhaled MV" holds a duplicate
  exhaled tidal volume at those hospitals and is excluded there (RS-13).
- **Patient assessments** come from nurse charting, nursing assessments and the
  structured physical exam (PA-1). Sedation, pain and delirium scores take the
  scale or tool charted with them at the same minute (PA-3 … PA-5). One of the
  112 hospitals with pain scores identifies an instrument for any scores. Pain
  scores without a named instrument are assigned NRS, which accounts for
  2,196,119 of 2,318,934 final NRS rows (94.7%). Use of those presumed scores
  remains open for review (PA-4).
  Physician-entered GCS from the physical exam is timed at entry and gives a GCS
  to 32,429 more hospitalizations; estimated GCS is excluded (PA-7). There is one
  row per hospitalization, minute and category (PA-9).
- **Microbiology** comes from `microLab`, which only 22 hospitals filled (MB-2).
  Each culture row is one organism, or no growth, found at one collection time in
  one fluid category, with an `organism_id` that links its antibiotic results
  (MB-2, MB-3, MS-1). Only the collection time is known (MB-4). eICU's "Other"
  organism has no category, and "mixed flora" is `bacteria_other`, grouped as
  respiratory flora only in respiratory samples (MB-7). Urinary Legionella and
  pneumococcal results are excluded as presumed antigen tests based on the
  organism and specimen. eICU does not record the test method (MB-8). Intermediate
  results count as `non_susceptible`, and conflicting results for one organism
  and antibiotic keep the most resistant (MS-3, MS-4). eICU has no PCR results,
  so `microbiology_nonculture` is not produced (MN-1).
- **CRRT** records only that CVVHD or CVVH was documented, at the time of each
  treatment entry, typically a few entries over a day or two (CR-2, CR-6). eICU
  records no flows or fluid rates, so those columns are null (CR-4). Intermittent
  hemodialysis, peritoneal dialysis and arteriovenous CAVHD are not CRRT in CLIF.
  Fluid-removal-only ultrafiltration and SLED are not mapped, because they may
  not be SCUF or AVVH (CR-3, CR-5). CRRT charted only as intake/output volumes,
  in 70 hospitalizations without a treatment entry, is not converted, because no
  mode is recorded (CR-7). No row does not mean no CRRT.
- **Position** comes from the nursing flowsheets, which only 14 of the 208
  hospitals use, and from prone-positioning treatment entries at 27 hospitals
  (PO-1, PO-5). A prone treatment entry supplies proxy evidence of positioning
  at its entry time. Same-minute prone evidence takes precedence (PO-6).
  Head-of-bed elevation and bed settings are not body positions and
  are excluded (PO-2). `not_prone` appears only where a non-prone position was
  charted: no row does not mean "not prone" (PO-3).
- **ECMO/MCS** records only that a device was documented: IABP, and a HeartMate
  II in one hospitalization. eICU records no pump settings, so `device_rate`,
  `sweep`, `flow` and `fdO2` are null, and Impella, LVAD and ECMO entries without
  a model or configuration are excluded (EC-2, EC-4).
- **Code status** comes from the care plan's "Care Limitation" picklist, the only
  place eICU records it (CS-1). Each save of the picklist is one snapshot. Its
  category follows ordered rules, e.g. comfort measures → `AND`, and a limitation
  beats a Full therapy box left ticked (CS-3). Only changes are kept, timed at
  the save (CS-9, CS-11).
- **Hospital diagnoses** are the ICD codes eCareManager attaches to the
  clinical problem list documented during the ICU stay (DX-1). Most
  diagnoses carry an ICD-9-CM and an ICD-10-CM code, and both are kept, so count
  diagnoses within one `diagnosis_code_format` (DX-5). 16% of documented
  diagnoses have no code and are not included (DX-2). A code receives a primary
  flag if any entry with it is marked Primary. That can flag several codes
  in one hospitalization (DX-4). The output has no recorded POA status (DX-6).
  eICU's E87.0 (hypernatremia) on four hyponatremia diagnoses is corrected to
  E87.1 (DX-9).
- **Mappings**: each table's source values and CLIF categories are in
  `mappings/<table>.yaml`, with references to the decision IDs in
  [DECISIONS.md](DECISIONS.md).

## Project Layout

```text
main.py                 CLI: prepare | run | validate
config.yaml             paths, tables to build, time anchor and zone
DECISIONS.md            every design and mapping choice, with rationale
PLAN.md                 table-by-table plan
mappings/<table>.yaml   source value -> CLIF category maps (all keys are used)
clif_etl/
  prepare.py            *.csv.gz -> Parquet, checksum and UTF-8 checks, manifest
  timeline.py           eICU offsets -> CLIF datetimes (the time model)
  conform.py            CLIF 2.1 column order and dtypes
  validate.py           checks against the CLIF 2.1 schemas and clifpy's rules
  summary.py            descriptive summaries
  pipeline.py           table registry and run loop
  name_patterns.py      drug-name matching by regular expression (MC-2, MI-4)
  schemas/clif_2.1/     CLIF 2.1 schemas and rules vendored from clifpy (Apache-2.0)
  transformers/         one module per CLIF table
tests/                  synthetic fixtures and tests
scripts/                mapping_spreadsheet.py builds the physician review workbook
                        review_medication_mappings.py builds an internal medication reference
data/                   raw link and prepared Parquet (not committed)
output/                 CLIF tables (not committed)
```

## Adding a Table

1.  Add `mappings/<table>.yaml` with the value maps the transformer uses.
2.  Add `clif_etl/transformers/<table>.py`, a `BaseTransformer` subclass listing
    its eICU `sources`. Join `self.stays()` and convert offsets with
    `timeline.offset_to_dttm()`. Produce only CLIF 2.1 columns; missing ones are
    added as nulls. End with a sort on a unique key, or with `sort_all()` from
    `transformers/base.py` if rows can share a key, so that the row order does
    not depend on the engine (G-9). `sort_distinct()` sorts in the same way and
    also drops exact duplicate rows.
3.  Register it in `TRANSFORMER_REGISTRY` in `clif_etl/pipeline.py` and enable it
    in `config.yaml`.
4.  Add tests with a synthetic fixture, run the table on the full data, and check
    row counts and validation.
5.  Record each choice you made in [DECISIONS.md](DECISIONS.md), and cite its ID
    in the YAML or code.

## Resources

- [CLIF website and data dictionary](https://clif-icu.com/)
- [clifpy](https://github.com/Common-Longitudinal-ICU-data-Format/clifpy), the
  source of the vendored 2.1 schemas
- [eICU-CRD v2.0 on PhysioNet](https://physionet.org/content/eicu-crd/2.0/) and
  the [eICU documentation](https://eicu-crd.mit.edu/)

## CLIF 2.1 Table Progress

|  \# | CLIF Table                      | Status                      | eICU Source                                                                   |
| --: | ------------------------------- | --------------------------- | ----------------------------------------------------------------------------- |
|   1 | `patient`                       | Implemented                 | patient                                                                       |
|   2 | `hospitalization`               | Implemented                 | patient, apachePredVar                                                        |
|   3 | `adt`                           | Implemented                 | patient, hospital                                                             |
|   4 | `vitals`                        | Implemented                 | nurseCharting, patient, intakeOutput (vitalPeriodic, vitalAperiodic optional) |
|   5 | `labs`                          | Implemented                 | lab                                                                           |
|   6 | `medication_admin_continuous`   | Implemented                 | infusionDrug                                                                  |
|   7 | `medication_admin_intermittent` | Implemented (orders)        | medication                                                                    |
|   8 | `respiratory_support`           | Implemented                 | respiratoryCharting, nurseCharting, lab, respiratoryCare, patient             |
|   9 | `patient_assessments`           | Implemented                 | nurseCharting, nurseAssessment, respiratoryCharting, physicalExam             |
|  10 | `code_status`                   | Implemented                 | carePlanGeneral                                                               |
|  11 | `hospital_diagnosis`            | Implemented                 | diagnosis                                                                     |
|  12 | `microbiology_culture`          | Implemented                 | microLab                                                                      |
|  13 | `microbiology_susceptibility`   | Implemented                 | microLab                                                                      |
|  14 | `microbiology_nonculture`       | Not available               | eICU has no PCR results for the three CLIF organisms (MN-1)                   |
|  15 | `crrt_therapy`                  | Implemented (mode only)     | treatment                                                                     |
|  16 | `position`                      | Implemented                 | nurseCare, respiratoryCharting, treatment                                     |
|  17 | `ecmo_mcs`                      | Implemented (presence only) | treatment, note, nurseAssessment                                              |
|  18 | `patient_procedures`            | Not available               | eICU has no procedure codes (PP-1)                                            |
