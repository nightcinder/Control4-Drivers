"""Pytest fixtures for the night-rewrite judge suite (J1-J16)."""

from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

_HERE = Path(__file__).resolve().parent
_BRAIN = _HERE.parents[1]
_JUDGE = _HERE.parent / "judge"
for _p in (str(_BRAIN), str(_JUDGE), str(_HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import judge_night_harness as H  # noqa: E402


@pytest.fixture(params=["core", "legacy", "dls2"])
def target(request) -> str:
    """Runs a test against presence_core directly, legacy consumer, and DLS 2 consumer."""
    return str(request.param)


@pytest.fixture(params=["legacy", "dls2"])
def consumer(request) -> str:
    """Runs a consumer-only test against legacy and DLS 2."""
    return str(request.param)


@pytest.fixture
def rig_factory(tmp_path):
    """Build and auto-close one or more NightRig instances in a test."""
    opened = []

    def _build(target_name: str, start, **kwargs):
        sub = tmp_path / f"{target_name}_{len(opened)}"
        sub.mkdir(parents=True, exist_ok=True)
        rig = H.make_rig(target_name, start, sub, **kwargs)
        opened.append(rig)
        return rig

    yield _build

    for rig in reversed(opened):
        rig.close()


@pytest.fixture(scope="session")
def j13_golden() -> dict:
    """Frozen golden Laundry outputs recorded from legacy_ref/dls_presence_current.py."""
    return json.loads(H.J13_GOLDEN.read_text(encoding="utf-8"))


def pytest_terminal_summary(terminalreporter, exitstatus, config) -> None:
    if H.ADAPTER_NOTES:
        terminalreporter.write_sep("-", "judge_night harness fallbacks taken (see tests/judge_night/INTERFACE.md)")
        for note in H.ADAPTER_NOTES:
            terminalreporter.write_line(f"  {note}")
