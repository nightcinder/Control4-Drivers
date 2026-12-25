"""Protocol 1 actuator sessions. The monitor is also used by the read-only probe."""

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
import logging

from dls.brain import (
    AckEvent, AutomationEvent, CurtainAutomationEvent, CurtainRefusedEvent, CurtainReportEvent, CurtainSentEvent,
    LightReportEvent, LinkDownEvent, RangeEvent, SceneEvent, SnapEvent, VacationPatternEvent,
)
from dls.state import LightReport

LOG = logging.getLogger(__name__)
MAX_LINE = 200
UNREACHABLE = "DLS2 actuator unreachable"
AUTH_REFUSED = "actuator refused AUTH"
WATCH_REFUSED = "actuator refused WATCH"
SHADOW_COMMAND = "DLS2 shadow blocked an actuator command"
CURTAIN_KINDS = ("OPEN", "CLOSE", "SET_POSITION")
# Logged once per session, never alerted (OR23). The curtain names are appended.
CURTAIN_UNWIRED = "DLS2 curtain commands not sent this session: the actuator has no curtain support (no C line)"
CURTAIN_WATCH_REFUSED = "DLS2 curtain commands not sent this session: the actuator refused CWATCH"
UNSTABLE_LEVELS = "DLS2 actuator levels did not stabilize after reboot"


@dataclass(frozen=True)
class LinkTimings:
    ping_s: float = 10
    pong_timeout_s: float = 5
    snap_s: float = 60
    auth_timeout_s: float = 5
    backoff_s: tuple = (1, 2, 5, 10, 30)
    backoff_reset_s: float = 60
    unreachable_alert_s: float = 600


class ProtocolError(ConnectionError):
    pass


def watch_lines(ids):
    prefix, batch = "WATCH", []
    for item in dict.fromkeys(ids):
        oid = str(item)
        if batch and (len(batch) == 40 or len(prefix) + 1 + len(",".join([*batch, oid])) > MAX_LINE):
            yield f"{prefix} {','.join(batch)}"
            prefix, batch = "WATCH+", []
        batch.append(oid)
    if batch:
        yield f"{prefix} {','.join(batch)}"


def parse_line(line, received_at):
    """Return an optional event counter and the core event carried by a line."""
    match line.split():
        case ["L", n, oid, level, target, kelvin, ramp]:
            values = [None if atom == "-" else int(atom) for atom in (level, target, kelvin, ramp)]
            report = LightReport(int(oid), *values, any(v is not None for v in values[1:]), received_at)
            return int(n), LightReportEvent(report)
        case ["R", oid, low, high]:
            return None, RangeEvent(int(oid), int(low), int(high))
        case ["S", n, room, scene]:
            return int(n), SceneEvent(room, scene)
        case ["A" | "PONG", "on" | "off" as value]:
            return None, AutomationEvent(value == "on")
        case ["C", "on" | "off" as value]:
            return None, CurtainAutomationEvent(value == "on")
        case ["V", "on" | "off" as value]:
            return None, VacationPatternEvent(value == "on")
        case ["OK", seq]:
            return None, AckEvent(int(seq), True)
        case ["ERR", seq, reason]:
            return None, AckEvent(int(seq), False, reason)
        case _:
            return None, None


