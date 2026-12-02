# Decision log

This file records every design and mapping choice in the eICU-CRD v2.0 → CLIF 2.1 conversion: what was decided, why, and what else was considered. Mapping YAMLs and code cite the decision IDs (e.g. `V-3`). Add a new entry, or amend an existing one, whenever a choice is made or changed.

**Status:** *Approved* means confirmed by the project owner. *Adopted* means made during implementation, documented here, and open to review. Figures are from the full eICU v2.0 data unless stated otherwise.

## G: General

**G-1 Target vocabulary (Adopted, 2026-12-01).** CLIF 2.1 as defined by clifpy's 2.1 schemas, which are vendored in `clif_etl/schemas/clif_2.1/` (clifpy commit `1abce93`, Apache-2.0). Category values use exactly the published case, e.g. `Skilled Nursing Facility (SNF)`. *Why:* clifpy is the consortium's validator, and the CLIF repository's main branch has moved on to v3.0. *Rejected:* the earlier eICU-CLIF attempt's lower snake_case values (`snf`, `white`, `dnr`), which are not CLIF 2.1 values.

**G-2 Output conformance (Adopted).** Every table has exactly its CLIF 2.1 columns, in schema order, with CLIF dtypes. IDs are strings and datetimes are UTC. Columns eICU cannot provide are typed nulls, and any column outside the schema is an error (`clif_etl/conform.py`).

**G-3 Validation on every run (Adopted).** Each table is checked against the vendored schema as soon as it is written: required columns, dtypes, permissible values, composite keys, lab reference units and clifpy's plausible ranges. Not-permissible values and wrong lab units are errors and fail the run. Missing required values and values outside clifpy's ranges are warnings.

**G-4 Prepared Parquet copies (Adopted).** The raw `.csv.gz` files are verified against `SHA256SUMS.txt` and converted once to typed Parquet in `data/parquet/` (4.2 GB, under 2 minutes). *Why:* re-reading 1.7 GB gzip files for each table is slow and memory-hungry.

**G-5 Deterministic choices (Adopted).** Wherever several source rows could supply one value, an explicit rule decides (e.g. the first informative unit stay, or the latest lab revision), never row order. Tests rebuild the output from reversed input and compare.

**G-6 Mappings live in YAML (Adopted).** Every key in `mappings/*.yaml` is read by the code, and unknown keys raise an error. Missing source values are mapped with the key `missing:`, because a YAML key written `null:` parses as an actual null key and was silently ignored.

**G-7 Dependencies (Adopted).** Polars ≥ 2.2 and PyYAML, locked in `uv.lock`. clifpy is not a dependency (it pins pandas and pulls in plotting and build tools); only its schema files are used.

## T: Identifiers and time

**T-1 Identifiers (Approved, 2026-12-01).**
- `patient_id` = `uniquepid` (139,367 patients).
- `hospitalization_id` = `patienthealthsystemstayid` (166,355 hospital stays).
- Each `patientunitstayid` (200,859 ICU stays) is one ADT row.

*Why:* CLIF hospitalizations are hospital encounters. Hospital-level fields agree across all unit stays of a health-system stay, so it is a clean key.

**T-2 One timeline per hospital stay (Approved).** Minutes since hospital admission = event offset − `hospitaladmitoffset`. *Why:* every eICU offset is relative to its own unit admission. Hospital length of stay agrees across all unit stays of every hospital stay (0 exceptions), so the conversion is exact.

**T-3 Calendar anchor (Approved, 2026-12-01).** The hospital admission is placed on 1 January of `hospitaldischargeyear`. *Consequence:* 15,343 patients have more than one hospital stay in the same year (36,886 stays), and those stays overlap. *Rejected:* stacking a patient's stays one after another, or spreading start dates across the year. eICU records no order or spacing between a patient's stays, so both would invent readmission intervals that look plausible but are false.

