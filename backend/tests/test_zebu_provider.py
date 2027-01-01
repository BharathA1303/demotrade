"""Zebu market data: REST encoding, the live socket and keeping users apart."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx
import pytest
import websockets

from config.settings import settings
from core.request_user import current_user_id
from models.broker import BrokerAccount
from providers.zebu_provider import ZebuProvider
from services import zebu_connection as zc
from services.broker_crypto import encrypt_json, encrypt_token
from services.broker_safety import BrokerSafetyError, validate_api_call
from services.broker_session import BrokerSessionManager, StreamedQuotes

pytestmark = pytest.mark.asyncio

ACC = {"NSE": "22"}


@pytest.fixture(autouse=True)
def symbols(monkeypatch):
    """A tiny symbol table, no contract files from the network."""
    from providers import zebu_provider as zp

    table = {
        "ACC.NS": {"exchange": "NSE", "token": "22", "trading_symbol": "ACC-EQ"},
        "TCS.NS": {"exchange": "NSE", "token": "11536", "trading_symbol": "TCS-EQ"},
    }
    monkeypatch.setattr(zp, "canonical_to_zebu", table.get)
    monkeypatch.setattr(
        zp, "zebu_token_to_canonical",
        lambda token, exchange="": next((k for k, v in table.items() if v["token"] == token), None),
    )

    async def nothing(self, symbols):
        return None

    monkeypatch.setattr(ZebuProvider, "_load_mappings", nothing)
    monkeypatch.setattr(ZebuProvider, "RECONNECT_BASE_DELAY", 0.02)


class FakeSocket:
    """The server side of Zebu's feed."""

    def __init__(self):
        self.ack = {"t": "ck", "uid": "FAKE0001", "s": "Ok"}
        self.logins, self.subscribed, self.open = [], [], []

    async def _serve(self, ws):
        self.logins.append(json.loads(await ws.recv()))
        await ws.send(json.dumps(self.ack))
        self.open.append(ws)
        async for raw in ws:
            self.subscribed.append(json.loads(raw))

    async def __aenter__(self):
        self.server = await websockets.serve(self._serve, "127.0.0.1", 0)
        self.url = f"ws://127.0.0.1:{self.server.sockets[0].getsockname()[1]}"
        return self

    async def __aexit__(self, *exc):
        self.server.close()
        await self.server.wait_closed()

    async def tick(self, token="22", price="101.5"):
        await self.open[-1].send(json.dumps({"t": "tf", "e": "NSE", "tk": token, "lp": price, "c": "100", "ts": "ACC-EQ"}))


async def until(check, seconds=5):
    async with asyncio.timeout(seconds):
        while not check():
            await asyncio.sleep(0.01)


def provider(**kw):
    return ZebuProvider(**{"user_id": "FAKE0001", "account_id": "FAKE0001", "session_token": "access-1", **kw})


# ── REST ────────────────────────────────────────────────────────────


async def test_rest_uses_bearer_and_jdata_only(mynt):
    payload = {"exch": "NSE", "token": "22"}
    assert (await provider()._rest_post("/GetQuotes", payload))["lp"] == "100.5"
    _, body, request = mynt.calls[0]
    assert body == {"exch": "NSE", "token": "22", "uid": "FAKE0001"}
    assert payload == {"exch": "NSE", "token": "22"}
    assert request.headers["authorization"] == "Bearer access-1"
    assert request.headers["content-type"] == "text/plain"
    assert b"jKey" not in request.content and b"access-1" not in request.content


