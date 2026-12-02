# Conversion plan: eICU-CRD v2.0 → CLIF 2.1

This plan covers all 18 CLIF 2.1 tables defined in clifpy's 2.1 schemas. It records, per table, the eICU sources, the approach, and the pitfalls seen in the earlier eICU-CLIF attempt. Source figures were measured on the full eICU v2.0 download (2026-12-01).

## Principles

These come from a review of the sibling CLIF-AmsterdamUMCdb pipeline and from the earlier eICU-CLIF attempt's own validation, which reported 52 errors and 387 warnings:

1. **Conform to the CLIF 2.1 schema exactly.** Every output has exactly the clifpy 2.1 columns, in order, with CLIF dtypes; IDs are strings and datetimes are UTC (`clif_etl/conform.py`). Category values must be the clifpy 2.1 permissible values, in their exact case (e.g. `Skilled Nursing Facility (SNF)`, not `snf`).
2. **Validate on every run** against the vendored clifpy 2.1 schemas (`clif_etl/validate.py`). Any not-permissible value is an error.
3. **Make choices deterministic.** When several source rows can fill one value, use an explicit precedence, never row order.
4. **Keep the meaning of missing values.** Keep zeros and recorded negatives where they carry meaning, and never invent a category for a missing value without saying so in the mapping YAML.
5. **Read every unit.** Parse units from the source (e.g. infusion drug names) rather than leaving `*_unit` columns empty.
6. **Use YAML for mappings, code for logic.** Every YAML key is read by the code; unknown keys raise an error.
7. **Test each table** against small synthetic fixtures, and re-check row counts and distributions on the real data before marking it done.

## Decisions

All design and mapping choices, with their rationale, alternatives and status, are recorded in [DECISIONS.md](DECISIONS.md). On 2026-12-01 the project owner approved the defaults for the open questions:
- calendar anchor
- time zone
- ethnicity
- age over 89
- admission type
- ICU-only ADT
- Nursing Home → SNF

## Tables

Status: **done** = implemented, tested and validated on the full data.

