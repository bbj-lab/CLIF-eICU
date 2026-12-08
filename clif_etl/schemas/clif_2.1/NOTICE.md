# CLIF 2.1 table schemas and validation rules

These YAML files are copied from
[clifpy](https://github.com/Common-Longitudinal-ICU-data-Format/clifpy), at the
commit recorded in `.clifpy_commit`. clifpy is licensed under the Apache License
2.0.

- `*_schema.yaml`, from `clifpy/schemas/2.1/`, define the CLIF 2.1 column names,
  data types, required columns and permissible category values. The pipeline
  conforms its output to them (`clif_etl/conform.py`) and validates against them
  (`clif_etl/validate.py`).
- `validation_rules.yaml` and `outlier_config.yaml`, from `clifpy/schemas/`, hold
  the composite keys and plausible ranges that clifpy's data-quality assessment
  checks. Validation reads its composite keys and ranges from them.

The files have been reformatted with Prettier. Their content is otherwise
unchanged.

To update, download the same files from a newer clifpy commit, and record the
commit hash in `.clifpy_commit`.
