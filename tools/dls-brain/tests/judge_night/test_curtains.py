"""J22–J29. Script the inputs at the brain and actuator queue boundary."""

from copy import deepcopy
from datetime import UTC, timedelta

from astral.sun import sun
import pytest

import judge_night_harness as H
from dls import brain as api
from dls.config import ConfigError, load_config_dict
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
        config = load_config_dict(doc, location=H.LOCATION)
        # The round-3 loader rejects the amended wire field. Keep exercising its module.
        if (f"Refused curtain {CURTAIN}: Unknown key(s) in curtain {CURTAIN}: ['id']"
                in config.alerts):
            old_doc = deepcopy(doc)
            del old_doc["curtains"][CURTAIN]["id"]
            config = load_config_dict(old_doc, location=H.LOCATION)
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
    low_west = H.clock(15, 30)  # Sun about 230° azimuth and 9.5° elevation.
    for at, dni, expected in [
        (low_west, 800, GLARE),
        (low_west, 100, OPEN),
        (H.clock(8, 30), 800, OPEN),  # Sun behind the west-facing window.
        (H.clock(16, 18), 800, OPEN),  # Sun in front but about 2° up.
    ]:
        rig = CurtainRig(config)
        assert rig.boot(at, _report(0), _weather(at, dni)) == [expected], (at, dni, expected)

    rig = CurtainRig(config)
    assert rig.boot(low_west, _report(0), _weather(low_west, 800)) == [GLARE]
    between = low_west + timedelta(minutes=1)
    assert rig.tick(between, _weather(between, 400)) == [], "index about 0.305 must stay tripped"
    below = low_west + timedelta(minutes=2)
    assert rig.tick(below, _weather(below, 350)) == [OPEN], "index about 0.269 must release"


def test_j24_curtain_dni_stale():
    doc = _house()
    doc["shadow"] = True
    rig = CurtainRig(_config(doc))
    at = H.clock(15, 30)
    assert rig.boot(at, _report(0), _weather(at, 100, age=timedelta(hours=6, seconds=1))) == []
    readings = [fields for fields in rig.curtain_logs() if "glare_index" in fields and "dni" in fields]
    assert readings, "no published curtain glare index and DNI"
    assert float(readings[-1]["dni"]) == 1000
    assert float(readings[-1]["glare_index"]) == pytest.approx(0.76, abs=0.005)


def test_j25_curtain_hand_hold_feedback():
    # (a, g) Following the 26 report, the proxy echoes its pre-command level of 100.
    rig = CurtainRig(_config(_house()))
    at = H.clock(15, 30)
    assert rig.boot(at, _report(100), _weather(at, 800)) == [GLARE]
    assert rig.tick(at + timedelta(seconds=4), _report(26)) == []
    assert rig.tick(at + timedelta(seconds=10), _report(100)) == []
    release = at + timedelta(minutes=1)
    assert rig.tick(release, _weather(release, 100)) == [OPEN], "travel feedback or the old endpoint started a hold"


@pytest.mark.parametrize("second_move", [False, True], ids=["one-move", "two-moves"])
def test_j25_curtain_hand_hold_ends_at_boundary(second_move):
    rig = CurtainRig(_config(_house()))
    if second_move:
        at = H.clock(13, 58)
        assert rig.boot(at, _report(0), _weather(at, 1000)) == [GLARE]
    else:
        midday = H.clock(12)
        assert rig.boot(midday, _report(100), _weather(midday, 100)) == [OPEN]
    at = H.clock(14)
    assert rig.tick(at, _report(100 if second_move else 0), _weather(at, 100)) == [], (
        "an independent move must start a hold"
    )
    at = H.clock(15, 30)
    assert rig.tick(at, _weather(at, 800)) == [], "glare overrode the hand hold"
    if second_move:
        assert rig.tick(H.clock(16), _report(0)) == []
    assert rig.tick(H.clock(17, 29, 59)) == []
    assert rig.tick(H.clock(17, 30)) == [CLOSE], "the original boundary must send CLOSE"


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
    at = H.clock(13, 58)
    assert rig.boot(at, _report(100), _weather(at, 1000)) == [GLARE]
    assert rig.tick(H.clock(14), _report(60)) == []
    release = H.clock(15, 30)
    assert rig.tick(release, _weather(release, 100)) == [OPEN], "interior feedback started a hold"


@pytest.mark.parametrize("seconds,level", [(40, 100), (90, 10)], ids=["old-endpoint", "late-travel"])
def test_j25_curtain_hand_hold_full_travel_feedback(seconds, level):
    # (h) CLOSE is a full travel. At 40 s the proxy echoes 100. At 90 s it reports 10.
    # Test each report in its own travel so a hold at 40 s cannot mask the 90 s result.
    rig = CurtainRig(_config(_house()))
    at = H.clock(6)
    assert rig.boot(at, _report(100), _weather(at, 100), send=False) == [CLOSE]
    receipt_at = at + timedelta(seconds=25)
    assert rig.send(receipt_at) == [CLOSE]
    assert rig.tick(receipt_at + timedelta(seconds=5), _report(80)) == []
    assert rig.tick(receipt_at + timedelta(seconds=seconds), _report(level)) == []
    assert not any(row.get("event") == "hand_move" for row in rig.curtain_logs()), (
        f"full-travel report of {level} after {seconds} s started a hold"
    )
    opens = H.clock(8)
    assert rig.tick(opens, _weather(opens, 100)) == [OPEN]


def test_j25_curtain_hand_hold_report_equals_current_target():
    # (i) OPEN is the current target while its receipt is outstanding. The last sent level is still 25.
    rig = CurtainRig(_config(_house()))
    at = H.clock(15, 28)
    assert rig.boot(at, _report(25), _weather(at, 800)) == [GLARE]
    at = H.clock(15, 30)
    assert rig.tick(at, _weather(at, 100), send=False) == [OPEN]
    at += timedelta(seconds=1)
    assert rig.tick(at, _report(100), send=False) == [OPEN]
    assert rig.send(at) == [OPEN]
    at += timedelta(seconds=1)
    assert rig.tick(at, _weather(at, 800)) == [GLARE], "report equal to the target started a hold"


@pytest.mark.parametrize("held", [False, True], ids=["saved-target", "saved-hand-hold"])
@pytest.mark.parametrize("closed", [False, True], ids=["before-boundary", "after-boundary"])
def test_j26_curtain_restart(tmp_path, held, closed):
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
    assert restarted.boot(at, _report(0 if held else 100), _weather(at, dni)) == ([CLOSE] if closed else [])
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
    assert before_weather == [], "the saved hold expired while down, but startup must wait for weather"
    assert after_weather == [CLOSE], "the expired hold must re-send CLOSE even though CLOSE was saved"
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
        load_config_dict(_house(open_level=80), location=H.LOCATION)


def test_j28_curtain_weather_at_start_six_hour_outage():
    rig = CurtainRig(_config(_house()))
    at = H.clock(9, 30)
    at_timeout = H.clock(15, 30)
    assert rig.boot(at, _report(100)) == [], "missing weather allowed a startup command"
    assert rig.tick(at_timeout - timedelta(seconds=1)) == [], "clear-sky fallback started before 6 h"
    assert rig.tick(at_timeout) == [GLARE], "clear-sky fallback did not start at 6 h"
    assert rig.tick(at_timeout + timedelta(seconds=1)) == []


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
