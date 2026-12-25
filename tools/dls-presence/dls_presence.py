#!/usr/bin/env python3
"""DLS 2 presence service v3.0.0: household Home/Away, `/arrival`, the robot input and the ESPHome sensor client.

This is the DLS 2 instance of the presence service (docs/presence-night-rewrite-spec.md v4.2, 7.1 and 10.1). It has no
DLS 1 path: no OCC or PRESENCE lines, no EA-1 connection, no rooms.json and no per-room tracker. The deployed
dls-presence that feeds DLS 1 is a separate, frozen instance and is not this code.

What it does:
  household - phone present in UniFi Poller metrics in Prometheus (stdlib only) and/or a Life360 member at home
              (needs the `life360` + `aiohttp` packages; the API is unofficial). A person is home if ANY source says so.
              Each reading goes to DLS 2 as a phone event; DLS 2 owns the Away debounce.
  /arrival  - POST with the arrival token (Protect garage camera, Tailwind garage door, phone shortcut). Garage signals
              (`protect-garage`, `tailwind-close`, `tailwind-open`) force household Home for 15 min only when DLS 2's
              debounced house state is Away; other calls force Home in every state (OR9, amended 2026-12-25). Arrival
              lighting follows by its own rules.
  /alarm    - POST with the arrival token: the phone's next alarm, {"next_alarm_ms": int|null, "package": str|null,
              "sent_at_ms": int}. A wake with `follow: phone_alarm` follows it. With ALARM_TOKEN set it takes that token
              instead. ALARM_TLS_PORT adds a TLS port that serves POST /alarm and nothing else.
  robot     - tools/roborock-bridge status (GET ROBOT_URL, JSON with state and current_room.name) -> DLS 2 robot rooms.
  sensors   - the ESPHome native API client for the DLS 2 sensor adapter (`dls2rt/adapter.py`). It only reads: it
              writes no number and presses no button on a sensor (OR12).

  python3 dls_presence.py --discover                # list matching UniFi series
  python3 dls_presence.py --status                  # print each person/source once
  python3 dls_presence.py --l360                    # Life360 members: place name, fix age, home? (no coordinates)
  python3 dls_presence.py --esp-check               # connect to every DLS2_SENSOR_HOSTS device, print its binary_sensors
  python3 dls_presence.py --notify-test             # send a test alert through NOTIFY_SMTP/NOTIFY_TO
  python3 dls_presence.py                           # run forever
Env:  PROM_URL (default http://localhost:9090)  PHONE_NAME (default <phone_name>, a placeholder)  POLL_SEC (default 30)
      PEOPLE       optional JSON list, e.g. [{"name":"person1","unifi":"<phone_name>","life360":"<member>"}]
                   default: one person built from PHONE_NAME (+ LIFE360_MEMBER if set)
      LIFE360_TOKEN   the LIFE360_AUTH_TOKEN cookie value (Bearer)
      LIFE360_MEMBER  member first name (or id) for the default person
      LIFE360_HOME_NAME   comma-separated Life360 place name(s) that mean home (required unless HOME_LAT/HOME_LON set)
      HOME_LAT/HOME_LON/HOME_RADIUS_M   optional: also count as home when within the radius (default 150 m)
      LIFE360_POLL_SEC (default 120)  LIFE360_STALE_MIN (default 45: older fixes are ignored)
      NOTIFY_TO (e.g. idrac@mailrise.xyz; empty = no alerts)  NOTIFY_SMTP (default localhost:8025)  NOTIFY_FROM
      LIFE360_ALERT_AFTER_MIN (default 30: alert once Life360 has failed this long; repeats every 6 h, plus a recovery notice)
      FRESH_PORT (default 8733, 0 = off; the legacy instance keeps 8731)  FRESH_BIND (default 127.0.0.1)  ARRIVAL_TOKEN (required for /arrival and /state)
      STATUS_REQUIRE_TOKEN (1 = /status and /status.json need ARRIVAL_TOKEN, as X-Arrival-Token or ?token=; default off)
      ALARM_TOKEN (optional: when set, /alarm takes only this token, on both ports; keep it different from ARRIVAL_TOKEN,
                   which /arrival, /state and STATUS_REQUIRE_TOKEN still use)
      ALARM_TLS_PORT (0 = off, the default; binds to FRESH_BIND)  ALARM_TLS_CERT / ALARM_TLS_KEY (PEM files, key without
                   passphrase; a missing or bad one logs a line and leaves TLS off)
      ALARM_PLAIN (default 1; 0 = the plain port answers /alarm with 403)
      ESPHOME_PORT (6053)  ROBOT_URL (roborock-bridge, e.g. http://<host>:8788 or .../state; empty = no robot input)
      ROBOT_POLL_SEC (15)
      ROBOT_TOKEN (roborock-bridge ROBOROCK_BRIDGE_TOKEN; empty = no Authorization header)
      DLS2_* (config, state file, sensor hosts, actuator link, Loki): see dls2rt/runtime.py
  GET /health  -> JSON per source: seconds since last successful poll, poll interval, stale flag.
                  HTTP 200 when all sources are fresh, 503 if any is stale (older than 3x its poll interval).
  GET /metrics -> Prometheus gauges: dls_presence_up, dls_presence_home, dls_wake_alarm_report_age_seconds and the
                  DLS 2 sensor view (dls2_sensor_down{sensor}, dls2_sensor_alert{name}).
"""
import csv, hashlib, hmac, json, math, os, re, smtplib, ssl, sys, threading, time, urllib.parse, urllib.request, uuid
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "3.0.0"
_dls2 = None
PROM = os.environ.get("PROM_URL", "http://localhost:9090").rstrip("/")
# Committed defaults are placeholders (spec 7.1, Fable MINOR 7): real values come from the environment.
PHONE = os.environ.get("PHONE_NAME", "<phone_name>")
POLL = float(os.environ.get("POLL_SEC", "30"))
LABELS = ("name", "hostname")

L360_TOKEN = os.environ.get("LIFE360_TOKEN", "").strip()
L360_MEMBER = os.environ.get("LIFE360_MEMBER", "")
L360_HOME_NAMES = {n.strip().lower() for n in os.environ.get("LIFE360_HOME_NAME", "").split(",") if n.strip()}
L360_POLL = float(os.environ.get("LIFE360_POLL_SEC", "120"))
L360_STALE = float(os.environ.get("LIFE360_STALE_MIN", "45")) * 60
HOME_LAT = os.environ.get("HOME_LAT")
HOME_LON = os.environ.get("HOME_LON")
HOME_RADIUS = float(os.environ.get("HOME_RADIUS_M", "150"))

NOTIFY_TO = os.environ.get("NOTIFY_TO", "").strip()
NOTIFY_SMTP = os.environ.get("NOTIFY_SMTP", "localhost:8025").strip()
NOTIFY_FROM = os.environ.get("NOTIFY_FROM", "dls-presence@localhost").strip()
L360_ALERT_AFTER = float(os.environ.get("LIFE360_ALERT_AFTER_MIN", "30")) * 60

