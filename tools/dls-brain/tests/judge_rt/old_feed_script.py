"""A scripted sensor day for the old 8730 feed (RT-12), run against any dls_presence module.

`scripted_day(dp)` drives dls_presence.Poller with a real EsphomeWatcher (its
state set directly, as the device threads would), a scripted robot and a
fake DLS transport, through 24 hours of local time on 2026-12-02/03 in 15 s
ticks. It returns every line sent to DLS and every notify subject, with the
time as an offset in seconds. The HELLO bootId (the start clock) is replaced
by a placeholder so the trace does not depend on the machine's time zone.

`http_probe(dp)` returns the normalised answers of GET /health, GET /metrics
and POST /arrival for fixed inputs.

record_golden.py runs both against the 1.6.7 code at 7acf086 and writes
golden/v167_feed.json; test_rt_presence.py runs them against the working tree.
"""

from __future__ import annotations

import http.client
import json
import re
import threading
import time
from http.server import ThreadingHTTPServer

BAR = "bar-epp.test"
LAUNDRY = "laundry-ep1.test"
TOK = "judge-feed-token"
ARRIVAL = "judge-arrival-token"


class Clock:
    def __init__(self, t: float):
        self.t = t

    def __call__(self) -> float:
        return self.t


class Robot:
    def __init__(self):
        self.room = None
        self.dock = False

    def room_value(self, now, names):
        if self.dock:
            return False
        if self.room is None:
            return None
        return self.room.lower() in {n.lower() for n in names}

    def docked(self, now):
        return self.dock


class Transport:
    def __init__(self, clock: Clock):
        self.clock = clock
        self.lines: list[list] = []
        self.mode: list[str] = []   # queued faults: "raise" | "auth"

    def __call__(self, lines):
        t = self.clock.t
        if self.mode:
            m = self.mode.pop(0)
            if m == "raise":
                raise ConnectionError("judge: DLS unreachable")
            if m == "auth":
                for ln in lines:
                    self.lines.append([t, ln, "ERR AUTH"])
                return ["ERR AUTH"] * len(lines)
        for ln in lines:
            self.lines.append([t, ln, "OK"])
        return ["OK"] * len(lines)


def _local(y, mo, d, h, mi) -> float:
    return time.mktime((y, mo, d, h, mi, 0, 0, 0, -1))


