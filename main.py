import argparse
import logging
import sys
from pathlib import Path

from clif_etl.config import load_config


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="eICU-CRD v2.0 to CLIF 2.1 ELT pipeline"
    )
    parser.add_argument(
        "--config", type=Path, default=Path("config.yaml"), help="path to config YAML"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser(
        "prepare", help="convert the raw eICU *.csv.gz files to Parquet (run once)"
    )
    p.add_argument(
        "--tables",
        nargs="+",
        metavar="EICU_TABLE",
        help="only these eICU tables (default: all)",
    )
    p.add_argument(
        "--force",
        action="store_true",
        help="re-convert tables that are already up to date",
    )
    p.add_argument(
        "--no-verify", action="store_true", help="skip the SHA256SUMS.txt check"
    )

    r = sub.add_parser("run", help="build CLIF tables from the prepared Parquet files")
    r.add_argument(
        "--tables",
        nargs="+",
        metavar="CLIF_TABLE",
        help="only these CLIF tables (default: config)",
    )
    r.add_argument(
        "--dry-run",
        action="store_true",
        help="check inputs and build the query plans without writing",
    )

    v = sub.add_parser(
        "validate", help="re-validate existing CLIF output against the CLIF 2.1 schemas"
    )
    v.add_argument("--tables", nargs="+", metavar="CLIF_TABLE")

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    config = load_config(args.config)

    if args.command == "prepare":
        from clif_etl.prepare import prepare

        prepare(
            config.raw_path,
            config.staged_path,
            tables=args.tables,
            force=args.force,
            verify=not args.no_verify,
        )
        return 0

    from clif_etl.pipeline import run_pipeline, validate_outputs

    if args.command == "run":
        errors = run_pipeline(config, tables=args.tables, dry_run=args.dry_run)
    else:
        errors = validate_outputs(config, tables=args.tables)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
