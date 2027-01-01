"""
Broker Session Manager — Per-user MarketProvider registry.

Architecture:
    - Each authenticated user gets their OWN provider instance.
    - Providers are created ONLY after successful broker OAuth.
    - Supports Zebu, Alice Blue, and Zerodha.
    - No global provider at app startup.
    - Zebu sessions are private: a Zebu token only ever serves its own user. Others can
      see prices that were already streamed, through StreamedQuotes, never the session.

Lifecycle:
    1. User completes broker OAuth → routes/broker.py calls
       manager.create_session(user_id)
    2. Session manager decrypts the token, creates the correct provider,
       starts it, auto-subscribes popular symbols.
    3. Routes call manager.get_session(user_id) to fetch quotes.
    4. Workers call manager.get_any_session() for background tasks.
    5. User disconnects → manager.destroy_session(user_id).
    6. Health loop monitors all sessions for token expiry.
"""

import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select, and_

from core.request_user import current_user_id
from database import connection as database
from models.broker import BrokerAccount
from services import zebu_connection
from services.broker_crypto import decrypt_token, decrypt_json
from services.zebu_oauth import ZebuNotAvailable, ZebuOAuthError

logger = logging.getLogger(__name__)

MASTER_SESSION_ID = "__master__"


SUPPORTED_BROKERS = ("zebu", "aliceblue", "zerodha")


def _is_private(provider) -> bool:
    return getattr(provider, "private_session", False) is True


class StreamedQuotes:
    """
    Read-only view of prices that private sessions have already received.

    Used by background work such as the price sweep and simulated order matching. It
    makes no broker call, so nobody's token is used on someone else's behalf.
    """

    def __init__(self, providers: list):
        self._providers = providers

    async def get_quote(self, symbol: str) -> Optional[dict]:
        for provider in self._providers:
            quote = provider._price_cache.get(provider._fmt(symbol))
            if quote and not provider._is_quote_stale(quote):
                return quote
        return None

    async def get_batch_quotes(self, symbols: list[str]) -> dict[str, dict]:
        quotes = {}
        for symbol in symbols:
            quote = await self.get_quote(symbol)
            if quote:
                quotes[quote["symbol"]] = quote
        return quotes

    async def get_rest_quote(self, symbol: str) -> Optional[dict]:
        return None

    async def get_historical_data(self, symbol: str, period: str = "1mo", interval: str = "1d") -> list:
        return []

    async def _rest_post(self, route: str, payload: dict):
        return None

    async def subscribe(self, symbols: list[str]) -> None:
        return None

    async def health(self):
        reports = [await p.health() for p in self._providers]
        return next((r for r in reports if r.status.value == "connected"), reports[0])