def scripted_day(dp) -> dict:
    t0 = _local(2026, 12, 2, 6, 0)
    clock = Clock(t0)
    rooms = {
        "LivingRoom": dp.RoomCfg("LivingRoom", ["esp"], 240,
                                 [{"host": BAR, "entity": "occupancy", "pir": "motion",
                                   "track": "tracking_presence", "nightPir": False}],
                                 [], (23 * 60, 7 * 60, 10), 60.0),
        "Laundry": dp.RoomCfg("Laundry", ["esp", "robot"], 240,
                              [{"host": LAUNDRY, "entity": "mmwave", "pir": "pir"}], ["Laundry"]),
    }
    logs: list[str] = []
    w = dp.EsphomeWatcher({k: c.esp for k, c in rooms.items()}, log=logs.append)
    robot = Robot()
    tr = Transport(clock)
    notes: list[list] = []

    def notify(subject, body):
        notes.append([clock.t - t0, subject])
        return True

    poller = dp.Poller(rooms, token=TOK, transport=tr, notify=notify, log=logs.append, clock=clock,
                       esp=w, robot=robot)

    def st(host, oid, v):
        with w.lock:
            w.state[(host, oid)] = v

    def at(h, m, day=2):
        return _local(2026, 12, day, h, m) - t0

    for oid in ("occupancy", "motion", "tracking_presence"):
        st(BAR, oid, False)
    for oid in ("mmwave", "pir"):
        st(LAUNDRY, oid, False)

    script = [
        (at(6, 0), lambda: poller.set_presence("HOME")),
        (at(7, 0), lambda: (st(LAUNDRY, "mmwave", True), st(LAUNDRY, "pir", True))),
        (at(7, 2), lambda: st(LAUNDRY, "pir", False)),
        (at(7, 10), lambda: st(LAUNDRY, "mmwave", False)),
        (at(8, 0), lambda: (st(BAR, "occupancy", True), st(BAR, "tracking_presence", True))),
        (at(8, 30), lambda: st(BAR, "tracking_presence", False)),        # static only: stuck after 240 min
        (at(13, 0), lambda: st(BAR, "motion", True)),
        (at(13, 5), lambda: (st(BAR, "occupancy", False), st(BAR, "motion", False))),
        (at(14, 0), lambda: setattr(robot, "room", "Laundry")),
        (at(14, 30), lambda: setattr(robot, "dock", True)),
        (at(15, 0), lambda: (setattr(robot, "dock", False), setattr(robot, "room", None))),
        (at(16, 0), lambda: tr.mode.extend(["raise", "raise", "raise"])),
        (at(17, 0), lambda: poller.set_presence("AWAY")),
        (at(18, 0), lambda: poller.set_presence("HOME")),
        (at(19, 0), lambda: (st(LAUNDRY, "mmwave", None), st(LAUNDRY, "pir", None))),
        (at(19, 5), lambda: (st(LAUNDRY, "mmwave", False), st(LAUNDRY, "pir", False))),
        (at(23, 30), lambda: (st(BAR, "occupancy", True), st(BAR, "motion", True))),   # cat PIR, gated at night
        (at(0, 30, 3), lambda: st(BAR, "tracking_presence", True)),
        (at(0, 32, 3), lambda: st(BAR, "tracking_presence", False)),
        (at(2, 0, 3), lambda: (st(BAR, "occupancy", False), st(BAR, "motion", False))),
        (at(5, 0, 3), lambda: tr.mode.append("auth")),
    ]
    script.sort(key=lambda x: x[0])
    end = at(6, 0, 3)
    i = 0
    t = 0.0
    while t <= end:
        while i < len(script) and script[i][0] <= t:
            script[i][1]()
            i += 1
        clock.t = t0 + t
        poller.tick(clock.t)
        t += 15.0
    boot = str(poller.boot_id)
    lines = [[round(tt - t0, 3), ln.replace(f"HELLO {boot} ", "HELLO <boot> "), rep] for tt, ln, rep in tr.lines]
    return {"lines": lines, "notes": notes}


def _norm_health(obj):
    if isinstance(obj, dict):
        return {k: _norm_health(v) for k, v in obj.items() if k not in ("last_ok_age_s", "until")}
    return obj


def http_probe(dp, *, last_state=None) -> dict:
    """GET /health, GET /metrics and POST /arrival on the module's own handler, normalised."""
    dp.ARRIVAL_TOKEN = ARRIVAL
    dp._last_state = last_state
    dp._force_home_until = 0.0
    dp.set_health(f"esp:{BAR}", True, 60)
    dp.set_health(f"esp:{LAUNDRY}", False, 60, reason="judge: missing binary_sensor")
    w = dp.EsphomeWatcher({"LivingRoom": [{"host": BAR, "entity": "occupancy", "pir": "motion"}]},
                          log=lambda *_: None)
    with w.lock:
        w.state[(BAR, "occupancy")] = True
        w.state[(BAR, "motion")] = False
        w.lux[(BAR, "illuminance")] = 4.5
        w.up[BAR] = True
    metrics = dp.metrics_text(w)
    metrics = re.sub(r'version="[^"]*"', 'version="<v>"', metrics)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), dp._FreshHandler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    out: dict = {"metrics": metrics}
    try:
        port = srv.server_address[1]

        def req(method, path, headers=None, body=None):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request(method, path, body=body, headers=headers or {})
            r = c.getresponse()
            data = r.read()
            c.close()
            try:
                parsed = json.loads(data)
            except Exception:
                parsed = None
            return [r.status, _norm_health(parsed)]

        out["health"] = req("GET", "/health")
        out["arrival_forbidden"] = req("POST", "/arrival", {"Content-Length": "2"}, b"{}")
        out["arrival"] = req("POST", "/arrival", {"X-Arrival-Token": ARRIVAL, "Content-Length": "2"}, b"{}")
    finally:
        srv.shutdown()
        srv.server_close()
    return out
