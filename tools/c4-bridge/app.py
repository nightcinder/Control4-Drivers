#!/usr/bin/env python3
"""Control4 Director bridge: REST + websocket front end over pyControl4 (2.0.2).

Read-first. Commands are blocked with 403 unless C4_BRIDGE_WRITE=1, and even then only
allowlisted commands reach allowlisted items (default: light commands to the Director's
"lights" category). Locks, garage relays, alarm panels and the like are refused.
Env: C4_USERNAME, C4_PASSWORD, C4_HOST (default ea1.onyxlens.com: the Director address),
     C4_BRIDGE_TOKEN (required), C4_BRIDGE_WRITE (default 0), PORT (default 8792),
     C4_DIRECTOR_CERT_SHA256 (default none): SHA-256 fingerprint of the Director's self-signed
       certificate, 64 hex digits, colons allowed. Set = REST and websocket connections to the
       Director fail unless the certificate matches. Empty = the certificate is not checked
       (logged once). Read-only command that prints it (use the C4_HOST value):
         echo | openssl s_client -connect <C4_HOST>:443 2>/dev/null | openssl x509 -noout -fingerprint -sha256
     C4_BRIDGE_WRITE_CATEGORIES (comma list, default "lights"),
     C4_BRIDGE_WRITE_ITEMS (comma list of extra item ids, default none),
     C4_BRIDGE_WRITE_COMMANDS (comma list, default DEFAULT_WRITE_COMMANDS),
     C4_BRIDGE_ITEM_COMMANDS (0.1.6, default none): exact driver command names allowed for one
       item only, "id=Command A|Command B;id2=Command C". Names are case-sensitive, may contain
       spaces, and are sent as written. Example: "483=Release Room Override" (the DLS driver).
Credentials and tokens are never logged. Every write attempt is logged with its caller, the item
name, the command and the outcome (0.1.7), so a light that changes by itself can be traced.
0.1.8: event history sink. LOKI_URL (default empty = off; a base URL or the full
     /loki/api/v1/push URL) and LOKI_EVENTS (default 1) send every Director variable change to
     Loki: labels job="control4-events", room, category; item id, name, variable, value and old
     value go in the JSON log line. Batches every 2 s or 500 records; failures retry with backoff
     and never block event handling or the REST/websocket clients.
0.1.9: variable poller. The Director websocket (pyControl4 "datatoui") is a UI feed: it carries
     proxy notifications (fan_state, icon, humidity ...) and driver UPDATE_PROPERTY / LUA_OUTPUT
     commands, but never a change of a Director variable. A variable a driver creates with
     C4:AddVariable and sets with C4:SetVariable (the DLS HEARTBEAT) therefore never reached the
     callbacks. Fix: poll the variables of every installed driver item (filename *.c4z, found from
     /api/v1/items on every cycle, so new drivers and variables added later are picked up) and emit
     each change through the same event path (/ws subscribers and the Loki sink), same event shape.
     C4_POLL_S (default 30, 0 = off), C4_POLL_SKIP_VARS (comma list, default UI_ART: a base64 image),
     C4_POLL_VALUE_MAX (default 1000: longer string values are cut in the event only).
     The first pass of an item only records a baseline and emits nothing.
0.1.10: C4_HOST default. PR #29 dropped the "ea1.onyxlens.com" fallback, so a stack that passes
     C4_HOST as "" (the compose does when the stack has no value) built wss:// with no host and
     every reconnect failed with InvalidUrlClientError; REST failed the same way and the variable
     poller never finished a pass. A blank or missing C4_HOST now falls back to the documented
     address, and create_app refuses to build a bridge with no host at all.
0.1.11: websocket-triggered reads. A change that flips and flips back inside one poll interval
     (0 -> 1 -> 0 in 26 s on the shower driver) was lost: the poll only sees the value at its
     pass. Now a websocket event from a driver item, or from an item whose parentId is that
     driver (a proxy), reads the driver's variables once, FAST_READ_S (1 s) after the first
     event; further events in that window are absorbed. Poll and read share one diff path and a
     per-item lock. A variable value carried on the websocket for a polled driver item updates
     the same baseline, so a change seen by both paths is emitted once; a repeated identical
     value on such an item is no longer emitted. A read whose Director call is still running when
     a websocket value for a variable arrives skips that variable: the websocket value is newer,
     and its own fast read follows. Items that are not polled are unchanged. stop() refuses new
     fast reads and cancels the ones still running.
     The poll stays as the safety net for changes with no websocket event.
0.1.12: /healthz tells when reads fail. It said ok while the Director answered every read with
     an error or a rejected token, because only network errors and a failed login cleared the
     flag, and a login set it. Now a successful Director call sets it, and any failed read of the
     item list or a token rejected right after a new login clears it too. An error on one item
     does not: that can be a wrong id.
0.1.13: optional SHA-256 pin of the Director certificate. C4_DIRECTOR_CERT_SHA256 pins the
     self-signed certificate for REST calls and pyControl4's websocket (which reuses the same
     session connector). Unset or blank keeps today's unverified behavior and logs one warning;
     a malformed value refuses to start. With a pin, socket.io's auto-reconnect is off (it
     reconnected without the pin): the watchdog reconnects a dropped websocket.
aiohttp access logging is off because /ws accepts ?token= in the query string.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
import hmac
import json
import logging
import os
import re
import time
from typing import Any
from urllib.parse import quote

import aiohttp
from aiohttp import web

VERSION = "0.1.13"
log = logging.getLogger("c4-bridge")

# The Director address used when C4_HOST is unset or blank (the compose passes ${C4_HOST:-}).
C4_HOST_DEFAULT = "ea1.onyxlens.com"

ITEMS_TTL_S = 30.0
TOKEN_REFRESH_S = 20 * 3600
# Websocket watchdog: check every WS_CHECK_S; reconnect only after WS_DOWN_CHECKS checks in
# a row see it down (gives socket.io's own auto-reconnect a chance first). Retry delay
# doubles per failed reconnect up to WS_RETRY_MAX_S.
# With a Director pin that auto-reconnect is off (it could not pass the CA check of a
# self-signed certificate anyway), so only this watchdog reconnects: 60-120 s after a drop
# if the Director is up.
WS_CHECK_S = 60.0
WS_DOWN_CHECKS = 2
WS_RETRY_MAX_S = 600.0
LOKI_PUSH_PATH = "/loki/api/v1/push"
LOKI_FLUSH_S = 2.0
LOKI_BATCH_MAX = 500
LOKI_QUEUE_MAX = 10000
LOKI_RETRY_START_S = 1.0
LOKI_RETRY_MAX_S = 60.0
LOKI_LAST_VALUES_MAX = 50000
POLL_S = 30.0
POLL_SKIP_VARS = frozenset({"UI_ART"})
POLL_VALUE_MAX = 1000
FAST_READ_S = 1.0  # 0.1.11: one driver read per window after a websocket event (0 = off)
LABEL_BAD_RE = re.compile(r"[^A-Za-z0-9_ .:/-]")
NAME_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")
CATEGORY_RE = re.compile(r"^[a-z_]{1,32}$")
# 0.1.6: per-item driver commands (for example DLS "Release Room Override"): words and single spaces
ITEM_CMD_RE = re.compile(r"^[A-Za-z0-9_.:-]+( [A-Za-z0-9_.:-]+){0,7}$")
DEFAULT_WRITE_COMMANDS = frozenset({
    "ON", "OFF", "TOGGLE", "SET_LEVEL", "RAMP_TO_LEVEL",
    "SET_BRIGHTNESS_TARGET", "SET_COLOR_TARGET",
})


class DirectorDown(Exception):
    """Raised when the Director cannot be reached or no token is held yet."""


def _is_auth_error(exc: BaseException) -> bool:
    # pyControl4 raises Unauthorized/BadToken (a C4Exception) on a rejected token.
    try:
        from pyControl4.error_handling import Unauthorized
    except ImportError:  # pragma: no cover
        return False
    return isinstance(exc, Unauthorized)


class Bridge:
    def __init__(
        self,
        username: str,
        password: str,
        host: str,
        *,
        account_factory: Callable[..., Any] | None = None,
        director_factory: Callable[..., Any] | None = None,
        websocket_factory: Callable[..., Any] | None = None,
        session_factory: Callable[[], Any] | None = None,
        refresh_s: float = TOKEN_REFRESH_S,
        ws_check_s: float = WS_CHECK_S,
        loki_url: str = "",
        loki_events: bool = True,
        loki_flush_s: float = LOKI_FLUSH_S,
        loki_batch_max: int = LOKI_BATCH_MAX,
        loki_queue_max: int = LOKI_QUEUE_MAX,
        loki_retry_start_s: float = LOKI_RETRY_START_S,
        loki_retry_max_s: float = LOKI_RETRY_MAX_S,
        loki_session_factory: Callable[[], Any] | None = None,
        poll_s: float = POLL_S,
        poll_skip_vars: frozenset[str] | set[str] = POLL_SKIP_VARS,
        poll_value_max: int = POLL_VALUE_MAX,
        fast_read_s: float = FAST_READ_S,
        director_cert_sha256: str = "",
    ) -> None:
        if account_factory is None or director_factory is None or websocket_factory is None:
            from pyControl4.account import C4Account
            from pyControl4.director import C4Director
            from pyControl4.websocket import C4Websocket

            account_factory = account_factory or C4Account
            director_factory = director_factory or C4Director
            websocket_factory = websocket_factory or (
                _without_auto_reconnect(C4Websocket) if director_cert_sha256.strip() else C4Websocket)
        self._username = username
        self._password = password
        self.host = host
        self._director_pin = _cert_fingerprint(director_cert_sha256)
        self._account_factory = account_factory
        self._director_factory = director_factory
        self._websocket_factory = websocket_factory
        self._session_factory = session_factory or self._default_session
        self._refresh_s = refresh_s
        self._ws_check_s = ws_check_s
        self._ws_token: str | None = None
        self.ws_reconnects = 0
        self._session: aiohttp.ClientSession | None = None
        self.director: Any = None
        self.websocket: Any = None
        self.token_time: float | None = None
        self._login_lock = asyncio.Lock()
        self._token_gen = 0
        self._items_cache: tuple[float, list[dict]] | None = None
        self._cat_cache: dict[str, tuple[float, set[int]]] = {}
        self._tasks: list[asyncio.Task] = []
        self._subscribers: set[asyncio.Queue] = set()
        self._registered: set[int] = set()
        self.director_ok = False
        # 0.1.9: variable poller (see module docstring)
        self._poll_s = poll_s
        self._poll_skip_vars = frozenset(poll_skip_vars)
        self._poll_value_max = poll_value_max
        self._poll_ids: list[int] = []
        self._poll_id_set: set[int] = set()
        self._poll_values: dict[tuple[int, str], Any] = {}
        self._poll_seen: set[int] = set()
        self._poll_locks: dict[int, asyncio.Lock] = {}
        self._parent_of: dict[int, int] = {}
        # 0.1.11: websocket-triggered reads (see module docstring)
        self._fast_read_s = fast_read_s
        self._fast_pending: dict[int, asyncio.Task] = {}  # item -> the read task waiting for it
        self._fast_tasks: set[asyncio.Task] = set()
        self._stopping = False  # set by stop(): no fast read is scheduled after it
        self._ws_clock = 0  # 0.1.11: counts websocket values of polled items
        self._ws_seen_at: dict[tuple[int, str], int] = {}  # (item, var) -> clock of its last websocket value
        self.fast_reads = 0
        self.poll_events = 0
        self.poll_cycles = 0
        self.poll_errors = 0
        # 0.1.8: Loki event-history sink (off unless LOKI_URL is set and LOKI_EVENTS is on)
        self._loki_push_url = _loki_push_url(loki_url) if loki_events else ""
        self._loki_flush_s = loki_flush_s
        self._loki_batch_max = loki_batch_max
        self._loki_retry_start_s = loki_retry_start_s
        self._loki_retry_max_s = loki_retry_max_s
        self._loki_session_factory = loki_session_factory or (
            lambda: aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)))
        self._loki_session: aiohttp.ClientSession | None = None
        self._loki_queue: asyncio.Queue = asyncio.Queue(maxsize=loki_queue_max)
        self._last_values: dict[tuple[int, str], Any] = {}
        self._loki_failing = False
        self.events_pushed = 0
        self.events_dropped = 0
        self.push_errors = 0
        self.last_push_ok: bool | None = None

    @property
    def loki_enabled(self) -> bool:
        return bool(self._loki_push_url)

    def loki_stats(self) -> dict:
        return {
            "enabled": self.loki_enabled,
            "events_pushed": self.events_pushed,
            "events_dropped": self.events_dropped,
            "push_errors": self.push_errors,
            "last_push_ok": self.last_push_ok,
            "queued": self._loki_queue.qsize(),
        }

    def _default_session(self) -> aiohttp.ClientSession:
        # The Director uses a self-signed certificate, so CA checks cannot pass: pin it by SHA-256.
        # pyControl4's websocket reuses this session's connector, so the pin covers it too.
        if self._director_pin is None:
            log.warning("C4_DIRECTOR_CERT_SHA256 is not set: the Director certificate is not checked")
        return aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=self._director_pin or False))

    # ---- login and token lifecycle -------------------------------------------------

    async def login(self) -> None:
        """Full login: account -> controller -> director token -> director + websocket."""
        token = await self._refresh_token(None)
        if token is not None:
            await self._connect_websocket(token)

    async def _refresh_token(self, seen_gen: int | None) -> str | None:
        """Get a new director token under the login lock and return it.

        The lock is held only for the cloud login, never while the websocket connects or
        while Director calls run, so a call that hits an auth error during login cannot
        wait on the lock it already holds (the 0.1.3 deadlock). When seen_gen is given and
        another caller already refreshed the token since then, no second cloud login is
        done and None is returned (concurrent expired requests share one login).
        """
        async with self._login_lock:
            if seen_gen is not None and seen_gen != self._token_gen:
                return None
            if self._session is None:
                self._session = self._session_factory()
            account = self._account_factory(self._username, self._password)
            await account.get_account_bearer_token()
            controllers = await account.get_account_controllers()
            common_name = controllers["controllerCommonName"]
            tok = await account.get_director_bearer_token(common_name)
            token = tok["token"]
            self.director = self._director_factory(self.host, token, self._session)
            self._token_gen += 1
            self.token_time = time.monotonic()
            self._items_cache = None
            self._cat_cache.clear()
            log.info("director token refreshed (valid %ss)", tok.get("validSeconds"))
            return token

    async def _connect_websocket(self, token: str) -> bool:
        self._ws_token = token
        try:
            if self.websocket is None:
                self.websocket = self._websocket_factory(self.host, self._session)
            await self._register_callbacks()
            await self.websocket.sio_connect(token)
            return True
        except Exception as exc:  # websocket failure must not take down REST
            log.warning("websocket connect failed: %s", type(exc).__name__)
            return False

    def websocket_up(self) -> bool:
        """True when the underlying socket.io client reports a live connection."""
        sio = getattr(self.websocket, "_sio", None)
        return bool(sio is not None and getattr(sio, "connected", False))

    async def _ws_watchdog(self) -> None:
        """Reconnect the websocket when it stays down (a failed first connect is otherwise
        only retried at the next 20 h token refresh)."""
        down = 0
        delay = self._ws_check_s
        while True:
            await asyncio.sleep(delay)
            if self._ws_token is None or self.websocket_up():
                down = 0
                delay = self._ws_check_s
                continue
            down += 1
            if down < WS_DOWN_CHECKS:
                continue
            log.info("websocket down for %d checks, reconnecting", down)
            self.ws_reconnects += 1
            if await self._connect_websocket(self._ws_token) and self.websocket_up():
                log.info("websocket reconnected")
                down = 0
                delay = self._ws_check_s
            else:
                delay = min(delay * 2, WS_RETRY_MAX_S)

    async def _register_callbacks(self) -> None:
        try:
            # relogin=False: an auth error here must not start another login from inside
            # the websocket connect of a login (no recursion if the Director keeps
            # rejecting fresh tokens).
            items = await self.get_items(relogin=False)
        except Exception:
            return
        for item in items:
            iid = item["id"]
            if iid not in self._registered:
                self.websocket.add_item_callback(iid, self._on_event)
                self._registered.add(iid)

    async def _on_event(self, device_id: int, message: Any) -> None:
        try:
            for event in parse_event(device_id, message):
                # 0.1.11: a value of a polled driver item goes through the poll baseline, so the
                # same change is emitted once whichever path sees it first.
                if self._poll_s > 0 and device_id in self._poll_id_set and event["var"] not in self._poll_skip_vars:
                    # 0.1.11: stamp the value so a read whose Director call is still running skips
                    # this variable (see _read_item). No lock here: the socket reader runs this
                    # callback, and a read holding the item lock can wait on the reader (_call ->
                    # _connect_websocket), which would deadlock.
                    self._ws_clock += 1
                    self._ws_seen_at[(device_id, event["var"])] = self._ws_clock
                    if not self._note_value(device_id, event["var"], event["value"]):
                        continue
                if not self._emit(event):
                    log.debug("unserializable websocket event for item %s: %s", device_id, _truncate_payload(message))
        except Exception:
            log.debug("websocket event handler error for item %s: %s", device_id, _truncate_payload(message))
        self._schedule_fast_read(device_id)

    def _emit(self, event: dict) -> bool:
        """Send one {"item","var","value"} event to /ws subscribers and the Loki sink.
        Shared by the websocket callbacks and the variable poller. False if not serializable."""
        try:
            line = json.dumps(event)
        except (TypeError, ValueError):
            return False
        for q in list(self._subscribers):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(line)
        self._loki_enqueue(event)
        return True

    # ---- variable poller (0.1.9) ---------------------------------------------------

    def _poll_cut(self, value: Any) -> Any:
        if isinstance(value, str) and len(value) > self._poll_value_max:
            return value[: self._poll_value_max] + "..."
        return value

    async def poll_once(self) -> int:
        """Read every variable of every driver item once; emit what changed since the last pass.
        Returns the number of events emitted. An item seen for the first time only records a
        baseline. Never raises on a per-item failure; a Director outage ends the pass."""
        await self.get_items()  # refreshes self._poll_ids (30 s TTL)
        ids = list(self._poll_ids)
        emitted = 0
        for iid in ids:
            try:
                emitted += await self._read_item(iid)
            except DirectorDown:
                raise
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one bad item must not stop the pass
                self.poll_errors += 1
                continue
        gone = set(self._poll_seen) - set(ids)
        if gone:
            self._poll_seen -= gone
            for key in [k for k in self._poll_values if k[0] in gone]:
                del self._poll_values[key]
        self.poll_cycles += 1
        self.poll_events += emitted
        return emitted

    def _note_value(self, iid: int, name: str, value: Any) -> bool:
        """Record value as the baseline of (item, variable). True when it is a change to emit:
        a new variable, or a value that differs from the baseline (same type, see _same)."""
        key = (iid, name)
        had = key in self._poll_values
        same = had and _same(self._poll_values[key], value)
        self._poll_values[key] = value
        return not same

    async def _read_item(self, iid: int) -> int:
        """Read the variables of one driver item and emit what changed. Reads of one item are
        serialized. A variable that got a websocket value while this read's Director call was
        running is skipped: that value is newer than the snapshot, and the fast read it scheduled
        re-reads the variable. So a late read cannot emit or set an older value after a newer
        one. Returns the number of events emitted. Raises on a Director error (the caller decides)."""
        async with self._poll_locks.setdefault(iid, asyncio.Lock()):
            if iid not in self._poll_id_set:
                return 0  # removed from the Director since it was scheduled
            clock0 = self._ws_clock
            rows = await self._call(lambda d, i=iid: d.get_item_variables(i))
            first = iid not in self._poll_seen
            self._poll_seen.add(iid)
            emitted = 0
            for row in rows:
                name = row.get("varName", row.get("name"))
                if not isinstance(name, str) or not name or name in self._poll_skip_vars:
                    continue
                if self._ws_seen_at.get((iid, name), 0) > clock0:
                    continue  # 0.1.11: a websocket value arrived during this call
                value = _undef(row.get("value"))
                changed = self._note_value(iid, name, value)
                shown = self._poll_cut(value)
                if first:
                    if len(self._last_values) < LOKI_LAST_VALUES_MAX:
                        self._last_values.setdefault((iid, name), shown)  # so the first change has "old"
                    continue
                if not changed:
                    continue
                if self._emit({"item": iid, "var": name, "value": shown}):
                    emitted += 1
            return emitted

    def _schedule_fast_read(self, device_id: int) -> None:
        """0.1.11: a websocket event from a polled driver, or from an item whose parent is one,
        reads that driver's variables once, FAST_READ_S after the first event of the window."""
        if self._poll_s <= 0 or self._fast_read_s <= 0 or not self._poll_id_set or self._stopping:
            return
        targets = {device_id, self._parent_of.get(device_id)} & self._poll_id_set
        for iid in targets:
            if iid in self._fast_pending:
                continue
            task = asyncio.get_running_loop().create_task(self._fast_read(iid))
            self._fast_pending[iid] = task
            self._fast_tasks.add(task)
            # Runs however the task ends. A task cancelled before its first step never runs its
            # body, so a finally inside _fast_read would not clear the pending entry.
            task.add_done_callback(lambda t, i=iid: self._fast_done(i, t))

    def _fast_unpend(self, iid: int, task: asyncio.Task) -> None:
        """Drop the pending entry of iid only if it still belongs to task (a newer read may own it)."""
        if self._fast_pending.get(iid) is task:
            del self._fast_pending[iid]

    def _fast_done(self, iid: int, task: asyncio.Task) -> None:
        self._fast_tasks.discard(task)
        self._fast_unpend(iid, task)

    async def _fast_read(self, iid: int) -> None:
        await asyncio.sleep(self._fast_read_s)
        # Clear pending before the read: an event during the read must schedule a new read.
        self._fast_unpend(iid, asyncio.current_task())
        try:
            await self._read_item(iid)
            self.fast_reads += 1
        except DirectorDown:
            pass  # the poll loop covers it on its next pass
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a read error must not end the task silently
            self.poll_errors += 1

    async def _poll_loop(self) -> None:
        """Poll driver variables every poll_s seconds. Never raises."""
        while True:
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except DirectorDown:
                pass
            except Exception as exc:  # noqa: BLE001 - keep the poller alive whatever happens
                self.poll_errors += 1
                log.debug("variable poll error: %s", type(exc).__name__)
            await asyncio.sleep(self._poll_s)

    # ---- Loki event-history sink (0.1.8) -------------------------------------------

    def _loki_enqueue(self, event: dict) -> None:
        """Queue one event for Loki. Never raises, never blocks; drops the oldest when full."""
        if not self._loki_push_url:
            return
        try:
            key = (event["item"], event["var"])
            record = {"ts": time.time_ns(), "item": event["item"], "var": event["var"],
                      "value": event["value"]}
            if key in self._last_values:
                record["old"] = self._last_values[key]
            if len(self._last_values) < LOKI_LAST_VALUES_MAX or key in self._last_values:
                self._last_values[key] = event["value"]
            if self._loki_queue.full():
                try:
                    self._loki_queue.get_nowait()
                    self.events_dropped += 1
                except asyncio.QueueEmpty:
                    pass
            self._loki_queue.put_nowait(record)
        except Exception:  # noqa: BLE001 - the sink must never break event handling
            pass

    def _loki_item_info(self, item_id: int) -> tuple[str, str, str]:
        """(name, room, category) from the items cache; unknown id gives item-<id>."""
        cached = self._items_cache[1] if self._items_cache else []
        for it in cached:
            if it["id"] == item_id:
                room = it.get("room")
                room = "none" if room in (None, "", 0) else str(room)
                cat = str(it.get("category") or it.get("type") or "unknown")
                return str(it.get("name") or f"item-{item_id}"), room, cat
        return f"item-{item_id}", "none", "unknown"

    def _loki_payload(self, records: list[dict]) -> bytes:
        streams: dict[tuple[str, str], list[list[str]]] = {}
        for r in records:
            name, room, cat = self._loki_item_info(r["item"])
            body = {"item": r["item"], "name": name, "var": r["var"], "value": r["value"]}
            if "old" in r:
                body["old"] = r["old"]
            try:
                line = json.dumps(body, separators=(",", ":"), default=str)
            except (TypeError, ValueError):
                continue
            key = (_label_value(room, "none"), _label_value(cat, "unknown"))
            streams.setdefault(key, []).append([str(r["ts"]), line])
        out = [{"stream": {"job": "control4-events", "room": room, "category": cat},
                "values": sorted(vals, key=lambda v: int(v[0]))}
               for (room, cat), vals in streams.items()]
        return json.dumps({"streams": out}).encode()

    async def _loki_push(self, payload: bytes) -> str:
        """POST one batch. Returns "ok", "retry" (transient) or "drop" (rejected, do not resend)."""
        if self._loki_session is None:
            self._loki_session = self._loki_session_factory()
        try:
            async with self._loki_session.post(
                self._loki_push_url, data=payload, headers={"Content-Type": "application/json"}
            ) as resp:
                status = resp.status
                await resp.read()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._loki_note_failure(type(exc).__name__)
            return "retry"
        if 200 <= status < 300:
            return "ok"
        self._loki_note_failure(f"HTTP {status}")
        return "retry" if status == 429 or status >= 500 else "drop"

    def _loki_note_failure(self, reason: str) -> None:
        self.push_errors += 1
        self.last_push_ok = False
        if not self._loki_failing:
            self._loki_failing = True
            log.warning("loki push failing (%s), retrying with backoff", reason)

    async def _loki_loop(self) -> None:
        """Batch queued events (2 s or 500 records) and push them to Loki. Never raises."""
        delay = self._loki_retry_start_s
        batch: list[dict] = []
        while True:
            try:
                if not batch:
                    batch.append(await self._loki_queue.get())
                    deadline = time.monotonic() + self._loki_flush_s
                    while len(batch) < self._loki_batch_max:
                        left = deadline - time.monotonic()
                        if left <= 0:
                            break
                        try:
                            batch.append(await asyncio.wait_for(self._loki_queue.get(), left))
                        except asyncio.TimeoutError:
                            break
                    try:  # refresh names with the normal TTL; a Director hiccup is ignored
                        await self.get_items(relogin=False)
                    except Exception:  # noqa: BLE001
                        pass
                result = await self._loki_push(self._loki_payload(batch))
                if result == "retry":
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, self._loki_retry_max_s)
                    continue
                if result == "ok":
                    self.events_pushed += len(batch)
                    self.last_push_ok = True
                    if self._loki_failing:
                        self._loki_failing = False
                        log.info("loki push recovered")
                else:
                    self.events_dropped += len(batch)
                delay = self._loki_retry_start_s
                batch = []
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - keep the sink alive whatever happens
                log.debug("loki loop error: %s", type(exc).__name__)
                batch = []
                await asyncio.sleep(1.0)

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)

    async def _login_with_backoff(self) -> None:
        delay = 5.0
        while True:
            try:
                await self.login()
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.director_ok = False
                log.warning("login failed (%s), retry in %.0fs", type(exc).__name__, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 300.0)

    async def _supervisor(self) -> None:
        await self._login_with_backoff()
        while True:
            await asyncio.sleep(self._refresh_s)
            await self._login_with_backoff()

    async def start(self) -> None:
        self._tasks.append(asyncio.create_task(self._supervisor()))
        self._tasks.append(asyncio.create_task(self._ws_watchdog()))
        if self._poll_s > 0:
            self._tasks.append(asyncio.create_task(self._poll_loop()))
            log.info("variable poller on (every %.0fs)", self._poll_s)
        if self.loki_enabled:
            self._tasks.append(asyncio.create_task(self._loki_loop()))
            log.info("loki event sink on (job=control4-events)")

    async def stop(self) -> None:
        # First: no new fast read from here on, so the task list below is complete.
        self._stopping = True
        pending = self._tasks + list(self._fast_tasks)
        for t in pending:
            t.cancel()
        for t in pending:
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        if self.websocket is not None:
            try:
                await self.websocket.sio_disconnect()
            except Exception:
                pass
        if self._loki_session is not None:
            await self._loki_session.close()
        if self._session is not None:
            await self._session.close()

    def token_age_s(self) -> int:
        return 0 if self.token_time is None else int(time.monotonic() - self.token_time)

    # ---- director calls ------------------------------------------------------------

    async def _call(self, fn: Callable[[Any], Any], relogin: bool = True) -> Any:
        """Run fn(director); on an auth error log in again once and retry."""
        if self.director is None:
            raise DirectorDown("not logged in")
        seen_gen = self._token_gen
        try:
            result = await fn(self.director)
            self.director_ok = True
            return result
        except Exception as exc:
            if _is_auth_error(exc):
                if not relogin:
                    self.director_ok = False
                    raise
                log.info("director rejected token, refreshing")
                try:
                    token = await self._refresh_token(seen_gen)
                except Exception as login_exc:
                    self.director_ok = False
                    raise DirectorDown("re-login failed") from login_exc
                if token is not None:
                    await self._connect_websocket(token)
                try:
                    result = await fn(self.director)
                except Exception as retry_exc:
                    if _is_auth_error(retry_exc):
                        self.director_ok = False
                    raise
                self.director_ok = True
                return result
            if isinstance(exc, (aiohttp.ClientError, asyncio.TimeoutError, OSError)):
                self.director_ok = False
                raise DirectorDown(type(exc).__name__) from exc
            raise

    async def get_items(self, relogin: bool = True) -> list[dict]:
        now = time.monotonic()
        if self._items_cache and now - self._items_cache[0] < ITEMS_TTL_S:
            return self._items_cache[1]
        try:
            raw = await self._call(lambda d: d.get_all_item_info(), relogin=relogin)
            items = [normalize_item(r) for r in raw]
        except Exception:
            self.director_ok = False
            raise
        self._poll_ids = [int(r["id"]) for r in raw if _is_driver(r)]
        self._poll_id_set = set(self._poll_ids)
        self._parent_of = {
            it["id"]: int(it["parent"]) for it in items if str(it.get("parent") or "").isdigit()
        }
        self._items_cache = (now, items)
        return items

    async def _category_ids(self, category: str) -> set[int]:
        now = time.monotonic()
        cached = self._cat_cache.get(category)
        if cached and now - cached[0] < ITEMS_TTL_S:
            return cached[1]
        raw = await self._call(lambda d: d.get_all_items_by_category(category))
        ids = {int(r["id"]) for r in raw if "id" in r}
        self._cat_cache[category] = (now, ids)
        return ids

    async def list_items(self, category: str = "", search: str = "") -> list[dict]:
        items = await self.get_items()
        if category:
            ids = await self._category_ids(category)
            items = [i for i in items if i["id"] in ids]
        if search:
            s = search.lower()
            items = [i for i in items if s in str(i["name"]).lower() or s in str(i["type"]).lower()]
        return items

    async def get_item(self, item_id: int) -> dict | None:
        for item in await self.get_items():
            if item["id"] == item_id:
                return item
        return None

    async def get_variables(self, item_id: int, names: list[str]) -> list[dict]:
        if names:
            uri = f"/api/v1/items/{item_id}/variables?varnames={quote(','.join(names), safe=',')}"
            text = await self._call(lambda d: d.send_get_request(uri))
            data = json.loads(text)
        else:
            data = await self._call(lambda d: d.get_item_variables(item_id))
        return [{"name": v.get("varName", v.get("name")), "value": _undef(v.get("value"))} for v in data]

    async def send_command(self, item_id: int, command: str, params: dict) -> Any:
        uri = f"/api/v1/items/{item_id}/commands"
        text = await self._call(lambda d: d.send_post_request(uri, command, params))
        try:
            return json.loads(text) if text else None
        except ValueError:
            return text


