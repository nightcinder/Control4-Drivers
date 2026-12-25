"""J22â€“J29. Script the inputs at the brain and actuator queue boundary."""

from copy import deepcopy
import csv
from datetime import UTC, timedelta

from astral.sun import sun
import pytest

import judge_night_harness as H
from dls import brain as api
from dls.config import ConfigError
from dls2rt.introspect import BrainLog
from judge_rt.rt_support import logfmt


CURTAIN = "Den West"
CURTAIN_ID = 101
OPEN = ("OPEN", None)
CLOSE = ("CLOSE", None)
GLARE = ("SET_POSITION", 25)


def _house(**settings):
    doc = H.house(sensors={})
    doc["rooms"] = {}
    doc["curtains"] = {CURTAIN: {
        "id": CURTAIN_ID, "facing_deg": 270, "open_at": "08:00", "close_at": "17:30",
        "glare_threshold": 0.35, "glare_position": 25, **settings,
    }}
    return doc


def _config(doc):
    try:
        config = H.load_fixture(doc, location=H.LOCATION)
        # The round-3 loader rejects the amended wire field. Keep exercising its module.
        if (f"Refused curtain {CURTAIN}: Unknown key(s) in curtain {CURTAIN}: ['id']"
                in config.alerts):
            old_doc = deepcopy(doc)
            del old_doc["curtains"][CURTAIN]["id"]
            config = H.load_fixture(old_doc, location=H.LOCATION)
        assert CURTAIN in config.curtains, config.alerts
        return config
    except ConfigError as exc:
        raise AssertionError(f"valid v4.3 curtain configuration was refused: {exc}") from None


def _event(name, *args):
    factory = getattr(api, name, None)
    assert factory is not None, f"the brain exposes no {name} input for curtain automation"
    return factory(*args)


def _switch(enabled):
    return _event("CurtainAutomationEvent", enabled)


def _report(level):
    return _event("CurtainReportEvent", CURTAIN, level)


def _weather(at, dni, *, age=timedelta()):
    return api.OutdoorEstimateEvent(at.astimezone(UTC) - age, 220, 100, 120, dni)


def _signature(command):
    assert command.curtain == CURTAIN
    return command.kind, command.value if command.kind == "SET_POSITION" else None


class CurtainRig:
    def __init__(self, config, path=None, *, restarted_at=None):
        self.config = config
        self.path = path
        self.brain = (api.Brain.from_state_file(config, path, restarted_at=restarted_at.astimezone(UTC))
                      if restarted_at is not None and path is not None and path.exists()
                      else api.Brain(config, state_path=path))
        self.pending = []
        self.logs = []
        self.logger = BrainLog(config, lambda stream, at, line: self.logs.append((stream, logfmt(line))))

    def _step(self, at, events):
        now = at.astimezone(UTC)
        commands = self.brain.step(now, list(events))
        self.logger.step(self.brain, now)
        return commands

    def tick(self, at, *events, send=True):
        self.pending.extend(self._step(at, events))
        if send:
            return self.send(at)
        return [_signature(cmd) for cmd in self.pending]

    def queue(self, at, *events):
        """Collect this tick's commands without returning receipts or retaining them in the fake."""
        return self._step(at, events)

    def boot(self, at, *events, home=True, enable=True, send=True):
        switches = (api.AutomationEvent(True), _switch(True)) if enable else (api.AutomationEvent(True),)
        return self.tick(at, *switches, api.PhoneEvent("phone", home), api.SnapEvent([]), *events, send=send)

    def send(self, at):
        commands, self.pending = self.pending, []
        if commands:
            receipts = [_event("CurtainSentEvent", cmd.seq) for cmd in commands]
            assert not self._step(at, receipts), "a send receipt queued a duplicate curtain command"
        return [_signature(cmd) for cmd in commands]

    def restart(self, at):
        return CurtainRig(self.config, self.path, restarted_at=at)

    def curtain_logs(self):
        return [fields for stream, fields in self.logs if stream == "curtain" and fields.get("curtain") == CURTAIN]


