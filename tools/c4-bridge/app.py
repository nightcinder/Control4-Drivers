#!/usr/bin/env python3
"""Control4 Director bridge: REST + websocket front end over pyControl4 (2.0.2).

Read-first. Commands on `/items/{id}/command` are blocked with 403 unless C4_BRIDGE_WRITE=1, and
even then only allowlisted commands reach allowlisted items (default: light commands to the
Director's "lights" category). `/house` writes (when C4_HOUSE_CONFIG is set) are governed by
C4_HOUSE_CONFIG plus C4_BRIDGE_WRITE=1, so configured door, lock, stepper and driver-page
commands work there even though they are refused on `/items/{id}/command`.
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
0.2.0: generic House API for clients that render rooms and driver web pages without exposing
     the raw /items or /ws routes. New optional env vars:
     C4_BRIDGE_HELIX_TOKEN: separate bearer token allowed only on /house and /house/*.
       Refused with 403 on /items* and /ws. Must differ from C4_BRIDGE_TOKEN.
     C4_HOUSE_CONFIG: path to a JSON room/tile/page map file. Unset or blank leaves /house*
       disabled (404). Validated strictly at startup (unique IDs, safe /driver/<dir>/<file>.html
       paths, compiled command allowlist regexes).
     DLS2_URL, DLS2_TOKEN: optional room-hold service for reading room control status and
       releasing holds (GET /holds, POST /holds/<room>/release). Best-effort on reads.
     Routes: GET /house, GET /house/ws, POST /house/tiles/{id}, GET /house/pages/{id},
     POST /house/pages/{id}/command. Every write logs auth role and X-authentik-username if set.
0.2.1: poller outage fix. If the Director stops answering after an earlier item read succeeded,
     poll_once probes the Director directly; a failed probe clears director_ok and ends the
     pass with DirectorDown instead of waiting for every remaining item's timeout.
aiohttp access logging is off because /ws and /house/ws accept ?token= in the query string.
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

VERSION = "0.2.1"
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
HOUSE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
HOUSE_READ_TIMEOUT_S = 10.0
HOUSE_ONLINE_TRUE = frozenset({"1", "true", "online", "yes", "connected"})
HOUSE_ON_TRUE = frozenset({"1", "true", "on", "yes"})
HOUSE_ON_FALSE = frozenset({"0", "false", "off", "no"})


def _valid_house_id(val: Any) -> bool:
    return isinstance(val, str) and bool(HOUSE_ID_RE.match(val)) and val not in (".", "..") and ".." not in val
WEB_PATH_RE = re.compile(r"^/driver/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\.html$")
LEVEL_KINDS = frozenset({"warm_lamp", "neutral_lamp", "curtain"})
DOOR_KINDS = frozenset({"door", "lock"})
HOUSE_READ_CONCURRENCY = 8
HOUSE_WS_DEBOUNCE_S = 0.15
HOUSE_WS_CHECK_S = 10.0
HOUSE_WS_HOLDS_REFRESH_S = 15.0
DRIVER_PAGE_MAX_BYTES = 512 * 1024
DRIVER_PAGE_TIMEOUT_S = 10.0
DLS2_TIMEOUT_S = 2.0
DEFAULT_WRITE_COMMANDS = frozenset({
    "ON", "OFF", "TOGGLE", "SET_LEVEL", "RAMP_TO_LEVEL",
    "SET_BRIGHTNESS_TARGET", "SET_COLOR_TARGET",
})


class DriverPageError(Exception):
    """Raised when fetching a driver web page from the Director fails."""

    def __init__(self, status: int, message: str = "") -> None:
        super().__init__(message or f"HTTP {status}")
        self.status = status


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
        self._house_subscribers: set[asyncio.Queue] = set()
        self._house_watched_vars: frozenset[tuple[int, str]] = frozenset()
        self._house_var_values: dict[tuple[int, str], str] = {}
        self._house_var_seen: set[int] = set()
        self._house_ws_clock = 0
        self._house_ws_seen_at: dict[tuple[int, str], int] = {}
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

    def set_house_watched_vars(self, pairs: frozenset[tuple[int, str]]) -> None:
        """Register (item_id, var_name) pairs forwarded untruncated to /house/ws subscribers."""
        self._house_watched_vars = pairs

    def subscribe_house(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self._house_subscribers.add(q)
        return q

    def unsubscribe_house(self, q: asyncio.Queue) -> None:
        self._house_subscribers.discard(q)

    def _emit_house(self, msg: dict) -> None:
        if not self._house_subscribers:
            return
        try:
            line = json.dumps(msg)
        except (TypeError, ValueError):
            return
        for q in list(self._house_subscribers):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(line)

    def _note_house_var(self, item_id: int, var_name: str, value: Any, emit_on_first: bool = True) -> None:
        if (item_id, var_name) not in self._house_watched_vars:
            return
        val_str = _as_var_string(value)
        key = (item_id, var_name)
        had = key in self._house_var_values
        changed = (not had) or (self._house_var_values[key] != val_str)
        self._house_var_values[key] = val_str
        if changed:
            self._house_ws_clock += 1
            self._house_ws_seen_at[key] = self._house_ws_clock
        if changed and (had or emit_on_first):
            self._emit_house({"type": "page_var", "item": item_id, "var": var_name, "value": val_str})

    def notify_house_changed(self) -> None:
        """Ask all connected /house/ws clients to push a fresh snapshot (e.g. after hold release)."""
        self._emit_house({"type": "refresh"})

    async def _on_event(self, device_id: int, message: Any) -> None:
        try:
            for event in parse_event(device_id, message):
                # 0.2.0: forward untruncated page variables to /house/ws before poll filtering/cutting.
                if (device_id, event["var"]) in self._house_watched_vars:
                    self._house_ws_clock += 1
                    self._house_ws_seen_at[(device_id, event["var"])] = self._house_ws_clock
                    self._note_house_var(device_id, event["var"], event["value"], emit_on_first=True)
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
        ok_count = 0
        first_down: DirectorDown | None = None
        for iid in ids:
            try:
                emitted += await self._read_item(iid)
                ok_count += 1
            except DirectorDown as exc:
                self.poll_errors += 1
                if first_down is None:
                    first_down = exc
                # A failed item can be that item alone. Probe the Director directly (not through
                # the items cache): if it fails too, the Director is down, so end the pass
                # instead of waiting for each remaining item's timeout.
                try:
                    await self._call(lambda d: d.get_all_item_info())
                except asyncio.CancelledError:
                    raise
                except Exception as probe_exc:
                    self.director_ok = False
                    raise first_down from probe_exc
                continue
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one bad item must not stop the pass
                self.poll_errors += 1
                continue
        if ids and ok_count == 0 and first_down is not None:
            self.director_ok = False
            raise first_down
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
            house_clock0 = self._house_ws_clock
            rows = await self._call(lambda d, i=iid: d.get_item_variables(i), mark_down=False)
            first = iid not in self._poll_seen
            self._poll_seen.add(iid)
            house_first = iid not in self._house_var_seen
            self._house_var_seen.add(iid)
            emitted = 0
            for row in rows:
                name = row.get("varName", row.get("name"))
                if not isinstance(name, str) or not name:
                    continue
                value = _undef(row.get("value"))
                # 0.2.0: forward full, unskipped page variables (e.g. UI_ART, long UI_STATE) to /house/ws.
                if self._house_ws_seen_at.get((iid, name), 0) <= house_clock0:
                    self._note_house_var(iid, name, value, emit_on_first=not house_first)
                if self._ws_seen_at.get((iid, name), 0) > clock0:
                    continue  # 0.1.11: a websocket value arrived during this call
                if name in self._poll_skip_vars:
                    continue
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

    async def _call(self, fn: Callable[[Any], Any], relogin: bool = True, mark_down: bool = True) -> Any:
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
                    elif isinstance(retry_exc, (aiohttp.ClientError, asyncio.TimeoutError, OSError)):
                        if mark_down:
                            self.director_ok = False
                        raise DirectorDown(type(retry_exc).__name__) from retry_exc
                    raise
                self.director_ok = True
                return result
            if isinstance(exc, (aiohttp.ClientError, asyncio.TimeoutError, OSError)):
                if mark_down:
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

    async def get_variables(self, item_id: int, names: list[str], mark_down: bool = True) -> list[dict]:
        if names:
            uri = f"/api/v1/items/{item_id}/variables?varnames={quote(','.join(names), safe=',')}"
            text = await self._call(lambda d: d.send_get_request(uri), mark_down=mark_down)
            data = json.loads(text)
        else:
            data = await self._call(lambda d: d.get_item_variables(item_id), mark_down=mark_down)
        return [{"name": v.get("varName", v.get("name")), "value": _undef(v.get("value"))} for v in data]

    async def send_command(self, item_id: int, command: str, params: dict, mark_down: bool = True) -> Any:
        uri = f"/api/v1/items/{item_id}/commands"
        text = await self._call(lambda d: d.send_post_request(uri, command, params), mark_down=mark_down)
        try:
            return json.loads(text) if text else None
        except ValueError:
            return text

    async def fetch_driver_page(self, web_path: str) -> str:
        """Fetch a driver's self-contained HTML page from the Director over the pinned session."""
        if not WEB_PATH_RE.match(web_path) or ".." in web_path:
            raise ValueError("invalid driver webPath")
        if self._session is None:
            self._session = self._session_factory()
        url = f"https://{self.host}{web_path}"
        timeout = aiohttp.ClientTimeout(total=DRIVER_PAGE_TIMEOUT_S)
        try:
            async with self._session.get(url, allow_redirects=False, timeout=timeout) as resp:
                if resp.status != 200:
                    raise DriverPageError(resp.status, f"driver page HTTP {resp.status}")
                buf = bytearray()
                async for chunk in resp.content.iter_chunked(16384):
                    buf.extend(chunk)
                    if len(buf) > DRIVER_PAGE_MAX_BYTES:
                        raise ValueError("driver page exceeds size limit")
                return buf.decode("utf-8", errors="replace")
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            raise DirectorDown(type(exc).__name__) from exc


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


