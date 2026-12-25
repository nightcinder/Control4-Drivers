"""S1-S7 judged against scripted ground truth (spec 1 and 14).

Inputs: the Rig's `truth` (who is really where, every hand and scene), the
commands the brain emitted, and what the fake actuator's lights really did.
Never the brain's occupancy, overrides or other state. Transition labels on
commands are printed for diagnosis only; no check depends on them.

Each check returns a list of violation strings (empty = pass).
"""

from __future__ import annotations

from datetime import datetime, timedelta
import math
from typing import Any

from dls.curve import resolve_time_expr

EPS = 1e-6


def drift_cap(level: float) -> int:
    """S3: the larger of 1 point and 15 % of the current level, never more than 4."""
    return int(min(4, max(1, math.floor(round(level) * 0.15))))


def _fmt(em: Any) -> str:
    c = em.cmd
    return (f"{em.time.strftime('%H:%M:%S.%f')[:-3]} {c.kind} {c.light_id}={c.value} "
            f"{c.fade_ms}ms{' P' if c.priority else ''} [{c.transition}]")


def _room_of(rig: Any, light: int) -> Any:
    return rig.cfg.rooms[rig.cfg.lights_by_id[light].room_id]


def _scene_request(rig: Any, room_id: str, t: datetime, window_s: float = 1.0) -> bool:
    for ts, _key, _name, rooms in rig.truth.scenes:
        if room_id in rooms and ts <= t <= ts + timedelta(seconds=window_s):
            return True
    return False


def _script_event_near(rig: Any, room_id: str, t: datetime, window_s: float) -> bool:
    """A scripted cause in this room shortly before t (entry, hand, scene)."""
    w = timedelta(seconds=window_s)
    for t0 in rig.truth.entries(room_id):
        if t0 <= t <= t0 + w:
            return True
    for rec in rig.truth.hands:
        if _room_of(rig, rec[1]).id == room_id and rec[0] <= t <= rec[0] + w:
            return True
    return _scene_request(rig, room_id, t, window_s)


def _cause_between(rig: Any, room_id: str, a: datetime, b: datetime) -> bool:
    """A scripted cause in the room (entry, hand, scene) in (a, b]: the two
    commands around it answer different situations, so they are not a pair."""
    for t0 in rig.truth.entries(room_id):
        if a < t0 <= b:
            return True
    for rec in rig.truth.hands:
        if _room_of(rig, rec[1]).id == room_id and a < rec[0] <= b:
            return True
    for ts, _key, _name, rooms in rig.truth.scenes:
        if room_id in rooms and a < ts <= b:
            return True
    return False


def _hist_level(rig: Any, em: Any) -> float:
    """Real level of the light when the command reached it (-1 if it never did)."""
    cache = getattr(rig, "_judge_idx", None)
    if cache is None or cache[0] != len(rig.act.delivered):
        idx = {(d.seq, d.light_id, d.submitted, d.kind): d.level_before for d in rig.act.delivered}
        cache = (len(rig.act.delivered), idx)
        rig._judge_idx = cache
    return cache[1].get((em.cmd.seq, em.cmd.light_id, em.time, em.cmd.kind), -1.0)


# ---------------------------------------------------------------------- S7
def check_s7(rig: Any) -> list[str]:
    return [f"S7 fade < 1000 ms: {_fmt(em)}" for em in rig.emitted if em.cmd.fade_ms < 1000]


# ---------------------------------------------------------------------- S1
def _s1_at(rig: Any, lights: list[int], t0: datetime) -> tuple[dict[int, datetime], list[int]]:
    got: dict[int, datetime] = {}
    for d in rig.act.delivered:
        if d.kind == "SET" and d.light_id in lights and d.value > 0 and t0 <= d.time <= t0 + timedelta(seconds=1):
            got.setdefault(d.light_id, d.time)
    return got, [lid for lid in lights if lid not in got]


