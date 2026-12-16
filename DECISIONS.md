# Decision log

This file records every design and mapping choice in the eICU-CRD v2.0 → CLIF 2.1
conversion: what was decided, why, and what else was considered. Mapping YAMLs
and code cite the decision IDs (e.g. `V-3`). Add a new entry, or amend an
existing one, whenever a choice is made or changed.

**Status:** _Approved_ means confirmed by the project owner. _Adopted_ means made
during implementation, documented here, and open to review. Figures are from the
full eICU v2.0 data unless stated otherwise.

## Key Decisions

These are the decisions that most affect how the output can be analysed, most
important first. Each gives the decision and its main consequence. Under _Open_,
it gives a problem found in a review on 2026-12-04, for the project owner to
decide. The entries cited remain the record; update this summary when they
change. Figures are from the output and prepared copies of the full data as of
that review.

**Synthetic calendar: T-3 (Approved), P-4 (Adopted).** Every hospitalization
starts on 1 January of its discharge year. _Consequence:_ elapsed times within a
stay are exact (T-2), but calendar dates are synthetic and the time between a
patient's stays is unknown. 15,343 patients have more than one stay in a year,
and the stays of 15,090 of them overlap. _Open:_ `death_dttm` belongs to the
patient, so it can fall inside or before their other stays. 1,708
hospitalizations that did not end in death end after the patient's death: 1,644
were under way at the death, and 64 start after it (59 in the same year, an
effect of T-3, and 5 in a later discharge year, a source anomaly). A rule such as
"died between admission and discharge" counts the 1,644 as deaths. For the 14
patients with two fatal stays, P-4's "later time" is later only on the synthetic
calendar. Only `discharge_category` `Expired` reliably marks the stay that ended
in death.

**Admission type: H-3 (Approved).** Emergency department, direct and
outside-hospital admissions map to `ed`, `direct` and `osh`. Operating-room,
in-hospital and missing sources map to `other`. APACHE `electivesurgery = 1` on
the first unit stay then makes the admission `elective`, whatever its source
(`elective_surgery_overrides` in `mappings/hospitalization.yaml`). _Consequence:_
`other` holds 35.4% of hospitalizations. Most of them (36,354, or 21.9% of all
hospitalizations) have no admit source. CLIF 2.1 has no unknown value, and only a
null `admission_type_name` tells these apart. _Open:_ the override replaces
sources that already say how the admission began: 1,728 admissions recorded as
Emergency Department (1,085), Direct Admit (552), Other Hospital (82) or Chest
Pain Center (9) are `elective`. APACHE's flag concerns the surgery before the ICU
admission, not how the patient came to the hospital, and H-3 defines the category
by how the hospital admission began. Applying the override only to stays
otherwise mapped to `other` would follow that reasoning.

**Zero-length unit stays dropped: A-3 (Approved).** The 1,211 unit stays that end
in the minute they start are dropped, as the ETL guide asks. _Consequence:_ 71
hospitalizations have no ADT row, so ICU cohorts drawn from ADT leave them out,
while their rows in other tables remain. _Open:_ the reason given, that such a
stay adds no ICU time, does not hold for many of them. 385 of the 1,211 have
bedside-monitor vitals (`vitalPeriodic`) more than an hour after unit admission,
the last a median 14.8 hours in (p90 46 hours). Of the 71 stays that were their
hospitalization's only one, 47 have nurse charting and 9 have monitor vitals more
than an hour after unit admission. _Inference:_ those stays lasted hours, and
eICU's discharge offset for them is wrong.

**Step-down time counted as ICU time: A-4, A-5 (Approved).** The 25,239
"stepdown/other" unit stays (5.3% of ICU time) stay `location_category` `icu`,
and A-5 merges 17,845 of them into the stay before. _Consequence:_ ICU length of
stay and ICU-free days include step-down time, and are longer than ICU stays
measured per eICU unit stay. No ADT row shows a step-down. _Open:_ A-4 rejects
`stepdown` because `location_type` would be null. clifpy 2.1 does require
`location_type` and lists only ICU types, but G-3 reports a missing required
value as a warning, so `stepdown` rows would cost a warning, not a failed run.

**Race and ethnicity: P-2 (Adopted), P-3 (Approved).** eICU records both in one
field. Ethnicity is `Hispanic` (3.8% of patients) or `Unknown` (96.2%), never
`Non-Hispanic`, and Hispanic patients have race `Unknown`, which covers 9.7% of
patients in all. _Consequence:_ ethnicity is close to unusable for adjustment,
and eICU stands apart in race and ethnicity comparisons pooled across CLIF sites.

Also of note:

- **Target version: G-1 (Adopted).** CLIF 2.1, although the CLIF repository's
  main branch has moved to 3.0. Use with 3.0 tools will need a migration.
- **Validation: G-3, G-7 (Adopted).** The checks are this project's own
  (`clif_etl/validate.py`), run against clifpy's schema files and its composite
  keys and ranges. clifpy itself is not run. Its assessment reports errors on the
  full output that are expected; the README lists them.
- **Patients under 18 kept: H-6 (Approved).** 476 hospitalizations (437 patients)
  under 18, including 18 at age 0, are kept against the ETL guide. Code that
  assumes adults must filter on `age_at_admission`.

## Open release decisions

- **Lab value standardization (L-9).** The numeric field is already converted
  to the CLIF reference unit. The reported text keeps the source magnitude,
  which differs from the numeric magnitude in 359,366 final rows. The proposed
  change would convert the text to the reference unit and preserve inequality
  signs. Raw text and source units would need separate provenance if retained.
- **Use of proxy tables (MI-2, DX-1, DX-6).** The current build exports eICU
  pharmacy order and dispensing records under the CLIF intermittent
  administration table name, and ICU problem-list codes under the CLIF
  hospital diagnosis table name. Whether a strict CLIF export should exclude
  these tables and offer the proxy products separately is open.

## G: General

**G-1 Target vocabulary (Adopted, 2026-12-01).** CLIF 2.1 as defined by clifpy's
2.1 schemas, which are vendored in `clif_etl/schemas/clif_2.1/` (clifpy commit
`1abce93`, Apache-2.0). Category values use exactly the published case, e.g.
`Skilled Nursing Facility (SNF)`. _Why:_ clifpy is the consortium's validator,
and the CLIF repository's main branch has moved on to v3.0. _Rejected:_ the
earlier eICU-CLIF attempt's lower snake_case values (`snf`, `white`, `dnr`),
which are not CLIF 2.1 values.

**G-2 Output conformance (Adopted).** Every table has exactly its CLIF 2.1
columns, in schema order, with CLIF dtypes. IDs are strings and datetimes are
UTC. Columns eICU cannot provide are typed nulls, and any column outside the
schema is an error (`clif_etl/conform.py`).

**G-3 Validation on every run (Adopted; amended 2026-12-02 and 2026-12-08).**
Each table is checked as soon as it is written, against the vendored schema and
two vendored clifpy rule files, `validation_rules.yaml` and
`outlier_config.yaml`:

- required columns, dtypes, permissible values and lab reference units;
- composite keys: the schema's, and clifpy's key for the table;
- clifpy's plausible ranges, by category and, for medication doses, by category
  and unit, matched in lower case as clifpy's assessment matches them;
- end times before start times (`admission_dttm`/`discharge_dttm`,
  `in_dttm`/`out_dttm`, and the lab and culture order, collection and result
  times);
- times outside the hospitalization, from `admission_dttm` to `discharge_dttm`,
  for the time columns clifpy checks, when the output holds the hospitalization
  table.

Missing required columns, wrong dtypes, not-permissible values and wrong lab
units are errors and fail the run. The other findings are warnings, because
values are kept as recorded. A warning notes when more than 10% of the rows
checked are affected, which clifpy's assessment reports as an error. _Why the
time check:_ H-5 promised that validation reports stays that end before they
start, and until the first amendment it did not. _Why the second amendment:_ the
schemas declare keys only for patient, hospitalization and adt, and declare
ranges only for vitals and some labs, so validation missed duplicate keys,
implausible values and out-of-stay times that clifpy reports.

**G-4 Prepared Parquet copies (Adopted).** The raw `.csv.gz` files are verified
against `SHA256SUMS.txt` and converted once to typed Parquet in `data/parquet/`
(4.2 GB, under 2 minutes). _Why:_ re-reading 1.7 GB gzip files for each table is
slow and memory-hungry.

**G-5 Deterministic choices (Adopted).** Wherever several source rows could
supply one value, an explicit rule decides (e.g. the first informative unit stay,
or the latest lab revision), never row order. Tests rebuild the output from
reversed input and compare.

**G-6 Mappings live in YAML (Adopted).** Every key in `mappings/*.yaml` is read
by the code, and unknown keys raise an error. Missing source values are mapped
with the key `missing:`, because a YAML key written `null:` parses as an actual
null key and was silently ignored.

**G-7 Dependencies (Adopted).** Polars ≥ 2.2 and PyYAML, locked in `uv.lock`.
clifpy is not a dependency (it pins pandas and pulls in plotting and build
tools); only its schema files are used.

**G-8 Empty text is missing (Adopted, 2026-12-02).** eICU quotes empty fields, so
the prepared Parquet holds a missing text value as an empty string, not a null.
Empty or all-blank text is read as missing wherever a text is mapped or copied:
by every YAML value map, whose `missing:` value then applies; by the patient's
sex and race/ethnicity and the hospitalization's admit source and discharge
location; by lab result texts; and by the temperature site. _Before this fix:_
42,628 `admission_type_name`, 1,697 `discharge_name`, 1,733 `race_name` and
`ethnicity_name`, 98 `sex_name`, 159 `lab_value` and 6 `meas_site_name` values
were empty strings, and the 1,697 hospitalizations without a discharge location
were `Other` instead of `Missing` (H-4). No output now holds an empty string.
_Found by:_ the audit of the earlier eICU–CLIF attempt
(`eICU_CLIF_audit_report.md`), whose NULL counts revealed the difference.

**G-9 Reproducible files (Adopted, 2026-12-03).** The same prepared input gives
byte-identical output files, at any thread count, with one Polars version. Polars
2.2 runs queries on its streaming engine, which processes batches in parallel.
The order of joined and grouped rows, the batch sizes, and the order in which
partial float sums are added change with the thread count and from run to run.
Values never depended on that order (G-5), but the files did. So:

- Every table is sorted before it is written: by its key where the key is unique,
  and `vitals` and `labs`, whose rows can share a key, by the key and then every
  other column. Identical rows are the only ones that could tie, and they are
  then dropped (`sort_distinct` in `transformers/base.py`; V-8, L-13).
- Parquet files are written in row groups of 512² rows, not in the engine's
  batches. This applies to the CLIF outputs and to the prepared copies.
- Summaries list values with equal counts by value, so the same values make the
  200-value cut. Numeric means are taken over one contiguous chunk of the column.
  Validation reports list tied not-permissible values by value, and wrong lab
  units by category and unit.

_Before this fix:_ runs of the full data at 4 and 15 threads gave the same rows,
but `vitals` and `labs` came out in different orders and up to 13 of the 16
tables as different files. Summaries listed different `code_status_name`,
`med_route_name` and `meas_site_name` values among those tied at the cut. Means
differed in their last bits, which the four printed decimals hide except at a
rounding boundary. _After:_ three runs at 4 and 15 threads gave identical files,
all 48 of them, with the same rows as before; only `vitals` and `labs` changed
order. _Cost:_ sorting `vitals` and `labs` lengthens a full run from 29 to 36
seconds and raises its peak memory from 10.2 to 13.1 GB (maximum resident set
size, `POLARS_MAX_THREADS=4`). _Not covered:_ the manifest's `prepared_at` and
the log times. Prepared copies made before this fix hold the same rows;
`prepare --force` rewrites them in the new layout. _Amended 2026-12-03:_ exact
duplicate rows of `vitals` and `labs` are now dropped in the same pass (V-8,
L-13). Runs at 4 and 15 threads again gave identical files, all 48 of them.

## T: Identifiers and time

**T-1 Identifiers (Approved, 2026-12-01).**

- `patient_id` = `uniquepid` (139,367 patients).
- `hospitalization_id` = `patienthealthsystemstayid` (166,355 hospital stays).
- ADT rows come from the 200,859 ICU unit stays (`patientunitstayid`). The 1,211
  zero-length unit stays are dropped (A-3), and a unit stay that starts when the
  previous one ends, in the same location, is merged into it (20,699 stays; A-5).
  That leaves 178,949 rows (amended 2026-12-03).

_Why:_ CLIF hospitalizations are hospital encounters. Hospital-level fields agree
across all unit stays of a health-system stay, so it is a clean key.

**T-2 One timeline per hospital stay (Approved).** Minutes since hospital
admission = event offset − `hospitaladmitoffset`. _Why:_ every eICU offset is
relative to its own unit admission. Hospital length of stay agrees across all
unit stays of every hospital stay (0 exceptions), so the conversion is exact.

**T-3 Calendar anchor (Approved, 2026-12-01).** The hospital admission is placed
on 1 January of `hospitaldischargeyear`. _Consequence:_ 15,343 patients have more
than one hospital stay in the same year (36,886 stays), and those stays overlap.
_Rejected:_ stacking a patient's stays one after another, or spreading start
dates across the year. eICU records no order or spacing between a patient's
stays, so both would invent readmission intervals that look plausible but are
false.

**T-4 Minute resolution (Adopted).** The admission clock time
`hospitaladmittime24` is truncated to the minute. _Why:_ eICU offsets are whole
minutes, but 16% of these clock times carry seconds, which would leak into every
derived timestamp. With truncation, 100% of hospital and unit admission and
discharge clock times are reproduced exactly.

**T-5 Time zone (Approved, 2026-12-01).** Clock times are read as local time in
`Etc/GMT+6` (fixed UTC−6) and stored in UTC, as CLIF requires. Decoding with the
same zone recovers the eICU clock times; `US/Central` gives the same result
before the March DST change. _Rejected:_ labelling local times as UTC, as the
earlier attempt did, which shifts every time of day when clifpy decodes it.

## P: patient

**P-1 Sex (Adopted).** Taken from the patient's first unit stay with `Male` or
`Female`, or else the first non-missing value. `Other` (8 unit stays) and
`Unknown` → `Unknown`, since CLIF 2.1 has no "Other".

**P-2 Race (Adopted).** eICU's `ethnicity` column holds one combined value.
`Caucasian` → White, `African American` → Black or African American, `Asian` →
Asian, `Native American` → American Indian or Alaska Native. `Hispanic`,
`Other/Unknown` and missing → Unknown.

**P-3 Ethnicity (Approved, 2026-12-01).** `Hispanic` → Hispanic; everything else
→ Unknown. _Rejected:_ treating a recorded race as Non-Hispanic, which the source
does not state.

**P-4 Death (Adopted).** `death_dttm` = discharge time of a hospital stay with
`hospitaldischargestatus = Expired`; 14,609 patients have one. eICU records
in-hospital deaths only. Fourteen patients have two stays ending in death; the
later time is used.

**P-5 Unavailable fields (Adopted).** `birth_date` is null. `language_category` =
`Unknown or NA`, and `language_name` is null.

## H: hospitalization

**H-1 Source row (Adopted).** One row per hospital stay. Age and admit source
come from the first unit stay (lowest `unitvisitnumber`).

**H-2 Age over 89 (Approved, 2026-12-01).** `"> 89"` → 90 (6,094
hospitalizations). 84 hospitalizations have no age.

**H-3 Admission type (Approved, 2026-12-01).** `Emergency Department` and
`Chest Pain Center` → `ed`; `Direct Admit` → `direct`; `Other Hospital` → `osh`.
Operating room, recovery and in-hospital sources, and missing values (25%), →
`other`. Admissions whose first unit stay has APACHE `electivesurgery = 1` →
`elective`. _Why:_ those sources don't say how the hospital admission began. The
earlier attempt's mapping (Operating Room → elective, ICU → facility) assumed too
much.

**H-4 Discharge category (Approved, 2026-12-01).** `Home` → Home;
`Skilled Nursing Facility` and `Nursing Home` → Skilled Nursing Facility (SNF),
since CLIF 2.1 has no nursing-home category. `Rehabilitation` → Acute Inpatient
Rehab Facility; `Other Hospital` → Acute Care Hospital; `Death` → Expired;
`Other` and `Other External` → Other; missing → Missing. _Correction
(2026-12-02):_ the 1,697 hospitalizations with an empty discharge location had
been `Other`, because the empty string was not read as missing; they are now
`Missing` (G-8), and `Other` holds 14,388.

eICU's hospital discharge field has no explicit LTACH value. In
`carePlanGeneral`, "Long term care facility" is a proposed destination, with
987 entries across 285 hospitalizations. Recorded hospital dispositions
include skilled nursing (86), rehabilitation (79), death (28), other hospital
(25) and home (23). The plan leaves the LTACH category unsupported.

**H-5 Source anomalies kept (Adopted).** Thirteen hospital stays end before they
start in the source data. They are kept as recorded, and validation reports them
as `end_before_start` warnings (G-3).

- 2,468 unit stays, in 2,449 hospitalizations (1.5%), end after their hospital
  discharge in the source: a median 21 minutes later, 73% within an hour, p90 189
  minutes. They are kept as recorded as well.
- _Checked against the audit of the earlier attempt (2026-12-02):_ its error 7, a
  discharge bug, put 28.9% of that attempt's hospitalizations before their last
  ICU discharge and 5.65% of its vitals rows after discharge. Here the 1.5% above
  are the source's own, and 0.040% of vitals rows and 0.053% of lab rows fall
  after discharge.

**H-6 Patients under 18 are kept (Approved, 2026-12-03).** 476 hospitalizations,
of 437 patients, have an `age_at_admission` under 18: 355 are aged 15–17, and 18
are aged 0. The ETL guide drops encounters under 18 or over 120 years
(hospitalization, step 4). The project owner decided to keep them and to note it
here.

- These hospitalizations hold 480 ADT, 175,912 vitals, 40,639 lab, 40,721
  assessment, 11,605 respiratory support, 3,163 continuous and 1,912 intermittent
  medication, and 1,596 diagnosis rows. `code_status` holds 471 rows for these
  patients.
- _To apply the guide's rule:_ drop the hospitalizations with
  `age_at_admission < 18`, and drop the other tables' rows by
  `hospitalization_id`. That leaves 425 of the 437 patients with no
  hospitalization.
- No hospitalization is over 120. The 84 hospitalizations without an age (H-2)
  are kept.

## A: adt

**A-1 ICU stays only (Approved, 2026-12-01).** eICU records no ward, ED or OR
stays. _Rejected for now:_ inferring those segments from admit sources and
discharge locations.

**A-2 Location and hospital type (Adopted; Neuro ICU amended 2026-12-02 and
approved 2026-12-03).** `location_category` = `icu`. `location_type` comes from
`unittype`: Med-Surg ICU → `general_icu`, MICU → `medical_icu`, Cardiac ICU →
`cardiac_icu`, SICU → `surgical_icu`, CCU-CTICU → `mixed_cardiothoracic_icu`,
CSICU and CTICU → `cardiothoracic_surgical_icu`, and Neuro ICU →
`mixed_neuro_icu`. An unlisted unit type is an error. `hospital_type` comes from
`hospital.teachingstatus` (t → academic, f → community).

