"""The whole Zebu journey over HTTP, plus the neighbours it must not disturb."""

import asyncio
import logging
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select

from config.settings import settings
from core.log_redaction import CallbackQueryFilter
from core.request_user import current_user_id
from models.broker import BrokerAccount
from models.user import User
from services.broker_crypto import encrypt_json, encrypt_token
from services.broker_session import BrokerSessionManager, broker_session_manager
from zebu_fakes import SECRET

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def web(mynt, file_db, people, monkeypatch):
    """The broker API with a switchable PaperTrade user."""
    from fastapi import FastAPI
    from routes.auth import get_current_user
    from routes.broker import router

    async def quiet(self, provider, user_id):
        return None

    async def no_ip():
        return None

    monkeypatch.setattr(BrokerSessionManager, "_auto_subscribe", quiet)
    monkeypatch.setattr("routes.broker._get_cached_server_ip", no_ip)

    app = FastAPI()
    app.include_router(router)
    signed_in = {"id": people[0]}

    async def who():
        async with file_db() as db:
            user = await db.get(User, signed_in["id"])
        current_user_id.set(str(user.id))
        return user

    app.dependency_overrides[get_current_user] = who
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="https://papertrade.test") as client:
        client.signed_in = signed_in
        client.app = app
        yield client
    await broker_session_manager.stop()


async def go_to_mynt(web, return_to="brokers"):
    r = await web.get("/api/broker/zebu/connect", params={"return_to": return_to})
    assert r.status_code == 200
    return r


async def come_back(web, started, **params):
    """MYNT's redirect carries the code and nothing else: it drops `state`."""
    return await web.get("/api/broker/zebu/callback", params=params or {"code": "code-1"})


async def finish(web):
    """What the return page does, including the user's "yes, that is my account"."""
    asked = await web.post("/api/broker/zebu/complete", json={})
    if asked.json().get("result") != "confirm_account":
        return asked
    return await web.post("/api/broker/zebu/complete", json={"confirm_account": True})


async def zebu(web):
    return (await web.get("/api/broker/all-status")).json()["brokers"]["zebu"]


@pytest.mark.parametrize("entry", ["onboarding", "brokers"])
async def test_full_journey_from_both_pages(web, mynt, entry):
    assert (await zebu(web))["state"] == "disconnected"
    started = await go_to_mynt(web, entry)
    cookie = started.headers["set-cookie"]
    for flag in ("HttpOnly", "Secure", "SameSite=lax", "Path=/api/broker/zebu"):
        assert flag in cookie
    assert started.headers["cache-control"] == "no-store" and SECRET not in started.text

    back = await come_back(web, started)
    assert back.status_code == 303
    where = urlsplit(back.headers["location"])
    assert where.path == "/broker/zebu/return" and not where.netloc
    assert parse_qs(where.query) == {"result": ["continue"], "from": [entry]}
    assert back.headers["cache-control"] == "no-store"
    assert back.headers["referrer-policy"] == "no-referrer"
    # Coming back is not being connected
    assert (await zebu(web))["state"] == "disconnected" and mynt.calls == []

    asked = await web.post("/api/broker/zebu/complete", json={})
    assert asked.json() == {"result": "confirm_account", "return_to": entry, "current_account": None, "new_account": "•••••001"}
    assert (await zebu(web))["state"] == "disconnected"
    done = await web.post("/api/broker/zebu/complete", json={"confirm_account": True})
    assert done.status_code == 200 and done.json()["return_to"] == entry
    assert "access-1" not in done.text and "FAKE0001" not in done.text
    status = await zebu(web)
    assert (status["state"], status["feed"], status["connected"]) == ("connected", "not_enabled", True)

    off = await web.delete("/api/broker/zebu/disconnect")
    assert off.json()["success"] and mynt.count("Logout") == 1
    assert (await zebu(web))["state"] == "disconnected"
    assert broker_session_manager.get_session(web.signed_in["id"]) is None
    assert (await web.delete("/api/broker/zebu/disconnect")).status_code == 200
    assert mynt.count("Logout") == 1


