"""CLIF respiratory_support from eICU respiratory and nurse charting, ventilator settings reported with blood
gases, and airway documentation. See mappings/respiratory_support.yaml and DECISIONS.md RS-1 ... RS-12.
"""

import polars as pl

from clif_etl.conform import load_schema
from clif_etl.timeline import offset_to_dttm
from clif_etl.transformers.base import BaseTransformer

STAY, OFFSET, ENTERED, ROW = "patientunitstayid", "_offset", "_entered", "_id"
KEY = ["hospitalization_id", "recorded_dttm"]
# Charted tables: (label, value, offset, entry offset, row id) columns. Lab values also carry the reported unit.
TABLES = {
    "respiratoryCharting": (
        "respchartvaluelabel",
        "respchartvalue",
        "respchartoffset",
        "respchartentryoffset",
        "respchartid",
    ),
    "nurseCharting": (
        "nursingchartcelltypevallabel",
        "nursingchartvalue",
        "nursingchartoffset",
        "nursingchartentryoffset",
        "nursingchartid",
    ),
    "lab": (
        "labname",
        "labresulttext",
        "labresultoffset",
        "labresultrevisedoffset",
        "labid",
    ),
}
UNIT = "labmeasurenameinterface"
CONVERSIONS = {"fraction_or_percent", "litres_or_ml"}
FRACTION, PERCENT = (0.21, 1), (21, 100)  # RS-6: FiO2 as a fraction or a percentage
# RS-6: the columns where a value marked "%" is read, always as fio2_set
O2_COLUMNS = ("fio2_set", "lpm_set")
HOSPITAL_KEYS = {
    "hospitals",
    "not_hospitals",
}  # RS-13: a numeric source read only at, or not at, these hospitals
KEYS = {
    "numeric",
    "o2_flow_or_percent",
    "devices",
    "modes",
    "vent_brand",
    "tracheostomy",
    "imv_inference",
    "device_modes",
}
# One row per charted value before the choice per minute (RS-3): the CLIF column (or "device", "mode"), a number
# or a text with its category, and the precedence keys.
EVENT = {
    "_col": pl.String,
    "_num": pl.Float64,
    "_txt": pl.String,
    "_cat": pl.String,
    "_rank": pl.Int64,
    ENTERED: pl.Int64,
    ROW: pl.Int64,
}
ORDER = (
    ["_rank", ENTERED, ROW],
    [False, True, True],
)  # listed first, then latest entry (unknown last), then highest id


def normalise(expr: pl.Expr) -> pl.Expr:
    """Device, mode and airway texts are matched trimmed, with runs of spaces collapsed, lower-cased (RS-4)."""
    return expr.str.strip_chars().str.replace_all(r"\s+", " ").str.to_lowercase()


def _normal(text: str) -> str:
    return " ".join(text.split()).lower()


def _in(expr: pl.Expr, values: list) -> pl.Expr:
    """Membership in a list of texts, which may be empty."""
    return expr.is_in(pl.Series(values, dtype=pl.String).implode())


def _number(col: str) -> pl.Expr:
    """Charted text -> float; anything that is not a plain finite number becomes null. A trailing "%" and
    enclosing brackets are removed first, so "40%", "(4)" and "<4>" are numbers (RS-6); a lone "<" or ">",
    as in "<0.25", marks a censored value, which stays null."""
    text = (
        pl.col(col)
        .str.strip_chars()
        .str.strip_suffix("%")
        .str.replace(r"^\((.*)\)$", "$1")
        .str.replace(r"^<(.*)>$", "$1")
        .str.strip_chars()
    )
    x = text.cast(pl.Float64, strict=False)
    return pl.when(x.is_finite()).then(x)


def _marked_percent(col: str) -> pl.Expr:
    """RS-6: charted text ending in "%" is a percentage, which in this table can only be an FiO2."""
    return pl.col(col).str.strip_chars().str.ends_with("%").fill_null(False)


def _fio2_percent(x: pl.Expr) -> pl.Expr:
    """RS-6: an FiO2 percentage (21-100) as a fraction; other values give null."""
    return pl.when(x.is_between(*PERCENT)).then(x / 100)


