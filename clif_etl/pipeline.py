import importlib
import logging
import time
from pathlib import Path

import polars as pl

from clif_etl.config import PipelineConfig
from clif_etl.conform import conform
from clif_etl.summary import summarize
from clif_etl.validate import validate

logger = logging.getLogger(__name__)

# All 18 CLIF 2.1 tables -> "module:Class" in clif_etl/transformers/. A module is imported only
# when its table is built, so a table is added by creating its module; nothing else changes here.
TRANSFORMER_REGISTRY = {
    "patient": "patient:PatientTransformer",
    "hospitalization": "hospitalization:HospitalizationTransformer",
    "adt": "adt:AdtTransformer",
    "vitals": "vitals:VitalsTransformer",
    "labs": "labs:LabsTransformer",
    "medication_admin_continuous": "medication_admin_continuous:MedicationAdminContinuousTransformer",
    "medication_admin_intermittent": "medication_admin_intermittent:MedicationAdminIntermittentTransformer",
    "respiratory_support": "respiratory_support:RespiratorySupportTransformer",
    "patient_assessments": "patient_assessments:PatientAssessmentsTransformer",
    "code_status": "code_status:CodeStatusTransformer",
    "hospital_diagnosis": "hospital_diagnosis:HospitalDiagnosisTransformer",
    "microbiology_culture": "microbiology_culture:MicrobiologyCultureTransformer",
    "microbiology_susceptibility": "microbiology_susceptibility:MicrobiologySusceptibilityTransformer",
    "microbiology_nonculture": "microbiology_nonculture:MicrobiologyNonCultureTransformer",
    "crrt_therapy": "crrt_therapy:CrrtTherapyTransformer",
    "position": "position:PositionTransformer",
    "ecmo_mcs": "ecmo_mcs:EcmoMcsTransformer",
    "patient_procedures": "patient_procedures:PatientProceduresTransformer",
}


# CLIF tables eICU cannot provide, with the reason (see DECISIONS.md).
NOT_AVAILABLE = {
    "microbiology_nonculture": "eICU has no PCR results for C. difficile, SARS-CoV-2 or RSV, the only tests CLIF 2.1 "
    "lists (MN-1)",
    "patient_procedures": "eICU has no CPT, ICD-10-PCS or HCPCS procedure codes and no billing times (PP-1)",
}


def transformer_class(table: str):
    if table in NOT_AVAILABLE:
        raise SystemExit(
            f"CLIF table '{table}' is not available from eICU: {NOT_AVAILABLE[table]}"
        )
    module, cls = TRANSFORMER_REGISTRY[table].split(":")
    try:
        mod = importlib.import_module(f"clif_etl.transformers.{module}")
    except ModuleNotFoundError as e:
        if e.name != f"clif_etl.transformers.{module}":
            raise
        raise SystemExit(
            f"CLIF table '{table}' is not implemented yet (clif_etl/transformers/{module}.py)"
        ) from e
    return getattr(mod, cls)


def _resolve_tables(config: PipelineConfig, requested: list[str] | None) -> list[str]:
    tables = requested or config.enabled_tables
    unknown = [t for t in tables if t not in TRANSFORMER_REGISTRY]
    if unknown:
        raise SystemExit(
            f"Unknown CLIF table(s): {', '.join(unknown)}. Known: {', '.join(TRANSFORMER_REGISTRY)}"
        )
    return tables


# G-9: row groups of a fixed size (Polars' default for DataFrame.write_parquet). Otherwise they follow the
# streaming engine's batches, whose sizes change with the thread count and from run to run.
ROW_GROUP_SIZE = 512 * 512


def write_parquet(lf: pl.LazyFrame, path: Path) -> None:
    """Stream to Parquet; fall back to collecting if a plan node cannot be streamed."""
    tmp = path.with_name(path.name + ".tmp")
    try:
        lf.sink_parquet(tmp, row_group_size=ROW_GROUP_SIZE)
    except pl.exceptions.PolarsError as e:
        logger.info(
            "  sink_parquet unavailable for this plan (%s); collecting instead",
            type(e).__name__,
        )
        lf.collect(engine="streaming").write_parquet(tmp, row_group_size=ROW_GROUP_SIZE)
    tmp.replace(path)


def _report(config: PipelineConfig, table: str) -> int:
    out = config.output_path / f"clif_{table}.parquet"
    # the window check compares times with the hospitalization table of the same output, if built
    issues = validate(out, table, config.output_path / "clif_hospitalization.parquet")
    issues.write_csv(config.output_path / f"clif_{table}_validation.csv")
    counts = dict(issues.group_by("severity").len().iter_rows())
    logger.info(
        "  Validation: %d error(s), %d warning(s), %d info",
        counts.get("error", 0),
        counts.get("warning", 0),
        counts.get("info", 0),
    )
    for row in issues.filter(pl.col("severity") == "error").iter_rows(named=True):
        logger.error("    %s %s: %s", row["check"], row["column"], row["detail"])
    return counts.get("error", 0)


def run_pipeline(
    config: PipelineConfig, tables: list[str] | None = None, dry_run: bool = False
) -> int:
    """Build the requested CLIF tables. Returns the number of validation errors."""
    tables = _resolve_tables(config, tables)
    logger.info("CLIF tables: %s", tables)
    config.output_path.mkdir(parents=True, exist_ok=True)
    errors = 0
    for table in tables:
        start = time.time()
        logger.info("--- %s ---", table)
        transformer = transformer_class(table)(config)
        transformer.check_inputs()
        lf = conform(transformer.transform(), table)
        if dry_run:
            logger.info(
                "  [dry run] inputs present, plan OK: %d columns",
                len(lf.collect_schema()),
            )
            continue
        out = config.output_path / f"clif_{table}.parquet"
        write_parquet(lf, out)
        rows = pl.scan_parquet(out).select(pl.len()).collect().item()
        logger.info(
            "  Rows: %s -> %s (%.0fs)", f"{rows:,}", out.name, time.time() - start
        )
        summarize(out).write_csv(config.output_path / f"clif_{table}_summary.csv")
        errors += _report(config, table)
    logger.info("Done.")
    return errors


def validate_outputs(config: PipelineConfig, tables: list[str] | None = None) -> int:
    errors = 0
    for table in _resolve_tables(config, tables):
        logger.info("--- %s ---", table)
        if not (config.output_path / f"clif_{table}.parquet").exists():
            logger.error("  No output for %s; run it first", table)
            errors += 1
            continue
        errors += _report(config, table)
    return errors
