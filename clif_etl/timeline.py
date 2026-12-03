"""The eICU time model: relative minute offsets -> CLIF datetimes.

eICU stores every event time as minutes relative to the admission of one ICU
unit stay (`patientunitstayid`). The `patient` table adds, per unit stay:

- `hospitaladmitoffset`: minutes from unit admission to hospital admission
  (usually negative: the hospital admission came first);
- `hospitaladmittime24`: the clock time of the hospital admission;
- `hospitaldischargeyear`: the calendar year of hospital discharge.

All unit stays of one hospital stay (`patienthealthsystemstayid`) share the same
hospital admission, so moving every offset onto that admission puts the whole
hospitalization on one timeline:

    minutes since hospital admission = offset - hospitaladmitoffset

The hospital admission itself is anchored at a synthetic date (`anchor_month` /
`anchor_day` of the discharge year) at its recorded clock time, interpreted in
`local_timezone` and converted to UTC. Elapsed times are exact. Clock times are
exact to the minute (eICU's resolution) when decoded with the same zone. Calendar dates and the time between a
patient's separate hospitalizations are not available in eICU.
"""

from pathlib import Path

import polars as pl

from clif_etl.config import TimestampConfig

HOSP_ADMIT = "hosp_admit_dttm"


def clock_minutes(col: str) -> pl.Expr:
    """'HH:MM[:SS]' -> whole minutes after midnight (seconds are dropped).

    eICU offsets have minute resolution, but 16% of `hospitaladmittime24` values
    carry seconds. Anchoring on the whole minute makes every derived time match
    the recorded unit admission and discharge clock times exactly.
    """
    parts = pl.col(col).str.split(":")
    return parts.list.get(0).cast(pl.Int64) * 60 + parts.list.get(1).cast(pl.Int64)


def hospital_admission_expr(ts: TimestampConfig) -> pl.Expr:
    """Hospital admission datetime (UTC) from the patient table's year and clock time."""
    local = pl.datetime(
        pl.col("hospitaldischargeyear"), ts.anchor_month, ts.anchor_day
    ) + pl.duration(minutes=clock_minutes("hospitaladmittime24"))
    return local.dt.replace_time_zone(ts.local_timezone).dt.convert_time_zone("UTC")


def stays(staged_path: Path, ts: TimestampConfig) -> pl.LazyFrame:
    """One row per ICU unit stay with the CLIF identifiers and the hospitalization anchor.

    Columns: patientunitstayid, hospitalization_id, patient_id, unitvisitnumber,
    hospitaladmitoffset, hosp_admit_dttm.
    """
    return pl.scan_parquet(Path(staged_path) / "patient.parquet").select(
        "patientunitstayid",
        pl.col("patienthealthsystemstayid").cast(pl.String).alias("hospitalization_id"),
        pl.col("uniquepid").cast(pl.String).alias("patient_id"),
        "unitvisitnumber",
        "hospitaladmitoffset",
        hospital_admission_expr(ts).alias(HOSP_ADMIT),
    )


def offset_to_dttm(offset: str | pl.Expr) -> pl.Expr:
    """Datetime (UTC) of an eICU offset, for frames joined to `stays()`.

    `offset` is minutes relative to the unit admission of the row's unit stay.
    """
    off = pl.col(offset) if isinstance(offset, str) else offset
    return pl.col(HOSP_ADMIT) + pl.duration(minutes=off - pl.col("hospitaladmitoffset"))