async def test_cancel_and_stale_callbacks(web, mynt):
    started = await go_to_mynt(web)
    back = await come_back(web, started, error="access_denied")
    assert "result=cancelled" in back.headers["location"]
    r = await web.post("/api/broker/zebu/complete", json={})
    assert r.status_code == 409 and r.json()["code"] == "expired"
    back = await web.get("/api/broker/zebu/callback", params={"code": "x", "state": "unknown"})
    assert back.headers["location"] == "/broker/zebu/return?result=invalid"
    back = await web.get("/api/broker/zebu/callback")
    assert back.headers["location"] == "/broker/zebu/return?result=invalid"
    assert mynt.calls == []


async def test_callback_replayed_by_the_browser(web, mynt):
    started = await go_to_mynt(web)
    first, second = await come_back(web, started), await come_back(web, started)
    assert first.headers["location"] == second.headers["location"]
    answers = await asyncio.gather(*(web.post("/api/broker/zebu/complete", json={}) for _ in range(3)))
    assert {a.status_code for a in answers} <= {200, 409} and any(a.status_code == 200 for a in answers)
    assert mynt.count("GenAcsTok") == 1


async def test_changed_papertrade_user(web, mynt, people):
    await come_back(web, await go_to_mynt(web))
    web.signed_in["id"] = people[1]
    r = await web.post("/api/broker/zebu/complete", json={})
    assert r.status_code == 409 and r.json()["code"] == "user_changed"
    assert (await zebu(web))["state"] == "disconnected" and mynt.calls == []


async def test_account_change_is_confirmed(web, mynt):
    await come_back(web, await go_to_mynt(web))
    await finish(web)
    mynt.uid = "FAKE0002"
    await come_back(web, await go_to_mynt(web), code="code-2")
    asked = (await web.post("/api/broker/zebu/complete", json={})).json()
    assert asked["result"] == "confirm_account"
    done = await web.post("/api/broker/zebu/complete", json={"confirm_account": True})
    assert done.json()["status"]["broker_user_id"] == "•••••002"


async def test_refresh_route(web, mynt):
    r = await web.post("/api/broker/zebu/refresh")
    assert r.status_code == 409 and r.json()["code"] == "reconnect_required"
    await come_back(web, await go_to_mynt(web))
    await finish(web)
    assert (await web.post("/api/broker/zebu/refresh")).json()["status"]["state"] == "connected"


async def test_switched_off(web, mynt, monkeypatch):
    monkeypatch.setattr(settings, "ZEBU_OAUTH_ENABLED", False)
    r = await web.get("/api/broker/zebu/connect")
    assert r.status_code == 503 and r.json()["code"] == "unavailable"
    status = await zebu(web)
    assert status["available"] is False and status["connected"] is False
    assert (await web.delete("/api/broker/zebu/disconnect")).status_code == 200


async def test_bad_return_target_is_refused(web):
    r = await web.get("/api/broker/zebu/connect", params={"return_to": "https://evil.test"})
    assert r.status_code == 422


@pytest.mark.parametrize("path", ["callback", "login", "manual-token", "credentials"])
async def test_old_password_and_token_paths_are_gone(web, mynt, file_db, path):
    r = await web.post(
        f"/api/broker/zebu/{path}",
        json={"password": "synthetic", "trading_password": "synthetic", "factor2": "01-01-2000",
              "susertoken": "t", "session_token": "t", "api_key": "k"},
    )
    assert r.status_code == 410 and "synthetic" not in r.text
    async with file_db() as db:
        assert (await db.scalars(select(BrokerAccount))).all() == []
    assert mynt.calls == []