# ---- House configuration and helpers (0.2.0) --------------------------------------


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_params(raw: Any, ctx: str) -> dict[str, str | int | float]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise RuntimeError(f"{ctx}: params must be an object")
    out: dict[str, str | int | float] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not NAME_RE.match(k):
            raise RuntimeError(f"{ctx}: bad param name {k!r}")
        if not isinstance(v, (str, int, float)) or isinstance(v, bool):
            raise RuntimeError(f"{ctx}: param {k!r} must be string or number")
        out[k] = v
    return out


def _validate_str_list(raw: Any, default: list[str], ctx: str) -> list[str]:
    if raw is None:
        return list(default)
    if not isinstance(raw, list) or not all(isinstance(x, str) and x for x in raw):
        raise RuntimeError(f"{ctx}: must be a list of non-empty strings")
    return list(raw)


def _opt_str(raw: dict, key: str, ctx: str) -> str | None:
    if key not in raw or raw[key] is None:
        return None
    val = raw[key]
    if not isinstance(val, str) or not val:
        raise RuntimeError(f"{ctx}: {key} must be a non-empty string")
    return val


def _opt_bool(raw: dict, key: str, default: bool, ctx: str) -> bool:
    if key not in raw or raw[key] is None:
        return default
    val = raw[key]
    if not isinstance(val, bool):
        raise RuntimeError(f"{ctx}: {key} must be a bool")
    return val


def _reject_unknown_keys(raw: dict, allowed: frozenset[str], ctx: str) -> None:
    unknown = set(raw.keys()) - allowed
    if unknown:
        raise RuntimeError(f"{ctx}: unknown field(s) {sorted(unknown)}")


_LEVEL_KEYS = frozenset({
    "id", "name", "type", "itemId", "levelKind", "dimmable", "levelVars",
    "onVar", "onlineVar", "command", "levelParam", "extraParams", "onCommand", "offCommand",
})
_STEPPER_KEYS = frozenset({
    "id", "name", "type", "itemId", "min", "max", "step", "unit", "valueVar",
    "coolValueVar", "modeVar", "coolModeValue", "noteVar", "notePrefix", "noteUnit",
    "command", "coolCommand", "valueParam", "onlineVar",
})
_DOOR_KEYS = frozenset({
    "id", "name", "type", "itemId", "stateItemId", "doorKind", "shutVar", "shutValues",
    "openCommand", "openParams", "closeCommand", "closeParams", "warnVar", "warnValues",
    "noteVar", "noteTemplate", "noteOnlyWhenWarn", "onlineVar",
})
_PAGE_KEYS = frozenset({
    "id", "name", "type", "itemId", "webPath", "allowedCommands", "variables",
    "noteVar", "noteJsonKey", "noteMap", "cameras",
})
_SCENE_KEYS = frozenset({
    "id", "name", "type", "itemId", "command", "roomParam", "sceneParam", "roomValue", "options",
})
_STATUS_KEYS = frozenset({
    "id", "name", "type", "itemId", "valueVar", "template", "text", "warnValues", "warning",
})
_ROOM_KEYS = frozenset({"id", "name", "wholeHouse", "dlsRoom", "tiles"})


