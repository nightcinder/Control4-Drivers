"""Fake dls-actuator 0.3.0 TCP server for the runtime judge (spec 9.1, protocol 1).

An asyncio server on 127.0.0.1 that speaks protocol 1 the way the driver
does: AUTH (5 s limit, takeover by a newer AUTH), A line after AUTH,
WATCH/WATCH+ (OK, then L and R lines), SNAP (L, R, END), PING/PONG, SET/CCT
with OK/ERR answers, spontaneous L/S/A lines, the <n> counter per bootId,
the 200-byte line limit and the Automation switch.

The physical lights are the round-2..4 judge's light model
(tests/judge/judge_actuator.FakeActuator), imported read-only: two command
lanes, a gap between device commands, Lutron single reports, LIFX ramp
progress. Fault knobs live in chaos.Chaos.

Ground truth for the tests is `log`: every line received and sent, with its
monotonic time and connection id. Tests never read the runtime's state.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import random
import time
from types import SimpleNamespace
from typing import Any

from chaos import Chaos
from judge_actuator import FakeActuator

MAX_LINE = 200


@dataclass
class Conn:
    cid: int
    writer: asyncio.StreamWriter
    opened: float
    authed: bool = False
    closed: bool = False
    closed_at: float | None = None
    boot_id: str = ""
    a_lines: list[tuple[float, str]] = field(default_factory=list)
    outq: Any = None  # asyncio.Queue of bytes, created on the first write


@dataclass
class LogLine:
    t: float
    cid: int
    dir: str  # "rx" (brain to actuator) | "tx" (actuator to brain)
    line: str


class FakeActuatorServer:
    def __init__(self, config: Any, *, token: str, clock: Any, automation: bool = True,
                 boot_id: str = "boot1", driver_version: str = "0.3.0", seed: int = 0,
                 auth_timeout_s: float = 5.0, pump_s: float = 0.02, gap_s: float = 0.1,
                 chaos: Chaos | None = None, extra_ids: tuple[int, ...] = ()) -> None:
        self.config = config
        self.token = token
        self.clock = clock
        self.automation = automation
        self.boot_id = boot_id
        self._boot_seq = 1
        self.driver_version = driver_version
        self.rng = random.Random(seed)
        self.auth_timeout_s = auth_timeout_s
        self.pump_s = pump_s
        self.chaos = chaos or Chaos()
        self.fa = FakeActuator(config, gap_s=gap_s, seed=seed)
        self.fa.connected = True
        self.extra_ids = set(extra_ids)
        self.watched: set[int] = set()
        self.n = 0
        self.brain: Conn | None = None
        self.conns: list[Conn] = []
        self.log: list[LogLine] = []
        self.connect_times: list[float] = []
        self.seq_conn: dict[int, Conn] = {}
        self._server: asyncio.AbstractServer | None = None
        self._pump_task: asyncio.Task | None = None
        self._held: tuple[Conn, str] | None = None
        self._tasks: set[asyncio.Task] = set()
        self.port = 0

    # ------------------------------------------------------------ lifecycle
    async def start(self) -> int:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        self._pump_task = asyncio.ensure_future(self._pump())
        return self.port

    async def close(self) -> None:
        if self._pump_task is not None:
            self._pump_task.cancel()
        if self._server is not None:
            self._server.close()
        for c in list(self.conns):
            self._close(c)
        for t in list(self._tasks):
            t.cancel()
        if self._server is not None:
            try:
                await asyncio.wait_for(self._server.wait_closed(), 1.0)
            except Exception:
                pass

    async def stop_listening(self) -> None:
        """Stop accepting connections (the actuator is down); open ones are closed."""
        if self._server is not None:
            self._server.close()
            self._server = None
        for c in list(self.conns):
            self._close(c)

    async def listen_again(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", self.port)

    # ------------------------------------------------------------ helpers for tests
    def rx(self, cid: int | None = None) -> list[LogLine]:
        return [ln for ln in self.log if ln.dir == "rx" and (cid is None or ln.cid == cid)]

    def tx(self, cid: int | None = None) -> list[LogLine]:
        return [ln for ln in self.log if ln.dir == "tx" and (cid is None or ln.cid == cid)]

    def device_lines(self) -> list[LogLine]:
        return [ln for ln in self.rx() if ln.line.split(" ", 1)[0] in ("SET", "CCT")]

    def authed_conns(self) -> list[Conn]:
        return [c for c in self.conns if c.authed]

    def new_boot(self) -> None:
        self._boot_seq += 1
        self.boot_id = f"boot{self._boot_seq}"
        self.n = 0

    def set_automation(self, on: bool) -> None:
        self.automation = on
        self.fa.automation = on
        if self.brain is not None and not self.brain.closed:
            self._send(self.brain, f"A {'on' if on else 'off'}")

    def send_scene(self, room: str, scene: str) -> None:
        if self.brain is not None and not self.brain.closed:
            self._send(self.brain, f"S {self._next_n()} {room} {scene}")

    def send_raw(self, line: str) -> None:
        if self.brain is not None and not self.brain.closed:
            self._send(self.brain, line, raw=True)

    def hand(self, light_id: int, level: int, fade_ms: int = 0) -> None:
        self.fa.hand(light_id, level, self.clock.now(), fade_ms)

    def drop_brain(self) -> None:
        if self.brain is not None:
            self._close(self.brain)

    # ------------------------------------------------------------ wire
    def _write(self, c: Conn, data: bytes) -> None:
        """Queue bytes on the connection's own writer task, so split writes keep line order."""
        if c.closed:
            return
        if c.outq is None:
            c.outq = asyncio.Queue()
            t = asyncio.ensure_future(self._writer(c))
            self._tasks.add(t)
            t.add_done_callback(self._tasks.discard)
        c.outq.put_nowait(data)

    async def _writer(self, c: Conn) -> None:
        while True:
            data = await c.outq.get()
            if data is None:          # _close(): flush what was queued before it, then close
                try:
                    c.writer.close()
                except Exception:
                    pass
                return
            try:
                if self.chaos.split_writes and len(data) > 2:
                    cut = max(1, len(data) // 2)
                    c.writer.write(data[:cut])
                    await c.writer.drain()
                    await asyncio.sleep(0.003)
                    c.writer.write(data[cut:])
                else:
                    c.writer.write(data)
                if c.outq.empty():
                    await c.writer.drain()
            except Exception:
                self._close(c)
                try:
                    c.writer.close()
                except Exception:
                    pass
                return

    def _send(self, c: Conn, line: str, raw: bool = False) -> None:
        if c.closed:
            return
        self.log.append(LogLine(time.monotonic(), c.cid, "tx", line))
        if line.startswith("A ") or line.startswith("PONG "):
            c.a_lines.append((time.monotonic(), line.split()[1]))
        end = "\r\n" if self.rng.random() < 0.2 else "\n"   # the driver may send CRLF; the brain strips \r
        self._write(c, (line + end).encode())

    def _close(self, c: Conn) -> None:
        if c.closed:
            return
        c.closed = True
        c.closed_at = time.monotonic()
        if c.outq is not None:
            c.outq.put_nowait(None)   # the writer task sends what is queued, then closes
        else:
            try:
                c.writer.close()
            except Exception:
                pass
        if self.brain is c:
            self.brain = None
            # spec 9.1 "Sessions": queued commands are dropped without an answer
            self.fa.prio.clear()
            self.fa.normal.clear()
            self.seq_conn = {s: cc for s, cc in self.seq_conn.items() if cc is not c}

    def _next_n(self) -> int:
        self.n += 1
        return self.n

    @staticmethod
    def _fmt(v) -> str:
        return "-" if v is None else str(int(v))

    def _l_line(self, lid: int, now) -> str:
        lt = self.fa.lights.get(lid)
        if lt is None:
            return f"L {self._next_n()} {lid} - - - -"
        rep = self.fa.report_for(lt, now)
        return self._l_from_report(rep)

    def _l_from_report(self, rep) -> str:
        return (f"L {self._next_n()} {rep.light_id} {self._fmt(rep.level)} {self._fmt(rep.target)} "
                f"{self._fmt(rep.kelvin)} {self._fmt(rep.ramp_left_ms)}")

    def _r_lines(self, ids) -> list[str]:
        out = []
        for lid in sorted(ids):
            lt = self.fa.lights.get(lid)
            if lt is not None and lt.kind == "lifx" and lt.krange is not None:
                out.append(f"R {lid} {lt.krange[0]} {lt.krange[1]}")
        return out

    def _send_l(self, c: Conn, line: str, spontaneous: bool = True) -> None:
        ch = self.chaos
        if ch.jump_n and spontaneous:
            parts = line.split(" ")
            self.n += ch.jump_n
            parts[1] = str(int(parts[1]) + ch.jump_n)
            line = " ".join(parts)
            ch.jump_n = 0
        if spontaneous or ch.in_answers:
            if ch.drop_l and self.rng.random() < ch.drop_l:
                return
            if ch.reorder_l and self._held is None and self.rng.random() < ch.reorder_l:
                self._held = (c, line)
                return
            if ch.delay_l_s and spontaneous:
                async def later(c=c, line=line):
                    await asyncio.sleep(ch.delay_l_s)
                    self._send(c, line)
                t = asyncio.ensure_future(later())
                self._tasks.add(t)
                t.add_done_callback(self._tasks.discard)
                return
        self._send(c, line)
        if (spontaneous or ch.in_answers) and ch.dup_l and self.rng.random() < ch.dup_l:
            self._send(c, line)
        if self._held is not None and self._held[1] != line:
            hc, hl = self._held
            self._held = None
            self._send(hc, hl)

    # ------------------------------------------------------------ connection
    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        c = Conn(cid=len(self.conns) + 1, writer=writer, opened=time.monotonic())
        self.conns.append(c)
        self.connect_times.append(c.opened)
        if self.chaos.new_boot_on_connect:
            self.new_boot()
        buf = b""
        try:
            while not c.closed:
                timeout = None
                if not c.authed and not self.chaos.silent:
                    timeout = max(0.0, c.opened + self.auth_timeout_s - time.monotonic())
                try:
                    data = await asyncio.wait_for(reader.read(4096), timeout)
                except asyncio.TimeoutError:
                    break  # unauthenticated for too long: closed
                if not data:
                    break
                buf += data
                while b"\n" in buf and not c.closed:
                    raw, buf = buf.split(b"\n", 1)
                    if len(raw.rstrip(b"\r")) > MAX_LINE:
                        self._close(c)
                        break
                    line = raw.rstrip(b"\r").decode("utf-8", "replace")
                    if not line:
                        continue
                    self.log.append(LogLine(time.monotonic(), c.cid, "rx", line))
                    if self.chaos.silent:
                        continue
                    await self._line(c, line)
                if len(buf) > MAX_LINE:
                    break
        except (ConnectionError, OSError):
            pass
        finally:
            self._close(c)

    async def _line(self, c: Conn, line: str) -> None:
        parts = line.split()
        head = parts[0] if parts else ""
        if not c.authed:
            if head == "AUTH" and len(parts) == 3 and parts[1] == self.token and parts[2] == "1" \
                    and not self.chaos.refuse_auth:
                old = self.brain
                c.authed = True
                c.boot_id = self.boot_id
                self.brain = c
                if old is not None and old is not c:
                    self._close(old)
                self._send(c, f"OK {self.driver_version} {self.boot_id}")
                self._send(c, f"A {'on' if self.automation else 'off'}")
                if self.chaos.close_after_s:
                    async def closer(c=c):
                        await asyncio.sleep(self.chaos.close_after_s)
                        self._close(c)
                    t = asyncio.ensure_future(closer())
                    self._tasks.add(t)
                    t.add_done_callback(self._tasks.discard)
            else:
                self._send(c, "ERR AUTH")
                self._close(c)
            return
        if c is not self.brain:
            return
        if head == "AUTH":
            self._send(c, "ERR")
        elif head in ("WATCH", "WATCH+"):
            await self._watch(c, head, parts)
        elif head == "SNAP" and len(parts) == 1:
            await self._snap(c)
        elif head == "PING" and len(parts) == 1:
            if not self.chaos.no_pong:
                self._send(c, f"PONG {'on' if self.automation else 'off'}")
        elif head in ("SET", "CCT"):
            self._command(c, head, parts)
        else:
            self._send(c, "ERR")

    async def _watch(self, c: Conn, head: str, parts: list[str]) -> None:
        if self.chaos.watch_ok_delay_s:
            await asyncio.sleep(self.chaos.watch_ok_delay_s)
        ids: list[int] = []
        ok = len(parts) == 2 and not self.chaos.watch_err
        if ok:
            try:
                ids = [int(x) for x in parts[1].split(",")]
                ok = bool(ids) and all(x > 0 for x in ids)
            except ValueError:
                ok = False
        if not ok:
            self._send(c, "ERR")
            return
        uniq = sorted(set(ids))
        if head == "WATCH":
            self.watched = set(uniq)
        else:
            self.watched |= set(uniq)
        self._send(c, "OK")
        now = self.clock.now()
        for lid in uniq:
            self._send_l(c, self._l_line(lid, now), spontaneous=False)
        for r in self._r_lines(uniq):
            self._send(c, r)

    async def _snap(self, c: Conn) -> None:
        if self.chaos.snap_delay_s:
            await asyncio.sleep(self.chaos.snap_delay_s)
        if c.closed:
            return
        now = self.clock.now()
        ids = sorted(self.watched)
        cut = None
        if self.chaos.close_mid_snap > 0:
            self.chaos.close_mid_snap -= 1
            cut = len(ids) // 2
        for i, lid in enumerate(ids):
            if cut is not None and i >= cut:
                self._close(c)
                return
            self._send_l(c, self._l_line(lid, now), spontaneous=False)
        if cut is not None:
            self._close(c)
            return
        for r in self._r_lines(ids):
            self._send(c, r)
        self._send(c, "END")

    def _command(self, c: Conn, head: str, parts: list[str]) -> None:
        try:
            seq = int(parts[1])
            lid = int(parts[2])
            value = int(parts[3])
            ms = int(parts[4])
            prio = len(parts) == 6 and parts[5] == "P"
            if len(parts) not in (5, 6) or (len(parts) == 6 and parts[5] != "P"):
                raise ValueError
        except (ValueError, IndexError):
            self._send(c, "ERR")
            return
        if not self.automation:
            self._send(c, f"ERR {seq} OFF")
            return
        if self.chaos.err_next:
            self._send(c, f"ERR {seq} {self.chaos.err_next.pop(0)}")
            return
        if lid not in self.watched or lid not in self.fa.lights:
            self._send(c, f"ERR {seq} LIGHT")
            return
        if not (0 <= ms <= 60000) or (head == "SET" and not (0 <= value <= 100)):
            self._send(c, f"ERR {seq} RANGE")
            return
        self.seq_conn[seq] = c
        self.fa.submit(SimpleNamespace(kind=head, seq=seq, light_id=lid, value=value, fade_ms=ms,
                                       priority=prio, transition="wire"), self.clock.now())

    # ------------------------------------------------------------ device pump
    async def _pump(self) -> None:
        while True:
            await asyncio.sleep(self.pump_s)
            try:
                now = self.clock.now()
                self.fa.run_until(now)
                self.fa.tick(now)
                for _t, seq, ok, reason in self.fa.pop_acks(now):
                    cc = self.seq_conn.pop(seq, None)
                    if cc is not None and cc is self.brain and not cc.closed:
                        self._send(cc, f"OK {seq}" if ok else f"ERR {seq} {reason}")
                for rep in self.fa.pop_reports(now):
                    b = self.brain
                    if b is not None and not b.closed and rep.light_id in self.watched:
                        self._send_l(b, self._l_from_report(rep), spontaneous=True)
            except Exception:  # the fake must never die mid-test
                pass


# ------------------------------------------------------------ wire invariants
def wire_violations(server: FakeActuatorServer, grace_s: float = 0.15) -> list[str]:
    """SET/CCT received while the brain had no `A on` for that session, or before the
    session's reconcile SNAP was answered (spec 9.4, M4, M6; plan RT-13).

    `grace_s`: a command already on the wire when `A off` left is tolerated.
    """
    out: list[str] = []
    by_conn: dict[int, list[LogLine]] = {}
    for ln in server.log:
        by_conn.setdefault(ln.cid, []).append(ln)
    for cid, lines in by_conn.items():
        a_state = "off"
        a_off_at: float | None = None
        snap_open = False
        reconciled = False
        for ln in lines:
            head = ln.line.split(" ", 1)[0]
            if ln.dir == "tx" and head in ("A", "PONG"):
                parts = ln.line.split()
                if len(parts) == 2:
                    if parts[1] == "off" and a_state == "on":
                        a_off_at = ln.t
                    a_state = parts[1]
            elif ln.dir == "rx" and head == "SNAP" and not reconciled:
                snap_open = True
            elif ln.dir == "tx" and head == "END" and snap_open:
                reconciled = True
            elif ln.dir == "rx" and head in ("SET", "CCT"):
                if not reconciled:
                    out.append(f"conn {cid}: {ln.line!r} before the reconcile SNAP of the session")
                elif a_state != "on" and not (a_off_at is not None and ln.t - a_off_at <= grace_s):
                    out.append(f"conn {cid}: {ln.line!r} while Automation was off")
    return out
