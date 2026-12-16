# CLIF 2.1 table guide

[Physician review](README.md#physician-review) ·
[Run the pipeline](README.md#getting-started) ·
[Time model](README.md#time-model) ·
[Open release decisions](DECISIONS.md#open-release-decisions)

## Tables

Select a table for its mapping rules, alternatives and evidence. The full
eICU-CRD v2.0 build on December 16, 2026 produced **169,435,295 rows in 16
tables**. File sizes are approximate. A dash means no file is produced. All
tables use `patient` for identifiers or timing. The source column lists where the
mapped values come from with default settings.

| CLIF table                                                                     | eICU sources                                                      |        Rows |   Size | Interpretation                                                                                                                                                     |
| ------------------------------------------------------------------------------ | ----------------------------------------------------------------- | ----------: | -----: | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| [patient](DECISIONS.md#p-patient)                                              | patient                                                           |     139,367 | 0.7 MB | One combined race and ethnicity field. Hispanic patients have unknown race. Death is recorded only in hospital.                                                    |
| [hospitalization](DECISIONS.md#h-hospitalization)                              | patient, apachePredVar                                            |     166,355 | 2.3 MB | Elective surgery overrides admission source. Ages above 89 become 90. Filtering to `age_at_admission >= 18` excludes 476 pediatric stays and 84 stays with no age. |
| [adt](DECISIONS.md#a-adt)                                                      | patient, hospital                                                 |     178,949 | 1.7 MB | ICU only, including step-down time. Contiguous stays with matching location fields merge. Dropping zero-length stays leaves 71 hospitalizations without ADT.       |
| [vitals](DECISIONS.md#v-vitals)                                                | nurseCharting, patient, intakeOutput                              | 106,434,049 | 319 MB | Charted vitals, admission measurements and body weights. The optional monitor feeds are off by default.                                                            |
| [labs](DECISIONS.md#l-labs)                                                    | lab                                                               |  27,237,977 | 239 MB | Use `lab_value_numeric` with the CLIF reference unit. The source text in `lab_value` differs in magnitude for 359,366 rows.                                        |
| [medication_admin_continuous](DECISIONS.md#mc-medication_admin_continuous)     | infusionDrug                                                      |   4,401,876 |  12 MB | Charted rates. Zero or OFF means `stop`. A rate in mL/hr needs concentration information to calculate drug dose.                                                   |
| [medication_admin_intermittent](DECISIONS.md#mi-medication_admin_intermittent) | medication                                                        |   1,403,362 |  16 MB | **Proxy.** Order starts and dispensing records cannot establish administration time, receipt or cumulative dose.                                                   |
| [respiratory_support](DECISIONS.md#rs-respiratory_support)                     | respiratoryCharting, nurseCharting, lab, respiratoryCare          |   8,046,917 |  35 MB | Minute-level observations without forward filling. Ventilator settings or mode can imply invasive ventilation when the device is unknown.                          |
| [patient_assessments](DECISIONS.md#pa-patient_assessments)                     | nurseCharting, nurseAssessment, respiratoryCharting, physicalExam |  20,027,479 |  42 MB | Some pain and sedation scales are presumed. Physical exam GCS uses entry time. GCS non-scores appear in `text_value`.                                              |
| [code_status](DECISIONS.md#cs-code_status)                                     | carePlanGeneral                                                   |     186,221 | 1.4 MB | Changes in the care limitation picklist. Patient-level rows can interleave across hospitalizations.                                                                |
| [hospital_diagnosis](DECISIONS.md#dx-hospital_diagnosis)                       | diagnosis                                                         |   1,008,830 | 2.5 MB | **Proxy.** ICU problem-list codes. Present-on-admission status is unknown. Count within one ICD version to avoid counting both codes for one problem.              |
| [microbiology_culture](DECISIONS.md#mb-microbiology_culture)                   | microLab                                                          |       8,399 | 117 kB | Collection time only, from 22 hospitals. Each row represents an organism or no growth for one fluid and collection time.                                           |
| [microbiology_susceptibility](DECISIONS.md#ms-microbiology_susceptibility)     | microLab                                                          |       6,832 |  17 kB | Join to culture by `organism_id`. Intermediate counts as non-susceptible. Conflicting results retain the most resistant result.                                    |
| [crrt_therapy](DECISIONS.md#cr-crrt_therapy)                                   | treatment                                                         |       6,977 |  49 kB | CVVHD or CVVH documented at entry time. No settings or continuous treatment intervals.                                                                             |
| [position](DECISIONS.md#po-position)                                           | nurseCare, respiratoryCharting, treatment                         |     177,361 | 0.5 MB | Charted positions and prone treatment entries. Missing documentation cannot establish a non-prone position.                                                        |
| [ecmo_mcs](DECISIONS.md#ec-ecmo_mcs)                                           | treatment, note, nurseAssessment                                  |       4,344 |  34 kB | IABP and one HeartMate II hospitalization. Device settings are unavailable.                                                                                        |
| [microbiology_nonculture](DECISIONS.md#mn-microbiology_nonculture)             | —                                                                 |           — |      — | eICU lacks the PCR results required by CLIF 2.1.                                                                                                                   |
| [patient_procedures](DECISIONS.md#pp-patient_procedures)                       | —                                                                 |           — |      — | eICU lacks procedure codes and billing times.                                                                                                                      |

## Validation

The December 16 build from staged Parquet passed the
[project validator](clif_etl/validate.py) with **0 errors and 143 warnings**.
Counts refer to findings. A single warning can cover many rows. Check each
`clif_<table>_validation.csv` for the affected fields and counts. Passing schema
checks does not establish clinical validity.

| Warning                         | Findings | What to check                                                            |
| ------------------------------- | -------: | ------------------------------------------------------------------------ |
| Outside a plausible range       |       82 | Charted values and units, especially infusion rates                      |
| Required field partly missing   |       27 | Sparse charting, missing doses or routes                                 |
| Required field entirely missing |       15 | Fields eICU cannot supply, including birth dates and device settings     |
| Outside the hospitalization     |       14 | Collection, charting and order times, often before admission             |
| Repeated composite key          |        3 | Multiple measurements, specimens or sources in vitals, cultures and labs |
| End before start                |        2 | 13 hospital and 2 unit stays with reversed source times                  |

<details>
<summary>Earlier clifpy 2.1.0 assessment · 39 errors</summary>

The separate
[clifpy](https://github.com/Common-Longitudinal-ICU-data-Format/clifpy)
`run_full_dqa` assessment used different error criteria. The pipeline uses
[vendored schemas and rules](clif_etl/schemas/clif_2.1/). It does not run that
assessment during a build.

- **26** category columns lacked at least one permissible value.
- **8** required columns were at least 50% null, including tracheostomy status,
  birth date, present-on-admission status, culture times and device settings.
- **1** column, `ecmo_mcs.fdO2`, was present but missed after lowercasing.
- **3** infusion rate groups exceeded clifpy ranges in over 10% of rows. These
  were ketamine and pentobarbital in mg/hr and propofol in mg/kg/hr.
- **1** timing check flagged 22.4% of culture collections outside the
  hospitalization, mostly before admission.

</details>

<details>
<summary>CLIF-TableOne compatibility · December 9, 2026 sample</summary>

For
[CLIF-TableOne](https://github.com/Common-Longitudinal-ICU-data-Format/CLIF-TableOne),
set `"clif_version": "2.1"` and `"timezone": "Etc/GMT+6"` in
`config/config.json`. Use `--no-ward` because eICU has no ward cohort.

On a one-in-seven patient sample, commits `a90950c` and `a8e7f1d` completed
partial validation, the critically ill Table One with SOFA and the ECDFs. Commit
`bf2c321` dropped `mode_name` and failed during SOFA. Sepsis (ASE) rows were
absent because clifpy failed on a batch without blood cultures.

</details>

<details>
<summary>Project history and source material</summary>

The earlier eICU-CLIF project supplied mapping CSVs, output files and an audit.
Its 52 errors and 387 warnings apply to that earlier conversion. We checked
mappings individually against CLIF 2.1. The audit informed G-8, A-2, A-3, V-6,
L-6, RS-13, DX-9, MB-6 and MB-7. T-3 and CR-7 explain why we avoided assigning
readmission intervals or inferring a CRRT mode from fluid volumes.

The [decision log](DECISIONS.md) records the project owner's December 1 and 3
approvals and later amendments. Consult the
[eICU documentation](https://eicu-crd.mit.edu/) and
[CLIF dictionary](https://clif-icu.com/data-dictionary/data-dictionary-2.1.0) for
source and target definitions.

</details>
