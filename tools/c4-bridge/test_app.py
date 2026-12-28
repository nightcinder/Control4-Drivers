"""Tests for the c4-bridge using a fake Director (no network). Run: pytest tools/c4-bridge"""
import asyncio
import json
import logging
import os
import sys

import pytest
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, os.path.dirname(__file__))
import app as c4  # noqa: E402

TOKEN = "test-bridge-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}

RAW_ITEMS = [
    {"id": 1, "name": "Home", "typeName": "site", "parentId": 0},
    {"id": 10, "name": "Kitchen Light", "typeName": "light", "parentId": 5, "roomName": "Kitchen"},
    {"id": 99, "name": "Roborock Driver", "typeName": "control4_roborock", "parentId": 1},
]


class FakeAccount:
    calls = 0

    def __init__(self, user, password):
        pass

    async def get_account_bearer_token(self):
        self.account_bearer_token = "acct-token"
        return self.account_bearer_token

    async def get_account_controllers(self):
        # The real library raises AttributeError when the account token was never requested.
        if not hasattr(self, "account_bearer_token"):
            raise AttributeError("account_bearer_token")
        return {"controllerCommonName": "control4_test_000"}

    async def get_director_bearer_token(self, name):
        FakeAccount.calls += 1
        return {"token": f"tok{FakeAccount.calls}", "validSeconds": 86400}


class FakeDirector:
    def __init__(self, ip, token, session=None):
        self.token = token
        self.posts = []
        self.reject_once = False
        self.down = False

    def _check(self):
        if self.down:
            raise OSError("unreachable")
        if self.reject_once:
            self.reject_once = False
            from pyControl4.error_handling import BadToken

            raise BadToken("bad")

    async def get_all_item_info(self):
        self._check()
        return RAW_ITEMS

    async def get_all_items_by_category(self, category):
        self._check()
        return [{"id": 10}] if category == "lights" else []

    async def get_item_variables(self, item_id):
        self._check()
        return [{"varName": "LIGHT_LEVEL", "value": 40}, {"varName": "X", "value": "Undefined"}]

    async def send_get_request(self, uri):
        self._check()
        assert "varnames=LIGHT_LEVEL" in uri
        return json.dumps([{"varName": "LIGHT_LEVEL", "value": 40}])

    async def send_post_request(self, uri, command, params, is_async=True):
        self._check()
        self.posts.append((uri, command, params))
        return "{}"


class FakeWebsocket:
    last = None

    def __init__(self, ip, session=None):
        self.callbacks = {}
        self.connected_with = []
        FakeWebsocket.last = self

    def add_item_callback(self, item_id, cb):
        self.callbacks[item_id] = cb

    async def sio_connect(self, token):
        self.connected_with.append(token)
        self._sio = FakeSio()

    async def sio_disconnect(self):
        if getattr(self, "_sio", None) is not None:
            self._sio.connected = False


class FakeSio:
    def __init__(self):
        self.connected = True


class FakeSession:
    async def close(self):
        pass


def make_bridge():
    FakeAccount.calls = 0
    return c4.Bridge(
        "u", "p", "host",
        account_factory=FakeAccount,
        director_factory=FakeDirector,
        websocket_factory=FakeWebsocket,
        session_factory=FakeSession,
    )


async def make_client(write=False, login=True):
    bridge = make_bridge()
    cfg = {"username": "u", "password": "p", "host": "host", "token": TOKEN, "write": write}
    application = c4.create_app(cfg, bridge=bridge, autostart=False)
    client = TestClient(TestServer(application))
    await client.start_server()
    if login:
        await bridge.login()
    return client, bridge


@pytest.mark.asyncio
async def test_token_required():
    with pytest.raises(RuntimeError):
        c4.create_app({"token": ""})


@pytest.mark.asyncio
async def test_auth_and_healthz():
    client, bridge = await make_client()
    try:
        assert (await client.get("/items")).status == 401
        assert (await client.get("/items", headers={"Authorization": "Bearer nope"})).status == 401
        r = await client.get("/healthz")
        assert r.status == 200
        body = await r.json()
        assert body["ok"] is True and body["director"] is True and "token_age_s" in body
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_healthz_503_when_director_down():
    client, bridge = await make_client(login=False)
    try:
        r = await client.get("/healthz")  # no auth needed, served while Director is down
        assert r.status == 503
        assert (await client.get("/items", headers=AUTH)).status == 503
    finally:
        await client.close()


class BrokenDirector(FakeDirector):
    """Answers, but every read fails: with an error, or with a rejected token."""
    error: Exception | None = None

    def _check(self):
        if BrokenDirector.error is not None:
            raise BrokenDirector.error


def _director_errors():
    from pyControl4.error_handling import BadToken, C4Exception

    return [C4Exception("server error"), ValueError("not JSON"), BadToken("rejected")]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", range(3))
async def test_healthz_503_while_every_read_fails(kind):
    client, bridge = await make_client(login=False)
    bridge._director_factory = BrokenDirector
    BrokenDirector.error = _director_errors()[kind]
    try:
        await bridge.login()
        assert (await client.get("/healthz")).status == 503, "a login alone does not prove that reads work"
        assert (await client.get("/items", headers=AUTH)).status in (502, 503)
        r = await client.get("/healthz")
        assert r.status == 503 and (await r.json())["ok"] is False
        BrokenDirector.error = None
        assert (await client.get("/items", headers=AUTH)).status == 200
        assert (await client.get("/healthz")).status == 200
        BrokenDirector.error = _director_errors()[kind]
        bridge._items_cache = None
        await client.get("/items", headers=AUTH)
        assert (await client.get("/healthz")).status == 503, "good before, failing now"
    finally:
        BrokenDirector.error = None
        await client.close()


@pytest.mark.asyncio
async def test_healthz_stays_ok_when_one_item_fails():
    client, bridge = await make_client()
    try:
        async def bad(item_id):
            raise ValueError("no such item")

        bridge.director.get_item_variables = bad
        assert (await client.get("/items/12345/variables", headers=AUTH)).status != 200
        assert (await client.get("/healthz")).status == 200
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_items_keeps_driver_without_proxy_and_filters():
    client, _ = await make_client()
    try:
        items = await (await client.get("/items", headers=AUTH)).json()
        assert {i["id"] for i in items} == {1, 10, 99}
        kitchen = next(i for i in items if i["id"] == 10)
        assert kitchen["room"] == "Kitchen" and kitchen["type"] == "light" and kitchen["parent"] == 5
        by_cat = await (await client.get("/items?category=lights", headers=AUTH)).json()
        assert [i["id"] for i in by_cat] == [10]
        by_search = await (await client.get("/items?search=roborock", headers=AUTH)).json()
        assert [i["id"] for i in by_search] == [99]
        one = await client.get("/items/99", headers=AUTH)
        assert (await one.json())["name"] == "Roborock Driver"
        assert (await client.get("/items/12345", headers=AUTH)).status == 404
        assert (await client.get("/items/abc", headers=AUTH)).status == 400
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_variables():
    client, _ = await make_client()
    try:
        r = await client.get("/items/10/variables?names=LIGHT_LEVEL", headers=AUTH)
        assert await r.json() == [{"name": "LIGHT_LEVEL", "value": 40}]
        r = await client.get("/items/10/variables", headers=AUTH)
        assert (await r.json())[1] == {"name": "X", "value": None}
        r = await client.get("/items/10/variables?names=a;b", headers=AUTH)
        assert r.status == 400
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_command_blocked_by_default_and_allowed_when_enabled():
    client, bridge = await make_client(write=False)
    try:
        r = await client.post("/items/10/command", json={"command": "ON"}, headers=AUTH)
        assert r.status == 403
        assert bridge.director.posts == []
    finally:
        await client.close()
    client, bridge = await make_client(write=True)
    try:
        r = await client.post("/items/10/command", json={"command": "SET_LEVEL", "params": {"LEVEL": 50}}, headers=AUTH)
        assert r.status == 200
        assert bridge.director.posts == [("/api/v1/items/10/commands", "SET_LEVEL", {"LEVEL": 50})]
        assert (await client.post("/items/10/command", json={"params": {}}, headers=AUTH)).status == 400
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_command_allowlist_items_and_commands():
    client, bridge = await make_client(write=True)
    try:
        # Item 99 (a driver, not in "lights") is refused even with a light command.
        r = await client.post("/items/99/command", json={"command": "ON"}, headers=AUTH)
        assert r.status == 403
        # A non-light command to a light is refused (e.g. an unlock).
        r = await client.post("/items/10/command", json={"command": "UNLOCK"}, headers=AUTH)
        assert r.status == 403
        r = await client.post("/items/10/command", json={"command": "ON; X"}, headers=AUTH)
        assert r.status == 403
        assert bridge.director.posts == []
        # Lower-case allowed command is normalised.
        r = await client.post("/items/10/command", json={"command": "on"}, headers=AUTH)
        assert r.status == 200
        assert bridge.director.posts == [("/api/v1/items/10/commands", "ON", {})]
        # Auth still required on the command route with writes on.
        assert (await client.post("/items/10/command", json={"command": "ON"})).status == 401
        bad = {"Authorization": "Bearer nope"}
        assert (await client.post("/items/10/command", json={"command": "ON"}, headers=bad)).status == 401
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_command_explicit_item_allowlist():
    bridge = make_bridge()
    cfg = {"token": TOKEN, "write": True, "write_items": frozenset({99}), "write_categories": ()}
    application = c4.create_app(cfg, bridge=bridge, autostart=False)
    client = TestClient(TestServer(application))
    await client.start_server()
    await bridge.login()
    try:
        assert (await client.post("/items/99/command", json={"command": "OFF"}, headers=AUTH)).status == 200
        # With no categories, the light is no longer allowed.
        assert (await client.post("/items/10/command", json={"command": "OFF"}, headers=AUTH)).status == 403
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_item_commands_exact_name_and_item_only():
    bridge = make_bridge()
    cfg = {"token": TOKEN, "write": True, "write_categories": (),
           "item_commands": {483: frozenset({"Release Room Override"})}}
    application = c4.create_app(cfg, bridge=bridge, autostart=False)
    client = TestClient(TestServer(application))
    await client.start_server()
    await bridge.login()
    try:
        ok = await client.post("/items/483/command", headers=AUTH,
                               json={"command": "Release Room Override", "params": {"ROOM": "Living Room"}})
        assert ok.status == 200
        # Exact case only, that item only, no other command on it, no nested params.
        assert (await client.post("/items/483/command", headers=AUTH,
                                  json={"command": "RELEASE ROOM OVERRIDE"})).status == 403
        assert (await client.post("/items/99/command", headers=AUTH,
                                  json={"command": "Release Room Override"})).status == 403
        assert (await client.post("/items/483/command", headers=AUTH,
                                  json={"command": "OFF"})).status == 403
        assert (await client.post("/items/483/command", headers=AUTH,
                                  json={"command": "Release Room Override",
                                        "params": {"ROOM": {"x": 1}}})).status == 400
    finally:
        await client.close()


def test_item_commands_parsing():
    parsed = c4._item_commands("483=Release Room Override| Bad!;Name ;abc=X;500=A|B|two  spaces")
    assert parsed == {483: frozenset({"Release Room Override"}), 500: frozenset({"A", "B"})}
    assert c4._item_commands("") == {}


@pytest.mark.asyncio
async def test_category_injection_refused():
    client, _ = await make_client()
    try:
        for bad in ("../items/5/commands", "lights?x=1", "LIGHTS", "a" * 40):
            r = await client.get("/items", params={"category": bad}, headers=AUTH)
            assert r.status == 400, bad
    finally:
        await client.close()


def test_cfg_from_env_parsing(monkeypatch):
    monkeypatch.setenv("C4_BRIDGE_WRITE", " 1 ")
    monkeypatch.setenv("C4_BRIDGE_WRITE_ITEMS", "476, 478,abc")
    monkeypatch.setenv("C4_BRIDGE_WRITE_COMMANDS", "on,off")
    monkeypatch.delenv("C4_BRIDGE_WRITE_CATEGORIES", raising=False)
    cfg = c4.cfg_from_env()
    assert cfg["write"] is True
    assert cfg["write_items"] == frozenset({476, 478})
    assert cfg["write_commands"] == frozenset({"ON", "OFF"})
    assert cfg["write_categories"] == ("lights",)
    monkeypatch.setenv("C4_BRIDGE_WRITE", "true")
    monkeypatch.delenv("C4_BRIDGE_WRITE_COMMANDS")
    cfg = c4.cfg_from_env()
    assert cfg["write"] is False
    assert cfg["write_commands"] == c4.DEFAULT_WRITE_COMMANDS


def test_cfg_from_env_host_defaults_when_unset_or_blank(monkeypatch):
    """0.1.10: the compose passes C4_HOST as "" (no stack value), so an empty host must fall
    back to the documented Director address instead of building wss:// with no host."""
    for blank in ("", "  "):
        monkeypatch.setenv("C4_HOST", blank)
        assert c4.cfg_from_env()["host"] == "ea1.onyxlens.com"
    monkeypatch.delenv("C4_HOST", raising=False)
    assert c4.cfg_from_env()["host"] == "ea1.onyxlens.com"
    monkeypatch.setenv("C4_HOST", "192.0.2.10")
    assert c4.cfg_from_env()["host"] == "192.0.2.10"


def test_create_app_refuses_to_start_without_a_host():
    """A required setting that is empty must fail loudly, never start a bridge that retries."""
    with pytest.raises(RuntimeError):
        c4.create_app({"username": "u", "password": "p", "host": "", "token": TOKEN})