def _validate_tile(raw: Any, seen_ids: set[str], room_id: str) -> dict:
    if not isinstance(raw, dict):
        raise RuntimeError(f"room {room_id}: tile must be an object")
    tid = raw.get("id")
    name = raw.get("name")
    ttype = raw.get("type")
    if not _valid_house_id(tid):
        raise RuntimeError(f"room {room_id}: invalid tile id {tid!r}")
    if tid in seen_ids:
        raise RuntimeError(f"duplicate house id {tid!r}")
    if not isinstance(name, str) or not name.strip():
        raise RuntimeError(f"tile {tid}: name is required")
    seen_ids.add(tid)
    ctx = f"tile {tid}"

    if ttype == "level":
        _reject_unknown_keys(raw, _LEVEL_KEYS, ctx)
        iid = raw.get("itemId")
        if not _is_int(iid) or iid <= 0:
            raise RuntimeError(f"{ctx}: itemId must be a positive int")
        kind = raw.get("levelKind", "warm_lamp")
        if kind not in LEVEL_KINDS:
            raise RuntimeError(f"{ctx}: invalid levelKind {kind!r}")
        dimmable = _opt_bool(raw, "dimmable", True, ctx)
        cmd = raw.get("command", "RAMP_TO_LEVEL")
        if not isinstance(cmd, str) or not ITEM_CMD_RE.match(cmd):
            raise RuntimeError(f"{ctx}: invalid command {cmd!r}")
        on_cmd = _opt_str(raw, "onCommand", ctx)
        off_cmd = _opt_str(raw, "offCommand", ctx)
        if on_cmd is not None and not ITEM_CMD_RE.match(on_cmd):
            raise RuntimeError(f"{ctx}: invalid onCommand")
        if off_cmd is not None and not ITEM_CMD_RE.match(off_cmd):
            raise RuntimeError(f"{ctx}: invalid offCommand")
        level_param = raw.get("levelParam", "LEVEL")
        if not isinstance(level_param, str) or not NAME_RE.match(level_param):
            raise RuntimeError(f"{ctx}: invalid levelParam")
        return {
            "id": tid,
            "name": name,
            "type": "level",
            "itemId": iid,
            "levelKind": kind,
            "dimmable": dimmable,
            "levelVars": _validate_str_list(raw.get("levelVars"), ["LIGHT_LEVEL", "Level"], f"{ctx}.levelVars"),
            "onVar": _opt_str(raw, "onVar", ctx),
            "onlineVar": _opt_str(raw, "onlineVar", ctx),
            "command": cmd,
            "levelParam": level_param,
            "extraParams": _validate_params(raw.get("extraParams"), f"{ctx}.extraParams"),
            "onCommand": on_cmd,
            "offCommand": off_cmd,
        }

    if ttype == "stepper":
        _reject_unknown_keys(raw, _STEPPER_KEYS, ctx)
        iid = raw.get("itemId")
        mn, mx = raw.get("min"), raw.get("max")
        step = raw.get("step", 1)
        if not _is_int(iid) or iid <= 0:
            raise RuntimeError(f"{ctx}: itemId must be a positive int")
        if not _is_int(mn) or not _is_int(mx) or mn > mx:
            raise RuntimeError(f"{ctx}: min/max must be ints with min <= max")
        if not _is_int(step) or step < 1:
            raise RuntimeError(f"{ctx}: step must be a positive int")
        cmd = raw.get("command")
        val_param = raw.get("valueParam")
        val_var = raw.get("valueVar")
        if not isinstance(cmd, str) or not ITEM_CMD_RE.match(cmd):
            raise RuntimeError(f"{ctx}: invalid command")
        if not isinstance(val_param, str) or not NAME_RE.match(val_param):
            raise RuntimeError(f"{ctx}: invalid valueParam")
        if not isinstance(val_var, str) or not val_var:
            raise RuntimeError(f"{ctx}: valueVar is required")
        cool_cmd = _opt_str(raw, "coolCommand", ctx)
        cool_val_var = _opt_str(raw, "coolValueVar", ctx)
        mode_var = _opt_str(raw, "modeVar", ctx)
        if cool_cmd is not None and not ITEM_CMD_RE.match(cool_cmd):
            raise RuntimeError(f"{ctx}: invalid coolCommand")
        if (cool_cmd is not None or cool_val_var is not None) and mode_var is None:
            raise RuntimeError(f"{ctx}: modeVar is required when coolCommand or coolValueVar is set")
        unit = raw.get("unit", "")
        if not isinstance(unit, str):
            raise RuntimeError(f"{ctx}: unit must be a string")
        note_prefix = raw.get("notePrefix", "Now ")
        if not isinstance(note_prefix, str):
            raise RuntimeError(f"{ctx}: notePrefix must be a string")
        note_unit = raw.get("noteUnit", "")
        if not isinstance(note_unit, str):
            raise RuntimeError(f"{ctx}: noteUnit must be a string")
        cool_mode_val = raw.get("coolModeValue", "Cool")
        if not isinstance(cool_mode_val, str) or not cool_mode_val:
            raise RuntimeError(f"{ctx}: coolModeValue must be a non-empty string")
        return {
            "id": tid,
            "name": name,
            "type": "stepper",
            "itemId": iid,
            "min": mn,
            "max": mx,
            "step": step,
            "unit": unit,
            "valueVar": val_var,
            "coolValueVar": cool_val_var,
            "modeVar": mode_var,
            "coolModeValue": cool_mode_val,
            "noteVar": _opt_str(raw, "noteVar", ctx),
            "notePrefix": note_prefix,
            "noteUnit": note_unit,
            "command": cmd,
            "coolCommand": cool_cmd,
            "valueParam": val_param,
            "onlineVar": _opt_str(raw, "onlineVar", ctx),
        }

    if ttype == "door":
        _reject_unknown_keys(raw, _DOOR_KEYS, ctx)
        iid = raw.get("itemId")
        siid = raw.get("stateItemId", iid)
        if not _is_int(iid) or iid <= 0 or not _is_int(siid) or siid <= 0:
            raise RuntimeError(f"{ctx}: itemId/stateItemId must be positive ints")
        dkind = raw.get("doorKind", "door")
        if dkind not in DOOR_KINDS:
            raise RuntimeError(f"{ctx}: invalid doorKind {dkind!r}")
        shut_var = raw.get("shutVar")
        if not isinstance(shut_var, str) or not shut_var:
            raise RuntimeError(f"{ctx}: shutVar is required")
        open_cmd = raw.get("openCommand")
        close_cmd = raw.get("closeCommand")
        if not isinstance(open_cmd, str) or not ITEM_CMD_RE.match(open_cmd):
            raise RuntimeError(f"{ctx}: invalid openCommand")
        if not isinstance(close_cmd, str) or not ITEM_CMD_RE.match(close_cmd):
            raise RuntimeError(f"{ctx}: invalid closeCommand")
        shut_values = _validate_str_list(raw.get("shutValues"), ["Closed", "locked"], f"{ctx}.shutValues")
        warn_values = _validate_str_list(raw.get("warnValues"), [], f"{ctx}.warnValues")
        return {
            "id": tid,
            "name": name,
            "type": "door",
            "itemId": iid,
            "stateItemId": siid,
            "doorKind": dkind,
            "shutVar": shut_var,
            "shutValues": frozenset(v.strip().lower() for v in shut_values),
            "openCommand": open_cmd,
            "openParams": _validate_params(raw.get("openParams"), f"{ctx}.openParams"),
            "closeCommand": close_cmd,
            "closeParams": _validate_params(raw.get("closeParams"), f"{ctx}.closeParams"),
            "warnVar": _opt_str(raw, "warnVar", ctx),
            "warnValues": frozenset(v.strip().lower() for v in warn_values),
            "noteVar": _opt_str(raw, "noteVar", ctx),
            "noteTemplate": _opt_str(raw, "noteTemplate", ctx),
            "noteOnlyWhenWarn": _opt_bool(raw, "noteOnlyWhenWarn", False, ctx),
            "onlineVar": _opt_str(raw, "onlineVar", ctx),
        }

    if ttype == "page":
        _reject_unknown_keys(raw, _PAGE_KEYS, ctx)
        iid = raw.get("itemId")
        if iid is not None and (not _is_int(iid) or iid <= 0):
            raise RuntimeError(f"{ctx}: itemId must be a positive int")
        web_path = _opt_str(raw, "webPath", ctx)
        if web_path is not None and (not WEB_PATH_RE.match(web_path) or ".." in web_path):
            raise RuntimeError(f"{ctx}: invalid webPath {web_path!r}")
        patterns = _validate_str_list(raw.get("allowedCommands"), [], f"{ctx}.allowedCommands")
        compiled: list[re.Pattern[str]] = []
        for pat in patterns:
            try:
                compiled.append(re.compile(pat))
            except re.error as exc:
                raise RuntimeError(f"{ctx}: bad allowedCommands regex {pat!r}: {exc}") from None
        note_map = raw.get("noteMap")
        if note_map is not None and (
            not isinstance(note_map, dict)
            or not all(isinstance(k, str) and isinstance(v, str) for k, v in note_map.items())
        ):
            raise RuntimeError(f"{ctx}: noteMap must map strings to strings")
        cameras = _validate_str_list(raw.get("cameras"), [], f"{ctx}.cameras")
        return {
            "id": tid,
            "name": name,
            "type": "page",
            "itemId": iid,
            "webPath": web_path,
            "allowedCommands": patterns,
            "allowedRe": tuple(compiled),
            "variables": _validate_str_list(raw.get("variables"), ["UI_STATE"], f"{ctx}.variables"),
            "noteVar": _opt_str(raw, "noteVar", ctx),
            "noteJsonKey": _opt_str(raw, "noteJsonKey", ctx),
            "noteMap": note_map or {},
            "cameras": cameras,
        }

    if ttype == "scene":
        _reject_unknown_keys(raw, _SCENE_KEYS, ctx)
        iid = raw.get("itemId")
        if not _is_int(iid) or iid <= 0:
            raise RuntimeError(f"{ctx}: itemId must be a positive int")
        cmd = raw.get("command")
        room_param = raw.get("roomParam")
        scene_param = raw.get("sceneParam")
        room_value = raw.get("roomValue")
        if not isinstance(cmd, str) or not ITEM_CMD_RE.match(cmd):
            raise RuntimeError(f"{ctx}: invalid command")
        if not isinstance(room_param, str) or not NAME_RE.match(room_param):
            raise RuntimeError(f"{ctx}: invalid roomParam")
        if not isinstance(scene_param, str) or not NAME_RE.match(scene_param):
            raise RuntimeError(f"{ctx}: invalid sceneParam")
        if not isinstance(room_value, str) or not room_value:
            raise RuntimeError(f"{ctx}: roomValue is required")
        opts = raw.get("options")
        if not isinstance(opts, list) or not opts:
            raise RuntimeError(f"{ctx}: options must be a non-empty list")
        clean_opts: list[dict[str, str]] = []
        opt_ids: set[str] = set()
        for o in opts:
            if (
                not isinstance(o, dict)
                or set(o.keys()) != {"id", "name"}
                or not isinstance(o.get("id"), str)
                or not o["id"]
                or not isinstance(o.get("name"), str)
                or not o["name"]
            ):
                raise RuntimeError(f"{ctx}: each option requires non-empty id and name")
            if o["id"] in opt_ids:
                raise RuntimeError(f"{ctx}: duplicate scene option {o['id']!r}")
            opt_ids.add(o["id"])
            clean_opts.append({"id": o["id"], "name": o["name"]})
        return {
            "id": tid,
            "name": name,
            "type": "scene",
            "itemId": iid,
            "command": cmd,
            "roomParam": room_param,
            "sceneParam": scene_param,
            "roomValue": room_value,
            "options": clean_opts,
            "optionIds": frozenset(opt_ids),
        }

    if ttype == "status":
        _reject_unknown_keys(raw, _STATUS_KEYS, ctx)
        iid = raw.get("itemId")
        if iid is not None and (not _is_int(iid) or iid <= 0):
            raise RuntimeError(f"{ctx}: itemId must be a positive int")
        warn_values = _validate_str_list(raw.get("warnValues"), [], f"{ctx}.warnValues")
        return {
            "id": tid,
            "name": name,
            "type": "status",
            "itemId": iid,
            "valueVar": _opt_str(raw, "valueVar", ctx),
            "template": _opt_str(raw, "template", ctx),
            "text": _opt_str(raw, "text", ctx),
            "warnValues": frozenset(v.strip().lower() for v in warn_values),
            "warning": _opt_bool(raw, "warning", False, ctx),
        }

    raise RuntimeError(f"{ctx}: unsupported tile type {ttype!r}")