@pytest.mark.parametrize("home", [True, False], ids=["home", "away"])
def test_j22_curtain_schedule(home):
    config = _config(_house(open_at="sunrise+15", close_at="sunset+30"))
    rig = CurtainRig(config)
    midnight = H.clock(0)
    solar = sun(H.LOCATION.observer, date=midnight.date(), tzinfo=H.HOME_TZ)
    opens = solar["sunrise"] + timedelta(minutes=15)
    closes = solar["sunset"] + timedelta(minutes=30)
    second = timedelta(seconds=1)

    before_day = midnight - timedelta(minutes=10)
    assert rig.boot(before_day, _report(100), _weather(before_day, 100), home=home, enable=False) == [], (
        "Curtain Automation defaults Off"
    )
    assert rig.tick(midnight, _switch(True)) == [CLOSE]  # The five-minute Away debounce has elapsed.
    assert rig.tick(opens - second, _weather(opens - second, 100)) == []
    assert rig.tick(opens, _weather(opens, 100)) == [OPEN]
    assert rig.tick(H.clock(12), _weather(H.clock(12), 100)) == []
    assert rig.tick(closes - second, _weather(closes - second, 100)) == []
    assert rig.tick(closes) == [CLOSE]
    assert rig.tick(H.clock(23, 59)) == []

    next_day = midnight + timedelta(days=1)
    next_solar = sun(H.LOCATION.observer, date=next_day.date(), tzinfo=H.HOME_TZ)
    next_open = next_solar["sunrise"] + timedelta(minutes=15)
    next_close = next_solar["sunset"] + timedelta(minutes=30)
    assert rig.tick(next_day, api.AutomationEvent(False)) == []
    assert rig.tick(next_open, _weather(next_open, 100)) == [], "main Automation Off sent OPEN"
    assert rig.tick(next_open + second, api.AutomationEvent(True), api.SnapEvent([])) == [OPEN]
    assert rig.tick(next_close, _switch(False)) == [], "Curtain Automation Off sent CLOSE"
    assert rig.tick(next_close + second, _switch(True)) == [CLOSE]


def test_j23_curtain_glare_dni():
    config = _config(_house())
    low_west = H.clock(15, 30)  # Sun about 230Â° azimuth and 9.5Â° elevation.
    for at, dni, expected in [
        (low_west, 800, GLARE),
        (low_west, 100, OPEN),
        (H.clock(8, 30), 800, OPEN),  # Sun behind the west-facing window.
        (H.clock(16, 18), 800, OPEN),  # Sun in front but about 2Â° up.
    ]:
        rig = CurtainRig(config)
        assert rig.boot(at, _report(0), _weather(at, dni)) == [expected], (at, dni, expected)

    rig = CurtainRig(config)
    assert rig.boot(low_west, _report(0), _weather(low_west, 800)) == [GLARE]
    between = low_west + timedelta(minutes=1)
    assert rig.tick(between, _weather(between, 400)) == [], "index about 0.305 must stay tripped"
    below = low_west + timedelta(minutes=2)
    assert rig.tick(below, _weather(below, 350)) == [OPEN], "index about 0.269 must release"


def switchbot_trace(scenario):
    path = H.HERE / "fixtures" / "switchbot-actuator-trace.csv.fixture"
    with path.open(encoding="utf-8", newline="") as stream:
        return [
            (timedelta(milliseconds=int(row["elapsed_ms"])),
             None if row["level"] == "-" else int(row["level"]))
            for row in csv.DictReader(stream) if row["scenario"] == scenario
        ]


@pytest.mark.parametrize("scenario,end", [("set_position", 26), ("failed_set_position", 100)])
def test_j25_curtain_hand_hold_partial_feedback(scenario, end):
    rig = CurtainRig(_config(_house()))
    at = H.clock(15, 30)
    assert rig.boot(at, _report(100), _weather(at, 800)) == [GLARE]
    trace = switchbot_trace(scenario)
    assert [level for _, level in trace] == [25, end]
    baseline_alerts = set(rig.brain.alerts)
    for elapsed, level in trace:
        assert rig.tick(at + elapsed, _report(level)) == []
    later = at + timedelta(minutes=5)
    assert rig.tick(later) == [], "feedback caused a retry of an already receipted command"
    assert set(rig.brain.alerts) == baseline_alerts
    assert rig.tick(later, _weather(later, 100)) == [OPEN], "feedback started a hand hold"


