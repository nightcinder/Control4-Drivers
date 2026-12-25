"""Tests for sim/run.py config and placeholder location handling."""

from __future__ import annotations

import csv
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

from dls.config import ConfigError
from sim import run as sim_run
from sim.world import PLACEHOLDER_LOCATION
from tests.conftest import BRAIN_ROOT, CONFIG_PATH

# East-coast longitude in America/New_York gives sunset ~56 min earlier than PLACEHOLDER_LOCATION (lon -85.0).
# On 2026-06-20, sunset-60 falls between 19:00 and 20:00 EDT at lon -71.0, and after 20:00 EDT at lon -85.0.
EAST_COAST_LOCATION = {"lat": 42.0, "lon": -71.0, "tz": "America/New_York"}
DOWNSTAIRS_LAMP_IDS = (476, 478, 480)


def _write_short_scenario(path: Path) -> Path:
    scenario = {
        "name": "short_sunset_check",
        "date": "2026-06-20",
        "start": "19:00",
        "duration_hours": 1,
        "initial_phone_home": True,
        "initial_sensors": {},
        "events": [],
    }
    path.write_text(yaml.safe_dump(scenario, sort_keys=False), encoding="utf-8")
    return path


def _max_lamp_level(minutes_csv: Path) -> int:
    with minutes_csv.open("r", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert rows
    return max(int(row[f"light_{lid}"]) for row in rows for lid in DOWNSTAIRS_LAMP_IDS)


def test_no_config_uses_placeholder_and_writes_csvs(tmp_path: Path, capsys) -> None:
    scenario = _write_short_scenario(tmp_path / "scenario.yaml")
    out_dir = tmp_path / "out"

    rc = sim_run.main([str(scenario), "--out-dir", str(out_dir)])

    assert rc == 0
    lines = capsys.readouterr().out.splitlines()
    placeholder_lines = [line for line in lines if "placeholder location" in line.lower()]
    assert len(placeholder_lines) == 1
    assert str(PLACEHOLDER_LOCATION.lat) in placeholder_lines[0]
    assert str(PLACEHOLDER_LOCATION.lon) in placeholder_lines[0]
    assert PLACEHOLDER_LOCATION.tz_name in placeholder_lines[0]

    cmd_csv = out_dir / "short_sunset_check_commands.csv"
    min_csv = out_dir / "short_sunset_check_minutes.csv"
    assert cmd_csv.is_file() and min_csv.is_file()
    assert _max_lamp_level(min_csv) == 0


def test_explicit_config_uses_its_location_not_placeholder(tmp_path: Path, capsys) -> None:
    scenario = _write_short_scenario(tmp_path / "scenario.yaml")
    raw = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    raw["location"] = dict(EAST_COAST_LOCATION)
    cfg_path = tmp_path / "east_house.yaml"
    cfg_path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    out_dir = tmp_path / "out"

    rc = sim_run.main([str(scenario), "--config", str(cfg_path), "--out-dir", str(out_dir)])

    assert rc == 0
    out = capsys.readouterr().out
    assert "placeholder location" not in out.lower()

    cmd_csv = out_dir / "short_sunset_check_commands.csv"
    min_csv = out_dir / "short_sunset_check_minutes.csv"
    assert cmd_csv.is_file() and min_csv.is_file()
    assert _max_lamp_level(min_csv) > 0


@pytest.mark.parametrize("mode", ["shipped_placeholders", "missing_location"])
def test_explicit_config_with_placeholder_or_missing_location_refused(
    tmp_path: Path, mode: str
) -> None:
    scenario = _write_short_scenario(tmp_path / "scenario.yaml")
    if mode == "shipped_placeholders":
        cfg_path = CONFIG_PATH
    else:
        raw = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
        raw.pop("location", None)
        cfg_path = tmp_path / "no_location.yaml"
        cfg_path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    out_dir = tmp_path / "out"

    with pytest.raises(ConfigError, match="location"):
        sim_run.main([str(scenario), "--config", str(cfg_path), "--out-dir", str(out_dir)])

    assert not out_dir.exists() or list(out_dir.iterdir()) == []


def test_missing_config_raises_and_writes_no_csvs(tmp_path: Path) -> None:
    scenario = _write_short_scenario(tmp_path / "scenario.yaml")
    missing_cfg = tmp_path / "does_not_exist.yaml"
    out_dir = tmp_path / "out"

    with pytest.raises(FileNotFoundError):
        sim_run.main([str(scenario), "--config", str(missing_cfg), "--out-dir", str(out_dir)])

    assert not out_dir.exists() or list(out_dir.iterdir()) == []


def test_script_entrypoint_runs_without_pythonpath(tmp_path: Path) -> None:
    scenario = _write_short_scenario(tmp_path / "scenario.yaml")
    out_dir = tmp_path / "out"
    env = {"TZ": "America/New_York", "PATH": ""}

    proc = subprocess.run(
        [sys.executable, "sim/run.py", str(scenario), "--out-dir", str(out_dir)],
        cwd=BRAIN_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr
    assert "placeholder location" in proc.stdout.lower()
    assert (out_dir / "short_sunset_check_commands.csv").is_file()
    assert (out_dir / "short_sunset_check_minutes.csv").is_file()