def check_s1(rig: Any, points: list[tuple[str, datetime]] | None = None) -> list[str]:
    """Check every scripted walk-in from its on-edge (sections 4.1 and 4.6).

    The first positive SET must reach the actuator within 300 ms and every
    room light within 1 s. Day and night use the same timing.
    """
    out = []
    for room_id, t0 in (points if points is not None else rig.truth.s1_points):
        lights = [lt.id for lt in rig.cfg.rooms[room_id].lights]
        if not lights:
            continue
        got, missing = _s1_at(rig, lights, t0)
        if missing:
            out.append(f"S1 {room_id} entry {t0:%H:%M:%S}: no command within 1 s for {missing}")
        elif min(got.values()) > t0 + timedelta(milliseconds=300):
            delta = (min(got.values()) - t0).total_seconds()
            out.append(f"S1 {room_id} entry {t0:%H:%M:%S}: first command {delta:.3f} s after entry")
    return out


# ---------------------------------------------------------------------- S2
def check_s2(rig: Any, extra_present: Any = None) -> list[str]:
    """While a person is (scripted) in the room: no level 0 and no decrease larger
    than one drift step of the light's real level; a scene the person pressed is
    a human request. Judged on the real level the light had when the command
    reached it."""
    out = []
    for em in rig.emitted:
        c = em.cmd
        if c.kind != "SET":
            continue
        room = _room_of(rig, c.light_id)
        present = rig.truth.person_in(room.id, em.time) or (extra_present and extra_present(room.id, em.time))
        if not present:
            continue
        if _scene_request(rig, room.id, em.time):
            continue
        real = _hist_level(rig, em)
        if real < 0:
            real = rig.act.real_level(c.light_id, em.time)
        if real <= 0.5:
            continue
        if c.value == 0:
            out.append(f"S2 off under a person (real {real:.1f}): {_fmt(em)}")
        elif c.value < real - EPS:
            drop = real - c.value
            # One drift step for the actual gap (spec 14: not the 4-point cap).
            # The fade length is not judged here: a confirm retry legitimately
            # carries the time remaining (spec 7); S7 judges fades.
            if drop > drift_cap(real) + 0.5:
                out.append(f"S2 drop {real:.1f}->{c.value} > step {drift_cap(real)}: {_fmt(em)}")
    return out


# ---------------------------------------------------------------------- S3
def _hand_or_scene_near(rig: Any, room_id: str, t: datetime, window_s: float) -> bool:
    """A scripted hand or scene in this room shortly before t."""
    w = timedelta(seconds=window_s)
    for rec in rig.truth.hands:
        if _room_of(rig, rec[1]).id == room_id and rec[0] <= t <= rec[0] + w:
            return True
    return _scene_request(rig, room_id, t, window_s)


def _entry_near(rig: Any, room_id: str, t: datetime, window_s: float) -> bool:
    w = timedelta(seconds=window_s)
    return any(t0 <= t <= t0 + w for t0 in rig.truth.entries(room_id))


def check_s3(rig: Any) -> list[str]:
    """Automatic changes while a person is present: at most one drift step per
    30 s per light. Commands within 3 s of a scripted hand or scene in the room
    are not automatic and are skipped. A command within 3 s of a scripted
    entry is skipped only if it raises the light above its real level."""
    out = []
    last: dict[int, Any] = {}
    for em in rig.emitted:
        c = em.cmd
        if c.kind != "SET":
            continue
        room = _room_of(rig, c.light_id)
        if not rig.truth.person_in(room.id, em.time):
            last.pop(c.light_id, None)
            continue
        real = _hist_level(rig, em)
        if real < 0:
            real = rig.act.real_level(c.light_id, em.time)
        if _hand_or_scene_near(rig, room.id, em.time, 3.0):
            last.pop(c.light_id, None)
            continue
        if c.value > real + EPS and _entry_near(rig, room.id, em.time, 3.0):
            last.pop(c.light_id, None)
            continue
        delta = abs(c.value - real)
        if delta > drift_cap(real) + 0.5:
            out.append(f"S3 step {real:.1f}->{c.value} > {drift_cap(real)}: {_fmt(em)}")
        prev = last.get(c.light_id)
        if prev is not None and (em.time - prev.time) < timedelta(seconds=29.5) and prev.cmd.value != c.value \
                and not _cause_between(rig, room.id, prev.time, em.time):
            out.append(f"S3 two automatic changes within 30 s: {_fmt(prev)} then {_fmt(em)}")
        last[c.light_id] = em
    return out


