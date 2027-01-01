"""
Broker Routes — connect / callback / disconnect / status.

Zebu (OAuth only, see services/zebu_connection.py):
    GET    /api/broker/zebu/connect         → Start a sign-in, returns the MYNT URL
    GET    /api/broker/zebu/callback        → Where MYNT sends the browser back
    POST   /api/broker/zebu/complete        → Signed-in user finishes the sign-in
    POST   /api/broker/zebu/cancel          → Abandon the sign-in in progress
    POST   /api/broker/zebu/refresh         → Renew the session now
    DELETE /api/broker/zebu/disconnect      → End the connection
    DELETE /api/broker/zebu/credentials     → Delete what the old password login saved

Alice Blue and Zerodha:
    GET    /api/broker/{broker}/connect     → Redirect URL
    POST   /api/broker/{broker}/callback    → Exchange the returned code
    DELETE /api/broker/{broker}/disconnect  → Revoke the connection

    GET    /api/broker/status               → Connection status (any broker)
    GET    /api/broker/all-status           → Status for all 3 brokers
"""

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession
from pydantic import BaseModel
from typing import Literal, Optional
from urllib.parse import urlencode
import logging

from database.connection import get_db
from routes.auth import get_current_user
from models.user import User
from services import zebu_connection, zebu_oauth
from services.broker_auth import broker_auth_service
from services.broker_session import broker_session_manager

router = APIRouter(prefix="/api/broker", tags=["Broker"])
logger = logging.getLogger(__name__)

import httpx

_cached_server_ip = None

async def _get_cached_server_ip():
    global _cached_server_ip
    if _cached_server_ip is not None:
        return _cached_server_ip
    try:
        async with httpx.AsyncClient() as client:
            res = await client.get("https://api.ipify.org", timeout=2.0)
            if res.status_code == 200:
                _cached_server_ip = res.text.strip()
                return _cached_server_ip
    except Exception as e:
        logger.warning(f"Could not resolve server IP dynamically: {e}")
    return None


# ── Schemas ─────────────────────────────────────────────────────────


class ZebuCompleteRequest(BaseModel):
    confirm_account_change: bool = False


class AliceBluCallbackRequest(BaseModel):
    auth_code: str
    state: Optional[str] = ""
    broker_user_id: Optional[str] = ""


class ZerodhaCallbackRequest(BaseModel):
    request_token: str
    state: str


class SaveCredentialsRequest(BaseModel):
    api_key: Optional[str] = ""
    api_secret: Optional[str] = ""
    vendor_code: Optional[str] = ""
    client_id: Optional[str] = ""
    display_name: Optional[str] = ""
    # Optional — when supplied together with totp_secret (Alice Blue), enables
    # fully headless daily session refresh with zero browser interaction. Left
    # blank, Refresh falls back to a one-click OAuth re-redirect.
    trading_password: Optional[str] = ""
    totp_secret: Optional[str] = ""
    # Alice Blue: not used by the ANT API for manual orders — stored for
    # parity/future use only.
    algo_id: Optional[str] = ""


# ── Zebu ─────────────────────────────────────────────────────────────

_ZEBU_COOKIE = "pt_zebu_oauth"
_ZEBU_COOKIE_PATH = "/api/broker/zebu"
_PRIVATE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}

# code → (HTTP status, message for the user)
_ZEBU_ERRORS = {
    "unavailable": (503, "Zebu is not available right now."),
    "temporarily_unavailable": (503, "Zebu is not responding. Please try again shortly."),
    "in_progress": (409, "This sign-in is already being completed."),
    "expired": (409, "This sign-in has expired. Please start again."),
    "superseded": (409, "This sign-in was replaced by a newer one or a disconnect."),
    "user_changed": (409, "A different PaperTrade user started this sign-in."),
    "rejected": (409, "MYNT did not accept this sign-in. Please start again."),
    "reconnect_required": (409, "Please sign in to Zebu again."),
    "identity_unverified": (502, "Zebu did not confirm which account was used, so nothing was linked."),
    "unexpected_response": (502, "Zebu sent an unexpected answer, so nothing was linked."),
}