@pytest.mark.asyncio
async def test_refresh_on_401_retries_with_new_token():
    client, bridge = await make_client()
    try:
        bridge._items_cache = None
        bridge.director.reject_once = True
        r = await client.get("/items", headers=AUTH)
        assert r.status == 200
        assert bridge.director.token == "tok2"
        assert FakeAccount.calls == 2
        assert FakeWebsocket.last.connected_with == ["tok1", "tok2"]
    finally:
        await client.close()


class RejectingDirector(FakeDirector):
    """A Director that rejects every token it is given (fresh ones too)."""

    def _check(self):
        from pyControl4.error_handling import BadToken

        raise BadToken("bad")


@pytest.mark.asyncio
async def test_login_does_not_deadlock_when_fresh_token_is_rejected():
    # 0.1.3: login() held the non-reentrant login lock while registering websocket
    # callbacks; an auth error there called login() again and waited forever.
    FakeAccount.calls = 0
    bridge = c4.Bridge(
        "u", "p", "host",
        account_factory=FakeAccount,
        director_factory=RejectingDirector,
        websocket_factory=FakeWebsocket,
        session_factory=FakeSession,
    )
    await asyncio.wait_for(bridge.login(), timeout=2)
    assert FakeAccount.calls == 1  # no nested login from inside the websocket connect
    assert FakeWebsocket.last.connected_with == ["tok1"]
    assert not bridge._login_lock.locked()
    # A REST call with a rejected token logs in once more, retries once, then gives up.
    with pytest.raises(Exception):
        await asyncio.wait_for(bridge.get_variables(483, []), timeout=2)
    assert FakeAccount.calls == 2
    assert not bridge._login_lock.locked()


class SlowRejectOnceDirector(FakeDirector):
    """Rejects every call made with the first token; yields so callers overlap."""

    async def get_item_variables(self, item_id):
        await asyncio.sleep(0.01)
        if self.token == "tok1":
            from pyControl4.error_handling import BadToken

            raise BadToken("expired")
        return [{"varName": "HEARTBEAT", "value": "00:00:00"}]


@pytest.mark.asyncio
async def test_concurrent_expired_requests_share_one_login():
    FakeAccount.calls = 0
    bridge = c4.Bridge(
        "u", "p", "host",
        account_factory=FakeAccount,
        director_factory=SlowRejectOnceDirector,
        websocket_factory=FakeWebsocket,
        session_factory=FakeSession,
    )
    await bridge.login()
    assert FakeAccount.calls == 1
    results = await asyncio.wait_for(
        asyncio.gather(*(bridge.get_variables(483, []) for _ in range(5))), timeout=2
    )
    assert all(r == [{"name": "HEARTBEAT", "value": "00:00:00"}] for r in results)
    assert FakeAccount.calls == 2  # one cloud login for all five, not five
    assert bridge.director.token == "tok2"


@pytest.mark.asyncio
async def test_items_cache_30s():
    client, bridge = await make_client()
    try:
        await client.get("/items", headers=AUTH)
        bridge.director.down = True  # cached answer must still work
        assert (await client.get("/items", headers=AUTH)).status == 200
        bridge._items_cache = None
        assert (await client.get("/items", headers=AUTH)).status == 503
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_websocket_forwards_events_and_auth():
    client, bridge = await make_client()
    try:
        assert (await client.get("/ws")).status == 401
        ws = await client.ws_connect("/ws?token=" + TOKEN)
        await asyncio.sleep(0.05)
        cb = FakeWebsocket.last.callbacks[10]
        await cb(10, {"iddevice": 10, "data": {"LIGHT_LEVEL": 75}})
        await cb(10, {"iddevice": 10, "data": [{"varName": "LIGHT_STATE", "value": 1}]})
        msg1 = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
        msg2 = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
        assert msg1 == {"item": 10, "var": "LIGHT_LEVEL", "value": 75}
        assert msg2 == {"item": 10, "var": "LIGHT_STATE", "value": 1}
        await ws.close()
        ws2 = await client.ws_connect("/ws", headers=AUTH)
        await ws2.close()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_login_retries_with_backoff(monkeypatch):
    bridge = make_bridge()
    attempts = {"n": 0}
    real = bridge.login

    async def flaky():
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise ConnectionError("no net")
        await real()

    async def fast_sleep(_):
        return None

    monkeypatch.setattr(bridge, "login", flaky)
    monkeypatch.setattr(c4.asyncio, "sleep", fast_sleep)
    await bridge._login_with_backoff()
    assert attempts["n"] == 3 and bridge.director_ok


def test_configure_logging_quiets_socketio_and_engineio(caplog):
    c4.configure_logging()
    assert logging.getLogger("socketio").level == logging.WARNING
    assert logging.getLogger("engineio").level == logging.WARNING
    assert logging.getLogger("socketio_v4.client").getEffectiveLevel() == logging.WARNING
    assert logging.getLogger("engineio_v3.client").getEffectiveLevel() == logging.WARNING
    with caplog.at_level(logging.INFO):
        logging.getLogger("socketio.client").info("packet")
        logging.getLogger("engineio.client").info("packet")
        c4.log.info("bridge ready")
    messages = [r.getMessage() for r in caplog.records]
    assert "bridge ready" in messages
    assert "packet" not in messages


def test_parse_event_good_odd_and_malformed(caplog):
    assert c4.parse_event(10, {"iddevice": 10, "data": {"LIGHT_LEVEL": 75}}) == [
        {"item": 10, "var": "LIGHT_LEVEL", "value": 75}
    ]
    assert c4.parse_event(10, {"iddevice": 10, "data": [{"varName": "LIGHT_STATE", "value": 1}]}) == [
        {"item": 10, "var": "LIGHT_STATE", "value": 1}
    ]

    # Odd but valid shapes: JSON string, UTF-8 bytes, top-level list, mixed list with metadata
    assert c4.parse_event(10, '{"data": {"TEMP": 72}}') == [{"item": 10, "var": "TEMP", "value": 72}]
    assert c4.parse_event(
        10, b'[{"varname": "MODE", "value": "Cool"}, {"name": "X", "value": "Undefined"}]'
    ) == [{"item": 10, "var": "MODE", "value": "Cool"}, {"item": 10, "var": "X", "value": None}]
    assert c4.parse_event(10, [None, "bad", {"A": 1, "nested": {"x": 2}, "evtName": "ignored"}]) == [
        {"item": 10, "var": "A", "value": 1}
    ]

    # Malformed shapes: must not raise and must log truncated copy at DEBUG
    long_bad = "x" * 300
    with caplog.at_level(logging.DEBUG, logger="c4-bridge"):
        for bad in (
            None,
            123,
            b"\xff\xfe",
            "{bad json",
            {"data": "not-a-dict"},
            {"data": None},
            [{"varName": None, "value": 1}],
            [{"varName": 123, "value": 1}],
            long_bad,
        ):
            assert c4.parse_event(10, bad) == []

    debug_msgs = [r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG]
    assert len(debug_msgs) >= 9
    truncated = [m for m in debug_msgs if "..." in m]
    assert truncated and all("x" * 250 not in m for m in truncated)


@pytest.mark.asyncio
async def test_websocket_listener_survives_malformed_and_unserializable_events(caplog):
    client, _bridge = await make_client()
    try:
        ws = await client.ws_connect("/ws?token=" + TOKEN)
        await asyncio.sleep(0.05)
        cb = FakeWebsocket.last.callbacks[10]
        with caplog.at_level(logging.DEBUG, logger="c4-bridge"):
            await cb(10, None)
            await cb(10, {"data": {"BAD": object()}})
            await cb(10, {"data": {"LIGHT_LEVEL": 88}})
        msg = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
        assert msg == {"item": 10, "var": "LIGHT_LEVEL", "value": 88}
        await ws.close()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_websocket_reconnect_on_login_and_after_connect_failure():
    bridge = make_bridge()
    fail_once = {"flag": True}
    orig_connect = FakeWebsocket.sio_connect

    async def flaky_connect(self, token):
        if fail_once["flag"]:
            fail_once["flag"] = False
            raise ConnectionError("ws down")
        await orig_connect(self, token)

    FakeWebsocket.sio_connect = flaky_connect
    try:
        await bridge.login()
        assert bridge.director_ok is True
        assert FakeWebsocket.last.connected_with == []
        registered_count = len(bridge._registered)
        assert registered_count == len(RAW_ITEMS)

        await bridge.login()
        assert FakeWebsocket.last.connected_with == ["tok2"]
        assert len(bridge._registered) == registered_count
    finally:
        FakeWebsocket.sio_connect = orig_connect


