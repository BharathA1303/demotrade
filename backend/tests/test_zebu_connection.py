"""Zebu sign-in attempts, token renewal, disconnect and cleanup, against a fake MYNT."""

import asyncio
import hashlib
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select, text, update

from config.settings import settings
from models.broker import BrokerAccount, BrokerOAuthTransaction
from services import zebu_connection as zc
from services import zebu_oauth
from services.broker_crypto import decrypt_json, decrypt_token, encrypt_json, encrypt_token
from zebu_fakes import CLIENT_ID, SECRET, state_of
from tools.cleanup_legacy_zebu import cleanup

pytestmark = pytest.mark.asyncio


async def begin(factory, user_id, code="code-1"):
    """Start an attempt and deliver MYNT's redirect. Returns the browser secret."""
    async with factory() as db:
        url, browser = await zc.start(db, user_id, "brokers")
        outcome = await zc.receive_callback(
            db, state=state_of(url), code=code, denied=False, browser=browser
        )
    assert outcome == ("continue", "brokers")
    return browser


async def finish(factory, user_id, browser, **kw):
    async with factory() as db:
        return await zc.complete(db, user_id, browser, **kw)


async def connect(factory, user_id):
    browser = await begin(factory, user_id)
    result = await finish(factory, user_id, browser)
    if result["result"] == "confirm_account":
        result = await finish(factory, user_id, browser, confirm_account=True)
    return result


async def row(factory, user_id, broker="zebu") -> BrokerAccount:
    async with factory() as db:
        return await db.scalar(
            select(BrokerAccount).where(
                BrokerAccount.user_id == user_id, BrokerAccount.broker == broker
            )
        )


async def set_row(factory, user_id, **values):
    async with factory() as db:
        await db.execute(
            update(BrokerAccount)
            .where(BrokerAccount.user_id == user_id, BrokerAccount.broker == "zebu")
            .values(**values)
        )
        await db.commit()


def soon():
    return datetime.now(timezone.utc) + timedelta(seconds=10)


async def state(factory, user_id):
    async with factory() as db:
        return await zc.status(db, user_id)


# ── Configuration ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    "name,value",
    [
        ("ZEBU_OAUTH_ENABLED", False),
        ("ZEBU_OAUTH_CLIENT_ID", " "),
        ("ZEBU_OAUTH_CLIENT_SECRET", ""),
        ("ZEBU_OAUTH_REDIRECT_URI", ""),
        ("ZEBU_OAUTH_REDIRECT_URI", "http://papertrade.test/api/broker/zebu/callback"),
        ("ZEBU_OAUTH_REDIRECT_URI", "https://papertrade.test/api/broker/zebu/callback/"),
        ("ZEBU_OAUTH_REDIRECT_URI", "https://papertrade.test/api/broker/zebu/callback?a=1"),
    ],
)
async def test_bad_configuration_switches_zebu_off(mynt, file_db, people, monkeypatch, name, value):
    monkeypatch.setattr(settings, name, value)
    problems = zebu_oauth.config_problems()
    assert problems and not any(SECRET in p for p in problems)
    async with file_db() as db:
        with pytest.raises(zebu_oauth.ZebuNotAvailable):
            await zc.start(db, people[0], "brokers")
    assert (await state(file_db, people[0]))["state"] == "unavailable"


# ── Sign-in ─────────────────────────────────────────────────────────


async def test_connect_sends_the_documented_request_and_stores_only_ciphertext(
    mynt, file_db, people
):
    assert (await connect(file_db, people[0]))["result"] == "connected"

    route, body, request = mynt.calls[0]
    checksum = hashlib.sha256(f"{CLIENT_ID}{SECRET}code-1".encode()).hexdigest()
    assert route == "GenAcsTok" and body == {"code": "code-1", "checksum": checksum}
    assert request.headers["content-type"] == "text/plain"
    assert "authorization" not in request.headers
    assert len(mynt.calls) == 1

    account = await row(file_db, people[0])
    assert decrypt_token(account.access_token_enc) == "access-1"
    assert decrypt_token(account.refresh_token_enc) == "refresh-1"
    left = zc._aware(account.token_expiry) - datetime.now(timezone.utc)
    assert timedelta(minutes=59) < left <= timedelta(hours=1)
    async with file_db() as db:
        dump = ""
        for table in ("broker_accounts", "broker_oauth_transactions"):
            dump += str((await db.execute(text(f"SELECT * FROM {table}"))).all())
    for secret in ("access-1", "refresh-1", "code-1", SECRET):
        assert secret not in dump

    shown = await state(file_db, people[0])
    assert shown["state"] == "connected" and shown["broker_user_id"] == "•••••001"


