import polars as pl

from clif_etl.timeline import offset_to_dttm
from clif_etl.transformers.base import BaseTransformer, blank_to_null, sort_distinct

LABEL, NAME, VALUE = (
    "nursingchartcelltypevallabel",
    "nursingchartcelltypevalname",
    "nursingchartvalue",
)
STAY, OFFSET = "patientunitstayid", "offset"
# Columns of every long-format part before the stay lookup is joined.
LONG = [STAY, OFFSET, "vital_name", "vital_category", "vital_value", "meas_site_name"]


def _number(col: str) -> pl.Expr:
    """Charted text -> float; anything that is not a plain number becomes null."""
    return pl.col(col).str.strip_chars().cast(pl.Float64, strict=False)


class VitalsTransformer(BaseTransformer):
    """CLIF vitals from charted nurseCharting values, patient height/weight, charted intake/output body
    weights and, optionally, the unvalidated monitor tables (see mappings/vitals.yaml and DECISIONS.md V-1 ... V-8)."""

    name = "vitals"

    def __init__(self, config):
        super().__init__(config)
        self.monitors = {
            t: s for t, s in self.mapping.get("monitor", {}).items() if s.get("enabled")
        }
        self.sources = ("nurseCharting", "intakeOutput", *self.monitors)

    def transform(self) -> pl.LazyFrame:
        parts = [self._charted(), self._patient_measures(), self._intake_output()]
        parts += [self._monitor(table, spec) for table, spec in self.monitors.items()]
        long = pl.concat([p.select(LONG) for p in parts], how="vertical")
        rows = long.join(self.stays(), on=STAY, how="inner").select(
            "hospitalization_id",
            offset_to_dttm(OFFSET).alias("recorded_dttm"),
            "vital_name",
            "vital_category",
            "vital_value",
            "meas_site_name",
        )
        # G-9, V-8: sorted by every column, without exact duplicates; different values at one time are kept.
        return sort_distinct(
            rows, "hospitalization_id", "recorded_dttm", "vital_category"
        )

    def _charted(self) -> pl.LazyFrame:
        spec = self.mapping["nurse_charting"]
        fahrenheit, location = (
            spec["temperature_fahrenheit"],
            spec["temperature_location"],
        )
        items = pl.DataFrame(
            {
                LABEL: [i["label"] for i in spec["items"]],
                NAME: [i["name"] for i in spec["items"]],
                "vital_category": [i["vital_category"] for i in spec["items"]],
                "meas_site_name": [i.get("meas_site_name") for i in spec["items"]],
                "vital_name": [
                    i["label"] if i["name"] == "Value" else i["name"]
                    for i in spec["items"]
                ],
                "_f_lo": [
                    (i.get("fahrenheit_between") or [None, None])[0]
                    for i in spec["items"]
                ],
                "_f_hi": [
                    (i.get("fahrenheit_between") or [None, None])[1]
                    for i in spec["items"]
                ],
            },
            schema={
                LABEL: pl.String,
                NAME: pl.String,
                "vital_category": pl.String,
                "meas_site_name": pl.String,
                "vital_name": pl.String,
                "_f_lo": pl.Float64,
                "_f_hi": pl.Float64,
            },
        ).lazy()
        labels = sorted(
            {i["label"] for i in spec["items"]}
            | {fahrenheit["label"], location["label"]}
        )
        nc = (
            self.scan("nurseCharting")
            .filter(pl.col(LABEL).is_in(labels))
            .select(
                STAY, pl.col("nursingchartoffset").alias(OFFSET), LABEL, NAME, VALUE
            )
        )
        is_pair = lambda p: (pl.col(LABEL) == p["label"]) & (pl.col(NAME) == p["name"])  # noqa: E731

        value = _number(VALUE)
        # V-3: values in an item's `fahrenheit_between` range were charted in Fahrenheit.
        in_fahrenheit = pl.col("_f_lo").is_not_null() & value.is_between(
            pl.col("_f_lo"), pl.col("_f_hi")
        )
        charted = (
            nc.join(items, on=[LABEL, NAME], how="inner")
            .with_columns(
                pl.when(in_fahrenheit)
                .then((value - 32) * 5 / 9)
                .otherwise(value)
                .alias("vital_value")
            )
            .filter(pl.col("vital_value").is_not_null())
        )
        celsius_times = (
            charted.filter(pl.col("vital_category") == "temp_c")
            .select(STAY, OFFSET)
            .unique()
        )
        from_fahrenheit = (
            nc.filter(is_pair(fahrenheit))
            .with_columns(
                ((_number(VALUE) - 32) * 5 / 9).alias("vital_value"),
                pl.lit("temp_c").alias("vital_category"),
                pl.lit(fahrenheit["name"]).alias("vital_name"),
                pl.lit(None, dtype=pl.String).alias("meas_site_name"),
            )
            .filter(pl.col("vital_value").is_not_null())
            .join(celsius_times, on=[STAY, OFFSET], how="anti")
        )
        # Temperature site charted at the same time; min() keeps one value deterministically,
        # and an empty value is no site (G-8).
        sites = (
            nc.filter(is_pair(location))
            .group_by(STAY, OFFSET)
            .agg(blank_to_null(pl.col(VALUE).str.strip_chars()).min().alias("_site"))
        )
        temps = (
            pl.concat(
                [
                    charted.filter(pl.col("vital_category") == "temp_c").select(LONG),
                    from_fahrenheit.select(LONG),
                ]
            )
            .join(sites, on=[STAY, OFFSET], how="left")
            .with_columns(pl.col("_site").alias("meas_site_name"))
            .select(LONG)
        )
        others = charted.filter(pl.col("vital_category") != "temp_c").select(LONG)
        return pl.concat([others, temps], how="vertical")

    def _patient_measures(self) -> pl.LazyFrame:
        time_offset = {
            "unit_admission": pl.lit(0, dtype=pl.Int64),
            "unit_discharge": pl.col("unitdischargeoffset"),
        }
        p = self.scan("patient")
        parts = [
            p.select(
                STAY,
                time_offset[m["time"]].alias(OFFSET),
                pl.lit(m["column"]).alias("vital_name"),
                pl.lit(m["vital_category"]).alias("vital_category"),
                pl.col(m["column"]).cast(pl.Float64).alias("vital_value"),
                pl.lit(None, dtype=pl.String).alias("meas_site_name"),
            ).filter(pl.col("vital_value") > 0)
            for m in self.mapping["patient_measures"]
        ]
        return pl.concat(parts, how="vertical")

    def _intake_output(self) -> pl.LazyFrame:
        """V-6: measurements charted in the intake/output flowsheet, at their charting time; values <= 0
        mean "not recorded". vital_name is the cell label."""
        items = self.mapping["intake_output"]
        if not isinstance(items, list) or not items:
            raise ValueError("vitals.yaml intake_output: must be a non-empty list")
        for i, item in enumerate(items):
            self.require_keys(
                item, {"cellpath", "vital_category"}, f"intake_output[{i}]"
            )
        cells = pl.DataFrame(
            [(i["cellpath"], i["vital_category"]) for i in items],
            schema={"cellpath": pl.String, "vital_category": pl.String},
            orient="row",
        )
        if cells["cellpath"].is_duplicated().any():
            raise ValueError("vitals.yaml intake_output: a cellpath is listed twice")
        return (
            self.scan("intakeOutput")
            .join(cells.lazy(), on="cellpath", how="inner")  # exact paths
            .select(
                STAY,
                pl.col("intakeoutputoffset").alias(
                    OFFSET
                ),  # the charting time, as in V-7
                pl.col("celllabel").alias("vital_name"),
                "vital_category",
                pl.col("cellvaluenumeric").cast(pl.Float64).alias("vital_value"),
                pl.lit(None, dtype=pl.String).alias("meas_site_name"),
            )
            .filter(pl.col("vital_value") > 0)
        )

    def _monitor(self, table: str, spec: dict) -> pl.LazyFrame:
        lf = self.scan(table)
        parts = [
            lf.select(
                STAY,
                pl.col("observationoffset").alias(OFFSET),
                pl.lit(f"{table}: {column}").alias("vital_name"),
                pl.lit(c["vital_category"]).alias("vital_category"),
                pl.col(column).cast(pl.Float64).alias("vital_value"),
                pl.lit(c.get("meas_site_name"), dtype=pl.String).alias(
                    "meas_site_name"
                ),
            ).filter(pl.col("vital_value").is_not_null())
            for column, c in spec["columns"].items()
        ]
        return pl.concat(parts, how="vertical")