async def test_history_matches_the_documented_requests(mynt):
    mynt.replies["TPSeries"] = [
        {"stat": "Ok", "time": "14-02-2025 09:15:00", "into": "1", "inth": "2", "intl": "1", "intc": "2", "intv": "5", "ssboe": "1739504700"}
    ]
    mynt.replies["EODChartData"] = [
        json.dumps({"time": "02-MAR-2026", "into": "1", "inth": "2", "intl": "1", "intc": "2", "intv": "5"})
    ]
    p = provider()
    assert len(await p.get_historical_data("ACC.NS", "1d", "5m")) == 1
    assert len(await p.get_historical_data("ACC.NS", "1mo", "1d")) == 1
    assert set(mynt.calls[0][1]) == {"uid", "exch", "token", "st", "et", "intrv"}
    eod = mynt.calls[1][1]
    assert set(eod) == {"sym", "from", "to"} and isinstance(eod["from"], int)


async def test_undocumented_and_order_routes_are_never_called(mynt):
    p = provider()
    for route in ("/SearchScrip", "/PlaceOrder", "/Holdings", "/Limits"):
        assert await p._rest_post(route, {}) is None
    assert mynt.calls == []
    for path in ("PlaceOrder", "ModifyOrder", "CancelOrder", "QuickAuth"):
        with pytest.raises(BrokerSafetyError):
            validate_api_call(f"https://go.mynt.in/NorenWClientAPI/{path}", "POST")


@pytest.mark.parametrize(
    "refusal",
    [
        {"stat": "Not_Ok", "emsg": "Session Expired : Invalid Session Key"},
        httpx.Response(401, json={"stat": "Not_Ok"}),
    ],
)
async def test_refused_token_is_renewed_once_for_all_callers(mynt, refusal):
    renewals = []

    async def renew(rejected):
        renewals.append(rejected)
        return "access-2"

    def quotes(body, request):
        if request.headers["authorization"] == "Bearer access-1":
            return refusal if isinstance(refusal, dict) else httpx.Response(401, json={})

    mynt.replies["GetQuotes"] = quotes
    p = provider(renew_token=renew)
    await p.start()
    got = await asyncio.gather(*(p._rest_post("/GetQuotes", {}) for _ in range(4)))
    assert all(g["stat"] == "Ok" for g in got)
    assert renewals == ["access-1"]


async def test_outage_and_bad_body_return_nothing(mynt):
    p = provider()
    for reply in (httpx.ConnectError("x"), httpx.Response(502, text="bad"), httpx.Response(200, text="{")):
        mynt.replies["GetQuotes"] = reply
        assert await p._rest_post("/GetQuotes", {}) is None


async def test_rest_quotes_work_while_the_feed_is_off(mynt, monkeypatch):
    monkeypatch.setattr(settings, "STRICT_ZEBU_MARKET_DATA", True)
    p = provider()
    await p.start()
    assert p.feed_state == "not_enabled"
    assert (await p.get_quote("ACC.NS"))["price"] == 100.5
    await p.get_quote("ACC.NS")
    assert mynt.count("GetQuotes") == 1  # the second one came from the cache


# ── Socket ──────────────────────────────────────────────────────────


async def test_socket_login_ack_ticks_and_recovery(mynt):
    async with FakeSocket() as server:
        p = provider(ws_urls=[server.url])
        await p.subscribe(["ACC.NS"])
        await p.start()
        assert p.feed_state == "connecting"
        await until(lambda: p.feed_state == "live" and server.subscribed)
        assert server.logins == [
            {"t": "c", "uid": "FAKE0001", "actid": "FAKE0001", "source": "API", "susertoken": "access-1", "accesstoken": "access-1"}
        ]
        await p.subscribe(["ACC.NS", "TCS.NS"])
        await until(lambda: len(server.subscribed) == 2)
        assert [m["k"] for m in server.subscribed] == ["NSE|22", "NSE|11536"]

        await server.tick()
        await until(lambda: "ACC.NS" in p._price_cache)
        assert p._price_cache["ACC.NS"]["price"] == 101.5

        # Drop the line: one new login, everything subscribed again exactly once
        await server.open[-1].close()
        await until(lambda: len(server.subscribed) == 3)
        assert server.subscribed[-1] == {"t": "t", "k": "NSE|22#NSE|11536"}

        await p.update_token("access-2")
        await until(lambda: len(server.subscribed) == 4)
        assert server.logins[-1]["susertoken"] == "access-2" and len(server.logins) == 3
        await p.stop()
        assert p.feed_state == "unavailable" and p._stream_task is None


