# CLIF 2.1 table schemas

These YAML files are copied unchanged from
[clifpy](https://github.com/Common-Longitudinal-ICU-data-Format/clifpy)
(`clifpy/schemas/2.1/`, commit recorded in `.clifpy_commit`), which is licensed
under the Apache License 2.0. They define the CLIF 2.1 column names, data types,
required columns and permissible category values that this pipeline conforms its
output to (`clif_etl/conform.py`) and validates against (`clif_etl/validate.py`).

To update, download the same folder from a newer clifpy commit and record the
commit hash in `.clifpy_commit`.