@pytest.mark.parametrize("source", ["hand_pull", "navigator_down", "second_move"])
def test_j25_curtain_hand_hold_ends_at_boundary(source):
    rig = CurtainRig(_config(_house()))
    start = H.clock(12)
    assert rig.boot(start, _report(100), _weather(start, 100)) == [OPEN]
    if source == "navigator_down":
        assert switchbot_trace(source)[0] == (timedelta(), 0)
    else:
        assert switchbot_trace("hand_pull")[-1][1] == 0
    at = H.clock(14)
    assert rig.tick(at, _report(0)) == []
    at = H.clock(15, 30)
    assert rig.tick(at, _weather(at, 800)) == [], "glare overrode the hand hold"
    if source == "second_move":
        assert rig.tick(H.clock(16), _report(100)) == []
        assert rig.tick(H.clock(16, 1), _report(0)) == []
    boundary = H.clock(17, 30)
    assert rig.tick(boundary - timedelta(seconds=1)) == []
    assert rig.tick(boundary) == [CLOSE], "the hold did not end at the scheduled close"


def test_j25_curtain_hand_hold_no_rate_limits():
    rig = CurtainRig(_config(_house(glare_position=95)))
    at = H.clock(15, 10)
    low_glare = ("SET_POSITION", 95)
    assert rig.boot(at, _report(0), _weather(at, 100)) == [OPEN]
    first = at + timedelta(minutes=1)
    second = first + timedelta(minutes=1)
    assert rig.tick(first, _weather(first, 800)) == [low_glare]
    assert rig.tick(second, _weather(second, 100)) == [OPEN]
    for offset in range(1, 202):  # More than 200 commands on the same day.
        at = second + timedelta(seconds=offset)
        dni, expected = (800, low_glare) if offset % 2 else (100, OPEN)
        assert rig.tick(at, _weather(at, dni)) == [expected], f"target change #{offset + 3} was dropped"


def test_j25_curtain_hand_hold_interior_feedback():
    # (f) A late report of 60 at a target of 25 is feedback.
    rig = CurtainRig(_config(_house()))
    at = H.clock(13, 50)
    assert rig.boot(at, _report(100), _weather(at, 1000)) == [GLARE]
    assert rig.tick(H.clock(14), _report(60)) == []
    release = H.clock(15, 30)
    assert rig.tick(release, _weather(release, 100)) == [OPEN], "interior feedback started a hold"


def test_j25_curtain_hand_hold_slow_close():
    rig = CurtainRig(_config(_house()))
    at = H.clock(6)
    assert rig.boot(at, _report(100), _weather(at, 100), send=False) == [CLOSE]
    receipt = at + timedelta(seconds=25)
    assert rig.send(receipt) == [CLOSE]
    trace = switchbot_trace("slow_close")
    assert [level for _, level in trace] == [0]
    for elapsed, level in trace:
        assert rig.tick(receipt + elapsed, _report(level)) == []
    # SwitchBot 2.1.7+ drops duplicate STOPPED polls; still feed a repeated 0 at 188.8 s to cover brain handling.
    assert rig.tick(receipt + timedelta(milliseconds=188800), _report(0)) == []
    assert rig.tick(H.clock(8)) == [OPEN], "the real slow-close sequence started a hold"


@pytest.mark.parametrize("seconds,held", [(239, False), (241, True)])
def test_j25_curtain_hand_hold_guard_after_receipt(seconds, held):
    rig = CurtainRig(_config(_house()))
    at = H.clock(15, 20)
    assert rig.boot(at, _report(0), _weather(at, 100), send=False) == [OPEN]
    receipt = at + timedelta(seconds=25)
    assert rig.send(receipt) == [OPEN]
    rig.tick(receipt, _report(100))  # The real driver publishes the target at once.
    assert rig.tick(receipt + timedelta(seconds=seconds), _report(0)) == []
    moves = [row for row in rig.curtain_logs() if row.get("event") == "hand_move"]
    assert bool(moves) is held, f"incorrect hold classification {seconds} s after the receipt"
    glare = H.clock(15, 30)
    assert rig.tick(glare, _weather(glare, 800)) == ([] if held else [GLARE])
    assert rig.tick(H.clock(17, 30)) == [CLOSE]  # Any hold ends at this boundary.


