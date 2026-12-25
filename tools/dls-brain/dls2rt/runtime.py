"""Single-owner brain loop and the thread boundary used by dls-presence."""

import asyncio
from contextlib import contextmanager
from datetime import UTC, datetime
import logging
import os
from pathlib import Path
import sys
import threading
import time
import traceback

from dls.brain import (
    Brain, OutdoorEstimateEvent, PhoneAlarmEvent, PhoneEvent, RobotEvent, SensorEvent, SensorLinkEvent,
    SensorLostEvent, SensorUnknownEvent,
)
from dls.config import ConfigError, load_config

from .adapter import FP300Source, RobotAdapter, SensorAdapter, sensor_hosts_from_env
from .alerts import KumaPush, Mailrise, push_alerts
from .introspect import BrainLog
from .link import ActuatorLink
from .shadowlog import LokiSink, logfmt
from . import weather

LOG = logging.getLogger(__name__)
STEP_FAILURE_PREFIX = "DLS2 step failed: "
# Settings of mechanisms the night rewrite removed (spec 3.4). A set variable is logged and ignored.
# A sensor that has not connected yet is down from the start of the brain (spec 4.3). It is not reported outward
# for this long, so a restart does not send a down and a back message for every healthy sensor.
STARTUP_SENSOR_GRACE_S = 30.0
LIVE_GUARD_MESSAGE = "live mode (`shadow: false`) needs `DLS2_SHADOW_ONLY=0`; set it, or set `shadow: true`"
REMOVED_ENV = ("DLS2_TRACK_DISTANCE_M", "DLS2_TRACK_WINDOW_S", "UNKNOWN_DEGRADED_SEC", "DEGRADED_VACANT_AFTER")


class ShadowRequiredError(RuntimeError):
    """The shadow-only guard rejected a live configuration."""


class Clock:
    @staticmethod
    def now():
        return datetime.now(UTC)

    monotonic = staticmethod(time.monotonic)


