#!/usr/bin/env python3
"""Whisker Litter-Robot 4 LAN bridge.

Polls one Litter-Robot 4 through pylitterbot (about every 30 s), counts cat
visits, and serves a small HTTP JSON API on the LAN.

  python app.py serve   HTTP API + poller (default)

Credentials come from LITTERROBOT_EMAIL / LITTERROBOT_PASSWORD (env file).
Visit counter state lives in STATE_FILE (default /data/litter-state.json).
"""
import asyncio
import json
import logging
import os
import re
import socket
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from pylitterbot import Account, LitterRobot4
from pylitterbot.enums import LitterBoxStatus
from pylitterbot.exceptions import LitterRobotLoginException

VERSION = "0.1.4"

STATE_FILE = os.environ.get("LITTER_STATE", "/data/litter-state.json")
PORT = int(os.environ.get("PORT", "8793"))
POLL_SECONDS = max(15, int(os.environ.get("POLL_SECONDS", "30")))
def _load_env_file(path="/run/litter-bridge.env"):
    try:
        with open(path) as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except OSError:
        pass


_load_env_file()
EMAIL = os.environ.get("LITTERROBOT_EMAIL", "").strip()
PASSWORD = os.environ.get("LITTERROBOT_PASSWORD", "")
MAX_AGE = 180        # seconds without a successful poll before /health fails
LOGIN_RETRY = 300    # seconds to wait after a rejected login before trying again
VISIT_GAP = 600      # visit events within this window without an intervening clean cycle are one visit
MAX_BODY = 1024
REQUEST_TIMEOUT = 10  # seconds a client may stay silent before its connection is closed

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("litter-bridge")

lock = threading.Lock()
# Persisted across restarts.
STATE = {"visits_since_reset": 0, "last_visit_ts": None,
         "last_cycle_end_ts": None, "activity_hw": None,
         "visit_open": False}
# Live readings, rebuilt every poll.
LIVE = {"ok": False, "robot_name": None, "status": None, "cat_in_box": False,
        "waste_drawer_pct": None, "drawer_full": False, "cycle_count": None,
        "pet_weight": None, "last_success": None, "error": None}
RUNTIME = {"account": None}


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return
    except (OSError, ValueError) as exc:
        log.warning("state file unreadable (%s); starting fresh", type(exc).__name__)
        return
    with lock:
        for key in STATE:
            if key in data:
                STATE[key] = data[key]