ESPHOME_PORT = int(os.environ.get("ESPHOME_PORT", "6053"))
ROBOT_URL = os.environ.get("ROBOT_URL", "").strip()
ROBOT_TOKEN = os.environ.get("ROBOT_TOKEN", "").strip()
ROBOT_POLL = float(os.environ.get("ROBOT_POLL_SEC", "15"))
ROBOT_STALE = 180.0

_warned = set()

EVENT_LOG = os.environ.get("EVENT_LOG", "")  # optional CSV timeline: source transitions, state changes, arrival triggers
_fresh_lock = threading.Lock()
FRESH_PORT = int(os.environ.get("FRESH_PORT", "8733"))  # its own port, not the legacy 8731 (spec 7.1)
FRESH_BIND = os.environ.get("FRESH_BIND", "127.0.0.1")
# Arrival endpoint: garage signals (protect-garage, tailwind-close, tailwind-open) force household Home for 15 min
# only when DLS 2's debounced house state is Away; other calls (phone shortcut) force Home in every state (OR9,
# amended 2026-12-25). The hold covers the phone's slow Wi-Fi association after Android Auto.
ARRIVAL_TOKEN = os.environ.get("ARRIVAL_TOKEN", "").strip()
# "1" also requires ARRIVAL_TOKEN on GET /status and /status.json (household state and event log).
STATUS_REQUIRE_TOKEN = os.environ.get("STATUS_REQUIRE_TOKEN", "").strip() == "1"
_last_arrival = None  # epoch of the last forced /arrival, for the status view only: DLS 2 owns the forced Home
GARAGE_ARRIVAL_REASONS = frozenset({"protect-garage", "tailwind-close", "tailwind-open"})
PENDING_ARRIVAL_TTL_S = 60
# Bounds the timer threads while the brain answers nothing; far above what the senders' cooldowns can reach.
PENDING_ARRIVAL_MAX = 256
_pending_arrivals = {}  # request_id -> (client_ip, detail_json, expiry timer)
ALARM_MAX_BYTES = 4096
ALARM_MAX_AWAY_MS = 365 * 24 * 3600 * 1000  # a time further than this from now is a broken report
ALARM_MAX_AHEAD_MS = 5 * 60 * 1000          # phone clock skew allowed on sent_at_ms
_last_alarm = None  # (next_alarm_ms, package) of the newest accepted /alarm: a heartbeat is not logged again
_last_alarm_sent = None  # its sent_at_ms: DLS 2 drops an older report, so that is not logged as the next alarm
_alarm_lock = threading.Lock()
ALARM_TOKEN = os.environ.get("ALARM_TOKEN", "").strip()
ALARM_PLAIN = os.environ.get("ALARM_PLAIN", "").strip() != "0"
ALARM_TLS_PORT = os.environ.get("ALARM_TLS_PORT", "").strip()  # parsed in start_alarm_tls: a typo must not stop us
ALARM_TLS_CERT = os.environ.get("ALARM_TLS_CERT", "").strip()
ALARM_TLS_KEY = os.environ.get("ALARM_TLS_KEY", "").strip()
_alarm_tls = None  # {"port", "fingerprint"} while the TLS listener runs, for the status view
_last_state = None
_started = time.time()
_last_ok = {"unifi": None, "life360": None}  # time of last successful poll per source
_extra_health = {}  # name -> {"last_ok", "ok", "poll_s"}: ESPHome devices and the robot bridge


def warn_once(key, msg):
    if key not in _warned:
        _warned.add(key)
        with suppress(OSError, ValueError):  # record() promises never to raise
            print(msg, flush=True)


def record(kind, person="", source="", value="", detail=""):
    """Append one row to EVENT_LOG. Never raises: measurement must not break presence."""
    if not EVENT_LOG:
        return
    try:
        with _fresh_lock:
            new = not os.path.exists(EVENT_LOG) or os.path.getsize(EVENT_LOG) == 0
            with open(EVENT_LOG, "a", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(["ts", "kind", "person", "source", "value", "detail"])
                w.writerow([time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()), kind, person, source, value, detail])
    except Exception as e:
        warn_once("event-log", f"event log write failed: {type(e).__name__}: {e}")


def record_sources(detail, prev):
    """One row per source value that changed since the last poll; returns the new snapshot."""
    for person, srcs in detail.items():
        for src, val in srcs.items():
            key = (person, src)
            if key not in prev or prev[key] != val:
                record("source", person, src, "" if val is None else str(val).lower())
            prev[key] = val
    return prev


def people():
    raw = os.environ.get("PEOPLE")
    if raw:
        return json.loads(raw)
    p = {"name": "default", "unifi": PHONE}
    if L360_MEMBER:
        p["life360"] = L360_MEMBER
    return [p]


# ---------------------------------------------------------------- UniFi
def prom(query):
    url = f"{PROM}/api/v1/query?" + urllib.parse.urlencode({"query": query})
    with urllib.request.urlopen(url, timeout=15) as r:
        return json.load(r)["data"]["result"]


def unifi_present(phone):
    try:
        # v1.6.1: an exporter with no client series at all (unpoller down, scrape failing) is unknown, not "away".
        # Before, the empty per-phone result returned False and stamped _last_ok, so the house read AWAY and
        # /health stayed green. _last_ok is stamped only when the exporter really answered with data.
        total = prom("count(unpoller_client_uptime_seconds)")
        if not total or float(total[0]["value"][1]) <= 0:
            warn_once("unifi-empty", "prometheus: no unpoller_client_uptime_seconds series; UniFi presence unknown")
            return None
        _last_ok["unifi"] = time.time()
        for lab in LABELS:
            q = f'count(unpoller_client_uptime_seconds{{{lab}=~"(?i){phone}"}})'
            res = prom(q)
            if res and float(res[0]["value"][1]) > 0:
                return True
        return False
    except Exception as e:
        print("prometheus error:", e, flush=True)
        return None


# ---------------------------------------------------------------- Life360
def haversine_m(lat1, lon1, lat2, lon2):
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def notify(subject, body):
    """Email an alert (e.g. to Mailrise -> Discord). Never raises; returns True if sent."""
    if not NOTIFY_TO:
        return False
    try:
        host, _, port = NOTIFY_SMTP.partition(":")
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = NOTIFY_FROM, NOTIFY_TO, subject
        msg.set_content(body)
        with smtplib.SMTP(host or "localhost", int(port or 25), timeout=10) as smtp:
            smtp.send_message(msg)
        print("notify sent:", subject, flush=True)
        return True
    except Exception as e:
        print("notify failed:", type(e).__name__, str(e)[:100], flush=True)
        return False