@pytest.mark.parametrize("ack", [{"t": "ck", "s": "Not_Ok"}, {"t": "tk", "s": "Ok"}, {"t": "ck"}])
async def test_no_ack_means_no_feed_but_the_sign_in_survives(mynt, ack):
    renewals = []

    async def renew(rejected):
        renewals.append(rejected)

    async with FakeSocket() as server:
        server.ack = ack
        p = provider(ws_urls=[server.url], renew_token=renew)
        await p.subscribe(["ACC.NS"])
        await p.start()
        await until(lambda: p.feed_state == "unavailable")
        assert server.subscribed == [] and renewals == []
        assert (await p._rest_post("/GetQuotes", {}))["stat"] == "Ok"
        server.ack = {"t": "ck", "s": "OK"}
        await until(lambda: p.feed_state == "live")
        await p.stop()


async def test_finds_the_address_and_source_zebu_accepts(mynt, monkeypatch):
    monkeypatch.setattr(ZebuProvider, "HEARTBEAT_INTERVAL", 0.02)

    async with FakeSocket() as wrong, FakeSocket() as right:
        wrong.ack = {"t": "ck", "s": "Not_Ok"}
        serve = right._serve

        async def only_web(ws):
            right.ack = {"t": "ck", "s": "Not_Ok"} if not right.logins else {"t": "ck", "s": "Ok"}
            await serve(ws)

        right.server.close()
        right.server = await websockets.serve(only_web, "127.0.0.1", 0)
        right.url = f"ws://127.0.0.1:{right.server.sockets[0].getsockname()[1]}"
        p = provider(ws_urls=[wrong.url, right.url])
        await p.start()
        await until(lambda: p.feed_state == "live")
        assert [m["source"] for m in wrong.logins + right.logins] == ["API", "WEB", "API", "WEB"]
        await until(lambda: {"t": "h"} in right.subscribed)

        # What worked is used again after a dropped line
        await right.open[-1].close()
        await until(lambda: len(right.logins) == 3)
        assert right.logins[-1]["source"] == "WEB" and len(wrong.logins) == 2
        await p.stop()


@pytest.mark.parametrize("value,hosts", [("", {"go.mynt.in"}), ("off", set()), ("wss://x.test/a", {"x.test"})])
async def test_feed_address_setting(mynt, monkeypatch, value, hosts):
    from providers.factory import create_zebu_provider

    monkeypatch.setattr(settings, "ZEBU_OAUTH_WS_URL", value)
    p = await create_zebu_provider("U", "A", "t")
    assert {urlsplit(url).hostname for url, _ in p._endpoints} == hosts


# ── Sessions ────────────────────────────────────────────────────────


@pytest.fixture
def sessions(monkeypatch):
    async def few(self, p, user_id):
        await p.subscribe(["ACC.NS"])

    monkeypatch.setattr(BrokerSessionManager, "_auto_subscribe", few)
    return BrokerSessionManager()


async def link(factory, user_id, token, expires=timedelta(hours=1), broker="zebu"):
    async with factory() as db:
        db.add(
            BrokerAccount(
                user_id=user_id, broker=broker, broker_user_id=f"U-{token}",
                auth_method="oauth" if broker == "zebu" else None,
                access_token_enc=encrypt_token(token), refresh_token_enc=encrypt_token("refresh-0"),
                extra_data_enc=encrypt_json({"auth": "zebu_oauth", "uid": f"U-{token}", "actid": f"U-{token}"}),
                token_expiry=datetime.now(timezone.utc) + expires, is_active=True,
            )
        )
        await db.commit()


