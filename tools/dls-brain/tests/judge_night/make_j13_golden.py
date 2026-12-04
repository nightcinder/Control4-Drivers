"""Generate fixtures/j13_golden.json from frozen legacy_ref/dls_presence_current.py.

Run from repo root:
    python tools/dls-brain/tests/judge_night/make_j13_golden.py

Uses only public inputs: fake aioesphomeapi APIClient state callbacks, injected clock,
Poller.tick(), and a recording transport. Laundry room only; fixed scripted inputs:
  1. Hallway PIR rise with no radar (pir=True, mmwave=False, then pir=False)
  2. Radar and PIR together (mmwave=True, pir=True; pir falls while mmwave holds)
  3. Both clearing (mmwave=False, pir=False)
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
import sys
import types
from typing import Any

HERE = Path(__file__).resolve().parent
LEGACY_REF = HERE / "legacy_ref" / "dls_presence_current.py"
GOLDEN_OUT = HERE / "fixtures" / "j13_golden.json"

LAUNDRY_HOST = "laundry-ep1.test"
TOKEN = "judge-night-token"
# Fixed UTC epoch (2026-12-02T12:00:00Z). Laundry has night=None so localtime is never consulted.
T0_EPOCH = 1796212800.0

# Fixed scripted events: (dt_seconds, actions_list)
# Each action is ["set", object_id, bool_value] or ["tick"]
J13_SCRIPT: list[dict[str, Any]] = [
    {"dt": 0.0, "changes": [], "phase": "init"},
    {"dt": 10.0, "changes": [["pir", True]], "phase": "hallway_pir_no_radar"},
    {"dt": 12.0, "changes": [], "phase": "hallway_pir_no_radar"},
    {"dt": 20.0, "changes": [["pir", False]], "phase": "hallway_pir_cleared"},
    {"dt": 25.0, "changes": [], "phase": "hallway_pir_cleared"},
    {"dt": 40.0, "changes": [["mmwave", True], ["pir", True]], "phase": "radar_and_pir_together"},
    {"dt": 42.0, "changes": [], "phase": "radar_and_pir_together"},
    {"dt": 60.0, "changes": [["pir", False]], "phase": "radar_holds_after_pir_falls"},
    {"dt": 70.0, "changes": [], "phase": "radar_holds_after_pir_falls"},
    {"dt": 100.0, "changes": [["mmwave", False]], "phase": "both_clearing"},
    {"dt": 105.0, "changes": [], "phase": "both_clearing"},
    {"dt": 130.0, "changes": [], "phase": "post_clear_steady"},
]


class BinarySensorInfo:
    def __init__(self, key: int, object_id: str) -> None:
        self.key = key
        self.object_id = object_id
        self.name = object_id


class SensorInfo:
    def __init__(self, key: int, object_id: str, unit_of_measurement: str = "") -> None:
        self.key = key
        self.object_id = object_id
        self.name = object_id
        self.unit_of_measurement = unit_of_measurement


class BinarySensorState:
    def __init__(self, key: int, state: Any, missing_state: bool = False) -> None:
        self.key = key
        self.state = state
        self.missing_state = missing_state


class SensorState:
    def __init__(self, key: int, state: Any, missing_state: bool = False) -> None:
        self.key = key
        self.state = state
        self.missing_state = missing_state


class _FakeLaundryDevice:
    def __init__(self) -> None:
        self.entities = [
            ("mmwave", "binary", ""),
            ("pir", "binary", ""),
            ("occupancy", "binary", ""),
            ("illuminance", "sensor", "lx"),
        ]
        self.values: dict[str, Any] = {
            "mmwave": False,
            "pir": False,
            "occupancy": False,
            "illuminance": 20.0,
        }
        self.cb = None
        self.connected = False

    def key(self, oid: str) -> int:
        for i, (o, _k, _u) in enumerate(self.entities):
            if o == oid:
                return 1000 + i
        raise KeyError(oid)

    def infos(self) -> list[Any]:
        out: list[Any] = []
        for i, (oid, kind, unit) in enumerate(self.entities):
            k = 1000 + i
            if kind == "binary":
                out.append(BinarySensorInfo(k, oid))
            else:
                out.append(SensorInfo(k, oid, unit))
        return out

    def deliver(self, oid: str, value: Any) -> None:
        self.values[oid] = value
        if self.cb is not None and self.connected:
            kind = next(k for o, k, _u in self.entities if o == oid)
            cls = BinarySensorState if kind == "binary" else SensorState
            self.cb(cls(self.key(oid), value, False))


def run_j13_legacy(dp_module: Any) -> dict[str, Any]:
    """Run the fixed J13 Laundry script against a loaded dls_presence module."""
    dev = _FakeLaundryDevice()

    class APIClient:
        def __init__(self, address: str, port: int, password: str, noise_psk: str | None = None, **_kw: Any) -> None:
            self.address = address
            self.port = port
            self.noise_psk = noise_psk

        @property
        def is_connected(self) -> bool:
            return dev.connected

        async def connect(self, login: bool = True, **_kw: Any) -> None:
            dev.connected = True

        async def list_entities_services(self):
            return dev.infos(), []

        def subscribe_states(self, cb) -> None:
            dev.cb = cb
            for oid, kind, _u in dev.entities:
                cls = BinarySensorState if kind == "binary" else SensorState
                cb(cls(dev.key(oid), dev.values[oid], False))

        async def disconnect(self) -> None:
            dev.connected = False

    fake_mod = types.ModuleType("aioesphomeapi")
    fake_mod.APIClient = APIClient
    fake_mod.BinarySensorInfo = BinarySensorInfo
    fake_mod.SensorInfo = SensorInfo
    fake_mod.BinarySensorState = BinarySensorState
    fake_mod.SensorState = SensorState

    prev_aio = sys.modules.get("aioesphomeapi")
    sys.modules["aioesphomeapi"] = fake_mod
    try:
        return asyncio.run(_run_async(dp_module, dev))
    finally:
        if prev_aio is None:
            sys.modules.pop("aioesphomeapi", None)
        else:
            sys.modules["aioesphomeapi"] = prev_aio


async def _run_async(dp: Any, dev: _FakeLaundryDevice) -> dict[str, Any]:
    now_box = [T0_EPOCH]
    recorded: list[list[Any]] = []
    notes: list[list[Any]] = []
    logs: list[str] = []

    def clock() -> float:
        return now_box[0]

    def transport(lines: list[str]) -> list[str]:
        dt = round(now_box[0] - T0_EPOCH, 3)
        for ln in lines:
            recorded.append([dt, ln])
        return ["OK"] * len(lines)

    def notify(subject: str, body: str) -> bool:
        notes.append([round(now_box[0] - T0_EPOCH, 3), subject])
        return True

    esp_cfg = [{"host": LAUNDRY_HOST, "entity": "mmwave", "pir": "pir"}]
    rooms = {
        "Laundry": dp.RoomCfg("Laundry", ["esp"], 240, esp_cfg, []),
    }
    watcher = dp.EsphomeWatcher({"Laundry": esp_cfg}, log=logs.append)
    poller = dp.Poller(
        rooms,
        token=TOKEN,
        transport=transport,
        notify=notify,
        log=logs.append,
        clock=clock,
        esp=watcher,
        occ_repeat=60.0,
    )
    poller.set_presence("HOME")

    task = asyncio.create_task(watcher._device_loop(LAUNDRY_HOST, watcher.devs[LAUNDRY_HOST]))
    try:
        for _ in range(100):
            if dev.connected and dev.cb is not None:
                break
            await asyncio.sleep(0.01)
        assert dev.connected and dev.cb is not None, "fake laundry device failed to subscribe"

        for step in J13_SCRIPT:
            now_box[0] = T0_EPOCH + float(step["dt"])
            for oid, val in step["changes"]:
                dev.deliver(oid, val)
            poller.tick(now_box[0])
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    boot = str(poller.boot_id)
    norm_lines = [
        [dt, ln.replace(f"HELLO {boot} ", "HELLO <boot> ")]
        for dt, ln in recorded
    ]
    occ_lines = [entry for entry in norm_lines if entry[1].startswith("OCC ")]
    return {
        "t0_epoch": T0_EPOCH,
        "host": LAUNDRY_HOST,
        "token": TOKEN,
        "script": J13_SCRIPT,
        "lines": norm_lines,
        "occ_lines": occ_lines,
        "notes": notes,
    }


def load_module(path: Path, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> None:
    dp = load_module(LEGACY_REF, "dls_presence_legacy_ref")
    out = run_j13_legacy(dp)
    out["source"] = f"legacy_ref/dls_presence_current.py (VERSION {getattr(dp, 'VERSION', 'unknown')})"
    GOLDEN_OUT.parent.mkdir(parents=True, exist_ok=True)
    GOLDEN_OUT.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {GOLDEN_OUT} ({len(out['lines'])} lines, {len(out['occ_lines'])} OCC lines)")


if __name__ == "__main__":
    main()
