from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass
class TimestampConfig:
    anchor_month: int = 1
    anchor_day: int = 1
    local_timezone: str = "Etc/GMT+6"


@dataclass
class PipelineConfig:
    eicu_version: str
    clif_version: str
    raw_path: Path
    staged_path: Path
    output_path: Path
    mappings_path: Path
    clif_tables: dict[str, int]
    timestamps: TimestampConfig

    @property
    def enabled_tables(self) -> list[str]:
        return [t for t, on in self.clif_tables.items() if on]


def load_config(config_path: Path) -> PipelineConfig:
    config_path = Path(config_path)
    with open(config_path) as f:
        raw = yaml.safe_load(f)

    base_dir = config_path.resolve().parent

    def resolve(p: str) -> Path:
        path = Path(p).expanduser()
        if not path.is_absolute():
            path = base_dir / path
        return path

    ts = raw.get("timestamps", {})
    return PipelineConfig(
        eicu_version=str(raw.get("eicu_version", "2.0")),
        clif_version=str(raw.get("clif_version", "2.1")),
        raw_path=resolve(raw["raw_path"]),
        staged_path=resolve(raw["staged_path"]),
        output_path=resolve(raw["output_path"]),
        mappings_path=resolve(raw["mappings_path"]),
        clif_tables=dict(raw.get("clif_tables", {})),
        timestamps=TimestampConfig(
            anchor_month=int(ts.get("anchor_month", 1)),
            anchor_day=int(ts.get("anchor_day", 1)),
            local_timezone=str(ts.get("local_timezone", "Etc/GMT+6")),
        ),
    )