async def test_authorize_url_carries_only_client_id_and_state(mynt, file_db, people):
    async with file_db() as db:
        url, _ = await zc.start(db, people[0], "onboarding")
    assert url.startswith("https://go.mynt.in/OAuthlogin/authorize/oauth?client_id=TESTAPP_U&state=")
    assert SECRET not in url


async def test_callback_needs_matching_state_and_browser(mynt, file_db, people):
    async with file_db() as db:
        url, browser = await zc.start(db, people[0], "brokers")
        for bad_state, bad_browser in (("x", browser), (state_of(url), "other"), (state_of(url), ""), ("", "other"), ("", "")):
            assert (
                await zc.receive_callback(
                    db, state=bad_state, code="c", denied=False, browser=bad_browser
                )
            )[0] == "invalid"
    with pytest.raises(zc.AttemptError):
        await finish(file_db, people[0], browser)
    assert mynt.calls == []


@pytest.mark.parametrize("denied,code,expected", [(True, "", "cancelled"), (False, "", "failed")])
async def test_cancelled_or_empty_callback_links_nothing(mynt, file_db, people, denied, code, expected):
    async with file_db() as db:
        url, browser = await zc.start(db, people[0], "onboarding")
        result = await zc.receive_callback(
            db, state=state_of(url), code=code, denied=denied, browser=browser
        )
    assert result == (expected, "onboarding")
    with pytest.raises(zc.AttemptError):
        await finish(file_db, people[0], browser)
    assert (await state(file_db, people[0]))["state"] == "disconnected"


async def test_expired_attempt(mynt, file_db, people):
    browser = await begin(file_db, people[0])
    async with file_db() as db:
        await db.execute(
            update(BrokerOAuthTransaction).values(
                expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)
            )
        )
        await db.commit()
    with pytest.raises(zc.AttemptError, match="expired"):
        await finish(file_db, people[0], browser)
    async with file_db() as db:
        await zc.purge_expired(db)
        await db.commit()
        assert (await db.scalars(select(BrokerOAuthTransaction))).all() == []
    assert mynt.calls == []


async def test_newer_attempt_replaces_older(mynt, file_db, people):
    old = await begin(file_db, people[0])
    new = await begin(file_db, people[0], "code-2")
    with pytest.raises(zc.AttemptError):
        await finish(file_db, people[0], old)
    assert (await finish(file_db, people[0], new))["result"] == "confirm_account"


async def test_another_papertrade_user_cannot_finish(mynt, file_db, people):
    browser = await begin(file_db, people[0])
    with pytest.raises(zc.AttemptError, match="user_changed"):
        await finish(file_db, people[1], browser)
    with pytest.raises(zc.AttemptError):
        await finish(file_db, people[0], browser)
    assert mynt.calls == []


async def test_parallel_and_repeated_completion_exchange_once(mynt, file_db, people):
    browser = await begin(file_db, people[0])
    results = await asyncio.gather(
        *(finish(file_db, people[0], browser) for _ in range(5)), return_exceptions=True
    )
    good = [r for r in results if isinstance(r, dict)]
    assert good and all(isinstance(r, (dict, zc.AttemptError)) for r in results)
    assert mynt.count("GenAcsTok") == 1
    assert (await finish(file_db, people[0], browser, confirm_account=True))["new_link"]
    again = await finish(file_db, people[0], browser)
    assert again["result"] == "connected" and not again["new_link"]
    assert mynt.count("GenAcsTok") == 1