def _cert_fingerprint(value: str) -> aiohttp.Fingerprint | None:
    """Empty = no pin. A value that is not a SHA-256 fingerprint stops the start: never run unpinned by typo."""
    value = value.strip()
    if not value:
        return None
    try:
        return aiohttp.Fingerprint(bytes.fromhex(value.replace(":", "")))
    except ValueError:
        raise RuntimeError("C4_DIRECTOR_CERT_SHA256 must be 64 hex digits (colons allowed)") from None


def _without_auto_reconnect(websocket_class: type) -> type:
    """pyControl4's websocket with socket.io's auto-reconnect off, for a pinned Director.

    On a drop engineio closes the pinned HTTP session. socket.io's own reconnect then opens a
    default session, with no pin, and sends it the Director token. _ws_watchdog reconnects
    through sio_connect instead, which uses the pinned connector. sio_connect makes a new
    client and connects it in one call, so the setting goes on when the client is assigned.
    """
    class PinnedWebsocket(websocket_class):
        @property
        def _sio(self) -> Any:
            return self._client

        @_sio.setter
        def _sio(self, client: Any) -> None:
            if client is not None:
                client.reconnection = False
            self._client = client

    return PinnedWebsocket


def _loki_push_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    if LOKI_PUSH_PATH in url:
        return url
    return url.rstrip("/") + LOKI_PUSH_PATH