_l360_fail = {"since": None, "alerted": 0.0, "down": False}


def _l360_ok():
    _last_ok["life360"] = time.time()
    f = _l360_fail
    if f["down"]:
        notify("DLS presence: Life360 recovered", "Life360 is responding again; presence is using both sources.")
    f["since"], f["alerted"], f["down"] = None, 0.0, False


def _l360_failed(name, detail):
    f = _l360_fail
    now = time.time()
    f["since"] = f["since"] or now
    if now - f["since"] >= L360_ALERT_AFTER and now - f["alerted"] >= 6 * 3600:
        sent = notify(f"DLS presence: Life360 failing ({name})",
                      f"Life360 has failed for {int((now - f['since']) / 60)} min: {name} {detail}\n"
                      "Presence continues on UniFi only. If this is Unauthorized/LoginError, put a fresh LIFE360_AUTH_TOKEN "
                      "cookie value in LIFE360_TOKEN in /etc/dls-presence.env and restart dls-presence.")
        f["alerted"] = now
        f["down"] = f["down"] or sent


_l360 = {"members": {}, "next": 0.0}
_l360_lock = threading.Lock()


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _l360_fetch():
    """One poll using the published life360 client as-is. Returns {key: {...}} keyed by lowercase first name and id."""
    import asyncio
    import aiohttp
    from life360 import Life360

    async def run():
        out = {}
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as s:
            api = Life360(s, max_retries=1, authorization=f"Bearer {L360_TOKEN}")
            for c in await api.get_circles():
                for m in await api.get_circle_members(c["id"]):
                    loc = m.get("location") or {}
                    ts = _num(loc.get("timestamp"))
                    if ts and ts > 1e12:
                        ts /= 1000.0
                    rec = {
                        "first": (m.get("firstName") or "").strip(),
                        "lat": _num(loc.get("latitude")), "lon": _num(loc.get("longitude")),
                        "ts": ts, "place": (loc.get("name") or "").strip(),
                        "acc": _num(loc.get("accuracy")),
                    }
                    out[str(m.get("id"))] = rec
                    if rec["first"]:
                        out[rec["first"].lower()] = rec
        return out

    return asyncio.run(run())


def _l360_refresh():
    now = time.time()
    with _l360_lock:
        if now < _l360["next"]:
            return
        _l360["next"] = now + L360_POLL  # provisional; adjusted on error
    try:
        data = _l360_fetch()
        with _l360_lock:
            _l360["members"] = data
        _l360_ok()
    except ImportError as e:
        warn_once("l360-imp", f"life360: package missing ({e}); run under the venv python. Source disabled")
        with _l360_lock:
            _l360["next"] = now + 3600
    except Exception as e:
        name = type(e).__name__
        wait = L360_POLL
        if name == "RateLimited":
            wait = max(L360_POLL, float(getattr(e, "retry_after", 0) or 0))
            print(f"life360: rate limited, backing off {int(wait)}s", flush=True)
        elif name in ("Unauthorized", "LoginError"):
            wait = 600
            print(f"life360: {name} - token expired/blocked? replace LIFE360_TOKEN. Retrying in 10 min", flush=True)
        else:
            print(f"life360 error: {name}: {str(e)[:120].replace(L360_TOKEN, '<tok>')}", flush=True)
        with _l360_lock:
            _l360["next"] = now + wait
            # keep last good data; staleness check below discards it if too old
        if name != "RateLimited":
            _l360_failed(name, str(e)[:120].replace(L360_TOKEN, "<tok>"))


def _l360_home(rec):
    """True/False for a member record, None if the fix is missing or stale."""
    if not rec or not rec.get("ts"):
        return None
    if time.time() - rec["ts"] > L360_STALE:
        return None
    if not L360_HOME_NAMES and (HOME_LAT is None or HOME_LON is None):
        warn_once("l360-home", "life360: set LIFE360_HOME_NAME (comma-separated place names) or HOME_LAT/HOME_LON; source disabled")
        return None
    if rec["place"].lower() in L360_HOME_NAMES:
        return True
    if HOME_LAT is not None and HOME_LON is not None and rec["lat"] is not None and rec["lon"] is not None:
        if haversine_m(rec["lat"], rec["lon"], float(HOME_LAT), float(HOME_LON)) <= HOME_RADIUS:
            return True
    return False


def life360_present(member):
    if not L360_TOKEN or not member:
        return None
    _l360_refresh()
    with _l360_lock:
        rec = _l360["members"].get(str(member).lower()) or _l360["members"].get(str(member))
    return _l360_home(rec)


# ---------------------------------------------------------------- combine
def person_state(p):
    srcs = {}
    if p.get("unifi"):
        srcs["unifi"] = unifi_present(p["unifi"])
    if p.get("life360"):
        srcs["life360"] = life360_present(p["life360"])
    known = [v for v in srcs.values() if v is not None]
    if not known:
        return None, srcs
    return any(known), srcs


def household():
    states, detail = [], {}
    for p in people():
        st, srcs = person_state(p)
        name = p.get("name", "?")
        detail[name] = srcs
        if st is not None:
            states.append(st)
            if _dls2 is not None:
                _dls2.phone(name, st)
    if not states:
        return None, detail  # nothing reachable: keep last state
    return any(states), detail


# ---------------------------------------------------------------- freshness
def set_health(name, ok, poll_s, reason=None):
    # set_health runs in several threads (one per ESPHome device, the robot watcher) while the HTTP thread walks
    # _extra_health in freshness(); _fresh_lock keeps that walk off a dict that is growing under it.
    with _fresh_lock:
        h = _extra_health.setdefault(name, {"last_ok": None, "ok": False, "poll_s": poll_s})
        h["ok"], h["poll_s"] = ok, poll_s
        if ok:
            h["last_ok"] = time.time()
            h.pop("reason", None)
        elif reason:
            h["reason"] = reason
        else:
            h.pop("reason", None)


def freshness():
    """Per configured source: seconds since its last successful poll; stale if older than 3x its poll interval."""
    now = time.time()
    used = {
        "unifi": (any(p.get("unifi") for p in people()), POLL),
        "life360": (any(p.get("life360") for p in people()) and bool(L360_TOKEN), L360_POLL),
    }
    out = {}
    for name, (on, poll) in used.items():
        if not on:
            continue
        last = _last_ok[name]
        age = now - (last if last else _started)  # never polled yet: age counts from startup
        out[name] = {"last_ok_age_s": round(age), "poll_s": poll, "ever_ok": last is not None, "stale": age > 3 * poll}
    with _fresh_lock:
        extra = list(_extra_health.items())  # snapshot: set_health adds entries from the ESPHome threads
    for name, h in extra:
        last = h["last_ok"]
        age = now - (last if last else _started)
        entry = {"last_ok_age_s": round(age), "poll_s": h["poll_s"], "ever_ok": last is not None,
                 "stale": (not h["ok"]) or age > 3 * h["poll_s"]}
        if h.get("reason"):
            entry["reason"] = h["reason"]
        out[name] = entry
    return out


