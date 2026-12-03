"""RT-14: shadow_judge.py self-test. It catches a planted S7 fade, S3 jump and S2 drop and passes a clean trace.

This test needs no builder code; it is green from the start.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json

import pytest

import shadow_judge as SJ
from dls.curve import HOME_TZ
from rt_support import load_cfg, write_config

T0 = datetime(2026, 12, 2, 18, 0, 0, tzinfo=HOME_TZ)


@pytest.fixture(scope="module")
def cfg(tmp_path_factory):
    return load_cfg(write_config(tmp_path_factory.mktemp("rt_sj"), shadow=True, owner=None))


def rec(sec: float, stream: str, line: str) -> dict:
    return {"ts": (T0 + timedelta(seconds=sec)).isoformat(), "stream": stream, "mode": "shadow", "line": line}


def clean_trace() -> list[dict]:
    return [
        rec(0, "sensor", "sensor=laundry_ep1 input=presence value=true"),
        rec(0.1, "sensor", "sensor=laundry_ep1 input=pir value=true"),
        rec(0.2, "would", "light=568 kind=SET value=80 fade_ms=1000 p=1 transition=walk_in room=laundry "
                          "occupancy=people actual=0"),
        rec(1.5, "writer", "light=568 level=80 src=dls"),
        rec(300, "writer", "light=331 level=40 src=dls"),
        rec(360, "would", "light=331 kind=SET value=41 fade_ms=30000 p=0 transition=drift room=living_room"),
        rec(420, "would", "light=331 kind=SET value=42 fade_ms=30000 p=0 transition=drift room=living_room"),
        rec(500, "writer", "light=333 level=45 src=dls would=40"),
        rec(600, "would", "light=476 kind=CCT value=2700 fade_ms=2000 p=0 transition=colour room=downstairs_lamps"),
        rec(1800, "sensor", "sensor=laundry_ep1 input=presence value=false"),
        rec(1800.1, "sensor", "sensor=laundry_ep1 input=pir value=false"),
        rec(1860, "would", "light=568 kind=SET value=0 fade_ms=30000 p=0 transition=vacancy room=laundry"),
        rec(1900, "would", "light=478 kind=SET value=100 fade_ms=500 p=1 transition=scene room=downstairs_lamps"),
    ]


def test_rt14_clean_trace_passes(cfg):
    res = SJ.judge(clean_trace(), cfg)
    assert res.ok, [(f.rule, f.detail) for f in res.findings]
    assert len(res.differences) == 1 and res.differences[0][1] == 333, "every writer difference is listed"
    assert any("evening" in k for k in res.periods)


@pytest.mark.parametrize("plant,rule", [
    (rec(2000, "would", "light=568 kind=SET value=80 fade_ms=500 p=1 transition=walk_in room=laundry"), "S7"),
    (rec(480, "would", "light=331 kind=SET value=52 fade_ms=30000 p=0 transition=drift room=living_room"), "S3"),
    (rec(5, "would", "light=568 kind=SET value=0 fade_ms=30000 p=0 transition=vacancy room=laundry"), "S2"),
    (rec(10, "would", "light=568 kind=SET value=40 fade_ms=2000 p=0 transition=daylight room=laundry"), "S2"),
])
def test_rt14_planted_fault_is_caught(cfg, plant, rule):
    res = SJ.judge(clean_trace() + [plant], cfg)
    assert not res.ok
    assert rule in res.rules(), [(f.rule, f.detail) for f in res.findings]


def test_rt14_s2_uses_raw_sensors_not_brain_occupancy(cfg):
    # the brain says vacant, but the raw presence input still shows a person: S2 applies
    trace = clean_trace() + [rec(20, "would", "light=568 kind=SET value=0 fade_ms=30000 p=0 transition=vacancy "
                                              "room=laundry occupancy=vacant")]
    assert "S2" in SJ.judge(trace, cfg).rules()


def test_rt14_cli_writes_report(cfg, tmp_path):
    p = tmp_path / "trace.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in clean_trace()), encoding="utf-8")
    out = tmp_path / "report.md"
    code = SJ.main([str(p), "--config", str(write_config(tmp_path, shadow=True, owner=None, name="c.yaml")),
                    "--out", str(out)])
    assert code == 0
    md = out.read_text(encoding="utf-8")
    assert "PASS" in md and "light 333" in md