def test_j25_curtain_hand_hold_report_equals_current_target():
    rig = CurtainRig(_config(_house()))
    start = H.clock(14)
    assert rig.boot(start, _report(37), _weather(start, 100)) == [OPEN]
    assert rig.tick(H.clock(14, 5), _report(100)) == []
    at = H.clock(15, 30)
    assert rig.tick(at, _weather(at, 800)) == [GLARE], "a report at target started a hold"


@pytest.mark.parametrize("level", [1, 99])
def test_j25_curtain_hand_hold_requires_exact_endpoint(level):
    rig = CurtainRig(_config(_house()))
    at = H.clock(14)
    assert rig.boot(at, _report(100), _weather(at, 100)) == [OPEN]
    assert rig.tick(H.clock(14, 5), _report(level)) == []
    at = H.clock(15, 30)
    assert rig.tick(at, _weather(at, 800)) == [GLARE], "a near-end report started a hand hold"


@pytest.mark.parametrize("unknown", [False, True], ids=["repeat-is-feedback", "unknown-resets-baseline"])
def test_j25_curtain_hand_hold_repeated_endpoint(unknown):
    rig = CurtainRig(_config(_house()))
    at = H.clock(15, 20)
    assert rig.boot(at, _report(37), _weather(at, 100)) == [OPEN]
    assert rig.tick(at, _report(100)) == []
    assert rig.tick(at + timedelta(seconds=30), _report(0)) == []
    if unknown:
        assert switchbot_trace("unknown")[-1][1] is None
        assert rig.tick(at + timedelta(minutes=5), _report(None)) == []
        assert not any(row.get("event") == "hand_move" for row in rig.curtain_logs())
    assert rig.tick(at + timedelta(minutes=6), _report(0)) == []
    at = H.clock(15, 30)
    assert rig.tick(at, _weather(at, 800)) == ([] if unknown else [GLARE])


@pytest.mark.parametrize("with_weather", [False, True], ids=["no-weather", "with-weather"])
@pytest.mark.parametrize("held", [False, True], ids=["saved-target", "saved-hand-hold"])
@pytest.mark.parametrize("closed", [False, True], ids=["before-boundary", "after-boundary"])
def test_j26_curtain_restart(tmp_path, held, closed, with_weather):
    rig = CurtainRig(_config(_house()), tmp_path / "curtains.json")
    at = H.clock(12)
    assert rig.boot(at, _report(100), _weather(at, 100)) == [OPEN]
    at = H.clock(14)
    if held:
        assert rig.tick(at, _report(0), _weather(at, 100)) == []
    assert rig.path.exists(), "sending a curtain command did not save state"

    at = H.clock(18) if closed else H.clock(15, 30)
    dni = 800 if held else 100  # A live hold must suppress the otherwise different glare target.
    restarted = rig.restart(at)
    weather = (_weather(at, dni),) if with_weather else ()
    assert restarted.boot(at, _report(0 if held else 100), *weather) == ([CLOSE] if closed else [])
    assert restarted.tick(at + timedelta(seconds=1)) == [], "restart replayed a missed command"


def test_j26_curtain_restart_resends_equal_target_after_ended_hold(tmp_path):
    rig = CurtainRig(_config(_house()), tmp_path / "ended-hold.json")
    closed = H.clock(6)
    assert rig.boot(closed, _report(0), _weather(closed, 100)) == [CLOSE]
    assert rig.tick(H.clock(7), _report(100)) == [], "the manual OPEN should hold until 08:00"
    assert any(row.get("event") == "hand_move" for row in rig.curtain_logs())

    # DLS was down across both boundaries. The real curtain is open and the saved command is CLOSE.
    at = H.clock(18)
    restarted = rig.restart(at)
    before_weather = restarted.boot(at, _report(100))
    at += timedelta(seconds=20)
    after_weather = restarted.tick(at, _weather(at, 100))
    assert before_weather == [CLOSE], "the saved hold expired while down, so CLOSE is due at startup"
    assert after_weather == [], "the expired hold must re-send CLOSE even though CLOSE was saved"
    assert restarted.tick(at + timedelta(seconds=1)) == []