# ---------------------------------------------------------------------- S4
def _night_window(rig: Any, profile: Any, t: datetime) -> bool:
    if profile.night_glide_from is None:
        return False
    lt = t.astimezone(rig.cfg.location.tz)
    d = lt.date()
    wake_today = resolve_time_expr("wake", d, rig.cfg.wake_workday, rig.cfg.wake_weekend, location=rig.cfg.location)
    ngf = lt.replace(hour=profile.night_glide_from.hour, minute=profile.night_glide_from.minute, second=0, microsecond=0)
    return lt >= ngf or lt < wake_today


def _hours_end(rig: Any, room: Any, t: datetime) -> datetime | None:
    if room.hours is None:
        return None
    lt = t.astimezone(rig.cfg.location.tz)
    d = lt.date()
    s = resolve_time_expr(room.hours[0], d, rig.cfg.wake_workday, rig.cfg.wake_weekend, location=rig.cfg.location)
    e = resolve_time_expr(room.hours[1], d, rig.cfg.wake_workday, rig.cfg.wake_weekend, location=rig.cfg.location)
    return e if s <= lt < e else None


def hold_end(rig: Any, rec: list[Any]) -> datetime | None:
    """Scripted end of a hand/scene hold (spec 6). None = held indefinitely in this run."""
    th, light, level, kind, before = rec
    room = _room_of(rig, light)
    profile = rig.cfg.profiles[room.profile]
    # a later hand/scene on the same light replaces this one
    later = [r[0] for r in rig.truth.hands if r[1] == light and r[0] > th]
    nxt = min(later) if later else None
    if room.source == "sensor":
        left = rig.truth.left_after(room.id, th)
        if left is None:
            end = None
        else:
            delay = profile.off_delay
            night_delay = getattr(profile, "off_delay_night", None)
            if night_delay is not None and _night_window(rig, profile, left):
                delay = night_delay
            end = left + delay
    else:
        hend = _hours_end(rig, room, th)
        wake = room.wake
        if hend is None:
            # outside hours: a hand-on from off is held until turned off by hand
            if kind == "hand" and level > 0 and (before is not None and before <= 0.5):
                end = None
            elif wake is not None:
                lt = th.astimezone(rig.cfg.location.tz)
                end = lt.replace(hour=wake.hold_until.hour, minute=wake.hold_until.minute, second=0, microsecond=0)
                if end <= th:
                    end = th
            else:
                end = th
        else:
            end = hend
            if kind == "hand" and level > 0:
                end = min(end, th + profile.hold)
    if nxt is not None and (end is None or nxt < end):
        end = nxt
    return end


def check_s4(rig: Any) -> list[str]:
    """After every scripted hand or scene, the brain sends that light nothing until
    the scripted end, except night glide (a small decrease inside the night
    window, never to 0) and the scene's own level at the scene moment. A colour
    command or a retry counts."""
    out = []
    for rec in rig.truth.hands:
        th, light, level, kind, before = rec
        room = _room_of(rig, light)
        profile = rig.cfg.profiles[room.profile]
        if light not in rig.act.lights:
            continue
        if profile.hand == "level" and level == 0:
            continue  # hand-off in a hand: level room is answered by re-on (spec 6)
        end = hold_end(rig, rec)
        for em in rig.emitted:
            c = em.cmd
            if c.light_id != light or em.time <= th:
                continue
            if end is not None and em.time >= end:
                break
            if kind == "scene" and em.time <= th + timedelta(seconds=1) and (c.kind == "CCT" or c.value == level):
                continue
            if c.kind == "SET" and _night_window(rig, profile, em.time) and 0 < c.value:
                real = _hist_level(rig, em)
                if real < 0:
                    real = rig.act.real_level(light, em.time)
                if c.value < real + 0.5 and real - c.value <= drift_cap(real) + 0.5:
                    continue
            out.append(f"S4 command to held light {light} ({kind} {level} at {th:%H:%M:%S}, "
                       f"held until {end:%H:%M:%S} " if end else
                       f"S4 command to held light {light} ({kind} {level} at {th:%H:%M:%S}, held for the run) ")
            out[-1] += _fmt(em)
    return out