def _label_value(value: str, default: str) -> str:
    """Keep label values short and plain (no quotes, newlines or control characters)."""
    out = LABEL_BAD_RE.sub("_", str(value))[:60].strip()
    return out or default


def _undef(value: Any) -> Any:
    return None if value == "Undefined" else value


def _same(a: Any, b: Any) -> bool:
    """Equal and of the same type (so 1 and True count as a change)."""
    return type(a) is type(b) and a == b


def _is_driver(raw: dict) -> bool:
    """An installed driver (*.c4z); the built-in *.c4i proxies are not polled."""
    return str(raw.get("filename") or "").lower().endswith(".c4z")


def normalize_item(raw: dict) -> dict:
    """Keep every item, including drivers with no proxy or variables."""
    out = {
        "id": int(raw["id"]),
        "name": raw.get("name", ""),
        "type": raw.get("typeName") or raw.get("type"),
        "parent": raw.get("parentId", raw.get("parent")),
    }
    room = raw.get("roomName") or raw.get("room") or raw.get("roomId")
    if room not in (None, "", 0):
        out["room"] = room
    return out


def _truncate_payload(payload: Any, limit: int = 200) -> str:
    try:
        text = repr(payload)
    except Exception:
        text = f"<{type(payload).__name__}>"
    if len(text) > limit:
        return text[: limit - 3] + "..."
    return text