@pytest.mark.asyncio
async def test_supervisor_token_refresh_before_expiry_and_retry_on_failure(monkeypatch, caplog):
    bridge = make_bridge()
    now = {"t": 0.0}
    real_sleep = asyncio.sleep
    attempts = {"n": 0}
    login_times = []
    real_login = bridge.login

    async def fake_sleep(dt):
        now["t"] += dt
        await real_sleep(0)

    async def flaky_refresh():
        attempts["n"] += 1
        if attempts["n"] == 2:
            raise ConnectionError("cloud down")
        await real_login()
        login_times.append(now["t"])

    monkeypatch.setattr(c4.time, "monotonic", lambda: now["t"])
    monkeypatch.setattr(c4.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(bridge, "login", flaky_refresh)

    with caplog.at_level(logging.WARNING, logger="c4-bridge"):
        await bridge.start()
        try:
            for _ in range(20):
                if len(login_times) >= 2:
                    break
                await real_sleep(0)
        finally:
            await bridge.stop()

    assert len(login_times) >= 2
    assert login_times[0] == 0.0
    assert 20 * 3600 <= login_times[1] < 86400
    assert FakeAccount.calls >= 2
    assert bridge.director_ok is True
    assert any("login failed (ConnectionError), retry in 5s" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_healthz_reports_websocket_flag_without_failing_rest():
    client, bridge = await make_client()
    try:
        body = await (await client.get("/healthz")).json()
        assert body["websocket"] is True and body["ws_reconnects"] == 0
        FakeWebsocket.last._sio.connected = False
        r = await client.get("/healthz")
        body = await r.json()
        # REST health follows the Director only; websocket is informational.
        assert r.status == 200 and body["ok"] is True and body["websocket"] is False
    finally:
        await client.close()


async def _run_watchdog(bridge, monkeypatch, until):
    real_sleep = asyncio.sleep
    sleeps = []

    async def fake_sleep(dt):
        sleeps.append(dt)
        await real_sleep(0)

    monkeypatch.setattr(c4.asyncio, "sleep", fake_sleep)
    task = asyncio.ensure_future(bridge._ws_watchdog())
    try:
        for _ in range(200):
            if until():
                break
            await real_sleep(0)
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    return sleeps


@pytest.mark.asyncio
async def test_ws_watchdog_reconnects_after_failed_first_connect(monkeypatch):
    bridge = make_bridge()
    orig_connect = FakeWebsocket.sio_connect

    async def failing_connect(self, token):
        raise ConnectionError("ws down")

    FakeWebsocket.sio_connect = failing_connect
    try:
        await bridge.login()
    finally:
        FakeWebsocket.sio_connect = orig_connect
    assert bridge.websocket_up() is False

    await _run_watchdog(bridge, monkeypatch, lambda: bridge.websocket_up())
    assert bridge.websocket_up() is True
    assert bridge.ws_reconnects == 1
    assert FakeWebsocket.last.connected_with == ["tok1"]


@pytest.mark.asyncio
async def test_ws_watchdog_waits_two_checks_and_backs_off(monkeypatch):
    bridge = make_bridge()
    await bridge.login()
    FakeWebsocket.last._sio.connected = False

    async def failing_connect(self, token):
        raise ConnectionError("ws down")

    monkeypatch.setattr(FakeWebsocket, "sio_connect", failing_connect)
    sleeps = await _run_watchdog(bridge, monkeypatch, lambda: bridge.ws_reconnects >= 3)
    assert bridge.ws_reconnects >= 3
    # First reconnect only after WS_DOWN_CHECKS checks at the normal interval, then doubling.
    assert sleeps[:2] == [c4.WS_CHECK_S, c4.WS_CHECK_S]
    assert sleeps[2] == c4.WS_CHECK_S * 2 and sleeps[3] == c4.WS_CHECK_S * 4
    assert max(sleeps) <= c4.WS_RETRY_MAX_S


@pytest.mark.asyncio
async def test_ws_watchdog_leaves_healthy_socket_alone(monkeypatch):
    bridge = make_bridge()
    await bridge.login()
    sleeps = await _run_watchdog(bridge, monkeypatch, lambda: False)
    assert bridge.ws_reconnects == 0
    assert FakeWebsocket.last.connected_with == ["tok1"]
    assert set(sleeps) == {c4.WS_CHECK_S}


@pytest.mark.asyncio
async def test_write_attempts_are_logged_with_name_and_caller(caplog):
    """0.1.7: every write attempt leaves a trace. This is the fix for the 2026-12-02 Laundry
    dimmer change (35% then 30%) that nothing recorded."""
    caplog.set_level(logging.INFO, logger="c4-bridge")
    client, bridge = await make_client(write=True)
    try:
        r = await client.post(
            "/items/10/command",
            json={"command": "SET_LEVEL", "params": {"LEVEL": 35}},
            headers={**AUTH, "User-Agent": "mcp-gateway/1.0"},
        )
        assert r.status == 200
        r = await client.post("/items/99/command", json={"command": "ON"}, headers=AUTH)
        assert r.status == 403
        r = await client.post("/items/10/command", json={"command": "UNLOCK"}, headers=AUTH)
        assert r.status == 403
    finally:
        await client.close()
    text = "\n".join(rec.getMessage() for rec in caplog.records if rec.name == "c4-bridge")
    assert "write ok=True item=10 name='Kitchen Kitchen Light' command=SET_LEVEL" in text
    assert "params={'LEVEL': 35}" in text
    assert "ua=mcp-gateway/1.0" in text
    assert "write ok=False item=99" in text and "item not allowed for writes" in text
    assert "command not allowed: UNLOCK" in text
    # Credentials and tokens must never reach the log.
    assert TOKEN not in text and "Bearer" not in text


# ---- 0.1.8 Loki event sink ----------------------------------------------------------

from aiohttp import web as _web  # noqa: E402


class FakeLoki:
    def __init__(self, fail_first=0, status=500):
        self.pushes = []
        self.fail_first = fail_first
        self.status = status
        self.server = None

    async def handle(self, request):
        if self.fail_first > 0:
            self.fail_first -= 1
            return _web.Response(status=self.status)
        self.pushes.append(await request.json())
        return _web.Response(status=204)

    async def start(self):
        app = _web.Application()
        app.router.add_post("/loki/api/v1/push", self.handle)
        self.server = TestServer(app)
        await self.server.start_server()
        return f"http://{self.server.host}:{self.server.port}"

    async def close(self):
        await self.server.close()

    def lines(self):
        out = []
        for p in self.pushes:
            for st in p["streams"]:
                for ts, line in st["values"]:
                    out.append((st["stream"], ts, json.loads(line)))
        return out


def make_loki_bridge(url, **kw):
    FakeAccount.calls = 0
    kw.setdefault("loki_flush_s", 0.1)
    return c4.Bridge("u", "p", "host", account_factory=FakeAccount, director_factory=FakeDirector,
                     websocket_factory=FakeWebsocket, session_factory=FakeSession, loki_url=url, **kw)


async def _wait_for(cond, timeout=3.0):
    end = asyncio.get_event_loop().time() + timeout
    while not cond():
        assert asyncio.get_event_loop().time() < end, "timeout"
        await asyncio.sleep(0.02)


@pytest.mark.asyncio
async def test_loki_labels_line_content_old_value_and_batching():
    loki = FakeLoki()
    url = await loki.start()
    bridge = make_loki_bridge(url)
    try:
        await bridge.login()
        await bridge.start()
        cb = FakeWebsocket.last.callbacks[10]
        await cb(10, {"iddevice": 10, "data": {"LIGHT_LEVEL": 75}})
        await cb(10, {"iddevice": 10, "data": {"LIGHT_LEVEL": 50}})
        await cb(99, {"iddevice": 99, "data": [{"varName": "STATE", "value": "idle"}]})
        await cb(12345, {"iddevice": 12345, "data": {"X": 1}})  # unknown id
        await _wait_for(lambda: len(loki.lines()) == 4)
        assert len(loki.pushes) == 1  # one batch
        lines = loki.lines()
        by_item = {}
        for stream, ts, body in lines:
            by_item.setdefault(body["item"], []).append((stream, body))
        s10, b10 = by_item[10][0]
        assert s10 == {"job": "control4-events", "room": "Kitchen", "category": "light"}
        assert b10 == {"item": 10, "name": "Kitchen Light", "var": "LIGHT_LEVEL", "value": 75}
        assert by_item[10][1][1]["old"] == 75 and by_item[10][1][1]["value"] == 50
        s99, b99 = by_item[99][0]
        assert s99["room"] == "none" and s99["category"] == "control4_roborock"
        assert by_item[12345][0][1]["name"] == "item-12345"
        assert bridge.events_pushed == 4 and bridge.last_push_ok is True and bridge.push_errors == 0
    finally:
        await bridge.stop()
        await loki.close()


@pytest.mark.asyncio
async def test_loki_batch_size_limit():
    loki = FakeLoki()
    url = await loki.start()
    bridge = make_loki_bridge(url, loki_batch_max=3, loki_flush_s=5)
    try:
        await bridge.login()
        await bridge.start()
        cb = FakeWebsocket.last.callbacks[10]
        for i in range(3):
            await cb(10, {"iddevice": 10, "data": {"V": i}})
        await _wait_for(lambda: len(loki.lines()) == 3, timeout=2)  # full batch flushes before 5 s
    finally:
        await bridge.stop()
        await loki.close()


@pytest.mark.asyncio
async def test_loki_disabled_without_url_and_with_events_off():
    bridge = make_bridge()
    assert bridge.loki_enabled is False
    await bridge.login()
    await FakeWebsocket.last.callbacks[10](10, {"iddevice": 10, "data": {"V": 1}})
    assert bridge._loki_queue.qsize() == 0
    await bridge.start()
    assert len(bridge._tasks) == 3  # supervisor + watchdog + variable poller, no loki task
    await bridge.stop()
    off = make_loki_bridge("http://x:1", loki_events=False)
    assert off.loki_enabled is False
    cfg = c4.cfg_from_env()
    assert cfg["loki_url"] == "" and cfg["loki_events"] is True


def test_loki_url_normalising(monkeypatch):
    assert c4._loki_push_url("") == ""
    assert c4._loki_push_url("http://a:3500") == "http://a:3500/loki/api/v1/push"
    assert c4._loki_push_url("http://a:3500/") == "http://a:3500/loki/api/v1/push"
    assert c4._loki_push_url("http://a/loki/api/v1/push") == "http://a/loki/api/v1/push"
    monkeypatch.setenv("LOKI_URL", "http://a:1")
    monkeypatch.setenv("LOKI_EVENTS", "0")
    cfg = c4.cfg_from_env()
    assert cfg["loki_url"] == "http://a:1" and cfg["loki_events"] is False


@pytest.mark.asyncio
async def test_loki_queue_overflow_drops_oldest():
    bridge = make_loki_bridge("http://127.0.0.1:1", loki_queue_max=3)
    await bridge.login()
    cb = FakeWebsocket.last.callbacks[10]
    for i in range(5):
        await cb(10, {"iddevice": 10, "data": {"V": i}})
    assert bridge._loki_queue.qsize() == 3 and bridge.events_dropped == 2
    kept = [bridge._loki_queue.get_nowait()["value"] for _ in range(3)]
    assert kept == [2, 3, 4]
    await bridge.stop()


@pytest.mark.asyncio
async def test_loki_push_error_retries_and_does_not_break_events(caplog):
    caplog.set_level(logging.INFO, logger="c4-bridge")
    loki = FakeLoki(fail_first=3, status=500)
    url = await loki.start()
    bridge = make_loki_bridge(url, loki_retry_start_s=0.05, loki_retry_max_s=0.1)
    client = None
    try:
        await bridge.login()
        await bridge.start()
        ws_q = bridge.subscribe()
        cb = FakeWebsocket.last.callbacks[10]
        await cb(10, {"iddevice": 10, "data": {"V": 1}})
        assert json.loads(ws_q.get_nowait())["value"] == 1  # websocket clients still served
        await cb(10, {"iddevice": 10, "data": {"V": 2}})  # handler keeps working during failures
        await _wait_for(lambda: len(loki.lines()) == 2)
        assert bridge.push_errors == 3 and bridge.last_push_ok is True and bridge.events_pushed == 2
        warns = [r for r in caplog.records if r.levelno == logging.WARNING and "loki push failing" in r.message]
        assert len(warns) == 1  # one warning per failure streak
    finally:
        await bridge.stop()
        await loki.close()


@pytest.mark.asyncio
async def test_loki_unreachable_does_not_break_on_event_or_healthz():
    bridge = make_loki_bridge("http://127.0.0.1:1", loki_retry_start_s=0.05, loki_retry_max_s=0.1)
    cfg = {"username": "u", "password": "p", "host": "host", "token": TOKEN, "write": False}
    client = TestClient(TestServer(c4.create_app(cfg, bridge=bridge, autostart=False)))
    await client.start_server()
    try:
        await bridge.login()
        await bridge.start()
        await FakeWebsocket.last.callbacks[10](10, {"iddevice": 10, "data": {"V": 1}})
        await _wait_for(lambda: bridge.push_errors >= 1)
        r = await client.get("/healthz")
        body = await r.json()
        assert r.status == 200
        assert body["loki"]["push_errors"] >= 1 and body["loki"]["last_push_ok"] is False
        assert body["loki"]["enabled"] is True and "events_pushed" in body["loki"] and "events_dropped" in body["loki"]
        assert (await client.get("/items", headers=AUTH)).status == 200
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_loki_rejected_batch_is_dropped_not_resent():
    loki = FakeLoki(fail_first=1, status=400)
    url = await loki.start()
    bridge = make_loki_bridge(url)
    try:
        await bridge.login()
        await bridge.start()
        cb = FakeWebsocket.last.callbacks[10]
        await cb(10, {"iddevice": 10, "data": {"V": 1}})
        await _wait_for(lambda: bridge.events_dropped == 1)
        await cb(10, {"iddevice": 10, "data": {"V": 2}})
        await _wait_for(lambda: bridge.events_pushed == 1)
    finally:
        await bridge.stop()
        await loki.close()


@pytest.mark.asyncio
async def test_healthz_has_no_loki_block_when_disabled():
    client, bridge = await make_client()
    try:
        assert "loki" not in await (await client.get("/healthz")).json()
    finally:
        await client.close()


# ---- 0.1.9 variable poller ------------------------------------------------------------
# Ground truth (live capture 2026-12-06): the Director websocket delivers UI notifications and
# driver commands for item 483 (Daylight Lighting Scheduler) but never a variable change; its
# HEARTBEAT variable changed twice over REST in 340 s with zero HEARTBEAT messages on the socket.

POLL_ITEMS = [
    {"id": 10, "name": "Kitchen Light", "typeName": "light", "filename": "light_v2.c4i", "roomName": "Kitchen",
     "parentId": 531},
    {"id": 483, "name": "Daylight Lighting Scheduler", "typeName": "device",
     "filename": "daylight_lighting_scheduler.c4z", "roomName": "Equipment"},
    {"id": 531, "name": "roborock", "typeName": "device", "filename": "roborock.c4z"},
]


class PollDirector(FakeDirector):
    """Variables are a mutable script: PollDirector.vars[item_id] = [{"varName", "value"}]."""
    vars: dict = {}
    fail_items: set = set()
    asked: list = []
    hold: dict = {}  # test hook: item -> asyncio.Event; the call answers the snapshot taken before the wait

    async def get_all_item_info(self):
        self._check()
        return POLL_ITEMS

    async def get_item_variables(self, item_id):
        self._check()
        PollDirector.asked.append(item_id)
        if item_id in PollDirector.fail_items:
            raise ValueError("boom")
        snap = [dict(v) for v in PollDirector.vars.get(item_id, [])]
        if item_id in PollDirector.hold:
            await PollDirector.hold[item_id].wait()
        return snap


def make_poll_bridge(loki_url="", **kw):
    FakeAccount.calls = 0
    PollDirector.asked = []
    PollDirector.fail_items = set()
    PollDirector.hold = {}
    PollDirector.vars = {
        10: [{"varName": "LIGHT_LEVEL", "value": 0}],
        483: [{"varName": "HEARTBEAT", "value": "2026-12-06T15:52:51"}, {"varName": "PRESENCE", "value": "HOME"}],
        531: [{"varName": "UI_STATE", "value": "s1"}, {"varName": "UI_ART", "value": "data:image/jpeg;base64,AAAA"}],
    }
    return c4.Bridge("u", "p", "host", account_factory=FakeAccount, director_factory=PollDirector,
                     websocket_factory=FakeWebsocket, session_factory=FakeSession, loki_url=loki_url,
                     loki_flush_s=0.1, **kw)


def drain(q):
    out = []
    while not q.empty():
        out.append(json.loads(q.get_nowait()))
    return out


@pytest.mark.asyncio
async def test_poll_driver_variable_change_reaches_ws_and_loki():
    """Fails on 0.1.8 (no poller: AttributeError on poll_once, and the websocket never carries it)."""
    loki = FakeLoki()
    url = await loki.start()
    bridge = make_poll_bridge(url)
    try:
        await bridge.login()
        await bridge.start()
        q = bridge.subscribe()
        assert await bridge.poll_once() == 0  # first pass: baseline only
        assert drain(q) == []
        PollDirector.vars[483][0]["value"] = "2026-12-06T15:57:51"
        assert await bridge.poll_once() == 1
        assert drain(q) == [{"item": 483, "var": "HEARTBEAT", "value": "2026-12-06T15:57:51"}]
        await _wait_for(lambda: len(loki.lines()) == 1)
        stream, _ts, body = loki.lines()[0]
        assert stream == {"job": "control4-events", "room": "Equipment", "category": "device"}
        assert body == {"item": 483, "name": "Daylight Lighting Scheduler", "var": "HEARTBEAT",
                        "value": "2026-12-06T15:57:51", "old": "2026-12-06T15:52:51"}
    finally:
        await bridge.stop()
        await loki.close()


@pytest.mark.asyncio
async def test_poll_unchanged_emits_nothing_and_only_drivers_are_polled():
    bridge = make_poll_bridge()
    await bridge.login()
    q = bridge.subscribe()
    await bridge.poll_once()
    assert await bridge.poll_once() == 0
    assert await bridge.poll_once() == 0
    assert drain(q) == []
    assert set(PollDirector.asked) == {483, 531}  # the light_v2.c4i proxy (item 10) is not polled
    await bridge.stop()


@pytest.mark.asyncio
async def test_poll_new_variable_and_new_item_after_baseline():
    bridge = make_poll_bridge()
    await bridge.login()
    q = bridge.subscribe()
    await bridge.poll_once()
    PollDirector.vars[483].append({"varName": "LAST_ERROR", "value": "x"})  # C4:AddVariable at runtime
    assert await bridge.poll_once() == 1
    assert drain(q) == [{"item": 483, "var": "LAST_ERROR", "value": "x"}]
    PollDirector.vars[483][2]["value"] = "Undefined"
    await bridge.poll_once()
    assert drain(q) == [{"item": 483, "var": "LAST_ERROR", "value": None}]
    await bridge.stop()


@pytest.mark.asyncio
async def test_poll_skips_ui_art_cuts_long_values_and_survives_item_errors():
    bridge = make_poll_bridge(poll_value_max=10)
    await bridge.login()
    q = bridge.subscribe()
    await bridge.poll_once()
    PollDirector.vars[531][1]["value"] = "data:image/jpeg;base64,BBBB"  # UI_ART: skipped
    PollDirector.vars[531][0]["value"] = "x" * 50
    PollDirector.fail_items = {483}
    assert await bridge.poll_once() == 1
    assert drain(q) == [{"item": 531, "var": "UI_STATE", "value": "x" * 10 + "..."}]
    assert bridge.poll_errors == 1
    PollDirector.fail_items = set()
    PollDirector.vars[483][0]["value"] = 7
    assert await bridge.poll_once() == 1  # 483 recovers with its old baseline intact
    await bridge.stop()


@pytest.mark.asyncio
async def test_poll_once_records_late_director_outage_and_ends_the_pass():
    """Fails before the fix: one good read kept director_ok True and read every remaining item."""
    bridge = make_poll_bridge()
    await bridge.login()
    orig_info = bridge.director.get_all_item_info
    orig_get = bridge.director.get_item_variables
    items = [
        {"id": 483, "name": "Daylight Lighting Scheduler", "typeName": "device",
         "filename": "daylight_lighting_scheduler.c4z"},
        {"id": 531, "name": "roborock", "typeName": "device", "filename": "roborock.c4z"},
        {"id": 532, "name": "Late Driver", "typeName": "device", "filename": "late.c4z"},
    ]
    reads = []
    info_calls = 0

    async def items_then_down():
        nonlocal info_calls
        info_calls += 1
        if info_calls > 1:
            raise TimeoutError()
        return items

    async def first_ok_then_down(item_id):
        reads.append(item_id)
        if item_id == 483:
            return [{"varName": "HEARTBEAT", "value": "2026-12-06T15:52:51"}]
        raise TimeoutError()

    bridge.director.get_all_item_info = items_then_down
    bridge.director.get_item_variables = first_ok_then_down
    bridge._items_cache = None
    try:
        bridge.director_ok = True
        with pytest.raises(c4.DirectorDown):
            await bridge.poll_once()
        assert bridge.director_ok is False
        assert reads == [483, 531]  # 532 is not read after the outage probe fails
        assert info_calls == 2  # pass start item list, then the outage probe
        assert bridge.poll_cycles == 0
        reads.clear()
        with pytest.raises(c4.DirectorDown):  # a second pass in the outage still records it
            await bridge.poll_once()
        assert bridge.director_ok is False
        assert reads == [483, 531]
    finally:
        bridge.director.get_all_item_info = orig_info
        bridge.director.get_item_variables = orig_get
        await bridge.stop()


@pytest.mark.asyncio
async def test_poll_once_empty_probe_reply_keeps_single_item_failure_per_item():
    """An empty item-list reply still means the Director answered, so the pass continues."""
    bridge = make_poll_bridge()
    await bridge.login()
    orig_info = bridge.director.get_all_item_info
    orig_get = bridge.director.get_item_variables
    info_calls = 0
    reads = []

    async def items_then_empty():
        nonlocal info_calls
        info_calls += 1
        return POLL_ITEMS if info_calls == 1 else []

    async def one_ok_then_timeout(item_id):
        reads.append(item_id)
        if item_id == 483:
            return [{"varName": "HEARTBEAT", "value": "x"}]
        raise TimeoutError()

    bridge.director.get_all_item_info = items_then_empty
    bridge.director.get_item_variables = one_ok_then_timeout
    bridge._items_cache = None
    try:
        bridge.director_ok = True
        assert await bridge.poll_once() == 0
        assert bridge.director_ok is True
        assert reads == [483, 531]
        assert info_calls == 2
    finally:
        bridge.director.get_all_item_info = orig_info
        bridge.director.get_item_variables = orig_get
        await bridge.stop()


@pytest.mark.asyncio
async def test_poll_loop_runs_from_start_and_can_be_switched_off():
    bridge = make_poll_bridge(poll_s=0.05)
    await bridge.login()
    q = bridge.subscribe()
    await bridge.start()
    await _wait_for(lambda: bridge.poll_cycles >= 1)
    PollDirector.vars[483][1]["value"] = "AWAY"
    await _wait_for(lambda: bridge.poll_events >= 1)
    assert {"item": 483, "var": "PRESENCE", "value": "AWAY"} in drain(q)
    await bridge.stop()
    off = make_poll_bridge(poll_s=0)
    await off.login()
    await off.start()
    await asyncio.sleep(0.1)
    assert off.poll_cycles == 0
    await off.stop()


def test_poll_cfg_from_env(monkeypatch):
    for k in ("C4_POLL_S", "C4_POLL_SKIP_VARS", "C4_POLL_VALUE_MAX"):
        monkeypatch.delenv(k, raising=False)
    cfg = c4.cfg_from_env()
    assert cfg["poll_s"] == 30.0 and cfg["poll_skip_vars"] == {"UI_ART"} and cfg["poll_value_max"] == 1000
    monkeypatch.setenv("C4_POLL_S", "0")
    monkeypatch.setenv("C4_POLL_SKIP_VARS", "UI_ART, UI_STATE")
    monkeypatch.setenv("C4_POLL_VALUE_MAX", "abc")
    cfg = c4.cfg_from_env()
    assert cfg["poll_s"] == 0 and cfg["poll_skip_vars"] == {"UI_ART", "UI_STATE"} and cfg["poll_value_max"] == 1000


# ---- 0.1.11 websocket-triggered driver reads ------------------------------------------
# A change that flips and flips back inside one poll interval (0 -> 1 -> 0 in 26 s on the
# shower driver) was lost. A websocket event from a driver, or from one of its items, now
# re-reads that driver's variables after a short debounce, so the poll no longer decides alone.


async def _wait_for_fast(bridge, n):
    await _wait_for(lambda: bridge.fast_reads >= n)


@pytest.mark.asyncio
async def test_flip_and_back_between_polls_emits_both_changes():
    """Fails on 0.1.10: the value goes and comes back with no poll in between, so nothing was emitted."""
    bridge = make_poll_bridge(fast_read_s=0.02)
    await bridge.login()
    q = bridge.subscribe()
    await bridge.poll_once()  # baseline
    cb = FakeWebsocket.last.callbacks[483]
    before = PollDirector.vars[483][0]["value"]
    PollDirector.vars[483][0]["value"] = "B"
    await cb(483, {"iddevice": 483, "data": {"evtName": "UPDATE_PROPERTY"}})
    await _wait_for_fast(bridge, 1)
    PollDirector.vars[483][0]["value"] = before
    await cb(483, {"iddevice": 483, "data": {"evtName": "UPDATE_PROPERTY"}})
    await _wait_for_fast(bridge, 2)
    assert drain(q) == [{"item": 483, "var": "HEARTBEAT", "value": "B"},
                        {"item": 483, "var": "HEARTBEAT", "value": before}]
    assert await bridge.poll_once() == 0  # the poll sees nothing new: no duplicates
    await bridge.stop()


@pytest.mark.asyncio
async def test_websocket_reads_coalesce_and_proxy_event_reads_its_driver():
    bridge = make_poll_bridge(fast_read_s=0.2)
    await bridge.login()
    await bridge.poll_once()
    PollDirector.asked.clear()
    cb483 = FakeWebsocket.last.callbacks[483]
    for _ in range(5):  # one window: one read
        await cb483(483, {"iddevice": 483, "data": {"evtName": "UPDATE_PROPERTY"}})
    await _wait_for_fast(bridge, 1)
    await asyncio.sleep(0.3)
    assert bridge.fast_reads == 1 and PollDirector.asked == [483]
    # the light proxy (item 10) is not polled, but its event reads its parent driver (531)
    await FakeWebsocket.last.callbacks[10](10, {"iddevice": 10, "data": {"LIGHT_LEVEL": 5}})
    await _wait_for_fast(bridge, 2)
    assert PollDirector.asked == [483, 531]
    await bridge.stop()


@pytest.mark.asyncio
async def test_change_sent_on_websocket_and_seen_by_poll_is_emitted_once():
    """Fails on 0.1.10: the websocket carries the new value and the next poll sends it again."""
    bridge = make_poll_bridge(fast_read_s=0)
    await bridge.login()
    q = bridge.subscribe()
    await bridge.poll_once()
    cb = FakeWebsocket.last.callbacks[483]
    PollDirector.vars[483][0]["value"] = "C"
    await cb(483, {"iddevice": 483, "data": [{"varName": "HEARTBEAT", "value": "C"}]})
    assert drain(q) == [{"item": 483, "var": "HEARTBEAT", "value": "C"}]
    assert await bridge.poll_once() == 0
    await cb(483, {"iddevice": 483, "data": [{"varName": "HEARTBEAT", "value": "C"}]})  # repeat
    assert drain(q) == []
    await bridge.stop()


@pytest.mark.asyncio
async def test_read_in_flight_cannot_emit_older_value_after_websocket_value():
    """Fails on 11dd305: the websocket value B is emitted and sets the baseline to B; the read that
    was already in flight then returns the older A, emits it after B, and sets the baseline back
    to A, so the next poll emits B again. 0.1.11: the read skips HEARTBEAT (B arrived during its
    call), so only B is emitted and the baseline stays B."""
    bridge = make_poll_bridge(fast_read_s=0)
    await bridge.login()
    q = bridge.subscribe()
    await bridge.poll_once()  # baseline: HEARTBEAT = 2026-12-06T15:52:51
    PollDirector.vars[483][0]["value"] = "A"
    gate = asyncio.Event()
    PollDirector.hold[483] = gate
    read = asyncio.create_task(bridge._read_item(483))
    await asyncio.sleep(0.05)  # the read has taken its snapshot (A) and waits on the gate
    PollDirector.vars[483][0]["value"] = "B"
    cb = FakeWebsocket.last.callbacks[483]
    ws = asyncio.create_task(cb(483, {"iddevice": 483, "data": [{"varName": "HEARTBEAT", "value": "B"}]}))
    await asyncio.sleep(0.05)
    assert ws.done()  # the websocket value does not wait behind the read's Director call
    gate.set()
    PollDirector.hold.clear()
    await asyncio.gather(read, ws)
    assert drain(q) == [{"item": 483, "var": "HEARTBEAT", "value": "B"}]  # never the older A
    assert await bridge.poll_once() == 0  # the baseline is B: nothing is emitted again
    assert drain(q) == []
    await bridge.stop()


@pytest.mark.asyncio
async def test_cancelled_fast_read_clears_pending_and_stop_leaves_no_fast_task():
    """Fails on 11dd305: a fast read cancelled while it sleeps leaves its item pending forever, and
    a websocket event after stop() starts a read that stop() never cancels."""
    bridge = make_poll_bridge(fast_read_s=10)  # long window: the read is still sleeping
    await bridge.login()
    await bridge.poll_once()
    cb = FakeWebsocket.last.callbacks[483]
    msg = {"iddevice": 483, "data": {"evtName": "UPDATE_PROPERTY"}}
    await cb(483, msg)
    (task,) = bridge._fast_tasks
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert 483 not in bridge._fast_pending
    await cb(483, msg)  # the next event schedules a new read
    assert len(bridge._fast_tasks) == 1
    await bridge.stop()
    assert bridge._fast_tasks == set()
    await cb(483, msg)  # after stop(): no read is scheduled
    assert bridge._fast_tasks == set()


# ---- 0.2.0 generic /house API, helix token, driver page relay -------------------------

HELIX_TOKEN = "test-helix-token"
HELIX_AUTH = {"Authorization": f"Bearer {HELIX_TOKEN}"}

SAMPLE_HOUSE_CONFIG = {
    "rooms": [
        {
            "id": "whole-house",
            "name": "Whole house",
            "wholeHouse": True,
            "tiles": [
                {
                    "id": "side-door",
                    "name": "Side door",
                    "type": "door",
                    "itemId": 20,
                    "doorKind": "door",
                    "shutVar": "STATE",
                    "shutValues": ["Closed"],
                    "openCommand": "OPEN",
                    "closeCommand": "CLOSE",
                },
                {
                    "id": "front-lock",
                    "name": "Front lock",
                    "type": "door",
                    "itemId": 21,
                    "stateItemId": 22,
                    "doorKind": "lock",
                    "shutVar": "LockStatus",
                    "shutValues": ["locked"],
                    "openCommand": "Unlock",
                    "closeCommand": "Lock",
                    "warnVar": "BatteryStatus",
                    "warnValues": ["warning", "critical"],
                    "noteVar": "BatteryLevel",
                    "noteTemplate": "Low battery {value}%",
                    "noteOnlyWhenWarn": True,
                    "onlineVar": "Online",
                },
                {
                    "id": "vac-page",
                    "name": "Vacuum",
                    "type": "page",
                    "itemId": 99,
                    "webPath": "/driver/vacuum/vacuum2.html",
                    "allowedCommands": [r"^UI_(START|STOP|PAUSE|DOCK|REFRESH)$"],
                    "variables": ["UI_STATE", "UI_ART"],
                    "noteVar": "UI_STATE",
                    "noteJsonKey": "state",
                    "noteMap": {"charging": "Docked"},
                },
                {
                    "id": "cameras",
                    "name": "Cameras",
                    "type": "page",
                    "cameras": ["Cam A", "Cam B"],
                },
                {
                    "id": "house-status",
                    "name": "Sensor",
                    "type": "status",
                    "itemId": 23,
                    "valueVar": "TEMP",
                    "template": "Pantry {value}F",
                    "warnValues": ["hot"],
                },
            ],
        },
        {
            "id": "studio",
            "name": "Studio",
            "dlsRoom": "studio",
            "tiles": [
                {
                    "id": "studio-lamp",
                    "name": "Lamp",
                    "type": "level",
                    "itemId": 10,
                    "levelKind": "warm_lamp",
                    "levelVars": ["LIGHT_LEVEL", "Level"],
                    "command": "RAMP_TO_LEVEL",
                    "levelParam": "LEVEL",
                    "extraParams": {"TIME": 500},
                },
                {
                    "id": "studio-switch",
                    "name": "Switch",
                    "type": "level",
                    "itemId": 11,
                    "levelKind": "neutral_lamp",
                    "dimmable": False,
                    "onVar": "LIGHT_STATE",
                    "onCommand": "ON",
                    "offCommand": "OFF",
                },
                {
                    "id": "studio-curtain",
                    "name": "Curtain",
                    "type": "level",
                    "itemId": 12,
                    "levelKind": "curtain",
                    "levelVars": ["Level"],
                    "command": "SET_LEVEL_TARGET",
                    "levelParam": "LEVEL_TARGET",
                },
                {
                    "id": "studio-offline",
                    "name": "Offline lamp",
                    "type": "level",
                    "itemId": 13,
                    "onlineVar": "Online",
                },
                {
                    "id": "studio-stat",
                    "name": "Thermostat",
                    "type": "stepper",
                    "itemId": 30,
                    "min": 55,
                    "max": 85,
                    "step": 1,
                    "unit": "°",
                    "valueVar": "HEAT_SETPOINT_F",
                    "coolValueVar": "COOL_SETPOINT_F",
                    "modeVar": "HVAC_MODE",
                    "coolModeValue": "Cool",
                    "noteVar": "TEMPERATURE_F",
                    "notePrefix": "Now ",
                    "noteUnit": "°",
                    "command": "SET_SETPOINT_HEAT",
                    "coolCommand": "SET_SETPOINT_COOL",
                    "valueParam": "FAHRENHEIT",
                },
                {
                    "id": "studio-scene",
                    "name": "Scenes",
                    "type": "scene",
                    "itemId": 40,
                    "command": "ApplyScene",
                    "roomParam": "ROOM",
                    "sceneParam": "SCENE",
                    "roomValue": "Studio",
                    "options": [{"id": "bright", "name": "Bright"}, {"id": "off", "name": "Off"}],
                },
            ],
        },
    ]
}


class HouseDirector(FakeDirector):
    vars: dict = {}
    fail_items: set = set()

    async def get_item_variables(self, item_id):
        self._check()
        if item_id in HouseDirector.fail_items:
            raise ValueError("item read error")
        return [dict(v) for v in HouseDirector.vars.get(item_id, [])]

    async def send_get_request(self, uri):
        self._check()
        item_id = int(uri.split("/items/")[1].split("/")[0])
        if item_id in HouseDirector.fail_items:
            raise ValueError("item read error")
        want = uri.split("varnames=")[1].split(",") if "varnames=" in uri else None
        rows = [dict(v) for v in HouseDirector.vars.get(item_id, [])]
        if want is not None:
            rows = [r for r in rows if r["varName"] in want]
        return json.dumps(rows)


async def make_house_client(write=True, house_cfg=None, helix_token=HELIX_TOKEN, dls2_url="", dls2_token=""):
    FakeAccount.calls = 0
    HouseDirector.fail_items = set()
    HouseDirector.vars = {
        10: [{"varName": "LIGHT_LEVEL", "value": 45}],
        11: [{"varName": "LIGHT_STATE", "value": 1}],
        12: [{"varName": "Level", "value": 70}],
        13: [{"varName": "LIGHT_LEVEL", "value": 50}, {"varName": "Online", "value": "0"}],
        20: [{"varName": "STATE", "value": "Closed"}],
        22: [
            {"varName": "LockStatus", "value": "locked"},
            {"varName": "BatteryStatus", "value": "warning"},
            {"varName": "BatteryLevel", "value": 24},
            {"varName": "Online", "value": "1"},
        ],
        23: [{"varName": "TEMP", "value": 40}],
        30: [
            {"varName": "HVAC_MODE", "value": "Heat"},
            {"varName": "HEAT_SETPOINT_F", "value": 68},
            {"varName": "COOL_SETPOINT_F", "value": 74},
            {"varName": "TEMPERATURE_F", "value": 69},
        ],
        99: [
            {"varName": "UI_STATE", "value": '{"state":"charging","seq":5}'},
            {"varName": "UI_ART", "value": '{"data":"abc"}'},
        ],
    }
    bridge = c4.Bridge(
        "u", "p", "host",
        account_factory=FakeAccount,
        director_factory=HouseDirector,
        websocket_factory=FakeWebsocket,
        session_factory=FakeSession,
    )
    cfg = {
        "username": "u",
        "password": "p",
        "host": "host",
        "token": TOKEN,
        "helix_token": helix_token,
        "write": write,
        "house_config": c4.parse_house_config(SAMPLE_HOUSE_CONFIG) if house_cfg is None else house_cfg,
        "dls2_url": dls2_url,
        "dls2_token": dls2_token,
    }
    client = TestClient(TestServer(c4.create_app(cfg, bridge=bridge, autostart=False)))
    await client.start_server()
    await bridge.login()
    return client, bridge


@pytest.mark.asyncio
async def test_helix_token_scoped_to_house_routes_only():
    client, _ = await make_house_client()
    try:
        # Allowed on /house*
        assert (await client.get("/house", headers=HELIX_AUTH)).status == 200
        # Refused with 403 on raw bridge routes
        for path in ("/items", "/items/10", "/items/10/variables", "/ws"):
            assert (await client.get(path, headers=HELIX_AUTH)).status == 403, path
        assert (await client.post("/items/10/command", json={"command": "ON"}, headers=HELIX_AUTH)).status == 403
        # Query token only allowed on /ws and /house/ws, not REST /house
        assert (await client.get("/house?token=" + HELIX_TOKEN)).status == 401
        ws = await client.ws_connect("/house/ws?token=" + HELIX_TOKEN)
        await ws.close()
        # Bridge token still reaches both raw routes and /house
        assert (await client.get("/items", headers=AUTH)).status == 200
        assert (await client.get("/house", headers=AUTH)).status == 200
        # Same token for both is rejected at startup
        with pytest.raises(RuntimeError, match="differ"):
            c4.create_app({"token": TOKEN, "helix_token": TOKEN})
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_house_routes_404_when_config_absent():
    client, _ = await make_client(write=True)
    try:
        assert (await client.get("/house", headers=AUTH)).status == 404
        assert (await client.get("/house/ws", headers=AUTH)).status == 404
        assert (await client.post("/house/tiles/x", json={"type": "level", "percent": 10}, headers=AUTH)).status == 404
        assert (await client.get("/house/pages/x", headers=AUTH)).status == 404
        assert (await client.post("/house/pages/x/command", json={"command": "UI_REFRESH"}, headers=AUTH)).status == 404
    finally:
        await client.close()


def test_house_config_validation_rejects_bad_configs():
    def bad(mod):
        cfg = json.loads(json.dumps(SAMPLE_HOUSE_CONFIG))
        mod(cfg)
        with pytest.raises(RuntimeError):
            c4.parse_house_config(cfg)

    bad(lambda c: c["rooms"].append({"id": "studio", "name": "Dup", "tiles": []}))
    bad(lambda c: c["rooms"][0]["tiles"][0].update({"id": "studio"}))
    bad(lambda c: c["rooms"][0]["tiles"][2].update({"webPath": "/api/v1/items"}))
    bad(lambda c: c["rooms"][0]["tiles"][2].update({"webPath": "/driver/a/../b/page.html"}))
    bad(lambda c: c["rooms"][0]["tiles"][2].update({"webPath": "/driver/a/page.html?x=1"}))
    bad(lambda c: c["rooms"][0]["tiles"][2].update({"allowedCommands": ["[unclosed"]}))
    bad(lambda c: c["rooms"][1]["tiles"][0].update({"itemId": True}))
    bad(lambda c: c["rooms"][1]["tiles"][4].update({"min": 90, "max": 60}))
    bad(lambda c: c["rooms"][1]["tiles"][0].update({"type": "unknown"}))
    bad(lambda c: c["rooms"][1]["tiles"][0].update({"onlineVar": 123}))
    bad(lambda c: c["rooms"][0].update({"wholeHouse": "false"}))
    bad(lambda c: c["rooms"][0]["tiles"][4].update({"warning": "false"}))
    bad(lambda c: c["rooms"][0]["tiles"][1].update({"noteOnlyWhenWarn": "yes"}))
    bad(lambda c: c["rooms"][0]["tiles"][0].update({"shutVr": "STATE"}))
    bad(lambda c: c["rooms"][1].update({"dlsRom": "studio"}))
    bad(lambda c: c["rooms"][1]["tiles"][4].pop("modeVar", None))
    bad(lambda c: (c["rooms"][1]["tiles"][4].pop("modeVar", None), c["rooms"][1]["tiles"][4].pop("coolCommand", None)))


@pytest.mark.asyncio
async def test_house_snapshot_renders_all_tile_types_and_isolates_item_errors():
    client, bridge = await make_house_client()
    try:
        HouseDirector.fail_items = {23}
        r = await client.get("/house", headers=HELIX_AUTH)
        assert r.status == 200
        body = await r.json()
        assert isinstance(body["updatedAtMs"], int)
        by_id = {t["id"]: t for rm in body["rooms"] for t in rm["tiles"]}
        assert by_id["studio-lamp"] == {
            "type": "level", "id": "studio-lamp", "name": "Lamp",
            "percent": 45, "kind": "warm_lamp", "dimmable": True, "answers": True, "note": None,
        }
        assert by_id["studio-switch"]["percent"] == 100 and by_id["studio-switch"]["dimmable"] is False
        assert by_id["studio-curtain"]["percent"] == 70 and by_id["studio-curtain"]["kind"] == "curtain"
        assert by_id["studio-offline"]["answers"] is False
        assert by_id["side-door"]["shut"] is True and by_id["side-door"]["warning"] is False
        assert by_id["front-lock"]["shut"] is True and by_id["front-lock"]["warning"] is True
        assert by_id["front-lock"]["note"] == "Low battery 24%"
        assert by_id["vac-page"]["note"] == "Docked" and by_id["vac-page"]["hasWebPage"] is True
        assert by_id["cameras"]["cameras"] == ["Cam A", "Cam B"] and by_id["cameras"]["hasWebPage"] is False
        assert by_id["studio-stat"]["number"] == 68 and by_id["studio-stat"]["note"] == "Now 69°"
        assert by_id["house-status"]["warning"] is True and "Unavailable" in by_id["house-status"]["name"]
        # Cool mode reads COOL_SETPOINT_F
        HouseDirector.vars[30][0]["value"] = "Cool"
        body2 = await (await client.get("/house", headers=HELIX_AUTH)).json()
        stat2 = next(t for rm in body2["rooms"] for t in rm["tiles"] if t["id"] == "studio-stat")
        assert stat2["number"] == 74
        # DirectorDown returns 503
        bridge.director.down = True
        assert (await client.get("/house", headers=HELIX_AUTH)).status == 503
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_house_missing_or_undefined_vars_render_unavailable():
    client, _ = await make_house_client()
    try:
        HouseDirector.vars[10] = [{"varName": "LIGHT_LEVEL", "value": "Undefined"}]
        HouseDirector.vars[11] = [{"varName": "LIGHT_STATE", "value": ""}]
        HouseDirector.vars[20] = [{"varName": "STATE", "value": "   "}]
        HouseDirector.vars[23] = [{"varName": "TEMP", "value": None}]
        HouseDirector.vars[30] = [
            {"varName": "HVAC_MODE", "value": "Heat"},
            {"varName": "HEAT_SETPOINT_F", "value": 68},
            {"varName": "TEMPERATURE_F", "value": ""},
        ]
        HouseDirector.vars[99] = [{"varName": "UI_STATE", "value": '{"other":"value"}'}]
        body = await (await client.get("/house", headers=HELIX_AUTH)).json()
        by_id = {t["id"]: t for rm in body["rooms"] for t in rm["tiles"]}
        assert by_id["studio-lamp"]["answers"] is False and by_id["studio-lamp"]["percent"] == 0
        assert by_id["studio-switch"]["answers"] is False
        assert by_id["side-door"]["shut"] is False and by_id["side-door"]["warning"] is True
        assert by_id["side-door"]["note"] == "Unavailable"
        assert by_id["studio-stat"]["note"] is None
        assert by_id["house-status"]["warning"] is True and "Unavailable" in by_id["house-status"]["name"]
        assert by_id["vac-page"]["note"] is None
        # Empty string on status.valueVar also renders Unavailable
        HouseDirector.vars[23] = [{"varName": "TEMP", "value": "  "}]
        body2 = await (await client.get("/house", headers=HELIX_AUTH)).json()
        status2 = next(t for rm in body2["rooms"] for t in rm["tiles"] if t["id"] == "house-status")
        assert status2["warning"] is True and "Unavailable" in status2["name"]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_house_dls2_holds_and_release():
    releases = []
    dls_app = _web.Application()

    async def get_holds(request):
        assert request.headers.get("Authorization") == "Bearer dls-tok"
        return _web.json_response({"holds": {"studio": {"type": "held", "by": "switch", "until": "23:00"}}})

    async def release(request):
        assert request.headers.get("Authorization") == "Bearer dls-tok"
        releases.append(request.match_info["room"])
        return _web.json_response({"ok": True})

    dls_app.router.add_get("/holds", get_holds)
    dls_app.router.add_post("/holds/{room}/release", release)
    dls_server = TestServer(dls_app)
    await dls_server.start_server()
    dls_url = f"http://{dls_server.host}:{dls_server.port}"
    client, _ = await make_house_client(dls2_url=dls_url, dls2_token="dls-tok")
    try:
        body = await (await client.get("/house", headers=HELIX_AUTH)).json()
        studio = next(r for r in body["rooms"] if r["id"] == "studio")
        assert studio["control"] == {"type": "held", "by": "switch", "until": "23:00"}
        # Also verify hold release pushes a fresh snapshot to connected /house/ws clients.
        ws = await client.ws_connect("/house/ws", headers=HELIX_AUTH)
        init_snap = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
        assert init_snap["type"] == "snapshot"
        res = await client.post("/house/tiles/studio", json={"type": "automatic"}, headers=HELIX_AUTH)
        assert res.status == 200 and releases == ["studio"]
        refreshed = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
        assert refreshed["type"] == "snapshot"
        await ws.close()
    finally:
        await client.close()
        await dls_server.close()

    # DLS2 502 path when hold service returns error
    bad_app = _web.Application()

    async def bad_release(req):
        return _web.Response(status=500)

    bad_app.router.add_post("/holds/{room}/release", bad_release)
    bad_server = TestServer(bad_app)
    await bad_server.start_server()
    bad_client, _ = await make_house_client(dls2_url=f"http://{bad_server.host}:{bad_server.port}")
    try:
        assert (await bad_client.post("/house/tiles/studio", json={"type": "automatic"}, headers=HELIX_AUTH)).status == 502
    finally:
        await bad_client.close()
        await bad_server.close()

    # Without DLS2_URL configured, automatic returns 501 and /house still works with control=None.
    client2, _ = await make_house_client(dls2_url="")
    try:
        body2 = await (await client2.get("/house", headers=HELIX_AUTH)).json()
        assert next(r for r in body2["rooms"] if r["id"] == "studio")["control"] is None
        assert (await client2.post("/house/tiles/studio", json={"type": "automatic"}, headers=HELIX_AUTH)).status == 501
    finally:
        await client2.close()


@pytest.mark.asyncio
async def test_house_tile_writes_and_audit_log(caplog):
    caplog.set_level(logging.INFO, logger="c4-bridge")
    client, bridge = await make_house_client(write=True)
    headers = {**HELIX_AUTH, "X-authentik-username": "tester"}
    try:
        assert (await client.post("/house/tiles/studio-lamp", json={"type": "level", "percent": 60}, headers=headers)).status == 200
        assert (await client.post("/house/tiles/studio-switch", json={"type": "level", "percent": 0}, headers=headers)).status == 200
        assert (await client.post("/house/tiles/studio-curtain", json={"type": "level", "percent": 25}, headers=headers)).status == 200
        assert (await client.post("/house/tiles/studio-stat", json={"type": "number", "number": 70}, headers=headers)).status == 200
        HouseDirector.vars[30][0]["value"] = "Cool"
        assert (await client.post("/house/tiles/studio-stat", json={"type": "number", "number": 73}, headers=headers)).status == 200
        assert (await client.post("/house/tiles/front-lock", json={"type": "shut", "shut": False}, headers=headers)).status == 200
        assert (await client.post("/house/tiles/front-lock", json={"type": "shut", "shut": True}, headers=headers)).status == 200
        assert (await client.post("/house/tiles/studio-scene", json={"type": "choice", "optionId": "bright"}, headers=headers)).status == 200
        assert bridge.director.posts == [
            ("/api/v1/items/10/commands", "RAMP_TO_LEVEL", {"TIME": 500, "LEVEL": 60}),
            ("/api/v1/items/11/commands", "OFF", {}),
            ("/api/v1/items/12/commands", "SET_LEVEL_TARGET", {"LEVEL_TARGET": 25}),
            ("/api/v1/items/30/commands", "SET_SETPOINT_HEAT", {"FAHRENHEIT": 70}),
            ("/api/v1/items/30/commands", "SET_SETPOINT_COOL", {"FAHRENHEIT": 73}),
            ("/api/v1/items/21/commands", "Unlock", {}),
            ("/api/v1/items/21/commands", "Lock", {}),
            ("/api/v1/items/40/commands", "ApplyScene", {"ROOM": "Studio", "SCENE": "bright"}),
        ]
        # Validation rejections
        assert (await client.post("/house/tiles/studio-lamp", json={"type": "level", "percent": 101}, headers=headers)).status == 400
        assert (await client.post("/house/tiles/studio-lamp", json={"type": "level", "percent": True}, headers=headers)).status == 400
        assert (await client.post("/house/tiles/studio-stat", json={"type": "number", "number": 99}, headers=headers)).status == 400
        assert (await client.post("/house/tiles/studio-scene", json={"type": "choice", "optionId": "nope"}, headers=headers)).status == 400
        assert (await client.post("/house/tiles/missing", json={"type": "level", "percent": 10}, headers=headers)).status == 404
        assert (await client.post("/house/tiles/studio-lamp", json={"type": "shut", "shut": True}, headers=headers)).status == 400
        log_text = "\n".join(r.getMessage() for r in caplog.records if r.name == "c4-bridge")
        assert "role=helix" in log_text and "user=tester" in log_text
        assert HELIX_TOKEN not in log_text and TOKEN not in log_text
    finally:
        await client.close()

    # Writes disabled
    ro_client, ro_bridge = await make_house_client(write=False)
    try:
        assert (await ro_client.post("/house/tiles/studio-lamp", json={"type": "level", "percent": 10}, headers=HELIX_AUTH)).status == 403
        assert ro_bridge.director.posts == []
    finally:
        await ro_client.close()


@pytest.mark.asyncio
async def test_house_failed_write_emits_audit_log(caplog):
    caplog.set_level(logging.INFO, logger="c4-bridge")
    client, bridge = await make_house_client(write=True)
    try:
        async def boom(item_id, command, params, mark_down=True):
            raise c4.DirectorDown("timeout")

        bridge.send_command = boom
        r = await client.post("/house/tiles/front-lock", json={"type": "shut", "shut": False}, headers=HELIX_AUTH)
        assert r.status == 503
        r2 = await client.post("/house/pages/vac-page/command", json={"command": "UI_REFRESH"}, headers=HELIX_AUTH)
        assert r2.status == 503
        logs = "\n".join(rec.getMessage() for rec in caplog.records if rec.name == "c4-bridge")
        assert "write ok=False item=21" in logs and "send failed: DirectorDown" in logs
        assert "write ok=False item=99" in logs and "UI_REFRESH" in logs
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_house_page_fetch_and_command_relay():
    client, bridge = await make_house_client(write=True)
    seen_paths = []

    async def fake_fetch(web_path):
        seen_paths.append(web_path)
        return "<html><head></head><body>ok</body></html>"

    bridge.fetch_driver_page = fake_fetch
    try:
        r = await client.get("/house/pages/vac-page", headers=HELIX_AUTH)
        assert r.status == 200
        body = await r.json()
        assert seen_paths == ["/driver/vacuum/vacuum2.html"]
        assert body["id"] == "vac-page" and "<body>ok</body>" in body["html"]
        assert body["variables"] == {
            "UI_STATE": '{"state":"charging","seq":5}',
            "UI_ART": '{"data":"abc"}',
        }
        assert (await client.get("/house/pages/cameras", headers=HELIX_AUTH)).status == 404
        assert (await client.post("/house/pages/vac-page/command", json={"command": "UI_REFRESH"}, headers=HELIX_AUTH)).status == 200
        assert bridge.director.posts == [("/api/v1/items/99/commands", "UI_REFRESH", {})]
        assert (await client.post("/house/pages/vac-page/command", json={"command": "UI_DELETE_ALL"}, headers=HELIX_AUTH)).status == 403
        assert (await client.post("/house/pages/vac-page/command", json={"command": "UI_START;DROP"}, headers=HELIX_AUTH)).status == 400
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_house_ws_snapshot_page_var_and_unreachable():
    client, bridge = await make_house_client()
    try:
        ws = await client.ws_connect("/house/ws", headers=HELIX_AUTH)
        first = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
        assert first["type"] == "snapshot" and len(first["rooms"]) == 2
        cb99 = FakeWebsocket.last.callbacks[99]
        HouseDirector.vars[99] = [
            {"varName": "UI_STATE", "value": '{"state":"charging","seq":5}'},
            {"varName": "UI_ART", "value": '{"data":"xyz"}'},
        ]
        await cb99(99, {"iddevice": 99, "data": [{"varName": "UI_ART", "value": '{"data":"xyz"}'}]})
        pv = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
        assert pv == {"type": "page_var", "pageId": "vac-page", "var": "UI_ART", "value": '{"data":"xyz"}'}
        # Tracked item triggers debounced snapshot
        HouseDirector.vars[10][0]["value"] = 80
        cb10 = FakeWebsocket.last.callbacks[10]
        await cb10(10, {"iddevice": 10, "data": {"LIGHT_LEVEL": 80}})
        snap = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
        assert snap["type"] == "snapshot"
        lamp = next(t for rm in snap["rooms"] for t in rm["tiles"] if t["id"] == "studio-lamp")
        assert lamp["percent"] == 80
        # DirectorDown pushes unreachable
        bridge.director.down = True
        await cb10(10, {"iddevice": 10, "data": {"LIGHT_LEVEL": 90}})
        down = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
        assert down == {"type": "unreachable"}
        await ws.close()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_house_ws_event_during_inflight_snapshot_pushes_followup_and_closes_cleanly():
    client, bridge = await make_house_client()
    try:
        ws = await client.ws_connect("/house/ws", headers=HELIX_AUTH)
        first = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
        assert first["type"] == "snapshot"

        entered = asyncio.Event()
        release = asyncio.Event()
        reads = {"n": 0}
        orig_get_vars = bridge.get_variables

        async def slow_get_vars(item_id, names, mark_down=True):
            if item_id == 10 and not names:
                reads["n"] += 1
                if reads["n"] == 1:
                    entered.set()
                    await release.wait()
                    return [{"name": "LIGHT_LEVEL", "value": 60}]
            return await orig_get_vars(item_id, names, mark_down=mark_down)

        bridge.get_variables = slow_get_vars
        cb10 = FakeWebsocket.last.callbacks[10]
        HouseDirector.vars[10][0]["value"] = 60
        await cb10(10, {"iddevice": 10, "data": {"LIGHT_LEVEL": 60}})
        await asyncio.wait_for(entered.wait(), 2)

        # Second change arrives while the first snapshot read is still in flight.
        HouseDirector.vars[10][0]["value"] = 95
        await cb10(10, {"iddevice": 10, "data": {"LIGHT_LEVEL": 95}})
        release.set()

        snap1 = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
        snap2 = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
        lamp1 = next(t for rm in snap1["rooms"] for t in rm["tiles"] if t["id"] == "studio-lamp")
        lamp2 = next(t for rm in snap2["rooms"] for t in rm["tiles"] if t["id"] == "studio-lamp")
        assert lamp1["percent"] == 60
        assert lamp2["percent"] == 95

        await ws.close()
        await asyncio.sleep(0.05)
        assert bridge._subscribers == set()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_house_ws_poll_sends_untruncated_ui_state_and_ui_art():
    client, bridge = await make_house_client()
    bridge._poll_s = 30.0
    bridge._poll_value_max = 1000
    long_state = json.dumps({"t": "rbrock", "seq": 10, "pad": "a" * 1500})
    art_value = '{"t":"art","data":"' + ("b" * 1200) + '"}'

    async def info_with_c4z():
        return [
            {"id": 99, "name": "Vacuum", "typeName": "device", "filename": "roborock.c4z"},
            {"id": 10, "name": "Lamp", "typeName": "light", "filename": "light.c4i"},
        ]

    try:
        bridge.director.get_all_item_info = info_with_c4z
        bridge._items_cache = None
        ws = await client.ws_connect("/house/ws", headers=HELIX_AUTH)
        raw_q = bridge.subscribe()
        assert json.loads((await asyncio.wait_for(ws.receive(), 2)).data)["type"] == "snapshot"
        await bridge.poll_once()  # baseline
        assert drain(raw_q) == []

        HouseDirector.vars[99] = [
            {"varName": "UI_STATE", "value": long_state},
            {"varName": "UI_ART", "value": art_value},
        ]
        await bridge.poll_once()
        got = {}
        for _ in range(2):
            msg = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
            assert msg["type"] == "page_var" and msg["pageId"] == "vac-page"
            got[msg["var"]] = msg["value"]
        assert got["UI_STATE"] == long_state and len(got["UI_STATE"]) > 1500
        assert got["UI_ART"] == art_value
        # Raw /ws stream keeps its existing cut + skip behavior.
        raw_events = drain(raw_q)
        assert len(raw_events) == 1 and raw_events[0]["var"] == "UI_STATE"
        assert raw_events[0]["value"].endswith("...") and len(raw_events[0]["value"]) == 1003
        await ws.close()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_house_ws_detects_director_outage_and_resyncs_on_recovery():
    client, bridge = await make_house_client()
    client.app[c4.CFG]["house_ws_check_s"] = 0.05
    try:
        ws = await client.ws_connect("/house/ws", headers=HELIX_AUTH)
        first = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
        assert first["type"] == "snapshot"

        # No item event is emitted; the independent monitor detects director_ok=False.
        bridge.director_ok = False
        down = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
        assert down == {"type": "unreachable"}

        HouseDirector.vars[10][0]["value"] = 88
        bridge.director_ok = True
        rec = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
        assert rec["type"] == "snapshot"
        lamp = next(t for rm in rec["rooms"] for t in rm["tiles"] if t["id"] == "studio-lamp")
        assert lamp["percent"] == 88
        await ws.close()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_fetch_driver_page_redirect_size_and_bad_path():
    import ssl
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        crt, key = os.path.join(d, "c.crt"), os.path.join(d, "c.key")
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
             "-nodes", "-days", "1", "-subj", "/CN=127.0.0.1", "-keyout", key, "-out", crt],
            check=True, capture_output=True,
        )
        fp = subprocess.run(
            ["openssl", "x509", "-in", crt, "-noout", "-fingerprint", "-sha256"],
            check=True, capture_output=True, text=True,
        ).stdout.strip().split("=", 1)[1]

        srv_app = _web.Application()

        async def ok_page(r):
            return _web.Response(text="<html>ok</html>")

        async def redir_page(r):
            return _web.Response(status=302, headers={"Location": "http://127.0.0.1/x"})

        async def big_page(r):
            return _web.Response(text="x" * (c4.DRIVER_PAGE_MAX_BYTES + 10))

        srv_app.router.add_get("/driver/ok/page.html", ok_page)
        srv_app.router.add_get("/driver/redir/page.html", redir_page)
        srv_app.router.add_get("/driver/big/page.html", big_page)
        ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ctx.load_cert_chain(crt, key)
        srv = TestServer(srv_app, host="127.0.0.1")
        await srv.start_server(ssl=ctx)

        bridge = c4.Bridge(
            "u", "p", f"127.0.0.1:{srv.port}",
            account_factory=FakeAccount,
            director_factory=FakeDirector,
            websocket_factory=FakeWebsocket,
            director_cert_sha256=fp,
        )
        try:
            assert await bridge.fetch_driver_page("/driver/ok/page.html") == "<html>ok</html>"
            with pytest.raises(c4.DriverPageError) as exc:
                await bridge.fetch_driver_page("/driver/redir/page.html")
            assert exc.value.status == 302
            with pytest.raises(ValueError, match="size limit"):
                await bridge.fetch_driver_page("/driver/big/page.html")
            with pytest.raises(ValueError, match="webPath"):
                await bridge.fetch_driver_page("/driver/a/../b.html")
        finally:
            await bridge.stop()
            await srv.close()