_Why Neuro ICU → `mixed_neuro_icu`:_ the mCIDE defines `neuro_icu` as "Medical
patients with neurological critical illness" and `mixed_neuro_icu` as "Medical
and surgical patients with neurological critical illness". Of eICU's 14,451 Neuro
ICU unit stays, 27.1% are operative admissions (APACHE) and 68.9% have a
neurological admission diagnosis. That surgical share is above Med-Surg ICU
(14.6%) and between CCU-CTICU (22.7%) and SICU (37.6%). _Rejected:_ `neuro_icu`,
the earlier attempt's choice, which this mapping first copied;
`neurosurgical_icu`, since most Neuro ICU stays are not operative.

**A-3 Zero-length unit stays are dropped (Approved, 2026-12-03; earlier versions
2026-12-01 and 2026-12-02).** The 1,211 unit stays that end in the minute they
start (`in_dttm == out_dttm`) are dropped, as step 4a of the ETL guide's ADT
section asks. After that, no two unit stays of a hospitalization start in the
same minute, so clifpy's composite key (`hospitalization_id`, `in_dttm`) is
unique. If two did, the longest would be kept, then the one with the lowest
`unitvisitnumber`, then the lowest `patientunitstayid` (G-5). The 2 unit stays
that end before they start (−158 and −7,687 minutes) are kept, and validation
reports them (G-3, H-5). _Why:_ the project owner chose to follow the guide. A
zero-length stay adds no ICU time.

- _Consequence:_ 71 hospitalizations whose only unit stay is zero-length have no
  ADT row. 61 patients have no ADT row in any of their hospitalizations. The
  other tables keep these hospitalizations' rows: 13,117 vitals, 4,635 lab, 3,849
  assessment, 968 respiratory support, 491 intermittent and 55 continuous
  medication, and 58 diagnosis rows. The guide keeps a patient in `patient` and
  `code_status` only if one of their hospitalizations is in ADT. This conversion
  keeps every patient, so these 61 patients remain in both tables, with 29
  `code_status` rows (CS-14).
- _Earlier versions:_ the first version kept every unit stay, which left 577
  duplicate keys. The version of 2026-12-02 dropped only the 577 zero-length
  stays that start in the same minute as a longer stay. It kept the other 634,
  including the 71 that are their hospitalization's only stay.
- _Not adopted:_ keeping those 71 stays, so that every hospitalization has an ADT
  row.

**A-4 Step-down unit stays stay ICU rows (Approved, 2026-12-03).** eICU's
`unitstaytype` "stepdown/other" marks 25,239 unit stays (12.6%, 5.3% of ICU
time). Most continue a previous stay as a lower level of care in the same unit:
18,583 of the 19,036 that follow another stay start at its discharge minute,
18,844 are in the same unit type, and 18,526 follow a stay discharged to
"Step-Down Unit (SDU)". They stay `location_category` `icu`, with their unit's
`location_type`. _Why:_ the patient remains in an eICU-monitored unit whose
`unittype` is an ICU, and "stepdown/other" also covers other reasons for a new
unit stay. _Consequence:_ ICU length of stay includes this step-down time. A
step-down stay that starts when the previous stay ends, in the same location, is
merged into that stay (A-5), so ADT no longer shows 17,845 of these changes in
level of care. _Rejected:_ `location_category` `stepdown`, since `location_type`
lists only ICU types and would be null. _Amended 2026-12-03:_ this entry first
rejected merging consecutive rows, because merging hides the change in level of
care. The project owner chose to follow the ETL guide and merge them (A-5).

**A-5 Consecutive stays in one location are merged (Approved, 2026-12-03).** Some
unit stays start in the minute the previous row of their hospitalization ends,
with the same `hospital_id`, `hospital_type`, `location_name`,
`location_category` and `location_type`. Such a stay is merged into that row,
which then ends when the stay ends (step 4c of the ETL guide's ADT section).
20,699 unit stays in 17,912 hospitalizations are merged. That leaves 178,949
rows, 1.08 per hospitalization (1.20 before), and total ICU time is unchanged.

- By eICU's `unitstaytype`, the merged stays are 17,845 step-down stays (86%;
  A-4), 1,116 readmissions, 1,004 transfers and 734 admissions.
- eICU gives no unit names, so `location_name` is the unit type. As a result,
  1,151 merges join two different units (`wardid`) of the same type; 997 of them
  are transfers.
- Stays separated by a gap are not merged, since the patient was somewhere eICU
  does not record (A-1). Neither are the 2 stays that end before they start
  (H-5).
- No two rows of a hospitalization overlap, so the guide's step 4b (fix
  overlapping intervals) changes nothing.

_Why:_ the guide asks for it, and the project owner chose to follow it.
_Consequence:_ ADT shows neither a change in level of care within a unit (A-4)
nor a transfer between two units of the same type; eICU's `unitstaytype` and
`wardid` still record both. _Not adopted:_ merging only within one unit
(`wardid`), which would keep 1,151 more rows.

## V: vitals

**V-1 Source (Adopted, 2026-12-01).** Charted vitals come from `nurseCharting`:
values documented by nurses, or interfaced and validated by them. _Why:_ they are
the equivalent of the flowsheet vitals other CLIF sites use, and MIT-LCP's own
`pivoted_vital` concept uses this source. `vitalPeriodic` is documented as
unvalidated 5-minute medians of monitor data. _Trade-off:_ charted heart rate
exists for 91.9% of unit stays, versus 95.7% for `vitalPeriodic`. Both monitor
tables are implemented but off by default (`monitor.<table>.enabled` in
`mappings/vitals.yaml`); when enabled, their rows are labelled
`vital_name = "<table>: <column>"`.

**V-2 Items (Adopted; SpO2 added 2026-12-08).**

- Heart Rate and Pulse → `heart_rate`.
- Respiratory Rate → `respiratory_rate`; O2 Saturation and SpO2 → `spo2`.
- Non-Invasive and Invasive BP systolic, diastolic and mean → `sbp`, `dbp`,
  `map`.
- `MAP (mmHg)` and `Arterial Line MAP (mmHg)` → `map`.
- Temperature (C) → `temp_c`.

`vital_name` is the eICU value name, or the label where the value name is just
"Value".