def parse_event(device_id: int, message: Any) -> list[dict]:
    """Turn a Director websocket message into {"item","var","value"} events.

    The payload shape is not documented by pyControl4, so accept the forms seen in the
    wild: data as {name: value}, as {"varName"/"varname": n, "value": v}, or a list of those.
    Unknown or malformed payloads are ignored and logged at DEBUG.
    """
    payload = message
    if isinstance(payload, (bytes, bytearray)):
        try:
            payload = payload.decode("utf-8")
        except UnicodeDecodeError:
            log.debug("unparseable websocket payload for item %s: %s", device_id, _truncate_payload(message))
            return []
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            log.debug("unparseable websocket payload for item %s: %s", device_id, _truncate_payload(message))
            return []

    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        data = payload.get("data", payload)
        if isinstance(data, list):
            rows = data
        elif isinstance(data, dict):
            rows = [data]
        else:
            log.debug("unparseable websocket payload for item %s: %s", device_id, _truncate_payload(message))
            return []
    else:
        log.debug("unparseable websocket payload for item %s: %s", device_id, _truncate_payload(message))
        return []

    events: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if any(k in row for k in ("varName", "varname", "name")):
            name = row.get("varName") or row.get("varname") or row.get("name")
            if isinstance(name, str) and name and "value" in row:
                events.append({"item": device_id, "var": name, "value": _undef(row["value"])})
            continue
        for k, v in row.items():
            if not isinstance(k, str) or k in ("iddevice", "evtName", "idroom") or isinstance(v, (dict, list)):
                continue
            events.append({"item": device_id, "var": k, "value": _undef(v)})

    if not events:
        log.debug("unparseable websocket payload for item %s: %s", device_id, _truncate_payload(message))
    return events