**T-4 Minute resolution (Adopted).** The admission clock time `hospitaladmittime24` is truncated to the minute. *Why:* eICU offsets are whole minutes, but 16% of these clock times carry seconds, which would leak into every derived timestamp. With truncation, 100% of hospital and unit admission and discharge clock times are reproduced exactly.

**T-5 Time zone (Approved, 2026-12-01).** Clock times are read as local time in `Etc/GMT+6` (fixed UTC−6) and stored in UTC, as CLIF requires. Decoding with the same zone recovers the eICU clock times; `US/Central` gives the same result before the March DST change. *Rejected:* labelling local times as UTC, as the earlier attempt did, which shifts every time of day when clifpy decodes it.

## P: patient

**P-1 Sex (Adopted).** Taken from the patient's first unit stay with `Male` or `Female`, or else the first non-missing value. `Other` (8 unit stays) and `Unknown` → `Unknown`, since CLIF 2.1 has no "Other".

**P-2 Race (Adopted).** eICU's `ethnicity` column holds one combined value. `Caucasian` → White, `African American` → Black or African American, `Asian` → Asian, `Native American` → American Indian or Alaska Native. `Hispanic`, `Other/Unknown` and missing → Unknown.

**P-3 Ethnicity (Approved, 2026-12-01).** `Hispanic` → Hispanic; everything else → Unknown. *Rejected:* treating a recorded race as Non-Hispanic, which the source does not state.

**P-4 Death (Adopted).** `death_dttm` = discharge time of a hospital stay with `hospitaldischargestatus = Expired`; 14,609 patients have one. eICU records in-hospital deaths only. Fourteen patients have two stays ending in death; the later time is used.

**P-5 Unavailable fields (Adopted).** `birth_date` is null. `language_category` = `Unknown or NA`, and `language_name` is null.

## H: hospitalization

**H-1 Source row (Adopted).** One row per hospital stay. Age and admit source come from the first unit stay (lowest `unitvisitnumber`).

**H-2 Age over 89 (Approved, 2026-12-01).** `"> 89"` → 90 (6,094 hospitalizations). 84 hospitalizations have no age.

**H-3 Admission type (Approved, 2026-12-01).** `Emergency Department` and `Chest Pain Center` → `ed`; `Direct Admit` → `direct`; `Other Hospital` → `osh`. Operating room, recovery and in-hospital sources, and missing values (25%), → `other`. Admissions whose first unit stay has APACHE `electivesurgery = 1` → `elective`. *Why:* those sources don't say how the hospital admission began. The earlier attempt's mapping (Operating Room → elective, ICU → facility) assumed too much.

**H-4 Discharge category (Approved, 2026-12-01).** `Home` → Home; `Skilled Nursing Facility` and `Nursing Home` → Skilled Nursing Facility (SNF), since CLIF 2.1 has no nursing-home category. `Rehabilitation` → Acute Inpatient Rehab Facility; `Other Hospital` → Acute Care Hospital; `Death` → Expired; `Other` and `Other External` → Other; missing → Missing.

**H-5 Source anomalies kept (Adopted).** Thirteen hospital stays end before they start in the source data. They are kept as recorded, and validation reports them.

## A: adt

**A-1 ICU stays only (Approved, 2026-12-01).** eICU records no ward, ED or OR stays. *Rejected for now:* inferring those segments from admit sources and discharge locations.

**A-2 Location and hospital type (Adopted).** `location_category` = `icu`. `location_type` comes from `unittype`, using the earlier attempt's mapping, which uses valid 2.1 values. `hospital_type` comes from `hospital.teachingstatus` (t → academic, f → community).

**A-3 Concurrent unit stays (Adopted).** 577 unit stays start in the same minute as another unit stay of the same hospitalization. They are kept, and validation reports them as duplicate keys.

## V: vitals

