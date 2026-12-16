# eICU to CLIF 2.1

## Physician review

**For credentialed eICU-CRD reviewers.** Open
`eicu_to_clif_mappings - physician review.xlsx` using the Google Drive link from
the project team. You can also
[find the workbook in your Drive](https://drive.google.com/drive/search?q=eicu_to_clif_mappings).
If it is view-only, download the Excel file and return your copy securely.

In **ISSUES LOG**, filter **priority** to **First** for 12 questions. **If time
is short, start with these three.**

| Decision               | Clinical question                                                                                 |
| ---------------------- | ------------------------------------------------------------------------------------------------- |
| **PA-4** · Pain        | For an unnamed pain scale, should we assume a numeric rating scale, flag the score or exclude it? |
| **RS-8** · Ventilation | Which settings or modes alone justify inferring invasive ventilation when the device is unknown?  |
| **RS-7** · Oxygen      | Without a recorded device, should an unmarked `40` in `O2 L/%` count as 40% oxygen?               |

Answer once in **ISSUES LOG**. In the yellow cells, add your initials under
**reviewer** and choose a **status**.

- **validated** — keep the current rule.
- **change requested** — give the new rule in **proposed change** and why in
  **note**.
- **needs discussion** — explain the uncertainty in **note**.

Check for `OK` in **entry check**. Leave unanswered rows `pending`. **Next** is
optional. Skip **Project team**. Click a decision code only if you need evidence.
Keep patient and staff identifiers out of notes.

---

## Project overview

This pipeline converts
[eICU-CRD v2.0](https://physionet.org/content/eicu-crd/2.0/) to
[CLIF 2.1](https://clif-icu.com/etl-guide/etl-guide-2.1.0), following the
[AmsterdamUMCdb pipeline](https://github.com/bbj-lab/CLIF-AmsterdamUMCdb). The
source covers 200,859 unit stays at 208 US hospitals in 2014–2015. We build 16 of
18 CLIF tables.

- **Analysts** — see the [table guide](PLAN.md#tables) for sources, coverage, row
  counts and interpretation, then check [validation results](PLAN.md#validation).
- **Project team** — see the
  [open release decisions](DECISIONS.md#open-release-decisions) on lab units,
  medication orders and ICU diagnoses. The [decision log](DECISIONS.md) records
  the rationale for each mapping.

## Time model

Use `hospitalization_id` for encounters. Within one hospitalization, elapsed
minutes are preserved. Each admission starts on **January 1 of its discharge
year** at its recorded clock time, interpreted in `Etc/GMT+6` and stored in UTC.
Set clifpy to the same fixed time zone. Calendar trends, admission order within a
year and readmission intervals cannot be recovered.

Overlapping stays can mix patient-level records. Use
`discharge_category = 'Expired'` for in-hospital mortality. Exclude patients with
overlapping stays when assigning `code_status` to encounters. See
[identifiers and time](DECISIONS.md#t-identifiers-and-time) and
[code status](DECISIONS.md#cs-code_status).

## Getting started

Use Git, [uv](https://docs.astral.sh/uv/getting-started/installation/) and the
credentialed eICU download (31 CSV archives and `SHA256SUMS.txt`). From the
repository root, link the download as shown or set `raw_path` in
[config.yaml](config.yaml).

```bash
uv sync
mkdir -p data
ln -s /path/to/eicu-collaborative-research-database-2.0 data/raw
uv run main.py prepare        # verify checksums and stage Parquet once
uv run main.py run --dry-run  # check inputs and query plans
uv run main.py run            # build and validate all enabled tables
```

Allow 5.2 GB for the download, 4.2 GB for staged data and about 15 GB of
temporary space. A full build peaked at 11.5 GB of memory with
`POLARS_MAX_THREADS=4`. The PhysioNet data use agreement covers patient-level
outputs. Keep `data/` and `output/` out of Git.

## Output

Each table produces `output/clif_<table>.parquet`, a `_summary.csv` and a
`_validation.csv`. The command exits nonzero on validation errors.

```bash
uv run main.py run --tables patient hospitalization  # rebuild selected tables
uv run main.py validate                              # check existing outputs
uv run pytest                                        # run the tests
```

<details>
<summary>Maintainers · Generate a local review workbook</summary>

The [generator](scripts/mapping_spreadsheet.py) reads staged Parquet and includes
medication rules. It leaves the shared workbook unchanged.

```bash
uv run --with openpyxl python scripts/mapping_spreadsheet.py --output output/review/eicu_to_clif_mappings.xlsx
```

Choose a fresh output path to preserve prior reviews. Use `--replace-unreviewed`
only for an unreviewed copy. Reconcile responses by `review ID`, since row
numbers can change. Keep the [questions](scripts/mapping_spreadsheet_issues.yaml)
aligned with [DECISIONS.md](DECISIONS.md). The separate medication generator is
for internal comparisons only. Review files contain source values and counts.
Share them only with credentialed eICU-CRD users.

On the mapping tabs, **NO MAPPING** marks an unmapped source item and **NOT
AVAILABLE** marks a CLIF field or category eICU cannot supply. The medication
name, HICL coverage and infusion rate tabs are lookup tables.

</details>

<details>
<summary>Maintainers · Change a mapping or add a table</summary>

1. Record the choice and rationale in [DECISIONS.md](DECISIONS.md). Cite the ID
   in [mappings](mappings/) or the [transformer](clif_etl/transformers/).
2. Put value maps in YAML and logic in a `BaseTransformer` subclass. Declare
   `sources`, join `self.stays()` and convert offsets with `offset_to_dttm()`.
   Preserve meaningful zeros and negatives. Specify units and precedence
   explicitly. Sort by a unique key or use `sort_all()` (G-9).
3. Check the [registry](clif_etl/pipeline.py) and [configuration](config.yaml).
   [Conformance](clif_etl/conform.py) supplies missing CLIF columns as nulls.
4. Add [synthetic tests](tests/), then check the full-data counts, distributions
   and validation reports. Set `CLIF_REVIEW_DATA=1` to include staged-data review
   checks. Medication name regression tests use Git commit `e28bcf3`.
5. Update the [table guide](PLAN.md#tables) after confirming the results.

</details>
