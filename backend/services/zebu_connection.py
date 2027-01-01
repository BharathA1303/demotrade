"""
Zebu connection lifecycle: sign-in attempts, token renewal, status and disconnect.

Every state change is a conditional UPDATE whose row count decides the winner, so the
rules hold across workers:
  * an attempt is consumed once, by the browser and PaperTrade user that started it
  * a disconnect or a newer attempt beats a callback or refresh that finishes late
"""

import asyncio
import hashlib
import hmac
import logging
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from database import connection as database
from models.broker import BrokerAccount, BrokerOAuthTransaction as Attempt
from services import zebu_oauth
from services.broker_crypto import decrypt_json, decrypt_token, encrypt_json, encrypt_token
from services.zebu_oauth import (
    ZebuIdentity,
    ZebuInvalidGrant,
    ZebuOAuthError,
    ZebuTemporaryError,
    ZebuTokens,
    mask_account,
)

logger = logging.getLogger(__name__)

BROKER = "zebu"
OAUTH = "oauth"
LEGACY_CLEARED = "legacy_cleared"
# Also kept inside the encrypted blob: an older release would overwrite the blob but not
# the auth_method column, and its password session must not pass for an OAuth one.
_MARKER = {"auth": "zebu_oauth"}

RETURN_TARGETS = ("onboarding", "brokers")
ATTEMPT_TTL = timedelta(minutes=10)
CONFIRM_TTL = timedelta(minutes=5)
CLOCK_SKEW = timedelta(seconds=60)
_LEASE = timedelta(seconds=30)
_LEASE_POLL = 0.2
_OPEN = ("pending", "received", "exchanging", "awaiting_confirmation")