# ---------------------------------------------------------------- phone alarm
def parse_alarm_report(raw, now_ms):
    """The /alarm body -> (next_alarm_ms or None, package or None, sent_at_ms). ValueError says what is wrong."""
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise ValueError("body is not JSON") from None
    if type(body) is not dict:
        raise ValueError("body must be a JSON object")
    for key in ("next_alarm_ms", "package", "sent_at_ms"):
        if key not in body:
            raise ValueError(f"missing key: {key}")
    next_ms, package, sent_ms = body["next_alarm_ms"], body["package"], body["sent_at_ms"]
    # type(), not isinstance(): a bool is an int to Python and is not a time.
    if next_ms is not None and type(next_ms) is not int:
        raise ValueError("next_alarm_ms must be an integer or null")
    if package is not None and type(package) is not str:
        raise ValueError("package must be a string or null")
    if type(sent_ms) is not int:
        raise ValueError("sent_at_ms must be an integer")
    for key, value in (("next_alarm_ms", next_ms), ("sent_at_ms", sent_ms)):
        if value is not None and abs(value - now_ms) > ALARM_MAX_AWAY_MS:
            raise ValueError(f"{key} is more than 1 year away")
    if sent_ms - now_ms > ALARM_MAX_AHEAD_MS:
        raise ValueError("sent_at_ms is more than 5 min in the future")
    return next_ms, package, sent_ms


def _utc_from_ms(ms):
    return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=ms)


def _wake_alarm_status():
    """DLS 2's wake alarm snapshot, None while it is not running or has not stepped."""
    read = getattr(_dls2, "wake_alarm_status", None)
    return read() if read is not None else None


def _wake_alarm_json(status):
    if status is None:
        return None

    def iso(at):
        return at.isoformat() if at is not None else None

    return {
        "next_alarm": iso(status.next_alarm),
        "reported_at": iso(status.reported_at),
        "rooms": {
            room.room_id: {"source": room.source, "wake_at": iso(room.wake_at), "ramp_start": iso(room.ramp_start)}
            for room in status.rooms
        },
    }


# ---------------------------------------------------------------- status view
def _tail_events(n=25):
    """Most recent EVENT_LOG rows, newest first. Empty when logging is off."""
    if not EVENT_LOG or not os.path.exists(EVENT_LOG):
        return []
    try:
        with open(EVENT_LOG, newline="", encoding="utf-8") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            # read a bounded tail: the log is append-only and never rotated
            start = max(0, size - 65536)
            fh.seek(start)
            chunk = fh.read()
    except Exception:
        return []
    lines = chunk.splitlines()
    if start > 0 and lines:
        lines = lines[1:]                      # drop the partial first line
    rows = list(csv.reader(lines))
    if rows and rows[0] and rows[0][0] == "ts":
        hdr, body = rows[0], rows[1:]
    else:                                      # tail started past the header line
        hdr, body = ["ts", "kind", "person", "source", "value", "detail"], rows
    body = [r for r in body if len(r) == len(hdr)]   # drop a half-written trailing row
    out = [dict(zip(hdr, r)) for r in body[-n:]]
    out.reverse()
    return out


def _status_snapshot():
    now = time.time()
    srcs = freshness()
    return {
        "ok": not any(v["stale"] for v in srcs.values()),
        "state": _last_state,
        "last_arrival": _last_arrival,
        "wake_alarm": _wake_alarm_json(_wake_alarm_status()),
        "alarm_tls": _alarm_tls,
        "sources": srcs,
        "events": _tail_events(25),
        "generated": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now)),
    }


_STATUS_CSS = """
body{font:14px/1.45 -apple-system,Segoe UI,Roboto,sans-serif;background:#11141a;color:#e6e9ef;margin:0;padding:24px}
h1{font-size:18px;margin:0 0 4px}h2{font-size:13px;text-transform:uppercase;letter-spacing:.08em;color:#8b95a7;margin:24px 0 8px}
.big{font-size:34px;font-weight:600;letter-spacing:.04em}.home{color:#67d08a}.away{color:#e0b45c}.unknown{color:#8b95a7}
table{border-collapse:collapse;width:100%;max-width:1000px}th,td{text-align:left;padding:6px 10px;border-bottom:1px solid #232833;font-variant-numeric:tabular-nums}
th{color:#8b95a7;font-weight:500;font-size:12px}.stale{color:#e06c75}.ok{color:#67d08a}.muted{color:#8b95a7}
code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px}
"""