def _permissible(schema: dict, column: str) -> set:
    return set(
        next(c for c in schema["columns"] if c["name"] == column)["permissible_values"]
    )


def _is_number(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _first(lf: pl.LazyFrame, by: list[str]) -> pl.LazyFrame:
    """One event per group, by precedence (RS-3, RS-5; G-5)."""
    return lf.group_by(by).agg(
        pl.all().sort_by(ORDER[0], descending=ORDER[1], nulls_last=True).first()
    )


class RespiratorySupportTransformer(BaseTransformer):
    """One row per hospitalization and minute with anything charted; values as charted then (RS-2)."""

    name = "respiratory_support"
    sources = ("respiratoryCharting", "nurseCharting", "lab", "respiratoryCare")

    def __init__(self, config):
        super().__init__(config)
        self._check_mapping()

    def _fail(self, where: str, problem: str):
        raise ValueError(f"{self.name}.yaml {where}: {problem}")

    # ---- G-6: every key is read, and the values are consistent ------------------------------------------
    def _check_mapping(self) -> None:
        m = self.mapping
        self.require_keys(m, KEYS)
        schema = load_schema(self.name)
        self.numeric_columns = [
            c["name"] for c in schema["columns"] if c["data_type"] == "DOUBLE"
        ]
        devices, modes = (
            _permissible(schema, "device_category"),
            _permissible(schema, "mode_category"),
        )
        seen: set = set()

        def source(s, where: str, tables) -> None:
            if not isinstance(s, dict) or s.get("table") not in tables:
                self._fail(where, f"each source needs a table in {sorted(tables)}: {s}")
            keys = {"table", "label"} | ({"units"} if s["table"] == "lab" else set())
            self.require_keys(
                s,
                keys | (({"convert"} | HOSPITAL_KEYS) & set(s)),
                f"{where} {s.get('label')}",
            )
            if not isinstance(s["label"], str):
                self._fail(where, f"label must be text: {s['label']!r}")
            if len(HOSPITAL_KEYS & set(s)) > 1:
                self._fail(
                    where, f"{s['label']!r} takes hospitals or not_hospitals, not both"
                )
            for k in HOSPITAL_KEYS & set(s):
                ids = s[k]
                if (
                    not isinstance(ids, list)
                    or not ids
                    or len(set(ids)) != len(ids)
                    or not all(
                        isinstance(h, int) and not isinstance(h, bool) for h in ids
                    )
                ):
                    self._fail(
                        where,
                        f"{s['label']!r} {k} must be a list of distinct hospital IDs",
                    )
            if s.get("convert", "fraction_or_percent") not in CONVERSIONS:
                self._fail(
                    where,
                    f"convert must be one of {sorted(CONVERSIONS)}: {s['convert']!r}",
                )
            units = s.get("units", [None])
            if s["table"] == "lab" and not (
                units and all(isinstance(u, str) for u in units)
            ):
                self._fail(where, f"lab units must be a list of texts: {units!r}")
            for unit in units:
                if (s["table"], s["label"], unit) in seen:
                    self._fail(
                        where, f"{s['table']} {s['label']!r} {unit or ''} listed twice"
                    )
                seen.add((s["table"], s["label"], unit))

        def texts(values, where: str) -> list:
            if not isinstance(values, list) or not all(
                isinstance(v, str) and v and v == _normal(v) for v in values
            ):
                self._fail(
                    where,
                    "must be a list of normalised texts (trimmed, single spaces, lower case)",
                )
            return values

        def disjoint(lists: dict, where: str) -> None:
            listed = [v for vs in lists.values() for v in vs]
            twice = sorted({v for v in listed if listed.count(v) > 1})
            if twice:
                self._fail(where, f"texts listed twice: {twice}")

        unknown = set(m["numeric"]) - set(self.numeric_columns)
        if unknown:
            self._fail("numeric", f"not numeric CLIF 2.1 columns: {sorted(unknown)}")
        for col, items in m["numeric"].items():
            if not isinstance(items, list) or not items:
                self._fail(f"numeric.{col}", "must be a non-empty list of sources")
            for s in items:
                source(s, f"numeric.{col}", TABLES)

        o2 = m["o2_flow_or_percent"]
        self.require_keys(
            o2,
            {"flow_max", "percent_min", "flow_only_with_device", "sources"},
            "o2_flow_or_percent",
        )
        if not (
            _is_number(o2["flow_max"])
            and _is_number(o2["percent_min"])
            and 0 < o2["flow_max"] < o2["percent_min"]
        ):
            self._fail("o2_flow_or_percent", "needs numbers 0 < flow_max < percent_min")
        if (
            not isinstance(o2["flow_only_with_device"], list)
            or set(o2["flow_only_with_device"]) - devices
        ):
            self._fail(
                "o2_flow_or_percent",
                "flow_only_with_device must list CLIF 2.1 device categories",
            )
        for s in o2["sources"]:
            if "convert" in s:
                self._fail(
                    "o2_flow_or_percent", "sources take no convert (the split converts)"
                )
            if isinstance(s, dict) and HOSPITAL_KEYS & set(s):
                self._fail("o2_flow_or_percent", "sources take no hospital filter")
            source(s, "o2_flow_or_percent", TABLES)

        d = m["devices"]
        self.require_keys(d, {"sources", "categories", "not_devices"}, "devices")
        for s in d["sources"]:
            if not isinstance(s, dict) or s.get("table") not in (
                "respiratoryCharting",
                "nurseCharting",
            ):
                self._fail(
                    "devices.sources",
                    f"each source needs table respiratoryCharting or nurseCharting: {s}",
                )
            self.require_keys(s, {"table", "label"}, "devices.sources")
        pairs = [(s["table"], s["label"]) for s in d["sources"]]
        if len(set(pairs)) != len(pairs):
            self._fail("devices.sources", "a source is listed twice")
        if set(d["categories"]) - devices:
            self._fail(
                "devices.categories",
                f"not in CLIF 2.1: {sorted(set(d['categories']) - devices)}",
            )
        disjoint(
            {
                **{
                    c: texts(v, f"devices.categories.{c}")
                    for c, v in d["categories"].items()
                },
                "not_devices": texts(d["not_devices"], "devices.not_devices"),
            },
            "devices",
        )

        mo = m["modes"]
        self.require_keys(mo, {"labels", "categories", "not_modes"}, "modes")
        if set(mo["categories"]) - modes:
            self._fail(
                "modes.categories",
                f"not in CLIF 2.1: {sorted(set(mo['categories']) - modes)}",
            )
        disjoint(
            {
                **{
                    c: texts(v, f"modes.categories.{c}")
                    for c, v in mo["categories"].items()
                },
                "not_modes": texts(mo["not_modes"], "modes.not_modes"),
            },
            "modes",
        )
        vb = m["vent_brand"]
        self.require_keys(vb, {"labels", "not_brands"}, "vent_brand")
        texts(vb["not_brands"], "vent_brand.not_brands")
        for where, labels in (
            ("modes.labels", mo["labels"]),
            ("vent_brand.labels", vb["labels"]),
        ):
            if (
                not labels
                or not all(isinstance(x, str) for x in labels)
                or len(set(labels)) != len(labels)
            ):
                self._fail(where, "must be a list of distinct labels")

        t = m["tracheostomy"]
        self.require_keys(
            t,
            {"respiratoryCare", "respiratoryCharting", "device_texts"},
            "tracheostomy",
        )
        evidence = {
            "respiratoryCare": t["respiratoryCare"],
            "device_texts": t["device_texts"],
            **{
                f"respiratoryCharting.{k}": v
                for k, v in t["respiratoryCharting"].items()
            },
        }
        for where, spec in evidence.items():
            self.require_keys(spec, {"present", "absent"}, f"tracheostomy.{where}")
            for side in ("present", "absent"):
                if (
                    where == "respiratoryCare"
                ):  # airwaytype is a pick list, matched as recorded
                    if not isinstance(spec[side], list) or not all(
                        isinstance(v, str) for v in spec[side]
                    ):
                        self._fail(
                            f"tracheostomy.{where}.{side}", "must be a list of texts"
                        )
                else:
                    texts(spec[side], f"tracheostomy.{where}.{side}")
            disjoint(spec, f"tracheostomy.{where}")

        imv = m["imv_inference"]
        self.require_keys(
            imv,
            {"tidal_volume_set_min", "pressure_control_set_above", "mode_categories"},
            "imv_inference",
        )
        if not (
            _is_number(imv["tidal_volume_set_min"])
            and _is_number(imv["pressure_control_set_above"])
        ):
            self._fail("imv_inference", "thresholds must be numbers")
        if set(imv["mode_categories"]) - modes:
            self._fail(
                "imv_inference",
                f"modes not in CLIF 2.1: {sorted(set(imv['mode_categories']) - modes)}",
            )
        dm = m["device_modes"]
        if set(dm) - devices or set(dm.values()) - modes:
            self._fail(
                "device_modes",
                "maps CLIF 2.1 device categories to CLIF 2.1 mode categories",
            )

    # ---- events ------------------------------------------------------------------------------------------
    def _charted(self, table: str, rows: list[dict], attrs: dict) -> pl.LazyFrame:
        """Rows of `table` whose label (and lab unit) are in `rows`, with each row's attributes attached."""
        label, value, offset, entered, row = TABLES[table]
        keys = [label, UNIT] if table == "lab" else [label]
        columns = {
            label: [r["label"] for r in rows],
            **({UNIT: [r["unit"] for r in rows]} if table == "lab" else {}),
            **{a: [r[a] for r in rows] for a in attrs},
        }
        lookup = pl.DataFrame(
            columns, schema={**{k: pl.String for k in keys}, **attrs}
        ).lazy()
        lf = self.scan(table).filter(
            pl.col(label).is_in(sorted({r["label"] for r in rows}))
        )
        if table == "lab":
            lf = lf.with_columns(pl.col(UNIT).fill_null(""))
        return lf.join(lookup, on=keys, how="inner").select(
            STAY,
            pl.col(offset).alias(OFFSET),
            pl.col(entered).cast(pl.Int64).alias(ENTERED),
            pl.col(row).cast(pl.Int64).alias(ROW),
            pl.col(value).alias("_value"),
            *attrs,
        )

    def _sources(self, items: list[dict], attrs: dict) -> pl.LazyFrame:
        """All charted values of `items` ({table, label, units?, ...attrs}), across tables."""
        by_table: dict[str, list] = {}
        for it in items:
            for unit in it.get("units", [None]):
                by_table.setdefault(it["table"], []).append({**it, "unit": unit})
        return pl.concat(
            [self._charted(t, rows, attrs) for t, rows in by_table.items()],
            how="vertical",
        )

    def _numeric(self) -> pl.LazyFrame:
        items = [
            {**s, "_col": col, "_rank": rank, "_convert": s.get("convert")}
            for col, sources in self.mapping["numeric"].items()
            for rank, s in enumerate(sources)
        ]
        x = _number("_value")
        # RS-6: a value marked "%" is an FiO2 percentage. In an FiO2 or O2 flow source it is read as
        # fio2_set, ranked after the FiO2 sources; in any other column it is not read.
        marked = _marked_percent("_value")
        moved = marked & (pl.col("_col") == "lpm_set")
        n_fio2 = len(self.mapping["numeric"].get("fio2_set", []))
        converted = (
            pl.when(marked)
            .then(pl.when(pl.col("_col").is_in(O2_COLUMNS)).then(_fio2_percent(x)))
            .when(pl.col("_convert") == "fraction_or_percent")  # RS-6
            .then(pl.when(x.is_between(*FRACTION)).then(x).otherwise(_fio2_percent(x)))
            .when(pl.col("_convert") == "litres_or_ml")
            .then(pl.when((x > 0) & (x <= 3)).then(x * 1000).otherwise(x))
            .otherwise(x)
        )
        lf = self._sources(
            items, {"_col": pl.String, "_rank": pl.Int64, "_convert": pl.String}
        )
        filtered = [it for it in items if HOSPITAL_KEYS & set(it)]
        if filtered:  # RS-13: sources read only at, or not at, some hospitals
            keep = pl.lit(True)
            for it in filtered:
                this = (pl.col("_col") == it["_col"]) & (pl.col("_rank") == it["_rank"])
                listed = (
                    pl.col("_hospital")
                    .is_in(it.get("hospitals", it.get("not_hospitals")))
                    .fill_null(False)
                )
                keep = keep & ~(this & (~listed if "hospitals" in it else listed))
            hospitals = self.scan("patient").select(
                STAY, pl.col("hospitalid").alias("_hospital")
            )
            lf = lf.join(hospitals, on=STAY, how="left").filter(keep).drop("_hospital")
        return lf.with_columns(
            converted.alias("_num"),
            pl.when(moved)
            .then(pl.lit("fio2_set"))
            .otherwise(pl.col("_col"))
            .alias("_col"),
            pl.when(moved)
            .then(n_fio2 + pl.col("_rank"))
            .otherwise(pl.col("_rank"))
            .alias("_rank"),
        ).filter(pl.col("_num").is_not_null())

    def _o2_flow_or_percent(self) -> pl.LazyFrame:
        """RS-7: values that are an O2 flow or an FiO2 percentage, ranked after every other source."""
        items = [
            {**s, "_rank": i}
            for i, s in enumerate(self.mapping["o2_flow_or_percent"]["sources"])
        ]
        return (
            self._sources(items, {"_rank": pl.Int64})
            .with_columns(
                _number("_value").alias("_num"),
                _marked_percent("_value").alias("_pct"),
            )
            .filter(pl.col("_num").is_not_null())
        )

    def _devices(self) -> pl.LazyFrame:
        """RS-4, RS-5: device texts; a classified text outranks an unclassified one."""
        d = self.mapping["devices"]
        n = len(d["sources"])
        items = [{**s, "_rank": i} for i, s in enumerate(d["sources"])]
        cats = pl.DataFrame(
            [(t, c) for c, ts in d["categories"].items() for t in ts],
            schema={"_norm": pl.String, "_cat": pl.String},
            orient="row",
        ).lazy()
        return (
            self._sources(items, {"_rank": pl.Int64})
            .with_columns(
                pl.col("_value").str.strip_chars().alias("_txt"),
                normalise(pl.col("_value")).alias("_norm"),
            )
            .filter(
                pl.col("_norm").is_not_null()
                & (pl.col("_norm") != "")
                & ~_in(pl.col("_norm"), d["not_devices"])
            )
            .join(cats, on="_norm", how="left")
            .with_columns(
                (pl.col("_rank") + n * pl.col("_cat").is_null().cast(pl.Int64)).alias(
                    "_rank"
                )
            )
        )

    def _texts(
        self, labels: list[str], categories: dict, excluded: list[str]
    ) -> pl.LazyFrame:
        """RS-9, RS-11: charted texts of respiratoryCharting labels, with an optional category."""
        n = len(labels)
        items = [
            {"table": "respiratoryCharting", "label": lab, "_rank": i}
            for i, lab in enumerate(labels)
        ]
        cats = pl.DataFrame(
            [(t, c) for c, ts in categories.items() for t in ts],
            schema={"_norm": pl.String, "_cat": pl.String},
            orient="row",
        ).lazy()
        return (
            self._sources(items, {"_rank": pl.Int64})
            .with_columns(
                pl.col("_value").str.strip_chars().alias("_txt"),
                normalise(pl.col("_value")).alias("_norm"),
            )
            .filter(
                pl.col("_norm").is_not_null()
                & (pl.col("_norm") != "")
                & ~_in(pl.col("_norm"), excluded)
            )
            .join(cats, on="_norm", how="left")
            .with_columns(
                (pl.col("_rank") + n * pl.col("_cat").is_null().cast(pl.Int64)).alias(
                    "_rank"
                )
            )
        )

    def _tracheostomy(self, devices: pl.LazyFrame) -> pl.LazyFrame:
        """RS-10: 1 or 0 where a source documents the airway; 1 outranks 0."""
        t = self.mapping["tracheostomy"]
        flag = lambda expr, spec: (
            pl.when(_in(expr, spec["present"]))
            .then(pl.lit(1.0))  # noqa: E731
            .when(_in(expr, spec["absent"]))
            .then(pl.lit(0.0))
        )
        care = self.scan("respiratoryCare").select(
            STAY,
            pl.col("respcarestatusoffset").alias(OFFSET),
            pl.col("respcarestatusoffset").alias(ENTERED),
            pl.col("respcareid").alias(ROW),
            flag(pl.col("airwaytype"), t["respiratoryCare"]).alias("_num"),
        )
        parts = [
            care,
            devices.select(
                STAY,
                OFFSET,
                ENTERED,
                ROW,
                flag(pl.col("_norm"), t["device_texts"]).alias("_num"),
            ),
        ]
        if t["respiratoryCharting"]:  # each label's own values
            items = [
                {"table": "respiratoryCharting", "label": lab, "_label": lab}
                for lab in t["respiratoryCharting"]
            ]
            value, expr = normalise(pl.col("_value")), pl.lit(None, dtype=pl.Float64)
            for lab, spec in t["respiratoryCharting"].items():
                expr = (
                    pl.when(pl.col("_label") == lab)
                    .then(flag(value, spec))
                    .otherwise(expr)
                )
            parts.append(
                self._sources(items, {"_label": pl.String}).select(
                    STAY, OFFSET, ENTERED, ROW, expr.alias("_num")
                )
            )
        return (
            pl.concat(
                [
                    p.with_columns(
                        pl.col(ENTERED).cast(pl.Int64), pl.col(ROW).cast(pl.Int64)
                    )
                    for p in parts
                ],
                how="vertical",
            )
            .filter(pl.col("_num").is_not_null())
            .with_columns((1 - pl.col("_num")).cast(pl.Int64).alias("_rank"))
        )

    # ---- assembly ----------------------------------------------------------------------------------------
    def transform(self) -> pl.LazyFrame:
        m = self.mapping
        stays = self.stays()

        def on_hospital_timeline(
            lf: pl.LazyFrame, *extra: str, **fixed
        ) -> pl.LazyFrame:
            """Key events by hospitalization and minute (RS-2); entry times move to the hospital timeline too.
            `extra` columns are kept as they are."""
            lf = lf.with_columns(**{k: pl.lit(v) for k, v in fixed.items()})
            missing = {
                c: pl.lit(None, dtype=t)
                for c, t in EVENT.items()
                if c not in lf.collect_schema().names()
            }
            return (
                lf.with_columns(**missing)
                .join(stays, on=STAY, how="inner")
                .with_columns(
                    offset_to_dttm(OFFSET).alias("recorded_dttm"),
                    (pl.col(ENTERED) - pl.col("hospitaladmitoffset")).alias(ENTERED),
                )
                .select(*KEY, *(pl.col(c).cast(t) for c, t in EVENT.items()), *extra)
            )

        devices = self._devices()
        device = _first(
            on_hospital_timeline(
                devices.select(STAY, OFFSET, ENTERED, ROW, "_txt", "_cat", "_rank"),
                _col="device",
            ),
            KEY,
        )

        # RS-7: an O2 flow (0..flow_max) or an FiO2 percentage (percent_min..100). A value marked "%" is a
        # percentage (RS-6). At a minute whose device is in flow_only_with_device, an unmarked value is read
        # only as a flow.
        o2 = m["o2_flow_or_percent"]
        x, marked = pl.col("_num"), pl.col("_pct")
        flow_only = _in(pl.col("_device"), o2["flow_only_with_device"]).fill_null(False)
        is_flow = ~marked & x.is_between(0, o2["flow_max"])
        is_percent = x.is_between(o2["percent_min"], 100) & (marked | ~flow_only)
        # Ranked after every numeric source of the column; for fio2_set also after O2 flow sources whose
        # value is marked "%", which _numeric() moves to fio2_set.
        n_lpm = len(m["numeric"].get("lpm_set", []))
        rank_after = {
            "lpm_set": n_lpm,
            "fio2_set": len(m["numeric"].get("fio2_set", [])) + n_lpm,
        }
        split = (
            on_hospital_timeline(
                self._o2_flow_or_percent().select(
                    STAY, OFFSET, ENTERED, ROW, "_num", "_rank", "_pct"
                ),
                "_pct",
            )
            .join(
                device.select(*KEY, pl.col("_cat").alias("_device")), on=KEY, how="left"
            )
            .with_columns(
                pl.when(is_flow)
                .then(pl.lit("lpm_set"))
                .when(is_percent)
                .then(pl.lit("fio2_set"))
                .alias("_col"),
                pl.when(is_flow).then(x).when(is_percent).then(x / 100).alias("_num"),
                (
                    pl.col("_rank")
                    + pl.when(is_flow)
                    .then(rank_after["lpm_set"])
                    .otherwise(rank_after["fio2_set"])
                ).alias("_rank"),
            )
            .filter(pl.col("_col").is_not_null())
            .select(*KEY, *EVENT)
        )

        mo, vb = m["modes"], m["vent_brand"]
        events = pl.concat(
            [
                on_hospital_timeline(
                    self._numeric().select(
                        STAY, OFFSET, ENTERED, ROW, "_col", "_num", "_rank"
                    )
                ),
                split,
                device.select(*KEY, *EVENT),
                on_hospital_timeline(
                    self._texts(mo["labels"], mo["categories"], mo["not_modes"]).select(
                        STAY, OFFSET, ENTERED, ROW, "_txt", "_cat", "_rank"
                    ),
                    _col="mode",
                ),
                on_hospital_timeline(
                    self._texts(vb["labels"], {}, vb["not_brands"]).select(
                        STAY, OFFSET, ENTERED, ROW, "_txt", "_rank"
                    ),
                    _col="vent_brand_name",
                ),
                on_hospital_timeline(
                    self._tracheostomy(devices).select(
                        STAY, OFFSET, ENTERED, ROW, "_num", "_rank"
                    ),
                    _col="tracheostomy",
                ),
            ],
            how="vertical",
        )

        pick = lambda col, field: pl.col(field).filter(pl.col("_col") == col).first()  # noqa: E731
        wide = (
            _first(events, [*KEY, "_col"])
            .group_by(KEY)
            .agg(
                *(pick(c, "_num").alias(c) for c in self.numeric_columns),
                pick("device", "_txt").alias("device_name"),
                pick("device", "_cat").alias("device_category"),
                pick("mode", "_txt").alias("mode_name"),
                pick("mode", "_cat").alias("mode_category"),
                pick("vent_brand_name", "_txt").alias("vent_brand_name"),
                pick("tracheostomy", "_num").cast(pl.Int32).alias("tracheostomy"),
            )
        )

        # RS-8: ventilator settings or an invasive mode at a minute with no classified device.
        imv = m["imv_inference"]
        inferred = pl.col("device_category").is_null() & (
            (pl.col("tidal_volume_set") >= imv["tidal_volume_set_min"]).fill_null(False)
            | (
                pl.col("pressure_control_set") > imv["pressure_control_set_above"]
            ).fill_null(False)
            | _in(pl.col("mode_category"), imv["mode_categories"]).fill_null(False)
        )
        # RS-9: a charted NIPPV or CPAP device with no charted mode.
        default_mode = pl.col("device_category").replace_strict(
            m["device_modes"], default=None, return_dtype=pl.String
        )
        return (
            wide.with_columns(
                pl.when(inferred)
                .then(pl.lit("IMV"))
                .otherwise(pl.col("device_category"))
                .alias("device_category")
            )
            .with_columns(
                pl.coalesce("mode_category", default_mode).alias("mode_category")
            )
            .sort(KEY)
        )