_SpO2:_ the nurseCharting item "SpO2 | Value" (category "Other Vital Signs and
Infusions") was missing until 2026-12-08. It adds 258,549 rows at 23 hospitals
(median 98), and 2,106 hospitalizations had no `spo2` without it. 978 of its rows
fall at a minute that also has an O2 Saturation. Both rows are kept, because
their `vital_name` differs (V-8), and clifpy's composite key check counts them as
duplicates.

**V-3 Temperature units (Adopted).**

- Celsius values are used.
- Fahrenheit duplicates the Celsius value at 99.99% of timestamps, so it is used
  only where no Celsius value was charted at the same time (346 timestamps),
  converted to Celsius.
- 23,942 values in the Celsius field lie between 90 and 110. Those are impossible
  in °C and normal in °F, so they are converted from Fahrenheit
  (`fahrenheit_between` in `mappings/vitals.yaml`). This cut temperatures outside
  clifpy's 25–44 °C range from 0.41% to 0.026%.

**V-4 Measurement site (Adopted).** Temperatures carry the temperature location
charted at the same time, as written (e.g. `Oral`, `ORAL`, `Core`). Non-invasive
BP gets `cuff`; invasive BP and arterial-line MAP get `arterial`. Everything else
is null.

**V-5 No range filtering (Adopted).** Values are kept as charted; charted text
that is not a plain number is dropped. Validation reports values outside clifpy's
plausible ranges as warnings. _Why:_ outlier handling is an analysis choice, and
clifpy provides it. _Rejected:_ MIT-LCP-style range filters inside the ETL.

**V-6 Height and weight (Adopted; weights amended 2026-12-02).** Values ≤ 0 mean
"not recorded" and are dropped.

- Admission height and weight come from the patient table, per unit stay, timed
  at unit admission: 183,832 weights and 196,059 heights. 293 weights and 542
  heights are dropped because they repeat the values of another unit stay of the
  same hospitalization that starts in the same minute (V-8).
- Charted body weights come from the intake/output flowsheet, `intakeOutput`
  "Bodyweight (kg)", at `intakeoutputoffset`: 438,752 rows in 109,928 unit stays,
  `vital_name` "Bodyweight (kg)". "Bodyweight (lb)" is the same weight in pounds
  at the same time (all but 20 of 438,755 rows) and is not read.
- The patient table's `dischargeweight` is not read. In all 109,895 unit stays
  that have one, it equals the stay's last "Bodyweight (kg)" row. That row was
  charted a median 10.6 hours before unit discharge, and 28% of them (30,961)
  after it (p10 −83.9 h, p90 51.1 h). Timed at unit discharge, the copy put that
  weight at the wrong time.

_Found by:_ checking the audit of the earlier attempt. _Consequence:_ 4,897
charted weights between 0 and 30 kg and 40 above 350 kg are kept (V-5). Weights
outside clifpy's 30–1,100 kg range are 0.82% of weight rows, up from 0.34%. In
44,097 of 102,882 unit stays the admission weight equals the first charted
weight, so the same measurement can appear twice, at unit admission and at its
charting time (V-8).

**V-7 Observation time (Adopted).** `recorded_dttm` = `nursingchartoffset`, the
observation time, not `nursingchartentryoffset` (entry time).

**V-8 Exact duplicates are dropped (Approved, 2026-12-03).** A row that equals
another row in every column is dropped: 1,032 rows.

- 835 are admission heights and weights that repeat those of another unit stay of
  the same hospitalization that starts in the same minute (V-6).
- 197 are charted vitals recorded twice at the same minute with the same value.
  110 of these are in hospitalizations with a single unit stay.
- Rows that differ in value are kept: 72 combinations of hospitalization, time
  and `vital_name` hold two different values.
- An admission weight and a charted weight with the same value differ in
  `vital_name` and time, so both are kept (V-6).

_Why:_ the final cleanup step of the ETL guide removes duplicate rows. _Before:_
repeated charting was not removed.

## L: labs

**L-1 Times (Adopted).**

- `lab_collect_dttm` = `labresultoffset`, which the eICU documentation defines as
  the time the sample was drawn.
- `lab_result_dttm` = `labresultrevisedoffset`, the time the (revised) value was
  entered, but never earlier than collection. In 4.8% of source rows (1.35M) the
  revision time precedes the draw.
- `lab_order_dttm` = the collection time, since eICU has no order time.

**L-2 Revisions (Adopted).** For each draw (stay, lab name, draw time), the
latest revision is kept. A revision whose rows disagree on value, text or
reported unit is dropped, and the latest consistent revision is used instead.
11,645 draws have no consistent revision. _Why:_ this is the rule MIT-LCP's
`pivoted_lab` concept uses; there is no way to tell which conflicting value is
right.

**L-3 Values come from the reported result and unit (Adopted).** eICU keeps two
values per result:

- `labresulttext`, the value as reported, in the reported unit
  `labmeasurenameinterface`;
- `labresult`, eICU's own conversion to a standard unit `labmeasurenamesystem`.

The two agree for 37 of the 43 mapped labs. Where they differ, eICU's conversion
is inconsistent: ionized calcium reported as 1.41 mmol/L appears as 0.141, and
many mmol/L values were left unconverted under a mg/dL label. So
`lab_value_numeric` is the number in the reported text, converted with a per-lab
table of accepted reported units and factors (`units` in `mappings/labs.yaml`).
Rows with a reported unit not in the table are excluded: 38,317 of 27.9M source
rows (0.14%), each excluded group with a stated reason. WBC and platelets accept
any of their 45 equivalent spellings of 10^3/µL. `reference_unit` is clifpy's
canonical reference unit (e.g. `mg/dl`, `10^3/ul`, `(no units)`).

**L-4 Unit conversions and corrections (Adopted).**

- Troponin I and T: ng/mL → ng/L (×1000).
- CRP: reported mg/dL ×10 → mg/L. With the reported unit known, all of eICU's
  "CRP" rows (labelled mg/dL but 31% reported in mg/L) and the high-sensitivity
  CRP rows map to `crp` (13,886 rows).
- Magnesium reported in mEq/L (13,418 rows): ×1.215 → mg/dL.
- Ionized calcium: mmol/L ×4.008 and mEq/L ×2.004 → mg/dL. Values reported as
  mg/dL but below 2.5 (impossible in mg/dL) are treated as mmol/L. The converted
  1st–99th percentile is 3.1–6.2 mg/dL.
- Potassium and bicarbonate reported as `meq/ml` are read as mEq/L, with a
  factor of 1. This assumes a source label error. The source medians are 3.9
  for potassium (2,768 rows) and 25 for bicarbonate (1,795 rows).
- Excluded as not plausible for the lab:
    - Total CO2 reported in mm(hg) (3,806 rows; pCO2 values), and Total CO2 drawn
      with a blood gas (L-6)
    - paO2 with a blank unit (3,281; median 323 mmHg)
    - total calcium reported in mmol/L or blank (301; look like ionized calcium)
    - bicarbonate with a blank unit (107; median 40)
    - troponin I in mg/mL or blank (996)
    - other unit typos

**L-5 Differentials (Adopted).** `-polys`, `-lymphs`, `-monos`, `-eos` and
`-basos` reported in % map to the `*_percent` categories. Those reported as
counts (1000/uL, TH/uL, THOU/MM3) map to the `*_absolute` categories in 10^3/µL
(about 1,500 rows). Blank, "10", "x 10" and "ug/l" units are ambiguous and
excluded (about 29,000 rows, mostly basophils).

_Open._ Four excluded groups have a same-minute WBC count for every result,
and all results are at or below that WBC count. The groups are lymphocytes
(707) and monocytes (709) with `x 10`, and eosinophils (722) and basophils (847)
with `10`. This is evidence for reviewing them as possible absolute counts.
The units still need confirmation.

**L-6 Bicarbonate is the chemistry value (Adopted, amended 2026-12-02; the Total
CO2 rule approved 2026-12-03).** CLIF's 2.1.1 mCIDE describes `bicarbonate` as
"bicarbonate from BMP (sometimes reported out as CO2) not from ABG/VBG". Its name
examples list "CO2, HCO3", which the first version of this entry read as covering
blood-gas HCO3.

- Chemistry `bicarbonate` → `bicarbonate` (1,195,398 rows, 153,593
  hospitalizations).
- `HCO3` is not read. It is eICU's blood-gas bicarbonate (lab type 7, ABG): 97.9%
  of its draws come with a pH, paO2 or paCO2 at the same minute. 389,064 rows
  were removed.
- `Total CO2` is read only when no pH, paO2 or paCO2 was drawn in the same unit
  stay at the same minute (`not_drawn_with` in `mappings/labs.yaml`). eICU uses
  the name for two values: the chemistry CO2 and the blood-gas analyser's
  calculated total CO2. Of 185,611 source rows, 181,805 pass the unit filter
  and 58,729 survive all filters and deduplication. In the original draw
  profile, 125,182 of 184,103 draws coincided with a blood gas. Among the
  23,321 excluded draws that also have a chemistry panel and an HCO3, 78.7%
  match the blood-gas formula (HCO3 + 0.0307 × paCO2) within 0.5 mmol/L.

Bicarbonate now covers 159,165 of 166,355 hospitalizations. _Found by:_ checking
the audit of the earlier attempt, which noted the mCIDE's ABG/VBG exclusion.
_Rejected:_ keeping HCO3 and all Total CO2 (the first version), which mixed
arterial and chemistry values in one category; dropping Total CO2 entirely, which
would lose chemistry CO2 at the hospitals that report it under that name.

**L-7 Order category (Adopted).** `lab_order_category` is the one CLIF's 2.1.1
vocabulary assigns to each `lab_category` (e.g. calcium_ionized → misc,
bicarbonate → bmp), not a per-site choice.

**L-8 Blood gases are arterial (Adopted).** `pH`, `paO2`, `paCO2` and
`O2 Sat (%)` (eICU lab type 7, ABG) map to the arterial categories. eICU records
no specimen type.

**L-9 Values and specimen (Adopted).** `lab_value` is the reported result text
(e.g. `<0.01`), in the reported unit. `lab_value_numeric` is its number converted
to `reference_unit`; for censored results this is the bound (`<0.01` ng/mL → 10
ng/L). `lab_specimen_category` = `blood/plasma/serum` for all mapped labs.

_Open._ The CLIF 2.1 ETL guide calls for the text and numeric values to use the
reference unit. In the current output, 359,366 rows give different magnitudes
in the text and numeric fields, and the text in 58,111 of those rows contains
an inequality sign. For example, `<0.01` ng/mL currently produces text
`<0.01`, numeric 10 and reference unit ng/L. The proposed text is `<10`
ng/L alongside the existing numeric 10.

**L-10 No range filtering (Adopted).** As V-5. Validation reports values outside
clifpy's outlier ranges, which exist for 7 lab categories.

**L-11 Not mapped (Adopted).** These eICU labs have no CLIF 2.1 category and are
excluded:

- Hct, RBC and RBC indices, RDW, MPV, bands, anion gap
- base excess/deficit, methemoglobin, carboxyhemoglobin
- CPK, BNP, lipids, lipase, amylase, thyroid tests
- drug levels; urine, CSF and body-fluid tests

The ventilator settings charted in the lab table (FiO2, PEEP, TV, Vent Rate,
Pressure Support, Mode, Device) are kept for `respiratory_support`.

**L-12 Earlier mapping not reused wholesale (Adopted).** The earlier attempt's
lab mapping was checked and corrected rather than copied:

- It mapped `bedside glucose` to `glucose` (not a CLIF category) and urine
  creatinine to serum `creatinine`.
- It referred to `INR`, `ferritin`, `procalcitonin` and `D-dimer`, which never
  matched an eICU lab name. INR, for one, is called `PT - INR`.
- It used non-2.1 categories and converted no units.

**L-13 Exact duplicates are dropped (Approved, 2026-12-03).** A row that equals
another row in every column is dropped: 107 rows in 30 hospitalizations. Within
one unit stay, L-2 already leaves one row per draw, so each dropped row is a draw
that two unit stays of a hospitalization both hold, with the same result and
result time. Copies that differ are kept: 289 pairs of rows share a
hospitalization, lab name and collection time. 112 of these pairs differ only in
the result time and 177 in the value. _Why:_ the final cleanup step of the ETL
guide removes duplicate rows.

## MC: medication_admin_continuous

**MC-1 Source (Adopted, 2026-12-02).** Rows come from `infusionDrug` only:
4,803,719 rows for 73,547 unit stays. It is the nurse flowsheet's record of
running infusions, with a charted rate in each row. _Rejected:_

- `medication` (466,932 continuous-type orders), since deriving rows from orders
  would invent administrations between start and stop;
- `intakeOutput` (2,280,226 infusion volumes per interval) and the treatment
  care-plan flags (91,161 vasopressor rows), which record no rate;
- `nurseCharting`, which has no drug or rate labels.

**MC-2 Name patterns (Approved, 2026-12-02, including publishing the names;
amended 2026-12-14 at the owner's request: patterns at run time).** Each distinct
drugname is classified once per run by the rules in
`mappings/medication_admin_continuous.yaml`. The name is compared in lower case,
with whitespace collapsed and the trailing "(unit)" removed, and the first step
that applies decides:

1. `exceptions`: 18 names with their category, or null for excluded, e.g. "fent
   epi" is epidural fentanyl, not epinephrine;
2. `exclude`: 19 patterns for boluses, neuraxial infusions and lines that are not
   systemic IV infusions (MC-4, MC-18);
3. `medications`: 152 patterns for 54 categories, and a name must match the
   patterns of one category only;
4. `fluids`: base fluids by composition (MC-3), with 30 component, 3 strength and
   32 exclusion patterns.

Any other name is excluded.

- Brand names and misspellings map to the generic, e.g. Levophed → norepinephrine
  and Precedex → dexmedetomidine.
- Names saying oxytocin map to `oxytocin` and names saying Pitocin to `pitocin`,
  because CLIF 2.1 keeps both categories, with different groups.
- Until 2026-12-14 the YAML listed 2,865 names, generated from audited patterns
  and reviewed by hand. The rules that replace them were reduced from those
  patterns: a pattern was kept only if dropping it changed a name's category. On
  eICU v2.0 they give each of the 3,961 distinct drugnames the category it had in
  the lists, and the table they produce is byte-identical.
  `tests/test_medication_name_lists_preserved.py` checks this against the lists
  in commit e28bcf3.
- The review of the lists found no bolus name listed and no
  epinephrine/norepinephrine or vasopressin/desmopressin confusion. All 60
  excluded names that contain a CLIF drug word (1,668 rows) are rightly excluded,
  e.g. epidural mixtures, arterial-line heparin and fenoldopam.

The transformer raises on an unknown key, a category outside CLIF 2.1, a group
other than the schema's, a unit not in `dose_units`, a pattern that is not a
lower-case regular expression, or a name that matches the patterns of two
categories.

_Why:_ the transformer must not guess. A new or odd name is excluded instead of
being given a category silently, and a name that two categories claim stops the
run until it is listed under `exceptions` or a pattern is narrowed. A clinician
can review 254 rules instead of 2,865 names:
`scripts/review_medication_mappings.py` writes a workbook with each rule, the
names it decides and their row counts.

_Publishing:_ the YAML lists 18 eICU names verbatim, the exceptions, and
otherwise patterns. MIT-LCP's eicu-code also publishes exact drugnames. The one
free-text name that contains a clinician's name is excluded and not listed. The
review workbook lists every name, so it withholds the text after a standalone
"per" in all names, and it is for credentialed users only.

_Rejected:_ the earlier mapping's 99 base strings (MC-20). Exact name lists
(2026-12-02 to 2026-12-14), adopted so that every mapped name was reviewed. The
patterns reproduce the reviewed lists on every distinct name, and a reviewer
checks 254 rules instead of 2,865 names.

**MC-3 Base fluids (Approved, 2026-12-02, including hypertonic saline; names
corrected 2026-12-08).** A name with no CLIF drug is classified by composition:

- dextrose with saline, LR or Plasma-Lyte → `dextrose_other`;
- dextrose alone: 5% → `dextrose_5_water`, 10% → `dextrose_10_water`, other
  strengths → `dextrose_other`;
- exactly one of saline, LR or Plasma-Lyte → that category;
- Normosol → `plasma_lyte`;
- TPN, PPN and Clinimix → `tpn`;
- additives (KCl, MVI, thiamine, folate) are ignored, so "NS w/ 20 mEq KCl" is
  `sodium_chloride`.

Every saline strength is `sodium_chloride`, and `med_name` keeps the strength.
Hypertonic saline (2% to 23.4%) is 11,976 output rows in 432 hospitalizations.

_Why:_ this follows the mCIDE definitions, e.g. `dextrose_other` is "dextrose in
solutions other than water". _Inference:_ Normosol-R and Plasma-Lyte A are the
same balanced crystalloid. _Rejected:_ excluding hypertonic saline, for which
CLIF 2.1 has no category of its own.

_Correction (2026-12-08):_ 52 names of dextrose with saline, LR or bicarbonate,
e.g. "D5 1/2", "D5/0.45", "D5N", "D5LR20K" and "D10/0.45", were listed under
`dextrose_5_water` or `dextrose_10_water`. The 49 with saline or LR are now
`dextrose_other`, so their `med_group` is others. The 3 with 150 mEq of
bicarbonate are now `sodium_bicarbonate`, like the other bicarbonate drips; for
"D5 w/ 150mEq" that is an _Inference_. This moves 1,038 output rows in 57
hospitalizations: 1,009 to `dextrose_other` and 29 to `sodium_bicarbonate`. In
one hospitalization the table loses 7 rows net, because stop rows of two names
now share a key (MC-14). A test checks that no dextrose-in-water name mentions
saline, LR or bicarbonate.

_Amended (2026-12-14):_ these rules now run on each name (MC-2). A dextrose name
that also names saline, LR or Plasma-Lyte is always `dextrose_other`, and one
that names bicarbonate matches the `sodium_bicarbonate` patterns first, so the
test of the lists is replaced by tests of names such as "D5 1/2", "D5N",
"D5LR20K" and "D5 w/ 150mEq".

**MC-4 Only continuous systemic infusions of one drug (Adopted).** Excluded:

- boluses, loading doses, fluid challenges and riders (3,467 rows), which CLIF
  puts in medication_admin_intermittent;
- line, sheath, EKOS and enteral infusions, and saline locks (2,454);
- saline lines named with a CLIF drug, e.g. "NSS w/ precedex/fent" (288), where
  the rate may be the carrier's or the mixture's;
- the combination product Albumin/Bumex (9), whose ml/hr cannot be split into
  doses.

_Why:_ the CLIF dictionary defines the table as medications given at a rate over
time, and sends boluses to `medication_admin_intermittent`. _Rejected:_ one row
per component (ETL guide 6A), which needs component doses eICU does not record.

**MC-5 No CLIF category (Adopted).** Excluded:

- products with no CLIF 2.1 category (61,510 rows), e.g. antibiotics, alteplase,
  blood products, feeds, lipids, calcium, mannitol and atracurium;
- unspecified fluids (67,641), e.g. IVF, MIV, KVO, KCl riders and banana bags.

_Why:_ assigning a fluid category to "IVF" would invent its composition.

**MC-6 Dose unit from the name (Adopted).** `med_dose_unit` is the text in the
trailing parentheses of drugname. `dose_units` maps it to clifpy's spelling with
factor 1; only `nanograms/kg/min` → `ng/kg/min` changes. Excluded:

- names without parentheses (14,686 rows), none of which carry a numeric rate;
- `Unknown` (687 rows, whose rate is `ERROR`);
- `ml` (97 rows), and Scale A and Scale B (11).

_Why:_ clifpy's unit converter and outlier ranges expect these spellings, and
CLIF requires a time denominator.

**MC-7 Unit screen (Approved, 2026-12-02).** A (category, unit) pair is accepted
if it is ml/hr, or if its median positive dose, converted at a reference 80 kg,
is within 10× of the median in the drug's most-charted dose unit with the same
amount kind (mass or units). Fluids accept ml/hr only. 164 pairs are accepted and
listed per category under `units`; 85 pairs are rejected (14,878 rows).

- Nearly all rejected pairs are off by a factor of about 1000, 60 or 80 (the
  weight). For example: propofol "mg/kg/min" (3,760 rows), median 30; fentanyl
  "mcg/kg/hr" (6,574), median 25, which is 26.7× the mcg/hr median; vasopressin
  "units/hr" (1,006), median 0.04, which is a units/min dose.
- _Caveat:_ some rejected pairs are mixed. Of their positive rates:
    - fentanyl "mcg/kg/hr": 34% (1,826 of 5,327) are ≤ 5, a plausible mcg/kg/hr
      dose;
    - propofol "mg/kg/min": 16% (512 of 3,206) are < 1;
    - vasopressin "units/hr": 15% (127 of 859) are > 0.5, a plausible units/hr
      dose.

    These pairs are rejected whole.

- The concentration columns can't tell a mislabel from a correct label, because
  eICU computes one rate from the other with whatever unit was chosen. The 80 kg
  is used only for this screen and never on data.

_Rejected:_

- relabelling the unit, e.g. propofol "mg/kg/min" → mcg/kg/min, which infers the
  true unit;
- accepting every pair, which would put 1000× errors into doses;
- a per-row value threshold, which would be range filtering (V-5);
- a per-hospital screen. The mix splits by hospital only in part: for example,
  fentanyl "mcg/kg/hr" at its largest hospital is 80% plausible values. Such a
  screen would recover about 2,500 rows (0.06%) and admit 25–1000× errors.

**MC-8 drugrate (Adopted).** `med_dose` is the number in the stripped `drugrate`.

- The texts in `off_rates` ("OFF", "0ff", "OFF per protocol" and two forms with
  an escaped line break) are a zero rate: 44 source rows, 19 of them kept.
- A zero stays 0 (374,650 source rows): a charted zero rate.
- Excluded: empty, `ERROR`, other text and negative values. In listed names with
  an accepted unit that is 32 text rows and 1 negative.

_Why:_ OFF and 0 both say the infusion is not running. eICU has no range values
to parse. _Rejected:_ parsing numbers out of free text ("Angiomax 28ml/hr"),
whose unit can contradict the name.

**MC-9 One MAR action per row (Adopted).**

- `med_dose` > 0 → `verify` / `administered`;
- `med_dose` = 0 → `stop` / `not_administered`.

_Why:_ the mCIDE defines verify as verifying the dose of a continuous medication,
e.g. a "rate verify". Flowsheet rates are charted about hourly (median 60
minutes). Stop covers "stopped, paused, held". _Inference:_ reading a charted
rate as a verification, and a charted zero as a stop or pause.

_Rejected:_

- a derived start / dose_change / going sequence. Start would be asserted at the
  first charted row, although infusions often started before charting.
  Dose_change needs a line identity eICU lacks: 2,174 stay-drug pairs use more
  than one name.
- `going` for every row, as the earlier attempt did;
- synthetic stops at the end of a series: 62.3% of series end on a running rate,
  and the end time would be invented.

**MC-10 Route iv (Adopted).** `med_route_category` = `iv` on every row. _Why:_
infusionDrug is the IV infusion flowsheet, and the non-IV names are excluded
(neuraxial MC-18; enteral, line and sheath MC-4). _Inference:_ eICU records no
route. _Rejected:_ null, which would fail a required column on 4.4 million rows.

**MC-11 ml/hr stays ml/hr (Adopted).** Rates charted in ml/hr (2,485,030 rows,
56.5%) are output in ml/hr, without conversion to a dose. _Why:_ only 1,581 of
2,193,371 non-fluid ml/hr rows carry drugamount and volume, and 21,254 carry a
concentration in the name. Any other conversion would need an assumed standard
concentration. clifpy accepts ml/hr and leaves it unconverted. _Rejected:_
standard concentrations per drug, which would be invented; converting only the 1%
with a concentration in the name.

**MC-12 Weight-based rates stay weight-based (Adopted).** For example, mcg/kg/min
is output as charted, and each row keeps its own unit; units change within a stay
for 877 stay-drug pairs. _Why:_ CLIF keeps the charted unit, and clifpy converts
it with `weight_kg` from vitals. 98.98% of weight-based rows have a
hospitalization weight there. _Rejected:_ converting with
`infusionDrug.patientweight`, which would discard the charted unit.

**MC-13 Times as recorded (Adopted).** `admin_dttm` is `infusionoffset` on the
hospital timeline (T-2). Rows outside the hospital stay are kept, as in labs and
vitals:

- 6,873 rows fall before hospital admission. 1,262 of them are more than a day
  before and 35 more than 30 days before (5 hospitalizations); one is about 14
  years before, an eICU offset error.
- 1,834 rows fall after hospital discharge, 290 of them more than a day after.

**MC-14 One row per CLIF key (Adopted).** For each (`hospitalization_id`,
`admin_dttm`, `med_category`, `mar_action_category`), clifpy's composite key, one
row is kept, in this order of preference:

1. a dose unit over ml/hr;
2. the unit name, alphabetically;
3. the higher dose;
4. the name, alphabetically.

Rows that tie on all four are identical, so the result does not depend on input
order (G-5). This drops 15,874 of 4,417,757 rows (0.36%). The collisions:

- 8,659 times with two names in one unit;
- 5,114 with one name at two doses;
- 48 with two dose units;
- 35 with ml/hr next to a dose unit;
- none across unit stays.

A stop row and a running row at the same time are both kept (3,623 times). _Why:_
clifpy's SOFA de-duplication also prefers the larger dose. _Rejected:_

- dropping every conflicting row, as labs do (L-2), which would lose the drug's
  presence at about 13,800 times;
- summing, which double-counts corrections and adds ml/hr of different bags;
- keeping every row, which breaks the key.

**MC-15 Columns eICU cannot provide (Adopted).** `med_name` is the drugname as
recorded. `med_order_id`, `med_route_name` and `mar_action_name` are null. _Why:_
`infusiondrugid` is a row id, not an order; no key links an infusion row to a
`medication` order; and eICU records no route or MAR action text. These columns
are not required, so validation does not report them.

**MC-16 Group from the schema (Adopted).** `med_group` is the CLIF 2.1 schema's
group for the category, e.g. `dextrose_other` → others, `pitocin` → others,
`oxytocin` → endocrine. The YAML states it per category, and the transformer
checks it against the schema when it loads the YAML. Epoprostenol, which may be
IV or inhaled, → `pulmonary vasodilators (IV)` (1,640 rows, 36 hospitalizations).
_Inference:_ eICU's epoprostenol rows are infusions charted in ng/kg/min or
ml/hr, so they are IV, not nebulised.

**MC-17 Empty unit "()" excluded (Approved, 2026-12-02).** Excluded: 218,898 rows
of listed names with an empty unit, e.g. "Fentanyl ()". They cover 11,655
stay-drug pairs that have no other unit. _Why:_ the unit is not recorded. Medians
suggest ml/hr for several drugs but not all; "Norepinephrine ()" has a median of
15, for example. _Rejected:_ labelling them ml/hr, which is an inference; keeping
them with a null unit, which fails clifpy's time-denominator rule.

**MC-18 Neuraxial infusions excluded (Adopted).** Excluded: epidural and PCEA
mixtures, 44 names and 1,244 rows, all ml/hr and mostly fentanyl or morphine with
bupivacaine. _Why:_ CLIF 2.1 route categories are im, iv and inhaled only, so the
required route can't be filled, and otherwise they would count as IV opioid.
Their ml/hr of a mixture also gives no component dose. _Rejected:_ including them
with a null route.

**MC-19 Inhaled nitric oxide not built (Adopted).** No `nitric_oxide` rows.
_Why:_ the only source is respiratoryCharting "Adult Con Setting INO", with 49
values > 0 in 5 stays and 42 "N ppm" texts. 1,929 of its 2,054 rows are no or NA,
and infusionDrug and treatment have no iNO doses. _Rejected:_ a second source for
fewer than 100 values.

**MC-20 Earlier mapping not reused (Adopted).** The earlier attempt's
`infusion_mapping_reference.csv` (99 base strings) was checked, not copied. Its
problems:

- it used categories outside CLIF 2.1 (alteplase, calcium_chloride, citrate,
  mannitol) and the non-CLIF group `pulmonary_vasodilators_iv`;
- it put dextrose_other in fluids_electrolytes and mapped oxytocin to pitocin;
- it matched by substring.

Its output had `med_dose_unit` null in 68.0% of rows, including 834,404 of
834,626 heparin, insulin and vasopressin rows, and `going` on every row.

**MC-21 IV PCA and saline KVO lines are kept (Adopted).**

- IV opioid PCA lines charted as a rate are included under their opioid: 1,695
  rows, 38 names, 115 hospitalizations, e.g. "Dilaudid PCA (mg/hr)". _Caveat:_
  the charted rate may be the basal rate or an hourly total that includes demand
  doses; eICU does not say which.
- Saline KVO, TKO and flush lines that name the fluid, e.g. "NS KVO (ml/hr)", are
  `sodium_chloride` (690 rows, 11 names).

_Why:_ both are IV infusions of a known drug or fluid, charted at a rate. A "KVO"
that names no fluid is excluded (MC-5). _Rejected:_ excluding PCA, which would
lose IV opioid exposure in 115 hospitalizations.

_Output:_ 4,401,883 rows for 56,544 hospitalizations (62,523 unit stays), in 60
categories.

- Largest categories: fentanyl 556,452; norepinephrine 553,779; propofol 494,758;
  insulin 397,026; midazolam 279,054; heparin 272,842.
- Actions: `verify` 4,053,641 and `stop` 348,242.
- 11,024 unit stays have infusionDrug rows but no output row; 5,645 of them have
  empty-unit names (MC-17).
- There are no validation findings. Validation checks permissible values but not
  clifpy's medication outlier ranges, which are not vendored.

## MI: medication_admin_intermittent

**MI-1 Source: non-cancelled pharmacy orders (Adopted, 2026-12-02).** Rows come
from the `medication` table, which has 7,301,853 orders for 165,837 unit stays.
The 205,273 cancelled orders (`drugordercancelled` = Yes) are excluded. eICU
documents the table as orders that "do not necessarily reflect administration to
the patient"; eICU has no medication administration record. Other sources are not
used (MI-17).

**MI-2 Each row is an order, not an administration (Approved, 2026-12-02).**
There is one row per order of a CLIF intermittent drug. `mar_action_category` and
`mar_action_group` are both `other` on every row, and `mar_action_name` says what
the row is:

- "eICU order start (administration not recorded)";
- "eICU PRN order start (administration not recorded)" (MI-13);
- "eICU dispensing record (administration not recorded)" (MI-14).

_Why:_ eICU records what was ordered, not what was given or when. `given` would
claim an administration that eICU does not record. _Consequence._ A scheduled
order such as q6h appears once, at its recorded start. The current output
contains 772,496 ordinary order starts, 565,463 PRN order starts and 65,403
dispensing records. Use of these data as observed treatment receipt, actual
administration timing or cumulative administered dose is unsupported.
_Rejected:_

- `given` on every row, as the earlier attempt did;
- one row per expected dose, expanded from `frequency`. This is free text (533
  distinct values, missing or empty in 949,803 orders), and the expansion would
  invent administrations;
- not building the table.

**MI-3 Time is the order start (Approved, 2026-12-02).** `admin_dttm` is
`drugstartoffset` on the hospital timeline (T-2).

- _Excluded:_ 13,384 rows that start after hospital discharge.
- _Kept:_ 100,210 output rows (7.1%) that start before hospital admission. 5,587
  of them start more than a day before and 32 more than 30 days before; the
  earliest is 365 days before, an offset error.

_Why:_ the start is when the order became active, the closest eICU comes to an
administration time. The start precedes the entry time `drugorderoffset` in 54%
of orders, equals it in 7% and follows it in 39% (start minus entry: median −1
minute, 1st to 99th percentile −11,778 to +1,443 minutes). _Inference:_ orders
that start after discharge are discharge prescriptions, not inpatient doses.
Orders that start before admission are kept, as rows before admission are in
labs, vitals and MC-13. _Rejected:_

- `drugorderoffset`;
- moving times into the stay.

**MI-4 Drugs identified by name patterns (Adopted; amended 2026-12-14 at the
owner's request: patterns at run time).** A drugname, compared in lower case with
whitespace collapsed, gets every category whose `drug_patterns` it matches: 62
patterns for 35 categories. A name matching `excluded_drug_patterns` gets none. A
name that matches two categories must be listed as a combination product (MI-11),
or the transformer raises. When a name is present it decides, even if the HICL
code points elsewhere: 1,665 rows have a mapped name and a code mapped to another
category, and 3,400 rows have an unmapped name and a mapped code.

- eICU suppressed names used fewer than 1,000 times, so the named vocabulary is
  fixed. The patterns give each of its 1,411 distinct names the categories it had
  in the list of 330 names they replace, and the table they produce is
  byte-identical. `tests/test_medication_name_lists_preserved.py` checks this,
  with the combination products and containers, against the lists in commit
  e28bcf3.
- The patterns cover each drug's generic and brand names (e.g. `percocet`,
  `ativan`). Combination products (MI-11) and infusion containers (MI-9) are
  still listed by name, in lower case.
- _Excluded:_ names containing "consult", i.e. "VANCOMYCIN CONSULT TO PHARMACY"
  (2,056 rows), a dosing consult.

_Rejected:_ exact name lists (until 2026-12-14), which made a reviewer check 330
names rather than 63 patterns. They had been chosen over substring or regex
matching at run time, which the earlier attempt used unchecked.

**MI-5 Nameless orders identified by HICL code (Adopted).** 2,605,604 orders
(36%) have no drugname, only the First Databank HICL code `drughiclseqno`. A code
is mapped to the category most often named for it in the medication table, if
that category is named at ≥ 2 hospitals and by ≥ 90% of the hospitals that name
the code.

- 71 codes in 35 categories qualify (472,901 rows).
- _Vetoed despite the rule,_ because their nameless rows are other products: 3467
  (eye drops), 3953 (250–500 mg doses) and 4137 (topical).
- _Rejected for thin evidence_ (one naming hospital): 9759, 36097 and 37768.
- _Hospital exclusions:_ at four hospitals, the named rows with a code are
  another drug, so their nameless rows with that code are not mapped: 1615 at
  hospitals 226 and 227, and 10093 at 110 and 122 (1,070 rows).

_Why:_ HICL identifies the ingredient, and most hospitals' named rows agree on
it.

**MI-6 Groups from the mCIDE (Adopted).** `med_group` comes from the CLIF 2.1.1
mCIDE category list (`clif_medication_admin_intermittent_med_categories.csv`).
The YAML copies it for all 165 categories. _Why:_ the 2.1 schema lists the
categories and the groups, but not which group each category belongs to. The
transformer checks every category and group against the schema.

**MI-7 Routes (Approved, 2026-12-02).** `routeadmin` is compared after stripping,
collapsing whitespace and lower-casing. All 346 spellings among the identified
orders are listed in the YAML.

- _CLIF route:_ filled where the spelling gives one of CLIF 2.1's five route
  categories. Output rows: iv 834,668; enteral 422,905; im 11,297;
  buccal_sublingual 978; intrapleural 376.
- _Kept with a null `med_route_category`_ (133,539 rows, 9.5%; validation warns):
    - systemic routes without a CLIF 2.1 category (`no_category`: rectal,
      transdermal, inhaled, nasal, intraosseous; 19,502 rows);
    - placeholders and ambiguous spellings (`unknown`, e.g. "misc", "device",
      ".route", "injection"; 114,037 rows). Unlisted spellings are also
      `unknown`.
- Orally disintegrating tablets ("on tongue") count as enteral, because they
  dissolve and are swallowed.
- `med_route_name` is the route as recorded.

_Rejected:_ dropping rows without a CLIF route. That would lose 9.5% of orders,
most of which have a known drug and dose.

**MI-8 Local use excluded (Approved, 2026-12-02).**

- _Local routes:_ 16,790 rows are excluded: topical, eye and ear, vaginal,
  catheter lock, irrigation, neuraxial, intra-articular. Most are alteplase
  (8,556) and nystatin (4,360).
- _Catheter clearance._ The current rule excludes 9,852 identified alteplase
  order–category pairs after the local-route check. It excludes doses at or
  below 4 mg and rows without a usable dose in mg.
- _Kept:_ 1,382 alteplase orders above 4 mg, most often 10, 100 or 81 mg. They
  give 1,258 output rows in 867 hospitalizations.

_Why:_ the intermittent categories describe systemic exposure, and the 2.1 route
categories have no local route. _Rejected:_ keeping local rows with a null route,
which would count eye drops as antibiotic doses.

**MI-9 Infusion orders left to medication_admin_continuous (Approved, 2026-12-02;
unit comparison corrected 2026-12-08).** 80,541 rows that describe an infusion
are excluded. The reasons overlap:

- a rate dose unit, e.g. mcg/kg/min, mg/hr or ml/hr (4,887 rows);
- a continuous route, e.g. "pca" or "ivdrip" (1,932);
- a continuous frequency, e.g. "continuous", "titrate" or "drip" (59,618);
- a ready-to-infuse container name, e.g. "PROPOFOL 1000 MG/100 ML" (25,949);
- a nameless code whose named rows are infusion bags (6,535);
- a dose above clifpy's intermittent maximum for propofol (400 mg), midazolam (20
  mg), fentanyl (500 mcg), hydromorphone (4 mg) or lorazepam (10 mg), after a
  dose in another mass unit (mcg, mg or g) is converted to the maximum's unit
  (19,984). This rule alone excludes 5,188: propofol 2,332, fentanyl 1,017,
  hydromorphone 940, midazolam 716 and lorazepam 183.

Most excluded rows are propofol (31,359), fentanyl (25,803) and midazolam
(9,874). _Why:_ infusions are charted in infusionDrug, which feeds
`medication_admin_continuous`, so keeping the bag's order here would also count
it as a bolus. A 1,000 mg propofol order is the bag, not a dose. _Rejected:_
keeping these rows with the bag's amount as the dose.

_Correction (2026-12-08):_ until then a dose was compared only with a maximum in
its own unit, so fentanyl ordered in mg (median 2.5 mg, up to 400 mg) was never
compared. The 529 such orders above 0.5 mg are now excluded. That removes 513
output rows in 413 hospitalizations, and 112 fentanyl orders in mcg that shared
their key now take their place (MI-15). Some of the 529 may be mcg doses entered
as mg; the order does not tell the two apart.

**MI-10 Doses as written (Approved, 2026-12-02).** `med_dose` and `med_dose_unit`
for a single-ingredient product come from a single number and a listed unit in
`dosage`. For example, "1,000 MG" becomes 1000 mg. The 41 listed unit spellings
are normalized without changing the magnitude. Known-strength combination
tablets are handled separately under MI-11. Before final filtering, 62,076
identified order–category pairs have a range with a listed unit. The parser
leaves both the numerical dose and unit empty for these ranges.

Doses are null in 350,119 output rows (24.9%; validation warns):

- no number, e.g. empty, "PYXIS" or text: 156,056;
- an unlisted unit, a number without a unit, or one of eICU's numeric unit codes
  (e.g. "2 3"): 84,781;
- combination products (MI-11): 56,916;
- ranges, e.g. "1-2 tab": 52,366.

_Why:_ the dose is what was ordered, and converting it would need assumptions.
The numeric unit codes (3, 8, 5002, …; 28 hospitals) are not documented.
_Rejected:_ taking the first number of a range; guessing what the codes mean.

**MI-11 Combination products split (Adopted).** As the CLIF ETL guide says, a
product with several CLIF components gives one row per component. A product with
one CLIF component, e.g. hydrocodone/acetaminophen, gives a row for that
component. In total, 89,164 orders give 126,884 component rows.

- A dose of n tablets of a name that states its strengths becomes n × each
  component's strength. For example, 2 tablets of Percocet 5/325 → acetaminophen
  650 mg and oxycodone 10 mg (14 names). This calculation applies to 49,909
  identified order–category pairs before final filtering.
- Every other dose of a combination product is null: names without strengths
  ("PERCOCET"), other units, and the 11 nameless combination codes.

_Why:_ a whole-product dose such as "2 tab" is not a dose of either component.

**MI-12 HICL codes named in other tables (Approved, 2026-12-02).** 653,567
nameless orders carry one of 1,774 codes that the medication table never names.
99 of these codes, in 71 categories, are identified from the drugnames recorded
with the same code in `admissionDrug` and `allergy`. The rule: the category most
often named is named at ≥ 2 hospitals and by ≥ 90% of the named rows.

- This adds 93,071 rows (86,405 output rows) and 64 categories. Most are drugs
  ordered too rarely to keep their names: valproate 6,024, ampicillin-sulbactam
  4,783, olanzapine 4,700, fluconazole 4,657, aztreonam 4,112.
- _Vetoed:_ codes for topical and ear preparations only (2883, 3161, 3287, 3288,
  3304, 3594, 35595).
- _Vetoed:_ four codes used locally. For each, ≥ 95% of the rows whose route says
  where the drug went are local (MI-8), so the rows without such a route are
  taken to be local too: 4049 polymyxin B (irrigation), 6035 ofloxacin (eye and
  ear drops), 8712 erythromycin (eye ointment), 33290 gentamicin (catheter lock).
  The next highest share is 66% (nystatin 4129, oral and topical), and there the
  routes separate the uses.

_Why:_ HICL is the same First Databank ingredient code in every eICU table.
Without this step, 64 CLIF categories would have no rows. _Caveat:_ the names
come from home-medication and allergy lists, not from inpatient orders.
_Rejected:_ leaving these orders out.

_Current coverage._ The configured fallback has 170 codes, with one combination
code mapped to two categories. Of 2,543,279 noncancelled orders without a drug
name, 1,838,477 carry one of 1,925 unlisted codes and 147,684 have no code.
Doxycycline (4014) and prednisolone (2871) are unlisted review candidates based
on eICU admission drug or allergy names. A trial using the existing filters and
deduplication added 232 doxycycline and 97 prednisolone rows. Both mappings
remain open.

**MI-13 PRN orders kept (Approved, 2026-12-02).** Orders with `prn` = Yes are
kept and labelled "eICU PRN order start (administration not recorded)": 565,463
output rows (40%), e.g. 84% of acetaminophen, 72% of morphine and 60% of
lorazepam rows. _Why:_ they are orders just as scheduled ones are, and the label
lets users drop them. _Caveat:_ a PRN order may never have been given.
_Rejected:_ dropping them, which would remove most of the analgesic orders.

**MI-14 Dispensing records kept (Approved, 2026-12-02).** 65,403 output rows,
from 7 hospitals, are dispensing-cabinet or charge records and are labelled "eICU
dispensing record (administration not recorded)". They are marked by:

- `dosage` "PYXIS" or "Manual Charge";
- `frequency` "Pyxis", "zPyxisVend" or "Pyx1Time";
- `routeadmin` "zPyxVend".

_Why:_ a cabinet withdrawal for a patient is close evidence of administration.
_Inference:_ at these hospitals it is sometimes the only record of the drug. In
the design profile, 7,822 of 26,626 stay-drug pairs with a dispensing record had
no order row.

**MI-15 One row per CLIF key (Approved, 2026-12-02).** For each
(`hospitalization_id`, `admin_dttm`, `med_category`, `mar_action_category`),
clifpy's composite key, one row is kept, in this order of preference:

1. a scheduled order, then a PRN order, then a dispensing record;
2. a row with a dose;
3. a row with a CLIF route;
4. the order entered first, on the hospital timeline;
5. the lowest `medicationid`.

This drops 179,524 of 1,583,287 rows (11.3%) at 126,813 keys. Without it,
clifpy's duplicate check, which errors above 10%, would fail. Most collisions are
alternative orders entered together:

- different doses of the same drug: 87,158 rows;
- alternative routes, e.g. PO or PR: 61,562;
- identical orders: 12,990;
- other differences (frequency or code): 7,746;
- an order together with a PRN order or dispensing record: 5,422;
- different names with the same dose and route: 4,646.

48,832 of the dropped rows involve a combination product, and 106 keys span two
unit stays. _Rejected:_

- summing doses, which would add alternatives that are not given together;
- keeping every row, which fails clifpy's key check;
- shifting times apart, which would invent them.

**MI-16 Identifiers and recorded text (Adopted).** `med_order_id` =
`medicationid`. `med_name` is the drugname as recorded, and is null for the
473,766 output rows identified by code (MI-5, MI-12). `med_route_name` is
`routeadmin` as recorded. _Why:_ the order id links back to eICU. A HICL number
is not a name; putting it in `med_name` would mix two kinds of value.

**MI-17 Sources and columns not used (Approved, 2026-12-02).**

- `infusionDrug`: its rows are infusions (MC-1), and none of its CLIF
  intermittent drug names mentions a bolus or push.
- `intakeOutput` IVPB volumes: 414,367 rows name a CLIF intermittent drug (17,026
  stays, 60 hospitals), 83,349 of them labelled IVPB. They record a volume in ml,
  not a dose, and repeat the order. They are a possible future source of
  administration times.
- `admissionDrug`: home medications before admission. It is used only to identify
  codes (MI-12).
- `treatment`: entries name drug classes and sometimes drugs, without doses or
  routes.
- Columns not used: `drugstopoffset`; `frequency`, except in MI-9 and MI-14;
  `loadingdose` (13 non-zero rows); `drugivadmixture`; `gtc`.
- The earlier attempt's mapping (85 names) was checked, not copied. It used
  categories outside CLIF 2.1 (e.g. potassium_repletion, lisinopril, naloxone),
  and its output had `given` on every row and `med_dose_unit` null on every row.

_Output:_ 1,403,763 rows for 130,350 of 166,355 hospitalizations, at 166
hospitals, in 99 categories.

- Largest categories: acetaminophen 208,151; fentanyl 111,627; morphine 101,860;
  vancomycin 99,892; lorazepam 86,914; hydromorphone 72,542.
- Groups: analgesia 562,714; CMS_sepsis_qualifying_antibiotics 410,092; steroid
  108,974; anxiolytic 100,511; sedation 97,235; other 62,533; antipsychotic
  43,807; paralytics 17,897. There are no vasopressor or car_t rows: eICU orders
  name neither of the two vasopressor-group drugs (hydroxocobalamin, methylene
  blue) nor any CAR-T product.
- Labels: order 772,989; PRN order 565,371; dispensing 65,403.
- Identified by name 929,997; by code 387,361; by a code named in other tables
  86,405.
- Validation: 0 errors and 4 warnings: required nulls in `med_dose` and
  `med_dose_unit` (24.95% each) and `med_route_category` (9.52%), and 100,209
  orders (7.14%) that start before admission (MI-3). No dose is outside clifpy's
  ranges, because MI-9 excludes the doses above them.

## RS: respiratory_support

**RS-1 Sources (Adopted, 2026-12-02).**

- `respiratoryCharting` (20,168,176 rows, 124,598 unit stays, 198 labels): the
  respiratory therapist flowsheet, with settings, observations, O2 device,
  ventilator mode, ventilator type and airway.
- `nurseCharting`: "O2 Admin Device" (1,296,498 rows, 128 hospitals) and "O2 L/%"
  (1,984,890 rows, 152 hospitals).
- `lab`: ventilator settings reported with blood gases: FiO2 (360,107 rows, 198
  hospitals; at 21 hospitals the only FiO2), PEEP, TV, Vent Rate, Pressure
  Support, Pressure Control and LPM O2.
- `respiratoryCare`: airway type, used only for tracheostomy (RS-10).

_Not used:_

- respiratoryCare ventilation start and end offsets: `ventendoffset` is set in
  157 rows, all in one unit stay;
- "RT Vent On/Off" (60,101 rows, 12 hospitals). A check found usable
  charted FiO2 at the same minute for 58,316 entries. The signal is still
  excluded and its use is open for review.
- `treatment` ventilation entries, which are care-plan items without times of
  use.

**RS-2 One row per hospitalization and minute, values as charted (Adopted).** A
row exists for every hospitalization minute at which a listed value was charted,
and each column holds the value charted at that minute or null. Nothing is
carried forward or interpolated.

- `recorded_dttm` is the flowsheet or result time on the hospital timeline (T-2),
  not the entry time (as V-7): `respchartoffset`, `nursingchartoffset`,
  `labresultoffset` or `respcarestatusoffset`. When two unit stays of one
  hospitalization chart at the same hospital minute, they share a row.
- Rows outside the hospital stay are kept, as in MC-13: 71,663 before admission
  (25,892 hospitalizations; median 110 minutes early, 4,825 more than 24 h early)
  and 3,571 after discharge (1,063 more than 24 h after).

(`hospitalization_id`, `recorded_dttm`) is unique by construction. That is
clifpy's composite key, which validation checks (G-3), and so does a test. _Why:_
clifpy's waterfall forward-fills device, mode and settings. Filling here would do
that twice and hide what was charted. _Rejected:_ forward-filling; ventilation
episodes from respiratoryCare, which has too few ventilation times.

**RS-3 Settings and observations (Adopted; RR (patient) for the project owner to
confirm).** For each CLIF column, the YAML lists eICU labels in precedence order;
lab sources also list the reported units they accept. At one minute the first
listed source with a value wins, then the latest entry on the hospital timeline,
then the highest row id (G-5). Labels and units are matched exactly.

- IPAP → `peak_inspiratory_pressure_set` (CLIF guide, step 8).
- PEEP, then PEEP/CPAP, CPAP and EPAP → `peep_set`.
- Peak Flow → `flow_rate_set`.
- Total RR, then f Total and Resp Rate Total → `resp_rate_obs`.
- Exhaled volumes → `tidal_volume_obs`.

_Not read:_

- "RR (patient)" (2,403,325 rows): the spontaneous rate. It is also charted for
  patients on nasal cannula or room air, and vitals already has respiratory rate.
- "TV/kg IBW", which is a ratio (median 7.5 mL/kg), except at hospitals 243–245
  (RS-13).
- "Exhaled MV" at hospitals 243–245, a copy of "Exhaled Vt" (RS-13).
- Inspired volumes: "Vti", "Adult Con Pt/Vent InspiratorTV" and "Tidal Volume,
  Delivered".
- "Inspiratory Pressure, Set", of which 78% are zeros.
- Alarms, trigger sensitivities, compliance and SaO2.

_Open._ A trial added NIV Setting Total RR_5 and NIV Setting Spont Exp Vt_5
after the currently accepted labels, using the existing volume normalization.
It populated 2,169 additional respiratory rates across 395 unit stays and
2,161 additional tidal volumes across 391 unit stays. The source units and
extreme values need review before adoption.

eICU records no inspiratory time in seconds (only a backup setting and a
percentage) and no measured PEEP, so `inspiratory_time_set` and `peep_obs` are
null. The care-data copies of "Plateau Pressure" (18,943 rows) and "Mean Airway
Pressure" (24,916 rows) repeat the main label's value at the same minute, in
every row but one each. _Rejected:_ the earlier attempt's label list, which
mapped RR (patient) to `resp_rate_obs` and named 17 labels that do not exist in
eICU (e.g. "Total PEEP Level", "Insp Time (s)"). That is why its `peep_obs` was
empty.

**RS-4 Device texts (Adopted; vocabulary for the project owner to confirm).**
`device_name` is the charted text, trimmed. `device_category` comes from exact
lists of normalised texts (trimmed, runs of spaces collapsed, lower case).

- _Review:_ every respiratoryCharting device text, and every nurse text charted
  at least 20 times, was reviewed by hand. That is 408 texts covering 99.6% of
  device rows.
- _Classified:_ 360 texts.
- _Dropped:_ 27 texts are numbers or flows that name no device, e.g. "2l" and
  "100" (2,386 source rows).
- _Unclear:_ 21 texts (1,577 rows), e.g. "ventilator/cpap", "blender" and
  "trach". For comparison, "ventilator/cpap" rows have a set tidal volume or
  pressure control within 60 minutes 12% of the time, against 36% for
  "ventilator". These texts and the 1,783 unlisted ones (8,059 source rows)
  are kept as `device_name` without a classified category. RS-8 may assign IMV
  at minutes with supporting ventilator evidence.

Vocabulary:

- Venturi masks → Other and T-pieces → Trach Collar, following the mCIDE 2.1
  category examples. The mCIDE 1.0 vocabulary and the UCMC mapping put Venturi
  under Face Mask.
- Oxymizer reservoir cannulas (27 spellings, 11,416 rows) → Face Mask, as in the
  mCIDE vocabulary.
- Aerosol or mist with no interface named ("cool aerosol", "misty ox") → Other.
  With an interface named ("cool aerosol mask", "cool aerosol trach mask") → that
  interface.
- Bag-valve devices (Ambu, BVM), blow-by and oxyhood → Other.
- "bipap/cpap" → NIPPV, as mCIDE maps "BiPAP/CPAP".
- A text naming two devices takes the one that sets the FiO2: venturi mask + NC →
  Other; NC + face tent → Face Mask; trach collar + high flow → Trach Collar.
- Ventilator texts that also give settings, e.g. "vent:ac22,300,+5" → IMV. Their
  modes and settings are not parsed.

_Why:_ exact lists can be reviewed and give the same result every run.
_Rejected:_

- regex classification at run time: a draft rule classed "trach collar" as IMV
  because it contains "ac";
- the earlier attempt's device map: 27 O2 Device values, snake_case categories,
  `t_piece` and `blow_by` as device categories, and Venturi → face mask.

**RS-5 Device precedence at one minute (Adopted).** A classified text outranks an
unclassified one. Then the source order applies:

1. respiratoryCharting "O2 Device";
2. "Oxygen Delivery Method";
3. "Non-invasive Ventilation Mode";
4. "Bipap Delivery Mode";
5. "RETIRED O2 Device";
6. nurseCharting "O2 Admin Device".

Ties are broken by the latest entry, then the highest row id. _Why:_ respiratory
therapists chart the device next to the settings. Only 179 rows pair a charted
non-IMV device with IMV settings (`tidal_volume_set` ≥ 100 or
`pressure_control_set` > 0); they keep the charted device.

**RS-6 Units (Adopted; amended 2026-12-08).**

- _FiO2, every source:_ values from 0.21 to 1 are fractions. Values from 21 to
  100 are percentages and are divided by 100. Other values are dropped, as
  neither: below 0.21, between 1 and 21 (0.53% of respiratoryCharting FiO2) or
  above 100. Until 2026-12-08 fractions started at 0, which gave 1,603 rows an
  FiO2 below 0.21, 1,576 of them 0. 1,190 minutes had nothing else and are no
  longer rows.
- _Charted text, every source:_ a trailing "%" and enclosing brackets are removed
  before the number is read, so "40%", "(4)" and "<4>" are numbers. "<0.25" and
  ">15.00" are censored values and are still not read. A value marked "%" is an
  FiO2 percentage. In an FiO2 or O2 flow source it becomes `fio2_set`, ranked
  after the FiO2 sources; elsewhere (10 rows, e.g. PEEP "100%") it is not read.
  _Why:_ the "%" says what the number is, and FiO2 is the only percentage among
  these settings. Until 2026-12-08 such texts were not read: about 14,800 FiO2
  texts, 814 of them in O2 flow sources (mostly "LPM O2"), and 191 NIV Setting
  Set_RR values such as "(4)". Reading them gives 13,855 rows an FiO2 they lacked
  (4,894 hospitalizations) and 177 a set rate, and adds 7,363 minutes.
- _Tidal volumes, set and observed, every label:_ values in (0, 3] are litres and
  are multiplied by 1000. The rest are mL. Litre values have a median of 0.45–0.5
  in every label: Set Vt (Drager) is 99.8% at or below 1, and Tidal Volume (set)
  has 1,971 such values, Exhaled TV (machine) 3,237 and Exhaled TV (patient)
  9,471. As with V-3's Fahrenheit rule, the size of the value identifies the
  unit.
- _Lab results:_ only the listed reported units are read. FiO2 reported in lpm →
  `lpm_set` (2,087 rows). LPM O2 reported in % → `fio2_set` (469). FiO2 reported
  in "%/L" or "% or L" is split as in RS-7. TV in L/min is not read (103 rows),
  because half are at or below 3, so it is neither mL nor L.
- _Everything else:_ as charted. Values outside clifpy's ranges are kept (V-5;
  figures under _Output_). The first version kept 22,616 "Exhaled MV" values
  above 40 L/min, 82% of them at hospital 243 and most of the rest at 244
  and 245. Those are tidal volumes charted under a minute-ventilation label and
  are no longer read (RS-13); 848 values above 40 remain.