@pytest.mark.asyncio
async def test_house_ws_periodic_resync_without_dls2():
    client, _ = await make_house_client(dls2_url="")
    client.app[c4.CFG]["house_ws_check_s"] = 0.05
    client.app[c4.CFG]["house_ws_holds_refresh_s"] = 0.1
    try:
        ws = await client.ws_connect("/house/ws", headers=HELIX_AUTH)
        first = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
        assert first["type"] == "snapshot"
        # Change state with no Director event and no DLS2 configured: timer resync must deliver it.
        HouseDirector.vars[10][0]["value"] = 63
        refreshed = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
        assert refreshed["type"] == "snapshot"
        lamp = next(t for rm in refreshed["rooms"] for t in rm["tiles"] if t["id"] == "studio-lamp")
        assert lamp["percent"] == 63
        await ws.close()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_house_unreadable_mode_warn_and_online_fail_safe():
    client, bridge = await make_house_client(write=True)
    try:
        HouseDirector.vars[30] = [
            {"varName": "HVAC_MODE", "value": "Undefined"},
            {"varName": "HEAT_SETPOINT_F", "value": 68},
            {"varName": "COOL_SETPOINT_F", "value": 74},
            {"varName": "TEMPERATURE_F", "value": 69},
        ]
        # Missing warnVar (front-lock uses stateItemId=22) and missing onlineVar (studio-offline) must fail safe.
        HouseDirector.vars[22] = [
            {"varName": "LockStatus", "value": "locked"},
            {"varName": "Online", "value": "1"},
        ]
        HouseDirector.vars[13] = [{"varName": "LIGHT_LEVEL", "value": 50}]

        body = await (await client.get("/house", headers=HELIX_AUTH)).json()
        by_id = {t["id"]: t for rm in body["rooms"] for t in rm["tiles"]}
        assert by_id["studio-stat"]["note"] == "Unavailable"
        assert by_id["front-lock"]["shut"] is True
        assert by_id["front-lock"]["warning"] is True
        assert by_id["studio-offline"]["answers"] is False

        # Stepper write must refuse when modeVar is unreadable (never default to heat command).
        res = await client.post("/house/tiles/studio-stat", json={"type": "number", "number": 70}, headers=HELIX_AUTH)
        assert res.status == 503
        assert bridge.director.posts == []
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_house_audit_log_escapes_newlines_and_logs_unknown_page(caplog):
    caplog.set_level(logging.INFO, logger="c4-bridge")
    client, _ = await make_house_client(write=True)
    try:
        r1 = await client.post("/house/tiles/x%0Awrite%20ok=True", json={"type": "level", "percent": 1}, headers=HELIX_AUTH)
        assert r1.status == 404
        r2 = await client.post("/house/tiles/studio-lamp", json={"type": "bad\nline"}, headers=HELIX_AUTH)
        assert r2.status == 400
        r3 = await client.post("/house/pages/missing-page/command", json={"command": "UI_REFRESH"}, headers=HELIX_AUTH)
        assert r3.status == 404
        recs = [rec.getMessage() for rec in caplog.records if rec.name == "c4-bridge" and "write ok=" in rec.getMessage()]
        assert len(recs) == 3
        assert all("\n" not in m and "\r" not in m for m in recs)
        assert any("missing-page" in m for m in recs)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_house_ws_recovers_from_director_down_via_periodic_timer():
    client, bridge = await make_house_client(dls2_url="")
    client.app[c4.CFG]["house_ws_check_s"] = 0.05
    client.app[c4.CFG]["house_ws_holds_refresh_s"] = 0.1
    try:
        bridge.director.down = True
        ws = await client.ws_connect("/house/ws", headers=HELIX_AUTH)
        down = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
        assert down == {"type": "unreachable"}

        # Simulate C4_POLL_S=0 where director_ok stays stale (False) even after Director comes back.
        bridge.director_ok = False
        bridge.director.down = False
        HouseDirector.vars[10][0]["value"] = 41
        rec = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
        assert rec["type"] == "snapshot"
        lamp = next(t for rm in rec["rooms"] for t in rm["tiles"] if t["id"] == "studio-lamp")
        assert lamp["percent"] == 41
        await ws.close()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_house_page_get_updates_page_var_baseline():
    client, bridge = await make_house_client()

    async def fake_fetch(web_path):
        return "<html><head></head><body>ok</body></html>"

    bridge.fetch_driver_page = fake_fetch
    try:
        HouseDirector.vars[99] = [{"varName": "UI_STATE", "value": '{"state":"docked"}'}]
        ws = await client.ws_connect("/house/ws", headers=HELIX_AUTH)
        assert json.loads((await asyncio.wait_for(ws.receive(), 2)).data)["type"] == "snapshot"

        # Seed baseline at A, then change to B and load page before next poll.
        bridge._note_house_var(99, "UI_STATE", '{"state":"docked"}', emit_on_first=False)
        HouseDirector.vars[99] = [{"varName": "UI_STATE", "value": '{"state":"cleaning"}'}]
        res = await client.get("/house/pages/vac-page", headers=HELIX_AUTH)
        assert res.status == 200
        # Client received B via page load (and bridge baseline updated to B).
        assert bridge._house_var_values[(99, "UI_STATE")] == '{"state":"cleaning"}'
        # When variable returns to A, /house/ws must emit A.
        msg_b = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
        assert msg_b["type"] == "page_var" and '"cleaning"' in msg_b["value"]
        bridge._note_house_var(99, "UI_STATE", '{"state":"docked"}', emit_on_first=True)
        msg_a = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
        assert msg_a["type"] == "page_var" and '"docked"' in msg_a["value"]
        await ws.close()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_house_page_get_does_not_overwrite_newer_ws_event():
    client, bridge = await make_house_client()
    orig_get_vars = bridge.get_variables
    gate = asyncio.Event()
    started = asyncio.Event()

    async def slow_get_vars(item_id, names, mark_down=True):
        started.set()
        await gate.wait()
        return [{"name": "UI_STATE", "value": '{"state":"old"}'}]

    async def fake_fetch(web_path):
        return "<html><head></head><body>ok</body></html>"

    bridge.fetch_driver_page = fake_fetch
    bridge.get_variables = slow_get_vars
    try:
        task = asyncio.create_task(client.get("/house/pages/vac-page", headers=HELIX_AUTH))
        await asyncio.wait_for(started.wait(), 2)
        # Newer event arrives while house_page_get's get_variables call is in flight.
        bridge._note_house_var(99, "UI_STATE", '{"state":"new"}', emit_on_first=True)
        gate.set()
        res = await task
        assert res.status == 200
        assert bridge._house_var_values[(99, "UI_STATE")] == '{"state":"new"}'
    finally:
        bridge.get_variables = orig_get_vars
        await client.close()