**V-1 Source (Adopted, 2026-12-01).** Charted vitals come from `nurseCharting`: values documented by nurses, or interfaced and validated by them. *Why:* they are the equivalent of the flowsheet vitals other CLIF sites use, and MIT-LCP's own `pivoted_vital` concept uses this source. `vitalPeriodic` is documented as unvalidated 5-minute medians of monitor data. *Trade-off:* charted heart rate exists for 91.9% of unit stays, versus 95.7% for `vitalPeriodic`. Both monitor tables are implemented but off by default (`monitor.<table>.enabled` in `mappings/vitals.yaml`); when enabled, their rows are labelled `vital_name = "<table>: <column>"`.

**V-2 Items (Adopted).**
- Heart Rate and Pulse → `heart_rate`.
- Respiratory Rate → `respiratory_rate`; O2 Saturation → `spo2`.
- Non-Invasive and Invasive BP systolic, diastolic and mean → `sbp`, `dbp`, `map`.
- `MAP (mmHg)` and `Arterial Line MAP (mmHg)` → `map`.
- Temperature (C) → `temp_c`.

`vital_name` is the eICU value name, or the label where the value name is just "Value".

**V-3 Temperature units (Adopted).**
- Celsius values are used.
- Fahrenheit duplicates the Celsius value at 99.99% of timestamps, so it is used only where no Celsius value was charted at the same time (346 timestamps), converted to Celsius.
- 23,942 values in the Celsius field lie between 90 and 110. Those are impossible in °C and normal in °F, so they are converted from Fahrenheit (`fahrenheit_between` in `mappings/vitals.yaml`). This cut temperatures outside clifpy's 25–44 °C range from 0.41% to 0.026%.

**V-4 Measurement site (Adopted).** Temperatures carry the temperature location charted at the same time, as written (e.g. `Oral`, `ORAL`, `Core`). Non-invasive BP gets `cuff`; invasive BP and arterial-line MAP get `arterial`. Everything else is null.

**V-5 No range filtering (Adopted).** Values are kept as charted; charted text that is not a plain number is dropped. Validation reports values outside clifpy's plausible ranges as warnings. *Why:* outlier handling is an analysis choice, and clifpy provides it. *Rejected:* MIT-LCP-style range filters inside the ETL.

**V-6 Height and weight (Adopted).** From the patient table, per unit stay. Admission height and weight are timed at unit admission, discharge weight at unit discharge. Values ≤ 0 mean "not recorded" and are dropped.

**V-7 Observation time (Adopted).** `recorded_dttm` = `nursingchartoffset`, the observation time, not `nursingchartentryoffset` (entry time).

**V-8 Duplicates (Adopted).** Repeated charting of the same item at the same time (201 of 104M stay/time/item keys) is not removed.

## L: labs

**L-1 Times (Adopted).**
- `lab_collect_dttm` = `labresultoffset`, which the eICU documentation defines as the time the sample was drawn.
- `lab_result_dttm` = `labresultrevisedoffset`, the time the (revised) value was entered, but never earlier than collection. In 4.8% of source rows (1.35M) the revision time precedes the draw.
- `lab_order_dttm` = the collection time, since eICU has no order time.

**L-2 Revisions (Adopted).** For each draw (stay, lab name, draw time), the latest revision is kept. A revision whose rows disagree on value, text or reported unit is dropped, and the latest consistent revision is used instead. 11,645 draws have no consistent revision. *Why:* this is the rule MIT-LCP's `pivoted_lab` concept uses; there is no way to tell which conflicting value is right.

**L-3 Values come from the reported result and unit (Adopted).** eICU keeps two values per result:
- `labresulttext`, the value as reported, in the reported unit `labmeasurenameinterface`;
- `labresult`, eICU's own conversion to a standard unit `labmeasurenamesystem`.

The two agree for 37 of the 43 mapped labs. Where they differ, eICU's conversion is inconsistent: ionized calcium reported as 1.41 mmol/L appears as 0.141, and many mmol/L values were left unconverted under a mg/dL label. So `lab_value_numeric` is the number in the reported text, converted with a per-lab table of accepted reported units and factors (`units` in `mappings/labs.yaml`). Rows with a reported unit not in the table are excluded: 38,317 of 27.9M source rows (0.14%), each excluded group with a stated reason. WBC and platelets accept any of their 45 equivalent spellings of 10^3/µL. `reference_unit` is clifpy's canonical reference unit (e.g. `mg/dl`, `10^3/ul`, `(no units)`).