def parse_house_config(data: Any) -> dict:
    """Validate and index a parsed house map dictionary. Raises RuntimeError on invalid input."""
    if not isinstance(data, dict) or not isinstance(data.get("rooms"), list):
        raise RuntimeError("house config must be an object with a 'rooms' list")
    seen_ids: set[str] = set()
    rooms: list[dict] = []
    rooms_by_id: dict[str, dict] = {}
    tiles_by_id: dict[str, dict] = {}
    pages_by_id: dict[str, dict] = {}
    page_vars_index: dict[tuple[int, str], list[dict]] = {}
    tracked_item_ids: set[int] = set()

    for raw_room in data["rooms"]:
        if not isinstance(raw_room, dict):
            raise RuntimeError("each room must be an object")
        rid = raw_room.get("id")
        rname = raw_room.get("name")
        if not _valid_house_id(rid):
            raise RuntimeError(f"invalid room id {rid!r}")
        if rid in seen_ids:
            raise RuntimeError(f"duplicate house id {rid!r}")
        if not isinstance(rname, str) or not rname.strip():
            raise RuntimeError(f"room {rid}: name is required")
        _reject_unknown_keys(raw_room, _ROOM_KEYS, f"room {rid}")
        dls_room = _opt_str(raw_room, "dlsRoom", f"room {rid}")
        if dls_room is not None and not _valid_house_id(dls_room):
            raise RuntimeError(f"room {rid}: invalid dlsRoom {dls_room!r}")
        whole_house = _opt_bool(raw_room, "wholeHouse", False, f"room {rid}")
        raw_tiles = raw_room.get("tiles")
        if not isinstance(raw_tiles, list):
            raise RuntimeError(f"room {rid}: tiles must be a list")
        seen_ids.add(rid)
        tiles: list[dict] = []
        for rt in raw_tiles:
            tile = _validate_tile(rt, seen_ids, rid)
            tiles.append(tile)
            tiles_by_id[tile["id"]] = tile
            if tile["type"] == "page":
                pages_by_id[tile["id"]] = tile
                if tile["itemId"] is not None:
                    for vname in tile["variables"]:
                        page_vars_index.setdefault((tile["itemId"], vname), []).append(tile)
                    if tile["noteVar"]:
                        tracked_item_ids.add(tile["itemId"])
            elif tile["type"] == "door":
                tracked_item_ids.add(tile["stateItemId"])
            elif tile["type"] == "status":
                if tile["itemId"] is not None:
                    tracked_item_ids.add(tile["itemId"])
            elif tile["type"] in ("level", "stepper"):
                tracked_item_ids.add(tile["itemId"])
        room = {
            "id": rid,
            "name": rname,
            "wholeHouse": whole_house,
            "dlsRoom": dls_room,
            "tiles": tiles,
        }
        rooms.append(room)
        rooms_by_id[rid] = room

    return {
        "rooms": rooms,
        "rooms_by_id": rooms_by_id,
        "tiles_by_id": tiles_by_id,
        "pages_by_id": pages_by_id,
        "page_vars_index": page_vars_index,
        "tracked_item_ids": frozenset(tracked_item_ids),
    }