@pytest.mark.asyncio
async def test_house_inf_nan_values_render_unavailable():
    client, _ = await make_house_client()
    try:
        for bad in ("inf", "-inf", "nan", 1e999):
            HouseDirector.vars[10] = [{"varName": "LIGHT_LEVEL", "value": bad}]
            r = await client.get("/house", headers=HELIX_AUTH)
            assert r.status == 200
            body = await r.json()
            lamp = next(t for rm in body["rooms"] for t in rm["tiles"] if t["id"] == "studio-lamp")
            assert lamp["answers"] is False and lamp["percent"] == 0
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_house_dls2_release_does_not_follow_redirects():
    dls_app = _web.Application()

    async def redir(req):
        return _web.Response(status=302, headers={"Location": "/login"})

    async def login(req):
        return _web.Response(status=200, text="<html>login</html>")

    dls_app.router.add_post("/holds/{room}/release", redir)
    dls_app.router.add_get("/login", login)
    dls_server = TestServer(dls_app)
    await dls_server.start_server()
    client, _ = await make_house_client(dls2_url=f"http://{dls_server.host}:{dls_server.port}")
    try:
        res = await client.post("/house/tiles/studio", json={"type": "automatic"}, headers=HELIX_AUTH)
        assert res.status == 502
    finally:
        await client.close()
        await dls_server.close()