class Runtime:
    """The injected link factory receives watch_ids, on_event and shadow by keyword."""

    def __init__(self, config_path, state_path, *, link_factory=None, sinks=(), clock=None,
                 brain_factory=Brain, sensor_hosts=None, kuma=None, notify=None, on_arrival=None):
        self.config_path, self.state_path = config_path, Path(state_path)
        self.link_factory, self.clock, self.brain_factory = link_factory, clock or Clock(), brain_factory
        self.sinks = tuple(sinks) if isinstance(sinks, (list, tuple)) else (sinks,)
        self.sensor_hosts = sensor_hosts
        self.kuma = kuma
        self.mail = Mailrise(notify, monotonic=self.clock.monotonic) if notify else None
        self._on_arrival = on_arrival
        self.config = self.adapter = self.robot = self.link = None
        self.alerts = set()
        self._source_alerts = set()
        self._run_alerts = set()
        self._lock = threading.RLock()
        self._latest = {}
        self._loop = self._queue = self._stop = None
        self._thread_stop = threading.Event()
        self._started = self.clock.monotonic()
        self._last_step = None
        self._brain_started = float("-inf")
        self._prepared = False
        self._feedback_lines = 0
        self._shadow_state = None
        self._guard_refused = False
        self._wake_alarm = None

    @classmethod
    def from_env(cls, notify, *, on_arrival=None):
        level = os.environ.get("DLS2_LOG_LEVEL", "INFO").upper()
        logging.basicConfig(level=getattr(logging, level, logging.INFO), stream=sys.stdout)
        for name in REMOVED_ENV:
            if name in os.environ:
                LOG.info("%s was removed by the presence night-path rewrite and is ignored", name)
        return cls(
            os.environ.get("DLS2_CONFIG") or "/config/house.yaml",
            os.environ.get("DLS2_STATE_FILE") or "/data/dls2-state.json",
            sinks=(LokiSink(os.environ.get("DLS2_LOKI_URL")),),
            sensor_hosts=os.environ.get("DLS2_SENSOR_HOSTS", ""),
            kuma=KumaPush(os.environ.get("DLS2_KUMA_PUSH_URL")),
            notify=notify,
            on_arrival=on_arrival,
        )

    def prepare(self):
        """Resolve shared devices before the ESPHome client starts its threads."""
        if self._guard_refused:
            raise ShadowRequiredError(LIVE_GUARD_MESSAGE)  # refused every time, never started (spec 7.9)
        if self._prepared:
            return
        try:
            config = load_config(self.config_path)
        except Exception as exc:
            self._prepared = True
            if isinstance(exc, ConfigError):
                LOG.error("DLS2 config could not load: %s", exc)
                self.set_alert(f"DLS2 config could not load ({type(exc).__name__}): {exc}", True)
            else:
                self.set_alert(f"DLS2 config could not load ({type(exc).__name__})", True)
            return
        if not config.shadow and os.environ.get("DLS2_SHADOW_ONLY") != "0":
            # One whole-house switch (spec 7.9): live needs `shadow: false` and `DLS2_SHADOW_ONLY=0` together.
            self._prepared = self._guard_refused = True
            LOG.error(LIVE_GUARD_MESSAGE)
            now = self.clock.now()
            self._emit("runtime", now, LIVE_GUARD_MESSAGE)
            with self._lock:
                self._source_alerts.add(LIVE_GUARD_MESSAGE)
                self.alerts = self.alerts | {LIVE_GUARD_MESSAGE}
            self._emit("alert", now, logfmt(alert=LIVE_GUARD_MESSAGE, state="on"))
            if self.mail:
                self.mail.change(LIVE_GUARD_MESSAGE, True)
            raise ShadowRequiredError(LIVE_GUARD_MESSAGE)
        self.config = config
        self._prepared = True
        for alert in self.config.alerts:
            self.set_alert(alert, True)
        for room, error in self.config.room_errors.items():
            self.set_alert(f"Room {room}: {error}", True)
        if self.sensor_hosts is not None:
            try:
                hosts = (sensor_hosts_from_env(self.sensor_hosts)
                         if isinstance(self.sensor_hosts, str) else self.sensor_hosts)
            except ValueError as exc:
                self.set_alert(str(exc), True)
                hosts = {}
            self.adapter = SensorAdapter(
                self.config, hosts, self.submit, alert=self.set_alert, log_target=self._log_target,
                monotonic=self.clock.monotonic,
            )
        self.robot = RobotAdapter(self.config, self.submit)

    def attach_sensors(self, watcher):
        if self.adapter is not None:
            self.adapter.attach(watcher)
        FP300Source().attach(watcher)

    def health(self):
        step = self._last_step
        age = self.clock.monotonic() - (self._started if step is None else step)
        idle = self._prepared and self.config is None
        return {
            "last_step_age_s": None if idle else round(age),
            "stale": not idle and age > 30,
            "link": getattr(self.link, "state", "down"),
        }

    def wake_alarm_status(self):
        """The brain thread's last wake alarm snapshot (immutable, safe from any thread); None before the first step."""
        return self._wake_alarm

    def _publish_wake_alarm(self, brain, now):
        build = getattr(brain, "wake_alarm_status", None)
        if build is None:
            return
        try:
            self._wake_alarm = build(now)  # one reference swap
        except Exception:
            LOG.exception("DLS2 wake alarm status failed")  # a status view never stops the lights

    @contextmanager
    def _delivering_arrivals(self, brain):
        """Deliver this step's /arrival outcomes even if the block fails: the brain has already decided."""
        outcomes = list(getattr(brain, "arrival_outcomes", ()))  # taken now, before BrainLog clears the list
        try:
            yield
        finally:
            self._drain_arrivals(brain, outcomes)

    def _drain_arrivals(self, brain, outcomes=None):
        if outcomes is None:
            pending = getattr(brain, "arrival_outcomes", None)
            if not pending:
                return
            batch = list(pending)
            pending.clear()
        else:
            batch = list(outcomes)
        if not batch or self._on_arrival is None:
            return
        for outcome in batch:
            try:
                self._on_arrival(outcome)
            except Exception:
                LOG.exception("DLS2 arrival outcome callback failed")  # logging never stops the lights

    def _enqueue(self, item):
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._queue.put_nowait, item)

    def submit(self, event):
        at = self.clock.now()
        with self._lock:
            if isinstance(event, SensorLostEvent):
                for field in ("occupancy", "pir", "lux"):
                    self._latest.pop(("sensor", event.sensor_id, field), None)
                self._latest.pop(("link", event.sensor_id), None)
                self._latest[("lost", event.sensor_id)] = event
            elif isinstance(event, SensorLinkEvent):
                # A link-up comes before the states it covers: replay orders every link event first (see
                # `_replay`). A connect with no inventory yet starts a new connection, so the old states are void;
                # the inventory that follows it belongs to the same connection and keeps the states.
                self._latest.pop(("lost", event.sensor_id), None)
                if event.entities is None:
                    for field in ("occupancy", "pir", "lux"):
                        self._latest.pop(("sensor", event.sensor_id, field), None)
                self._latest[("link", event.sensor_id)] = event
            elif isinstance(event, SensorUnknownEvent):
                for field in event.fields:
                    self._latest[("sensor", event.sensor_id, field)] = SensorUnknownEvent(event.sensor_id, (field,))
            elif isinstance(event, SensorEvent):
                self._latest.pop(("lost", event.sensor_id), None)
                for field in ("occupancy", "pir", "lux"):
                    value = getattr(event, field)
                    if value is not None:
                        self._latest[("sensor", event.sensor_id, field)] = SensorEvent(
                            event.sensor_id, **{field: value},
                        )
            elif isinstance(event, PhoneEvent):
                self._latest[("phone", event.phone_id)] = event
            elif isinstance(event, PhoneAlarmEvent):
                # Kept for a rebuilt brain: the phone was told it arrived, and may not report again for hours.
                last = self._latest.get(("alarm",))
                if last is None or event.reported_at >= last.reported_at:
                    self._latest[("alarm",)] = event
            elif isinstance(event, RobotEvent):
                self._latest[("robot", event.room_id)] = event
            elif isinstance(event, OutdoorEstimateEvent):
                self._latest[("weather",)] = event
            self._enqueue((event, at))

    def _replay(self):
        """The latest inputs for a rebuilt brain. A link-up (or loss) is ordered before every state of that
        connection, so the states are baselines and never edges (spec 4.3)."""
        at = self.clock.now()
        events = list(self._latest.values())
        links = [e for e in events if isinstance(e, (SensorLinkEvent, SensorLostEvent))]
        return [(event, at) for event in links + [e for e in events if e not in links]]

    def phone(self, name, home):
        event = PhoneEvent(name, home)
        with self._lock:
            if self._latest.get(("phone", name)) != event:
                self.submit(event)

    def set_alert(self, message, active):
        with self._lock:
            if active == (message in self._source_alerts):
                return
            if active:
                self._source_alerts.add(message)
            else:
                self._source_alerts.remove(message)
            self._enqueue(None)

    def _emit(self, stream, at, message):
        labels = {"job": "dls2", "mode": "live" if self.config and not self.config.shadow else "shadow",
                  "stream": stream}
        for sink in self.sinks:
            sink.emit(labels, at, message)

    def _log(self, stream, message, level=logging.INFO):
        LOG.log(level, "%s: %s", stream, message)
        self._emit(stream, self.clock.now(), message)

    def _log_target(self, **fields):
        with self._lock:
            if self._loop is not None:
                self._loop.call_soon_threadsafe(self._emit, "sensor", self.clock.now(), logfmt(**fields))

    def _count_feedback(self, direction, line):
        if direction == "received" and line.startswith("L "):
            self._feedback_lines += 1

    async def _run_weather(self):
        """Fetch the Open-Meteo radiation sample (spec 7.4); a failed fetch leaves the sun curve in charge."""
        while True:
            event = await asyncio.to_thread(weather.fetch, self.config.location)
            if event is not None:
                self.submit(event)
            await asyncio.sleep(weather.FETCH_INTERVAL_S)

    async def _report_feedback_rate(self):
        while True:
            await asyncio.sleep(60)
            count, self._feedback_lines = self._feedback_lines, 0
            self._log("link", logfmt(l_lines_per_minute=count))

    def _publish(self, brain=None):
        with self._lock:
            alerts = self._source_alerts | self._run_alerts
        if brain is not None:
            alerts.update(brain.alerts)
            if self.clock.monotonic() - self._brain_started < STARTUP_SENSOR_GRACE_S:
                alerts = {a for a in alerts if not a.startswith("presence_sensor_down")}
        if self.link is not None:
            alerts.update(self.link.alerts)
        if alerts == self.alerts:
            return
        now = self.clock.now()
        for active, messages in ((True, alerts - self.alerts), (False, self.alerts - alerts)):
            for message in sorted(messages):
                self._emit("alert", now, logfmt(alert=message, state="on" if active else "off"))
                self._log("runtime", f"{'Alert' if active else 'Cleared'}: {message}")
                if self.mail:
                    self.mail.change(message, active)
        self.alerts = alerts
        self._alert_changes.put_nowait(alerts)

    def _make_link(self):
        options = dict(watch_ids=self.config.watched_light_ids, on_event=self.submit, shadow=self.config.shadow)
        if self.link_factory is not None:
            return self.link_factory(**options)
        return ActuatorLink(
            os.environ.get("DLS2_ACTUATOR_HOST") or os.environ.get("EA1_HOST", ""),
            int(os.environ.get("DLS2_ACTUATOR_PORT") or "8732"),
            os.environ.get("DLS2_TOKEN", ""),
            **options, curtain_ids=getattr(self.config, "curtain_ids", None), on_alert=lambda *_: self._enqueue(None),
            log=lambda message: self._log("link", message), trace=self._count_feedback, now=self.clock.now,
        )

    def _make_brain(self):
        if self.config.shadow:
            # Shadow keeps no state file: its state lives in memory across a brain rebuild (OR16). A new process
            # starts fresh.
            if self._shadow_state is None:
                brain = self.brain_factory(self.config, state_path=self.state_path)
            else:
                brain = self.brain_factory(self.config, state=self._shadow_state, restarted_at=self.clock.now())
            self._shadow_state = brain.state
            return brain
        if self.state_path.exists():
            return self.brain_factory.from_state_file(self.config, self.state_path, restarted_at=self.clock.now())
        return self.brain_factory(self.config, state_path=self.state_path)

    async def _sleep_until_step(self, brain):
        now = self.clock.now()
        delay = 1 - now.microsecond / 1_000_000
        items = []
        if self._queue.empty():
            try:
                items.append(await asyncio.wait_for(self._queue.get(), max(0.01, delay)))
            except TimeoutError:
                pass
        else:
            # Give the socket reader a turn before draining queued inputs.
            await asyncio.sleep(0)
        while not self._queue.empty():
            items.append(self._queue.get_nowait())
        return [item for item in items if item is not None]

    async def _run_brain(self):
        brain = self._make_brain()
        self._brain_started = self.clock.monotonic()
        logger = BrainLog(self.config, self._emit)
        with self._lock:
            self._queue = asyncio.Queue()
            replayed = self._replay()
        self.link = self._make_link()
        link_task = asyncio.create_task(self.link.run())
        failures = 0
        try:
            pending = replayed
            while not self._stop.is_set():
                if link_task.done():
                    link_task.result()
                    raise RuntimeError("actuator link stopped unexpectedly")
                now = self.clock.now()
                for event, at in pending:
                    logger.sensor(event, at)
                try:
                    commands = brain.step(now, [event for event, _ in pending])
                except Exception as exc:
                    self._log("runtime", traceback.format_exc(), logging.ERROR)
                    self._run_alerts.add(STEP_FAILURE_PREFIX + type(exc).__name__)
                    self._failure_at = self.clock.monotonic()
                    failures += 1
                    with self._delivering_arrivals(brain):
                        logger.step(brain, now, sampled=False)
                    self._publish(brain)
                    if failures >= 10:
                        self._log("runtime", "Rebuilding the brain in 30 s after ten failed steps")
                        return
                else:
                    self._last_step = self.clock.monotonic()
                    failures = 0
                    self._run_alerts.discard("DLS2 runtime crashed")
                    if self._last_step - self._failure_at >= 600:
                        self._run_alerts = {a for a in self._run_alerts if not a.startswith(STEP_FAILURE_PREFIX)}
                    with self._delivering_arrivals(brain):
                        self.link.send(commands)
                        if brain.snapshot_requested:
                            self.link.request_snap()
                        logger.step(brain, now)
                    self._publish_wake_alarm(brain, now)
                    self._publish(brain)
                pending = await self._sleep_until_step(brain)
        finally:
            try:
                if self._stop.is_set() and not self.config.shadow:
                    brain.save()
            finally:
                await self.link.stop()
                link_task.cancel()
                await asyncio.gather(link_task, return_exceptions=True)
                self.link = None

    async def run(self):
        self.prepare()
        with self._lock:
            self._loop = asyncio.get_running_loop()
            self._queue, self._stop = asyncio.Queue(), asyncio.Event()
            if self._thread_stop.is_set():
                self._stop.set()
        self._alert_changes = asyncio.Queue()
        self._failure_at = float("-inf")
        workers = []
        loki = [sink for sink in self.sinks if isinstance(sink, LokiSink)]
        try:
            for sink in loki:
                if sink.url:
                    workers.append(asyncio.create_task(sink.run()))
            self._publish()
            if self.kuma and self.kuma.url:
                workers.append(asyncio.create_task(
                    push_alerts(self.kuma, self._alert_changes, self.clock, self.alerts),
                ))
            if self.config is None:
                await self._stop.wait()
            else:
                self._feedback_lines = 0
                workers.append(asyncio.create_task(self._report_feedback_rate()))
                workers.append(asyncio.create_task(self._run_weather()))  # shadow collects it before thresholds exist
            while self.config is not None and not self._stop.is_set():
                try:
                    await self._run_brain()
                except Exception:
                    self._log("runtime", traceback.format_exc(), logging.ERROR)
                    self._run_alerts.add("DLS2 runtime crashed")
                    self._publish()
                if not self._stop.is_set():
                    try:
                        await asyncio.wait_for(self._stop.wait(), 30)
                    except TimeoutError:
                        pass
        finally:
            with self._lock:
                self._loop = self._queue = None
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            if self._stop.is_set():
                try:
                    async with asyncio.timeout(2):
                        await asyncio.gather(*(sink.flush() for sink in loki))
                except TimeoutError:
                    pass

    async def stop(self):
        self.request_stop()

    def request_stop(self):
        self._thread_stop.set()
        with self._lock:
            if self._loop is not None:
                self._loop.call_soon_threadsafe(self._stop.set)
                self._enqueue(None)

    def start_thread(self):
        self.prepare()
        thread = threading.Thread(target=self._thread_main, name="dls2-runtime", daemon=True)
        thread.start()
        return thread

    def _thread_main(self):
        while not self._thread_stop.is_set():
            try:
                asyncio.run(self.run())
                return
            except Exception:
                LOG.exception("DLS2 runtime thread failed")
                self._thread_stop.wait(30)
