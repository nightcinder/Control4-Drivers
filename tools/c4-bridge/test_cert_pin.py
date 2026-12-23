"""C4_DIRECTOR_CERT_SHA256 pins the Director certificate for REST calls and pyControl4's websocket.

A local TLS server with a throwaway self-signed certificate stands in for the Director. The bridge is built
from the environment and runs its real login with the real pyControl4 Director and websocket classes; only
the cloud account is faked. The test records every HTTP request that reaches the server. Needs openssl.
"""
import asyncio
import logging
import os
import secrets
import ssl
import subprocess
import sys

import aiohttp
import pytest
import socketio_v4
from aiohttp import web
from aiohttp.test_utils import TestServer

sys.path.insert(0, os.path.dirname(__file__))
import app as c4  # noqa: E402

PIN_ENV = "C4_DIRECTOR_CERT_SHA256"
TOKEN = secrets.token_hex(16)  # stands in for the Director bearer token


class Account:
    def __init__(self, username, password):
        pass

    async def get_account_bearer_token(self):
        pass

    async def get_account_controllers(self):
        return {"controllerCommonName": "test"}

    async def get_director_bearer_token(self, common_name):
        return {"token": TOKEN, "validSeconds": 86400}


@pytest.fixture(scope="module")
def cert(tmp_path_factory):
    d = tmp_path_factory.mktemp("cert")
    crt, key = d / "director.crt", d / "director.key"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
         "-days", "1", "-subj", "/CN=director.test", "-keyout", str(key), "-out", str(crt)],
        check=True, capture_output=True,
    )
    # The same command the operator runs: "sha256 Fingerprint=AB:CD:..."
    out = subprocess.run(["openssl", "x509", "-in", str(crt), "-noout", "-fingerprint", "-sha256"],
                         check=True, capture_output=True, text=True).stdout
    return crt, key, out.strip().split("=", 1)[1]


async def fake_director(cert, monkeypatch, pin, handler):
    """Start the TLS server and build the bridge for it from the environment."""
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handler)
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(cert[0], cert[1])
    server = TestServer(app, host="127.0.0.1")
    await server.start_server(ssl=context)

    monkeypatch.setenv("C4_HOST", f"127.0.0.1:{server.port}")
    monkeypatch.setenv("C4_BRIDGE_TOKEN", secrets.token_hex(16))
    monkeypatch.setenv("C4_POLL_S", "0")
    monkeypatch.delenv("LOKI_URL", raising=False)
    if pin is None:
        monkeypatch.delenv(PIN_ENV, raising=False)
    else:
        monkeypatch.setenv(PIN_ENV, pin)
    bridge = c4.create_app(c4.cfg_from_env(), autostart=False)[c4.BRIDGE]
    bridge._account_factory = Account
    return server, bridge


async def login_against_fake_director(cert, monkeypatch, pin):
    """Run the bridge's real login; return the (path, auth) pairs the server received."""
    seen = []

    async def handler(request):
        seen.append((request.path, request.headers.get("Authorization") or request.headers.get("JWT")))
        if request.path == "/api/v1/items":
            return web.json_response([])
        return web.Response(status=400)  # the socket.io upgrade: seeing it arrive is enough

    server, bridge = await fake_director(cert, monkeypatch, pin, handler)
    try:
        await bridge.login()
        try:
            await bridge.get_items()
        except c4.DirectorDown:
            pass
    finally:
        await bridge.stop()
        await server.close()
    return seen


def assert_rest_and_websocket_reached(seen):
    paths = {path for path, _ in seen}
    assert "/api/v1/items" in paths
    assert "/socket.io/" in paths
    assert all(auth and TOKEN in auth for _, auth in seen)


@pytest.mark.asyncio
async def test_matching_pin_lets_rest_and_websocket_through(cert, monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="c4-bridge")
    for pin in (cert[2], cert[2].replace(":", "").lower()):
        assert_rest_and_websocket_reached(await login_against_fake_director(cert, monkeypatch, pin))
    assert PIN_ENV not in caplog.text


@pytest.mark.asyncio
async def test_wrong_pin_sends_no_request_so_no_token(cert, monkeypatch):
    wrong = ":".join(["AB"] * 32)
    assert await login_against_fake_director(cert, monkeypatch, wrong) == []


async def until(condition):
    for _ in range(500):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("timed out")


@pytest.mark.asyncio
async def test_pin_holds_when_the_websocket_drops_and_reconnects(cert, monkeypatch):
    sockets = []  # server side of every websocket the bridge opened

    async def handler(request):
        if request.path == "/api/v1/items":
            return web.json_response([])
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_str('0{"sid":"s","upgrades":[],"pingInterval":25000,"pingTimeout":5000}')  # engine.io OPEN
        sockets.append(ws)
        async for _ in ws:
            pass
        return ws

    connector_ssl = []  # the TLS check of every connection the process tries to open
    connect = aiohttp.TCPConnector.connect

    async def recording_connect(self, req, traces, timeout):
        connector_ssl.append(self._ssl)
        return await connect(self, req, traces, timeout)

    monkeypatch.setattr(aiohttp.TCPConnector, "connect", recording_connect)
    server, bridge = await fake_director(cert, monkeypatch, cert[2], handler)
    bridge._ws_check_s = 0.1
    try:
        await bridge.start()
        await until(bridge.websocket_up)
        for drop in (1, 2):  # twice: every reconnect makes a new socket.io client
            sio = bridge.websocket._sio
            # socket.io's own retry, if it is on, must run before the watchdog does
            sio.reconnection_delay = sio.reconnection_delay_max = 0.01
            sio.randomization_factor = 0
            await sockets[-1].close()
            await until(lambda: len(sockets) > drop and bridge.websocket_up())
            assert bridge.ws_reconnects == drop
    finally:
        await bridge.stop()
        # a socket.io retry loop swallows task cancellation, so a regression here would hang the run
        for client in list(socketio_v4.client.reconnecting_clients):
            client._reconnect_abort.set()
        await server.close()
    assert [s for s in connector_ssl if not isinstance(s, aiohttp.Fingerprint)] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("pin", [None, "", "  "])
async def test_no_pin_behaves_as_before_and_warns_once(cert, monkeypatch, caplog, pin):
    caplog.set_level(logging.WARNING, logger="c4-bridge")
    assert_rest_and_websocket_reached(await login_against_fake_director(cert, monkeypatch, pin))
    assert [r.getMessage() for r in caplog.records if PIN_ENV in r.getMessage()] == [
        f"{PIN_ENV} is not set: the Director certificate is not checked"]


@pytest.mark.parametrize("bad", ["abc", "zz" * 32, "AB" * 20, "sha256 Fingerprint=" + "AB" * 32])
def test_malformed_pin_refuses_to_start(monkeypatch, bad):
    monkeypatch.setenv("C4_BRIDGE_TOKEN", secrets.token_hex(16))
    monkeypatch.setenv(PIN_ENV, bad)
    with pytest.raises(RuntimeError, match=PIN_ENV):
        c4.create_app(c4.cfg_from_env(), autostart=False)