@pytest.mark.asyncio
async def test_house_ws_resync_refreshes_page_vars_and_handles_ws_reconnect_and_note_var():
    client, bridge = await make_house_client(dls2_url="")
    client.app[c4.CFG]["house_ws_check_s"] = 0.05
    client.app[c4.CFG]["house_ws_holds_refresh_s"] = 0.1
    ws_flag = [True]
    bridge.websocket_up = lambda: ws_flag[0]
    try:
        HouseDirector.vars[99] = [{"varName": "UI_STATE", "value": '{"state":"docked"}'}]
        ws = await client.ws_connect("/house/ws", headers=HELIX_AUTH)
        init = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
        assert init["type"] == "snapshot"

        # Timer resync must pick up UI_STATE changes even with C4_POLL_S=0.
        HouseDirector.vars[99] = [{"varName": "UI_STATE", "value": '{"state":"cleaning"}'}]
        seen = set()
        for _ in range(4):
            msg = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
            if msg["type"] == "page_var" and msg["var"] == "UI_STATE" and '"cleaning"' in msg["value"]:
                seen.add("page_var")
            if msg["type"] == "snapshot":
                vac = next(t for rm in msg["rooms"] for t in rm["tiles"] if t["id"] == "vac-page")
                if vac["note"] == "cleaning":
                    seen.add("snapshot")
            if seen == {"page_var", "snapshot"}:
                break
        assert seen == {"page_var", "snapshot"}

        # Websocket reconnect (False -> True) triggers a snapshot resync (isolated from timer).
        await ws.close()
        client.app[c4.CFG]["house_ws_holds_refresh_s"] = 60.0
        ws2 = await client.ws_connect("/house/ws", headers=HELIX_AUTH)
        assert json.loads((await asyncio.wait_for(ws2.receive(), 2)).data)["type"] == "snapshot"
        ws_flag[0] = False
        await asyncio.sleep(0.08)
        HouseDirector.vars[10][0]["value"] = 27
        ws_flag[0] = True
        got_27 = False
        for _ in range(4):
            msg = json.loads((await asyncio.wait_for(ws2.receive(), 2)).data)
            if msg["type"] == "snapshot":
                lamp = next(t for rm in msg["rooms"] for t in rm["tiles"] if t["id"] == "studio-lamp")
                if lamp["percent"] == 27:
                    got_27 = True
                    break
        assert got_27
        # noteVar page_var triggers a snapshot resync (isolated from timer).
        HouseDirector.vars[99] = [{"varName": "UI_STATE", "value": '{"state":"paused"}'}]
        bridge._note_house_var(99, "UI_STATE", '{"state":"paused"}', emit_on_first=True)
        got_paused = False
        for _ in range(4):
            msg = json.loads((await asyncio.wait_for(ws2.receive(), 2)).data)
            if msg["type"] == "snapshot":
                vac = next(t for rm in msg["rooms"] for t in rm["tiles"] if t["id"] == "vac-page")
                if vac["note"] == "paused":
                    got_paused = True
                    break
        assert got_paused
        await ws2.close()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_house_single_item_timeout_does_not_blank_whole_house():
    client, bridge = await make_house_client()
    client.app[c4.CFG]["house_ws_check_s"] = 0.05
    client.app[c4.CFG]["house_ws_holds_refresh_s"] = 0.1
    orig_dir_get = bridge.director.get_item_variables

    async def timeout_item_99(item_id):
        if item_id == 99:
            raise asyncio.TimeoutError()
        return await orig_dir_get(item_id)

    bridge.director.get_item_variables = timeout_item_99
    try:
        ws = await client.ws_connect("/house/ws", headers=HELIX_AUTH)
        seen_types = []
        for _ in range(4):
            msg = json.loads((await asyncio.wait_for(ws.receive(), 2)).data)
            seen_types.append(msg["type"])
        assert "unreachable" not in seen_types
        assert seen_types[0] == "snapshot"
        assert (await client.get("/healthz")).status == 200
        body = await (await client.get("/house", headers=HELIX_AUTH)).json()
        by_id = {t["id"]: t for rm in body["rooms"] for t in rm["tiles"]}
        assert by_id["vac-page"]["note"] is None
        assert by_id["studio-lamp"]["answers"] is True and by_id["studio-lamp"]["percent"] == 45
        await ws.close()
    finally:
        bridge.director.get_item_variables = orig_dir_get
        await client.close()