class AttemptError(ZebuOAuthError):
    """The sign-in attempt cannot be used. `code` tells the page what to say."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class ReconnectRequired(ZebuOAuthError):
    code = "reconnect_required"


@dataclass(frozen=True)
class ZebuAccess:
    uid: str
    actid: str
    token: str = field(repr=False)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    return value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _account_where(user_id):
    # Sessions are keyed by text ids, the routes pass UUIDs
    return and_(
        BrokerAccount.user_id == uuid.UUID(str(user_id)), BrokerAccount.broker == BROKER
    )


_WIPED_SESSION = {
    "access_token_enc": None,
    "refresh_token_enc": None,
    "extra_data_enc": None,
    "token_expiry": None,
    "is_active": False,
    "refresh_lease_id": None,
    "refresh_lease_until": None,
}
# For a disconnect or a switch to another broker.
WIPED_CONNECTION = {
    **_WIPED_SESSION,
    "credentials_enc": None,
    "broker_user_id": None,
    "display_name": None,
    "auth_method": None,
    "last_used_at": None,
}


async def _update(db: AsyncSession, model, where, values: dict) -> bool:
    result = await db.execute(
        update(model).where(where).values(**values).execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


async def _account(db: AsyncSession, user_id) -> Optional[BrokerAccount]:
    result = await db.execute(
        select(BrokerAccount)
        .where(_account_where(user_id))
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


def _is_oauth(account: Optional[BrokerAccount]) -> bool:
    return bool(account and account.auth_method == OAUTH)


def _is_linked(account: Optional[BrokerAccount]) -> bool:
    return bool(_is_oauth(account) and account.is_active and account.access_token_enc)


# ── Starting and receiving an attempt ───────────────────────────────


async def start(db: AsyncSession, user_id, return_to: str) -> tuple[str, str]:
    """Create an attempt. Returns (MYNT URL, secret for the browser cookie)."""
    config = zebu_oauth.get_config()
    if return_to not in RETURN_TARGETS:
        raise AttemptError("invalid_return")

    await purge_expired(db)
    account = await _account(db, user_id)
    if account is None:
        try:
            async with db.begin_nested():
                db.add(BrokerAccount(user_id=user_id, broker=BROKER, is_active=False))
        except IntegrityError:
            pass  # a parallel request made it
        account = await _account(db, user_id)

    await _supersede(db, user_id)
    state, browser = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    db.add(
        Attempt(
            user_id=user_id,
            broker=BROKER,
            state_hash=_hash(state),
            browser_hash=_hash(browser),
            return_to=return_to,
            connection_version=account.connection_version,
            status="pending",
            expires_at=_now() + ATTEMPT_TTL,
        )
    )
    await db.commit()
    return zebu_oauth.authorize_url(config, state), browser


async def _supersede(db: AsyncSession, user_id) -> None:
    await db.execute(
        update(Attempt)
        .where(Attempt.user_id == user_id, Attempt.broker == BROKER, Attempt.status.in_(_OPEN))
        .values(status="superseded", code_enc=None, result_enc=None)
        .execution_options(synchronize_session=False)
    )


async def purge_expired(db: AsyncSession) -> None:
    """Expired attempts are deleted, along with any code or tokens they held."""
    await db.execute(
        delete(Attempt)
        .where(Attempt.expires_at < _now())
        .execution_options(synchronize_session=False)
    )


async def receive_callback(
    db: AsyncSession, *, state: str, code: str, denied: bool, browser: str
) -> tuple[str, Optional[str]]:
    """
    Record what MYNT sent back. Returns (outcome, return target).

    The browser redirect carries no PaperTrade login, so nothing is linked here. The code
    is kept, encrypted, until the signed-in user finishes in `complete`.

    MYNT's sign-in page reads only `client_id` and drops `state`, so the attempt is found
    by the HttpOnly cookie of the browser that started it. A `state` that does come back
    has to match. Because a code alone does not prove whose sign-in it was, `complete` asks
    the user to confirm any account that is not already linked.
    """
    if not browser:
        return "invalid", None
    attempt = await db.scalar(
        select(Attempt).where(Attempt.browser_hash == _hash(browser), Attempt.broker == BROKER)
    )
    if attempt is None or (state and not hmac.compare_digest(attempt.state_hash, _hash(state))):
        return "invalid", None
    target = attempt.return_to
    if _aware(attempt.expires_at) <= _now():
        return "expired", target
    if attempt.status != "pending":
        # The same redirect delivered twice: let the completion step report the truth.
        repeat = attempt.status in (*_OPEN, "completed")
        return ("continue" if repeat else "expired"), target

    if denied or not code:
        values, outcome = {"status": "cancelled" if denied else "failed"}, "cancelled" if denied else "failed"
    else:
        values, outcome = {"status": "received", "code_enc": encrypt_token(code)}, "continue"
    won = await _update(
        db, Attempt, and_(Attempt.id == attempt.id, Attempt.status == "pending"), values
    )
    await db.commit()
    return (outcome if won else "continue"), target


# ── Completing an attempt ───────────────────────────────────────────


async def _own_attempt(db: AsyncSession, user_id, browser: str) -> Attempt:
    attempt = None
    if browser:
        attempt = await db.scalar(
            select(Attempt)
            .where(Attempt.browser_hash == _hash(browser), Attempt.broker == BROKER)
            .execution_options(populate_existing=True)
        )
    if attempt is None:
        raise AttemptError("expired")
    if str(attempt.user_id) != str(user_id):
        # Someone else signed in to PaperTrade in this browser meanwhile.
        await _close(db, attempt.id, "failed")
        raise AttemptError("user_changed")
    return attempt


async def _close(db: AsyncSession, attempt_id, status: str) -> None:
    await _update(
        db,
        Attempt,
        and_(Attempt.id == attempt_id, Attempt.status.in_(_OPEN)),
        {"status": status, "code_enc": None, "result_enc": None},
    )
    await db.commit()


async def complete(
    db: AsyncSession, user_id, browser: str, *, confirm_account: bool = False
) -> dict:
    """Finish an attempt for the signed-in user who started it."""
    config = zebu_oauth.get_config()
    attempt = await _own_attempt(db, user_id, browser)
    attempt_id, target = attempt.id, attempt.return_to

    if attempt.status == "completed":
        if not _is_linked(await _account(db, user_id)):
            raise AttemptError("expired")
        return {"result": "connected", "return_to": target, "new_link": False}
    if _aware(attempt.expires_at) <= _now():
        await _close(db, attempt_id, "failed")
        raise AttemptError("expired")
    if attempt.status == "exchanging":
        raise AttemptError("in_progress")

    if attempt.status == "awaiting_confirmation":
        saved = decrypt_json(attempt.result_enc)
        identity = ZebuIdentity(saved["uid"], saved["actid"])
        if not confirm_account:
            return await _ask_about_account(db, user_id, identity, target)
        expires = saved["expires_at"]
        tokens = ZebuTokens(
            access_token=saved["access_token"],
            refresh_token=saved["refresh_token"],
            expires_at=datetime.fromisoformat(expires) if expires else None,
        )
        await _link(db, attempt, "awaiting_confirmation", tokens, identity)
        return {"result": "connected", "return_to": target, "new_link": True}

    if attempt.status != "received":
        raise AttemptError("expired")

    code = decrypt_token(attempt.code_enc)
    claimed = await _update(
        db,
        Attempt,
        and_(Attempt.id == attempt_id, Attempt.status == "received"),
        {"status": "exchanging", "code_enc": None},
    )
    await db.commit()  # no transaction stays open while we wait for Zebu
    if not claimed:
        raise AttemptError("in_progress")

    try:
        tokens = await zebu_oauth.exchange_code(config, code)
        identity = zebu_oauth.resolve_identity(tokens)
    except ZebuOAuthError as e:
        logger.warning("Zebu sign-in did not complete: %s", e.code)
        await _close(db, attempt_id, "failed")
        raise

    account = await _account(db, user_id)
    if not (_is_oauth(account) and account.broker_user_id == identity.actid):
        held = await _update(
            db,
            Attempt,
            and_(Attempt.id == attempt_id, Attempt.status == "exchanging"),
            {
                "status": "awaiting_confirmation",
                "expires_at": _now() + CONFIRM_TTL,
                "result_enc": encrypt_json(
                    {
                        "access_token": tokens.access_token,
                        "refresh_token": tokens.refresh_token,
                        "expires_at": tokens.expires_at.isoformat() if tokens.expires_at else None,
                        "uid": identity.uid,
                        "actid": identity.actid,
                    }
                ),
            },
        )
        await db.commit()
        if not held:
            await _revoke_if_unlinked(user_id, tokens.access_token, identity.uid)
            raise AttemptError("superseded")
        return await _ask_about_account(db, user_id, identity, target)

    await _link(db, attempt, "exchanging", tokens, identity)
    return {"result": "connected", "return_to": target, "new_link": True}


async def _ask_about_account(db, user_id, identity: ZebuIdentity, target: str) -> dict:
    """`current_account` is None when no Zebu account was linked before."""
    account = await _account(db, user_id)
    return {
        "result": "confirm_account",
        "return_to": target,
        "current_account": mask_account(account.broker_user_id) if _is_oauth(account) else None,
        "new_account": mask_account(identity.actid),
    }


async def _link(
    db: AsyncSession, attempt: Attempt, expected: str, tokens: ZebuTokens, identity: ZebuIdentity
) -> None:
    """Consume the attempt and store the session, in one transaction."""
    now = _now()
    attempt_id, user_id, version = attempt.id, attempt.user_id, attempt.connection_version
    consumed = await _update(
        db,
        Attempt,
        and_(Attempt.id == attempt_id, Attempt.status == expected),
        {"status": "completed", "result_enc": None},
    )
    linked = consumed and await _update(
        db,
        BrokerAccount,
        and_(_account_where(user_id), BrokerAccount.connection_version == version),
        {
            "auth_method": OAUTH,
            "connection_version": version + 1,
            "broker_user_id": identity.actid,
            "display_name": None,
            "access_token_enc": encrypt_token(tokens.access_token),
            "refresh_token_enc": encrypt_token(tokens.refresh_token) if tokens.refresh_token else None,
            "extra_data_enc": encrypt_json({**_MARKER, "uid": identity.uid, "actid": identity.actid}),
            "credentials_enc": None,
            "token_expiry": tokens.expires_at,
            "is_active": True,
            "connected_at": now,
            "last_used_at": now,
            "refresh_lease_id": None,
            "refresh_lease_until": None,
        },
    )
    if not linked:
        await db.rollback()
        await _close(db, attempt_id, "superseded")
        await _revoke_if_unlinked(user_id, tokens.access_token, identity.uid)
        raise AttemptError("superseded")

    # One active broker per user, as for the other brokers.
    await db.execute(
        update(BrokerAccount)
        .where(BrokerAccount.user_id == user_id, BrokerAccount.broker != BROKER)
        .values(is_active=False)
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    logger.info("Zebu connected: user=%s", str(user_id)[:8])


async def _revoke_if_unlinked(user_id, token: str, uid: str) -> None:
    """Drop a token nobody will use, unless a newer connection is live for the user."""
    async with database.async_session_factory() as db:
        linked = _is_linked(await _account(db, user_id))
    if not linked:
        await zebu_oauth.logout(token, uid)


async def cancel(db: AsyncSession, user_id, browser: str) -> None:
    attempt = await _own_attempt(db, user_id, browser)
    waiting = attempt.status == "awaiting_confirmation" and attempt.result_enc
    saved = decrypt_json(attempt.result_enc) if waiting else None
    await _close(db, attempt.id, "cancelled")
    if saved:  # the account was turned down, so its token has no use
        await _revoke_if_unlinked(user_id, saved["access_token"], saved["uid"])


# ── Using and renewing the session ──────────────────────────────────


async def get_access(
    user_id,
    *,
    rejected_token: Optional[str] = None,
    renew_within: timedelta = CLOCK_SKEW,
) -> ZebuAccess:
    """
    Return a token that is good to use, renewing it when needed.

    Raises ReconnectRequired when the user has to sign in again, and ZebuTemporaryError
    when it is worth trying again later.
    """
    zebu_oauth.get_config()
    deadline = asyncio.get_running_loop().time() + _LEASE.total_seconds()
    while asyncio.get_running_loop().time() < deadline:
        async with database.async_session_factory() as db:
            account = await _account(db, user_id)
            if not _is_linked(account):
                raise ReconnectRequired("no Zebu session")
            seen = and_(
                BrokerAccount.id == account.id,
                BrokerAccount.connection_version == account.connection_version,
                BrokerAccount.access_token_enc == account.access_token_enc,
            )
            try:
                extra = decrypt_json(account.extra_data_enc)
                token = decrypt_token(account.access_token_enc)
                refresh = decrypt_token(account.refresh_token_enc or "")
            except Exception:
                extra = {}
            if extra.get("auth") != _MARKER["auth"]:
                await _require_reconnect(db, seen)
                raise ReconnectRequired("stored session is not usable")

            access = ZebuAccess(uid=extra["uid"], actid=extra["actid"], token=token)
            expiry, now = _aware(account.token_expiry), _now()
            rejected = token == rejected_token
            usable = not rejected and (expiry is None or expiry > now)
            if usable and (expiry is None or expiry > now + renew_within):
                return access
            if not refresh:
                if usable and expiry > now + CLOCK_SKEW:
                    return access
                await _require_reconnect(db, seen)
                raise ReconnectRequired("session ended")

            lease = str(uuid.uuid4())
            claimed = await _update(
                db,
                BrokerAccount,
                and_(
                    seen,
                    or_(
                        BrokerAccount.refresh_lease_until.is_(None),
                        BrokerAccount.refresh_lease_until < now,
                    ),
                ),
                {"refresh_lease_id": lease, "refresh_lease_until": now + _LEASE},
            )
            await db.commit()
            version = account.connection_version

        if not claimed:
            await asyncio.sleep(_LEASE_POLL)  # another worker is renewing, read its result
            continue
        try:
            return await _renew(user_id, access, refresh, version, lease)
        except ZebuTemporaryError:
            if usable:
                return access
            raise
    raise ZebuTemporaryError("token renewal is busy")


async def _renew(user_id, access: ZebuAccess, refresh: str, version: int, lease: str) -> ZebuAccess:
    mine = and_(
        _account_where(user_id),
        BrokerAccount.connection_version == version,
        BrokerAccount.refresh_lease_id == lease,
    )
    released = {"refresh_lease_id": None, "refresh_lease_until": None}
    try:
        tokens = await zebu_oauth.refresh_tokens(refresh)
    except ZebuInvalidGrant:
        async with database.async_session_factory() as db:
            await _require_reconnect(db, mine)
        raise ReconnectRequired("refresh token refused") from None
    except ZebuOAuthError as e:
        async with database.async_session_factory() as db:
            await _update(db, BrokerAccount, mine, released)
            await db.commit()
        raise ZebuTemporaryError("token renewal failed") from e

    values = {
        **released,
        "access_token_enc": encrypt_token(tokens.access_token),
        "token_expiry": tokens.expires_at,
        "last_used_at": _now(),
    }
    if tokens.refresh_token:  # the documented reply has none: then the old one stays
        values["refresh_token_enc"] = encrypt_token(tokens.refresh_token)
    async with database.async_session_factory() as db:
        saved = await _update(db, BrokerAccount, mine, values)
        await db.commit()
    if not saved:
        await _revoke_if_unlinked(user_id, tokens.access_token, access.uid)
        raise ReconnectRequired("disconnected during renewal")
    return ZebuAccess(uid=access.uid, actid=access.actid, token=tokens.access_token)


async def _require_reconnect(db: AsyncSession, where) -> None:
    """Forget the tokens but remember the account. An attempt in progress stays valid."""
    await _update(db, BrokerAccount, where, _WIPED_SESSION)
    await db.commit()


# ── Disconnect, legacy data, status ─────────────────────────────────


async def forget(db: AsyncSession, user_id) -> Optional[ZebuAccess]:
    """Wipe the connection without committing. Returns the access it had, if any."""
    await _supersede(db, user_id)
    account = await _account(db, user_id)
    old = None
    if _is_oauth(account) and account.access_token_enc:
        try:
            extra = decrypt_json(account.extra_data_enc)
            if extra.get("auth") == _MARKER["auth"]:
                old = ZebuAccess(extra["uid"], extra["actid"], decrypt_token(account.access_token_enc))
        except Exception:
            pass
    await _update(
        db,
        BrokerAccount,
        _account_where(user_id),
        {**WIPED_CONNECTION, "connection_version": BrokerAccount.connection_version + 1},
    )
    return old


async def disconnect(db: AsyncSession, user_id) -> Optional[ZebuAccess]:
    """
    End the connection locally, ahead of any callback or refresh still running. Returns
    the old access so the caller can stop the feed, then ask Zebu to invalidate the token.
    """
    old = await forget(db, user_id)
    await db.commit()
    return old


def legacy_row():
    """SQL condition for Zebu rows that did not come from OAuth and still hold data."""
    return and_(
        BrokerAccount.broker == BROKER,
        or_(
            BrokerAccount.auth_method.is_(None),
            BrokerAccount.auth_method.notin_((OAUTH, LEGACY_CLEARED)),
        ),
        or_(
            BrokerAccount.credentials_enc.isnot(None),
            BrokerAccount.access_token_enc.isnot(None),
            BrokerAccount.refresh_token_enc.isnot(None),
            BrokerAccount.extra_data_enc.isnot(None),
            BrokerAccount.broker_user_id.isnot(None),
        ),
    )


LEGACY_CLEARED_VALUES = {**WIPED_CONNECTION, "auth_method": LEGACY_CLEARED}


async def remove_legacy_data(db: AsyncSession, user_id) -> bool:
    """Delete what the old password login saved for this user. OAuth sessions are untouched."""
    removed = await _update(
        db, BrokerAccount, and_(BrokerAccount.user_id == user_id, legacy_row()), LEGACY_CLEARED_VALUES
    )
    await db.commit()
    return removed


async def status(db: AsyncSession, user_id) -> dict:
    """Connection state from the database. The caller adds the health of the live feed."""
    account = await _account(db, user_id)
    available = zebu_oauth.is_available()
    state, reason = "disconnected", None
    legacy_data = bool(
        account
        and account.auth_method != OAUTH
        and (account.credentials_enc or account.access_token_enc or account.broker_user_id)
    )
    if account is None:
        pass
    elif _is_linked(account):
        expiry = _aware(account.token_expiry)
        if expiry is None or expiry > _now():
            state = "connected"
        elif account.refresh_token_enc:
            state = "temporarily_unavailable"  # renewal has not succeeded yet
        else:
            state, reason = "reconnect_required", "expired"
    elif _is_oauth(account) and account.broker_user_id:
        state, reason = "reconnect_required", "expired"
    elif account.auth_method == LEGACY_CLEARED or legacy_data:
        state, reason = "reconnect_required", "upgrade"

    return {
        "broker": BROKER,
        "available": available,
        "legacy_data": legacy_data,
        "state": state if available else "unavailable",
        "reason": reason,
        "connected": available and state in ("connected", "temporarily_unavailable"),
        "is_expired": state == "reconnect_required",
        "broker_user_id": mask_account(account.broker_user_id) if _is_oauth(account) else None,
        "connected_at": (
            account.connected_at.isoformat() if _is_linked(account) and account.connected_at else None
        ),
        "token_expiry": None,
    }