**L-4 Unit conversions and corrections (Adopted).**
- Troponin I and T: ng/mL → ng/L (×1000).
- CRP: reported mg/dL ×10 → mg/L. With the reported unit known, all of eICU's "CRP" rows (labelled mg/dL but 31% reported in mg/L) and the high-sensitivity CRP rows map to `crp` (13,886 rows).
- Magnesium reported in mEq/L (13,418 rows): ×1.215 → mg/dL.
- Ionized calcium: mmol/L ×4.008 and mEq/L ×2.004 → mg/dL. Values reported as mg/dL but below 2.5 (impossible in mg/dL) are treated as mmol/L. The converted 1st–99th percentile is 3.1–6.2 mg/dL.
- Excluded as not plausible for the lab:
  - Total CO2 reported in mm(hg) (3,806 rows; pCO2 values)
  - paO2 with a blank unit (3,281; median 323 mmHg)
  - total calcium reported in mmol/L or blank (301; look like ionized calcium)
  - bicarbonate with a blank unit (107; median 40)
  - troponin I in mg/mL or blank (996)
  - other unit typos

**L-5 Differentials (Adopted).** `-polys`, `-lymphs`, `-monos`, `-eos` and `-basos` reported in % map to the `*_percent` categories. Those reported as counts (1000/uL, TH/uL, THOU/MM3) map to the `*_absolute` categories in 10^3/µL (about 1,500 rows). Blank, "10", "x 10" and "ug/l" units are ambiguous and excluded (about 29,000 rows, mostly basophils).

**L-6 Bicarbonate (Adopted).** Chemistry `bicarbonate`, `Total CO2` and blood-gas `HCO3` all map to `bicarbonate`, keeping their own `lab_name`. CLIF's `bicarbonate` category explicitly covers "CO2, HCO3".

**L-7 Order category (Adopted).** `lab_order_category` is the one CLIF's 2.1.1 vocabulary assigns to each `lab_category` (e.g. calcium_ionized → misc, bicarbonate → bmp), not a per-site choice.

**L-8 Blood gases are arterial (Adopted).** `pH`, `paO2`, `paCO2` and `O2 Sat (%)` (eICU lab type 7, ABG) map to the arterial categories. eICU records no specimen type.

**L-9 Values and specimen (Adopted).** `lab_value` is the reported result text (e.g. `<0.01`), in the reported unit. `lab_value_numeric` is its number converted to `reference_unit`; for censored results this is the bound (`<0.01` ng/mL → 10 ng/L). `lab_specimen_category` = `blood/plasma/serum` for all mapped labs.

**L-10 No range filtering (Adopted).** As V-5. Validation reports values outside clifpy's outlier ranges, which exist for 7 lab categories.

**L-11 Not mapped (Adopted).** These eICU labs have no CLIF 2.1 category and are excluded:
- Hct, RBC and RBC indices, RDW, MPV, bands, anion gap
- base excess/deficit, methemoglobin, carboxyhemoglobin
- CPK, BNP, lipids, lipase, amylase, thyroid tests
- drug levels; urine, CSF and body-fluid tests

The ventilator settings charted in the lab table (FiO2, PEEP, TV, Vent Rate, Pressure Support, Mode, Device) are kept for `respiratory_support`.

**L-12 Earlier mapping not reused wholesale (Adopted).** The earlier attempt's lab mapping was checked and corrected rather than copied:
- It mapped `bedside glucose` to `glucose` (not a CLIF category) and urine creatinine to serum `creatinine`.
- It referred to `INR`, `ferritin`, `procalcitonin` and `D-dimer`, which never matched an eICU lab name. INR, for one, is called `PT - INR`.
- It used non-2.1 categories and converted no units.

## CS: code_status

