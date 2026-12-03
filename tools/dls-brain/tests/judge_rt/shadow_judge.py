"""Judge a shadow-week trace (STEP5-PLAN.md section 5) and write a markdown report.

Usage (from tools/dls-brain):
    python tests/judge_rt/shadow_judge.py <trace.jsonl> [--config config/house.yaml] [--out report.md]

Input: the JSONL that shadow/fetch.py writes, one object per line:
    {"ts": "<ISO 8601 with offset>", "stream": "would|writer|sensor|decision|...", "mode": "...", "line": "<logfmt>"}

Judged (pass criteria 1-4 of plan section 5):
- S7: no would-be command (except a scene) with a fade under 1000 ms;
- S3: no would-be drift command moves a light by more than max(1, floor(15% of its real level)), capped at
  4 points, and no two drift commands to one light within 30 s;
- S2: while the raw sensors of the light's room show a person (latest presence or tracking True on any of
  the room's sensors), no would-be command (except a scene, hand or re-on) sends level 0 or lowers the real
  level by more than min(4, max(1, floor(level x 0.15))) within the next 30 s;
- every writer difference (`would=` present) is listed for explanation.

The real level of each light is rebuilt from the writer reports (the light's actual level, set at that
moment) and the would-be commands (linear fade from the real level to the target over fade_ms), as the
round-4 judge's S2 check does. Occupancy truth is the raw `sensor` stream, never the brain's `occupancy=`.
Recorded per period (evening 17-23, night 23-07, morning 07-12, other): counts, findings, differences.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import json
import math
from pathlib import Path
import sys
from typing import Iterable

HERE = Path(__file__).resolve().parent
BRAIN_ROOT = HERE.parents[1]
EXEMPT_S2 = {"scene", "hand", "re_on", "reon"}


def logfmt(line: str) -> dict[str, str]:
    out: dict[str, str] = {}
    i, n = 0, len(line)
    while i < n:
        while i < n and line[i] == " ":
            i += 1
        j = i
        while j < n and line[j] not in "= ":
            j += 1
        key = line[i:j]
        if j < n and line[j] == "=":
            j += 1
            if j < n and line[j] == '"':
                k, val = j + 1, []
                while k < n and line[k] != '"':
                    if line[k] == "\\" and k + 1 < n:
                        k += 1
                    val.append(line[k])
                    k += 1
                out[key] = "".join(val)
                i = k + 1
            else:
                k = j
                while k < n and line[k] != " ":
                    k += 1
                out[key] = line[j:k]
                i = k
        else:
            if key:
                out[key] = ""
            i = j
    return out


def cap(level: float) -> int:
    return min(4, max(1, math.floor(level * 0.15)))


@dataclass
class Finding:
    rule: str
    time: datetime
    light: int
    detail: str


@dataclass
class Result:
    findings: list[Finding] = field(default_factory=list)
    differences: list[tuple[datetime, int, str, str]] = field(default_factory=list)
    periods: dict[str, dict[str, int]] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.findings

    def rules(self) -> set[str]:
        return {f.rule for f in self.findings}


class LightModel:
    """Real level from writer reports (exact) and would-be commands (linear fades)."""

    def __init__(self):
        self.seg: dict[int, tuple[datetime, float, float, datetime]] = {}

    def at(self, lid: int, t: datetime) -> float:
        s = self.seg.get(lid)
        if s is None:
            return 0.0
        t0, a, b, t1 = s
        if t >= t1 or t1 <= t0:
            return b
        if t <= t0:
            return a
        return a + (b - a) * (t - t0).total_seconds() / (t1 - t0).total_seconds()

    def report(self, lid: int, t: datetime, level: float) -> None:
        self.seg[lid] = (t, level, level, t)

    def command(self, lid: int, t: datetime, value: float, fade_ms: int) -> None:
        start = self.at(lid, t)
        self.seg[lid] = (t, start, value, t + timedelta(milliseconds=max(0, fade_ms)))


def period(t: datetime) -> str:
    h = t.hour
    if 17 <= h < 23:
        name = "evening"
    elif h >= 23 or h < 7:
        name = "night"
    elif 7 <= h < 12:
        name = "morning"
    else:
        name = "day"
    day = (t - timedelta(hours=7)).date() if name == "night" else t.date()
    return f"{day.isoformat()} {name}"


def _rooms(config) -> tuple[dict[int, str], dict[str, list[str]]]:
    light_room = {lid: lt.room_id for lid, lt in config.lights_by_id.items()}
    room_sensors = {rid: list(room.sensors) for rid, room in config.rooms.items() if room.source == "sensor"}
    return light_room, room_sensors


def judge(records: Iterable[dict], config) -> Result:
    light_room, room_sensors = _rooms(config)
    recs = []
    for r in records:
        t = datetime.fromisoformat(r["ts"])
        recs.append((t, r.get("stream", ""), logfmt(r.get("line", ""))))
    recs.sort(key=lambda x: x[0])
    res = Result()
    model = LightModel()
    sensor_state: dict[tuple[str, str], bool] = {}
    last_drift: dict[int, datetime] = {}

    def person(room: str | None) -> bool:
        if room is None:
            return False
        return any(sensor_state.get((sid, inp)) is True
                   for sid in room_sensors.get(room, []) for inp in ("presence", "occupancy", "track"))

    for t, stream, f in recs:
        p = res.periods.setdefault(period(t), {"would": 0, "writer": 0, "differences": 0, "findings": 0})
        if stream == "sensor":
            sid, inp, val = f.get("sensor"), f.get("input"), f.get("value")
            if sid and inp and val is not None:
                sensor_state[(sid, inp)] = val.lower() in ("1", "true", "on")
        elif stream == "writer":
            p["writer"] += 1
            try:
                lid = int(f["light"])
            except (KeyError, ValueError):
                continue
            lvl = f.get("level", "-")
            if lvl not in ("-", "", "None"):
                model.report(lid, t, float(lvl))
            if f.get("would") not in (None, "", "None", "-"):
                p["differences"] += 1
                res.differences.append((t, lid, f"level={lvl}", f"would={f['would']} src={f.get('src', '')}"))
        elif stream == "would":
            p["would"] += 1
            try:
                lid = int(f["light"])
                value = int(f["value"])
                fade = int(f.get("fade_ms", "0"))
            except (KeyError, ValueError):
                continue
            kind = f.get("kind", "SET")
            tr = f.get("transition", "")
            n_before = len(res.findings)
            if fade < 1000 and tr != "scene":
                res.findings.append(Finding("S7", t, lid, f"{kind} {value} fade {fade} ms ({tr})"))
            if kind == "SET":
                real = model.at(lid, t)
                if tr == "drift":
                    if abs(value - real) > cap(real):
                        res.findings.append(Finding("S3", t, lid, f"drift {real:.1f}->{value} > {cap(real)}"))
                    prev = last_drift.get(lid)
                    if prev is not None and (t - prev).total_seconds() < 30:
                        res.findings.append(Finding("S3", t, lid, f"two drift commands {(t - prev).total_seconds():.0f} s apart"))
                    last_drift[lid] = t
                room = f.get("room") or light_room.get(lid)
                if tr not in EXEMPT_S2 and person(room):
                    after = real + (value - real) * min(1.0, 30000 / fade) if fade > 0 else value
                    if value == 0:
                        res.findings.append(Finding("S2", t, lid, f"level 0 while the sensors of {room} show a person"))
                    elif real - after > cap(real):
                        res.findings.append(Finding("S2", t, lid,
                                                    f"drop {real:.1f}->{after:.1f} in 30 s while {room} occupied"))
                model.command(lid, t, value, fade)
            p["findings"] += len(res.findings) - n_before
    return res


def report_md(res: Result, source: str = "") -> str:
    out = [f"# Shadow review {source}".rstrip(), "",
           f"Result: **{'PASS' if res.ok else 'FAIL'}** ({len(res.findings)} findings, "
           f"{len(res.differences)} writer differences to explain)", ""]
    out += ["| Period | would | writer | differences | findings |", "|---|---|---|---|---|"]
    for k in sorted(res.periods):
        v = res.periods[k]
        out.append(f"| {k} | {v['would']} | {v['writer']} | {v['differences']} | {v['findings']} |")
    if res.findings:
        out += ["", "## Findings", ""]
        out += [f"- {f.rule} {f.time.isoformat()} light {f.light}: {f.detail}" for f in res.findings]
    if res.differences:
        out += ["", "## Writer differences (explain each: curve by design, hand, scene, sensor, brain fault)", ""]
        out += [f"- {t.isoformat()} light {lid}: {a} {b}" for t, lid, a, b in res.differences]
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("trace")
    ap.add_argument("--config", default=str(BRAIN_ROOT / "config" / "house.yaml"))
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    if str(BRAIN_ROOT) not in sys.path:
        sys.path.insert(0, str(BRAIN_ROOT))
    from dls.config import load_config
    cfg = load_config(Path(a.config))
    with open(a.trace, encoding="utf-8") as fh:
        res = judge((json.loads(ln) for ln in fh if ln.strip()), cfg)
    md = report_md(res, Path(a.trace).name)
    if a.out:
        Path(a.out).write_text(md, encoding="utf-8")
    else:
        print(md)
    return 0 if res.ok else 1


if __name__ == "__main__":
    sys.exit(main())
