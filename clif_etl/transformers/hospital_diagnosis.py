"""CLIF hospital_diagnosis from the ICD codes of eICU's documented ICU diagnoses.

See mappings/hospital_diagnosis.yaml and DECISIONS.md DX-1 ... DX-9.
"""

import re

import polars as pl

from clif_etl.conform import load_schema
from clif_etl.transformers.base import BaseTransformer

STAY = "patientunitstayid"
KEY = ["hospitalization_id", "diagnosis_code", "diagnosis_code_format"]


class HospitalDiagnosisTransformer(BaseTransformer):
    """One row per hospitalization, ICD code and format; primary if any entry with the code is Primary."""

    name = "hospital_diagnosis"
    sources = ("diagnosis",)

    def __init__(self, config):
        super().__init__(config)
        self._check_mapping()

    def _fail(self, where: str, problem: str):
        raise ValueError(f"{self.name}.yaml {where}: {problem}")

    def _format(self, code: str) -> str | None:
        """The format of the first matching pattern (DX-3), as in transform()."""
        return next(
            (
                r["format"]
                for r in self.mapping["code_formats"]
                if re.search(r["pattern"], code)
            ),
            None,
        )

    def _check_mapping(self) -> None:
        """G-6: exact keys, CLIF formats, anchored patterns, 0/1 primary flags, and corrections (DX-3, DX-4, DX-9)."""
        m = self.mapping
        self.require_keys(m, {"code_formats", "primary", "code_corrections"})
        schema = load_schema(self.name)
        formats = set(
            next(c for c in schema["columns"] if c["name"] == "diagnosis_code_format")[
                "permissible_values"
            ]
        )
        rules = m["code_formats"]
        if not isinstance(rules, list) or not rules:
            self._fail("code_formats", "must be a non-empty list")
        for i, rule in enumerate(rules):
            self.require_keys(rule, {"format", "pattern"}, f"code_formats[{i}]")
            if rule["format"] not in formats:
                self._fail(
                    f"code_formats[{i}]",
                    f"format {rule['format']!r} is not one of {sorted(formats)}",
                )
            pattern = rule["pattern"]
            if not isinstance(pattern, str) or not (
                pattern.startswith("^") and pattern.endswith("$")
            ):
                self._fail(
                    f"code_formats[{i}]", "pattern must be a text anchored with ^ and $"
                )
            try:
                re.compile(pattern)
            except re.error as e:
                self._fail(f"code_formats[{i}]", f"pattern does not compile: {e}")
        if len({r["pattern"] for r in rules}) != len(rules):
            self._fail("code_formats", "a pattern is listed twice")
        primary = m["primary"]
        if not isinstance(primary, dict) or not primary:
            self._fail("primary", "must map diagnosispriority values to 0 or 1")
        for value, flag in primary.items():
            if (
                not isinstance(value, str)
                or isinstance(flag, bool)
                or flag not in (0, 1)
            ):
                self._fail("primary", f"{value!r}: {flag!r} must map a text to 0 or 1")
        corrections = m["code_corrections"]
        if not isinstance(corrections, dict):
            self._fail(
                "code_corrections",
                "must map diagnosis strings to {code: corrected code}",
            )
        for diagnosis, codes in corrections.items():
            if (
                not isinstance(diagnosis, str)
                or not isinstance(codes, dict)
                or not codes
            ):
                self._fail(
                    "code_corrections",
                    f"{diagnosis!r}: must map a diagnosis string to {{code: corrected code}}",
                )
            for code, corrected in codes.items():
                if (
                    not (isinstance(code, str) and isinstance(corrected, str))
                    or code == corrected
                ):
                    self._fail(
                        "code_corrections",
                        f"{diagnosis!r}: {code!r} -> {corrected!r} must change a code",
                    )
                if self._format(code) is None or self._format(code) != self._format(
                    corrected
                ):
                    self._fail(
                        "code_corrections",
                        f"{diagnosis!r}: {code!r} and {corrected!r} must have one format",
                    )

    def transform(self) -> pl.LazyFrame:
        m = self.mapping
        code = pl.col("diagnosis_code")
        fmt = pl.lit(None, dtype=pl.String)
        for rule in reversed(
            m["code_formats"]
        ):  # the first matching pattern wins (DX-3)
            fmt = (
                pl.when(code.str.contains(rule["pattern"]))
                .then(pl.lit(rule["format"]))
                .otherwise(fmt)
            )
        corrections = pl.DataFrame(
            [
                (d, c, new)
                for d, codes in m["code_corrections"].items()
                for c, new in codes.items()
            ],
            schema={
                "diagnosisstring": pl.String,
                "diagnosis_code": pl.String,
                "_corrected": pl.String,
            },
            orient="row",
        ).lazy()
        return (
            self.scan("diagnosis")
            .select(
                STAY,
                "diagnosisstring",
                "icd9code",
                # strict: an unlisted priority is an error (G-6)
                pl.col("diagnosispriority")
                .replace_strict(m["primary"], return_dtype=pl.Int32)
                .alias("diagnosis_primary"),
            )
            .with_columns(
                pl.col("icd9code").fill_null("").str.split(",").alias("diagnosis_code")
            )
            .explode("diagnosis_code")
            .with_columns(code.str.strip_chars())
            .filter(code != "")  # DX-2: entries without a code are not read
            # DX-9: a code eICU attaches to the wrong diagnosis is corrected for that diagnosis string
            .join(corrections, on=["diagnosisstring", "diagnosis_code"], how="left")
            .with_columns(
                pl.coalesce("_corrected", "diagnosis_code").alias("diagnosis_code")
            )
            .with_columns(fmt.alias("diagnosis_code_format"))
            .filter(
                pl.col("diagnosis_code_format").is_not_null()
            )  # DX-3: e.g. the procedure code 31.1
            .join(self.stays().select(STAY, "hospitalization_id"), on=STAY, how="inner")
            .group_by(KEY)  # DX-5: one row per hospitalization, code and format
            .agg(pl.col("diagnosis_primary").max())
            .sort(KEY)
        )