| # | CLIF table | Status | eICU sources | Approach and notes |
|---:|---|---|---|---|
| 1 | `patient` | **done** | `patient` | 139,367 patients. Sex and race come from the first informative unit stay. `death_dttm` = discharge time of a hospital stay ending in death (in-hospital deaths only; 14,609 patients). `birth_date` and language are not available. 14 patients have two hospital stays that both end in death. |
| 2 | `hospitalization` | **done** | `patient`, `apachePredVar` | 166,355 hospital stays. Age and admit source come from the first unit stay. 13 stays have discharge before admission in the source; 84 have no age. |
| 3 | `adt` | **done** | `patient`, `hospital` | 200,859 ICU unit stays; `location_type` from `unittype`, `hospital_type` from `teachingstatus`. 577 extra unit stays share a start minute with another stay of the same hospitalization; they are kept and flagged by validation. |
| 4 | `vitals` | **done** | `nurseCharting`, `patient` (`vitalPeriodic`/`vitalAperiodic` optional, off) | 105.8M rows covering 165,947 hospitalizations. Charted vitals, not unvalidated monitor data (V-1). Celsius preferred; Fahrenheit-only readings and Fahrenheit values in the Celsius field are converted (V-3). No range filtering; out-of-range values are reported (V-5). |
| 5 | `labs` | **done** | `lab` | 27.7M rows, 46 CLIF categories, 164,708 hospitalizations. Values come from the reported result and unit, not eICU's inconsistent conversions (L-3); latest consistent revision per draw (L-2); unit corrections for ionized calcium, magnesium, CRP and troponin (L-4); differentials split into percent and absolute (L-5). |
| 6 | `medication_admin_continuous` | next | `infusionDrug` (4.8M rows; 99.7% of drug names carry a unit, e.g. `Norepinephrine (mcg/min)`) | Parse the unit from the drug name into `med_dose_unit`, then use `drugrate` as the dose. Many rows are `ml/hr` volume rates, which cannot be converted without the concentration. The earlier attempt left 67% of units empty and had out-of-range epinephrine/ketamine doses. Reuse `infusion_mapping_reference.csv`. |
| 7 | `medication_admin_intermittent` | planned | `medication` (7.3M orders; 77% of `dosage` values parse as number + unit; 205k cancelled) | Drop cancelled orders. Parse dose and unit; normalise `routeadmin` (874 spellings). These are orders, not administrations, so document the MAR approximation. The earlier attempt had 100% missing units and 14% duplicate keys. Reuse `medication_intermittent_mapping_reference.csv`. |
| 8 | `respiratory_support` | planned | `respiratoryCharting` (20.2M; plus the ventilator settings charted in `lab`: FiO2, PEEP, TV, Vent Rate …; FiO2, PEEP, Tidal Volume (set), Vent Rate, Pressure Support, Plateau, O2 Device, LPM O2 …), `respiratoryCare`, `nurseCharting` (O2 Admin Device, O2 L/%) | Pivot to one row per timestamp with explicit precedence between labels (e.g. `FiO2` vs `FIO2 (%)`). Device and mode come from charted values. The earlier attempt left most observed columns empty (`peep_obs` 100%). Reuse the four `respiratory_support_*` mapping CSVs. |
| 9 | `patient_assessments` | planned | `nurseCharting` (Glasgow coma score 11.5M, Sedation Scale/Score/Goal 3.5M, Pain Score/Goal 3.3M, Delirium Scale/Score 0.6M, Best Motor/Verbal Response), `physicalExam`, `nurseAssessment` | Map label + scale to the CLIF category (GCS components/total, RASS, CAM-ICU, pain scales). Separate scores from goals. The earlier attempt had 15.6% duplicate keys. Reuse `patient_assessments_mapping_reference.csv`. |
| 10 | `code_status` | **done** | `carePlanGeneral` where `cplgroup = 'Care Limitation'` | 186,221 rows for 134,874 patients. Each care-plan save is one snapshot of the picklist (CS-2); the category comes from ordered rules, so a limitation beats a Full therapy box left ticked (CS-3 … CS-7); only changes are kept (CS-11). See CS-1 … CS-15. |
| 11 | `hospital_diagnosis` | planned | `diagnosis` (2.7M; 80% of codes are ICD-9 + ICD-10 pairs, e.g. `518.81, J96.00`), `admissionDx` (APACHE) | Split code pairs, tag the format (`ICD9CM`/`ICD10CM`), and set `diagnosis_primary` from `diagnosispriority`. Present-on-admission is not available. The earlier attempt had 12.7% missing codes. |
| 12 | `microbiology_culture` | planned | `microLab` (17k rows, 20 sites, 42 organisms) | Map `culturesite` → fluid/method and `organism` → organism category/group. Reuse the earlier organism, fluid and group mappings; they had 18% unmapped organisms. |
| 13 | `microbiology_susceptibility` | planned | `microLab` (47 antibiotics, `sensitivitylevel`) | Reuse `microbiology_susceptibility_mapping_reference.csv`, which left 54% of antimicrobials unmapped. |
| 14 | `microbiology_nonculture` | assess | `lab` (e.g. PCR or antigen tests, if present) | Check `labname` for non-culture tests; possibly not available. |
| 15 | `crrt_therapy` | planned | `treatment` (40k dialysis/CRRT rows), `intakeOutput` (dialysis cells) | Mode from treatment strings (CVVH/CVVHD/CVVHDF/SCUF patterns, separate from intermittent HD). Flows are probably not available. |
| 16 | `position` | planned | `treatment` (397 "prone position" rows) | Only prone episodes can be recorded, as presence. The earlier attempt left this table empty. |
| 17 | `ecmo_mcs` | planned | `treatment` (4,891 IABP rows; 0 ECMO rows) | IABP presence only. |
| 18 | `patient_procedures` | assess | `treatment` (procedure-like strings, no CPT/ICD-10-PCS codes) | CLIF requires coded procedures. Either map selected treatments to codes or leave the table empty and say so. |

## Earlier eICU-CLIF attempt

The earlier attempt contains no conversion code. It has the CLIF outputs (demo and full), about 25 mapping CSVs in `archive/Mappings 2/` and `mappings/to_validate/`, and a CLIF "Table One" run with data-quality reports (`Table One Output/output/final/validation/`).

- **Mapping CSVs** are reused case by case. Their category values are lower snake case (`white`, `snf`, `dnr`) and must be converted to the CLIF 2.1 values before use. Each reused mapping is copied into `mappings/<table>.yaml`, noting where it came from.
- **What it got wrong:** every admission was on 1 January, its datetimes were local times labelled UTC (so clock times shift when decoded), IDs were integers, `death_dttm` was empty, dose units were missing, there were duplicate rows, and `position` was left empty.