def load_house_config(path: str) -> dict:
    """Read and validate C4_HOUSE_CONFIG JSON file."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"failed to load C4_HOUSE_CONFIG {path!r}: {exc}") from None
    return parse_house_config(data)


def _is_missing(val: Any) -> bool:
    return val is None or (isinstance(val, str) and val.strip().lower() in ("", "undefined"))


def _clean_log_text(val: Any) -> str:
    return "".join(
        ch if (ord(ch) >= 32 and ord(ch) != 127) else repr(ch)[1:-1]
        for ch in str(val)
    )


def _as_bool_online(vars_map: dict[str, Any], online_var: str | None) -> bool:
    if not online_var:
        return True
    if online_var not in vars_map:
        return False
    val = vars_map[online_var]
    if _is_missing(val):
        return False
    return str(val).strip().lower() in HOUSE_ONLINE_TRUE


def _as_int_value(val: Any) -> int | None:
    if isinstance(val, bool) or not isinstance(val, (int, float, str)):
        return None
    try:
        num = float(val.strip() if isinstance(val, str) else val)
    except ValueError:
        return None
    if not (num == num and num not in (float("inf"), float("-inf"))):
        return None
    try:
        return int(round(num))
    except (ValueError, OverflowError):
        return None


def _as_var_string(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, str):
        return val
    return json.dumps(val, separators=(",", ":"))


async def _fetch_dls2_holds(cfg: dict) -> dict[str, dict]:
    base = (cfg.get("dls2_url") or "").rstrip("/")
    if not base:
        return {}
    headers = {}
    if cfg.get("dls2_token"):
        headers["Authorization"] = f"Bearer {cfg['dls2_token']}"
    try:
        timeout = aiohttp.ClientTimeout(total=DLS2_TIMEOUT_S)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(f"{base}/holds", headers=headers, allow_redirects=False) as resp:
                if resp.status != 200:
                    return {}
                body = await resp.json()
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - holds are best-effort; never break /house
        log.debug("dls2 holds fetch failed: %s", type(exc).__name__)
        return {}
    holds = body.get("holds") if isinstance(body, dict) and isinstance(body.get("holds"), dict) else body
    if not isinstance(holds, dict):
        return {}
    out: dict[str, dict] = {}
    for k, v in holds.items():
        if not isinstance(k, str) or not isinstance(v, dict):
            continue
        htype = v.get("type")
        if htype == "automatic":
            out[k] = {"type": "automatic"}
        elif htype == "held" and isinstance(v.get("by"), str):
            out[k] = {"type": "held", "by": v["by"], "until": v.get("until") if isinstance(v.get("until"), str) else None}
    return out


def _render_tile(tile: dict, vars_by_item: dict[int, dict[str, Any] | None]) -> dict:
    ttype = tile["type"]
    if ttype == "level":
        vmap = vars_by_item.get(tile["itemId"])
        if vmap is None or not _as_bool_online(vmap, tile["onlineVar"]):
            return {
                "type": "level",
                "id": tile["id"],
                "name": tile["name"],
                "percent": 0,
                "kind": tile["levelKind"],
                "dimmable": tile["dimmable"],
                "answers": False,
                "note": None,
            }
        pct: int | None = None
        for vname in tile["levelVars"]:
            if vname in vmap:
                pct = _as_int_value(vmap[vname])
                if pct is not None:
                    break
        on_var = tile["onVar"]
        on_state: bool | None = None
        if on_var and on_var in vmap and not _is_missing(vmap[on_var]):
            on_raw = str(vmap[on_var]).strip().lower()
            if on_raw in HOUSE_ON_TRUE:
                on_state = True
            elif on_raw in HOUSE_ON_FALSE:
                on_state = False
        if not tile["dimmable"] and on_var:
            # Fail closed when a non-dimmable tile declares onVar and it is missing/unrecognized.
            pct = (100 if on_state else 0) if on_state is not None else None
        elif on_state is not None and (not tile["dimmable"] or pct is None):
            pct = 100 if on_state else 0
        if pct is None:
            return {
                "type": "level",
                "id": tile["id"],
                "name": tile["name"],
                "percent": 0,
                "kind": tile["levelKind"],
                "dimmable": tile["dimmable"],
                "answers": False,
                "note": None,
            }
        pct = max(0, min(100, pct))
        return {
            "type": "level",
            "id": tile["id"],
            "name": tile["name"],
            "percent": pct,
            "kind": tile["levelKind"],
            "dimmable": tile["dimmable"],
            "answers": True,
            "note": None,
        }

    if ttype == "stepper":
        vmap = vars_by_item.get(tile["itemId"])
        note: str | None = None
        number = tile["min"]
        if vmap is None or not _as_bool_online(vmap, tile["onlineVar"]):
            note = "Unavailable"
        else:
            mode_var = tile["modeVar"]
            needs_mode = bool(mode_var and (tile["coolValueVar"] or tile["coolCommand"]))
            mode_raw = vmap.get(mode_var) if needs_mode else None
            if needs_mode and _is_missing(mode_raw):
                note = "Unavailable"
            else:
                mode_low = str(mode_raw).strip().lower() if mode_raw is not None else ""
                use_cool = bool(
                    needs_mode
                    and tile["coolValueVar"]
                    and mode_low == tile["coolModeValue"].strip().lower()
                )
                var_name = tile["coolValueVar"] if use_cool else tile["valueVar"]
                parsed = _as_int_value(vmap.get(var_name))
                if parsed is None:
                    note = "Unavailable"
                else:
                    number = max(tile["min"], min(tile["max"], parsed))
                    if tile["noteVar"] and not _is_missing(vmap.get(tile["noteVar"])):
                        note = f"{tile['notePrefix']}{vmap[tile['noteVar']]}{tile['noteUnit']}"
        return {
            "type": "stepper",
            "id": tile["id"],
            "name": tile["name"],
            "number": number,
            "min": tile["min"],
            "max": tile["max"],
            "step": tile["step"],
            "unit": tile["unit"],
            "note": note,
        }

    if ttype == "door":
        vmap = vars_by_item.get(tile["stateItemId"])
        shut_raw = vmap.get(tile["shutVar"]) if vmap is not None else None
        if vmap is None or not _as_bool_online(vmap, tile["onlineVar"]) or _is_missing(shut_raw):
            return {
                "type": "door",
                "id": tile["id"],
                "name": tile["name"],
                "kind": tile["doorKind"],
                "shut": False,
                "note": "Unavailable",
                "warning": True,
            }
        shut = str(shut_raw).strip().lower() in tile["shutValues"]
        warning = False
        if tile["warnVar"]:
            warn_raw = vmap.get(tile["warnVar"])
            if _is_missing(warn_raw):
                warning = True
            else:
                warning = str(warn_raw).strip().lower() in tile["warnValues"]
        note = None
        if tile["noteVar"] and (not tile["noteOnlyWhenWarn"] or warning):
            nval = vmap.get(tile["noteVar"])
            if not _is_missing(nval):
                tmpl = tile["noteTemplate"]
                note = tmpl.replace("{value}", str(nval)) if tmpl else str(nval)
        return {
            "type": "door",
            "id": tile["id"],
            "name": tile["name"],
            "kind": tile["doorKind"],
            "shut": shut,
            "note": note,
            "warning": warning,
        }

    if ttype == "page":
        note = None
        if tile["itemId"] is not None and tile["noteVar"]:
            vmap = vars_by_item.get(tile["itemId"])
            if vmap is not None and vmap.get(tile["noteVar"]) is not None:
                raw_val = vmap[tile["noteVar"]]
                if tile["noteJsonKey"]:
                    if isinstance(raw_val, dict):
                        raw_val = raw_val.get(tile["noteJsonKey"])
                    elif isinstance(raw_val, str):
                        try:
                            parsed_json = json.loads(raw_val)
                            raw_val = parsed_json.get(tile["noteJsonKey"]) if isinstance(parsed_json, dict) else None
                        except ValueError:
                            raw_val = None
                    else:
                        raw_val = None
                if not _is_missing(raw_val):
                    key = str(raw_val)
                    note = tile["noteMap"].get(key, key)
        return {
            "type": "page",
            "id": tile["id"],
            "name": tile["name"],
            "note": note,
            "cameras": list(tile["cameras"]),
            "hasWebPage": bool(tile["webPath"]),
        }

    if ttype == "scene":
        return {
            "type": "scene",
            "id": tile["id"],
            "name": tile["name"],
            "options": list(tile["options"]),
            "activeId": None,
        }

    # status
    text = tile["text"] or tile["name"]
    warning = tile["warning"]
    if tile["itemId"] is not None and tile["valueVar"]:
        vmap = vars_by_item.get(tile["itemId"])
        val = vmap.get(tile["valueVar"]) if vmap is not None else None
        if vmap is None or _is_missing(val):
            text = f"{tile['name']}: Unavailable"
            warning = True
        else:
            if tile["template"]:
                text = tile["template"].replace("{value}", str(val))
            if tile["warnValues"]:
                warning = str(val).strip().lower() in tile["warnValues"]
    return {
        "type": "status",
        "id": tile["id"],
        "name": text,
        "warning": warning,
    }


async def build_house_snapshot(bridge: "Bridge", house_cfg: dict, cfg: dict) -> dict:
    page_items = {iid for (iid, _vname) in house_cfg["page_vars_index"]}
    item_ids = sorted(house_cfg["tracked_item_ids"] | page_items)
    sem = asyncio.Semaphore(HOUSE_READ_CONCURRENCY)

    async def _read_one(iid: int) -> tuple[int, dict[str, Any] | None]:
        async with sem:
            item_clock0 = bridge._house_ws_clock
            try:
                rows = await asyncio.wait_for(
                    bridge.get_variables(iid, [], mark_down=False),
                    timeout=HOUSE_READ_TIMEOUT_S,
                )
            except asyncio.TimeoutError as exc:
                raise DirectorDown("TimeoutError") from exc
            vmap = {r["name"]: r["value"] for r in rows if isinstance(r.get("name"), str)}
            if iid in page_items:
                for vname, val in vmap.items():
                    if (iid, vname) in house_cfg["page_vars_index"]:
                        if bridge._house_ws_seen_at.get((iid, vname), 0) <= item_clock0:
                            bridge._note_house_var(iid, vname, val, emit_on_first=False)
            return iid, vmap

    results = await asyncio.gather(*(_read_one(iid) for iid in item_ids), return_exceptions=True)
    vars_by_item: dict[int, dict[str, Any] | None] = {}
    ok_count = 0
    first_down: DirectorDown | None = None
    for iid, res in zip(item_ids, results):
        if isinstance(res, asyncio.CancelledError):
            raise res
        if isinstance(res, DirectorDown) or (isinstance(res, BaseException) and _is_auth_error(res)):
            down_exc = res if isinstance(res, DirectorDown) else DirectorDown("auth rejected")
            if first_down is None:
                first_down = down_exc
            log.debug("house variable read down for item %s: %s", iid, down_exc)
            vars_by_item[iid] = None
        elif isinstance(res, BaseException):
            log.debug("house variable read failed for item %s: %s", iid, type(res).__name__)
            vars_by_item[iid] = None
        else:
            ok_count += 1
            vars_by_item[res[0]] = res[1]
    if item_ids and ok_count == 0 and first_down is not None:
        bridge.director_ok = False
        raise first_down

    holds = await _fetch_dls2_holds(cfg)
    rooms_out = []
    for room in house_cfg["rooms"]:
        control = holds.get(room["dlsRoom"]) if room["dlsRoom"] else None
        rooms_out.append({
            "id": room["id"],
            "name": room["name"],
            "wholeHouse": room["wholeHouse"],
            "note": None,
            "control": control,
            "tiles": [_render_tile(t, vars_by_item) for t in room["tiles"]],
        })
    return {"updatedAtMs": int(time.time() * 1000), "rooms": rooms_out}


# ---- HTTP layer -------------------------------------------------------------------

BRIDGE = web.AppKey("bridge", Bridge)
CFG = web.AppKey("cfg", dict)
HOUSE_CFG = web.AppKey("house_cfg", dict | None)
AUTH_ROLE = web.RequestKey("auth_role", str)


def _token_info(request: web.Request, allow_query: bool) -> str | None:
    cfg = request.app[CFG]
    supplied = ""
    header = request.headers.get("Authorization", "")
    if header.lower().startswith("bearer "):
        supplied = header[7:].strip()
    elif allow_query:
        supplied = request.query.get("token", "")
    if not supplied:
        return None
    supplied_b = supplied.encode()
    if hmac.compare_digest(supplied_b, cfg["token"].encode()):
        return "bridge"
    helix_token = cfg.get("helix_token") or ""
    if helix_token and hmac.compare_digest(supplied_b, helix_token.encode()):
        return "helix"
    return None


def _is_house_path(path: str) -> bool:
    return ".." not in path.split("/") and (path == "/house" or path.startswith("/house/"))


@web.middleware
async def auth_middleware(request: web.Request, handler):
    if request.path == "/healthz":
        return await handler(request)
    role = _token_info(request, allow_query=request.path in ("/ws", "/house/ws"))
    if role is None:
        return web.json_response({"error": "unauthorized"}, status=401)
    if role == "helix" and not _is_house_path(request.path):
        return web.json_response({"error": "forbidden"}, status=403)
    request[AUTH_ROLE] = role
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
    role = request.get(AUTH_ROLE, "")
    user = (request.headers.get("X-authentik-username") or "").strip().replace('"', "")[:60]
    client = request.headers.get("X-Client") or request.headers.get("User-Agent") or ""
    client = client.strip().replace('"', "")[:60]
    parts = [str(peer)]
    if role:
        parts.append(f"role={role}")
    if user:
        parts.append(f"user={user}")
    if client:
        parts.append(f"ua={client}")
    return " ".join(parts)


async def _log_write(
    request: web.Request, item_id: int | None, ok: bool, outcome: str, sent: str = "", params_logged: Any = None
) -> None:
    """One line per write attempt. Never raises: logging must not break a command."""
    try:
        name = ""
        if item_id is not None:
            try:
                item = await request.app[BRIDGE].get_item(item_id)
            except Exception:  # noqa: BLE001 - a Director hiccup must not hide the attempt
                item = None
            if item:
                name = " ".join(str(part) for part in (item.get("room"), item.get("name"))
                                if part not in (None, "", 0))
        log.info("write ok=%s item=%s name=%r command=%s params=%s outcome=%s caller=%s",
                 ok, item_id, _clean_log_text(name), _clean_log_text(sent),
                 _clean_log_text(_truncate_payload(params_logged, 120)),
                 _clean_log_text(outcome), _clean_log_text(_caller(request)))
    except Exception:  # noqa: BLE001
        pass


async def _send_logged(
    request: web.Request,
    item_id: int,
    cmd: str,
    params: dict,
    ok_label: str,
    mark_down: bool = True,
) -> Any:
    """Send a Director command and always emit one audit line, even on failure or timeout."""
    try:
        result = await request.app[BRIDGE].send_command(item_id, cmd, params, mark_down=mark_down)
    except Exception as exc:
        await _log_write(request, item_id, False, f"send failed: {type(exc).__name__}", cmd, params)
        raise
    await _log_write(request, item_id, True, ok_label, cmd, params)
    return result


async def command(request: web.Request) -> web.Response:
    item_id = _item_id(request)
    cfg = request.app[CFG]

    async def _log(ok: bool, outcome: str, sent: str = "", params_logged: Any = None) -> None:
        await _log_write(request, item_id, ok, outcome, sent, params_logged)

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
        result = await _send_logged(request, item_id, cmd, params, "item command sent")
        return web.json_response({"ok": True, "result": result})
    if not NAME_RE.match(cmd) or cmd.upper() not in cfg.get("write_commands", DEFAULT_WRITE_COMMANDS):
        await _log(False, f"command not allowed: {cmd[:40]}", cmd, params)
        return web.json_response({"error": f"command not allowed: {cmd[:40]}"}, status=403)
    if not await _write_item_allowed(request.app[BRIDGE], cfg, item_id):
        await _log(False, "item not allowed for writes", cmd, params)
        return web.json_response({"error": f"item {item_id} not allowed for writes"}, status=403)
    result = await _send_logged(request, item_id, cmd.upper(), params, "sent")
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


def _require_house_cfg(request: web.Request) -> dict | None:
    return request.app[HOUSE_CFG]


async def house_get(request: web.Request) -> web.Response:
    house_cfg = _require_house_cfg(request)
    if house_cfg is None:
        return web.json_response({"error": "house config not enabled"}, status=404)
    snap = await build_house_snapshot(request.app[BRIDGE], house_cfg, request.app[CFG])
    return web.json_response(snap)


async def house_ws_handler(request: web.Request) -> web.WebSocketResponse:
    house_cfg = _require_house_cfg(request)
    if house_cfg is None:
        return web.json_response({"error": "house config not enabled"}, status=404)
    ws = web.WebSocketResponse(heartbeat=30)
    await ws.prepare(request)
    bridge = request.app[BRIDGE]
    cfg = request.app[CFG]
    tracked = house_cfg["tracked_item_ids"]
    page_vars = house_cfg["page_vars_index"]
    check_s = cfg.get("house_ws_check_s", HOUSE_WS_CHECK_S)
    holds_refresh_s = cfg.get("house_ws_holds_refresh_s", HOUSE_WS_HOLDS_REFRESH_S)
    q = bridge.subscribe()
    hq = bridge.subscribe_house()
    dirty = asyncio.Event()
    send_lock = asyncio.Lock()
    snapshot_lock = asyncio.Lock()
    unreachable = False
    last_director_ok = bridge.director_ok
    last_ws_up = bridge.websocket_up()
    debounce_task: asyncio.Task | None = None

    async def safe_send(payload: dict) -> None:
        text = json.dumps(payload)
        async with send_lock:
            if not ws.closed:
                await ws.send_str(text)

    async def _drain() -> None:
        async for _ in ws:
            pass

    async def send_snapshot() -> None:
        nonlocal unreachable
        async with snapshot_lock:
            if ws.closed:
                return
            try:
                snap = await build_house_snapshot(bridge, house_cfg, cfg)
                unreachable = False
                await safe_send({"type": "snapshot", **snap})
            except DirectorDown:
                if not unreachable:
                    unreachable = True
                    await safe_send({"type": "unreachable"})

    async def debounced_push() -> None:
        try:
            while dirty.is_set() and not ws.closed:
                await asyncio.sleep(HOUSE_WS_DEBOUNCE_S)
                if not dirty.is_set() or ws.closed:
                    break
                dirty.clear()
                await send_snapshot()
        except asyncio.CancelledError:
            pass
        except (ConnectionResetError, RuntimeError):
            pass

    def schedule_snapshot() -> None:
        nonlocal debounce_task
        dirty.set()
        if debounce_task is None or debounce_task.done():
            debounce_task = asyncio.ensure_future(debounced_push())

    async def _pump_items() -> None:
        while not ws.closed:
            line = await q.get()
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            iid = ev.get("item")
            if _is_int(iid) and iid in tracked:
                schedule_snapshot()

    async def _pump_house() -> None:
        while not ws.closed:
            line = await hq.get()
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            mtype = msg.get("type")
            if mtype == "refresh":
                schedule_snapshot()
            elif mtype == "page_var":
                iid = msg.get("item")
                vname = msg.get("var")
                if not _is_int(iid) or not isinstance(vname, str):
                    continue
                matches = page_vars.get((iid, vname), ())
                for page in matches:
                    await safe_send({
                        "type": "page_var",
                        "pageId": page["id"],
                        "var": vname,
                        "value": msg.get("value", ""),
                    })
                if any(page["noteVar"] == vname for page in matches):
                    schedule_snapshot()

    async def _monitor() -> None:
        nonlocal unreachable, last_director_ok, last_ws_up
        last_refresh = time.monotonic()
        while not ws.closed:
            await asyncio.sleep(check_s)
            if ws.closed:
                break
            dir_ok = bridge.director is not None and bridge.director_ok
            ws_up = bridge.websocket_up()
            now = time.monotonic()
            if not dir_ok and not unreachable:
                async with snapshot_lock:
                    dir_ok = bridge.director is not None and bridge.director_ok
                    if not dir_ok and not unreachable:
                        unreachable = True
                        await safe_send({"type": "unreachable"})
            if (unreachable and dir_ok) or (not last_director_ok and dir_ok) or (not last_ws_up and ws_up):
                schedule_snapshot()
                last_refresh = now
            elif now - last_refresh >= holds_refresh_s:
                last_refresh = now
                schedule_snapshot()
            last_director_ok = dir_ok
            last_ws_up = ws_up

    drain_task = asyncio.create_task(_drain())
    tasks = [drain_task]
    try:
        await send_snapshot()
        if not ws.closed:
            tasks.extend([
                asyncio.create_task(_pump_items()),
                asyncio.create_task(_pump_house()),
                asyncio.create_task(_monitor()),
            ])
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except (ConnectionResetError, asyncio.CancelledError):
        pass
    finally:
        for task in [*tasks, debounce_task]:
            if task is not None:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        bridge.unsubscribe(q)
        bridge.unsubscribe_house(hq)
    return ws


async def _release_dls2_hold(request: web.Request, room: dict) -> web.Response:
    cfg = request.app[CFG]
    base = (cfg.get("dls2_url") or "").rstrip("/")
    if not room.get("dlsRoom") or not base:
        await _log_write(request, None, False, f"hold release not configured for {room['id']}", "automatic")
        return web.json_response({"error": "room hold release not configured"}, status=501)
    headers = {}
    if cfg.get("dls2_token"):
        headers["Authorization"] = f"Bearer {cfg['dls2_token']}"
    url = f"{base}/holds/{quote(room['dlsRoom'], safe='')}/release"
    try:
        timeout = aiohttp.ClientTimeout(total=DLS2_TIMEOUT_S * 2)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(url, headers=headers, allow_redirects=False) as resp:
                ok = 200 <= resp.status < 300
                if not ok:
                    await _log_write(request, None, False, f"dls2 HTTP {resp.status}", "automatic", {"room": room["id"]})
                    return web.json_response({"error": f"hold release failed (HTTP {resp.status})"}, status=502)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
        await _log_write(request, None, False, f"dls2 error {type(exc).__name__}", "automatic", {"room": room["id"]})
        return web.json_response({"error": "hold service unreachable"}, status=502)
    await _log_write(request, None, True, "hold released", "automatic", {"room": room["id"]})
    request.app[BRIDGE].notify_house_changed()
    return web.json_response({"ok": True})


async def house_tile_set(request: web.Request) -> web.Response:
    house_cfg = _require_house_cfg(request)
    if house_cfg is None:
        return web.json_response({"error": "house config not enabled"}, status=404)
    tile_id = request.match_info["id"]
    cfg = request.app[CFG]
    if not cfg["write"]:
        await _log_write(request, None, False, "writes disabled (C4_BRIDGE_WRITE=0)", tile_id)
        return web.json_response({"error": "writes disabled (C4_BRIDGE_WRITE=0)"}, status=403)
    try:
        body = await request.json()
    except ValueError:
        await _log_write(request, None, False, "invalid JSON", tile_id)
        return web.json_response({"error": "invalid JSON"}, status=400)
    if not isinstance(body, dict) or not isinstance(body.get("type"), str):
        await _log_write(request, None, False, "missing value type", tile_id)
        return web.json_response({"error": "missing value type"}, status=400)

    vtype = body["type"]
    if vtype == "automatic":
        room = house_cfg["rooms_by_id"].get(tile_id)
        if room is None:
            await _log_write(request, None, False, "room not found", "automatic", {"room": tile_id})
            return web.json_response({"error": "room not found"}, status=404)
        return await _release_dls2_hold(request, room)

    tile = house_cfg["tiles_by_id"].get(tile_id)
    if tile is None:
        await _log_write(request, None, False, "tile not found", tile_id)
        return web.json_response({"error": "tile not found"}, status=404)

    bridge = request.app[BRIDGE]
    ttype = tile["type"]

    if ttype == "level" and vtype == "level":
        pct = body.get("percent")
        if not _is_int(pct) or not (0 <= pct <= 100):
            await _log_write(request, tile["itemId"], False, "percent out of range", tile_id, body)
            return web.json_response({"error": "percent must be an int 0..100"}, status=400)
        if not tile["dimmable"] and pct == 0 and tile["offCommand"]:
            cmd, params = tile["offCommand"], {}
        elif not tile["dimmable"] and pct > 0 and tile["onCommand"]:
            cmd, params = tile["onCommand"], {}
        else:
            cmd = tile["command"]
            params = {**tile["extraParams"], tile["levelParam"]: pct}
        await _send_logged(request, tile["itemId"], cmd, params, "house level sent", mark_down=False)
        return web.json_response({"ok": True})

    if ttype == "stepper" and vtype == "number":
        num = body.get("number")
        if not _is_int(num) or not (tile["min"] <= num <= tile["max"]):
            await _log_write(request, tile["itemId"], False, "number out of range", tile_id, body)
            return web.json_response({"error": f"number must be an int {tile['min']}..{tile['max']}"}, status=400)
        cmd = tile["command"]
        if tile["coolCommand"] and tile["modeVar"]:
            try:
                rows = await bridge.get_variables(tile["itemId"], [tile["modeVar"]], mark_down=False)
            except Exception as exc:
                await _log_write(request, tile["itemId"], False, f"mode read failed: {type(exc).__name__}", tile_id)
                raise
            raw_mode = next((r["value"] for r in rows if r.get("name") == tile["modeVar"]), None)
            if _is_missing(raw_mode):
                await _log_write(request, tile["itemId"], False, "mode unavailable", tile_id)
                return web.json_response({"error": "thermostat mode unavailable"}, status=503)
            mode_val = str(raw_mode).strip().lower()
            if mode_val == tile["coolModeValue"].strip().lower():
                cmd = tile["coolCommand"]
        params = {tile["valueParam"]: num}
        await _send_logged(request, tile["itemId"], cmd, params, "house stepper sent", mark_down=False)
        return web.json_response({"ok": True})

    if ttype == "door" and vtype == "shut":
        shut = body.get("shut")
        if not isinstance(shut, bool):
            await _log_write(request, tile["itemId"], False, "shut must be a bool", tile_id, body)
            return web.json_response({"error": "shut must be a bool"}, status=400)
        cmd = tile["closeCommand"] if shut else tile["openCommand"]
        params = tile["closeParams"] if shut else tile["openParams"]
        await _send_logged(request, tile["itemId"], cmd, params, "house door sent", mark_down=False)
        return web.json_response({"ok": True})

    if ttype == "scene" and vtype == "choice":
        opt_id = body.get("optionId")
        if not isinstance(opt_id, str) or opt_id not in tile["optionIds"]:
            await _log_write(request, tile["itemId"], False, "unknown scene option", tile_id, body)
            return web.json_response({"error": "unknown scene option"}, status=400)
        params = {tile["roomParam"]: tile["roomValue"], tile["sceneParam"]: opt_id}
        await _send_logged(request, tile["itemId"], tile["command"], params, "house scene sent", mark_down=False)
        return web.json_response({"ok": True})

    await _log_write(request, tile.get("itemId"), False, f"type mismatch {ttype}/{vtype}", tile_id)
    return web.json_response({"error": f"value type {vtype!r} not valid for tile type {ttype!r}"}, status=400)


async def house_page_get(request: web.Request) -> web.Response:
    house_cfg = _require_house_cfg(request)
    if house_cfg is None:
        return web.json_response({"error": "house config not enabled"}, status=404)
    page_id = request.match_info["id"]
    page = house_cfg["pages_by_id"].get(page_id)
    if page is None or not page["webPath"]:
        return web.json_response({"error": "page not found"}, status=404)
    bridge = request.app[BRIDGE]
    try:
        html = await bridge.fetch_driver_page(page["webPath"])
    except DriverPageError as exc:
        return web.json_response({"error": str(exc)}, status=404 if exc.status == 404 else 502)
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=502)
    variables_out: dict[str, str] = {}
    if page["itemId"] is not None and page["variables"]:
        house_clock0 = bridge._house_ws_clock
        rows = await bridge.get_variables(page["itemId"], page["variables"], mark_down=False)
        for row in rows:
            vname = row.get("name")
            if isinstance(vname, str) and row.get("value") is not None:
                val_str = _as_var_string(row["value"])
                variables_out[vname] = val_str
                if bridge._house_ws_seen_at.get((page["itemId"], vname), 0) <= house_clock0:
                    bridge._note_house_var(page["itemId"], vname, val_str, emit_on_first=False)
    return web.json_response({"id": page_id, "html": html, "variables": variables_out})


async def house_page_command(request: web.Request) -> web.Response:
    house_cfg = _require_house_cfg(request)
    if house_cfg is None:
        return web.json_response({"error": "house config not enabled"}, status=404)
    page_id = request.match_info["id"]
    page = house_cfg["pages_by_id"].get(page_id)
    if page is None or page["itemId"] is None:
        await _log_write(request, None, False, "page not found", page_id)
        return web.json_response({"error": "page not found"}, status=404)
    cfg = request.app[CFG]
    if not cfg["write"]:
        await _log_write(request, page["itemId"], False, "writes disabled (C4_BRIDGE_WRITE=0)")
        return web.json_response({"error": "writes disabled (C4_BRIDGE_WRITE=0)"}, status=403)
    try:
        body = await request.json()
    except ValueError:
        await _log_write(request, page["itemId"], False, "invalid JSON")
        return web.json_response({"error": "invalid JSON"}, status=400)
    cmd = body.get("command") if isinstance(body, dict) else None
    if not isinstance(cmd, str) or not ITEM_CMD_RE.match(cmd):
        await _log_write(request, page["itemId"], False, "invalid page command", str(cmd)[:40])
        return web.json_response({"error": "invalid command"}, status=400)
    if not any(rx.fullmatch(cmd) for rx in page["allowedRe"]):
        await _log_write(request, page["itemId"], False, f"page command not allowed: {cmd[:40]}", cmd)
        return web.json_response({"error": f"command not allowed: {cmd[:40]}"}, status=403)
    await _send_logged(request, page["itemId"], cmd, {}, "house page command sent", mark_down=False)
    return web.json_response({"ok": True})


def create_app(cfg: dict, bridge: Bridge | None = None, autostart: bool = True) -> web.Application:
    if not cfg.get("token"):
        raise RuntimeError("C4_BRIDGE_TOKEN is required")
    helix_token = cfg.get("helix_token") or ""
    if helix_token and hmac.compare_digest(helix_token.encode(), cfg["token"].encode()):
        raise RuntimeError("C4_BRIDGE_HELIX_TOKEN must differ from C4_BRIDGE_TOKEN")
    house_cfg = cfg.get("house_config")
    if house_cfg is None and cfg.get("house_config_path"):
        house_cfg = load_house_config(cfg["house_config_path"])
    app = web.Application(middlewares=[auth_middleware, error_middleware])
    app[CFG] = cfg
    app[HOUSE_CFG] = house_cfg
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
    if house_cfg is not None:
        bridge.set_house_watched_vars(frozenset(house_cfg["page_vars_index"].keys()))
    app.router.add_get("/healthz", healthz)
    app.router.add_get("/items", items)
    app.router.add_get("/items/{id}", item)
    app.router.add_get("/items/{id}/variables", variables)
    app.router.add_post("/items/{id}/command", command)
    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/house", house_get)
    app.router.add_get("/house/ws", house_ws_handler)
    app.router.add_post("/house/tiles/{id}", house_tile_set)
    app.router.add_get("/house/pages/{id}", house_page_get)
    app.router.add_post("/house/pages/{id}/command", house_page_command)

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
        "helix_token": os.environ.get("C4_BRIDGE_HELIX_TOKEN", "").strip(),
        "house_config_path": os.environ.get("C4_HOUSE_CONFIG", "").strip(),
        "dls2_url": os.environ.get("DLS2_URL", "").strip(),
        "dls2_token": os.environ.get("DLS2_TOKEN", "").strip(),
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