def test_j26_curtain_restart_no_file_uses_report_baseline(tmp_path):
    at = H.clock(14)
    rig = CurtainRig(_config(_house()), tmp_path / "missing.json", restarted_at=at)
    assert rig.boot(at, _report(0), _weather(at, 100)) == [OPEN]
    at = H.clock(15, 30)
    assert rig.tick(at, _report(0), _weather(at, 800)) == [GLARE], "an unchanged baseline started a hand hold"


def test_j26_curtain_restart_shadow_would_send(tmp_path):
    doc = _house()
    doc["shadow"] = True
    path = tmp_path / "shadow.json"
    at = H.clock(15, 30)
    rig = CurtainRig(_config(doc), path, restarted_at=at)
    assert rig.boot(at, _report(0), _weather(at, 800)) == [], "shadow queued a physical curtain command"
    assert any(fields.get("would") == "1" and fields.get("kind") == "SET_POSITION"
               and fields.get("value") == "25" for fields in rig.curtain_logs()), "shadow did not log the 25% command"
    assert not path.exists(), "shadow created a curtain state file"


def test_j27_curtain_commands_persist_only_after_send(tmp_path):
    rig = CurtainRig(_config(_house()), tmp_path / "curtains.json")
    at = H.clock(12)
    assert rig.boot(at, _report(0), _weather(at, 100)) == [OPEN]
    at = H.clock(15, 30)
    assert rig.tick(at, _weather(at, 800), send=False) == [GLARE]
    rig.brain.save()
    before_send = at + timedelta(seconds=1)
    assert rig.restart(before_send).boot(before_send, _report(100), _weather(before_send, 800), send=False) == [GLARE]

    sent_at = at + timedelta(seconds=2)
    assert rig.send(sent_at) == [GLARE]
    after_send = at + timedelta(seconds=3)
    restarted = rig.restart(after_send)
    assert restarted.boot(after_send, _report(25), _weather(after_send, 800)) == []
    assert restarted.tick(H.clock(17, 30)) == [CLOSE]


def test_j27_curtain_commands_reject_open_level():
    with pytest.raises(ConfigError, match="open_level"):
        H.load_fixture(_house(open_level=80), location=H.LOCATION)


def test_j33_curtain_no_weather_runs_solar_schedule():
    day = H.clock(5)
    solar = sun(H.LOCATION.observer, date=day.date(), tzinfo=H.HOME_TZ)
    opens = solar["sunrise"] + timedelta(minutes=5)
    closes = solar["sunset"] + timedelta(minutes=10)
    rig = CurtainRig(_config(_house(open_at="sunrise+5", close_at="sunset+10")))
    assert rig.boot(day, _report(0)) == [CLOSE], "cold start did not apply the closed target"
    second = timedelta(seconds=1)
    assert rig.tick(opens - second) == []
    assert rig.tick(opens) == [OPEN], "sunrise OPEN waited for the weather"
    assert rig.tick(H.clock(15, 30)) == [], "missing data tripped clear-sky glare"
    assert rig.tick(closes - second) == []
    assert rig.tick(closes) == [CLOSE], "sunset CLOSE waited for the weather"


def test_j33_curtain_no_weather_only_glare_waits():
    rig = CurtainRig(_config(_house()))
    at = H.clock(14)
    assert rig.boot(at, _report(100)) == [OPEN], "startup OPEN waited for the weather"
    first_reading = at + timedelta(minutes=20)
    assert rig.tick(first_reading - timedelta(seconds=1)) == []
    assert rig.tick(first_reading, _weather(first_reading, 800)) == [GLARE]


def test_j33_curtain_no_weather_stale_reading_freezes_glare():
    # Weather loses freshness at 17:00, after the low-sun check would release glare.
    rig = CurtainRig(_config(_house(close_at="18:00")))
    at = H.clock(14)
    assert rig.boot(at, _report(100), _weather(at, 800, age=timedelta(hours=3))) == [GLARE]
    assert rig.tick(H.clock(17, 0, 1), _report(25)) == [], "stale weather released the glare hold"
    assert rig.tick(H.clock(17, 59, 59)) == []
    assert rig.tick(H.clock(18)) == [CLOSE]


