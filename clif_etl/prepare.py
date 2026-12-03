"""One-time conversion of the eICU v2.0 *.csv.gz files to typed Parquet.

Transformers read the Parquet copies, which is much faster than re-reading the
gzipped CSVs and keeps memory bounded. Each file is decompressed to a temporary
CSV (checking that it is valid UTF-8), converted with Polars' streaming engine,
and written atomically. A manifest records row counts and column types.
"""

import codecs
import gzip
import hashlib
import json
import logging
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

import polars as pl

logger = logging.getLogger(__name__)

EICU_TABLES = [
    "admissionDrug",
    "admissionDx",
    "allergy",
    "apacheApsVar",
    "apachePatientResult",
    "apachePredVar",
    "carePlanCareProvider",
    "carePlanEOL",
    "carePlanGeneral",
    "carePlanGoal",
    "carePlanInfectiousDisease",
    "customLab",
    "diagnosis",
    "hospital",
    "infusionDrug",
    "intakeOutput",
    "lab",
    "medication",
    "microLab",
    "note",
    "nurseAssessment",
    "nurseCare",
    "nurseCharting",
    "pastHistory",
    "patient",
    "physicalExam",
    "respiratoryCare",
    "respiratoryCharting",
    "treatment",
    "vitalAperiodic",
    "vitalPeriodic",
]
MANIFEST = "_manifest.json"
CHUNK = 64 << 20
INFER_ROWS = 1_000_000  # schema inference sample; falls back to the whole file if a later row breaks it
ROW_GROUP_SIZE = (
    512 * 512
)  # fixed, so that the file layout does not follow the engine's batches (G-9)


def verify_checksums(raw_path: Path) -> None:
    """Check every file listed in SHA256SUMS.txt; raise if any is missing or differs."""
    sums = raw_path / "SHA256SUMS.txt"
    problems = []
    for line in sums.read_text().splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        digest, name = parts[0].lower(), parts[-1].lstrip("*")
        path = raw_path / name
        if not path.exists():
            problems.append(f"missing {name}")
            continue
        h = hashlib.sha256()
        with open(path, "rb") as f:
            while chunk := f.read(CHUNK):
                h.update(chunk)
        if h.hexdigest() != digest:
            problems.append(f"checksum mismatch {name}")
    if problems:
        raise RuntimeError("eICU download failed verification: " + "; ".join(problems))
    logger.info("Checksums OK for all files in %s", sums.name)


def _decompress(src: Path, dst: Path) -> int:
    """Gunzip src to dst; return the number of chunks that were not valid UTF-8."""
    decoder = codecs.getincrementaldecoder("utf-8")("strict")
    invalid = 0
    with gzip.open(src, "rb") as fin, open(dst, "wb") as fout:
        while chunk := fin.read(CHUNK):
            try:
                decoder.decode(chunk)
            except UnicodeDecodeError:
                invalid += 1
                decoder = codecs.getincrementaldecoder("utf-8")("strict")
            fout.write(chunk)
    return invalid


def _convert(csv_path: Path, out_path: Path, infer_rows: int | None) -> None:
    tmp = out_path.with_name(out_path.name + ".tmp")
    pl.scan_csv(
        csv_path, infer_schema_length=infer_rows, encoding="utf8-lossy"
    ).sink_parquet(tmp, compression="zstd", row_group_size=ROW_GROUP_SIZE)
    tmp.replace(out_path)


def prepare(
    raw_path: Path,
    staged_path: Path,
    tables: list[str] | None = None,
    force: bool = False,
    verify: bool = True,
) -> dict:
    raw_path, staged_path = Path(raw_path), Path(staged_path)
    if not raw_path.exists():
        raise FileNotFoundError(f"raw_path does not exist: {raw_path}")
    staged_path.mkdir(parents=True, exist_ok=True)
    if verify and (raw_path / "SHA256SUMS.txt").exists():
        verify_checksums(raw_path)

    manifest_path = staged_path / MANIFEST
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}

    for name in tables or EICU_TABLES:
        src = raw_path / f"{name}.csv.gz"
        dst = staged_path / f"{name}.parquet"
        if not src.exists():
            raise FileNotFoundError(f"Missing source file: {src}")
        if dst.exists() and not force and dst.stat().st_mtime >= src.stat().st_mtime:
            logger.info("%-26s up to date, skipped", name)
            continue
        start = time.time()
        tmp_csv = staged_path / f".{name}.csv.tmp"
        try:
            invalid = _decompress(src, tmp_csv)
            try:
                _convert(tmp_csv, dst, INFER_ROWS)
            except pl.exceptions.PolarsError as e:
                logger.info(
                    "%-26s re-inferring types from the whole file (%s)",
                    name,
                    type(e).__name__,
                )
                _convert(tmp_csv, dst, None)
        finally:
            tmp_csv.unlink(missing_ok=True)
        lf = pl.scan_parquet(dst)
        rows = lf.select(pl.len()).collect().item()
        manifest[name] = {
            "rows": rows,
            "columns": {k: str(v) for k, v in lf.collect_schema().items()},
            "non_utf8_chunks": invalid,
            "source_bytes": src.stat().st_size,
            "parquet_bytes": dst.stat().st_size,
            "prepared_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True))
        note = f", {invalid} non-UTF-8 chunk(s)" if invalid else ""
        logger.info(
            "%-26s %12s rows  %6.1f MB  %5.0fs%s",
            name,
            f"{rows:,}",
            dst.stat().st_size / 1e6,
            time.time() - start,
            note,
        )
    return manifest