def save_state():
    """Write STATE atomically. Call with `lock` held."""
    os.makedirs(os.path.dirname(STATE_FILE) or ".", exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(STATE, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, STATE_FILE)


def to_epoch(value):
    """Epoch seconds for an activity timestamp, or None for date-only values."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.timestamp()
    return None


def is_status(action, status):
    return action == status or getattr(action, "value", None) == status.value


def is_visit_event(action):
    if is_status(action, LitterBoxStatus.CAT_DETECTED):
        return True
    if isinstance(action, str) and action.startswith("Pet Weight Recorded:"):
        return True
    return False


def set_error(message):
    with lock:
        LIVE["ok"] = False
        LIVE["error"] = message


async def connect_robot():
    if not EMAIL or not PASSWORD:
        raise RuntimeError("credentials not set in litter-bridge.env")
    account = Account()
    try:
        await account.connect(username=EMAIL, password=PASSWORD, load_robots=True,
                              robot_types=(LitterRobot4,))
    except Exception:
        try:
            await account.disconnect()
        except Exception:
            pass
        raise
    robots = account.get_robots(LitterRobot4)
    if not robots:
        await account.disconnect()
        raise RuntimeError("no Litter-Robot 4 found on this account")
    RUNTIME["account"] = account  # keep the session alive
    return robots[0]


async def scan_activity(robot):
    """Count new cat visits from activity history after the high-water mark."""
    with lock:
        hw = STATE["activity_hw"]
    fetch_started = time.time()
    start = datetime.fromtimestamp(hw, tz=timezone.utc) if hw is not None else None
    activities = await robot.get_activity_history(limit=100, start=start)

    events = []
    for act in activities:
        ts = to_epoch(act.timestamp)
        if ts is None or (hw is not None and ts <= hw):
            continue
        events.append((ts, act.action))
    events.sort(key=lambda e: e[0])

    with lock:
        if hw is None:
            # First run: start the baseline now and count nothing from older history.
            STATE["activity_hw"] = fetch_started
            save_state()
            return
        if not events:
            return
        for ts, action in events:
            if is_visit_event(action):
                last = STATE["last_visit_ts"]
                if not STATE["visit_open"] or last is None or ts - last > VISIT_GAP:
                    STATE["visits_since_reset"] += 1
                    STATE["visit_open"] = True
                    log.info("cat visit counted (%s)", action)
                STATE["last_visit_ts"] = ts
            elif is_status(action, LitterBoxStatus.CLEAN_CYCLE):
                STATE["visit_open"] = False
            elif is_status(action, LitterBoxStatus.CLEAN_CYCLE_COMPLETE):
                STATE["visit_open"] = False
                STATE["last_cycle_end_ts"] = ts
        STATE["activity_hw"] = max(hw, events[-1][0])
        save_state()


async def refresh_once(robot):
    await robot.refresh()
    await scan_activity(robot)
    status = robot.status
    with lock:
        LIVE.update(
            ok=True,
            robot_name=robot.name or None,
            status=status.name.lower(),
            cat_in_box=is_status(status, LitterBoxStatus.CAT_DETECTED),
            waste_drawer_pct=round(float(robot.waste_drawer_level), 1),
            drawer_full=bool(robot.is_drawer_full_indicator_triggered)
            or is_status(status, LitterBoxStatus.DRAWER_FULL),
            cycle_count=int(robot.cycle_count),
            pet_weight=round(float(robot.pet_weight), 2),
            last_success=time.time(),
            error=None,
        )


async def poller():
    robot = None
    while True:
        wait = POLL_SECONDS
        try:
            if robot is None:
                robot = await connect_robot()
            await refresh_once(robot)
        except LitterRobotLoginException:
            robot = None
            set_error("login failed: check LITTERROBOT_EMAIL / LITTERROBOT_PASSWORD")
            log.warning("login rejected; retrying in %d s", LOGIN_RETRY)
            wait = LOGIN_RETRY
        except RuntimeError as exc:  # our own messages only, no secrets
            robot = None
            set_error(str(exc))
            log.warning("setup failed: %s", exc)
            wait = LOGIN_RETRY
        except Exception as exc:  # keep polling; never log secrets
            log.warning("poll failed: %s", type(exc).__name__)
            set_error(type(exc).__name__)
        await asyncio.sleep(wait)


def status_payload():
    with lock:
        live = dict(LIVE)
        body = {
            "ok": live["ok"],
            "robot_name": live["robot_name"],
            "status": live["status"],
            "cat_in_box": live["cat_in_box"],
            "visits_since_reset": STATE["visits_since_reset"],
            "last_visit_ts": STATE["last_visit_ts"],
            "last_cycle_end_ts": STATE["last_cycle_end_ts"],
            "waste_drawer_pct": live["waste_drawer_pct"],
            "drawer_full": live["drawer_full"],
            "cycle_count": live["cycle_count"],
            "pet_weight": live["pet_weight"],
            "error": live["error"],
        }
    return 200, body


def health_payload():
    with lock:
        last = LIVE["last_success"]
    ok = last is not None and time.time() - last < MAX_AGE
    body = {"status": "ok" if ok else "unhealthy",
            "last_success_age_s": None if last is None else round(time.time() - last, 1)}
    if not ok:
        body["reason"] = "no successful poll in the last 180 s"
    return (200 if ok else 503), body


def reset_visits():
    with lock:
        STATE["visits_since_reset"] = 0
        STATE["visit_open"] = False
        save_state()
    return 200, {"ok": True, "visits_since_reset": 0}


HEADER_LINE = re.compile(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+:")  # token name, then the colon, at line start


class _ReadLog:
    """Wraps a connection's rfile and records what readline returns for the header block.

    The stdlib reads the header block with readline and treats b"" (EOF) as the
    blank line that ends it. This keeps only the last line and whether any line was
    not "token:" shaped, so parse_request can tell a finished header block from one
    cut off by EOF, a shutdown or a timeout. Memory stays flat however many lines come.
    """

    def __init__(self, raw):
        self._raw = raw
        self.reset()

    def reset(self):
        self.count = 0    # lines returned since reset
        self.last = b""   # the last line returned
        self.bad = False  # a line that is neither blank nor "token:" shaped

    def readline(self, size=-1):
        line = self._raw.readline(size)
        self.count += 1
        self.last = line
        bare_cr = b"\r" in line.removesuffix(b"\n").removesuffix(b"\r")  # the parser splits a line there
        if bare_cr or line not in (b"\r\n", b"\n", b"") and not HEADER_LINE.match(line):
            self.bad = True
        return line

    def __getattr__(self, name):
        return getattr(self._raw, name)


class Handler(BaseHTTPRequestHandler):
    server_version = "litter-bridge/" + VERSION
    timeout = REQUEST_TIMEOUT  # applied to the socket: a silent client is cut off

    def log_message(self, fmt, *args):  # no per-request logs
        return

    def log_error(self, fmt, *args):  # timeouts and malformed requests; never the body
        log.warning("http: %s", fmt % args)

    def setup(self):
        super().setup()
        self.rfile = _ReadLog(self.rfile)

    def parse_request(self):
        # Only a request whose request line and header block both end with a blank
        # line reaches do_GET / do_POST. Anything cut off is refused, never served.
        if not self.raw_requestline.endswith(b"\n"):
            self.log_error("request line not finished; closing connection")
            self.close_connection = True
            return False
        self.rfile.reset()
        if not super().parse_request():
            return False
        if self.rfile.count == 0:  # HTTP/0.9: no header block to check
            return True
        if self.rfile.last not in (b"\r\n", b"\n"):
            self.log_error("headers not finished; closing connection")
            self.close_connection = True
            return False
        # A malformed line may hide a header such as Content-Length. Each header line must be
        # a token name, then a colon (RFC 9110 5.1); this also refuses obs-fold continuation lines.
        if self.headers.defects or self.rfile.bad:
            self.send_error(400, "malformed header line")
            return False
        return True

    def handle(self):
        # Whole-request deadline: a client that trickles bytes is cut off too, not only a silent one.
        deadline = threading.Timer(REQUEST_TIMEOUT, self._expire)
        deadline.daemon = True
        deadline.start()
        try:
            super().handle()
        finally:
            deadline.cancel()

    def _expire(self):
        log.warning("http: request timed out (deadline reached); closing connection")
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _send(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            self._send(*health_payload())
        elif self.path == "/status":
            self._send(*status_payload())
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/reset-visits":
            self._send(404, {"error": "not found"})
            return
        if "Transfer-Encoding" in self.headers:  # a chunked body is never read, so refuse it
            self._send(400, {"error": "Transfer-Encoding not supported"})
            return
        values = self.headers.get_all("Content-Length") or ["0"]
        raw = values[0].strip(" \t")  # trailing whitespace is OWS, not part of the value
        if len(values) > 1 or not re.fullmatch(r"[0-9]+", raw):  # RFC 9110 8.6: 1*DIGIT, one value
            self._send(400, {"error": "bad Content-Length"})
            return
        if len(raw) > 18 or int(raw) > MAX_BODY:  # 18 digits: int() stays far from its digit limit
            self._send(413, {"error": "body too large"})
            return
        length = int(raw)
        if length:
            body = self.rfile.read(length)
            if len(body) != length:  # the client closed or the deadline hit: do not reset
                self.log_error("request body ended early (%d of %d bytes)", len(body), length)
                self.close_connection = True
                return
        self._send(*reset_visits())


def serve():
    load_state()
    threading.Thread(target=lambda: asyncio.run(poller()), daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if mode == "serve":
        serve()
    else:
        print("usage: python app.py [serve]", file=sys.stderr)
        sys.exit(2)