@pytest.mark.parametrize(
    "route,reply,code",
    [
        ("GenAcsTok", {"stat": "Not_Ok", "emsg": "Invalid authorization code"}, "rejected"),
        ("GenAcsTok", httpx.ReadTimeout("slow"), "temporarily_unavailable"),
        ("GenAcsTok", httpx.Response(503, text="down"), "temporarily_unavailable"),
        ("GenAcsTok", httpx.Response(200, text="<html>"), "unexpected_response"),
        ("GenAcsTok", {"stat": "Ok"}, "unexpected_response"),
        ("GenAcsTok", {"stat": "Ok", "access_token": "a", "uid": "U", "expires_in": "soon"}, "unexpected_response"),
        ("GenAcsTok", {"stat": "Ok", "access_token": "a", "uid": "U", "expires_in": "1400000000"}, "unexpected_response"),
        ("GenAcsTok", {"stat": "Ok", "access_token": "a", "refresh_token": "r", "expires_in": "3600"}, "identity_unverified"),
    ],
)
async def test_failed_exchange_links_nothing_and_is_not_retried(
    mynt, file_db, people, route, reply, code
):
    await connect(file_db, people[0])
    before = (await row(file_db, people[0])).access_token_enc
    used = mynt.count("GenAcsTok")
    mynt.replies[route] = reply
    browser = await begin(file_db, people[0], "code-2")
    with pytest.raises(zebu_oauth.ZebuOAuthError) as e:
        await finish(file_db, people[0], browser)
    assert e.value.code == code
    assert mynt.count("GenAcsTok") == used + 1
    with pytest.raises(zc.AttemptError):
        await finish(file_db, people[0], browser)
    # The link that was already there keeps working
    assert (await row(file_db, people[0])).access_token_enc == before
    assert (await state(file_db, people[0]))["state"] == "connected"


async def test_first_link_without_state_waits_for_the_owner(mynt, file_db, people):
    """MYNT drops `state`. The cookie finds the attempt, and the user confirms the account."""
    async with file_db() as db:
        _, browser = await zc.start(db, people[0], "brokers")
        back = await zc.receive_callback(db, state="", code="code-1", denied=False, browser=browser)
    assert back == ("continue", "brokers")
    asked = await finish(file_db, people[0], browser)
    assert (asked["result"], asked["current_account"], asked["new_account"]) == ("confirm_account", None, "•••••001")
    assert (await state(file_db, people[0]))["state"] == "disconnected"
    with pytest.raises(zc.AttemptError, match="user_changed"):
        await finish(file_db, people[1], browser, confirm_account=True)
    await connect(file_db, people[0])

    # Signing in again with the account already linked needs no question
    assert (await finish(file_db, people[0], await begin(file_db, people[0])))["result"] == "connected"


async def test_turning_down_the_account_drops_its_token(mynt, file_db, people):
    browser = await begin(file_db, people[0])
    await finish(file_db, people[0], browser)
    async with file_db() as db:
        await zc.cancel(db, people[0], browser)
    assert mynt.count("Logout") == 1
    with pytest.raises(zc.AttemptError):
        await finish(file_db, people[0], browser, confirm_account=True)
    assert (await state(file_db, people[0]))["state"] == "disconnected"


async def test_reply_from_the_zebu_users_page(mynt, file_db, people):
    """That sample names the account and gives the expiry as a Unix time."""
    ends = int(datetime.now(timezone.utc).timestamp()) + 86400
    mynt.replies["GenAcsTok"] = {
        "stat": "Ok", "USERID": "FAKE0001", "actid": "FAKE0001", "access_token": "a",
        "refresh_token": "r", "expires_in": str(ends), "susertoken": "a",
    }
    await connect(file_db, people[0])
    account = await row(file_db, people[0])
    assert account.broker_user_id == "FAKE0001"
    assert abs(zc._aware(account.token_expiry).timestamp() - ends) < 3


async def test_different_broker_account_needs_confirmation(mynt, file_db, people):
    await connect(file_db, people[0])
    mynt.uid = "FAKE0002"
    browser = await begin(file_db, people[0], "code-2")
    asked = await finish(file_db, people[0], browser)
    assert asked["result"] == "confirm_account"
    assert (asked["current_account"], asked["new_account"]) == ("•••••001", "•••••002")
    assert (await row(file_db, people[0])).broker_user_id == "FAKE0001"

    assert (await finish(file_db, people[0], browser, confirm_account=True))["new_link"]
    assert (await row(file_db, people[0])).broker_user_id == "FAKE0002"
    assert mynt.count("GenAcsTok") == 2


async def test_cancelling_an_account_change_keeps_the_old_account(mynt, file_db, people):
    await connect(file_db, people[0])
    mynt.uid = "FAKE0002"
    browser = await begin(file_db, people[0], "code-2")
    await finish(file_db, people[0], browser)
    async with file_db() as db:
        await zc.cancel(db, people[0], browser)
    with pytest.raises(zc.AttemptError):
        await finish(file_db, people[0], browser, confirm_account=True)
    assert (await row(file_db, people[0])).broker_user_id == "FAKE0001"


