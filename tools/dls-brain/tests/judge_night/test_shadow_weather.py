"""Run shadow weather through the real runtime and brain with scripted inputs."""

import asyncio
from datetime import UTC, timedelta
from types import SimpleNamespace

from astral.sun import elevation
import pytest

import judge_night_harness as H
from judge_night_harness import LEVEL, LIGHT, ROOM, SENSOR
from judge_rt.rt_support import FakeLink, logfmt


@pytest.mark.parametrize("thresholds", [False, True], ids=["uncalibrated", "calibrated"])
def test_j18_shadow_fetch_logs_and_gates_estimate(tmp_path, monkeypatch, thresholds):
    from dls.brain import Brain, OutdoorEstimateEvent, SensorEvent, SensorLinkEvent, SnapEvent
    from dls.config import load_config_dict
    from dls2rt import runtime as rt
    from dls2rt.shadowlog import MemorySink

    doc = H.house()
    doc["shadow"] = True
    doc["rooms"][ROOM]["daylight"] = {"dark": 2, "bright": 12}
    doc["profiles"]["judge"]["daylight"] = True
    if thresholds:
        doc["outdoor_estimate"] = {"dark": 0, "bright": 22_000}
    config = load_config_dict(doc, location=H.LOCATION)
    monkeypatch.setattr(rt, "load_config", lambda _: config)

    # Both geometric and apparent solar elevation round to a 22% walk-in here.
    now = H.clock(8, 32).astimezone(UTC)
    radiation = {
        "shortwave_radiation": 140,
        "direct_radiation": 95,
        "diffuse_radiation": 45,
        "direct_normal_irradiance": 112,
    }
    sample = OutdoorEstimateEvent(now - timedelta(minutes=1), **radiation)
    fetches = []

    def fetch(location):
        fetches.append(location)
        return sample

    monkeypatch.setattr(rt.weather, "fetch", fetch)
    sink = MemorySink()
    clock = SimpleNamespace(now=lambda: now, monotonic=lambda: now.timestamp())
    entry = SensorEvent(SENSOR, pir=True, occupancy=True)

    def link_factory(**options):
        options["on_event"](SnapEvent(H.physical_actuator(doc).snapshot(now)))
        return FakeLink(**options)

    async def run():
        nonlocal now
        weather_seen = asyncio.Event()
        entry_seen = asyncio.Event()

        class ObservedBrain(Brain):
            def step(self, at, events):
                commands = super().step(at, events)
                if sample in events:
                    weather_seen.set()
                if entry in events:
                    entry_seen.set()
                return commands

        runtime = rt.Runtime(tmp_path / "house.yaml", tmp_path / "state.json", clock=clock,
                             sinks=sink, link_factory=link_factory, brain_factory=ObservedBrain)
        runtime.phone("phone", True)
        runtime.submit(SensorLinkEvent(SENSOR, True, frozenset({"pir", "occupancy"})))
        runtime.submit(SensorEvent(SENSOR, pir=False, occupancy=False))
        task = asyncio.create_task(runtime.run())
        try:
            try:
                await asyncio.wait_for(weather_seen.wait(), timeout=2)
            except TimeoutError:
                if not fetches:
                    pytest.fail("shadow runtime did not fetch Open-Meteo", pytrace=False)
                pytest.fail("runtime fetched Open-Meteo but the brain did not receive the sample", pytrace=False)
            now += timedelta(seconds=31)
            runtime.submit(entry)
            await asyncio.wait_for(entry_seen.wait(), timeout=2)
        finally:
            runtime.request_stop()
            await asyncio.wait_for(task, timeout=2)

    asyncio.run(run())
    assert H.LOCATION in fetches
    if thresholds:
        expected_level = 18  # 60 * (22,000 - 140 * 110) / 22,000.
    else:
        angle = elevation(H.LOCATION.observer, now, with_refraction=False)
        assert 0 < angle < 20
        expected_level = int(LEVEL * (1 - angle / 20) + 0.5)

    rows = [(row["labels"]["stream"], logfmt(row["line"])) for row in sink.records
            if row["labels"]["mode"] == "shadow"]
    on_levels = [int(fields["value"]) for stream, fields in rows
                 if stream == "would" and fields.get("light") == str(LIGHT) and fields.get("kind") == "SET"
                 and int(fields["value"]) > 0]
    assert on_levels and on_levels[0] == expected_level, f"shadow walk-in should yield {expected_level}%: {on_levels}"

    weather_rows = [fields for stream, fields in rows if stream == "daylight" and radiation.keys() <= fields.keys()]
    assert weather_rows, "shadow daylight log omitted the four radiation values"
    assert any(
        all(float(fields[name]) == value for name, value in radiation.items())
        and any(float(fields.get(name, "nan")) == 15_400 for name in ("outdoor_lux", "estimate", "lux"))
        for fields in weather_rows
    ), "shadow daylight log did not record the four scripted values and 15,400 lx estimate"