**CS-1 Source (Adopted, 2026-12-02).** Code status comes only from the `carePlanGeneral` group `Care Limitation`, an 11-item multi-select picklist: 243,234 rows from 183,928 unit stays of 134,874 patients. *Why:* a search of every text column of all 31 eICU tables finds code-status content only there. Related items record something else and are not used:
- end-of-life discussions: `carePlanEOL` (1,433 rows) and a note item (335);
- palliative-care and ethics consults: `treatment` 3,783, `diagnosis` 858;
- a health-care proxy (202), a "Terminal" prognosis (822), and a comfort goal for pain (1,880);
- the ordered protocol "End of life" (1,637 rows in 1,252 unit stays).

eICU has no ICD codes for DNR status or palliative care. *Rejected:* treating the "End of life" protocol as a comfort-measures order. Its content is undocumented, and in 700 of its 1,252 unit stays the Care Limitation list does not say comfort measures.

**CS-2 One snapshot per save (Adopted).** eCareManager writes the whole picklist at every save. The rows of one unit stay at one `cplitemoffset` are therefore one snapshot, and each snapshot is one candidate status (214,464 snapshots). Repeated items collapse. A snapshot holding both active and inactive items (`activeupondischarge`) contains two saves made in the same minute, and only the active items, the later save, are kept. This drops 643 rows from 452 snapshots, all the last of their unit stay; 122 snapshots lose an item and 41 change category (27 from DNR to Full). *Why:* none of the 30,536 superseded snapshots has an active item, and `cplgeneralid` does not order saves in time. *Rejected:* one row per item, as in the earlier attempt, which gives conflicting categories at 15,055 instants and can never yield `DNR/DNI`.

**CS-3 Category by precedence (Adopted).** The first matching rule in `mappings/code_status.yaml` gives the category:

| # | Snapshot contains | Category | Snapshots |
|---:|---|---|---:|
| 1 | Comfort measures only | `AND` | 4,812 |
| 2 | Do not resuscitate or No CPR, and No intubation | `DNR/DNI` | 6,689 |
| 3 | Do not resuscitate or No CPR | `DNR` | 26,200 |
| 4 | No intubation and a partial limitation | `Other` | 62 |
| 5 | No intubation | `DNI_only` | 659 |
| 6 | a partial limitation: No cardioversion, No vasopressors/inotropes, No augmentation of care | `Other` | 220 |
| 7 | Full therapy | `Full` | 175,811 |
| 8 | only No blood products, No blood draws or Advance directives | `Other` | 11 |

*Why:* a limitation ticked together with Full therapy (1,409 snapshots) is a new limitation with the Full therapy box left ticked. The previous save was usually Full therapy alone (843, against 253 with the limitation alone), and the next save drops Full therapy rather than the limitation (633 against 118). *Rejected:* `Other` for such mixed snapshots, which would report a different status.

**CS-4 Comfort measures → AND (Adopted).** *Why:* the CLIF 2.1 ETL guide says comfort-measures orders should map to allow natural death, and CLIF 3.0 moved "Comfort Measures Only" to the `AND` examples. *Conflict:* the 2.1.1 mCIDE CSV still lists it as an example of `Other`. Both values validate.

**CS-5 DNR (Adopted).** "Do not resuscitate" and "No CPR" both withhold CPR → `DNR`. With "No intubation" ticked as well → `DNR/DNI`. *Inference:* when "No intubation" is not ticked, intubation was not limited. *Rejected:* "No CPR" → `AND`, one of mCIDE's `AND` examples; in eICU it is one checkbox among the limitations.

**CS-6 DNI_only (Adopted).** "No intubation" without a CPR or comfort item → `DNI_only` (659 snapshots). If a partial limitation is also ticked → `Other` (62). *Why:* CLIF defines `DNI_only` as "perform CPR and other resuscitative measures", which a snapshot withholding cardioversion, vasopressors or escalation does not do. *Conflict:* the data dictionary's example table maps "Do Not Intubate" to `DNR/DNI`, which contradicts the category definitions.

