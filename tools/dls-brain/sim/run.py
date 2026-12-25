"""CLI runner: runs a scenario file and writes CSV logs of commands and per-minute levels."""

from __future__ import annotations

import argparse
import csv
from pathlib import Path
import sys

_BRAIN_ROOT = Path(__file__).resolve().parent.parent
if str(_BRAIN_ROOT) not in sys.path:
    sys.path.insert(0, str(_BRAIN_ROOT))

from dls.config import load_config  # noqa: E402
from sim.world import PLACEHOLDER_LOCATION, load_scenario, run_scenario  # noqa: E402


def write_csv_logs(result, out_dir: Path, config) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd_path = out_dir / f"{result.scenario_name}_commands.csv"
    min_path = out_dir / f"{result.scenario_name}_minutes.csv"

    with cmd_path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["time", "room", "kind", "seq", "light_id", "value", "fade_ms", "transition", "priority"])
        for entry in result.commands:
            c = entry.command
            w.writerow([
                c.time.isoformat(),
                entry.room_id,
                c.kind,
                c.seq,
                c.light_id,
                c.value,
                c.fade_ms,
                c.transition,
                c.priority,
            ])

    light_ids = sorted(config.watched_light_ids)
    room_ids = sorted(config.rooms.keys())
    with min_path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        header = (
            ["time", "effectively_home"]
            + [f"occ_{r}" for r in room_ids]
            + [f"light_{lid}" for lid in light_ids]
        )
        w.writerow(header)
        for m in result.minutes:
            row = (
                [m.time.isoformat(), str(m.effectively_home)]
                + [m.occupancies.get(r, "") for r in room_ids]
                + [m.levels.get(lid, 0) for lid in light_ids]
            )
            w.writerow(row)

    return cmd_path, min_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run a DLS 2 simulation scenario.")
    parser.add_argument("scenario", type=Path, help="Path to scenario YAML file")
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to house.yaml config (defaults to config/house.yaml with placeholder location)",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=_BRAIN_ROOT / "scratch" / "logs",
        help="Directory for CSV logs",
    )
    args = parser.parse_args(argv)

    if args.config is None:
        config_path = _BRAIN_ROOT / "config" / "house.yaml"
        print(
            f"Using public placeholder location ({PLACEHOLDER_LOCATION.lat}, "
            f"{PLACEHOLDER_LOCATION.lon}, {PLACEHOLDER_LOCATION.tz_name}) because no --config was given."
        )
        cfg = load_config(config_path, location=PLACEHOLDER_LOCATION)
    else:
        cfg = load_config(args.config)
    scen = load_scenario(args.scenario)
    res = run_scenario(cfg, scen)
    cmd_p, min_p = write_csv_logs(res, args.out_dir, cfg)
    print(f"{res.scenario_name}: {len(res.commands)} commands, {len(res.minutes)} minutes -> {cmd_p}, {min_p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