class BrokerSessionManager:
    """Per-user MarketProvider registry — supports Zebu, Alice Blue, and Zerodha."""

    def __init__(self):
        # str(user_id) → provider
        self._sessions: dict[str, object] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._health_task: Optional[asyncio.Task] = None
        self._background: set[asyncio.Task] = set()
        self._running = False

    def _lock(self, user_id: str) -> asyncio.Lock:
        return self._locks.setdefault(user_id, asyncio.Lock())

    # ── Session CRUD ────────────────────────────────────────────────

    async def create_session(self, user_id) -> bool:
        """
        Start a provider from the user's stored broker link, replacing any running one.

        Returns True if the session was created successfully.
        """
        user_id = str(user_id)
        async with self._lock(user_id):
            await self._stop_session(user_id)

            creds = await self._load_credentials(user_id)
            if not creds:
                logger.warning(f"No active broker credentials for user {user_id[:8]}...")
                return False

            provider = await self._create_provider(creds)
            if not provider:
                return False

            await provider.start()
            self._sessions[user_id] = provider

        await self._auto_subscribe(provider, user_id)
        logger.info(
            f"Broker session CREATED for user {user_id[:8]}... "
            f"(total sessions: {len(self._sessions)})"
        )
        return True

    def get_session(self, user_id) -> Optional[object]:
        """Return the user's own provider, or None if not connected."""
        return self._sessions.get(str(user_id))

    def get_any_session(self) -> Optional[object]:
        """
        Return a provider this caller may use.

        The signed-in user's own private session counts. Another user's does not, and
        background work has no user, so it uses get_market_source() instead.
        """
        master = self._sessions.get(MASTER_SESSION_ID)
        if master is not None:
            return master

        own = self._sessions.get(current_user_id.get() or "")
        if own is not None:
            return own
        return next((p for p in self._sessions.values() if p and not _is_private(p)), None)

    def get_market_source(self) -> Optional[object]:
        """A usable provider, else prices already streamed by private sessions, else None."""
        provider = self.get_any_session()
        if provider is not None:
            return provider
        private = [p for p in self._sessions.values() if _is_private(p)]
        return StreamedQuotes(private) if private else None

    def get_all_sessions(self) -> dict[str, object]:
        """Return all active sessions."""
        return dict(self._sessions)

    async def destroy_session(self, user_id, *, only=None) -> bool:
        """Stop and remove a user's provider. With `only`, just if it is that provider."""
        user_id = str(user_id)
        async with self._lock(user_id):
            if only is not None and self._sessions.get(user_id) is not only:
                return False
            return await self._stop_session(user_id)

    async def _stop_session(self, user_id: str) -> bool:
        provider = self._sessions.pop(user_id, None)
        if not provider:
            return False
        try:
            await provider.stop()
        except Exception as e:
            logger.error(f"Error stopping provider for user {user_id[:8]}...: {e}")
        logger.info(
            f"Broker session DESTROYED for user {user_id[:8]}... "
            f"(remaining: {len(self._sessions)})"
        )
        return True

    async def destroy_zebu_session(self, user_id) -> bool:
        """Stop the user's Zebu feed. A session with another broker keeps running."""
        provider = self.get_session(user_id)
        if not _is_private(provider):
            return False
        return await self.destroy_session(user_id, only=provider)

    def register_session(self, user_id: str, provider) -> None:
        """Register a provider that is already authenticated, such as a master session."""
        self._sessions[str(user_id)] = provider

    def has_session(self, user_id) -> bool:
        """Check if user has an active provider session."""
        return str(user_id) in self._sessions

    def session_count(self) -> int:
        """Number of active sessions."""
        return len(self._sessions)

    def _is_token_expired(self, token_expiry: Optional[datetime]) -> bool:
        if not token_expiry:
            return False

        if token_expiry.tzinfo is None:
            token_expiry = token_expiry.replace(tzinfo=timezone.utc)

        return token_expiry < datetime.now(timezone.utc)

    # ── Startup: restore sessions from DB ───────────────────────────

    async def restore_sessions(self) -> int:
        """
        Called during app startup. Scans broker_accounts for any active
        tokens across all supported brokers and creates sessions for them.

        Returns number of sessions restored.
        """
        session = database.async_session_factory()
        try:
            result = await session.execute(
                select(BrokerAccount).where(
                    and_(
                        BrokerAccount.broker.in_(SUPPORTED_BROKERS),
                        BrokerAccount.is_active == True,  # noqa: E712
                        BrokerAccount.access_token_enc.isnot(None),
                    )
                )
            )
            accounts = result.scalars().all()

            # Deduplicate: only restore one session per user_id (first active found)
            seen_users: set[str] = set()
            restored = 0
            for account in accounts:
                if account.user_id in seen_users:
                    continue
                # An expired Zebu token may still be renewable
                if account.broker != zebu_connection.BROKER and self._is_token_expired(
                    account.token_expiry
                ):
                    continue
                seen_users.add(account.user_id)
                try:
                    created = await self.create_session(account.user_id)
                    if created:
                        restored += 1
                except Exception as e:
                    logger.error(
                        f"Failed to restore session for user "
                        f"{str(account.user_id)[:8]}...: {e}"
                    )

            logger.info(f"Restored {restored} broker sessions from DB")
            return restored
        finally:
            await session.close()

    # ── Health monitoring ───────────────────────────────────────────

    async def start_health_check(self, interval: float = 300.0) -> None:
        """Start periodic health check for all sessions."""
        self._running = True
        self._health_task = asyncio.create_task(self._health_loop(interval))

    async def stop(self) -> None:
        """Stop all sessions and the health loop."""
        self._running = False
        if self._health_task and not self._health_task.done():
            self._health_task.cancel()

        for user_id in list(self._sessions.keys()):
            await self.destroy_session(user_id)

    async def check_zebu_sessions(self, interval: float) -> None:
        """Renew Zebu tokens before the next check and bring back sessions that dropped."""
        async with database.async_session_factory() as db:
            await zebu_connection.purge_expired(db)
            await db.commit()
            linked = await db.scalars(
                select(BrokerAccount.user_id).where(
                    BrokerAccount.broker == zebu_connection.BROKER,
                    BrokerAccount.auth_method == zebu_connection.OAUTH,
                    BrokerAccount.is_active.is_(True),
                )
            )
            user_ids = {str(u) for u in linked}
        user_ids |= {u for u, p in self._sessions.items() if _is_private(p)}

        renew_within = timedelta(seconds=interval) + zebu_connection.CLOCK_SKEW
        for user_id in user_ids:
            provider = self.get_session(user_id)
            try:
                access = await zebu_connection.get_access(user_id, renew_within=renew_within)
            except (zebu_connection.ReconnectRequired, ZebuNotAvailable):
                await self.destroy_zebu_session(user_id)
                continue
            except ZebuOAuthError as e:
                logger.warning(f"Zebu token renewal for user {user_id[:8]}... delayed: {e.code}")
                continue
            except Exception as e:
                logger.error(f"Zebu check failed for user {user_id[:8]}...: {type(e).__name__}")
                continue
            if provider is None:
                await self.create_session(user_id)
            elif _is_private(provider) and self.get_session(user_id) is provider:
                await provider.update_token(access.token)

    async def _health_loop(self, interval: float) -> None:
        """Periodically verify all active tokens are still valid."""
        try:
            while self._running:
                await asyncio.sleep(interval)
                for user_id in list(self._sessions.keys()):
                    if user_id == MASTER_SESSION_ID or _is_private(
                        self._sessions.get(user_id)
                    ):
                        continue
                    try:
                        await self._check_session_health(user_id)
                    except Exception as e:
                        logger.error(
                            f"Health check failed for user {str(user_id)[:8]}...: {e}"
                        )
                try:
                    await self.check_zebu_sessions(interval)
                except Exception as e:
                    logger.error(f"Zebu session check failed: {type(e).__name__}")
        except asyncio.CancelledError:
            return

    async def _check_session_health(self, user_id: str) -> None:
        """Check if a single user's active broker token is still valid."""
        session = database.async_session_factory()
        try:
            result = await session.execute(
                select(BrokerAccount).where(
                    and_(
                        BrokerAccount.user_id == uuid.UUID(str(user_id)),
                        BrokerAccount.broker.in_(SUPPORTED_BROKERS),
                        BrokerAccount.is_active == True,  # noqa: E712
                    )
                )
            )
            account = result.scalar_one_or_none()

            if not account:
                logger.warning(
                    f"Broker account disappeared for user {str(user_id)[:8]}..., "
                    "destroying session"
                )
                await self.destroy_session(user_id)
                return

            if self._is_token_expired(account.token_expiry):
                logger.warning(
                    f"Token expired for user {str(user_id)[:8]}..., destroying session"
                )
                account.is_active = False
                await session.commit()
                await self.destroy_session(user_id)
        finally:
            await session.close()

    # ── Internal helpers ────────────────────────────────────────────

    async def _load_credentials(self, user_id: str) -> Optional[dict]:
        """
        Load and decrypt broker credentials for a user.

        Tries each supported broker in priority order and returns the
        first active, non-expired account found.
        """
        session = database.async_session_factory()
        try:
            result = await session.execute(
                select(BrokerAccount).where(
                    and_(
                        BrokerAccount.user_id == uuid.UUID(str(user_id)),
                        BrokerAccount.broker.in_(SUPPORTED_BROKERS),
                        BrokerAccount.is_active == True,  # noqa: E712
                        BrokerAccount.access_token_enc.isnot(None),
                    )
                )
                .order_by(BrokerAccount.last_used_at.desc())
            )
            accounts = result.scalars().all()
            
            account = None
            for acc in accounts:
                if acc.broker == zebu_connection.BROKER:
                    usable = acc.auth_method == zebu_connection.OAUTH  # may be renewable
                else:
                    usable = not self._is_token_expired(acc.token_expiry)
                if usable:
                    account = acc
                    break

            if not account:
                return None
            if account.broker == zebu_connection.BROKER:
                return await self._load_zebu_credentials(str(user_id))

            session_token = decrypt_token(account.access_token_enc)
            extra = (
                decrypt_json(account.extra_data_enc) if account.extra_data_enc else {}
            )
            return {
                "alphasync_user_id": account.user_id,
                "broker": account.broker,
                "user_id": extra.get("uid", account.broker_user_id),
                "session_token": session_token,
                "broker_user_id": account.broker_user_id,
                "api_key": extra.get("api_key", ""),
            }
        except Exception as e:
            logger.error(
                f"Failed to load credentials for user {str(user_id)[:8]}...: {e}"
            )
            return None
        finally:
            await session.close()

    async def _load_zebu_credentials(self, user_id: str) -> Optional[dict]:
        try:
            access = await zebu_connection.get_access(user_id)
        except ZebuOAuthError as e:
            logger.warning(f"Zebu session for user {user_id[:8]}... not started: {e.code}")
            return None

        async def renew(rejected: str) -> Optional[str]:
            provider = self.get_session(user_id)
            try:
                return (
                    await zebu_connection.get_access(user_id, rejected_token=rejected)
                ).token
            except zebu_connection.ReconnectRequired:
                # The provider is asking from its own task, so stop it from another one.
                if _is_private(provider):
                    task = asyncio.create_task(self.destroy_session(user_id, only=provider))
                    self._background.add(task)
                    task.add_done_callback(self._background.discard)
                return None
            except ZebuOAuthError:
                return None

        return {
            "alphasync_user_id": user_id,
            "broker": zebu_connection.BROKER,
            "user_id": access.uid,
            "broker_user_id": access.actid,
            "session_token": access.token,
            "renew_token": renew,
        }

    async def _create_provider(self, creds: dict) -> Optional[object]:
        """Create a provider instance from credentials — dispatches on broker type."""
        try:
            from providers.factory import create_provider
            provider = await create_provider(
                broker=creds["broker"],
                user_id=creds["alphasync_user_id"],
                creds=creds,
            )
            return provider
        except Exception as e:
            logger.error(f"Failed to create provider: {e}")
            return None

    async def _own_symbols(self, user_id: str) -> set[str]:
        """What this user follows, so their own feed covers it after a (re)start."""
        from models.order import Order
        from models.portfolio import Holding, Portfolio
        from models.watchlist import Watchlist, WatchlistItem
        from websocket.manager import manager

        symbols = manager.symbols_for_user(user_id)
        owner = uuid.UUID(user_id)
        async with database.async_session_factory() as db:
            for query in (
                select(WatchlistItem.symbol).join(Watchlist).where(Watchlist.user_id == owner),
                select(Holding.symbol).join(Portfolio).where(Portfolio.user_id == owner),
                select(Order.symbol).where(
                    Order.user_id == owner, Order.status.in_(("OPEN", "PENDING"))
                ),
            ):
                symbols.update(s for s in await db.scalars(query) if s)
        return symbols

    async def _auto_subscribe(self, provider, user_id: str) -> None:
        """Subscribe popular symbols on a newly created provider."""
        from services.market_data import (
            POPULAR_INDIAN_STOCKS,
            INDIAN_INDICES,
            POPULAR_COMMODITIES,
        )

        symbols = (
            [s["symbol"] for s in POPULAR_INDIAN_STOCKS]
            + [i["symbol"] for i in INDIAN_INDICES]
            + [c["symbol"] for c in POPULAR_COMMODITIES]
        )
        try:
            if _is_private(provider):
                symbols = list({*symbols, *await self._own_symbols(user_id)})
            await provider.subscribe(symbols)
            logger.info(f"Auto-subscribed {len(symbols)} symbols on new session")
        except Exception as e:
            logger.error(f"Auto-subscribe failed: {e}")

    # ── Status ──────────────────────────────────────────────────────

    def get_status(self) -> dict:
        """Return session manager status for health endpoint."""
        return {
            "active_sessions": len(self._sessions),
            "user_ids": [str(uid)[:8] + "..." for uid in self._sessions.keys()],
            "running": self._running,
        }


# ── Module-level singleton ──────────────────────────────────────────
broker_session_manager = BrokerSessionManager()