# ---- HTTP layer -------------------------------------------------------------------

BRIDGE = web.AppKey("bridge", Bridge)
CFG = web.AppKey("cfg", dict)


def _token_ok(request: web.Request, allow_query: bool) -> bool:
    expected = request.app[CFG]["token"]
    supplied = ""
    header = request.headers.get("Authorization", "")
    if header.lower().startswith("bearer "):
        supplied = header[7:].strip()
    elif allow_query:
        supplied = request.query.get("token", "")
    return bool(supplied) and hmac.compare_digest(supplied.encode(), expected.encode())


@web.middleware
async def auth_middleware(request: web.Request, handler):
    if request.path == "/healthz":
        return await handler(request)
    if not _token_ok(request, allow_query=request.path == "/ws"):
        return web.json_response({"error": "unauthorized"}, status=401)
    return await handler(request)


@web.middleware
async def error_middleware(request: web.Request, handler):
    try:
        return await handler(request)
    except DirectorDown as exc:
        return web.json_response({"error": f"director unavailable: {exc}"}, status=503)
    except web.HTTPException:
        raise
    except Exception as exc:
        log.warning("request failed: %s %s", request.path, type(exc).__name__)
        return web.json_response({"error": "director request failed"}, status=502)


def _item_id(request: web.Request) -> int:
    try:
        return int(request.match_info["id"])
    except ValueError:
        raise web.HTTPBadRequest(text=json.dumps({"error": "bad item id"}), content_type="application/json")