**RS-7 O2 L/% holds a flow or a percentage (Adopted; for the project owner to
confirm; High Flow NC rule amended 2026-12-08).** nurseCharting "O2 L/%" records
either an O2 flow or an FiO2 percentage in one field.

- Unmarked values from 0 through 15 supply 1,436,168 candidate flows in
  L/min, including 34,419 on High Flow NC.
- Of 543,936 nursing values from 21 through 100, the rule excludes 5,718 on
  High Flow NC without a percent sign. The other 538,218 are candidate
  FiO2 fractions after division by 100. These counts precede source selection.
- The rule excludes 4,661 values strictly between 15 and 21, 122 above 100
  and three below zero.
- A percent marker rules out flow. The FiO2 range is 21–100 whether the value
  has a marker or leaves it implicit. High Flow NC requires the marker for
  this field to supply FiO2.
- The split ranks after every other `lpm_set` and `fio2_set` source.
- Of the 7,228 lab FiO2 results reported in "%/L" or "% or L", 820 qualify
  as flows, 6,402 as FiO2 (259 explicitly marked "%"), and six fall outside
  the ranges.

_Why:_ where the device is known, 99.8% of IMV values and 92.8% of NIPPV values
are at least 21, and 95.3% of nasal cannula values are at most 15. The nursing
device lookup alone covers 17.5% of O2 L/% rows at the same minute. _Consequence:_ a high-flow
cannula flow of 21 or more, charted at a minute without a device, becomes an
FiO2. _Rejected:_ dropping the label, which is the only O2 information at many
hospitals; using devices charted at other minutes.