def _zebu_error(code: str) -> JSONResponse:
    status, message = _ZEBU_ERRORS.get(code, (502, "Zebu sign-in failed. Please try again."))
    return JSONResponse({"detail": message, "code": code}, status_code=status, headers=_PRIVATE)


def _clear_zebu_cookie(response: Response) -> Response:
    response.delete_cookie(_ZEBU_COOKIE, path=_ZEBU_COOKIE_PATH)
    return response


async def _zebu_status(db: AsyncSession, user_id) -> dict:
    """Stored connection state plus the health of the live feed, kept separate."""
    status = await zebu_connection.status(db, user_id)
    status["feed"] = None
    if status["connected"]:
        provider = broker_session_manager.get_session(user_id)
        status["feed"] = getattr(provider, "feed_state", "unavailable")
    return status


async def _broker_status(db: AsyncSession, user_id, broker: str) -> dict:
    if broker == zebu_connection.BROKER:
        return await _zebu_status(db, user_id)
    return await broker_auth_service.get_status(db=db, user_id=user_id, broker=broker)


@router.get("/zebu/connect")
async def zebu_connect(
    return_to: Literal["onboarding", "brokers"] = Query(default="brokers"),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Start a Zebu sign-in. Any earlier unfinished one stops working."""
    try:
        redirect_url, browser_secret = await zebu_connection.start(db, user.id, return_to)
        secure = zebu_oauth.get_config().secure_cookie
    except zebu_oauth.ZebuOAuthError as e:
        return _zebu_error(e.code)
    response = JSONResponse({"redirect_url": redirect_url}, headers=_PRIVATE)
    response.set_cookie(
        _ZEBU_COOKIE,
        browser_secret,
        max_age=int(zebu_connection.ATTEMPT_TTL.total_seconds()),
        path=_ZEBU_COOKIE_PATH,
        httponly=True,
        secure=secure,
        samesite="lax",
    )
    return response


@router.get("/zebu/callback")
async def zebu_callback(request: Request, db: AsyncSession = Depends(get_db)):
    """
    MYNT's browser redirect. Keeps the code on the server and moves the browser to a
    clean page. It never reports success: the signed-in user still has to complete.
    """
    query = request.query_params
    try:
        result, target = await zebu_connection.receive_callback(
            db,
            state=query.get("state", ""),
            code=query.get("code", ""),
            denied="error" in query,
            browser=request.cookies.get(_ZEBU_COOKIE, ""),
        )
    except Exception as e:
        logger.error(f"Zebu callback could not be recorded: {type(e).__name__}")
        result, target = "failed", None
    params = {"result": result, **({"from": target} if target else {})}
    return RedirectResponse(
        f"/broker/zebu/return?{urlencode(params)}", status_code=303, headers=_PRIVATE
    )


@router.post("/zebu/complete")
async def zebu_complete(
    body: ZebuCompleteRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Exchange the code and link the account, for the same user and browser."""
    user_id = user.id
    try:
        result = await zebu_connection.complete(
            db,
            user_id,
            request.cookies.get(_ZEBU_COOKIE, ""),
            confirm_change=body.confirm_account_change,
        )
    except zebu_oauth.ZebuOAuthError as e:
        # While another tab is finishing, the cookie is still needed.
        response = _zebu_error(e.code)
        return response if e.code == "in_progress" else _clear_zebu_cookie(response)
    if result["result"] != "connected":
        return JSONResponse(result, headers=_PRIVATE)
    if result.pop("new_link") or not broker_session_manager.has_session(user_id):
        await broker_session_manager.create_session(user_id=user_id)
    return JSONResponse({**result, "status": await _zebu_status(db, user_id)}, headers=_PRIVATE)


@router.post("/zebu/cancel")
async def zebu_cancel(
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Abandon the sign-in in progress. An existing connection is kept."""
    try:
        await zebu_connection.cancel(db, user.id, request.cookies.get(_ZEBU_COOKIE, ""))
    except zebu_connection.AttemptError:
        pass  # nothing left to cancel
    return _clear_zebu_cookie(JSONResponse({"success": True}, headers=_PRIVATE))


@router.post("/zebu/refresh")
async def zebu_refresh(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Make sure the session works, renewing the token if it is about to end."""
    user_id = user.id
    try:
        access = await zebu_connection.get_access(user_id)
    except zebu_oauth.ZebuOAuthError as e:
        if e.code == "reconnect_required":
            await broker_session_manager.destroy_zebu_session(user_id)
        return _zebu_error(e.code)
    provider = broker_session_manager.get_session(user_id)
    if getattr(provider, "private_session", False):
        await provider.update_token(access.token)
    else:
        await broker_session_manager.create_session(user_id=user_id)
    return {"success": True, "broker": "zebu", "status": await _zebu_status(db, user_id)}


@router.delete("/zebu/disconnect")
async def zebu_disconnect(
    background: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """End the connection: stop the feed, delete the tokens, tell Zebu. Safe to repeat."""
    user_id = user.id
    old = await zebu_connection.disconnect(db, user_id)
    await broker_session_manager.destroy_zebu_session(user_id)
    if old:
        background.add_task(zebu_oauth.logout, old.token, old.uid)
    return {"success": True, "message": "Zebu disconnected"}


def _zebu_login_removed():
    raise HTTPException(
        status_code=410,
        detail="This Zebu login has been removed. Reload PaperTrade and choose Continue with Zebu.",
    )


# Pages loaded before the switch may still call these. None of them reads the request
# body, so a password sent by an old page is never parsed, stored or logged.
for _path in ("/zebu/callback", "/zebu/login", "/zebu/manual-token", "/zebu/credentials"):
    router.add_api_route(
        _path, _zebu_login_removed, methods=["POST"], status_code=410, include_in_schema=False
    )


@router.get("/zebu/credentials")
async def zebu_credentials_status(user: User = Depends(get_current_user)):
    """PaperTrade never stores Zebu credentials."""
    return {"configured": False, "broker": "zebu"}


@router.delete("/zebu/credentials")
async def zebu_delete_legacy_data(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Delete what the old password login saved. An OAuth connection is not touched."""
    return {
        "success": True,
        "broker": "zebu",
        "cleared": await zebu_connection.remove_legacy_data(db, user.id),
    }


# ── Alice Blue ────────────────────────────────────────────────────────


@router.get("/aliceblue/connect")
async def aliceblue_connect(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Generate Alice Blue OAuth redirect URL."""
    try:
        return await broker_auth_service.generate_connect_url(db=db, user_id=user.id, broker="aliceblue")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/aliceblue/callback")
async def aliceblue_callback(
    body: AliceBluCallbackRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Exchange Alice Blue OAuth auth code for access token and activate session."""
    try:
        result = await broker_auth_service.handle_callback(
            db=db,
            broker="aliceblue",
            auth_code=body.auth_code,
            state=body.state or "",
            broker_user_id=body.broker_user_id or "",
            fallback_user_id=str(user.id),
        )
        if result.get("success"):
            await db.commit()
            await broker_session_manager.create_session(user_id=user.id)
        return result
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/aliceblue/disconnect")
async def aliceblue_disconnect(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Disconnect Alice Blue broker account."""
    disconnected = await broker_auth_service.disconnect(db=db, user_id=user.id, broker="aliceblue")
    if not disconnected:
        raise HTTPException(status_code=404, detail="No Alice Blue connection found")
    await db.commit()
    await broker_session_manager.destroy_session(user_id=user.id)
    return {"success": True, "message": "Alice Blue disconnected"}


# ── Zerodha ───────────────────────────────────────────────────────────


@router.get("/zerodha/connect")
async def zerodha_connect(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Generate Zerodha Kite OAuth redirect URL."""
    try:
        return await broker_auth_service.generate_connect_url(db=db, user_id=user.id, broker="zerodha")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/zerodha/callback")
async def zerodha_callback(
    body: ZerodhaCallbackRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Exchange Zerodha request_token for access_token.

    Zerodha sends back a request_token (not OAuth auth_code) via redirect.
    We exchange it with api_key + api_secret to get the actual access_token.
    """
    try:
        result = await broker_auth_service.handle_callback(
            db=db,
            broker="zerodha",
            auth_code=body.request_token,
            state=body.state,
            request_token=body.request_token,
        )
        if result.get("success"):
            await db.commit()
            await broker_session_manager.create_session(user_id=user.id)
        return result
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/zerodha/disconnect")
async def zerodha_disconnect(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Disconnect Zerodha broker account."""
    disconnected = await broker_auth_service.disconnect(db=db, user_id=user.id, broker="zerodha")
    if not disconnected:
        raise HTTPException(status_code=404, detail="No Zerodha connection found")
    await db.commit()
    await broker_session_manager.destroy_session(user_id=user.id)
    return {"success": True, "message": "Zerodha disconnected"}


# ── App credentials (per-user API key/secret, encrypted) ──────────────


_VALID_BROKERS = ("zebu", "aliceblue", "zerodha")


def _validate_broker(broker: str) -> str:
    broker = (broker or "").lower().strip()
    if broker not in _VALID_BROKERS:
        raise HTTPException(status_code=400, detail=f"Unsupported broker: {broker}")
    return broker


@router.post("/{broker}/credentials")
async def save_broker_credentials(
    broker: str,
    body: SaveCredentialsRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Save (or update) the user's own app credentials for a broker.

    Alice Blue / Zerodha: api_key + api_secret (their own registered app).
    """
    broker = _validate_broker(broker)
    fields = {
        "api_key": body.api_key or "",
        "api_secret": body.api_secret or "",
        "vendor_code": body.vendor_code or "",
        "client_id": body.client_id or "",
        "display_name": body.display_name or "",
        "trading_password": body.trading_password or "",
        "totp_secret": body.totp_secret or "",
        "algo_id": body.algo_id or "",
    }
    try:
        result = await broker_auth_service.save_credentials(
            db=db, user_id=user.id, broker=broker, fields=fields
        )
        await db.commit()
        return result
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/{broker}/credentials")
async def get_broker_credentials_status(
    broker: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Return whether app credentials are saved for a broker (masked preview only)."""
    broker = _validate_broker(broker)
    return await broker_auth_service.get_credentials_status(db=db, user_id=user.id, broker=broker)


@router.delete("/{broker}/credentials")
async def clear_broker_credentials(
    broker: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Remove saved broker app credentials (session tokens too). User accounts are untouched."""
    broker = _validate_broker(broker)
    cleared = await broker_auth_service.clear_saved_credentials(
        db=db, user_id=user.id, broker=broker
    )
    await db.commit()
    await broker_session_manager.destroy_session(user_id=user.id)
    return {
        "success": True,
        "cleared": cleared,
        "broker": broker,
        "message": "Saved broker credentials cleared. Enter fresh credentials to connect.",
    }


# ── Status ────────────────────────────────────────────────────────────


@router.get("/status")
async def broker_status(
    broker: str = Query(default="zebu"),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Return connection status for a specific broker."""
    return await _broker_status(db, user.id, _validate_broker(broker))


@router.get("/all-status")
async def broker_all_status(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Return connection status for all 3 brokers and whether at least one is active."""
    statuses = {}
    any_connected = False
    for broker in ("zebu", "aliceblue", "zerodha"):
        s = await _broker_status(db, user.id, broker)
        statuses[broker] = s
        if s.get("connected"):
            any_connected = True
    server_ip = await _get_cached_server_ip()
    return {
        "any_connected": any_connected,
        "brokers": statuses,
        "server_ip": server_ip,
    }


@router.post("/{broker}/refresh")
async def refresh_broker_session(
    broker: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Refresh a broker session for the day.

    Zero-click when the user saved a trading password and TOTP secret
    (Alice Blue) at connect time — re-authenticates headlessly
    server-side. Otherwise returns a one-click OAuth redirect URL.
    """
    broker = _validate_broker(broker)
    try:
        result = await broker_auth_service.refresh_session(db=db, user_id=user.id, broker=broker)
        if result.get("success"):
            await db.commit()
            await broker_session_manager.create_session(user_id=user.id)
        return result
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ── Deprecated: master-status ─────────────────────────────────────────


@router.get("/master-status")
async def broker_master_status():
    """Deprecated — master session is disabled. Each user connects their own broker."""
    return {
        "connected": False,
        "error": "Master session disabled. Users must connect their own broker account.",
        "details": {"configured": False, "user_id": None, "missing": []},
    }
