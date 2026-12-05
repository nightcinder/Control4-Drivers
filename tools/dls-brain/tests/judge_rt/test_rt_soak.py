"""RT-13: chaos soak. 30 scaled minutes (link timings x1/60, 30 s of wall time) of random faults.

Runtime + real ActuatorLink + real Brain (live, every room owner: brain)
against the fake actuator, with chaos.Chaos knobs flipped at random every
0.25 s and random sensor, hand and scene inputs. Invariants, from the wire log
and the outside only:

- no SET/CCT on a session before its reconcile SNAP was answered, and none
  while the session's last A/PONG said off (a command already on the wire
  when A off left is tolerated: 150 ms);
- the runtime task never ends with an exception, and no `DLS2 step failed`
  alert is ever raised;
- shadow_log and writer_log are empty whenever the loop is between steps.

A second run does the same in shadow and requires zero SET/CCT bytes.
"""

from __future__ import annotations

import asyncio
import random
import time

import pytest

from chaos import Chaos
from dls.brain import PhoneEvent, SensorEvent, SensorLinkEvent
from fake_actuator_tcp import wire_violations
from rt_support import as_set, memory_sink, run, script_brain_class, wait_until, write_config
from runtime_rig import Rig

SCALE = 1 / 60
SOAK_S = 30.0


def scaled_link():
    return dict(ping_s=10 * SCALE * 2, pong_timeout_s=5 * SCALE * 3, snap_s=60 * SCALE,
                auth_timeout_s=5 * SCALE * 3, backoff_s=tuple(b * SCALE * 2 for b in (1, 2, 5, 10, 30)))


async def chaos_driver(rig: Rig, rng: random.Random, until: float, log: list[str]):
    srv = rig.server
    lights = [568, 331, 333, 335, 478, 476, 337, 482]
    for sid in ("laundry_ep1", "bar_epp"):
        rig.submit(SensorLinkEvent(sid, True, frozenset({"occupancy", "pir"})))
        rig.submit(SensorEvent(sid, occupancy=False))
        rig.submit(SensorEvent(sid, pir=False))
    while time.monotonic() < until:
        await asyncio.sleep(0.25)
        ch = srv.chaos
        ch.drop_l = rng.choice([0.0, 0.0, 0.1])
        ch.dup_l = rng.choice([0.0, 0.0, 0.2])
        ch.reorder_l = rng.choice([0.0, 0.0, 0.2])
        ch.delay_l_s = rng.choice([0.0, 0.0, 0.05])
        ch.split_writes = rng.random() < 0.3
        ch.no_pong = rng.random() < 0.05
        r = rng.random()
        if r < 0.04:
            srv.drop_brain()
            log.append("drop")
        elif r < 0.07:
            ch.close_mid_snap = 1
            log.append("close_mid_snap")
        elif r < 0.10:
            srv.new_boot()
            srv.drop_brain()
            log.append("reboot")
        elif r < 0.14:
            ch.jump_n = rng.randint(2, 5)
            log.append("jump_n")
        elif r < 0.20:
            ch.err_next.append(rng.choice(["BUSY", "OFF", "LIGHT"]))
            log.append("err_next")
        elif r < 0.26:
            srv.set_automation(not srv.automation)
            log.append(f"automation {srv.automation}")
        elif r < 0.32:
            srv.automation = not srv.automation       # switch flips with the A line lost
            srv.fa.automation = srv.automation
            log.append("automation silent")
        elif r < 0.42:
            srv.hand(rng.choice(lights), rng.choice([0, 20, 50, 80]), fade_ms=rng.choice([0, 2000]))
        elif r < 0.45:
            srv.send_scene("Downstairs", rng.choice(["Max", "Evening", "Dinner", "Off"]))
        if rng.random() < 0.3:
            sid = rng.choice(["laundry_ep1", "bar_epp"])
            field = rng.choice(["occupancy", "pir"])
            rig.submit(SensorEvent(sid, **{field: rng.random() < 0.6}))
        if rng.random() < 0.05:
            rig.submit(PhoneEvent("judge", rng.random() < 0.8))


@pytest.mark.parametrize("shadow", [False, True])
def test_rt13_chaos_soak(tmp_path, shadow):
    cfgp = write_config(tmp_path, shadow=shadow, owner=None if shadow else "brain")
    Brain = script_brain_class()
    sink = memory_sink()
    rng = random.Random(1305 + int(shadow))

    async def body():
        rig = await Rig(cfgp, tmp_path / "state.json", brain_factory=Brain, sinks=[sink],
                        link_kw=scaled_link(), seed=rng.randint(0, 999)).start()
        srv = rig.server
        events: list[str] = []
        problems: list[str] = []
        try:
            assert await wait_until(lambda: any(ln.line == "END" for ln in srv.tx()), 5), "link never reconciled"
            until = time.monotonic() + SOAK_S
            driver = asyncio.ensure_future(chaos_driver(rig, rng, until, events))
            while time.monotonic() < until:
                for b in Brain.instances:
                    if b.shadow_log or b.writer_log:
                        problems.append(f"undrained shadow_log={len(b.shadow_log)} writer_log={len(b.writer_log)}")
                alerts = as_set(rig.runtime.alerts)
                if any(a.startswith("DLS2 step failed") for a in alerts):
                    problems.append(f"step failure alert: {sorted(alerts)}")
                if rig.task_error() is not None:
                    problems.append(f"runtime task died: {rig.task_error()!r}")
                    break
                await asyncio.sleep(0.05)
            await driver
            srv.chaos = Chaos()
            await asyncio.sleep(1.0)
            assert rig.task_error() is None, rig.task_error()
            assert not problems, problems[:5]
            if shadow:
                assert not srv.device_lines(), [ln.line for ln in srv.device_lines()][:5]
            else:
                bad = wire_violations(srv)
                assert not bad, bad[:5]
            assert len(srv.conns) >= 3, f"the soak caused too few sessions ({len(srv.conns)}): {events[:10]}"
        finally:
            await rig.stop()

    run(body(), timeout=SOAK_S + 40)