**CS-7 Partial limitations and modifiers (Adopted).**
- No cardioversion, No vasopressors/inotropes and No augmentation of care, without a CPR, intubation or comfort item, → `Other`: a partial code, which CLIF 2.1 has no category for (220 snapshots). They also beat Full therapy. Next to DNR they only appear in the name.
- No blood products, No blood draws and Advance directives never change the category. On their own (11 snapshots), the status is `Other`. *Inference:* Full therapy was unticked without naming a status.

*Rejected:* No cardioversion → `DNR` (the earlier attempt) and No augmentation of care → `DNR`; neither withholds CPR.

**CS-8 code_status_name (Adopted).** The snapshot's distinct items in the YAML's fixed order, joined with `"; "`: 250 distinct names.

**CS-9 Start time (Adopted).** `start_dttm` is the save time (`cplitemoffset`) on the hospitalization timeline; eICU has no separate order or effective time. Rows outside the hospital stay are kept as recorded: 3,085 rows before admission (286 by more than 24 h) and 528 after discharge (10 by more than 24 h).

**CS-10 One timeline per hospitalization (Adopted).** The snapshots of all unit stays of a hospitalization form one sequence. When two unit stays save in the same hospital minute (27 minutes, 2 with different items), the later unit stay's snapshot is kept: highest `unitvisitnumber`, then `patientunitstayid`. *Inference:* the later stay holds the current, carried-forward care plan.

**CS-11 Changes only (Adopted).** A snapshot identical to the previous one of its hospitalization is dropped: 22,930 copies that eCareManager carries into the next unit stay, and 5,277 re-saves. 2,563 rows that change only the name (e.g. `Do not resuscitate` → `Do not resuscitate; No CPR`) are kept. *Why:* CLIF's `start_dttm` is when a status was initiated, and 97.2% of following unit stays open with a copy of the previous stay's last snapshot. *Rejected:* every save as a row; de-duplicating on the category alone, which loses those 2,563 changes.

**CS-12 activeupondischarge (Adopted).** Used only for the same-minute rule of CS-2. It marks the snapshot in effect when the patient left the unit and adds nothing else. The last snapshot is inactive in 3,882 final unit stays, 3,832 of which went on to another hospital unit. *Inference:* their care plan was carried to a unit outside eICU-CRD, so their last status is kept and not ended.

**CS-13 Several hospitalizations per patient (Adopted; for the project owner to confirm).** All rows are kept, changes are computed per hospitalization, and identical rows from two hospitalizations of one patient are merged (9 rows). *Consequence:* `code_status` has no `hospitalization_id`, and on the T-3 calendar a patient's same-year hospitalizations overlap.
- The rows of overlapping hospitalizations interleave for 14,539 patients (42,094 rows).
- For 4,105 hospitalizations (2,984 patients), a patient-level as-of lookup returns another hospitalization's status after the hospitalization's own first row.

Analyses that attribute code status to a hospitalization should exclude patients whose `clif_hospitalization` intervals overlap. *Rejected:* dropping these patients, who are selected by having limitations; computing changes over a patient's pooled rows, which drops a hospitalization's first status when another hospitalization charted the same status just before.

**CS-14 Coverage and unused categories (Adopted).** The ETL guide's inpatient filter removes nothing, since every eICU unit stay is an ICU stay in ADT. 5,991 hospitalizations (4,493 patients) have no Care Limitation charting and get no rows. No `Presume Full` is invented. `DNAR`, `UDNR` and `DNAR/DNI` have no eICU equivalent.

**CS-15 Earlier mapping not reused (Adopted).** Its entry `Do Not resuscitate` never matched the source value `Do not resuscitate`, so all 35,679 DNR rows came out as `other`. It also mapped No cardioversion to `dnr`, missed No blood draws, used snake-case values, and mapped item by item.

*Output:* 186,221 rows for 134,874 patients: `Full` 152,186; `DNR` 22,973; `DNR/DNI` 5,739; `AND` 4,476; `DNI_only` 577; `Other` 270.