@pytest.mark.asyncio
async def test_bridge_call_retry_wraps_timeout_and_respects_mark_down():
    from pyControl4.error_handling import Unauthorized

    bridge = c4.Bridge("user", "pass", "127.0.0.1")
    bridge.director = HouseDirector("127.0.0.1", "tok")
    bridge.director_ok = True
    refreshed = []

    async def fake_refresh(_seen_gen):
        refreshed.append(True)
        return None

    bridge._refresh_token = fake_refresh
    calls = [0]

    async def auth_then_timeout(_director):
        calls[0] += 1
        if calls[0] == 1:
            raise Unauthorized("expired")
        raise asyncio.TimeoutError()

    with pytest.raises(c4.DirectorDown, match="TimeoutError"):
        await bridge._call(auth_then_timeout, mark_down=False)
    assert bridge.director_ok is True
    assert len(refreshed) == 1

    calls[0] = 0
    with pytest.raises(c4.DirectorDown, match="TimeoutError"):
        await bridge._call(auth_then_timeout, mark_down=True)
    assert bridge.director_ok is False


@pytest.mark.asyncio
async def test_house_single_item_tile_page_and_cmd_timeouts_keep_healthz_ok():
    client, bridge = await make_house_client(write=True)
    orig_get_req = bridge.director.send_get_request
    orig_post_req = bridge.director.send_post_request

    async def timeout_get(uri):
        if "/30/" in uri or "/99/" in uri:
            raise asyncio.TimeoutError()
        return await orig_get_req(uri)

    async def timeout_post(uri, cmd, params):
        raise asyncio.TimeoutError()

    orig_fetch = bridge.fetch_driver_page

    async def fake_page(_path):
        return "<html><body>ok</body></html>"

    bridge.director.send_get_request = timeout_get
    bridge.director.send_post_request = timeout_post
    bridge.fetch_driver_page = fake_page
    try:
        r_stat = await client.post("/house/tiles/studio-stat", json={"type": "number", "number": 70}, headers=HELIX_AUTH)
        assert r_stat.status == 503
        assert bridge.director_ok is True
        assert (await client.get("/healthz")).status == 200

        r_page = await client.get("/house/pages/vac-page", headers=HELIX_AUTH)
        assert r_page.status == 503
        assert bridge.director_ok is True
        assert (await client.get("/healthz")).status == 200

        r_cmd = await client.post("/house/tiles/studio-lamp", json={"type": "level", "percent": 50}, headers=HELIX_AUTH)
        assert r_cmd.status == 503
        assert bridge.director_ok is True
        assert (await client.get("/healthz")).status == 200
    finally:
        bridge.director.send_get_request = orig_get_req
        bridge.director.send_post_request = orig_post_req
        bridge.fetch_driver_page = orig_fetch
        await client.close()