def test_j33_curtain_no_weather_restart_retains_saved_glare(tmp_path):
    rig = CurtainRig(_config(_house()), tmp_path / "glare.json")
    at = H.clock(15, 30) - timedelta(days=1)
    assert rig.boot(at, _report(100), _weather(at, 800)) == [GLARE]
    at = H.clock(14)
    rig = rig.restart(at)
    assert rig.boot(at, _report(25)) == []
    assert rig.tick(at + timedelta(seconds=1)) == []
    assert rig.tick(at + timedelta(minutes=20), _weather(at + timedelta(minutes=20), 100)) == [OPEN]


def test_j34_curtain_no_alerts_expired_command():
    rig = CurtainRig(_config(_house()))
    at = H.clock(14)
    before = set(rig.brain.alerts)
    assert rig.boot(at, _report(0), _weather(at, 100), send=False) == [OPEN]
    rig.pending.clear()  # The fake wire drops the receipt.
    retry = rig.queue(at + timedelta(seconds=121))
    assert [_signature(cmd) for cmd in retry] == [OPEN]
    assert set(rig.brain.alerts) == before
    assert any(row.get("event") == "expired" for row in rig.curtain_logs())


def test_j34_curtain_no_alerts_after_stalled_move():
    rig = CurtainRig(_config(_house()))
    at = H.clock(15, 30)
    assert rig.boot(at, _report(100), _weather(at, 800)) == [GLARE]
    before = set(rig.brain.alerts)
    for elapsed, level in switchbot_trace("failed_set_position"):
        assert rig.tick(at + elapsed, _report(level)) == []
    assert rig.tick(at + timedelta(minutes=5)) == []
    assert set(rig.brain.alerts) == before
    assert any(row.get("level") == "100" and row.get("target") == "25" for row in rig.curtain_logs()), (
        "the curtain log did not show the named curtain away from its target"
    )


def test_j29_curtain_gate_and_receipts_resend_on_enable():
    rig = CurtainRig(_config(_house()))
    at = H.clock(14)
    assert rig.boot(at, _report(100), _weather(at, 100)) == [OPEN]
    assert rig.tick(at + timedelta(minutes=1), _switch(False)) == []
    assert rig.tick(at + timedelta(minutes=2), _report(0)) == []
    assert rig.tick(at + timedelta(minutes=3), _switch(True)) == [OPEN], "enabling reused the old OPEN"


def test_j29_curtain_gate_and_receipts_expire_unanswered_command():
    rig = CurtainRig(_config(_house()))
    at = H.clock(14)
    assert rig.boot(at, _report(0), _weather(at, 100), send=False) == [OPEN]
    original = rig.pending.pop()
    deadline = at + timedelta(minutes=2)
    assert rig.queue(deadline - timedelta(seconds=1)) == [], "pending command retried before 2 min"
    # Implementations may issue the retry on the expiry tick or on the next tick.
    retry = rig.queue(deadline) + rig.queue(deadline + timedelta(seconds=1))
    assert [_signature(cmd) for cmd in retry] == [OPEN], "unanswered command suppressed the retry"
    assert retry[0].seq != original.seq


def test_j29_curtain_gate_and_receipts_disable_clears_pending(tmp_path):
    rig = CurtainRig(_config(_house()), tmp_path / "pending.json")
    at = H.clock(14)
    assert rig.boot(at, _report(0), _weather(at, 100), send=False) == [OPEN]
    original = rig.pending.pop()
    at += timedelta(seconds=1)
    assert rig.queue(at, _switch(False)) == []
    assert rig.queue(at + timedelta(seconds=1), _event("CurtainSentEvent", original.seq)) == []
    restarted_at = at + timedelta(seconds=2)
    assert rig.restart(restarted_at).boot(restarted_at, _report(0), _weather(restarted_at, 100)) == [OPEN], (
        "a late receipt after switch-off was recorded as sent"
    )
    retry = rig.queue(at + timedelta(seconds=2), _switch(True))
    assert [_signature(cmd) for cmd in retry] == [OPEN], "Curtain Automation Off left the command pending"
    assert retry[0].seq != original.seq