async def test_disconnect_beats_a_sign_in_still_running(mynt, file_db, people):
    arrived, release = asyncio.Event(), asyncio.Event()

    async def slow(body, request):
        arrived.set()
        await release.wait()

    mynt.replies["GenAcsTok"] = slow
    browser = await begin(file_db, people[0])
    task = asyncio.create_task(finish(file_db, people[0], browser))
    await asyncio.wait_for(arrived.wait(), 5)
    async with file_db() as db:
        await zc.disconnect(db, people[0])
    release.set()
    with pytest.raises(zc.AttemptError, match="superseded"):
        await task
    assert (await row(file_db, people[0])).access_token_enc is None
    assert mynt.count("Logout") == 1


# ── Renewal ─────────────────────────────────────────────────────────


async def test_renewal_without_rotation_keeps_the_refresh_token(mynt, file_db, people):
    await connect(file_db, people[0])
    assert (await zc.get_access(people[0])).token == "access-1"
    assert mynt.count("RefreshToken") == 0
    await set_row(file_db, people[0], token_expiry=soon())
    assert (await zc.get_access(people[0])).token == "access-2"
    assert mynt.calls[-1][1] == {"refresh_token": "refresh-1"}
    account = await row(file_db, people[0])
    assert decrypt_token(account.refresh_token_enc) == "refresh-1"
    assert account.refresh_lease_id is None


async def test_renewal_with_rotation_stores_the_new_refresh_token(mynt, file_db, people):
    await connect(file_db, people[0])
    mynt.rotate = True
    await set_row(file_db, people[0], token_expiry=soon())
    await zc.get_access(people[0])
    assert decrypt_token((await row(file_db, people[0])).refresh_token_enc) == "refresh-2"


async def test_parallel_renewals_make_one_call(mynt, file_db, people):
    await connect(file_db, people[0])
    await set_row(file_db, people[0], token_expiry=soon())

    async def slow(body, request):
        await asyncio.sleep(0.3)

    mynt.replies["RefreshToken"] = slow
    got = await asyncio.gather(*(zc.get_access(people[0]) for _ in range(6)))
    assert {a.token for a in got} == {"access-2"}
    assert mynt.count("RefreshToken") == 1


async def test_missing_expiry_is_not_invented_and_rejection_renews(mynt, file_db, people):
    mynt.expires_in = None
    await connect(file_db, people[0])
    assert (await row(file_db, people[0])).token_expiry is None
    assert (await zc.get_access(people[0])).token == "access-1"
    assert (await zc.get_access(people[0], rejected_token="access-1")).token == "access-2"
    # A slower caller still holding the old token gets the new one without another call
    assert (await zc.get_access(people[0], rejected_token="access-1")).token == "access-2"
    assert mynt.count("RefreshToken") == 1


async def test_outage_is_retryable_and_refused_grant_is_not(mynt, file_db, people):
    await connect(file_db, people[0])
    await set_row(file_db, people[0], token_expiry=soon())
    mynt.replies["RefreshToken"] = httpx.ConnectError("down")
    # Still valid for a few seconds, so it is used
    assert (await zc.get_access(people[0])).token == "access-1"
    await set_row(file_db, people[0], token_expiry=datetime.now(timezone.utc) - timedelta(seconds=5))
    with pytest.raises(zebu_oauth.ZebuTemporaryError):
        await zc.get_access(people[0])
    shown = await state(file_db, people[0])
    assert shown["state"] == "temporarily_unavailable" and shown["connected"]

    mynt.replies["RefreshToken"] = {"stat": "Not_Ok", "emsg": "Invalid refresh token"}
    with pytest.raises(zc.ReconnectRequired):
        await zc.get_access(people[0])
    shown = await state(file_db, people[0])
    assert shown["state"] == "reconnect_required" and shown["broker_user_id"] == "•••••001"
    assert (await row(file_db, people[0])).refresh_token_enc is None

    # Signing in again works
    await connect(file_db, people[0])
    assert (await state(file_db, people[0]))["state"] == "connected"


async def test_disconnect_during_renewal_is_final(mynt, file_db, people):
    await connect(file_db, people[0])
    await set_row(file_db, people[0], token_expiry=soon())
    arrived, release = asyncio.Event(), asyncio.Event()

    async def slow(body, request):
        arrived.set()
        await release.wait()

    mynt.replies["RefreshToken"] = slow
    task = asyncio.create_task(zc.get_access(people[0]))
    await asyncio.wait_for(arrived.wait(), 5)
    async with file_db() as db:
        old = await zc.disconnect(db, people[0])
        assert old.token == "access-1" and "access-1" not in repr(old)
        assert await zc.disconnect(db, people[0]) is None  # repeatable
    release.set()
    with pytest.raises(zc.ReconnectRequired):
        await task
    account = await row(file_db, people[0])
    assert account.access_token_enc is None and not account.is_active
    assert (await state(file_db, people[0]))["state"] == "disconnected"
    await connect(file_db, people[0])
    assert (await state(file_db, people[0]))["state"] == "connected"