@pytest.mark.asyncio
async def test_house_unchanged_read_does_not_suppress_newer_page_var():
    client, bridge = await make_house_client()
    try:
        HouseDirector.vars[99] = [{"varName": "UI_STATE", "value": '{"state":"docked"}'}]
        await client.get("/house", headers=HELIX_AUTH)
        clock0 = bridge._house_ws_clock
        # Unchanged read must not advance _house_ws_clock or _house_ws_seen_at.
        bridge._note_house_var(99, "UI_STATE", '{"state":"docked"}', emit_on_first=False)
        assert bridge._house_ws_clock == clock0
        assert bridge._house_ws_seen_at.get((99, "UI_STATE"), 0) <= clock0
        # A slightly slower read arriving with a newer value still passes the clock0 check.
        bridge._note_house_var(99, "UI_STATE", '{"state":"cleaning"}', emit_on_first=False)
        assert bridge._house_var_values[(99, "UI_STATE")] == '{"state":"cleaning"}'
        assert bridge._house_ws_clock == clock0 + 1
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_house_page_errors_and_write_disabled_and_config_guards(monkeypatch, tmp_path):
    client, bridge = await make_house_client(write=False)
    orig_fetch = bridge.fetch_driver_page

    async def fail_404(_path):
        raise c4.DriverPageError(404, "missing")

    async def fail_size(_path):
        raise c4.DriverPageError(502, "page exceeds 512KB limit")

    try:
        bridge.fetch_driver_page = fail_404
        assert (await client.get("/house/pages/vac-page", headers=HELIX_AUTH)).status == 404
        bridge.fetch_driver_page = fail_size
        assert (await client.get("/house/pages/vac-page", headers=HELIX_AUTH)).status == 502

        assert (
            await client.post("/house/pages/vac-page/command", json={"command": "UI_REFRESH"}, headers=HELIX_AUTH)
        ).status == 403
        assert (
            await client.post("/house/tiles/studio", json={"type": "automatic"}, headers=HELIX_AUTH)
        ).status == 403
    finally:
        bridge.fetch_driver_page = orig_fetch
        await client.close()

    # Reject dot-segment room/tile IDs and load_house_config file/JSON errors.
    for bad_id in (".", "..", "a..b"):
        with pytest.raises(RuntimeError, match="invalid room id"):
            c4.parse_house_config({"rooms": [{"id": bad_id, "name": "Bad", "tiles": []}]})
    with pytest.raises(RuntimeError, match="failed to load"):
        c4.load_house_config(str(tmp_path / "missing.json"))
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json", encoding="utf-8")
    with pytest.raises(RuntimeError, match="failed to load"):
        c4.load_house_config(str(bad_json))

    # cfg_from_env reads 0.2.0 env vars.
    monkeypatch.setenv("C4_BRIDGE_HELIX_TOKEN", "helix-secret")
    monkeypatch.setenv("C4_BRIDGE_TOKEN", "admin-secret")
    monkeypatch.setenv("C4_HOUSE_CONFIG", str(bad_json))
    monkeypatch.setenv("DLS2_URL", "http://dls2.local:8080")
    monkeypatch.setenv("DLS2_TOKEN", "dls-tok")
    env_cfg = c4.cfg_from_env()
    assert env_cfg["helix_token"] == "helix-secret"
    assert env_cfg["house_config_path"] == str(bad_json)
    assert env_cfg["dls2_url"] == "http://dls2.local:8080"
    assert env_cfg["dls2_token"] == "dls-tok"


@pytest.mark.asyncio
async def test_house_dls2_get_holds_refuses_redirects_and_allowlists_fail_closed():
    dls_app = _web.Application()

    async def redir(req):
        return _web.Response(status=302, headers={"Location": "/login"})

    async def login(req):
        return _web.Response(status=200, text='{"studio":{"type":"held","by":"leak"}}')

    dls_app.router.add_get("/holds", redir)
    dls_app.router.add_get("/login", login)
    dls_server = TestServer(dls_app)
    await dls_server.start_server()
    try:
        holds = await c4._fetch_dls2_holds({"dls2_url": f"http://{dls_server.host}:{dls_server.port}"})
        assert holds == {}
    finally:
        await dls_server.close()

    # Unknown onlineVar / onVar strings must fail closed, and dimmable=False with onVar must not fall back to level.
    assert c4._as_bool_online({"Online": "disconnected"}, "Online") is False
    assert c4._as_bool_online({"Online": "connected"}, "Online") is True
    tile_sw = {
        "id": "sw", "name": "Switch", "type": "level", "itemId": 1, "levelKind": "warm_lamp",
        "dimmable": False, "levelVars": ["LIGHT_LEVEL"], "onVar": "POWER", "onlineVar": None,
    }
    rendered = c4._render_tile(tile_sw, {1: {"POWER": "Undefined", "LIGHT_LEVEL": 80}})
    assert rendered["answers"] is False
    # door noteVar filters empty strings; page noteJsonKey accepts dicts and ignores empty values.
    tile_door = {
        "id": "d", "name": "Door", "type": "door", "stateItemId": 2, "doorKind": "lock",
        "shutVar": "LockStatus", "shutValues": frozenset({"locked"}), "warnVar": None,
        "warnValues": frozenset(), "noteVar": "Bat", "noteTemplate": "Low {value}%",
        "noteOnlyWhenWarn": False, "onlineVar": None,
    }
    assert c4._render_tile(tile_door, {2: {"LockStatus": "locked", "Bat": "   "}})["note"] is None
    tile_page = {
        "id": "p", "name": "Page", "type": "page", "itemId": 3, "noteVar": "UI_STATE",
        "noteJsonKey": "state", "noteMap": {}, "cameras": [], "webPath": None,
    }
    assert c4._render_tile(tile_page, {3: {"UI_STATE": {"state": "docked"}}})["note"] == "docked"
    assert c4._render_tile(tile_page, {3: {"UI_STATE": 123}})["note"] is None
    assert c4._render_tile(tile_page, {3: {"UI_STATE": {"state": "  "}}})["note"] is None


@pytest.mark.asyncio
async def test_items_routes_mark_director_down_on_outage_even_without_poller():
    client, bridge = await make_house_client(write=True)
    client.app[c4.CFG]["poll_s"] = 0
    bridge._poll_s = 0
    orig_get_item = bridge.director.get_item_variables
    orig_get_req = bridge.director.send_get_request
    orig_post_req = bridge.director.send_post_request

    async def timeout_all(*_args, **_kwargs):
        raise asyncio.TimeoutError()

    bridge.director.get_item_variables = timeout_all
    bridge.director.send_get_request = timeout_all
    bridge.director.send_post_request = timeout_all
    try:
        admin_auth = AUTH
        assert (await client.get("/healthz")).status == 200

        r_var = await client.get("/items/10/variables", headers=admin_auth)
        assert r_var.status == 503
        assert bridge.director_ok is False
        assert (await client.get("/healthz")).status == 503

        bridge.director_ok = True
        r_cmd = await client.post("/items/10/command", json={"command": "ON"}, headers=admin_auth)
        assert r_cmd.status == 503
        assert bridge.director_ok is False
        assert (await client.get("/healthz")).status == 503
    finally:
        bridge.director.get_item_variables = orig_get_item
        bridge.director.send_get_request = orig_get_req
        bridge.director.send_post_request = orig_post_req
        await client.close()


@pytest.mark.asyncio
async def test_poll_once_single_item_vs_all_items_timeout():
    client, bridge = await make_house_client()
    orig_info = bridge.director.get_all_item_info
    orig_get = bridge.director.get_item_variables

    async def two_drivers():
        return [
            {"id": 10, "name": "D1", "type": 6, "filename": "d1.c4z"},
            {"id": 11, "name": "D2", "type": 6, "filename": "d2.c4z"},
        ]

    async def fail_one(item_id):
        if item_id == 10:
            raise asyncio.TimeoutError()
        return await orig_get(item_id)

    async def fail_all(_item_id):
        raise asyncio.TimeoutError()

    bridge.director.get_all_item_info = two_drivers
    bridge._items_cache = None
    try:
        bridge.director_ok = True
        bridge.director.get_item_variables = fail_one
        await bridge.poll_once()
        assert bridge.director_ok is True

        bridge.director.get_item_variables = fail_all
        with pytest.raises(c4.DirectorDown):
            await bridge.poll_once()
        assert bridge.director_ok is False
    finally:
        bridge.director.get_all_item_info = orig_info
        bridge.director.get_item_variables = orig_get
        await client.close()


@pytest.mark.asyncio
async def test_house_persistent_auth_rejection_returns_503():
    from pyControl4.error_handling import Unauthorized

    client, bridge = await make_house_client()
    orig_get = bridge.director.get_item_variables

    async def always_unauth(_item_id):
        raise Unauthorized("bad token")

    async def fake_refresh(_seen_gen):
        return None

    bridge._refresh_token = fake_refresh
    bridge.director.get_item_variables = always_unauth
    try:
        r = await client.get("/house", headers=HELIX_AUTH)
        assert r.status == 503
        assert bridge.director_ok is False
    finally:
        bridge.director.get_item_variables = orig_get
        await client.close()