# ---------------------------------------------------------------------- all
def check_all(rig: Any, which: str = "1234 7") -> list[str]:
    v: list[str] = []
    if "1" in which:
        v += check_s1(rig)
    if "2" in which:
        v += check_s2(rig)
    if "3" in which:
        v += check_s3(rig)
    if "4" in which:
        v += check_s4(rig)
    if "7" in which:
        v += check_s7(rig)
    return v


# ---------------------------------------------------------------------- S6
def command_key(c: Any) -> tuple:
    return (c.kind, c.light_id, c.value, c.fade_ms, bool(c.priority))


def compare_restart_run(base: Any, rr: Any, max_delay_s: float = 120.0) -> list[str]:
    """S6: the restart run's commands equal the baseline's, in order across lights,
    each at the same time or later (a delay), same value, fade and priority.
    Startup can send a vacancy fade after finding a lit but empty sensor room.
    This can replace the matching fade that would follow the normal off delay (spec 4.3)."""
    out = []
    b = [(em.time, command_key(em.cmd), em.cmd.transition) for em in base.emitted]
    r = [(em.time, command_key(em.cmd), em) for em in rr.emitted]

    def same(bt, bk, baseline_transition, t, key, em) -> bool:
        """`key` at `t` is baseline `bk` at `bt`, at most delayed. A delayed step
        of a clock-driven fade (stepped fade, wake) keeps its planned END time,
        so its fade is shorter by the delay (spec 5, 7): fade end within 2 s."""
        if t < bt - timedelta(milliseconds=1):
            if (bk != key or key[0] != "SET" or key[2] != 0
                    or baseline_transition != "vacancy" or em.cmd.transition != "vacancy"):
                return False
            room = _room_of(rr, key[1])
            return (
                room.source == "sensor"
                and not rr.truth.person_in(room.id, t)
                and not _cause_between(rr, room.id, t, bt)
                and _hist_level(rr, em) > 0
                and any(back <= t <= back + timedelta(seconds=30) for _, back in rr.restart_log)
            )
        if (t - bt).total_seconds() > max_delay_s:
            return False
        if bk == key:
            return True
        if bk[0] != key[0] or bk[1] != key[1] or bk[2] != key[2] or bk[4] != key[4]:
            return False
        end_b = bt + timedelta(milliseconds=bk[3])
        end_r = t + timedelta(milliseconds=key[3])
        return abs((end_r - end_b).total_seconds()) <= 2.0

    LOOKAHEAD = 12
    i = 0
    for t, key, em in r:
        hit = None
        for j in range(i, min(len(b), i + LOOKAHEAD)):
            if same(*b[j], t, key, em):
                hit = j
                break
        if hit is not None:
            for j in range(i, hit):  # baseline commands skipped over: never sent
                out.append(f"S6 baseline command never sent after restart: {b[j][0]:%H:%M:%S} {b[j][1]}")
            i = hit + 1
            continue
        room = _room_of(rr, key[1])
        if key[0] == "SET" and key[2] == 0 and room.source == "sensor" and not rr.truth.person_in(room.id, t):
            if any(rs <= t for rs in rr.truth.restarts):
                continue  # S6 exception: vacant sensor room found lit
        out.append(f"S6 extra/different command after restart: {_fmt(em)}"
                   + (f" (baseline next: {b[i][0]:%H:%M:%S} {b[i][1]})" if i < len(b) else ""))
        if len(out) > 15:
            break
    if i < len(b) and len(out) <= 15:
        out.append(f"S6 baseline commands never sent after restart, first: {b[i][0]:%H:%M:%S} {b[i][1]}"
                   f" ({len(b) - i} missing)")
    return out