# ── Legacy data ─────────────────────────────────────────────────────


def legacy(user_id, broker="zebu"):
    return BrokerAccount(
        user_id=user_id,
        broker=broker,
        broker_user_id="OLD123",
        access_token_enc=encrypt_token("old-session"),
        extra_data_enc=encrypt_json({"uid": "OLD123"}),
        credentials_enc=encrypt_json({"trading_password": "synthetic", "factor2": "synthetic"}),
        is_active=True,
    )


async def test_legacy_session_is_never_used(mynt, file_db, people):
    async with file_db() as db:
        db.add(legacy(people[0]))
        await db.commit()
    with pytest.raises(zc.ReconnectRequired):
        await zc.get_access(people[0])
    shown = await state(file_db, people[0])
    assert (shown["state"], shown["reason"], shown["connected"]) == ("reconnect_required", "upgrade", False)
    assert mynt.calls == []


async def test_session_written_by_an_older_release_is_refused(mynt, file_db, people):
    await connect(file_db, people[0])
    await set_row(
        file_db, people[0],
        access_token_enc=encrypt_token("password-session"),
        extra_data_enc=encrypt_json({"uid": "FAKE0001"}),
    )
    with pytest.raises(zc.ReconnectRequired):
        await zc.get_access(people[0])
    assert (await row(file_db, people[0])).access_token_enc is None


async def test_cleanup_dry_run_apply_and_repeat(mynt, file_db, people, capsys):
    await connect(file_db, people[0])
    await set_row(file_db, people[0], credentials_enc=encrypt_json({"api_key": "x"}))
    async with file_db() as db:
        db.add_all([legacy(people[1]), legacy(people[1], "aliceblue")])
        await db.commit()
    alice = (await row(file_db, people[1], "aliceblue")).credentials_enc

    expected = {"legacy_connections": 1, "leftover_credentials_on_oauth_rows": 1}
    async with file_db() as db:
        assert await cleanup(db, apply=False) == expected
        assert (await row(file_db, people[1])).credentials_enc
        assert await cleanup(db, apply=True) == expected
        assert set((await cleanup(db, apply=True)).values()) == {0}

    gone = await row(file_db, people[1])
    assert not any((gone.credentials_enc, gone.access_token_enc, gone.extra_data_enc, gone.broker_user_id, gone.is_active))
    assert (await state(file_db, people[1]))["reason"] == "upgrade"
    kept = await row(file_db, people[1], "aliceblue")
    assert kept.credentials_enc == alice and kept.is_active
    assert (await zc.get_access(people[0])).token == "access-1"
    assert (await row(file_db, people[0])).credentials_enc is None

    # Someone who reconnects after the first run survives a second one
    await connect(file_db, people[1])
    async with file_db() as db:
        assert set((await cleanup(db, apply=True)).values()) == {0}
    assert (await state(file_db, people[1]))["state"] == "connected"


async def test_connecting_alice_blue_removes_the_zebu_link(mynt, file_db, people):
    from services.broker_auth import broker_auth_service

    await connect(file_db, people[0])
    async with file_db() as db:
        await broker_auth_service._upsert_broker_account(
            db, people[0], "aliceblue", "AB1", encrypt_token("alice"), {"uid": "AB1"}
        )
        await db.commit()
    assert (await row(file_db, people[0], "aliceblue")).is_active
    assert (await row(file_db, people[0])).access_token_enc is None
    assert (await state(file_db, people[0]))["state"] == "disconnected"


async def test_secrets_stay_out_of_logs_and_errors(mynt, file_db, people, caplog):
    caplog.set_level("DEBUG")
    mynt.replies["GenAcsTok"] = {"stat": "Not_Ok", "emsg": "provider text code-9"}
    browser = await begin(file_db, people[0], "code-9")
    with pytest.raises(zebu_oauth.ZebuInvalidGrant) as e:
        await finish(file_db, people[0], browser)
    del mynt.replies["GenAcsTok"]
    await connect(file_db, people[0])
    ours = "\n".join(r.getMessage() for r in caplog.records if not r.name.startswith(("sqlalchemy", "aiosqlite")))
    for secret in ("code-9", "access-", "refresh-", SECRET, "FAKE0001"):
        assert secret not in ours and secret not in str(e.value)