**RS-8 IMV inferred from ventilator settings (Adopted; for the project owner to
confirm).** At a minute with no classified device, `device_category` is IMV if
any of these holds:

- `tidal_volume_set` ≥ 100 mL;
- `pressure_control_set` > 0;
- the charted mode is invasive: Assist Control-Volume Control, Pressure Control,
  Pressure-Regulated Volume Control, SIMV or Volume Support.

`device_name` stays null, or keeps an unclassified text. The current output
contains the following counts.

- 1,314,028 of the 1,933,984 IMV rows (67.9%) are inferred, including 33 with
  a device name.
- 34,266 of the 45,009 hospitalizations with IMV (76.1%) have only inferred IMV.

_Why:_ eICU rarely charts the device for ventilated patients. Of 42,646 unit
stays with ventilator settings (173 hospitals), only 20.5% have any device text.
127 of the 193 hospitals with IMV rows chart a device for under 10% of them.
Where a device is charted in the 4 hours before, a set tidal volume is IMV 98.1%
of the time and a pressure-control setting 98.7%. The CLIF guide (step 6) lets
the mode override the device, and these settings are the same kind of evidence.

_Not inferred:_

- from PEEP, rate or pressure support alone: next to a charted device, pressure
  support is IMV 78.6% of the time and NIPPV 12.5%;
- from an endotracheal tube in respiratoryCare: an airway is not proof of
  ventilation (e.g. T-piece trials), and 76% of ETT entries have a ventilator
  setting within 60 minutes anyway.

_Rejected:_ leaving the category null, since clifpy's waterfall infers IMV only
from a mode or from charted IMV neighbours, and eICU has few of either; inferring
at other minutes, which the waterfall does.

**RS-9 Modes (Adopted; the NIPPV/CPAP default for the project owner to
confirm).** `mode_name` is the charted text. Two respiratoryCharting labels, one
hospital each, are read in this order: "Mechanical Ventilator Mode" (4,708 rows)
and "Ventilator Support Mode" (2,838). `mode_category` maps their texts:

- ac/cmv, cmv → Assist Control-Volume Control;
- simv, simv+ → SIMV;
- pcv w/assist, pressure control → Pressure Control;
- apv (Hamilton adaptive pressure ventilation) → Pressure-Regulated Volume
  Control;
- cpap, ps, spontaneous → Pressure Support/CPAP;
- t-piece, trach mask → Blow by, as clifpy's waterfall maps T-piece;
- aprv → Other;
- "documentation undone" is dropped.

Where a NIPPV or CPAP device is charted without a mode, `mode_category` is
Pressure Support/CPAP and `mode_name` stays null (85,876 rows). The CLIF guide's
step 8 gives this mode for both categories. A mode does not change a charted
device. _Consequence:_ charted modes appear in only 7,544 rows. IMV rows almost
never have a mode, and clifpy reports that. _Rejected:_ parsing modes out of
device texts; the earlier attempt's spontaneous → volume support.

**RS-10 Tracheostomy where documented (Adopted).** `tracheostomy` is 1 or 0 only
where a source documents the airway at that minute; otherwise it is null. At one
minute, 1 wins over 0.

- _respiratoryCare airwaytype:_ Tracheostomy and Cricothyrotomy → 1. Oral ETT,
  Nasal ETT, Double-Lumen Tube and No Artificial Airway → 0. "Other" and empty
  values are not read.
- _respiratoryCharting:_ "Tracheostomy Type" and "Trachestomy Tube Size" → 1.
  "Endotracheal Tube Placement": tracheostomy or stoma → 1; oral endotracheal,
  teeth, gum, lip or naris → 0.
- _Device texts:_ the 22 that name a trach → 1 (CLIF guide step 5 checks
  device_name for "trach"); this includes "tc" and "tm". ETT texts → 0. T-pieces
  do not count, because they are also used with endotracheal tubes.

The result is 60,917 rows with 1 and 97,340 with 0. Forward-filling is left to
the waterfall so the ETL output preserves when the airway was documented.
_Open._ The current rule treats cricothyrotomy as a positive flag for a
surgical airway in the neck. Cricothyrotomy and tracheostomy are distinct
procedures. Dropping cricothyrotomy as positive evidence in a trial reduced
the positive flags by nine.

**RS-11 Other columns (Adopted).** `vent_brand_name` is respiratoryCharting
"Ventilator Type" as charted, from one hospital: G5 1,146; Galileo 1 559;
LTV1200 8. `device_id` is null, because eICU has no device identifiers.

**RS-12 Mapping checks (Adopted).** The transformer raises an error on any of
these:

- unknown or missing keys;
- a numeric column outside the schema;
- a source listed twice, or an unknown conversion;
- a lab source without units;
- a device, mode or inference category outside CLIF 2.1;
- a text that is not normalised or is listed twice;
- an airway text that is both present and absent;
- `flow_max` ≥ `percent_min`;
- a source with both `hospitals` and `not_hospitals`, a hospital list that is not
  a list of distinct IDs, or a hospital filter on an O2 flow-or-percent source
  (RS-13).

**RS-13 Labels with another meaning at hospitals 243, 244 and 245 (Approved,
2026-12-03).** At these three hospitals two labels hold other quantities than
their names say. A numeric source can therefore be limited to some hospitals
(`hospitals: [...]`) or exclude them (`not_hospitals: [...]`), by
`patient.hospitalid`.

- _"Exhaled MV" is the exhaled tidal volume there._ It equals "Exhaled Vt" at all
  22,014 minutes where both are charted, with a median of 510 mL, and "Measured
  Ve" (median 10.2 L/min) is the minute ventilation. Its 22,072 rows there are
  not read; `minute_vent_obs` comes from Measured Ve, and Exhaled Vt already
  gives `tidal_volume_obs`. The other hospitals contribute 556,996 of the
  579,068 source rows. Outside the three excluded hospitals the median is
  9.5 L/min and the 99th percentile is 19.9 L/min.
- _"TV/kg IBW" is the set tidal volume there._ The three hospitals contribute
  21,353 of the 1,024,017 source rows, with a pooled median of 500 mL. Site
  medians are 480–500 mL, 99.6–99.9% of values are multiples of 10, and no
  other set tidal volume label is charted at these hospitals. It is read
  as `tidal_volume_set`, after the
  other respiratoryCharting labels. Elsewhere it is the ratio (median 7.5),
  charted next to "Tidal Volume (set)" at 99.3% of its minutes, and is not read.

_Effect:_ IMV rows at hospitals 243, 244 and 245 rose from 1,193, 396 and 145 to
19,344, 2,882 and 817, because a set tidal volume now marks the ventilated
minutes (RS-8). `minute_vent_obs` values above 40 L/min fell from 22,616 to 848.
_Found by:_ the audit of the earlier attempt. _Rejected:_ reading these
hospitals' Exhaled MV as `tidal_volume_obs`, which adds 58 values not already
charted as Exhaled Vt; converting values, since no unit change turns a tidal
volume into a minute ventilation.

_Output._ 8,046,917 rows for 141,011 hospitalizations.

- `device_category`:
    - IMV 1,933,984 (24.0%, with 1,314,028 inferred);
    - Nasal Cannula 587,722;
    - Room Air 331,529;
    - NIPPV 76,349;
    - High Flow NC 58,916;
    - Trach Collar 49,509;
    - Face Mask 48,573;
    - Other 33,442;
    - CPAP 9,538;
    - null 4,917,355 (61.1%).
- Outside clifpy's ranges (kept, V-5): `tidal_volume_obs` 1.15%,
  `tidal_volume_set` 1.11%, `flow_rate_set` 0.47%, `pressure_control_set` 0.29%,
  `lpm_set` 0.24%, `minute_vent_obs` 0.13%, and every other column 0.11% or less.
- Validation: 0 errors and 35 warnings: 20 for required nulls, 14 for values
  outside clifpy's ranges, and 1 for the 75,543 rows (0.94%) outside the
  hospitalization (RS-2). Two of the required columns, `inspiratory_time_set` and
  `peep_obs`, are entirely null. Most settings apply only to ventilated rows.

## PA: patient_assessments

**PA-1 Sources (Adopted, 2026-12-02).** Four eICU tables chart assessments that
have a CLIF category:

- nurseCharting: the "Scores" flowsheet (GCS, sedation, pain and delirium scores)
  and the GCS, RASS and pain-tool items of the "Other Vital Signs and Infusions"
  flowsheet;
- nurseAssessment: Braden scale, Morse fall risk and train-of-four, charted at 14
  hospitals;
- respiratoryCharting: "WUA Patient Response/RASS Score", the RASS at a wake-up
  assessment;
- physicalExam: the GCS of the structured physical exam (PA-7).

_Not used:_ apacheApsVar and apachePredVar GCS, which are the worst values of an
APACHE day and have no time. Items without a CLIF category are listed in PA-12.
_Rejected:_ the earlier attempt's `patient_assessments_mapping_reference.csv`.
Only 15 of its 127 entries name an item that exists in eICU, and it uses 76 lower
snake_case categories, some of which (e.g. `pupil_size_l`) are not CLIF
categories.

**PA-2 Glasgow coma scale (Adopted).** Each component and the total come from
four nurse-charted items and the physical exam:

- Scores flowsheet: "Glasgow coma score" Eyes, Motor, Verbal and GCS Total. The
  total equals eyes + motor + verbal at 2,634,998 of the 2,635,000 minutes where
  both are charted.
- "Eye Opening", "Motor Response" and "Verbal Response": they carry no GCS label,
  but they sum to the Scores GCS total at 212,971 of 212,974 minutes, so they are
  GCS components.
- "Best Eye/Motor/Verbal Response": texts such as "4-->(E4) spontaneous" or
  "Withdraws" are mapped to scores as in the MIT-LCP `pivoted-score` query. Their
  total, "Score (Glasgow Coma Scale)", equals the sum of the components at
  250,498 of 250,499 minutes.

Non-scores:

- The total "Unable to score due to medication" (78,564 rows) and the verbal
  "Trached or intubated" (3,443) are kept as `text_value`, with `numerical_value`
  and `categorical_value` null (PA-10).
- Empty values are not read: 88,274 eyes, 88,156 motor, 107,082 verbal and 529
  totals.

Totals are not derived from components; 29,833 Scores minutes have components but
no total.

_Rejected:_ MIT-LCP's scores for three verbal texts: "Orientation/ability to
communicate questionable" → 5, "Clearly oriented/can indicate needs" → 5 and
"Clearly unresponsive" → 1 (1,251 rows). They are not GCS verbal responses, are
never charted with an eye response or a total, and "questionable" orientation is
not "oriented". These rows are not read.

**PA-3 Sedation scales (Adopted; SEDATION SCORE for the project owner to
confirm).**

- **"Sedation Score":** takes the scale charted with it at the same minute. All
  but 1 of 1,450,629 scores have one, and no minute has two.
    - RASS: 1,377,665 rows, values −5 to +4.
    - SAS: 51,827 rows, values 1 to 7.
    - Not read: MAAS (14,682) and Ramsay (6,454), which have no CLIF category.
- **"RASS":** 344,272 rows at 6 hospitals; read as RASS.
- **"SEDATION SCORE":** 264,608 rows at 13 hospitals; read as RASS. Its values
  are exactly the RASS range, −5 to +4, and all ten values occur. RASS is the
  only one of the four scales with negative scores. The item is never charted
  with a scale, and no hospital that charts it uses the other sedation items.
- **WUA RASS:** 2,112 rows; RASS.
- **Not read:** "Sedation Goal" (559,684), which is a target, not an assessment.

_Rejected:_ leaving out "SEDATION SCORE", which would remove RASS for 8,572
hospitalizations.

**PA-4 Pain scales (Adopted; for the project owner to confirm).** "Pain Score"
(2,410,507 rows at 112 hospitals) takes its tool from "Pain Assessment" charted
at the same minute.

Thirteen hospitals have a matching assessment row after the same-stay,
same-minute match and tie-break. Only one identifies a specific instrument,
and it also has scores without a named instrument. The other 12 provide only
placeholders. The 193,873 explicitly named scores consist of the following
source rows.

- "0-10" → `NRS` (122,815 rows);
- "CPOT - Adult Critical Care" → `cpot_total` (69,807 rows, one hospital);
- "Adult Nonverbal" → `NVPS` (775 rows);
- Faces (402), FLACC (72) and NIPS (2) have no CLIF category and are not read.

Scores with no tool named are read as `NRS`: 1,868,666 rows with no "Pain
Assessment" row, plus 347,968 where it holds WDL, X, "X." or "Selected
Assessment". Of the 2,318,934 final NRS rows, 2,196,119 (94.7%) are assigned
by this default. CPOT accounts for 36% of scores with a named tool at the one
informative hospital. The proportion of behavioral scores among unnamed
records is unknown. `assessment_name` shows whether a tool was charted
(PA-13). The final NRS output has 504 values outside 0–10.

Not read:

- the pain score −1: 20,514 rows at one hospital, where it is 24% of all pain
  scores, so it is a code rather than a score;
- pain goals: "Pain Goal" (884,726) and "Patient s Comfort/Function (Pain) GOAL
  At Rest" (390,275).

_Open._ Review whether to retain the presumed NRS scores, separately flag
them or exclude them from analyses that require a documented instrument.
Requiring a named instrument would limit those analyses to one hospital.

**PA-5 Delirium (Adopted).** "Delirium Score" takes the scale charted with it at
the same minute:

- **CAM-ICU** → `cam_total`. "Yes"/"YES" → `Positive` (34,061 rows); "No"/"NO" →
  `Negative` (205,306). The categorical values follow clifpy's demo data.