async def healthz(request: web.Request) -> web.Response:
    bridge = request.app[BRIDGE]
    ok = bridge.director is not None and bridge.director_ok
    # ok/status follow the Director only; the websocket flag is informational so a
    # websocket outage does not mark REST as down.
    body = {
        "ok": ok,
        "director": ok,
        "websocket": bridge.websocket_up(),
        "ws_reconnects": bridge.ws_reconnects,
        "token_age_s": bridge.token_age_s(),
    }
    if bridge.loki_enabled:
        body["loki"] = bridge.loki_stats()
    if bridge._poll_s > 0:
        body["poll"] = {"cycles": bridge.poll_cycles, "events": bridge.poll_events,
                        "errors": bridge.poll_errors, "items": len(bridge._poll_ids)}
    return web.json_response(body, status=200 if ok else 503)


async def items(request: web.Request) -> web.Response:
    category = request.query.get("category", "")
    # The category is put into the Director URL path, so only plain names get through
    # (blocks "../items/5/commands" and query-string smuggling).
    if category and not CATEGORY_RE.match(category):
        return web.json_response({"error": "bad category"}, status=400)
    result = await request.app[BRIDGE].list_items(category, request.query.get("search", ""))
    return web.json_response(result)


async def item(request: web.Request) -> web.Response:
    found = await request.app[BRIDGE].get_item(_item_id(request))
    if found is None:
        return web.json_response({"error": "not found"}, status=404)
    return web.json_response(found)


