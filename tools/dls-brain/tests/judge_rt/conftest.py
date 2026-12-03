"""Fixtures for the runtime judge (tests/judge_rt, STEP5-PLAN.md section 9).

Run from tools/dls-brain:  .venv\\Scripts\\python.exe -m pytest tests/judge_rt

The suite always collects. Each test imports dls2rt (and the dls_presence 2.0.0
hooks) itself and fails with a clear message while they are missing.
"""

from __future__ import annotations

from pathlib import Path
import sys

_HERE = Path(__file__).resolve().parent
_BRAIN = _HERE.parents[1]
_JUDGE = _HERE.parent / "judge"
for p in (str(_BRAIN), str(_HERE), str(_JUDGE)):
    if p not in sys.path:
        sys.path.insert(0, p)


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _link_sends_a_on_after_auth():
    """Override tests/conftest.py's autouse fixture of the same name.

    That fixture injects `A on` into every new Brain's first step for the legacy
    tests. Here the real link and the fake actuator deliver the `A` lines, so
    the brain must see exactly what the wire carries.
    """
    yield


@pytest.fixture(autouse=True)
def _live_mode_allowed(monkeypatch):
    """Adjudication 1: the DLS2_SHADOW_ONLY guard (review M1) is intended and defaults on.

    The judge's live-mode tests opt out with DLS2_SHADOW_ONLY=0. The guard's own
    tests (test_rt_guard.py) delete or set the variable themselves.
    """
    monkeypatch.setenv("DLS2_SHADOW_ONLY", "0")
    yield