- **CAM-ICU "N/A"** (30,806) is no result and is not read. The RASS charted with
  it ranges across the whole scale (0 at 6,340 minutes, −5 at 3,582), so N/A does
  not only mean "unable to assess because sedated".
- **ICDSC** → `icsdc_total`, values 0–8 (17,251 rows). CLIF 2.1 has two
  categories with the same description, `ICSDC` and `icsdc_total`. `icsdc_total`
  is used, matching `cam_total` and `gcs_total`.
- **Not read:** the 475 scores with no scale charted, and "Symptoms of Delirium
  Present" (252,456 Yes/No rows at 12 hospitals), which names no tool.

**PA-6 Braden, Morse and train-of-four (Adopted).** These come from
nurseAssessment.

- **Braden scale:** the total and all six items. An item's `numerical_value` is
  the number its picklist text starts with, e.g. "1. bedfast" → 1. The total
  equals the sum of the items at all 154,071 complete forms. Not read:
    - 541 totals of 0 with no item charted, which are empty forms;
    - "Pressure Sore Risk", a band of the total.
- **Morse fall risk:** "Morse Fall Risk Total" → `Morse Fall Scale` (132,908
  rows, 0–125). Its six items and risk band have no CLIF category.
- **nurseCharting "Fall Risk":** 84,432 rows of Low/Medium/High; not read,
  because it names no tool and is not a Morse score.
- **Train-of-four:** "Number of Twitches" → `TOF`, e.g. "2/4" → 2 (1,283 rows).

Item texts are not copied into `categorical_value`, because the score determines
them.

**PA-7 Physical-exam GCS (Adopted; for the project owner to confirm; item order
corrected 2026-12-08).** The GCS of the structured physical exam is read: eyes,
motor, verbal and total. The source has about 241,000 rows per component
and 76,571 numeric totals. The observation uses item entry time
(`physicalexamoffset`) because eICU has no exam time.

- Exams marked "estimated due to meds" (6,930) are not read, because an estimated
  GCS is not an observation.
- The source has 13,326 "unable to score due to meds" entries. After the
  estimated-exam filter, 13,324 text entries and 76,275 numeric totals reach the
  rules. After precedence and deduplication, physical exams supply 13,151
  `gcs_total` text values ("Unable to score due to medication", PA-10) and
  73,974 numeric totals.
- _Why:_ it gives a GCS to 32,429 hospitalizations with no nurse-charted GCS:
  164,250 hospitalizations have a GCS against 131,821 without it. Most unit stays
  have a single exam (median 1).
- Among 73,574 final hospitalization-minutes with all four numeric GCS
  fields from physical exams, 5,070 totals differ from the component sum.
  The output preserves the charted values.
- _Rejected:_ nurse charting only.

_Correction (2026-12-08):_ the exam's total was listed before its Score item, so
at 987 minutes (758 hospitalizations) where an exam had both "unable" and a
number, the number won (PA-9). The Score item is now listed first. Of the 13,309
minutes with an "unable" exam, 13,251 now read "Unable to score due to
medication": 13,151 from the exam and 100 from nurse charting. At the other 58 a
nurse-charted number wins, because nurse charting is listed first. The replaced
numbers ranged from 3 to 15, and 986 of the 987 exams had no component scores.

**PA-8 Observation times (Adopted).** `recorded_dttm` is the flowsheet column
time (`nursingchartoffset`, `nurseassessoffset`, `respchartoffset`), as in V-7,
and the entry time for the physical exam. Rows outside the hospital stay are
kept, as in MC-13:

- 178,966 before admission, for 27,549 hospitalizations, 15,570 of them more than
  24 h early. The nurse-charted rows are a median of 149 minutes early.
- 6,918 after discharge.

**PA-9 One row per hospitalization, minute and category (Adopted).** When several
values fall on one key, the item listed first in the mapping wins. Ties then go
to the latest entry on the hospital timeline, then the highest row id (G-5).

- 10,975 keys had more than one value (11,016 rows dropped).
- 2,405 of those had differing values: `gcs_total` 1,154, `gcs_verbal` 414,
  `gcs_motor` 288, `gcs_eye` 275 and RASS 274.

_Why:_ clifpy's composite key for this table is (`hospitalization_id`,
`recorded_dttm`, `assessment_category`), and one value per category and minute
keeps score series unambiguous. The earlier attempt had 15.6% duplicate keys.
_Rejected:_ keeping every row.

**PA-10 Values as charted (Adopted; non-scores amended 2026-12-09).**

- Scores go in `numerical_value` and categorical results (CAM-ICU) in
  `categorical_value`. A text charted in place of a score, saying why there is
  none, goes in `text_value`: the GCS non-scores of PA-2 and PA-7 (95,090 rows).
  `text_value` is otherwise null, because these items hold no free text.
- There is no range filtering (V-5):
    - `NRS` has 500 values above 10 (up to 9,739) and 4 below 0, as well as 1,280
      non-integer scores such as 7.5;
    - `cpot_total` has 3 values above 8.
- clifpy's schema has no ranges for assessments, so validation does not report
  these values.

_Amended (2026-12-09):_ the GCS non-scores were in `categorical_value` until
then. CLIF's data dictionary gives `categorical_value` to categorical outcomes
(Pass/Fail, Yes/No) and `text_value` to "the textual explanation or notes from
the assessment component", and the GCS is a 3–15 score. CLIF-TableOne's SOFA
reads `gcs_total` from `numerical_value`, filling gaps with `categorical_value`
cast to a number (`modules/sofa/calculator.py`, on `main` at bf2c321 and on the
branches pushed that week). The text stopped its SOFA computation, and with it
the critically ill Table One. _Checked_ on a 1-in-7 patient sample with TableOne
a90950c and a8e7f1d: SOFA now completes, and the Table One reports it; with the
earlier output, SOFA failed at its first batch. _Rejected:_ dropping the rows,
which would lose why a GCS is missing.

**PA-11 Exact matching and mapping checks (Adopted).** Items, scales and values
are matched exactly. Each item's values are listed in a map, parsed as numbers,
or explicitly excluded, so a new spelling is left out rather than matched
silently. On load, the transformer raises an error for:

- an unknown key or table;
- a category outside CLIF 2.1;
- an item listed twice;
- a missing `name` on a two-level table, or a `name` on a one-level table;
- an item that has both a category and a scale;
- a map onto a non-number;
- a text listed twice;
- a number listed as a categorical result;
- an empty `estimated_exams` list.

**PA-12 Not mapped (Adopted).** These eICU items have no CLIF 2.1 category, or
one cannot be vouched for:

- "Level of Assistance": 515,931 rows of Independent … Total assist, a functional
  level, not AM-PAC, AMS or IMS.
- "Pain Present": 209,983 rows.
- nurseAssessment neurologic items: LOC, Orientation, Speech and Stimulus.
  Stimulus (spontaneous / sound / pain / unresponsive) could be AVPU or GCS eye
  opening.
- System assessments recorded only as WDL/X, e.g. "Neurological Assessment" and
  "Mental Status Assessment".
- Physical-exam mental status.
- The respiratory SAT and SBT items. Their link to CLIF's screen, delivery and
  pass/fail categories is unclear, and each comes from one to three hospitals:
    - "ETT Sedation Vacation" Y/N, 3,368 rows at one hospital;
    - "Weaning Assessment Criteria Collaboration", 2,691;
    - "CCU Ventilator Weaning Protocol Started", 1,864;
    - "Sedation Wean", 1,560;
    - "SBT Method", 1,435 rows at 3 hospitals;
    - "Sedation outcome", 1,058.

**PA-13 assessment_name (Adopted).** The name identifies the eICU item:

- nurseCharting and nurseAssessment: "label | name", e.g. "Glasgow coma score |
  GCS Total";
- items whose category comes from a charted scale or tool: the scale is appended,
  e.g. "Pain Score/Goal | Pain Score | CPOT - Adult Critical Care";
- respiratoryCharting: the label;
- physicalExam: the path without its value.

_Why:_ every row can be traced to its source, and rows whose tool was defaulted
(PA-4) can be told apart from those whose tool was charted.

_Output:_ 20,027,479 rows for 164,753 of 166,355 hospitalizations at 207
hospitals (45 MB, built in 8 s, about 5 GB peak memory).

| Category                                 |      Rows | Hospitalizations | Hospitals |
| ---------------------------------------- | --------: | ---------------: | --------: |
| `gcs_total`                              | 3,585,899 |          130,438 |       203 |
| `gcs_motor`                              | 3,527,545 |          163,171 |       207 |
| `gcs_eye`                                | 3,513,640 |          163,164 |       207 |
| `gcs_verbal`                             | 3,502,100 |          163,158 |       207 |
| `NRS`                                    | 2,318,934 |           67,058 |       112 |
| `RASS`                                   | 1,987,646 |           52,198 |        79 |
| `cam_total`                              |   239,367 |           22,830 |        55 |
| `braden_total` and each of its six items |   154,071 |           10,861 |        14 |
| `Morse Fall Scale`                       |   132,908 |            8,169 |        14 |
| `cpot_total`                             |    69,807 |            1,472 |         1 |
| `SAS`                                    |    51,827 |            1,603 |         7 |
| `icsdc_total`                            |    17,251 |            2,311 |         3 |
| `TOF`                                    |     1,283 |              140 |         9 |
| `NVPS`                                   |       775 |              175 |         1 |

Validation: 0 errors and 6 warnings. `categorical_value` is null in 98.8% of
rows, `numerical_value` in 1.7% and `text_value` in 99.5%, all allowed to be
missing. 504 NRS scores and 3 CPOT totals are outside clifpy's ranges, and
185,884 rows (0.93%) fall outside the hospitalization (PA-8).

## CS: code_status

**CS-1 Source (Adopted, 2026-12-02).** Code status comes only from the
`carePlanGeneral` group `Care Limitation`, an 11-item multi-select picklist:
243,234 rows from 183,928 unit stays of 134,874 patients. _Why:_ a search of
every text column of all 31 eICU tables finds code-status content only there.
Related items record something else and are not used:

- end-of-life discussions: `carePlanEOL` (1,433 rows) and a note item (335);
- palliative-care and ethics consults: `treatment` 3,783, `diagnosis` 858;
- a health-care proxy (202), a "Terminal" prognosis (822), and a comfort goal for
  pain (1,880);
- the ordered protocol "End of life" (1,637 rows in 1,252 unit stays).

eICU has no ICD codes for DNR status or palliative care. _Rejected:_ treating the
"End of life" protocol as a comfort-measures order. Its content is undocumented,
and in 700 of its 1,252 unit stays the Care Limitation list does not say comfort
measures.

**CS-2 One snapshot per save (Adopted).** eCareManager writes the whole picklist
at every save. The rows of one unit stay at one `cplitemoffset` are therefore one
snapshot, and each snapshot is one candidate status (214,464 snapshots). Repeated
items collapse. A snapshot holding both active and inactive items
(`activeupondischarge`) contains two saves made in the same minute, and only the
active items, the later save, are kept. This drops 643 rows from 452 snapshots,
all the last of their unit stay; 122 snapshots lose an item and 41 change
category (27 from DNR to Full). _Why:_ none of the 30,536 superseded snapshots
has an active item, and `cplgeneralid` does not order saves in time. _Rejected:_
one row per item, as in the earlier attempt, which gives conflicting categories
at 15,055 instants and can never yield `DNR/DNI`.

**CS-3 Category by precedence (Adopted).** The first matching rule in
`mappings/code_status.yaml` gives the category:

|   # | Snapshot contains                                                                          | Category   | Snapshots |
| --: | ------------------------------------------------------------------------------------------ | ---------- | --------: |
|   1 | Comfort measures only                                                                      | `AND`      |     4,812 |
|   2 | Do not resuscitate or No CPR, and No intubation                                            | `DNR/DNI`  |     6,689 |
|   3 | Do not resuscitate or No CPR                                                               | `DNR`      |    26,200 |
|   4 | No intubation and a partial limitation                                                     | `Other`    |        62 |
|   5 | No intubation                                                                              | `DNI_only` |       659 |
|   6 | a partial limitation: No cardioversion, No vasopressors/inotropes, No augmentation of care | `Other`    |       220 |
|   7 | Full therapy                                                                               | `Full`     |   175,811 |
|   8 | only No blood products, No blood draws or Advance directives                               | `Other`    |        11 |

_Why:_ a limitation ticked together with Full therapy (1,409 snapshots) is a new
limitation with the Full therapy box left ticked. The previous save was usually
Full therapy alone (843, against 253 with the limitation alone), and the next
save drops Full therapy rather than the limitation (633 against 118). _Rejected:_
`Other` for such mixed snapshots, which would report a different status.

**CS-4 Comfort measures → AND (Adopted).** _Why:_ the CLIF 2.1 ETL guide says
comfort-measures orders should map to allow natural death, and CLIF 3.0 moved
"Comfort Measures Only" to the `AND` examples. _Conflict:_ the 2.1.1 mCIDE CSV
still lists it as an example of `Other`. Both values validate.

**CS-5 DNR (Adopted).** "Do not resuscitate" and "No CPR" both withhold CPR →
`DNR`. With "No intubation" ticked as well → `DNR/DNI`. _Inference:_ when "No
intubation" is not ticked, intubation was not limited. _Rejected:_ "No CPR" →
`AND`, one of mCIDE's `AND` examples; in eICU it is one checkbox among the
limitations.

**CS-6 DNI_only (Adopted).** "No intubation" without a CPR or comfort item →
`DNI_only` (659 snapshots). If a partial limitation is also ticked → `Other`
(62). _Why:_ CLIF defines `DNI_only` as "perform CPR and other resuscitative
measures", which a snapshot withholding cardioversion, vasopressors or escalation
does not do. _Conflict:_ the data dictionary's example table maps "Do Not
Intubate" to `DNR/DNI`, which contradicts the category definitions.

**CS-7 Partial limitations and modifiers (Adopted).**

- No cardioversion, No vasopressors/inotropes and No augmentation of care,
  without a CPR, intubation or comfort item, → `Other`: a partial code, which
  CLIF 2.1 has no category for (220 snapshots). They also beat Full therapy. Next
  to DNR they only appear in the name.
- No blood products, No blood draws and Advance directives never change the
  category. On their own (11 snapshots), the status is `Other`. _Inference:_ Full
  therapy was unticked without naming a status.

_Rejected:_ No cardioversion → `DNR` (the earlier attempt) and No augmentation of
care → `DNR`; neither withholds CPR.

**CS-8 code_status_name (Adopted).** The snapshot's distinct items in the YAML's
fixed order, joined with `"; "`: 250 distinct names.

**CS-9 Start time (Adopted).** `start_dttm` is the save time (`cplitemoffset`) on
the hospitalization timeline; eICU has no separate order or effective time. Rows
outside the hospital stay are kept as recorded: 3,085 rows before admission (286
by more than 24 h) and 528 after discharge (10 by more than 24 h).

**CS-10 One timeline per hospitalization (Adopted).** The snapshots of all unit
stays of a hospitalization form one sequence. When two unit stays save in the
same hospital minute (27 minutes, 2 with different items), the later unit stay's
snapshot is kept: highest `unitvisitnumber`, then `patientunitstayid`.
_Inference:_ the later stay holds the current, carried-forward care plan.

**CS-11 Changes only (Adopted).** A snapshot identical to the previous one of its
hospitalization is dropped: 22,930 copies that eCareManager carries into the next
unit stay, and 5,277 re-saves. 2,563 rows that change only the name (e.g.
`Do not resuscitate` → `Do not resuscitate; No CPR`) are kept. _Why:_ CLIF's
`start_dttm` is when a status was initiated, and 97.2% of following unit stays
open with a copy of the previous stay's last snapshot. _Rejected:_ every save as
a row; de-duplicating on the category alone, which loses those 2,563 changes.

**CS-12 activeupondischarge (Adopted).** Used only for the same-minute rule of
CS-2. It marks the snapshot in effect when the patient left the unit and adds
nothing else. The last snapshot is inactive in 3,882 final unit stays, 3,832 of
which went on to another hospital unit. _Inference:_ their care plan was carried
to a unit outside eICU-CRD, so their last status is kept and not ended.

**CS-13 Several hospitalizations per patient (Adopted; for the project owner to
confirm).** All rows are kept, changes are computed per hospitalization, and
identical rows from two hospitalizations of one patient are merged (9 rows).
_Consequence:_ `code_status` has no `hospitalization_id`, and on the T-3 calendar
a patient's same-year hospitalizations overlap.

- The rows of overlapping hospitalizations interleave for 14,539 patients (42,094
  rows).
- For 4,105 hospitalizations (2,984 patients), a patient-level as-of lookup
  returns another hospitalization's status after the hospitalization's own first
  row.
- One patient-minute holds two different statuses, saved in two overlapping
  hospitalizations; both rows are kept.

Analyses that attribute code status to a hospitalization should exclude patients
whose `clif_hospitalization` intervals overlap. _Rejected:_ dropping these
patients, who are selected by having limitations; computing changes over a
patient's pooled rows, which drops a hospitalization's first status when another
hospitalization charted the same status just before.

**CS-14 Coverage and unused categories (Adopted; amended 2026-12-03).** The ETL
guide keeps code status only for patients with a `hospitalization_id` in ADT.
This conversion applies no such filter. 61 patients have no ADT row because their
only unit stays are zero-length (A-3), and they keep their 29 rows. 5,991
hospitalizations (4,493 patients) have no Care Limitation charting and get no
rows. No `Presume Full` is invented. `DNAR`, `UDNR` and `DNAR/DNI` have no eICU
equivalent.

**CS-15 Earlier mapping not reused (Adopted).** Its entry `Do Not resuscitate`
never matched the source value `Do not resuscitate`, so all 35,679 DNR rows came
out as `other`. It also mapped No cardioversion to `dnr`, missed No blood draws,
used snake-case values, and mapped item by item.

_Output:_ 186,221 rows for 134,874 patients: `Full` 152,186; `DNR` 22,973;
`DNR/DNI` 5,739; `AND` 4,476; `DNI_only` 577; `Other` 270.

## DX: hospital_diagnosis

**DX-1 Source: documented ICU diagnoses, not billing codes (Adopted, 2026-12-02;
for the project owner to confirm).** The table is built from eICU `diagnosis`:
2,710,672 entries for 173,109 unit stays (157,581 hospitalizations, 207
hospitals). Each entry is a diagnosis that clinicians documented during the ICU
stay, with the ICD codes eCareManager attaches to it.

_Conflict:_ CLIF defines `hospital_diagnosis` as finalized billing diagnoses. The
eICU documentation says these diagnoses "may or may not be consistent with
diagnoses that were coded and used for professional billing", and eICU has no
billing codes at all. _Why:_ they are the only coded diagnoses in eICU, and
clifpy's comorbidity scores (Charlson, Elixhauser) read this table's ICD-10-CM
codes. _Caveat:_ diagnoses documented before or after the ICU stay are missing.
Do not treat the table as a complete billing record. `hospital_diagnosis: 0` in
`config.yaml` turns it off. _Rejected:_ writing no table, as for
`patient_procedures` (PP-1), which would leave eICU with no comorbidity source in
CLIF.

Of 141,452 represented hospitalizations, 40,125 have no primary flag set
and 96,785 have multiple flagged codes, including parallel ICD representations.
The flags do not identify a single principal billing diagnosis. POA is null
throughout the output (DX-6). Use of this proxy in a strict CLIF export is open.

**DX-2 Entries without a code are not read (Adopted).** 431,959 entries (15.9%)
have an empty code field. The most common are:

| Diagnosis                         | Entries |
| --------------------------------- | ------: |
| "diabetes mellitus"               |  44,491 |
| "diabetes mellitus\|Type II"      |  13,570 |
| anemia                            |  31,667 |
| pain                              |  26,689 |
| "hypotension / pressor dependent" |  19,110 |
| coronary artery disease           |  16,441 |

`diagnosis_code` is required. _Rejected:_ borrowing codes from other entries with
the same diagnosis string, which would invent codes the source does not give.

**DX-3 Code formats from the code pattern (Adopted).** The code field is split at
commas, and each code is classified by the first matching pattern:

- ICD-9-CM: numeric codes such as 518.81 (2,315,819); E-codes with three digits,
  such as E980.2 (11,069); V-codes, such as V42.7 (3,741).
- ICD-10-CM: a letter, a digit and a letter or digit, with an optional suffix,
  such as J96.00 or E87.0 (2,221,764).

The usual entry holds one ICD-9-CM and one ICD-10-CM code for the same diagnosis
("518.81, J96.00": 2,099,165 entries). In every multi-code entry the ICD-9 codes
come before the ICD-10 codes, which confirms the classification. The four V-codes
are ICD-9: they precede an ICD-10 code, e.g. "V08, Z21".

_Not read:_ "31.1" (2,703 entries, "Tracheostomy performed during this
admission"), an ICD-9 procedure code, not a diagnosis.

**DX-4 Primary diagnosis (Adopted).** `diagnosispriority` maps Primary → 1, and
Major and Other → 0. A code is primary if any entry of the hospitalization
carrying it is Primary.

- 125,934 hospitalizations have a Primary entry.
- 20,862 of them have more than one distinct primary code set, because the
  primary diagnosis was re-entered or changed during the stay or in another unit
  stay.
- An unlisted priority is an error.

_Why:_ Primary is the top of eICU's three-level ranking, and eICU records no
single principal diagnosis. _Rejected:_ keeping only the earliest or the last
Primary entry, which would require guessing which one billing would have chosen.

**DX-5 One row per hospitalization, code and format (Adopted).** Codes are pooled
across a hospitalization's unit stays and entries. Repeated codes become one row,
e.g. "486, 486, 486, J18.9". Each diagnosis therefore usually appears twice, once
per code system.

_Why:_ clifpy's comorbidity scores read only ICD-10-CM codes, while ICD-9-CM was
the billing standard for most of 2014–2015. _Caveat:_ count diagnoses within one
`diagnosis_code_format`, never across both. _Rejected:_ keeping one format, which
would either break clifpy's comorbidity scores or drop the era's standard codes.

**DX-6 present-on-admission is not available (Adopted; for the project owner to
confirm).** `poa_present` is null in every row, and validation warns that a
required column is entirely null.

_Conflict:_ the CLIF ETL guide keeps only rows whose POA is Yes or No. Followed
literally, the table would be empty. _Rejected:_ inferring POA from how soon
after unit admission the diagnosis was entered. POA refers to hospital admission,
and diagnoses entered on the first ICU day may have developed in hospital before
the ICU stay.

**DX-7 Codes as given (Adopted).** Codes keep eICU's dotted form; clifpy strips
the dots when it matches codes. Some codes are not complete billable codes:

- 52 of the 807 ICD-10-CM codes (47,059 rows) are three-character categories,
  such as J45;
- injury and poisoning codes have no seventh character, such as T40.60 (99 codes,
  16,862 rows).

They are kept, because category-level codes still match comorbidity prefixes.

**DX-8 Other diagnosis sources are not used (Adopted).** `admissionDx` (APACHE
admission diagnosis), `pastHistory` and `apachePredVar.admitdiagnosis` hold
diagnosis texts without ICD codes. _Rejected:_ mapping those texts to ICD codes,
which would invent a crosswalk.

**DX-9 A wrong sodium code is corrected (Approved, 2026-12-03).** eICU attaches
E87.0 ("Hyperosmolality and hypernatremia") to four hyponatremia diagnoses. For
those diagnosis strings only, E87.0 becomes E87.1 ("Hypo-osmolality and
hyponatremia"), via `code_corrections` in `mappings/hospital_diagnosis.yaml`:

| Diagnosis string                            | Codes in eICU       | Entries |
| ------------------------------------------- | ------------------- | ------: |
| renal\|electrolyte imbalance\|hyponatremia  | 276.1, E87.0, E87.1 |   8,684 |
| …\|hyponatremia\|due to renal disease       | 276.1, E87.0        |     159 |
| …\|hyponatremia\|due to diuretics           | 276.1, E87.0        |     128 |
| …\|hyponatremia\|due to elevated ADH levels | 276.1, E87.0, E87.1 |      72 |

_Why:_ the text and the ICD-9 code 276.1 ("Hyposmolality and/or hyponatremia")
both say hyponatremia, and every hypernatremia string in eICU carries 276.0 with
E87.0. Of all 45 strings with E87.0 or E87.1, these four are the only mismatches.
_Effect:_ E87.0 rows fell from 3,489 to 1,449 (primary from 149 to 43), and E87.1
gained 2. A correction must keep the code's format, and it applies to one
diagnosis string. _Found by:_ the audit of the earlier attempt. _Rejected:_
dropping E87.0 for these strings without adding E87.1, which would leave the two
strings without an E87.1 with no ICD-10-CM code.

_Output:_ 1,008,830 rows for 141,452 of 166,355 hospitalizations at 207
hospitals, built in under a second.

| Format  |    Rows | Distinct codes | Hospitalizations | Rows with primary = 1 |
| ------- | ------: | -------------: | ---------------: | --------------------: |
| ICD9CM  | 513,756 |            882 |          140,883 |               125,081 |
| ICD10CM | 495,074 |            807 |          139,613 |               117,392 |

A primary code is present for 100,403 hospitalizations in ICD-9-CM and 97,425 in
ICD-10-CM. Validation: 0 errors and 1 warning, `poa_present` entirely null
(DX-6).

## MB: microbiology_culture

**MB-1 clifpy 2.1 layout (Adopted, 2026-12-02).** The columns of clifpy 2.1's
`microbiology_culture` schema (G-1, G-2). The CLIF 2.1 DDL and data dictionary
also list `organism_name` and `lab_loinc_code`, but clifpy's 2.1 schema does not,
so neither is written. The eICU organism text therefore survives only through the
YAML mapping, which is one-to-one except where noted in MB-6 and MB-7. eICU has
no LOINC codes in any case. `method_name` is null, because eICU names no method.

**MB-2 Source and rows (Adopted).** eICU `microLab` has 16,996 rows at 2,923 unit
stays in 22 of the 208 hospitals. Each row is one culture, organism and
antibiotic tested:

- a culture is a unit stay, `culturetakenoffset` and `culturesite`, giving 7,167
  cultures;
- a culture has up to 8 organisms, giving 8,525 (culture, organism) pairs;
- there is no culture or isolate ID.

A CLIF row is one organism found at one collection time in one fluid category:
one row per hospitalization, `collect_dttm`, `fluid_category`,
`organism_category` and `organism_group`. This is CLIF's definition of
`organism_id`; the group is part of the key because "Other" has no category
(MB-7).

As a result, 8,499 pairs (after MB-8) become 8,399 rows:

- 13 rows combine two culture sites of one fluid category at one time (6 blood, 6
  urine, 1 sputum), and `fluid_name` joins them with "; ";
- the other merges are organisms that share a category and group in one culture,
  mostly the three "gram positive cocci" labels, and in one wound culture "mixed
  flora" with "gram negative cocci";
- two isolates of one organism in one culture cannot be told apart and are one
  row (MS-4).

_Rejected:_ one row per eICU culture site and organism. It keeps the two blood
sites apart, but it makes two `organism_id`s for one CLIF organism, fluid and
time.

**MB-3 organism_id (Adopted).** The smallest `microlabid` of the eICU rows in the
CLIF row, as text. It is deterministic (G-5) and traceable to eICU, and
`microbiology_susceptibility` gets the same ID from the same rows (MS-1).

**MB-4 Times (Adopted).** `collect_dttm` is `culturetakenoffset` on the hospital
timeline (T-2). eICU records no order or result time, so `order_dttm` and
`result_dttm` are null, reported as 2 `required_all_null` warnings. clifpy's
sepsis-event code reads only `collect_dttm`.

Rows outside the hospitalization are kept, as in MC-13:

- 1,869 rows fall before hospital admission, 1,744 of them within a day (cultures
  taken before admission, e.g. in the ED);
- 14 fall after discharge, 4 of them at offsets 26 to 85 years after discharge,
  which are kept as recorded.

_Rejected:_ copying the collection time into the order or result time.

**MB-5 Fluids (Adopted).** The 20 culture sites map as follows:

| eICU `culturesite`                                       | `fluid_category`               |
| -------------------------------------------------------- | ------------------------------ |
| Blood, Venipuncture; Blood, Central Line                 | `blood_buffy`                  |
| Sputum, Tracheal Specimen; Sputum, Expectorated          | `respiratory_tract`            |
| Bronchial Lavage                                         | `respiratory_tract_lower`      |
| Nasopharynx                                              | `nasopharynx_upperairway`      |
| Urine, Catheter Specimen; Urine, Voided Specimen         | `genito_urinary_tract`         |
| Wound, Decubitus; Wound, Drainage Fluid; Wound, Surgical | `woundsite`                    |
| Abscess                                                  | `skin_rash_pustules_abscesses` |
| Skin                                                     | `skin_unspecified`             |
| Stool                                                    | `feces_stool`                  |
| Rectal Swab                                              | `gastrointestinal_tract`       |
| Peritoneal Fluid                                         | `peritoneum`                   |
| Pleural Fluid                                            | `pleural_cavity_fluid`         |
| CSF                                                      | `meninges_csf`                 |
| Bile                                                     | `gallbladder_billary_pancreas` |
| Other                                                    | `other_unspecified`            |

_Why:_ these follow CLIF's category descriptions:

- `respiratory_tract` includes endotracheal and tracheostomy aspirates, while
  `respiratory_tract_lower` is bronchoscopy or mini-BAL below the carina;
- `genito_urinary_tract` includes in-and-out and Foley catheter urine, while
  `kidneys_renal_pelvis_ureters_bladder` is for invasive samples;
- "RECTAL SWAB" is CLIF's own example for `gastrointestinal_tract`.

"Abscess" (80 rows) names no body site. `skin_rash_pustules_abscesses` is the
only category that names abscesses. _Rejected:_ `woundsite`, which the earlier
attempt used, and `other_unspecified`. An unlisted site is an error.

**MB-6 Organisms (Adopted).** The YAML maps each of eICU's 42 organism texts to
an (`organism_category`, `organism_group`) pair:

- species go to CLIF's genus_species category, correcting eICU's spellings
  ("Acinetobacter baumanii", "Enterococcus fecium", "Stenotrophomonas
  maltophila", "Neisseria meningitides");
- Gram morphotypes go to CLIF's `gram_*` categories. "Gram positive cocci", "… -
  in clusters", "… - in chains" and "gram positive diplococci" are all
  `gram_positive_cocci`, as in CLIF's examples ("gram positive cocci in pairs,
  chains, and clusters");
- a species missing from CLIF's list gets the genus category: "Campylobacter
  fetus" → `campylobacter_sp`;
- "Proteus mirabilis (indole +)" → `proteus_mirabilis` (amended 2026-12-02). The
  label contradicts itself, since _P. mirabilis_ is indole-negative, but the
  antibiotic results fit _P. mirabilis_: ampicillin susceptible in 9 of 12 tests
  and cefazolin in 9 of 10, while the indole-positive _P. vulgaris_ and _P.
  penneri_ are intrinsically resistant to both. _Rejected:_ `proteus_sp` (the
  first version), which discards the species the results support;
- "Clostridium difficile" → `clostridioides_difficile` (MN-2).

Groups are the NIH CDE groups. CLIF lists the 108 groups but publishes no
category-to-group map, so the YAML states the group for each organism. For
example, _S. aureus_ → `staphylococcus_coag_pos`, coagulase-negative
staphylococci → `staphylococcus_coag_neg`, and _P. aeruginosa_ →
`pseudomonas_wo_cepacia_maltophilia`. Two cases need explaining:

- _Candida glabrata_ → `torulopsis_galbrata` (_Torulopsis glabrata_ is its old
  name);
- Proteus has no NIH group and goes to `bacteria_other`.

An unlisted organism is an error.

**MB-7 Unnamed organisms (Adopted; for the project owner to confirm).**

- "Other" (1,561 pairs, 18.6% of rows): eICU names no organism. These rows keep a
  null `organism_category` and get the NIH group `other_organism`, reported as a
  `required_nulls` warning. They are mostly nasopharynx (568), tracheal (317) and
  rectal-swab (186) cultures, which are probably screening tests. 167 have
  antibiotic results in eICU (166 for a named antibiotic, MS-6) and 64 are blood
  cultures. _Rejected:_ `bacteria_other`, since the kind of organism is unknown.
  The audit of the earlier attempt recommended it, while noting that these rows
  could be fungal, viral or screening results. Also rejected: excluding them,
  which would lose those cultures and their susceptibilities.
- "mixed flora" (384 pairs) → `bacteria_other`. CLIF has no flora category, and
  its example for `bacteria_other` is a mixed growth ("four or more strains of
  aerobic gram positive organisms present"). Its group depends on the fluid
  (`groups_by_fluid`, amended 2026-12-02): `pharyngeal_respiratory_flora` in
  respiratory and nasopharyngeal samples (354: expectorated 243, tracheal 69, BAL
  42), and `bacteria_other` elsewhere (30: other site 17, wounds 7, urine 3,
  abscess, pleural fluid and central-line blood 1 each). The flora group lets
  analyses separate respiratory flora from pathogens; the first version gave it
  to the 30 non-respiratory samples too.
- "gram negative cocci" (8) → `bacteria_other`, `bacteria_other`, because CLIF
  has no Gram-negative cocci category.

_Open._ The single-group quality check in CLIF 2.1 conflicts with the current
fluid-dependent grouping. In the final culture output, `bacteria_other` has
354 rows in `pharyngeal_respiratory_flora` and 37 in group `bacteria_other`.
All 1,561 culture rows with a null organism category receive an `organism_id`,
and 166 of those IDs link to 1,867 susceptibility rows. Review whether to
retain these results in a separate product when the organism is unidentified.

**MB-8 Urinary antigen results are not cultures (Adopted; for the project owner
to confirm).** Legionella in urine (10 rows) and _S. pneumoniae_ in urine (16
rows) are excluded as presumed antigen tests based on the organism and
specimen. The source has no test method, none of these entries has a
susceptibility result, and all come from 5 hospitals. CLIF 2.1 has no antigen method
(culture, Gram stain and smear for cultures; PCR for three organisms in
`microbiology_nonculture`), so these results have no CLIF 2.1 table. _S.
pneumoniae_ from other sites (30 pairs, 15 with susceptibilities) is kept.

**MB-9 Method: culture (Adopted).** Every row has `method_category` `culture`.
Gram-morphotype organisms are culture identifications to the Gram level: some
have susceptibilities, e.g. 33 rows for "gram negative rods". _Rejected:_
`gram_stain`, since eICU does not say the result came from a stained smear.

**MB-10 Other sources are not used (Adopted).** `carePlanInfectiousDisease`
records an infection site, how certain it is, the response to therapy and the
treatment, not culture results. `lab` and `customLab` hold no culture results.

_Output:_ 8,399 rows for 2,797 hospitalizations (2,565 patients) at 22 hospitals,
built in under a second. There are 2,202 blood rows at 2,056 blood-culture times
for 1,024 hospitalizations.

| `organism_group`                 |  Rows |
| -------------------------------- | ----: |
| `no_growth`                      | 4,205 |
| `other_organism` (category null) | 1,561 |
| `gram_positive_cocci`            |   566 |
| `gram_negative_rod`              |   381 |
| `pharyngeal_respiratory_flora`   |   354 |
| `staphylococcus_coag_pos`        |   344 |
| `escherichia`                    |   145 |
| `yeast`                          |   142 |
| 23 other groups                  |   701 |

Validation: 0 errors and 5 warnings: `order_dttm` and `result_dttm` entirely
null; `organism_category` null in 18.6%; clifpy's composite key repeated; and
22.4% of collections outside the hospitalization (MB-4), which clifpy's
assessment reports as an error. clifpy's composite key (`hospitalization_id`,
`collect_dttm`, `organism_category`, `result_dttm`) omits the fluid. It repeats
for 538 rows (6.4%; 272 beyond the first row of each key), e.g. blood and urine
both without growth at one time, which clifpy reports as a warning; its error
threshold is 10%.

## MS: microbiology_susceptibility

**MS-1 The rows and organism_id of microbiology_culture (Adopted, 2026-12-02).**
The transformer reads `microLab` through
`MicrobiologyCultureTransformer.isolates()` with `microbiology_culture.yaml`. So
a susceptibility row exists only for an organism in the culture table, and the
urinary antigen exclusions (MB-8) apply to both tables. Every `organism_id` is in
`microbiology_culture`, which clifpy's relational check requires.

**MS-2 Antimicrobials (Adopted).** The 45 named eICU antibiotics map one-to-one
to CLIF categories. The spelling "meropenam" → `meropenem`; "penicillin G" →
`penicillin`, whose CLIF examples include "Pen G"; "imipenem/cilastatin" →
`imipenem`, since cilastatin is not an antimicrobial. The antibiotic "Other" (584
rows) is not read, because `antimicrobial_category` is required and the drug is
unnamed. Those 584 rows include all 9 rows without a result. An unlisted
antibiotic is an error.

**MS-3 Results (Adopted; for the project owner to confirm).** Sensitive →
`susceptible` (6,005 rows), Resistant → `non_susceptible` (1,651), Intermediate →
`non_susceptible` (180). A missing result would be `NA`, but after MS-2 none
occurs.

_Why:_ CLIF 2.1 has no intermediate category, and CLIF defines `non_susceptible`
as "resistance or reduced response". The international MDR/XDR definitions count
intermediate as non-susceptible, and clifpy's MDRO flags treat intermediate as
resistant.

_Rejected:_ `indeterminate`, which CLIF describes as a result "not clearly
susceptible or resistant; may require repeat testing", i.e. an equivocal test
rather than an intermediate MIC.

**MS-4 One row per organism and antimicrobial; the most resistant result wins
(Adopted).** One row per `organism_id` and `antimicrobial_category`, clifpy's
composite key. 286 keys have more than one eICU row: two isolates of one organism
in one culture (MB-2), repeated panels, or merged sites. In 77 of them the
results disagree: 69 resistant vs sensitive, 4 with all three results, and 4
intermediate vs sensitive. Precedence is `non_susceptible` > `indeterminate` >
`susceptible` > `NA`, as listed in the YAML. _Why:_ a resistant isolate in the
culture is what treatment must cover; this is the usual cumulative-reporting
convention. _Rejected:_ keeping both rows, which breaks clifpy's key; taking the
latest or first row, since the rows have no order.

**MS-5 Names (Adopted).** `antimicrobial_name` and `susceptibility_name` keep
eICU's text. `susceptibility_name` lists the results behind the chosen category,
so 6 rows read "Intermediate; Resistant". `sensitivity_name` is null, because
eICU records no MIC or zone diameter.

**MS-6 Organisms without a category keep their results (Adopted).** 166 "Other"
organisms (MB-7) have 1,867 susceptibility rows. They are kept, because their
`organism_id` and fluid are known.

_Output:_ 6,832 rows for 732 organisms and 45 antimicrobial categories, from
7,261 eICU rows: `susceptible` 5,235 and `non_susceptible` 1,597 (Resistant
1,439, Intermediate 152, both 6). The most tested organisms are _E. coli_ (118
organisms, 1,399 rows), _S. aureus_ (170, 1,311), _K. pneumoniae_ (70, 792) and
_P. aeruginosa_ (66, 482). Validation: 0 errors and 0 warnings.

## MN: microbiology_nonculture

**MN-1 Not available from eICU (Adopted, 2026-12-02).** CLIF 2.1's nonculture
table holds PCR results (`method_category` `pcr` only) for three organisms: _C.
difficile_, SARS-CoV-2 and RSV. eICU has:

- `lab` "Clostridium difficile toxin A+B": 109 rows, 97 unit stays, 7 hospitals.
  This is a toxin immunoassay, not PCR. 88 rows have no result, and 21 hold bare
  numbers (0.25 to 4) with no unit or interpretation, so no `result_category` can
  be read.
- `lab` "Legionella pneumophila Ab" (28 rows), which is serology.
- `customLab` influenza A and B antigens (29 rows) and one "MRSA DNA PCR", for
  organisms outside CLIF's list.

There is no RSV test, and the data predate SARS-CoV-2.
`uv run main.py run --tables microbiology_nonculture` says so, and no file is
written (as PP-4).

**MN-2 microLab C. difficile stays a culture result (Adopted).** The 95 _C.
difficile_ pairs in `microLab` (93 in stool) were probably toxin or PCR tests.
They are kept in `microbiology_culture`, because `microLab` is eICU's culture
table and CLIF's culture list includes `clostridioides_difficile` (MB-6, MB-9).
_Rejected:_ moving them to `microbiology_nonculture` with method `pcr`, which
would invent the method.

## CR: crrt_therapy

**CR-1 clifpy 2.1 layout and vocabulary (Adopted, 2026-12-02).** The columns of
clifpy 2.1's `crrt_therapy` schema, with `crrt_mode_category` one of `scuf`,
`cvvh`, `cvvhd`, `cvvhdf` and `avvh` (G-1). The schema has no composite key.

**CR-2 Source: two treatment strings, matched exactly (Adopted).**

| eICU `treatmentstring`     | `crrt_mode_category` | Entries | Unit stays | Hospitals |
| -------------------------- | -------------------- | ------: | ---------: | --------: |
| renal\|dialysis\|C V V H D | `cvvhd`              |   5,563 |      1,138 |        77 |
| renal\|dialysis\|C V V H   | `cvvh`               |   1,550 |        330 |        44 |

`crrt_mode_name` keeps the eICU string. _Why:_ these are the only treatment
strings that name a continuous veno-venous therapy. A case-insensitive search for
dialysis, filtration, CRRT, SLED and "continuous" finds 55 strings, and no other
spelling of these two. Most of the 55 are other therapies, such as continuous
insulin.

**CR-3 Other renal treatments are not CRRT (Adopted).** Not read:

- intermittent hemodialysis: 4 strings, e.g. "renal|dialysis|hemodialysis"
  (16,916 entries);
- peritoneal dialysis (5 strings);
- dialysis catheter insertion, dialysis access surgery and arteriovenous shunts;
- dialysis for hyperkalemia or hyperphosphatemia, of unspecified type (3
  strings), and "drug removal measures|hemodialysis";
- "renal|dialysis|C A V H D" (12 entries, 9 unit stays).

"C A V H D" is continuous *arterio*venous hemodialysis. CLIF has no category for
it: `avvh` is _accelerated_ veno-venous hemofiltration (ARRT or PIRRT in the
mCIDE list). Four of the 9 unit stays also have a CVVH or CVVHD entry.

Other tables with dialysis or CRRT items are not read either:

- physicalExam "I&O (ml)/Dialysis Net" (172,723 rows), a net volume;
- note "Catheter Insertion/Dialysis", which are procedure notes;
- carePlanGeneral "Hypervolemic - dialyze/filter" and "Dialysis", which are
  plans;
- infusionDrug "CRRT Replacement Fluid" (3 rows).

nurseCharting, nurseAssessment and nurseCare have no CRRT item.

**CR-4 Mode only; settings are null (Adopted; for the project owner to
confirm).** These columns are null on every row: `blood_flow_rate`,
`pre_filter_replacement_fluid_rate`, `post_filter_replacement_fluid_rate`,
`dialysate_flow_rate`, `ultrafiltration_out`, `dialysis_machine_name` and
`device_id`. Validation reports this as 5 `required_all_null` warnings.

_Why:_ eICU records no CRRT setting in any table. intakeOutput has CRRT and
dialysis cells, such as "Output (ml)|Hemofiltration", "Ultrafiltration", "CRRT
Out", "Effluent" and "Dialysis (ml)|In/Out". But they hold volumes per charting
interval, not the hourly rate `ultrafiltration_out` asks for, and they carry no
mode. Most are at unit stays with no CVVH or CVVHD entry: 5,245 of the 5,752 unit
stays with any of these cells, among them 4,948 of the 5,337 with "Dialysis (ml)"
volumes and 201 of the 206 with "Hemofiltration" output (CR-7).

_Rejected:_

- not building the table, which would lose CRRT for 1,344 hospitalizations;
- deriving `ultrafiltration_out` from interval volumes;
- filling typical settings.

**CR-5 Ambiguous ultrafiltration and SLED entries are not mapped (Adopted; for
the project owner to confirm).**

- "renal|dialysis|ultrafiltration (fluid removal only)": 4 strings, 391 entries,
  115 unit stays, 41 hospitals. These may be slow continuous ultrafiltration
  (`scuf`) or isolated ultrafiltration on an intermittent machine. Of the 115
  unit stays, 55 also have intermittent hemodialysis, 27 have CVVH or CVVHD, and
  48 have neither.
- "renal|dialysis|SLED": 46 entries, 12 unit stays, 9 of them with intermittent
  hemodialysis. SLED is a prolonged intermittent _dialysis_, whereas CLIF's
  `avvh` is a hemofiltration.

_Rejected:_ ultrafiltration → `scuf` and SLED → `avvh`. Either is a one-line YAML
change if the project owner prefers it.

**CR-6 Times and granularity (Adopted).** `recorded_dttm` is `treatmentoffset` on
the hospital timeline (T-2), which is when the entry was made. Each row says that
CRRT in that mode was documented at that time; it is not a start or a stop.
Entries recur: a median of 3 per unit stay, spanning a median of 36 hours for
CVVHD and 33 hours for CVVH.

Granularity:

- There is one row per hospitalization, minute and mode. 136 repeated entries
  merge, taking 7,113 entries to 6,977 rows.
- `crrt_mode_name` joins the distinct strings with "; " if two strings ever share
  a mode (as in EC-6).
- In 5 minutes both modes were entered, and those keep two rows. 51 unit stays
  have both modes at some point.
- Rows outside the hospitalization are kept (6 before admission, 21 after
  discharge), as in MC-13.
- `activeupondischarge` (696 entries) creates no rows, as in EC-8.

_Rejected:_

- filling rows between entries, which would assume CRRT ran without a pause. Gaps
  are not stops either: the eICU documentation warns that the absence of a
  treatment "should not be used as evidence a specific treatment was not
  administered";
- one row per source row, since these rows carry no value.

**CR-7 CRRT charted only in intake/output is not converted (Approved,
2026-12-03).** 71 unit stays in 71 hospitalizations have CRRT output cells in
`intakeOutput` but no CVVH or CVVHD treatment entry. 70 of those hospitalizations
have no CRRT row at all; they would add 5.2% to the 1,344 that do.

- 33 unit stays have explicit CRRT cells ("CRRT Actual Pt Fluid Removed", "CRRT
  Out", "CRRT - UF removed", "Effluent"), typically charted hourly; 24 of them
  have no dialysis treatment entry of any kind. These cells usually come with a
  treatment entry: 125 of the 158 unit stays that have them also have CVVH or
  CVVHD.
- 38 more have hourly "Hemofiltration" output (at least 6 entries, a median gap
  of at most 2 hours).
- 2 more have only a "CRRT flush" intake.

_Why not converted:_ `crrt_mode_category` is required, and none of these cells
names the mode. "Hemofiltration" output does not identify CRRT by itself either.
It is charted at 206 unit stays in 5 hospitals, 152 of them without any dialysis
treatment entry. Of those 152, 35 are charted hourly. The other 117 are charted a
few times: a median of 3 entries per unit stay, a median 44 hours apart, with a
median volume of 1,850 mL. That is the pattern of intermittent dialysis sessions.

_Found by:_ the audit of the earlier attempt, which found one such unit stay in
the demo data and proposed a documented default mode.

_Rejected:_ a default mode such as `cvvhd`, which would invent the mode for 70
hospitalizations; reading every "Hemofiltration" cell.

_Caveat:_ CRRT prevalence from this table is a lower bound. The eICU
documentation warns that a missing treatment entry is not evidence that the
treatment was not given (CR-6).

_Output:_ 6,977 rows for 1,344 of 166,355 hospitalizations (0.8%) at 79
hospitals: `cvvhd` 5,450 rows (1,085 hospitalizations, 77 hospitals) and `cvvh`
1,527 (316, 44). The median is 4 rows per hospitalization, up to 60; 288
hospitalizations have a single row. Built in under a second. Validation: 0 errors
and 6 warnings: the 5 entirely null columns (CR-4) and 27 rows outside the
hospitalization.

## PO: position

**PO-1 Sources (Adopted, 2026-12-02).** Body position comes from four eICU items,
the only ones that name a body position:

- nurseCare `Activity`, a multi-select list;
- nurseCare `Treatments` "PP = Prone Positioning";
- respiratoryCharting `Patient Position`;
- the treatment "pulmonary|ventilation and oxygenation|prone position" (PO-5).

nurseCharting, nurseAssessment, physicalExam, carePlanGeneral, note, lab and
intakeOutput name none. _Caveat:_ only 14 of 208 hospitals use the nursing care
flowsheet, so 8,734 hospitalizations (5.25%) have position rows. Absence
elsewhere reflects documentation practice. _Rejected:_ treatment rows only (the
earlier plan), which would drop 187,111 charted non-prone positions and 511
flowsheet prone rows.

**PO-2 Only body positions are mapped (Adopted).**

- `prone`: Activity "prone" (408 rows, 37 unit stays) and Treatments "PP = Prone
  Positioning" (103, 23).
- `not_prone`, Activity: on side 126,908, chair 33,085, supine 21,813, standing
  3,112 and dangle 2,193.
- `not_prone`, Patient Position: Right 44, Chair 32 and Left 7.
- Excluded:
    - bed position: HOB 30 degrees 269,509, "Elevated head of bed", Flat,
      Trendelenberg, and nurseCare Safety "Bed Position" (bed height and brakes,
      600,807 rows);
    - activity levels and permissions: bedrest, ambulate, ambulate with
      assistance, bathroom privileges;
    - interventions: turn/position 274,225, ROM, the 13 other respiratory
      treatments, and carePlanGeneral "Turn/ROM";
    - aids and retractions: assistive device, "Documentation undone".

_Why:_ the CLIF ETL guide says patient position and bed position are distinct
concepts and only patient position is mapped. HOB 30 degrees is charted at 164 of
the 408 prone times and 18,589 of the 21,813 supine times. Sitting and standing
are "any position other than prone" (mCIDE). _Conflict:_ the guide's example maps
"30 Degrees" to `not_prone`; following it would add `not_prone` rows at up to
137,502 times with no body position charted.

**PO-3 not_prone only where charted (Adopted).** No row is made from the absence
of a record or from an excluded value. _Why:_ the treatment documentation warns
that absence "should not be used as evidence a specific treatment was not
administered", and the flowsheets are charted at intervals and by few hospitals.
_Consequence:_ 75 of the 123 prone hospitalizations have no `not_prone` row;
prone rows only do not mean prone throughout.

**PO-4 Observation times (Adopted).** `recorded_dttm` is the flowsheet column
time (`nursecareoffset`, `respchartoffset`), as in V-7; nurses enter values a
median of 45 minutes later. Rows outside the unit stay are kept: 1,471 before
unit admission and 392 after unit discharge.

**PO-5 Prone treatment entries are prone rows (Adopted; for the project owner to
confirm).** Each "prone position" treatment entry (397 rows, 81 unit stays)
becomes a `prone` row at `treatmentoffset`, the time it was entered. _Why:_ it is
the only prone evidence for 75 of the 125 prone unit stays. It comes from 27
hospitals, against 14 for the flowsheets, and gives 123 prone hospitalizations
instead of 50. _Caveat:_ an entry says prone therapy was active, not that the
patient lay face down at that minute. `position_name` holds the treatment string,
so these rows can be told apart. `treatment.enabled: false` in
`mappings/position.yaml` drops them.

**PO-6 One row per hospitalization and minute (Adopted).** Rows are grouped by
(`hospitalization_id`, `recorded_dttm`), clifpy's composite key. The category is
`prone` if any value charted at that time is prone, and `position_name` lists the
distinct values, sorted and joined with "; ". _Why:_ Activity is multi-select.
9,808 output rows have several values and 151 mix prone with non-prone. A
charting column covers a period, and prone in it is the event the table exists to
identify. _Rejected:_ one row per value, which breaks the key; dropping mixed
times, which loses 151 of the 840 prone rows.

**PO-7 Continuous lateral rotation therapy is excluded (Adopted).** 87 treatment
rows. A rotation bed turns the patient, and some can turn them prone; the entry
records no body position.

**PO-8 Exact matching (Adopted).** Flowsheet values and treatment strings are
picklist values (14, 14 and 7 distinct values per label) and are matched exactly,
so a new spelling appears as unmapped instead of being matched silently.
_Rejected:_ the guide's regex on "prone" across all labels; the exact list covers
every prone value found.

_Output:_ 177,361 rows for 8,734 hospitalizations: `not_prone` 176,521 (8,659
hospitalizations) and `prone` 840 (123). There are no validation findings.

## EC: ecmo_mcs

**EC-1 clifpy 2.1 layout and vocabulary (Adopted, 2026-12-02).** IABP →
`device_category` `IABP`, `mcs_group` `IABP`; HeartMate II → `HMII`,
`durable_LVAD`. _Rejected:_ the data dictionary's 3.0-style layout and the
lower-case mCIDE 2.2 WIP values (`iabp`, `heartmate_2`), which do not validate
against clifpy 2.1 (G-1).

**EC-2 Device presence only (Adopted; for the project owner to confirm).**
`device_metric_name`, `device_rate`, `sweep`, `flow` and `fdO2` are null on every
row. The local validator reports four missing-settings warnings and five
warnings overall for the table. clifpy's assessment reports
`device_rate`, `sweep` and `flow` as errors, and reports `fdO2` as a missing
column, because it lowercases column names before it looks for `fdO2`. _Why:_
eICU records no MCS settings in structured form. No table has an augmentation,
ratio, sweep, FdO2 or RPM label, and the nurseAssessment "Settings" attribute
holds 79 free-text rows, none of them a plain number. Sweep and FdO2 apply only
to ECMO. _Rejected:_ not building the table, which would lose IABP for 1,262
hospitalizations; parsing free text; filling typical values.

**EC-3 Sources and times (Adopted).**

- treatment "…|intraaortic balloon pump", two strings with 4,377 rows, at
  `treatmentoffset`, the entry time;
- note ".../Operative Status/Assist Device/IABP", 52 rows, at `noteoffset`, the
  note's date of service;
- nurseAssessment "Ventricular Assist Device" "Type/Device", at the column time
  `nurseassessoffset`.

Each row says that the device was documented at that time; it is not a start or a
stop. Rows outside the stay are kept. _Why:_ IABP entries recur, a median of 2
entry times per unit stay and up to 28, and the table records no stop time. note
and nurseAssessment add 23 IABP unit stays without a treatment row, plus the only
HeartMate II.

**EC-4 Devices without a model or configuration are excluded (Adopted).**
Excluded:

- "impella" (72 rows), because clifpy distinguishes 7 Impella models;
- LVAD, BIVAD and RVAD implantation (921, 89 and 70 rows) and note LVAD (5),
  because the device is not named;
- note ECMO (4) and the nurseCharting O2 device "ventilator/ECMO" (46), because
  the configuration (VA, VV, VAV, LAVA) is unknown;
- "thoratech" (2), because that maker produced several pumps;
- pacemaker and defibrillator entries filed under the VAD label;
- 5 nurseCharting VAD rows and intakeOutput "impella" (194).

_Why:_ `device_category` is required, and every clifpy 2.1 value names a model or
configuration. Free-text nurseAssessment values are matched in lower case with
whitespace collapsed; `device_name` keeps the original. _Rejected:_ the 2.2 WIP
`*_other_unspec` categories; guessing the most common model.

**EC-5 IABP removal is not a support row (Adopted).** "…|intraaortic balloon pump
removal" (514 rows, 203 unit stays) documents the end of support and is excluded.
It is also why the plan's earlier "4,891 IABP rows" became 4,377.

**EC-6 One row per hospitalization, minute and device (Adopted).** `device_name`
is the distinct source strings, sorted and joined with "; ". The two IABP
treatment strings are often entered together: 38 rows merge both. _Rejected:_ one
row per source row, since these rows carry no value; one row per time, which
would merge different devices.

**EC-7 Diagnoses are not device records (Adopted).** Device diagnoses such as
"s/p LVAD" (714 rows) and "low cardiac output state|IABP" (57) are not used. They
have no time frame, and "s/p" may refer to an earlier stay.

**EC-8 activeupondischarge creates no rows (Adopted).** The 555 IABP entries
flagged active upon discharge get no extra row at unit discharge; such a row
would be inferred, not documented.

_Output:_ 4,344 rows for 1,263 hospitalizations: `IABP` 4,323 (1,262
hospitalizations) and `HMII` 21 (1).

## PP: patient_procedures

**PP-1 Not available from eICU (Adopted, 2026-12-02).** The table requires a CPT,
ICD-10-PCS or HCPCS code, its format and a billing time. eICU has none of these
in its 31 tables, and no billing or performing provider ID:
`carePlanCareProvider.providertype` is empty in all 502,765 rows. Its only
procedure code is ICD-9-CM 31.1 (tracheostomy) on one diagnosis string (2,703
rows), and ICD-9-CM is not a permissible format.
`uv run main.py run --tables patient_procedures` says so.

**PP-2 No crosswalk from treatment strings (Adopted).** Treatment strings are
picklist entries for active treatments, re-entered during the stay, not billing
events. Codes also encode details eICU never records. Even CLIF's own 14-code
list (`clif_patient_procedure_codes.csv`) splits decortication by extent, lung
transplant by cardiopulmonary bypass, and renal transplant by recipient
nephrectomy. Any mapping would invent the code, the billing time, and the fact of
billing.

**PP-3 Transplant admission diagnoses are not converted (Adopted).** APACHE
operative "Heart transplant" (34 unit stays) and "Liver transplant" (135)
correspond one-to-one to CPT 33945 and 47135. They are still not used. They are
"best fit" classifications of the reason for ICU admission, not billed
procedures, and eICU has neither a billing nor a surgery time. These admissions
remain visible through `hospital_diagnosis`.

**PP-4 No output file (Adopted).** An empty file would read as "no procedures"
for all 166,355 hospitalizations, and clifpy reports a 0-row table as an error,
as it did for the earlier attempt. _Rejected:_ the earlier attempt's untyped
empty file.