async def variables(request: web.Request) -> web.Response:
    names = [n for n in request.query.get("names", "").split(",") if n]
    if any(not NAME_RE.match(n) for n in names):
        return web.json_response({"error": "bad variable name"}, status=400)
    result = await request.app[BRIDGE].get_variables(_item_id(request), names)
    return web.json_response(result)


async def _write_item_allowed(bridge: "Bridge", cfg: dict, item_id: int) -> bool:
    if item_id in cfg.get("write_items", frozenset()):
        return True
    for category in cfg.get("write_categories", ("lights",)):
        if item_id in await bridge._category_ids(category):
            return True
    return False


def _csv(value: str) -> list[str]:
    return [p.strip() for p in value.split(",") if p.strip()]


# 0.1.7: every write attempt is logged (who, which item by name, command, params, outcome)
# so a light that changes by itself can be traced. This existed before only as a token-refresh
# heartbeat: on 2026-12-02 the Laundry dimmer was set to 35% and 30% by an unknown caller and
# nothing recorded it. Credentials and tokens are never logged.
def _caller(request: web.Request) -> str:
    peer = request.headers.get("X-Forwarded-For") or request.remote or "?"
    client = request.headers.get("X-Client") or request.headers.get("User-Agent") or ""
    client = client.strip().replace('"', "")[:60]
    return f"{peer} ua={client}" if client else str(peer)


async def command(request: web.Request) -> web.Response:
    caller = _caller(request)
    item_id = _item_id(request)
    cfg = request.app[CFG]

    async def _log(ok: bool, outcome: str, sent: str = "", params_logged: Any = None) -> None:
        """One line per write attempt. Never raises: logging must not break a command."""
        try:
            name = ""
            try:
                item = await request.app[BRIDGE].get_item(item_id)
            except Exception:  # noqa: BLE001 - a Director hiccup must not hide the attempt
                item = None
            if item:
                name = " ".join(str(part) for part in (item.get("room"), item.get("name"))
                                if part not in (None, "", 0))
            log.info("write ok=%s item=%s name=%r command=%s params=%s outcome=%s caller=%s",
                     ok, item_id, name, sent, _truncate_payload(params_logged, 120), outcome, caller)
        except Exception:  # noqa: BLE001
            pass

    if not cfg["write"]:
        await _log(False, "writes disabled (C4_BRIDGE_WRITE=0)")
        return web.json_response({"error": "writes disabled (C4_BRIDGE_WRITE=0)"}, status=403)
    try:
        body = await request.json()
    except ValueError:
        await _log(False, "invalid JSON")
        return web.json_response({"error": "invalid JSON"}, status=400)
    cmd = body.get("command") if isinstance(body, dict) else None
    params = (body.get("params") if isinstance(body, dict) else None) or {}
    if not isinstance(cmd, str) or not cmd or not isinstance(params, dict):
        await _log(False, "need command (string) and params (object)", str(cmd)[:40], params)
        return web.json_response({"error": "need command (string) and params (object)"}, status=400)
    # 0.1.6: an exact, per-item driver command (C4_BRIDGE_ITEM_COMMANDS). Only that item, only those
    # names, case as written; params must be simple name -> scalar pairs.
    if cmd in cfg.get("item_commands", {}).get(item_id, frozenset()):
        if not all(isinstance(k, str) and NAME_RE.match(k) and isinstance(v, (str, int, float))
                   and not isinstance(v, bool) for k, v in params.items()):
            await _log(False, "params must be name -> string/number", cmd, params)
            return web.json_response({"error": "params must be name -> string/number"}, status=400)
        result = await request.app[BRIDGE].send_command(item_id, cmd, params)
        await _log(True, "item command sent", cmd, params)
        return web.json_response({"ok": True, "result": result})
    if not NAME_RE.match(cmd) or cmd.upper() not in cfg.get("write_commands", DEFAULT_WRITE_COMMANDS):
        await _log(False, f"command not allowed: {cmd[:40]}", cmd, params)
        return web.json_response({"error": f"command not allowed: {cmd[:40]}"}, status=403)
    if not await _write_item_allowed(request.app[BRIDGE], cfg, item_id):
        await _log(False, "item not allowed for writes", cmd, params)
        return web.json_response({"error": f"item {item_id} not allowed for writes"}, status=403)
    result = await request.app[BRIDGE].send_command(item_id, cmd.upper(), params)
    await _log(True, "sent", cmd.upper(), params)
    return web.json_response({"ok": True, "result": result})