def _esc(v):
    return (str(v) if v is not None else "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _status_html(snap):
    state = snap["state"] or "unknown"
    cls = {"HOME": "home", "AWAY": "away"}.get(state, "unknown")
    forced = ""
    if snap["last_arrival"]:
        forced = f' <span class="muted">last /arrival {int(time.time() - snap["last_arrival"])}s ago</span>'
    src_rows = "".join(
        f'<tr><td>{_esc(name)}</td><td class="{"ok" if h["ever_ok"] and not h["stale"] else "stale"}">'
        f'{"ok" if h["ever_ok"] and not h["stale"] else ("stale" if h["ever_ok"] else "never")}</td>'
        f'<td>{h["last_ok_age_s"]}s</td><td>{h["poll_s"]}s</td></tr>'
        for name, h in sorted(snap["sources"].items())
    )
    ev_rows = "".join(
        f'<tr><td><code>{_esc(e.get("ts"))}</code></td><td>{_esc(e.get("kind"))}</td><td>{_esc(e.get("person"))}</td>'
        f'<td>{_esc(e.get("source"))}</td><td>{_esc(e.get("value"))}</td></tr>'
        for e in snap["events"]
    ) or '<tr><td colspan="5" class="muted">no events recorded (EVENT_LOG unset)</td></tr>'
    tls = snap["alarm_tls"]
    tls_line = (f'port {tls["port"]}, certificate SHA-256 <code>{_esc(tls["fingerprint"])}</code>' if tls else "off")
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="15">
<title>DLS presence</title><style>{_STATUS_CSS}</style></head><body>
<h1>Daylight Lighting Scheduler — presence</h1>
<div class="big {cls}">{_esc(state)}</div>{forced}
<div class="muted">generated {_esc(snap["generated"])} · refreshes every 15s</div>
<div class="muted">wake light TLS: {tls_line}</div>
<h2>Sources</h2><table><tr><th>source</th><th>state</th><th>last ok</th><th>poll</th></tr>{src_rows}</table>
<h2>Recent events</h2><table><tr><th>time</th><th>kind</th><th>person</th><th>source</th><th>value</th></tr>{ev_rows}</table>
</body></html>"""




def metrics_text():
    """Prometheus exposition for GET /metrics (household state and the DLS 2 sensor view)."""
    lines = ["# HELP dls_presence_up 1 while dls_presence is running.", "# TYPE dls_presence_up gauge",
             f'dls_presence_up{{version="{VERSION}"}} 1']
    if _last_state in ("HOME", "AWAY"):
        lines += ["# HELP dls_presence_home Household presence as last read from the sources (1 HOME, 0 AWAY).",
                  "# TYPE dls_presence_home gauge", f"dls_presence_home {int(_last_state == 'HOME')}"]
    alarm = _wake_alarm_status()
    if alarm is not None and alarm.reported_at is not None:
        lines += ["# HELP dls_wake_alarm_report_age_seconds Seconds since the phone made its last alarm report.",
                  "# TYPE dls_wake_alarm_report_age_seconds gauge",
                  f"dls_wake_alarm_report_age_seconds {max(0, round(time.time() - alarm.reported_at.timestamp()))}"]
    adapter = getattr(_dls2, "adapter", None)
    if adapter is not None:
        lines += adapter.metrics_text().splitlines()
    return "\n".join(lines) + "\n"


class _FreshHandler(BaseHTTPRequestHandler):
    timeout = 10  # seconds without data: a client that drops off mid-request must not hold its thread for ever
    tls = False

    def _token_ok(self, want=None):
        want = ARRIVAL_TOKEN if want is None else want
        if not want:
            return False
        got = self.headers.get("X-Arrival-Token", "")
        if not got:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            got = (q.get("token") or [""])[0]
        return hmac.compare_digest(got.encode(), want.encode())

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/health", "/freshness"):
            srcs = freshness()
            stale = any(s["stale"] for s in srcs.values())
            runtime = _dls2
            if path == "/health" and runtime is not None:
                srcs["dls2"] = runtime.health()
            self._json(503 if stale else 200, {"ok": not stale, "sources": srcs})
            return
        if path == "/state":
            if not self._token_ok():
                self._json(403, {"ok": False, "error": "forbidden"})
                return
            self._json(200, {"ok": True, "state": _last_state, "last_arrival": _last_arrival})
            return
        if STATUS_REQUIRE_TOKEN and path.rstrip("/") in ("/status", "/status.json") and not self._token_ok():
            self._json(403, {"ok": False, "error": "forbidden"})
            return
        if path == "/status.json":
            self._json(200, _status_snapshot())
            return
        if path == "/metrics":
            body = metrics_text().encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path.rstrip("/") == "/status":
            body = _status_html(_status_snapshot()).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_error(404)

    def _post_alarm(self):
        global _last_alarm, _last_alarm_sent
        if not (ALARM_PLAIN or self.tls):
            self._json(403, {"ok": False, "error": "plain /alarm is off: use the TLS port"})
            return
        if not self._token_ok(ALARM_TOKEN or ARRIVAL_TOKEN):
            self._json(403, {"ok": False, "error": "forbidden"})
            return
        try:
            n = int(self.headers.get("Content-Length"))
        except (TypeError, ValueError):
            n = -1
        if n < 0:
            self._json(400, {"ok": False, "error": "missing or invalid Content-Length"})
            return
        if n > ALARM_MAX_BYTES:
            self._json(413, {"ok": False, "error": f"body over {ALARM_MAX_BYTES} bytes"})
            return
        if _dls2 is None:
            self._json(503, {"ok": False, "error": "DLS 2 is not running"})
            return
        try:
            next_ms, package, sent_ms = parse_alarm_report(self.rfile.read(n), int(time.time() * 1000))
        except TimeoutError:
            self.close_connection = True
            self._json(408, {"ok": False, "error": "body not received in time"})
            return
        except ValueError as exc:
            self._json(400, {"ok": False, "error": str(exc)})
            return
        from dls.brain import PhoneAlarmEvent

        config = getattr(_dls2, "config", None)
        tz = config.location.tz if config is not None else None
        if tz is None:
            self._json(503, {"ok": False, "error": "DLS 2 config is not loaded"})
            return
        alarm_at = _utc_from_ms(next_ms) if next_ms is not None else None
        dls2_submit(PhoneAlarmEvent(alarm_at, package, _utc_from_ms(sent_ms)))
        local = alarm_at.astimezone(tz).isoformat() if alarm_at is not None else None
        with _alarm_lock:
            newest = _last_alarm_sent is None or sent_ms >= _last_alarm_sent
            changed = newest and (next_ms, package) != _last_alarm
            if newest:
                _last_alarm, _last_alarm_sent = (next_ms, package), sent_ms
        if changed:
            app = "".join(c for c in (package or "none") if c.isprintable())[:100]  # one plain line
            print(time.strftime("%F %T"), f"phone alarm: next {local or 'none'} (package {app})", flush=True)
            record("alarm", source=self.client_address[0], value=local or "none", detail=app)
        self._json(200, {"ok": True, "next_alarm": local})

    def do_POST(self):
        if self.path.split("?")[0] == "/alarm":
            self._post_alarm()
            return
        if self.path.split("?")[0] != "/arrival":
            self.send_error(404)
            return
        if not self._token_ok():
            self._json(403, {"ok": False, "error": "forbidden"})
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n > 0 else b""
            body = json.loads(raw) if raw else {}
        except Exception:
            body = {}
        if _dls2 is None:
            self._json(503, {"ok": False, "error": "DLS 2 is not running"})
            return
        raw_reason = body.get("reason") if isinstance(body, dict) else None
        reason = raw_reason if isinstance(raw_reason, str) else ""
        only_when_away = reason in GARAGE_ARRIVAL_REASONS
        request_id = uuid.uuid4().hex
        source = self.client_address[0]
        detail_obj = {**body, "request_id": request_id} if isinstance(body, dict) else {"request_id": request_id, "body": body}
        detail = json.dumps(detail_obj)
        label = reason or ("garage" if only_when_away else "shortcut")
        extra = " ".join(
            f"{k}={body[k]}" for k in ("camera", "door", "score")
            if isinstance(body, dict) and body.get(k) is not None
        )
        from dls.brain import ArrivalTriggerEvent

        extra_part = f" {extra}" if extra else ""
        _say_arrival(f"submitted ({label}, id={request_id}, source={source}){extra_part}")
        record("trigger", source=source, value="submitted", detail=detail)
        try:
            timer = threading.Timer(PENDING_ARRIVAL_TTL_S, _expire_arrival, (request_id,))
            timer.daemon = True
            with _fresh_lock:
                _pending_arrivals[request_id] = (source, detail, timer)
            _close_overflowing_arrivals()
            timer.start()  # before the submit: the outcome may claim the entry at once
            dls2_submit(ArrivalTriggerEvent(only_when_away=only_when_away, reason=reason, request_id=request_id))
        except Exception as exc:
            _claim_arrival(request_id)
            _say_arrival(f"ignored ({label}, submit_failed, id={request_id}): {type(exc).__name__}: {exc}")
            record("trigger", source=source, value="ignored:submit_failed", detail=detail)
            self._json(503, {"ok": False, "error": "DLS 2 submit failed"})
            return
        self._json(200, {"ok": True, "action": "submitted"})

    def log_message(self, *args):
        pass


def start_freshness():
    if FRESH_PORT <= 0:
        return
    srv = ThreadingHTTPServer((FRESH_BIND, FRESH_PORT), _FreshHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"freshness endpoint: http://{FRESH_BIND}:{FRESH_PORT}/health  arrival: POST /arrival  alarm: POST /alarm",
          flush=True)


class _AlarmTlsHandler(_FreshHandler):
    """The TLS port: POST /alarm and nothing else. The handshake runs here, in the connection's own thread."""

    tls = True

    def handle(self):
        with suppress(OSError):  # silent, plain HTTP, old TLS or a refused pin: drop it without a traceback
            self.connection.do_handshake()  # bounded by `timeout`
            super().handle()

    def parse_request(self):
        if not super().parse_request():
            return False
        if self.command == "POST" and self.path.split("?")[0] == "/alarm":
            return True
        self.send_error(404)
        return False


def _cert_fingerprint(path):
    """SHA-256 of the first certificate in a PEM file, shown as `openssl x509 -fingerprint -sha256` shows it."""
    with open(path, encoding="latin-1") as fh:
        pem = re.search(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", fh.read(), re.DOTALL)[0]
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).digest().hex(":").upper()


def start_alarm_tls():
    """Start the TLS listener if ALARM_TLS_PORT is set. Never raises: TLS must not stop the lighting controller."""
    global _alarm_tls
    step = "ALARM_TLS_PORT"
    try:
        port = int(ALARM_TLS_PORT or 0)
        if port <= 0:
            return None
        step = "certificate or key"
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(ALARM_TLS_CERT, ALARM_TLS_KEY, password="")  # an encrypted key fails, it does not prompt
        fingerprint = _cert_fingerprint(ALARM_TLS_CERT)
        step = "listener"
        srv = ThreadingHTTPServer((FRESH_BIND, port), _AlarmTlsHandler)
        # No handshake in accept(): one silent client would block every later one.
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    except Exception as exc:  # noqa: BLE001 - nothing here may stop the controller
        # strerror only: it names the fault and never carries file content or a setting's value
        reason = getattr(exc, "strerror", None) or "not usable"
        print(f"alarm TLS off: {step}: {type(exc).__name__}: {reason}", flush=True)
        return None
    _alarm_tls = {"port": srv.server_port, "fingerprint": fingerprint}
    print(f"alarm TLS endpoint: https://{FRESH_BIND}:{srv.server_port}/alarm  certificate SHA-256 {fingerprint}",
          flush=True)
    return srv


def robot_state_url(url):
    """ROBOT_URL may be the bridge base URL or the full /state URL. The bridge serves exactly GET /state."""
    u = urllib.parse.urlsplit(url.strip())
    path = u.path.rstrip("/")
    if not path.endswith("/state"):
        path += "/state"
    return urllib.parse.urlunsplit((u.scheme, u.netloc, path, "", ""))


def parse_robot_state(body):
    """Bridge /state JSON -> (state, room name or None). ValueError when the bridge has no fresh device poll."""
    if not isinstance(body, dict):
        raise ValueError("bridge /state is not a JSON object: %.200r" % (body,))
    age = body.get("last_success_age_s")
    if body.get("state") is None or not isinstance(age, (int, float)) or isinstance(age, bool) or age >= ROBOT_STALE:
        # Say why, with the raw values (truncated), so the log shows a bridge that is still starting
        # (state None, age None) apart from a stale poll (age >= ROBOT_STALE) or a changed payload.
        raise ValueError("bridge has no fresh robot status: state=%.200r last_success_age_s=%.200r" % (body.get("state"), age))
    cr = body.get("current_room")
    name = cr.get("name") if isinstance(cr, dict) else None
    return str(body["state"]), (name.strip() if isinstance(name, str) and name.strip() else None)


class RobotSource:
    """Robot as seen by the poller. Only a moving robot counts as an occupant: docked, charging, paused, error, idle or no good poll for ROBOT_STALE counts as docked (section 9 rule 2)."""

    def __init__(self, started=None):
        self.started = time.time() if started is None else started
        self.last_ok = None
        self.state = ""
        self.room = None
        self.lock = threading.Lock()

    def observe(self, now, state, room):
        with self.lock:
            self.last_ok, self.state, self.room = now, str(state or ""), room

    def docked(self, now):
        with self.lock:
            last, st = self.last_ok, self.state.lower()
        if last is None:
            return now - self.started >= ROBOT_STALE
        if now - last >= ROBOT_STALE:
            return True
        if st == "charger_disconnected":
            return True            # off the dock and not moving: not an occupant
        if any(w in st for w in ("dock", "charg", "emptying", "wash", "drying")):
            return True
        # only a moving robot is an occupant (paused, error, idle and stranded robots must not latch a room on)
        return not any(w in st for w in ("clean", "return", "going", "mopping", "segment"))

    def room_value(self, now, names):
        """True if the robot is in one of `names`; False if docked or elsewhere; None only before the first poll."""
        with self.lock:
            last, room = self.last_ok, self.room
        if last is None and now - self.started < ROBOT_STALE:
            return None
        if self.docked(now):
            return False
        return bool(room) and str(room).lower() in {str(n).lower() for n in names}


class RobotWatcher:
    def __init__(self, url, poll, robot, log=print, fetch=None, sleep=time.sleep, *, on_poll=None):
        self.url, self.poll, self.robot, self.log = url, poll, robot, log
        self.fetch = fetch or self._default_fetch
        self.sleep = sleep
        self.on_poll = on_poll

    def _default_fetch(self):
        req = urllib.request.Request(self.url)
        if ROBOT_TOKEN:  # roborock-bridge ROBOROCK_BRIDGE_TOKEN; not forwarded on a redirect
            req.add_unredirected_header("Authorization", "Bearer " + ROBOT_TOKEN)
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.load(r)

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        warned = False
        had_ok = False
        backoff = min(1.0, self.poll) if self.poll > 0 else 0.0
        while True:
            try:
                body = self.fetch()
                state, room = parse_robot_state(body)
                self.robot.observe(time.time(), state, room)
                set_health("robot", True, self.poll)
                had_ok = True
                warned = False
            except Exception as e:
                set_health("robot", False, self.poll)
                if not warned:
                    detail = f" ({str(e)[:200]})" if isinstance(e, ValueError) and str(e) else ""
                    prefix = "waiting for first poll: " if not had_ok else ""
                    self.log(f"robot bridge: {prefix}{type(e).__name__}{detail}; robot treated as docked until it answers")
                    warned = True
            if self.on_poll is not None:
                try:
                    self.on_poll()
                except Exception as exc:
                    self.log(f"Robot listener failed: {type(exc).__name__}")
            if had_ok:
                wait = self.poll
            else:
                wait = backoff
                backoff = min(self.poll, max(backoff * 2, 1.0))
            self.sleep(wait)


class EsphomeWatcher:
    """The ESPHome native API client for the DLS 2 sensor adapter: one asyncio thread per device, push states.

    It only reads. It writes no number and presses no button on a sensor (OR12): the radar settings live in the
    device and survive a reboot. Every connect is reported to the listeners as on_up, then on_entities, then the
    first states; a lost connection is on_down."""

    def __init__(self, port=ESPHOME_PORT, log=print):
        self.port, self.log = port, log
        self.devs = {}       # host -> {"key": str}
        self.listeners = []

    def add_device(self, host, key=""):
        device = self.devs.setdefault(host, {"key": key})
        if not device["key"]:
            device["key"] = key
        elif device["key"] != key:
            self.log("ESPHome warning: key mismatch for an existing device; keeping the existing key")

    def _tell(self, method, *args):
        for listener in self.listeners:
            callback = getattr(listener, method, None)
            if callback is None:
                continue
            try:
                callback(*args)
            except Exception as exc:
                self.log(f"ESPHome listener failed: {type(exc).__name__}")

    def start(self):
        import asyncio
        for host, dev in self.devs.items():
            threading.Thread(target=lambda h=host, d=dev: asyncio.run(self._device_loop(h, d)), daemon=True).start()

    async def _device_loop(self, host, dev):
        import asyncio
        try:
            import aioesphomeapi
        except ImportError:
            self.log(f"esp {host}: aioesphomeapi not installed; this device stays down")
            set_health(f"esp:{host}", False, 60)
            self._tell("on_down", host)
            return
        delay = 5
        while True:
            cli = None
            failed = False
            try:
                cli = aioesphomeapi.APIClient(host, self.port, "", noise_psk=dev["key"] or None, timezone=os.environ.get("TZ") or None)
                await cli.connect(login=True)
                entities, _services = await cli.list_entities_services()
                binary = {e.key: e.object_id for e in entities if type(e).__name__ == "BinarySensorInfo"}
                numeric = {}
                for entity in entities:
                    if type(entity).__name__ == "SensorInfo":
                        numeric[entity.key] = (entity.object_id, getattr(entity, "unit_of_measurement", "") or "")

                # The native API can deliver initial states before subscribe returns: hold them until on_up and
                # on_entities have been told, so each is a baseline of this connection (spec 4.3).
                initial_states = []

                def tell_state(oid, value, unit):
                    self._tell("on_state", host, oid, value, unit)

                def listener_state(oid, value, unit):
                    if initial_states is None:
                        tell_state(oid, value, unit)
                    else:
                        initial_states.append((oid, value, unit))

                def on_state(st, numeric=numeric, binary=binary):
                    k = getattr(st, "key", None)
                    if k in numeric:
                        oid, unit = numeric[k]
                        v = getattr(st, "state", None)
                        ok = not getattr(st, "missing_state", False) and isinstance(v, (int, float)) and math.isfinite(v)
                        listener_state(oid, float(v) if ok else None, unit)
                        return
                    if k in binary:
                        val = None if getattr(st, "missing_state", False) else bool(getattr(st, "state", False))
                        listener_state(binary[k], val, None)

                res = cli.subscribe_states(on_state)
                if asyncio.iscoroutine(res):
                    await res
                self._tell("on_up", host)
                self._tell("on_entities", host, set(binary.values()),
                           {oid for oid, unit in numeric.values() if unit == "lx"})
                for state in initial_states:
                    tell_state(*state)
                initial_states = None
                set_health(f"esp:{host}", True, 60)
                delay = 5
                while cli.is_connected:
                    self._tell("on_tick", host)
                    # A push connection has no poll: the liveness ping, not the connect alone, is its freshness.
                    # Without this stamp /health went stale 180 s after every connect (3 x poll_s, freshness()).
                    set_health(f"esp:{host}", True, 60)
                    await asyncio.sleep(1)
                raise ConnectionError("disconnected")
            except Exception as e:
                failed = True
                set_health(f"esp:{host}", False, 60)
                self._tell("on_down", host)
                self.log(f"esp {host}: {type(e).__name__}; retry in {delay} s")
            finally:
                if cli is not None:
                    try:
                        await cli.disconnect()
                    except Exception:
                        pass
            if failed:
                await asyncio.sleep(delay)
                delay = min(delay * 2, 60)


# ---------------------------------------------------------------- main
def household_loop():
    """Read the household sources every POLL seconds. Each reading goes to DLS 2 as a phone event inside
    household(); DLS 2 owns the Away debounce and the forced Home of /arrival."""
    global _last_state
    prev_detail = {}
    last = None
    while True:
        try:
            here, detail = household()
            record_sources(detail, prev_detail)
            if here is None:
                print("no presence source reachable:", detail, flush=True)
            else:
                want = "HOME" if here else "AWAY"
                if want != last:
                    print(time.strftime("%F %T"), "household ->", want, detail, flush=True)
                    last = _last_state = want
                    record("state", value=want, detail=json.dumps({"sources": detail}))
        except Exception as e:
            print(f"household loop: {type(e).__name__}: {e}", flush=True)
        time.sleep(POLL)


def start_sensors():
    """Connect the sensor adapter and the robot input to DLS 2. Returns the watcher and the robot source."""
    esp = EsphomeWatcher(log=print)
    _dls2.attach_sensors(esp)
    if esp.devs:
        esp.start()
    robot = None
    dls2_robot = _dls2.robot if _dls2.robot and _dls2.robot.rooms else None
    if ROBOT_URL and dls2_robot:
        robot = RobotSource()

        def update():
            now = time.time()
            dls2_robot.update(lambda name: robot.room_value(now, (name,)))

        RobotWatcher(robot_state_url(ROBOT_URL), ROBOT_POLL, robot, on_poll=update).start()
    return esp, robot


def discover():
    for q in ('{__name__=~"unpoller_client.*"}',):
        res = prom(q)
        seen = set()
        for r in res:
            m = r["metric"]
            key = (m.get("name"), m.get("hostname"), m.get("mac"))
            if PHONE.lower() in " ".join(str(v) for v in m.values()).lower() and key not in seen:
                seen.add(key); print(m)
        print(f"{len(seen)} matching client(s)")


def esp_check():
    """--esp-check: connect to every DLS2_SENSOR_HOSTS device and print its binary_sensor object_ids and states.
    It only reads, so it can run beside the live instance (the second-API-client check, spec 10.1)."""
    raw = os.environ.get("DLS2_SENSOR_HOSTS", "")
    try:
        hosts = json.loads(raw) if raw else {}
    except ValueError:
        sys.exit("DLS2_SENSOR_HOSTS must be a JSON object")
    devs = [(name, d) for name, d in hosts.items() if isinstance(d, dict) and d.get("host")]
    if not devs:
        print("no sensors in DLS2_SENSOR_HOSTS")
        return
    import asyncio
    try:
        import aioesphomeapi  # noqa: F401
    except ImportError:
        print("aioesphomeapi is not installed: pip install -r requirements.txt")
        return

    async def one(name, d):
        import aioesphomeapi
        host = d["host"]
        cli = aioesphomeapi.APIClient(host, ESPHOME_PORT, "", noise_psk=d.get("key") or None, timezone=os.environ.get("TZ") or None)
        states = {}
        try:
            await cli.connect(login=True)
            ents, _ = await cli.list_entities_services()
            bins = {e.key: e.object_id for e in ents if type(e).__name__ == "BinarySensorInfo"}
            print(f"{name} {host}: " + ", ".join(sorted(bins.values())))

            def on_state(st):
                oid = bins.get(getattr(st, "key", None))
                if oid:
                    states[oid] = getattr(st, "state", None) if not getattr(st, "missing_state", False) else None

            res = cli.subscribe_states(on_state)
            if asyncio.iscoroutine(res):
                await res
            await asyncio.sleep(2)
            for oid in sorted(bins.values()):
                print(f"  {oid}: {states.get(oid, 'no state received')}")
        except Exception as e:
            print(f"{name} {host}: {type(e).__name__}: {e}")
        finally:
            try:
                await cli.disconnect()
            except Exception:
                pass

    async def run():
        for name, d in devs:
            await one(name, d)

    asyncio.run(run())


def l360_report():
    if not L360_TOKEN:
        sys.exit("LIFE360_TOKEN not set")
    for k, rec in _l360_fetch().items():
        if k.isdigit() or "-" in k:
            continue  # skip the id-keyed duplicates
        age = (time.time() - rec["ts"]) / 60 if rec["ts"] else None
        print(f"{rec['first']}: place={rec['place'] or '(none)'} fix_age_min={age if age is None else round(age, 1)} "
              f"acc_m={rec['acc']} home={_l360_home(rec)}")


def _say_arrival(text):
    """One service-log line for /arrival. Never raises: a broken stdout must not cost the arrival or its row."""
    line = "".join(c for c in text if c.isprintable())  # the request's own text stays on this line
    with suppress(OSError, ValueError):
        print(time.strftime("%F %T"), f"arrival trigger: {line}", flush=True)


def _claim_arrival(request_id):
    """Take a pending /arrival off the list and stop its timer. Only one caller gets the entry."""
    with _fresh_lock:
        entry = _pending_arrivals.pop(request_id, None)
    if entry is not None:
        entry[2].cancel()
    return entry


def _close_overflowing_arrivals():
    """Over the cap, close the oldest requests now, each with its no_outcome row."""
    while True:
        with _fresh_lock:
            if len(_pending_arrivals) <= PENDING_ARRIVAL_MAX:
                return
            oldest = next(iter(_pending_arrivals))
        _expire_arrival(oldest)


def _expire_arrival(request_id):
    """No outcome arrived for this request (timer, or a full list): close it and say so."""
    entry = _claim_arrival(request_id)
    if entry is None:
        return
    source, detail, _ = entry
    record("trigger", source=source, value="no_outcome", detail=detail)
    _say_arrival(f"no outcome received (id={request_id}, source={source})")


def _handle_arrival_outcome(outcome):
    """Record the brain's /arrival decision so nothing claims a forced Home that did not happen."""
    global _last_arrival
    req_id = getattr(outcome, "request_id", "") or ""
    matched = _claim_arrival(req_id)
    if matched is not None:
        source, detail, _ = matched
    else:
        source = "dls2"
        fallback = {}
        if outcome.reason:
            fallback["reason"] = outcome.reason
        if req_id:
            fallback["request_id"] = req_id
        detail = json.dumps(fallback)
    label = outcome.reason or ("garage" if outcome.only_when_away else "shortcut")
    id_part = f", id={req_id}" if req_id else ""
    if outcome.forced:
        _last_arrival = time.time()
        _say_arrival(f"DLS 2 forced household HOME for 15 min ({label}, {outcome.why}{id_part})")
        record("trigger", source=source, value="forced", detail=detail)
    else:
        _say_arrival(f"ignored ({label}, {outcome.why}{id_part})")
        record("trigger", source=source, value=f"ignored:{outcome.why}", detail=detail)


def dls2_submit(event):
    runtime = _dls2
    if runtime is not None:
        runtime.submit(event)


class Dls2Handle:
    def __init__(self, runtime, thread):
        self.runtime, self.thread = runtime, thread

    def stop(self, timeout=5):
        global _dls2
        self.runtime.request_stop()
        self.thread.join(timeout=timeout)
        if _dls2 is self.runtime:
            _dls2 = None


def _dls2_start_failure(detail):
    message = f"DLS2 startup failed ({detail})"
    with suppress(Exception):
        print(message, flush=True)
    if NOTIFY_TO:
        with suppress(Exception):
            notify("DLS2 startup failed", message)


def start_dls2():
    """Start the DLS 2 runtime in this process. This service has no other job, so a failure is fatal."""
    global _dls2
    runtime = None
    try:
        from dls2rt.runtime import Runtime, ShadowRequiredError

        runtime = Runtime.from_env(notify if NOTIFY_TO else None, on_arrival=_handle_arrival_outcome)
        try:
            runtime.prepare()
        except ShadowRequiredError as exc:
            _dls2_start_failure(str(exc))
            return None
        handle = Dls2Handle(runtime, runtime.start_thread())
    except Exception as exc:
        _dls2_start_failure(type(exc).__name__)
        if runtime is not None:
            with suppress(Exception):
                runtime.request_stop()
        return None
    _dls2 = runtime
    return handle


def main():
    import signal

    if "--notify-test" in sys.argv:
        ok = notify("DLS presence: test alert", "Test from dls_presence.py --notify-test.")
        sys.exit(0 if ok else "no alert sent: set NOTIFY_TO (and check NOTIFY_SMTP)")
    if "--discover" in sys.argv:
        return discover()
    if "--l360" in sys.argv:
        return l360_report()
    if "--esp-check" in sys.argv:
        return esp_check()
    if "--status" in sys.argv:
        here, detail = household()
        print("household:", {True: "HOME", False: "AWAY", None: "UNKNOWN"}[here], detail)
        return
    handle = start_dls2()
    if handle is None:
        sys.exit("DLS 2 did not start")

    def terminate(_signum, _frame):
        handle.stop()
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, terminate)
    start_freshness()
    start_alarm_tls()
    print(f"dls_presence v{VERSION} starting", flush=True)
    start_sensors()
    household_loop()


if __name__ == "__main__":
    main()
