"""Run the night judge in isolation from the other DLS fixtures."""

import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1]), str(HERE.parent / "judge"), str(HERE.parent)]

import judge_night_harness as H
from legacy_room_gate import enable_legacy_room_gate_bridge


@pytest.fixture(autouse=True)
def _exercise_live_lighting_on_v43(request, monkeypatch):
    if not request.node.name.startswith(("test_j36", "test_j39")):
        enable_legacy_room_gate_bridge(monkeypatch)


@pytest.fixture(params=["core", "dls2"])
def target(request):
    return request.param


@pytest.fixture
def rig_factory(tmp_path):
    count = 0

    def build(target, start, *, document=None, states=None, levels=None, home=True, persist=False):
        nonlocal count
        document = document if document is not None else H.house()
        if states is None:
            states = {sid: dict.fromkeys(H.declared(spec), False) for sid, spec in document["sensors"].items()}
        levels = levels or {}
        if target == "core" and H.NATIVE_CORE:
            return H.CoreRig(start, document, states, levels)
        count += 1
        state_path = tmp_path / f"state-{count}.json" if persist else None
        return H.Dls2Rig(start, document, states, levels, state_path, home=home, target=target)

    return build