class ActuatorMonitor:
    """Read-only AUTH, WATCH, PING and SNAP operations on one persistent socket."""

    mode = "persistent"

    def __init__(self, host, port, token, *, timings=LinkTimings(), on_event,
                 watched_light_ids=(), on_alert=lambda message, active: None,
                 log=LOG.info, trace=None, now=lambda: datetime.now(UTC), curtain_ids=None):
        self.host, self.port, self.token = host, port, token
        self.timings, self.on_event, self._on_alert = timings, on_event, on_alert
        self.watched_light_ids = list(watched_light_ids)
        # Curtains (spec 7.7): Control4 id -> curtain name. Empty: the session never probes for the C line.
        self.curtain_ids = {int(cid): str(name) for cid, name in (curtain_ids or {}).items()}
        self._curtain_switch = None  # this session's `C` value; None: the actuator sent no C line (unwired)
        self._vacation = None  # this session's `V` value (Vacation Pattern, spec 7.8); None: no V line (Off)
        self._curtains_wired = False
        self._curtain_seqs = set()
        self.log, self.trace, self.now = LOG.info if log is None else log, trace, now
        self.alerts = set()
        self.connected = False
        self.state = "down"
        self._stopped = asyncio.Event()
        self._wake_timer = asyncio.Event()
        self._writer = None
        self._task = None
        self._boot = self._number = None
        self._check_boot_levels = False
        self._ready_since = None
        self._outage_timer = None
        self._automation = None
        self._commands_refused = False
        self._snapshot = None

    def _start_outage_timer(self):
        self._outage_timer = asyncio.get_running_loop().call_later(
            self.timings.unreachable_alert_s, self._set_alert, UNREACHABLE, True,
        )

    def _set_alert(self, message, active):
        if active == (message in self.alerts):
            return
        if active:
            self.alerts.add(message)
        else:
            self.alerts.discard(message)
        self._on_alert(message, active)

    async def run(self):
        self._task = asyncio.current_task()
        loop = asyncio.get_running_loop()
        self._start_outage_timer()
        delay_index = 0
        try:
            while not self._stopped.is_set():
                self.state = "connecting"
                cause = "stopped"
                try:
                    await self._session()
                except (ProtocolError, TimeoutError) as exc:
                    cause = str(exc) or type(exc).__name__
                except Exception as exc:
                    cause = type(exc).__name__
                finally:
                    self.state = "down"
                    self.connected = False
                    self._snapshot = None
                    writer, self._writer = self._writer, None
                    self.log(f"Actuator session ended: {cause}")
                    if writer is not None:
                        writer.close()
                        if self._ready_since is not None:
                            self.on_event(LinkDownEvent())
                        try:
                            await asyncio.wait_for(writer.wait_closed(), 1)
                        except (OSError, TimeoutError):
                            pass
                if self._ready_since is not None:
                    if loop.time() - self._ready_since >= self.timings.backoff_reset_s:
                        delay_index = 0
                    self._start_outage_timer()
                    self._ready_since = None
                delays = self.timings.backoff_s
                delay = delays[delay_index]
                delay_index = min(delay_index + 1, len(delays) - 1)
                self.log(f"Actuator reconnect in {delay:g} s")
                await asyncio.sleep(delay)
        except asyncio.CancelledError:
            if not self._stopped.is_set():
                raise
        finally:
            self._outage_timer.cancel()
            self._task = None

    async def stop(self):
        self._stopped.set()
        task = self._task
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _read(self):
        while True:
            try:
                data = await self._reader.readuntil(b"\n")
            except asyncio.IncompleteReadError:
                raise ProtocolError("socket closed") from None
            except asyncio.LimitOverrunError:
                raise ProtocolError("line exceeds 200 bytes") from None
            data = data[:-1].removesuffix(b"\r")
            if len(data) > MAX_LINE:
                raise ProtocolError("line exceeds 200 bytes")
            if data:
                line = data.decode("ascii")
                if self.trace:
                    self.trace("received", line)
                return line

    def _write(self, line, *, trace=None):
        data = line.encode("ascii")
        if len(data) > MAX_LINE or b"\r" in data or b"\n" in data:
            raise ProtocolError("invalid outgoing line")
        self._writer.write(data + b"\n")
        if self.trace:
            self.trace("sent", trace if trace is not None else line)

    async def _session(self):
        loop = asyncio.get_running_loop()
        async with asyncio.timeout(self.timings.auth_timeout_s):
            self._reader, self._writer = await asyncio.open_connection(
                self.host, self.port, limit=MAX_LINE + 1,
            )
            if not self.token or any(not c.isascii() or not c.isprintable() or c.isspace() for c in self.token):
                raise ProtocolError("invalid actuator credential")
            self._write(f"AUTH {self.token} 1", trace="AUTH [redacted] 1")
            answer = await self._read()
            if answer == "ERR AUTH":
                self._set_alert(AUTH_REFUSED, True)
                raise ProtocolError(AUTH_REFUSED)
            fields = answer.split()
            if len(fields) != 3 or fields[0] != "OK":
                raise ProtocolError("unexpected AUTH answer")
            version, boot = fields[1:]
            self.connected = True
            self._set_alert(AUTH_REFUSED, False)
            automation = await self._read()
            if automation not in ("A on", "A off"):
                raise ProtocolError("missing initial Automation state")
            self._curtain_switch = None
            self._curtains_wired = False
            self._curtain_seqs = set()
            self._vacation = None
            early = []
            if self.curtain_ids:
                # A curtain-capable actuator sends `C <on|off>` right after `A` (spec 7.7). The PONG marks the end
                # of that greeting, so an actuator without curtain support is told apart without a timer.
                self._write("PING")
                while not (answer := await self._read()).startswith("PONG "):
                    if answer in ("C on", "C off"):
                        self._curtain_switch = answer == "C on"
                    elif answer in ("V on", "V off"):
                        self._vacation = answer == "V on"
                    else:
                        early.append(answer)
        if boot != self._boot:
            self._check_boot_levels = self._boot is not None
            self._boot, self._number = boot, None
        self._boot_snap_count = 0
        self._boot_levels = None
        self.log(f"Actuator session started: version={version} boot={boot}")
        self._automation = None
        self._commands_refused = False
        self._automation_event(automation == "A on")
        self.state = "watching"
        for line in early:
            self._dispatch(line)
        for line in watch_lines(self.watched_light_ids):
            self._write(line)
            async with asyncio.timeout(self.timings.auth_timeout_s):
                while (answer := await self._read()) not in ("OK", "ERR"):
                    self._dispatch(answer)
            if answer == "ERR":
                self._set_alert(WATCH_REFUSED, True)
                raise ProtocolError(WATCH_REFUSED)
        self._set_alert(WATCH_REFUSED, False)
        if self.curtain_ids:
            await self._watch_curtains()
        self.state = "reconciling"
        self._pong_due = None
        self._ping_at = loop.time() + self.timings.ping_s
        self._start_snap(reconcile=True)
        reader = asyncio.create_task(self._read_events())
        timer = asyncio.create_task(self._timers())
        try:
            done, _ = await asyncio.wait((reader, timer), return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in (reader, timer):
                task.cancel()
            await asyncio.gather(reader, timer, return_exceptions=True)

    async def _watch_curtains(self):
        names = ", ".join(sorted(self.curtain_ids.values()))
        if self._curtain_switch is None:
            self.log(f"{CURTAIN_UNWIRED}: {names}")
            return
        self._write("CWATCH " + ",".join(str(cid) for cid in sorted(self.curtain_ids)))
        async with asyncio.timeout(self.timings.auth_timeout_s):
            while (answer := await self._read()) not in ("OK", "ERR"):
                self._dispatch(answer)
        if answer == "ERR":
            self.log(f"{CURTAIN_WATCH_REFUSED}: {names}")
            return
        self._curtains_wired = True

    def _curtain_switch_event(self):
        """Curtain Automation as the brain must see it: the session's C value, Off when curtains are unwired."""
        if self.curtain_ids:
            self.on_event(CurtainAutomationEvent(bool(self._curtains_wired and self._curtain_switch)))

    def _curtain_report(self, fields):
        _, n, oid, level = fields
        try:
            name = self.curtain_ids.get(int(oid))
        except ValueError:
            name = None
        if name is None:
            self.log("Actuator reported an unknown curtain")
        else:
            # The level is passed on as reported; the curtain module range-checks it (spec 7.6).
            value = None if level == "-" else level
            if value is not None:
                try:
                    value = int(value)
                except ValueError:
                    pass
            self.on_event(CurtainReportEvent(name, value))
        try:
            return int(n)
        except ValueError:
            return None

    def _automation_event(self, enabled, *, explicit=False):
        if explicit or enabled != self._automation:
            self._automation = enabled
            if self.state == "up":
                self.on_event(AutomationEvent(enabled))

    def _vacation_event(self):
        # Vacation Pattern (spec 7.7, 7.8) belongs to one actuator session, like Automation and the curtain switch:
        # the brain hears it only once the session is up, so LinkDownEvent (sent only for a session that came up)
        # always ends a state the brain was given. With no `V` line the brain keeps it Off.
        if self._vacation is not None:
            self.on_event(VacationPatternEvent(self._vacation))

    def _start_snap(self, *, reconcile):
        self._snapshot = (reconcile, {}, {})
        now = asyncio.get_running_loop().time()
        self._snap_due = now + self.timings.auth_timeout_s
        self._snap_at = now + self.timings.snap_s
        self._write("SNAP")
        self._wake_timer.set()

    def request_snap(self):
        if self.state == "up" and self._snapshot is None and not self._writer.is_closing():
            self._start_snap(reconcile=False)

    async def _read_events(self):
        while True:
            self._dispatch(await self._read())

    def _boot_levels_ready(self, reports):
        self._boot_snap_count += 1
        levels = {lid: reports[lid].level for lid in self.watched_light_ids
                  if lid in reports and reports[lid].level is not None}
        complete = all(lid in levels for lid in self.watched_light_ids)
        stable = complete and levels == self._boot_levels
        if stable or self._boot_snap_count >= 3:
            self._set_alert(UNSTABLE_LEVELS, not stable)
            self._check_boot_levels = False
            return True
        self._boot_levels = levels if complete else None
        self._snap_at = asyncio.get_running_loop().time() + 1
        self._wake_timer.set()
        return False

    def _dispatch(self, line):
        if line == "ERR AUTH":
            self._set_alert(AUTH_REFUSED, True)
            raise ProtocolError(AUTH_REFUSED)
        if line == "END" and self._snapshot is not None:
            reconcile, reports, ranges = self._snapshot
            self._snapshot = None
            if reconcile:
                if self._check_boot_levels and not self._boot_levels_ready(reports):
                    return
                self.state = "up"
                self._ready_since = asyncio.get_running_loop().time()
                self._outage_timer.cancel()
                self._set_alert(UNREACHABLE, False)
                self._vacation_event()
                self._automation_event(self._automation, explicit=True)
                self._curtain_switch_event()
            self.on_event(SnapEvent(list(reports.values()), reconcile))
            for event in ranges.values():
                self.on_event(event)
            self._wake_timer.set()
            return
        fields = line.split()
        if len(fields) == 4 and fields[0] == "CL":
            self._count(self._curtain_report(fields))
            return
        try:
            number, event = parse_line(line, self.now())
        except ValueError:
            number, event = None, None
        if isinstance(event, VacationPatternEvent):
            self._vacation = event.enabled
            if self.state == "up":
                self._vacation_event()
            return
        if isinstance(event, CurtainAutomationEvent):
            self._curtain_switch = event.enabled
            if self.state == "up" and self.curtain_ids:
                self._curtain_switch_event()
            return
        if isinstance(event, AckEvent) and event.seq in self._curtain_seqs:
            self._curtain_seqs.discard(event.seq)
            self.on_event(CurtainSentEvent(event.seq) if event.ok else CurtainRefusedEvent(event.seq, event.reason))
            return
        if line.startswith("PONG ") and isinstance(event, AutomationEvent):
            self._pong_due = None
            self._wake_timer.set()
        if isinstance(event, SceneEvent):
            self.log(line)
        if isinstance(event, AutomationEvent):
            explicit = line.startswith("A ")
            if not explicit and self._commands_refused and event.enabled == self._automation:
                return
            self._commands_refused = False
            self._automation_event(event.enabled, explicit=explicit)
        elif self.state == "watching" and isinstance(event, LightReportEvent):
            # WATCH feedback read ahead of a later answer (WATCH+, CWATCH). The reconcile SNAP repeats every light,
            # and 9.3 decides on it: none of these is a live report.
            pass
        elif self._snapshot is not None and isinstance(event, LightReportEvent):
            # WATCH feedback has no end marker. The subsequent SNAP provides
            # the last report per light before END.
            self._snapshot[1][event.report.light_id] = event.report
        elif self._snapshot is not None and isinstance(event, RangeEvent):
            self._snapshot[2][event.light_id] = event
        elif event is not None:
            if isinstance(event, AckEvent) and event.reason == "OFF":
                # The core stops on the ACK. Keep the last wire A value so a later
                # PONG only represents a genuinely missed change.
                self._commands_refused = True
            if not self._check_boot_levels or not isinstance(event, (LightReportEvent, RangeEvent)):
                self.on_event(event)
        elif line == "ERR":
            self.log("Actuator sent an unsolicited ERR")
        else:
            self.log("Unexpected actuator line")
        self._count(number)

    def _count(self, number):
        """`L`, `S` and `CL` share one sequence counter; a gap asks for a SNAP."""
        if number is not None and (self._number is None or number > self._number):
            gap = self._number is not None and number > self._number + 1
            self._number = number
            if gap:
                self.request_snap()

    async def _timers(self):
        loop = asyncio.get_running_loop()
        while True:
            now = loop.time()
            if self._pong_due is not None and now >= self._pong_due:
                raise ProtocolError("PONG timeout")
            if self._snapshot is not None and now >= self._snap_due:
                raise ProtocolError("SNAP timeout")
            if self._pong_due is None and now >= self._ping_at:
                self._write("PING")
                self._ping_at = now + self.timings.ping_s
                self._pong_due = now + self.timings.pong_timeout_s
            if self._snapshot is None and now >= self._snap_at:
                if self.state == "reconciling":
                    self._start_snap(reconcile=True)
                else:
                    self.request_snap()
            due = min(self._ping_at if self._pong_due is None else self._pong_due,
                      self._snap_at if self._snapshot is None else self._snap_due)
            self._wake_timer.clear()
            try:
                await asyncio.wait_for(self._wake_timer.wait(), max(0, due - loop.time()))
            except TimeoutError:
                pass


class ActuatorLink(ActuatorMonitor):
    def __init__(self, host, port, token, *, watch_ids, timings=LinkTimings(), on_event, shadow,
                 log=None, on_alert=lambda message, active: None, trace=None, now=lambda: datetime.now(UTC),
                 curtain_ids=None):
        super().__init__(host, port, token, watched_light_ids=watch_ids, timings=timings,
                         on_event=on_event, log=log, on_alert=on_alert, trace=trace, now=now,
                         curtain_ids=curtain_ids)
        self.shadow = shadow
        self._curtain_names = {name: cid for cid, name in self.curtain_ids.items()}

    def send(self, commands):
        if not commands:
            return
        if self.shadow:
            self.log(SHADOW_COMMAND)
            self._set_alert(SHADOW_COMMAND, True)
            return
        if (self.state != "up" or not self._automation or self._commands_refused
                or self._writer.is_closing()):
            return
        for command in commands:
            if command.kind in CURTAIN_KINDS:
                # Spec 7.7: `CUR <seq> <id> OPEN|CLOSE|<level>`. Unwired (no C line, or CWATCH refused): nothing goes
                # out (logged once per session), no receipt follows and the command expires in the module.
                cid = self._curtain_names.get(command.curtain)
                if not self._curtains_wired or cid is None:
                    continue  # the module logs a curtain with no Control4 id once (spec 7.6)
                arg = command.kind if command.kind in ("OPEN", "CLOSE") else f"{int(command.value):d}"
                self._curtain_seqs.add(command.seq)
                self._write(f"CUR {command.seq:d} {cid:d} {arg}")
                continue
            if command.kind not in ("SET", "CCT"):
                raise ValueError("unknown actuator command kind")
            suffix = " P" if command.priority else ""
            self._write(f"{command.kind} {command.seq:d} {command.light_id:d} "
                        f"{command.value:d} {command.fade_ms:d}{suffix}")
