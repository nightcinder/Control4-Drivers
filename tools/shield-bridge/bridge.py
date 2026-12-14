#!/usr/bin/env python3
"""NVIDIA Shield TV HTTP bridge for Control4 drivers.

Run:      python3 bridge.py [config.json]
Selftest: python3 bridge.py --selftest   (stdlib only, no network)
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import inspect
import io
import json
import logging
import os
import re
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from aiohttp import web

VERSION = "0.4.10"
CLIENT_NAME = "shield-bridge"
HEALTH_INTERVAL = 2.0
BACKOFF_MIN = 1.0
BACKOFF_MAX = 30.0
V2_PROBE_INTERVAL = 30.0
V2_PROBE_TIMEOUT = 5.0
V2_CONNECT_TIMEOUT = 15.0
V2_BACKOFFS = (5.0, 15.0, 60.0)
SHELL_TIMEOUT = 15.0
ALLOWED_KEYS = frozenset({
    "DPAD_UP", "DPAD_DOWN", "DPAD_LEFT", "DPAD_RIGHT", "DPAD_CENTER", "BACK", "HOME", "MENU",
    "MEDIA_PLAY", "MEDIA_PAUSE", "MEDIA_PLAY_PAUSE", "MEDIA_NEXT", "MEDIA_PREVIOUS",
    "MEDIA_REWIND", "MEDIA_FAST_FORWARD", "SLEEP", "WAKEUP", "POWER", "VOLUME_UP",
    "VOLUME_DOWN", "MUTE", "CHANNEL_UP", "CHANNEL_DOWN",
})
PACKAGE_RE = re.compile(r"[A-Za-z0-9_.]+")
WAKE_RE = re.compile(r"mWakefulness=(\w+)")
FOCUS_RE = re.compile(r"\bu\d+ ([A-Za-z0-9_.]+)/")
PACKAGE_LINE_RE = re.compile(r"\bpackage=([A-Za-z0-9_.]+)")
PLAYBACK_RE = re.compile(r"PlaybackState \{state=(\d+)")
DESCRIPTION_KEY = "description="
PLAYING_CODES = frozenset({3, 6})  # 6 = buffering, reported as playing
PAUSED_CODE = 2
CODE_NAMES = {3: "playing", 6: "playing", 2: "paused", 1: "stopped"}

log = logging.getLogger("shield-bridge")


class LinkDown(RuntimeError):
    """A transport is not connected, or failed while running a command."""


# ---------------------------------------------------------------- parsers

def parse_wakefulness(text: str) -> bool | None:
    """True when dumpsys reports mWakefulness=Awake; None when the line is absent."""
    match = WAKE_RE.search(text)
    return None if match is None else match.group(1) == "Awake"


def parse_focus(text: str) -> str | None:
    """Package of the focused window, from a 'mCurrentFocus' line; None if unparsable."""
    match = FOCUS_RE.search(text)
    return match.group(1) if match else None


def _clean(value: str) -> str | None:
    value = value.strip()
    return None if value in ("", "null") else value


def _split_metadata(rest: str) -> tuple[str | None, str | None, str | None]:
    """Split 'title, artist, album' from the right, so titles may contain commas."""
    parts = rest.rsplit(", ", 2)
    if len(parts) == 3:
        title, artist, album = parts
    elif len(parts) == 2:
        title, artist, album = parts[0], parts[1], "null"
    else:
        title, artist, album = rest, "null", "null"
    return _clean(title), _clean(artist), _clean(album)


@dataclass
class _Session:
    package: str
    code: int | None = None
    meta: tuple[str | None, str | None, str | None] | None = None


def _pick_session(
    sessions: list[_Session], codes: frozenset[int] | set[int], current_app: str | None = None
) -> _Session | None:
    matching = [s for s in sessions if s.code in codes]
    if not matching:
        return None
    if current_app:
        for s in matching:
            if s.package == current_app:
                return s
    return matching[0]


def parse_media_session(text: str, current_app: str | None = None) -> dict[str, Any]:
    """Pick the active media session: playing/buffering first, then paused, else none."""
    sessions: list[_Session] = []
    for raw in text.splitlines():
        line = raw.strip()
        pkg = PACKAGE_LINE_RE.search(line)
        if pkg:
            sessions.append(_Session(pkg.group(1)))
            continue
        if not sessions:
            continue
        current = sessions[-1]
        playback = PLAYBACK_RE.search(line)
        if playback and current.code is None:
            current.code = int(playback.group(1))
        if current.meta is None and "metadata:" in line and DESCRIPTION_KEY in line:
            current.meta = _split_metadata(line.split(DESCRIPTION_KEY, 1)[1])
    chosen = (
        _pick_session(sessions, PLAYING_CODES, current_app)
        or _pick_session(sessions, {PAUSED_CODE}, current_app)
    )
    if chosen is None:
        return {"app": None, "state": "none", "title": None, "artist": None, "album": None}
    title, artist, album = chosen.meta or (None, None, None)
    assert chosen.code is not None
    return {"app": chosen.package, "state": CODE_NAMES[chosen.code],
            "title": title, "artist": artist, "album": album}


# ---------------------------------------------------------------- config

@dataclass(frozen=True)
class ShieldConfig:
    name: str
    host: str
    adb_port: int
    plex_machine_id: str = ""
    plex_name: str = ""


@dataclass(frozen=True)
class Config:
    listen_host: str
    listen_port: int
    token: str
    shields: dict[str, ShieldConfig]
    cert: str
    key: str
    adbkey: str
    poll_seconds: float
    art: dict[str, Any] = field(default_factory=dict)


def load_config(path: Path) -> Config:
    """Read the JSON config; relative cert/key/adbkey paths resolve next to the file."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    base = path.resolve().parent
    shields = {
        name: ShieldConfig(
            name,
            str(s["host"]),
            int(s.get("adb_port", 5555)),
            plex_machine_id=str(s.get("plex_machine_id", "")),
            plex_name=str(s.get("plex_name", "")),
        )
        for name, s in raw.get("shields", {}).items()
    }
    if not shields:
        raise ValueError("config must define at least one shield")
    art = dict(raw.get("art", {}))
    for cfg_key, env_key in (
        ("spotify_client_id", "SPOTIFY_CLIENT_ID"),
        ("spotify_client_secret", "SPOTIFY_CLIENT_SECRET"),
    ):
        if not str(art.get(cfg_key) or "").strip():
            env_val = os.environ.get(env_key, "").strip()
            if env_val:
                art[cfg_key] = env_val
    return Config(
        listen_host=str(raw.get("listen_host", "0.0.0.0")),
        listen_port=int(raw.get("listen_port", 8790)),
        token=str(raw.get("token", "")),
        shields=shields,
        cert=str(base / raw.get("cert", "cert.pem")),
        key=str(base / raw.get("key", "key.pem")),
        adbkey=str(base / raw.get("adbkey", "adbkey")),
        poll_seconds=float(raw.get("poll_seconds", 2)),
        art=art,
    )