async def ws_handler(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse(heartbeat=30)
    await ws.prepare(request)
    bridge = request.app[BRIDGE]
    q = bridge.subscribe()
    try:
        while not ws.closed:
            try:
                line = await asyncio.wait_for(q.get(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            await ws.send_str(line)
    except (ConnectionResetError, asyncio.CancelledError):
        pass
    finally:
        bridge.unsubscribe(q)
    return ws


def create_app(cfg: dict, bridge: Bridge | None = None, autostart: bool = True) -> web.Application:
    if not cfg.get("token"):
        raise RuntimeError("C4_BRIDGE_TOKEN is required")
    app = web.Application(middlewares=[auth_middleware, error_middleware])
    app[CFG] = cfg
    if bridge is None:
        if not str(cfg.get("host") or "").strip():
            # Fail loudly instead of starting a bridge whose every connect raises InvalidUrlClientError.
            raise RuntimeError("C4_HOST is required")
        bridge = Bridge(
            cfg["username"], cfg["password"], cfg["host"].strip(),
            loki_url=cfg.get("loki_url", ""), loki_events=cfg.get("loki_events", True),
            poll_s=cfg.get("poll_s", POLL_S),
            poll_skip_vars=cfg.get("poll_skip_vars", POLL_SKIP_VARS),
            poll_value_max=cfg.get("poll_value_max", POLL_VALUE_MAX),
            director_cert_sha256=cfg.get("director_cert_sha256", ""),
        )
    app[BRIDGE] = bridge
    app.router.add_get("/healthz", healthz)
    app.router.add_get("/items", items)
    app.router.add_get("/items/{id}", item)
    app.router.add_get("/items/{id}/variables", variables)
    app.router.add_post("/items/{id}/command", command)
    app.router.add_get("/ws", ws_handler)

    async def on_start(a: web.Application) -> None:
        if autostart:
            await a[BRIDGE].start()

    async def on_stop(a: web.Application) -> None:
        await a[BRIDGE].stop()

    app.on_startup.append(on_start)
    app.on_cleanup.append(on_stop)
    return app


def _item_commands(value: str) -> dict[int, frozenset[str]]:
    """Parse "id=Command A|Command B;id2=Command C". Bad ids or names are dropped."""
    out: dict[int, frozenset[str]] = {}
    for entry in value.split(";"):
        item, _, names = entry.partition("=")
        item = item.strip()
        if not item.isdigit():
            continue
        ok = frozenset(n.strip() for n in names.split("|") if ITEM_CMD_RE.match(n.strip()))
        if ok:
            out[int(item)] = out.get(int(item), frozenset()) | ok
    return out


def _env_float(name: str, default: float) -> float:
    try:
        return max(0.0, float(os.environ.get(name, "").strip() or default))
    except ValueError:
        return default


def cfg_from_env() -> dict:
    return {
        "poll_s": _env_float("C4_POLL_S", POLL_S),
        "poll_skip_vars": frozenset(_csv(os.environ.get("C4_POLL_SKIP_VARS", ""))) or POLL_SKIP_VARS,
        "poll_value_max": int(_env_float("C4_POLL_VALUE_MAX", POLL_VALUE_MAX)) or POLL_VALUE_MAX,
        "item_commands": _item_commands(os.environ.get("C4_BRIDGE_ITEM_COMMANDS", "")),
        "username": os.environ.get("C4_USERNAME", ""),
        "password": os.environ.get("C4_PASSWORD", ""),
        "host": os.environ.get("C4_HOST", "").strip() or C4_HOST_DEFAULT,
        "token": os.environ.get("C4_BRIDGE_TOKEN", ""),
        "director_cert_sha256": os.environ.get("C4_DIRECTOR_CERT_SHA256", ""),
        "loki_url": os.environ.get("LOKI_URL", "").strip(),
        "loki_events": os.environ.get("LOKI_EVENTS", "1").strip() != "0",
        "write": os.environ.get("C4_BRIDGE_WRITE", "0").strip() == "1",
        "write_categories": tuple(
            c for c in _csv(os.environ.get("C4_BRIDGE_WRITE_CATEGORIES", "lights")) if CATEGORY_RE.match(c)
        ),
        "write_items": frozenset(
            int(i) for i in _csv(os.environ.get("C4_BRIDGE_WRITE_ITEMS", "")) if i.isdigit()
        ),
        "write_commands": frozenset(
            c.upper() for c in _csv(os.environ.get("C4_BRIDGE_WRITE_COMMANDS", ""))
        ) or DEFAULT_WRITE_COMMANDS,
    }


def configure_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # pyControl4 2.0.2 uses the vendored socketio_v4 / engineio_v3 packages, whose loggers are named
    # socketio_v4.* and engineio_v3.* (not socketio.*), so quiet those parents.
    for name in ("socketio", "engineio", "socketio_v4", "engineio_v3"):
        logging.getLogger(name).setLevel(logging.WARNING)


def main() -> None:
    configure_logging()
    cfg = cfg_from_env()
    log.info("c4-bridge %s starting (loki sink %s)", VERSION, "on" if cfg["loki_url"] and cfg["loki_events"] else "off")
    app = create_app(cfg)
    web.run_app(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8792")), access_log=None)


if __name__ == "__main__":
    main()
