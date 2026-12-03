"""Fixtures for the independent judge suite (tests/judge).

Run from tools/dls-brain:  .venv\\Scripts\\python.exe -m pytest tests/judge
"""

from __future__ import annotations

from pathlib import Path
import sys

import pytest

_HERE = Path(__file__).resolve().parent
_BRAIN = _HERE.parents[1]
for p in (str(_BRAIN), str(_HERE)):
    if p not in sys.path:
        sys.path.insert(0, p)

import judge_adapter as A  # noqa: E402
import judge_scripts as S  # noqa: E402

_BASELINES: dict[str, object] = {}


@pytest.fixture(scope="session")
def jcfg():
    """House config as spec v5 section 10 writes it (owner: brain on every room)."""
    return A.judge_config()


@pytest.fixture(scope="session")
def baseline(jcfg, tmp_path_factory):
    """Scenario run without restarts, computed once per session."""
    def get(name: str):
        if name not in _BASELINES:
            _BASELINES[name] = S.run(name, jcfg, tmp_path_factory.mktemp(f"base_{name}"))
        return _BASELINES[name]
    return get


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    if A.ADAPTER_NOTES:
        terminalreporter.write_sep("-", "judge adapter fallbacks taken (see tests/judge/INTERFACE.md)")
        for n in A.ADAPTER_NOTES:
            terminalreporter.write_line(f"  {n}")