async def test_two_users_never_share_a_session(mynt, file_db, people, sessions):
    asha, ravi = people
    await link(file_db, asha, "asha")
    await link(file_db, ravi, "ravi")
    assert await sessions.create_session(asha)
    a = sessions.get_session(str(asha))
    assert a is sessions.get_session(asha) and a.session_token == "asha"

    # Ravi has no session yet, so nothing is lent to him, or to background work
    assert sessions.get_session(ravi) is None and sessions.get_any_session() is None
    marker = current_user_id.set(str(ravi))
    try:
        assert sessions.get_any_session() is None
        source = sessions.get_market_source()
        assert isinstance(source, StreamedQuotes)
        assert await source._rest_post("/GetQuotes", {}) is None
        assert await source.get_quote("ACC.NS") is None
        assert mynt.calls == []
        assert await sessions.create_session(ravi)
        assert sessions.get_any_session().session_token == "ravi"
    finally:
        current_user_id.reset(marker)

    await sessions.get_session(ravi)._rest_post("/GetQuotes", {})
    assert mynt.calls[-1][1]["uid"] == "U-ravi"
    assert mynt.calls[-1][2].headers["authorization"] == "Bearer ravi"
    await sessions.destroy_zebu_session(asha)
    assert sessions.get_session(ravi) and not sessions.get_session(asha)
    await sessions.stop()


async def test_background_work_sees_streamed_prices(mynt, file_db, people, sessions):
    async with FakeSocket() as server:
        settings_url, settings.ZEBU_OAUTH_WS_URL = settings.ZEBU_OAUTH_WS_URL, server.url
        try:
            await link(file_db, people[0], "asha")
            await sessions.create_session(people[0])
            await until(lambda: server.subscribed)
            await server.tick(price="250")
            p = sessions.get_session(people[0])
            await until(lambda: p._price_cache)
            source = sessions.get_market_source()
            assert (await source.get_batch_quotes(["ACC.NS", "TCS.NS"]))["ACC.NS"]["price"] == 250
            assert mynt.calls == []
        finally:
            settings.ZEBU_OAUTH_WS_URL = settings_url
            await sessions.stop()


async def test_health_check_renews_recovers_and_stops(mynt, file_db, people, sessions):
    asha, ravi = people
    await link(file_db, asha, "asha", expires=timedelta(minutes=4))
    await link(file_db, ravi, "ravi")
    await sessions.create_session(asha)
    await sessions.check_zebu_sessions(300)
    # Asha's token would have ended before the next check, Ravi had no session at all
    assert sessions.get_session(asha).session_token == "access-1"
    assert sessions.get_session(ravi).session_token == "ravi"
    assert mynt.count("RefreshToken") == 1

    async with file_db() as db:
        await zc.disconnect(db, ravi)  # as if another worker had handled it
    await sessions.check_zebu_sessions(300)
    assert sessions.get_session(ravi) is None and sessions.get_session(asha)
    await sessions.stop()


async def test_refused_grant_during_a_quote_ends_the_session(mynt, file_db, people, sessions):
    await link(file_db, people[0], "asha")
    await sessions.create_session(people[0])
    mynt.replies["GetQuotes"] = httpx.Response(401, json={})
    mynt.replies["RefreshToken"] = {"stat": "Not_Ok", "emsg": "Invalid refresh token"}
    assert await sessions.get_session(people[0])._rest_post("/GetQuotes", {}) is None
    await until(lambda: sessions.get_session(people[0]) is None)
    async with file_db() as db:
        assert (await zc.status(db, people[0]))["state"] == "reconnect_required"


async def test_restart_restores_a_renewable_session(mynt, file_db, people, sessions):
    await link(file_db, people[0], "asha", expires=timedelta(minutes=-5))
    assert await sessions.restore_sessions() == 1
    assert sessions.get_session(people[0]).session_token == "access-1"
    await sessions.stop()