# ---------------------------------------------------------------- connections

async def _disconnect_remote(remote: Any) -> None:
    res = remote.disconnect()
    if inspect.isawaitable(res):
        await res


class Link:
    """One persistent connection, re-opened forever with exponential backoff."""

    def __init__(
        self,
        label: str,
        connect: Callable[[], Awaitable[None]],
        close: Callable[[], Awaitable[None]],
        healthy: Callable[[], bool],
        *,
        probe: Callable[[], Awaitable[bool]] | None = None,
        probe_interval: float = HEALTH_INTERVAL,
        probe_timeout: float = V2_PROBE_TIMEOUT,
        connect_timeout: float | None = None,
        backoffs: tuple[float, ...] | None = None,
        on_reconnect: Callable[[], None] | None = None,
    ) -> None:
        self.label = label
        self.up = False
        self.last_ok: float | None = None
        self.reconnects = 0
        self.probe_interval = probe_interval
        self.probe_timeout = probe_timeout
        self.connect_timeout = connect_timeout
        self._connect = connect
        self._close = close
        self._healthy = healthy
        self._probe = probe
        self._backoffs = backoffs
        self._on_reconnect = on_reconnect
        self._ever_connected = False
        self._dirty = False
        self._kick = asyncio.Event()
        self._wake = asyncio.Event()
        self._probe_now = asyncio.Event()
        self._last_probe_mono = 0.0
        self._probe_ok_since_connect = False

    def fail(self, reason: object) -> None:
        """Mark the link down (sync, safe from request handlers); run() reconnects."""
        if self.up:
            log.warning("%s lost: %s", self.label, reason)
        self.up = False
        self._dirty = True
        self._kick.set()

    def request_probe(self) -> None:
        """Request an immediate liveness probe if the link is currently up."""
        if self.up and self._probe is not None:
            self._probe_now.set()

    def wake_reconnect(self) -> None:
        """Interrupt reconnect backoff when an external signal says the target is back."""
        if not self.up:
            self._wake.set()

    def _backoff_for(self, attempt: int) -> float:
        if self._backoffs:
            return self._backoffs[min(attempt, len(self._backoffs) - 1)]
        return min(BACKOFF_MAX, BACKOFF_MIN * (2 ** min(attempt, 20)))

    async def _sleep_backoff(self, seconds: float) -> None:
        self._wake.clear()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._wake.wait(), seconds)
        self._wake.clear()

    async def _run_probe(self) -> bool | None:
        assert self._probe is not None
        self._probe_now.clear()
        self._kick.clear()
        probe_task = asyncio.create_task(self._probe())
        kick_task = asyncio.create_task(self._kick.wait())
        try:
            done, _ = await asyncio.wait(
                {probe_task, kick_task},
                timeout=self.probe_timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            for task in (probe_task, kick_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(probe_task, kick_task, return_exceptions=True)

        if not self.up:
            return None
        if probe_task not in done:
            self.fail(f"liveness probe timed out after {self.probe_timeout:.1f}s")
            return False
        if probe_task.cancelled():
            self.fail("liveness probe cancelled")
            return False
        exc = probe_task.exception()
        if exc is not None:
            self.fail(f"liveness probe error: {exc}")
            return False
        if not probe_task.result():
            self.fail("liveness probe failed")
            return False
        self.last_ok = time.time()
        self._last_probe_mono = time.monotonic()
        self._probe_ok_since_connect = True
        return True

    async def run(self) -> None:
        backoff_attempt = 0
        unverified_failures = 0
        while True:
            if self.up and not self._healthy():
                unverified_failures = 0 if self._probe_ok_since_connect else unverified_failures + 1
                self.fail("health check failed")
            if self.up and self._probe is not None and (
                self._probe_now.is_set()
                or time.monotonic() - self._last_probe_mono >= self.probe_interval
            ):
                outcome = await self._run_probe()
                if outcome is True:
                    backoff_attempt = 0
                    unverified_failures = 0
                elif outcome is False:
                    unverified_failures = 0 if self._probe_ok_since_connect else unverified_failures + 1
            if self._dirty:
                self._dirty = False
                await self._close_quietly()
            if not self.up:
                if unverified_failures >= 2:
                    delay = self._backoff_for(backoff_attempt)
                    log.warning("%s flapping; retry in %.0fs", self.label, delay)
                    await self._sleep_backoff(delay)
                    backoff_attempt += 1
                try:
                    if self.connect_timeout is not None:
                        await asyncio.wait_for(self._connect(), self.connect_timeout)
                    else:
                        await self._connect()
                except Exception as exc:
                    await self._close_quietly()
                    delay = self._backoff_for(backoff_attempt)
                    log.warning("%s connect failed (%s); retry in %.0fs", self.label, exc, delay)
                    await self._sleep_backoff(delay)
                    backoff_attempt += 1
                    continue
                was_reconnect = self._ever_connected
                self._ever_connected = True
                if was_reconnect:
                    self.reconnects += 1
                self.up = True
                self.last_ok = time.time()
                self._last_probe_mono = time.monotonic()
                self._probe_ok_since_connect = False
                self._kick.clear()
                self._probe_now.clear()
                if self._probe is None or unverified_failures == 0:
                    backoff_attempt = 0
                log.info("%s %s", self.label, "reconnected" if was_reconnect else "connected")
                if was_reconnect and self._on_reconnect is not None:
                    try:
                        self._on_reconnect()
                    except Exception as exc:
                        log.debug("%s on_reconnect: %s", self.label, exc)
            wait_s = HEALTH_INTERVAL
            if self._probe is not None:
                wait_s = min(
                    HEALTH_INTERVAL,
                    max(0.0, self.probe_interval - (time.monotonic() - self._last_probe_mono)),
                )
            await self._wait(wait_s)
            if self._probe is None and self.up and self._healthy():
                unverified_failures = 0

    async def close(self) -> None:
        self.up = False
        self._dirty = False
        await self._close_quietly()

    async def _close_quietly(self) -> None:
        try:
            await self._close()
        except Exception as exc:
            log.debug("%s close: %s", self.label, exc)

    async def _wait(self, seconds: float) -> None:
        if self._probe is None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._kick.wait(), seconds)
            self._kick.clear()
            return
        kick_task = asyncio.create_task(self._kick.wait())
        probe_task = asyncio.create_task(self._probe_now.wait())
        try:
            await asyncio.wait(
                {kick_task, probe_task},
                timeout=seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            for task in (kick_task, probe_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(kick_task, probe_task, return_exceptions=True)
        self._kick.clear()


class Shield:
    """Both transports and the polled state for one Shield TV."""

    def __init__(self, cfg: ShieldConfig, bridge: Config) -> None:
        self.cfg = cfg
        self._bridge = bridge
        self._remote: Any = None
        self._dev: Any = None
        self._adb_lock = asyncio.Lock()
        self.v2 = Link(
            f"{cfg.name} v2",
            self._v2_connect,
            self._v2_close,
            self._v2_healthy,
            probe=lambda: self._v2_probe(),
            probe_interval=V2_PROBE_INTERVAL,
            probe_timeout=V2_PROBE_TIMEOUT,
            connect_timeout=V2_CONNECT_TIMEOUT,
            backoffs=V2_BACKOFFS,
        )
        self.adb = Link(
            f"{cfg.name} adb",
            self._adb_connect,
            self._adb_close,
            self._adb_healthy,
            on_reconnect=self._on_adb_reconnect,
        )
        self.awake: bool | None = None
        self.app: str | None = None
        self.now_playing: dict[str, Any] = parse_media_session("")
        self.art_path = ""
        self._art_cfg = dict(bridge.art)
        self._plex_thumb = ""
        self._warned_plex_players: set[str] = set()
        self._art_key: tuple[Any, ...] | None = None
        self._art_task: asyncio.Task[None] | None = None
        self._last_logged_state: dict[str, Any] | None = None
        self.art = self._make_art(bridge)
        self._tasks: list[asyncio.Task[None]] = []

    def start(self) -> None:
        coros = (self.v2.run(), self.adb.run(), self._poll_loop())
        self._tasks = [asyncio.create_task(c) for c in coros]

    async def stop(self) -> None:
        tasks = list(self._tasks)
        if self._art_task is not None and not self._art_task.done():
            tasks.append(self._art_task)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        await self.v2.close()
        await self.adb.close()

    def status(self) -> dict[str, Any]:
        return {
            "shield": self.cfg.name,
            "v2_connected": self.v2.up,
            "v2_last_ok": None if self.v2.last_ok is None else round(self.v2.last_ok, 3),
            "v2_reconnects": self.v2.reconnects,
            "adb_connected": self.adb.up,
            "awake": self.awake,
            "app": self.app,
            "now_playing": self.now_playing,
            "art": self.art_path,
            "version": VERSION,
        }

    # -- Remote v2 (key presses)
    async def _v2_connect(self) -> None:
        from androidtvremote2 import AndroidTVRemote

        if self._remote is not None:
            await self._v2_close()
        remote = AndroidTVRemote(CLIENT_NAME, self._bridge.cert, self._bridge.key, self.cfg.host)
        try:
            await remote.async_generate_cert_if_missing()
            await remote.async_connect()
        except BaseException:
            with contextlib.suppress(Exception):
                await _disconnect_remote(remote)
            raise
        self._remote = remote
        lost = getattr(getattr(remote, "_remote_message_protocol", None), "on_con_lost", None)
        if lost is not None:
            lost.add_done_callback(lambda fut, r=remote: self._on_v2_con_lost(r, fut))

    def _on_v2_con_lost(self, remote: Any, fut: asyncio.Future[Any]) -> None:
        """The library closed the socket (peer close, error, or its 16 s idle timeout)."""
        if remote is not self._remote:
            return  # an old remote we already replaced or closed ourselves
        reason = "cancelled" if fut.cancelled() else (fut.result() or "closed by peer")
        self.v2.fail(f"connection closed: {reason}")

    async def _v2_close(self) -> None:
        remote, self._remote = self._remote, None
        if remote is not None:
            await _disconnect_remote(remote)

    def _v2_healthy(self) -> bool:
        """True only while the remote's socket is open.

        AndroidTVRemote has no liveness flag of its own (0.3.x has no is_available),
        so read its RemoteProtocol: on_con_lost resolves and the transport closes when
        the socket drops, including the library's idle close after missed pings.
        androidtvremote2 is pinned in requirements.txt; recheck this on any bump.
        """
        proto = getattr(self._remote, "_remote_message_protocol", None)
        if proto is None:
            return False
        lost = getattr(proto, "on_con_lost", None)
        if lost is None or lost.done():
            return False
        transport = getattr(proto, "transport", None)
        return transport is not None and not transport.is_closing()

    async def _v2_probe(self) -> bool:
        return self._v2_healthy()

    def _on_adb_reconnect(self) -> None:
        if self.v2.up or self._remote is not None:
            self.v2.fail("adb reconnected")
        else:
            self.v2.wake_reconnect()

    def send_key(self, key: str, direction: str = "SHORT") -> None:
        if not self.v2.up or self._remote is None:
            raise LinkDown("remote v2 not connected")
        if not self._v2_healthy():
            # Writing to a closed transport is silently dropped; refuse and reconnect.
            self.v2.fail("socket closed")
            raise LinkDown("remote v2 not connected")
        try:
            self._remote.send_key_command(key, direction)
        except Exception as exc:
            self.v2.fail(exc)
            raise LinkDown(f"remote v2 send failed: {exc}") from exc

    # -- ADB over TCP (launch, state, wake fallback)
    async def _adb_connect(self) -> None:
        from adb_shell.adb_device_async import AdbDeviceTcpAsync
        from adb_shell.auth.sign_pythonrsa import PythonRSASigner

        signer = PythonRSASigner.FromRSAKeyPath(self._bridge.adbkey)
        dev = AdbDeviceTcpAsync(self.cfg.host, self.cfg.adb_port, default_transport_timeout_s=9.0)
        try:
            await dev.connect(rsa_keys=[signer], auth_timeout_s=10.0)
        except Exception:
            with contextlib.suppress(Exception):
                await dev.close()
            raise
        self._dev = dev

    async def _adb_close(self) -> None:
        dev, self._dev = self._dev, None
        if dev is not None:
            await dev.close()

    def _adb_healthy(self) -> bool:
        return self._dev is not None and bool(getattr(self._dev, "available", True))

    async def adb_shell(self, command: str) -> str:
        if not self.adb.up or self._dev is None:
            raise LinkDown("adb not connected")
        async with self._adb_lock:
            try:
                return await asyncio.wait_for(self._dev.shell(command), SHELL_TIMEOUT)
            except Exception as exc:
                self.adb.fail(exc)
                raise LinkDown(f"adb command failed: {exc}") from exc

    async def wake(self) -> str:
        try:
            self.send_key("WAKEUP")
            return "v2"
        except LinkDown as exc:
            log.info("%s: v2 wake unavailable (%s); using ADB", self.cfg.name, exc)
        await self.adb_shell("input keyevent KEYCODE_WAKEUP")
        return "adb"

    async def launch(self, package: str) -> str:
        if not PACKAGE_RE.fullmatch(package):
            raise ValueError("invalid package name")
        return await self.adb_shell(
            f"monkey -p {package} -c android.intent.category.LEANBACK_LAUNCHER 1")

    # -- cover art
    def _make_art(self, bridge: Config) -> Any:
        try:
            from art import ArtResolver
        except Exception as exc:  # art is optional; the bridge works without Pillow
            log.warning("cover art disabled: %s", exc)
            return None
        return ArtResolver(bridge.art, Path(bridge.adbkey).resolve().parent / "art-cache", self._pull_apk)

    async def _pull_apk(self, package: str) -> bytes | None:
        listing = await self.adb_shell(f"pm path {package}")
        paths = re.findall(r"package:(\S+\.apk)", listing)
        if not paths:
            return None
        remote = next((p for p in paths if p.endswith("base.apk")), paths[0])
        if not self.adb.up or self._dev is None:
            raise LinkDown("adb not connected")
        buf = io.BytesIO()
        async with self._adb_lock:
            try:
                await asyncio.wait_for(self._dev.pull(remote, buf), 180.0)
            except Exception as exc:
                self.adb.fail(exc)
                raise LinkDown(f"adb pull failed: {exc}") from exc
        return buf.getvalue()

    @staticmethod
    def _player_match_score(cfg: ShieldConfig, player: dict[str, Any]) -> int:
        title = str(player.get("title", "")).lower()
        product = str(player.get("product", "")).lower()
        machine = str(player.get("machineIdentifier", "")).lower()
        want_id = cfg.plex_machine_id.strip().lower()
        if want_id:
            return 4 if want_id in machine else 0
        want_name = cfg.plex_name.strip().lower()
        if want_name and want_name in title:
            return 4
        if (cfg.host and player.get("address") == cfg.host) or (cfg.name and cfg.name.lower() in title):
            return 3
        if "shield" in title or "plex for android (tv)" in product or "com-plexapp-android" in machine:
            return 2
        return 0

    def _matches_shield(self, player: dict[str, Any]) -> int:
        score = self._player_match_score(self.cfg, player)
        if score <= 0:
            return 0
        # Never claim a player that explicitly identifies another Shield in config.json.
        for other in self._bridge.shields.values():
            if other.name != self.cfg.name and self._player_match_score(other, player) >= 3:
                return 0
        return score

    async def _fetch_plex_sessions(self, base: str, token: str) -> bytes | None:
        import aiohttp

        headers = {"X-Plex-Token": token, "Accept": "application/json"}
        timeout = aiohttp.ClientTimeout(total=4)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(f"{base.rstrip('/')}/status/sessions", headers=headers) as resp:
                if resp.status != 200:
                    return None
                return await resp.read()

    @staticmethod
    def _format_plex_item(item: dict[str, Any], pstate: str) -> tuple[dict[str, Any], str]:
        kind = str(item.get("type") or "")
        if kind == "episode":
            title = str(item.get("grandparentTitle") or item.get("title") or "").strip()
            p_idx, idx = item.get("parentIndex"), item.get("index")
            se = (
                f"S{int(p_idx):02d}E{int(idx):02d}"
                if (isinstance(p_idx, int) and not isinstance(p_idx, bool)
                    and isinstance(idx, int) and not isinstance(idx, bool))
                else ""
            )
            ep = str(item.get("title") or "").strip()
            artist = f"{se} · {ep}" if (se and ep) else (ep or se)
            album = str(item.get("parentTitle") or "").strip()
            thumb = str(item.get("grandparentThumb") or item.get("parentThumb") or item.get("thumb") or "")
        elif kind == "track":
            title = str(item.get("title") or "").strip()
            artist = str(item.get("grandparentTitle") or item.get("originalTitle") or "").strip()
            album = str(item.get("parentTitle") or "").strip()
            thumb = str(item.get("parentThumb") or item.get("thumb") or item.get("grandparentThumb") or "")
        else:
            title = str(item.get("title") or "").strip()
            artist = str(item.get("year") or "").strip()
            album = str(item.get("tagline") or "").strip()
            thumb = str(item.get("thumb") or "")
        return (
            {
                "state": pstate,
                "title": title or None,
                "artist": artist or None,
                "album": album or None,
                "app": "com.plexapp.android",
            },
            thumb,
        )

    async def _plex_now_playing(self) -> tuple[dict[str, Any], str] | None:
        base, token = self._art_cfg.get("plex_url"), self._art_cfg.get("plex_token")
        if not base or not token:
            return None
        raw = await self._fetch_plex_sessions(str(base), str(token))
        if not raw:
            return None
        items = (json.loads(raw).get("MediaContainer") or {}).get("Metadata") or []
        best: tuple[tuple[int, int], dict[str, Any], str] | None = None
        for item in items:
            player = item.get("Player") or {}
            raw_state = str(player.get("state", "")).lower()
            if raw_state not in ("playing", "paused", "buffering"):
                continue
            score = self._matches_shield(player)
            if score <= 0:
                continue
            is_playing = 1 if raw_state in ("playing", "buffering") else 0
            rank = (score, is_playing)
            if best is None or rank > best[0]:
                pstate = "playing" if is_playing else "paused"
                best = (rank, item, pstate)
        if best is None:
            return None
        if best[0][0] == 2 and len(self._bridge.shields) > 1:
            player = best[1].get("Player") or {}
            mid = str(player.get("machineIdentifier") or "")
            if mid not in self._warned_plex_players:
                self._warned_plex_players.add(mid)
                log.info(
                    "%s matched Plex player generically (title=%r machineIdentifier=%r); "
                    "set plex_machine_id in config.json to pin each Shield",
                    self.cfg.name,
                    player.get("title"),
                    mid,
                )
        return self._format_plex_item(best[1], best[2])

    async def _resolve_art(self, key: tuple[Any, ...], thumb: str = "") -> None:
        app, title, artist, album = key
        art_id = await self.art.resolve(app, title, artist, album, thumb=thumb)
        if key == self._art_key:
            self.art_path = f"/art/{art_id}" if art_id else ""

    def _update_art(self) -> None:
        if self.art is None:
            self._art_key, self.art_path = None, ""
            return
        np = self.now_playing
        if np.get("state") in ("playing", "paused") and np.get("title"):
            key = (
                np.get("app") or self.app or "",
                np.get("title") or "",
                np.get("artist") or "",
                np.get("album") or "",
            )
        elif self.awake is not False and self.app:
            key = (self.app, "", "", "")
        else:
            self._art_key, self.art_path = None, ""
            return
        if key == self._art_key:
            # Only retry on fallback TTL when a real title exists to match Plex/iTunes posters;
            # app-only idle tiles reuse their art_id instead of churning URLs every FALLBACK_TTL.
            if (self._art_task is None or self._art_task.done()) and (
                not self.art_path or (bool(key[1]) and self.art.fallback_expired(key[0], key[1], key[2]))
            ):
                self._art_task = asyncio.create_task(self._resolve_art(key, self._plex_thumb))
            return
        self._art_key, self.art_path = key, ""
        if self._art_task is not None and not self._art_task.done():
            self._art_task.cancel()
        self._art_task = asyncio.create_task(self._resolve_art(key, self._plex_thumb))

    # -- polling
    async def _poll_loop(self) -> None:
        while True:
            try:
                await self.poll_once()
            except Exception as exc:  # the poller must never die
                log.debug("%s poll: %s", self.cfg.name, exc)
            await asyncio.sleep(self._bridge.poll_seconds)

    def _state_fields(self) -> dict[str, Any] | None:
        if self.awake is None and not self.app and not self.now_playing:
            return None
        np = self.now_playing or {}
        title = np.get("title")
        if isinstance(title, str) and len(title) > 80:
            title = title[:77] + "..."
        return {
            "awake": self.awake,
            "app": self.app or None,
            "playback": np.get("state") or "none",
            "media_app": np.get("app") or None,
            "title": title or None,
        }

    @staticmethod
    def _state_context(state: dict[str, Any], exclude: set[str] | frozenset[str] = frozenset()) -> str:
        parts = []
        for k in ("awake", "app", "playback", "title"):
            if k in exclude:
                continue
            v = state.get(k)
            if v is not None or k in ("awake", "playback"):
                parts.append(f"{k}={v}")
        media_app = state.get("media_app")
        if "media_app" not in exclude and media_app and media_app != state.get("app"):
            parts.append(f"media_app={media_app}")
        return " ".join(parts)

    def _log_state_transition(self) -> None:
        cur = self._state_fields()
        prev = self._last_logged_state
        if cur == prev:
            return
        self._last_logged_state = cur
        if cur is None:
            log.info(
                "state %s state: active -> offline (prev_awake=%s prev_app=%s)",
                self.cfg.name,
                prev.get("awake") if prev else None,
                prev.get("app") if prev else None,
            )
            return
        if prev is None:
            lead = next((k for k in ("awake", "app", "playback") if cur.get(k) is not None), "playback")
            ctx = self._state_context(cur, exclude={lead})
            log.info("state %s %s: None -> %s%s", self.cfg.name, lead, cur[lead], f" ({ctx})" if ctx else "")
            return
        changes = [(k, prev[k], cur[k]) for k in ("awake", "app", "playback", "title") if prev[k] != cur[k]]
        if not changes and prev.get("media_app") != cur.get("media_app"):
            changes = [("media_app", prev.get("media_app"), cur.get("media_app"))]
        if not changes:
            return
        diff = ", ".join(f"{k}: {old} -> {new}" for k, old, new in changes)
        ctx = self._state_context(cur, exclude={k for k, _, _ in changes})
        log.info("state %s %s%s", self.cfg.name, diff, f" ({ctx})" if ctx else "")

    def _clear_state(self) -> None:
        self.awake = None
        self.app = ""
        self.now_playing = {}
        self._plex_thumb = ""
        self._update_art()
        self._log_state_transition()

    async def poll_once(self) -> None:
        if not self.adb.up:
            self._clear_state()
            return
        try:
            wake_text = await self.adb_shell("dumpsys power | grep mWakefulness=")
            focus_text = await self.adb_shell("dumpsys window | grep mCurrentFocus")
            media_text = await self.adb_shell("dumpsys media_session")
        except LinkDown:
            self._clear_state()
            return
        prev_awake = self.awake
        awake = parse_wakefulness(wake_text)
        if awake is not None:
            self.awake = awake
            if prev_awake is False and awake is True:
                self.v2.request_probe()
        self.app = parse_focus(focus_text)
        np = parse_media_session(media_text, self.app)
        plex_thumb = ""
        if self.app == "com.plexapp.android":
            try:
                plex_res = await self._plex_now_playing()
            except Exception as exc:  # noqa: BLE001
                log.debug("%s plex now playing: %s", self.cfg.name, exc)
                plex_res = None
            if plex_res is not None:
                np, plex_thumb = plex_res
        self.now_playing = np
        self._plex_thumb = plex_thumb
        self._update_art()
        self._log_state_transition()


# ---------------------------------------------------------------- HTTP

def thumbnail_jpeg(data: bytes, width: int) -> tuple[bytes, str]:
    """Scale an art image to at most width x width and return it as a JPEG (quality 82)."""
    from PIL import Image  # art needs Pillow anyway; imported here so the bridge runs without it
    img = Image.open(io.BytesIO(data)).convert("RGB")
    img.thumbnail((width, width), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=82, optimize=True)
    return out.getvalue(), "image/jpeg"


def token_ok(header: str, token: str) -> bool:
    """Constant-time check of 'Authorization: Bearer <token>'. Empty token refuses all."""
    if not token:
        return False
    return hmac.compare_digest(header.encode(), f"Bearer {token}".encode())


def make_app(bridge: Config, shields: dict[str, Shield]) -> web.Application:
    from aiohttp import web

    default = next(iter(shields))

    def error(status: int, message: str) -> web.Response:
        return web.json_response({"ok": False, "error": message}, status=status)

    @web.middleware
    async def guard(request: web.Request, handler: Any) -> web.StreamResponse:
        if request.path == "/healthz" or request.path.startswith("/art/"):
            return await handler(request)
        if not token_ok(request.headers.get("Authorization", ""), bridge.token):
            return error(401, "unauthorized")
        if request.path == "/v1/shields":
            return await handler(request)
        shield = shields.get(request.query.get("shield", default))
        if shield is None:
            return error(404, "unknown shield")
        request["shield"] = shield
        return await handler(request)

    async def status(request: web.Request) -> web.Response:
        return web.json_response(request["shield"].status())

    async def shield_list(_request: web.Request) -> web.Response:
        return web.json_response({"shields": list(shields), "default": default})

    async def key(request: web.Request) -> web.Response:
        name = request.query.get("name", "")
        if name not in ALLOWED_KEYS:
            return error(400, "unknown key name")
        try:
            d = {"start": "START_LONG", "end": "END_LONG"}.get(request.query.get("dir", ""), "SHORT")
            request["shield"].send_key(name, d)
        except LinkDown as exc:
            return error(503, str(exc))
        return web.json_response({"ok": True, "key": name})

    async def wake(request: web.Request) -> web.Response:
        try:
            via = await request["shield"].wake()
        except LinkDown as exc:
            return error(503, str(exc))
        return web.json_response({"ok": True, "via": via})

    async def sleep(request: web.Request) -> web.Response:
        try:
            request["shield"].send_key("SLEEP")
        except LinkDown as exc:
            return error(503, str(exc))
        return web.json_response({"ok": True})

    async def launch(request: web.Request) -> web.Response:
        package = request.query.get("package", "")
        try:
            output = await request["shield"].launch(package)
        except ValueError:
            return error(400, "invalid package name")
        except LinkDown as exc:
            return error(503, str(exc))
        if "Events injected" not in output:
            return web.json_response(
                {"ok": False, "error": "launch failed", "output": output[-300:]}, status=502)
        return web.json_response({"ok": True})

    async def art_image(request: web.Request) -> web.Response:
        art_id = request.match_info["art_id"]
        for shield in shields.values():
            found = shield.art.get(art_id) if shield.art is not None else None
            if found:
                body, ctype = found
                width = request.query.get("w", "")
                if width.isdigit():
                    # 0.4.3: ?w=N returns a small JPEG (N clamped 32..512) for drivers that inline art.
                    body, ctype = await asyncio.get_running_loop().run_in_executor(
                        None, thumbnail_jpeg, body, max(32, min(512, int(width))))
                return web.Response(body=body, content_type=ctype,
                                    headers={"Cache-Control": "max-age=3600"})
        return web.Response(status=404)

    async def healthz(_request: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    async def start_shields(_app: web.Application) -> None:
        for shield in shields.values():
            shield.start()

    async def stop_shields(_app: web.Application) -> None:
        for shield in shields.values():
            await shield.stop()

    app = web.Application(middlewares=[guard])
    app.router.add_get("/v1/shields", shield_list)
    app.router.add_get("/v1/status", status)
    app.router.add_post("/v1/key", key)
    app.router.add_post("/v1/wake", wake)
    app.router.add_post("/v1/sleep", sleep)
    app.router.add_post("/v1/launch", launch)
    app.router.add_get("/healthz", healthz)
    app.router.add_get("/art/{art_id}", art_image)
    app.on_startup.append(start_shields)
    app.on_cleanup.append(stop_shields)
    return app


# ---------------------------------------------------------------- main

def ensure_adb_key(path: str) -> None:
    if Path(path).exists() and Path(path + ".pub").exists():
        return
    from adb_shell.auth.keygen import keygen

    keygen(path)
    log.info("generated ADB key pair at %s", path)


SAMPLE_PAUSED = """\
  Sessions Stack - have 2 sessions:
    package=com.plexapp.android
    state=PlaybackState {state=1, position=0}
    metadata: size=3, description=Home, null, null
    package=com.spotify.music
    state=PlaybackState {state=2, position=41000}
    metadata: size=22, description=how it starts, elijah, null
"""

SAMPLE_MIXED = SAMPLE_PAUSED + """\
    package=com.google.android.youtube.tv
    state=PlaybackState {state=3, position=1200}
    metadata: size=22, description=Hello, world, The Band, Album Name
"""

SAMPLE_STOPPED = """\
    package=com.plexapp.android
    state=PlaybackState {state=1, position=0}
    metadata: size=3, description=Home, null, null
"""


def selftest() -> int:
    paused = {"app": "com.spotify.music", "state": "paused",
              "title": "how it starts", "artist": "elijah", "album": None}
    playing = {"app": "com.google.android.youtube.tv", "state": "playing",
               "title": "Hello, world", "artist": "The Band", "album": "Album Name"}
    none = {"app": None, "state": "none", "title": None, "artist": None, "album": None}
    cases: list[tuple[str, object, object]] = [
        ("wake awake", parse_wakefulness("  mWakefulness=Awake"), True),
        ("wake asleep", parse_wakefulness("mWakefulness=Asleep"), False),
        ("wake absent", parse_wakefulness(""), None),
        ("focus", parse_focus("mCurrentFocus=Window{1a2 u0 com.plexapp.android/com.plexapp.Main}"),
         "com.plexapp.android"),
        ("focus null", parse_focus("mCurrentFocus=null"), None),
        ("media paused", parse_media_session(SAMPLE_PAUSED), paused),
        ("media playing wins over paused", parse_media_session(SAMPLE_MIXED), playing),
        ("media stopped is none", parse_media_session(SAMPLE_STOPPED), none),
        ("media empty", parse_media_session(""), none),
        ("token ok", token_ok("Bearer abc", "abc"), True),
        ("token wrong", token_ok("Bearer abd", "abc"), False),
        ("token empty refuses all", token_ok("Bearer ", ""), False),
        ("package ok", bool(PACKAGE_RE.fullmatch("com.plexapp.android")), True),
        ("package injection refused", bool(PACKAGE_RE.fullmatch("x;rm -rf /")), False),
    ]
    failed = 0
    for label, got, want in cases:
        if got != want:
            failed += 1
            print(f"FAIL {label}: got {got!r}, want {want!r}")
    print(f"selftest: {len(cases) - failed}/{len(cases)} passed")
    return 1 if failed else 0


def configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stdout,
    )
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)


def main(argv: list[str]) -> int:
    if "--selftest" in argv:
        return selftest()
    configure_logging()
    bridge = load_config(Path(argv[1] if len(argv) > 1 else "config.json"))
    if not bridge.token:
        log.warning("token is empty: every request will be refused")
    ensure_adb_key(bridge.adbkey)
    from aiohttp import web

    shields = {name: Shield(cfg, bridge) for name, cfg in bridge.shields.items()}
    web.run_app(make_app(bridge, shields), host=bridge.listen_host,
                port=bridge.listen_port, print=None)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