async def test_legacy_data_can_be_removed_by_its_owner(web, file_db, people):
    async with file_db() as db:
        for user_id in people:
            db.add(BrokerAccount(
                user_id=user_id, broker="zebu", broker_user_id="OLD", is_active=True,
                access_token_enc=encrypt_token("old"), credentials_enc=encrypt_json({"factor2": "synthetic"}),
            ))
        await db.commit()
    status = await zebu(web)
    assert (status["state"], status["reason"], status["broker_user_id"]) == ("reconnect_required", "upgrade", None)
    assert status["legacy_data"] is True
    assert (await web.get("/api/broker/zebu/credentials")).json()["configured"] is False
    assert (await web.delete("/api/broker/zebu/credentials")).json()["cleared"] is True
    assert (await web.delete("/api/broker/zebu/credentials")).json()["cleared"] is False
    assert (await zebu(web))["legacy_data"] is False
    async with file_db() as db:
        rows = {r.user_id: r for r in await db.scalars(select(BrokerAccount))}
    assert rows[people[0]].credentials_enc is None and rows[people[1]].credentials_enc


async def test_alice_blue_onboarding_still_works(web, mynt, file_db, people, monkeypatch):
    from services.broker_auth import broker_auth_service

    async def session(*args, **kwargs):
        return {"access_token": "alice-session", "user_id": "AB1"}

    saved = await web.post("/api/broker/aliceblue/credentials", json={"api_key": "APPCODE", "api_secret": "synthetic", "client_id": "AB1"})
    assert saved.status_code == 200
    link = (await web.get("/api/broker/aliceblue/connect")).json()
    assert "appcode=APPCODE" in link["redirect_url"]
    assert (await web.get("/api/broker/aliceblue/credentials")).json()["configured"]

    async def callback(db, user_id, auth_code, broker_user_id):
        await broker_auth_service._upsert_broker_account(
            db, people[0], "aliceblue", "AB1", encrypt_token("alice"), {"uid": "AB1"}
        )
        return {"success": True, "broker": "aliceblue", "broker_user_id": "AB1"}

    async def no_session(user_id):
        return True

    monkeypatch.setattr(broker_auth_service, "_aliceblue_callback", callback)
    monkeypatch.setattr(broker_session_manager, "create_session", no_session)
    r = await web.post("/api/broker/aliceblue/callback", json={"auth_code": "c", "state": link["state"], "broker_user_id": "AB1"})
    assert r.json()["success"]
    everything = (await web.get("/api/broker/all-status")).json()
    assert everything["any_connected"] and everything["brokers"]["aliceblue"]["connected"]
    refreshed = (await web.post("/api/broker/aliceblue/refresh")).json()
    assert refreshed["success"]
    assert mynt.calls == []


async def test_signing_in_to_papertrade_marks_the_request(mynt, file_db, people, monkeypatch):
    """The real auth dependency, with only the Firebase check faked."""
    from fastapi.security import HTTPAuthorizationCredentials
    from routes import auth

    async with file_db() as db:
        user = await db.get(User, people[0])
        user.firebase_uid, user.account_status = "fb-1", "active"
        await db.commit()
    monkeypatch.setattr(auth, "verify_id_token", lambda token: {"uid": "fb-1"} if token == "good" else None)

    async def sign_in(token):
        async with file_db() as db:
            await auth.get_current_user_optional(
                HTTPAuthorizationCredentials(scheme="Bearer", credentials=token), db
            )
        return current_user_id.get()

    assert await asyncio.create_task(sign_in("bad")) is None
    assert await asyncio.create_task(sign_in("good")) == str(people[0])
    assert current_user_id.get() is None


async def test_access_logs_hide_callback_queries():
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
        ("1.2.3.4", "GET", "/api/broker/zebu/callback?code=secret-code&state=secret-state", "1.1", 303), None,
    )
    CallbackQueryFilter().filter(record)
    assert "secret" not in record.getMessage() and "/api/broker/zebu/callback?[redacted]" in record.getMessage()
    other = logging.LogRecord("x", 20, "", 0, "GET /api/market/quote?symbol=ACC", (), None)
    CallbackQueryFilter().filter(other)
    assert "symbol=ACC" in other.getMessage()
