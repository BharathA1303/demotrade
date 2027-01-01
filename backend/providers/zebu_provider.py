"""
ZebuProvider — market data for one user, over their own Zebu OAuth session.

    - REST calls follow the documented OAuth encoding: `jData` only, text/plain,
      `Authorization: Bearer <access token>`, documented routes only
    - The WebSocket logs in with `susertoken` and counts as live only after Zebu's
      "ck" acknowledgement
    - One task owns the socket: connect, log in, resubscribe, read, back off, repeat
    - Ticks are normalised to the canonical quote format, cached and broadcast

MARKET DATA ONLY. No order, funds or holdings call is possible through this class.
See ZEBU_BROKER.md for what Zebu has and has not documented.
"""

import asyncio
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable, Optional, Sequence
from urllib.parse import urlsplit

import websockets
from websockets.exceptions import ConnectionClosed

from providers.base import (
    MarketProvider,
    ProviderHealth,
    ProviderStatus,
)
from providers.symbol_mapper import (
    canonical_to_zebu,
    zebu_token_to_canonical,
    is_commodity_symbol,
    is_mcx_symbol,
    is_ncdex_symbol,
)
from services import zebu_oauth
from services.broker_safety import is_safe_websocket_message, validate_api_call

logger = logging.getLogger(__name__)

# Market data routes documented for OAuth tokens. SearchScrip is not among them.
_REST_ROUTES = frozenset(
    {
        "/GetQuotes",
        "/TPSeries",
        "/EODChartData",
        "/GetIndexList",
        "/GetOptionChain",
        "/GetLinkedScrips",
    }
)
# EODChartData is the one documented request without a uid.
_ROUTES_WITHOUT_UID = frozenset({"/EODChartData"})


class _SocketRejected(Exception):
    """Zebu did not acknowledge the socket login."""


class ZebuProvider(MarketProvider):
    """Market data provider bound to a single user's Zebu access token."""

    # This session belongs to one user and must never serve another user's request.
    private_session = True

    RECONNECT_BASE_DELAY = 1.0  # seconds
    RECONNECT_MAX_DELAY = 60.0
    FAILURES_BEFORE_UNAVAILABLE = 3
    ACK_TIMEOUT = 10.0
    PING_INTERVAL = 30.0
    PING_TIMEOUT = 10.0
    RENEWAL_COOLDOWN = 300.0  # a token that was just renewed is not renewed again
    RENEWAL_RETRY = 30.0
    REST_CONCURRENCY = 5
    SOURCES = ("API", "WEB")  # MYNT's own OAuth page uses API, the socket docs say WEB
    HEARTBEAT_INTERVAL = 30.0

    QUOTE_STALE_SECONDS = 20.0

    def __init__(
        self,
        user_id: str,
        account_id: str,
        session_token: str,
        ws_urls: Sequence[str] = (),
        redis_client=None,
        renew_token: Optional[Callable[[str], Awaitable[Optional[str]]]] = None,
    ):
        self._user_id = user_id
        self._account_id = account_id
        self._session_token = session_token
        # Zebu publishes neither the address nor the `source` for OAuth tokens. Each
        # combination is tried in turn until Zebu acknowledges one, which is then kept.
        self._endpoints = [(url, source) for source in self.SOURCES for url in ws_urls]
        self._redis: Optional[object] = redis_client
        # Given the token Zebu refused, returns a new one or None.
        self._renew_token_cb = renew_token

        self._ws = None
        self._status = ProviderStatus.DISCONNECTED
        self._started_at: Optional[float] = None
        self._last_tick_at: Optional[float] = None
        self._reconnect_count = 0
        self._consecutive_failures = 0

        self._subscribed_symbols: set[str] = set()  # wanted and mapped to a token
        self._unresolved_symbols: set[str] = set()  # wanted, no token known yet
        self._price_cache: dict[str, dict] = {}

        self._stream_task: Optional[asyncio.Task] = None
        self._running = False
        self._renew_lock = asyncio.Lock()
        self._next_renewal_at = 0.0
        self._rest_slots = asyncio.Semaphore(self.REST_CONCURRENCY)

    # ── Lifecycle ───────────────────────────────────────────────────

    async def start(self) -> None:
        self._running = True
        self._started_at = time.time()
        if not self._endpoints:
            logger.info("Zebu live feed is off")
            return
        self._start_stream()

    async def stop(self) -> None:
        self._running = False
        await self._stop_stream()
        self._session_token = ""
        logger.info("ZebuProvider stopped")

    def _start_stream(self) -> None:
        self._status = ProviderStatus.CONNECTING
        self._stream_task = asyncio.create_task(self._stream())

    async def _stop_stream(self) -> None:
        task, self._stream_task = self._stream_task, None
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._status = ProviderStatus.DISCONNECTED

    @property
    def session_token(self) -> str:
        return self._session_token

    async def update_token(self, session_token: str) -> None:
        """Switch to a renewed token and log the socket in again with it."""
        if session_token == self._session_token:
            return
        self._session_token = session_token
        if self._running and self._endpoints:
            await self._stop_stream()
            self._consecutive_failures = 0
            self._start_stream()

    async def _renew(self, rejected: str) -> bool:
        """Zebu refused `rejected`. True when a different token is ready to use."""
        async with self._renew_lock:
            if not self._running:
                return False
            if self._session_token != rejected:
                return True
            if self._renew_token_cb is None or time.monotonic() < self._next_renewal_at:
                return False
            token = await self._renew_token_cb(rejected)
            renewed = bool(token) and token != rejected and self._running
            self._next_renewal_at = time.monotonic() + (
                self.RENEWAL_COOLDOWN if renewed else self.RENEWAL_RETRY
            )
            if renewed:
                self._session_token = token
            return renewed

    @property
    def feed_state(self) -> str:
        """Health of live prices, separate from whether the user is signed in."""
        if not self._endpoints:
            return "not_enabled"
        if self._status == ProviderStatus.CONNECTED:
            return "live"
        if (
            self._status in (ProviderStatus.CONNECTING, ProviderStatus.RECONNECTING)
            and self._consecutive_failures < self.FAILURES_BEFORE_UNAVAILABLE
        ):
            return "connecting"
        return "unavailable"

    # ── WebSocket ───────────────────────────────────────────────────

    async def _stream(self) -> None:
        while self._running:
            try:
                await self._run_socket()
            except _SocketRejected:
                logger.warning("Zebu socket login was not acknowledged")
                # A dead token and a socket problem look alike here. A REST call tells
                # them apart, and renews the token if that is the cause.
                await self._rest_post("/GetQuotes", {"exch": "NSE", "token": "22"})
            except ConnectionClosed as e:
                logger.warning(f"Zebu socket closed: code={e.rcvd.code if e.rcvd else None}")
            except Exception as e:
                logger.warning(f"Zebu socket failed: {type(e).__name__}")

            self._ws = None
            if self._status != ProviderStatus.CONNECTED:  # never got as far as the ack
                self._endpoints.append(self._endpoints.pop(0))
            self._consecutive_failures += 1
            self._reconnect_count += 1
            self._status = (
                ProviderStatus.ERROR
                if self._consecutive_failures >= self.FAILURES_BEFORE_UNAVAILABLE
                else ProviderStatus.RECONNECTING
            )
            await asyncio.sleep(
                min(
                    self.RECONNECT_BASE_DELAY * 2 ** min(self._consecutive_failures - 1, 10),
                    self.RECONNECT_MAX_DELAY,
                )
            )

    async def _run_socket(self) -> None:
        # Pings are sent by the library, which closes the socket when they go unanswered.
        url, source = self._endpoints[0]
        async with websockets.connect(
            url,
            ping_interval=self.PING_INTERVAL,
            ping_timeout=self.PING_TIMEOUT,
            close_timeout=2,
            max_size=2**20,
        ) as ws:
            self._ws = ws
            login = {
                "t": "c",
                "uid": self._user_id,
                "actid": self._account_id,
                "source": source,
                "susertoken": self._session_token,
                "accesstoken": self._session_token,
            }
            await self._send(login)
            try:
                ack = json.loads(await asyncio.wait_for(ws.recv(), self.ACK_TIMEOUT))
            except (ValueError, asyncio.TimeoutError):
                raise _SocketRejected() from None
            if (
                not isinstance(ack, dict)
                or ack.get("t") != "ck"
                or str(ack.get("s", "")).lower() != "ok"
            ):
                raise _SocketRejected()

            self._status = ProviderStatus.CONNECTED
            self._consecutive_failures = 0
            resolved = {s for s in self._unresolved_symbols if canonical_to_zebu(s)}
            self._unresolved_symbols -= resolved
            self._subscribed_symbols |= resolved
            logger.info(
                f"Zebu feed live, {len(self._subscribed_symbols)} symbols, "
                f"{urlsplit(url).path} source={source}"
            )
            await self._send_scrips("t", self._subscribed_symbols)

            heartbeat = asyncio.create_task(self._heartbeat())
            try:
                async for raw in ws:
                    try:
                        data = json.loads(raw)
                        if data.get("t") in ("tk", "tf"):
                            await self._handle_tick(data)
                    except ValueError:
                        logger.warning("Zebu sent a message that is not JSON")
                    except Exception as e:
                        logger.error(f"Zebu tick processing error: {e}", exc_info=True)
            finally:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)

    async def _heartbeat(self) -> None:
        """MYNT's own client sends this message to keep the feed open."""
        while True:
            await asyncio.sleep(self.HEARTBEAT_INTERVAL)
            await self._send({"t": "h"})

    async def _send(self, message: dict) -> None:
        if is_safe_websocket_message(message):
            await self._ws.send(json.dumps(message))

    async def _handle_tick(self, data: dict) -> None:
        """
        Parse Zebu tick data and update price cache + Redis + emit PRICE_UPDATED.

        Zebu tick format (touchline):
            {
                "t": "tk",          # touchline acknowledgement / "tf" for update
                "e": "NSE",         # exchange
                "tk": "2885",       # token
                "ts": "RELIANCE-EQ",# trading symbol
                "lp": "2513.45",   # last traded price
                "pc": "1.25",      # percent change
                "v": "1234567",    # volume
                "o": "2498.00",    # open
                "h": "2525.00",    # high
                "l": "2490.00",    # low
                "c": "2482.10",    # close (previous)
                "ap": "2505.00",   # average price
                "bp1": "2513.00",  # best buy price
                "sp1": "2513.50",  # best sell price
                "ft": "1709123456",# feed timestamp
            }

        NOTE: "tf" (update) ticks often omit fields that haven't changed
        (e.g., "c" prev_close is only in the initial "tk" ack). We must
        merge with the previous tick to preserve values like prev_close.
        """
        token = data.get("tk", "")
        exchange = str(data.get("e") or "").strip().upper()
        canonical = zebu_token_to_canonical(token, exchange=exchange)

        if exchange in ("MCX", "NCDEX"):
            if canonical:
                logger.info(
                    f"[MCX TOKEN RESOLVED] {exchange}|{token} → {canonical} "
                    f"ltp={data.get('lp')}"
                )
            else:
                from providers.symbol_mapper import _TOKEN_TO_CANONICAL
                nearby = [
                    k for k in _TOKEN_TO_CANONICAL
                    if k.startswith(f"{exchange}|")
                ][:10]
                logger.warning(
                    f"[MCX TOKEN MISS] {exchange}|{token} ts={data.get('ts')} "
                    f"— not in _TOKEN_TO_CANONICAL. "
                    f"Registered {exchange} tokens ({len(nearby)} sample): {nearby}"
                )

        if not canonical:
            logger.debug(f"Zebu tick for unmapped token: {exchange}|{token}")
            return

        self._last_tick_at = time.time()

        # Parse fields safely (Zebu sends strings)
        lp = self._safe_float(data.get("lp"))
        if lp is None or lp <= 0:
            return  # No valid price

        # For "tf" updates, Zebu often omits unchanged fields.
        # Merge with previous cache entry to preserve prev_close, open, etc.
        prev_cache = self._price_cache.get(canonical, {})

        metrics = self._extract_quote_metrics(data, lp, prev_cache)
        prev_close = metrics["prev_close"]
        change = metrics["change"]
        change_pct = metrics["change_percent"]

        # Same merge logic for OHLV fields — use tick value if present, else cached
        tick_open = self._safe_float(data.get("o"))
        tick_high = self._safe_float(data.get("h"))
        tick_low = self._safe_float(data.get("l"))
        tick_vol = self._safe_float(data.get("v"))

        # Parse bid/ask/OI (may be absent in "tf" updates)
        tick_bp1 = self._safe_float(data.get("bp1"))
        tick_sp1 = self._safe_float(data.get("sp1"))
        tick_bq1 = self._safe_float(data.get("bq1"))
        tick_sq1 = self._safe_float(data.get("sq1"))
        tick_oi = self._safe_float(data.get("oi"))
        tick_ltt = data.get("ltt") or data.get("ft")  # last trade time / feed time

        # Compute cumulative volume robustly: Zebu may send either cumulative
        # session volume or per-tick delta. Prefer monotonic values from feed;
        # if tick volume appears to be a per-tick value (smaller than previous)
        # accumulate it to keep MarketDataWorker's cumulative-volume logic correct.
        prev_vol = int(prev_cache.get("volume", 0) or 0)
        cumulative_volume = None
        if tick_vol is not None:
            try:
                tick_int = int(tick_vol)
            except Exception:
                tick_int = int(float(tick_vol) if tick_vol else 0)

            if tick_int >= prev_vol:
                cumulative_volume = tick_int
            else:
                cumulative_volume = prev_vol + tick_int
        else:
            cumulative_volume = prev_vol

        # Resolve exchange from mapping when tick omits "e" — prevents
        # commodity ticks from being tagged as NSE by default.
        resolved_exchange = exchange
        if not resolved_exchange:
            mapping = canonical_to_zebu(canonical)
            if mapping:
                resolved_exchange = str(mapping.get("exchange") or "").upper()
        if not resolved_exchange:
            if is_mcx_symbol(canonical):
                resolved_exchange = "MCX"
            elif is_ncdex_symbol(canonical):
                resolved_exchange = "NCDEX"
            else:
                resolved_exchange = prev_cache.get("exchange") or "NSE"

        quote = {
            "symbol": canonical,
            "instrument_token": int(token) if (token and token.isdigit()) else token,
            "name": data.get("ts", prev_cache.get("name", canonical)).replace(
                "-EQ", ""
            ),
            "price": lp,
            "change": change,
            "change_percent": change_pct,
            "open": tick_open if tick_open else prev_cache.get("open", 0),
            "high": tick_high if tick_high else prev_cache.get("high", 0),
            "low": tick_low if tick_low else prev_cache.get("low", 0),
            "close": prev_close,
            "prev_close": prev_close,
            "volume": int(cumulative_volume or 0),
            "bid_price": tick_bp1 if tick_bp1 else prev_cache.get("bid_price", 0),
            "ask_price": tick_sp1 if tick_sp1 else prev_cache.get("ask_price", 0),
            "bid_qty": int(tick_bq1 or 0) if tick_bq1 else prev_cache.get("bid_qty", 0),
            "ask_qty": int(tick_sq1 or 0) if tick_sq1 else prev_cache.get("ask_qty", 0),
            "oi": int(tick_oi or 0) if tick_oi else prev_cache.get("oi", 0),
            "market_cap": 0,
            "exchange": resolved_exchange,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "last_trade_time": tick_ltt or prev_cache.get("last_trade_time"),
            "source": "live_ws",
        }

        # Update in-memory cache
        self._price_cache[canonical] = quote

        _changed = (
            prev_cache.get("price") != lp
            or prev_cache.get("volume") != quote["volume"]
            or prev_cache.get("oi") != quote["oi"]
        )

        # Central quote coordinator — Redis + safe EventBus emit (Phase 2)
        try:
            from providers.symbol_mapper import mirror_canonicals_for_quote
            from market.quote_coordinator import quote_coordinator

            mirrors = mirror_canonicals_for_quote(canonical)
            await quote_coordinator.ingest_equity_quote(
                canonical,
                quote,
                source="live_ws",
                changed=_changed,
                mirror_symbols=mirrors,
                write_redis=bool(self._redis),
                emit_event=True,
            )
            if _changed and is_commodity_symbol(canonical):
                logger.info(
                    f"[MCX EVENT EMIT] PRICE_UPDATED {canonical} "
                    f"ltp={lp} exchange={resolved_exchange}"
                )
        except Exception as e:
            logger.warning(f"Quote coordinator ingest failed for {canonical}: {e}")

        if is_commodity_symbol(canonical):
            logger.info(
                f"[MCX HANDLE_TICK] {canonical} "
                f"ltp={lp} token={token} exchange={resolved_exchange} "
                f"bid={tick_bp1} ask={tick_sp1} oi={tick_oi} "
                f"changed={_changed}"
            )

        # ── Futures: emit FUTURES_QUOTE for NFO/BFO ticks ─────────────
        if _changed and resolved_exchange in ("NFO", "BFO"):
            try:
                from core.event_bus import event_bus, Event, EventType

                futures_quote = {
                    "contract_symbol": canonical,
                    "exchange": resolved_exchange,
                    "token": token,
                    "ltp": lp,
                    "bid": tick_bp1 if tick_bp1 else prev_cache.get("bid_price", 0),
                    "ask": tick_sp1 if tick_sp1 else prev_cache.get("ask_price", 0),
                    "spread": round(
                        (tick_sp1 or prev_cache.get("ask_price", 0))
                        - (tick_bp1 or prev_cache.get("bid_price", 0)),
                        2,
                    ),
                    "volume": int(cumulative_volume or 0),
                    "oi": int(tick_oi or 0) if tick_oi else prev_cache.get("oi", 0),
                    "open": tick_open if tick_open else prev_cache.get("open", 0),
                    "high": tick_high if tick_high else prev_cache.get("high", 0),
                    "low": tick_low if tick_low else prev_cache.get("low", 0),
                    "close": prev_close,
                    "change": change,
                    "percent_change": change_pct,
                    "avg_price": self._safe_float(data.get("ap"))
                    or prev_cache.get("avg_price", 0),
                    "bid_qty": int(tick_bq1 or 0)
                    if tick_bq1
                    else prev_cache.get("bid_qty", 0),
                    "ask_qty": int(tick_sq1 or 0)
                    if tick_sq1
                    else prev_cache.get("ask_qty", 0),
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "last_trade_time": tick_ltt or prev_cache.get("last_trade_time"),
                    "source": "live_ws",
                }

                await event_bus.emit(
                    Event(
                        type=EventType.FUTURES_QUOTE,
                        data={
                            "contract_symbol": canonical,
                            "quote": futures_quote,
                        },
                        source="live_ws",
                    )
                )
            except Exception as e:
                logger.debug(f"FUTURES_QUOTE emit failed for {canonical}: {e}")

    # ── Subscriptions ───────────────────────────────────────────────

    async def subscribe(self, symbols: list[str]) -> None:
        """Add symbols to the live feed. Symbols already subscribed are skipped."""
        wanted = {self._fmt(s) for s in symbols if s} - self._subscribed_symbols
        if not wanted:
            return
        if any(not canonical_to_zebu(s) for s in wanted):
            await self._load_mappings(wanted)

        mapped = {s for s in wanted if canonical_to_zebu(s)} - self._subscribed_symbols
        unresolved = wanted - mapped - self._subscribed_symbols
        self._subscribed_symbols |= mapped
        self._unresolved_symbols = (self._unresolved_symbols | unresolved) - mapped
        if unresolved:
            logger.debug(f"Zebu: no token known for {sorted(unresolved)[:8]}")
        if mapped and self._status == ProviderStatus.CONNECTED:
            await self._send_scrips("t", mapped)
        # Otherwise the next successful login subscribes to everything that is wanted.

    async def unsubscribe(self, symbols: list[str]) -> None:
        requested = {self._fmt(s) for s in symbols}
        self._unresolved_symbols -= requested
        remove = requested & self._subscribed_symbols
        self._subscribed_symbols -= remove
        if remove and self._status == ProviderStatus.CONNECTED:
            await self._send_scrips("u", remove)

    async def _send_scrips(self, kind: str, symbols: set[str]) -> None:
        scrips = self._build_scrip_list(symbols)
        if not scrips:
            return
        try:
            await self._send({"t": kind, "k": scrips})
        except ConnectionClosed:
            pass  # the stream task reconnects and resubscribes

    def get_subscribed_symbols(self) -> set[str]:
        return self._subscribed_symbols.copy()

    # ── Quote access + REST API ────────────────────────────────────

    async def get_batch_quotes(self, symbols: list[str]) -> dict[str, dict]:
        """Fetch quotes for multiple symbols in parallel."""

        async def _fetch_one(sym: str):
            try:
                return self._fmt(sym), await self.get_quote(sym)
            except Exception:
                return self._fmt(sym), None

        pairs = await asyncio.gather(*[_fetch_one(s) for s in symbols])
        return {sym: q for sym, q in pairs if q}

    async def _rest_post(self, route: str, payload: dict):
        """
        POST to a documented market data route. Returns parsed JSON, or None on failure.
        A refused token is renewed once and the call repeated.
        """
        if route not in _REST_ROUTES:
            logger.debug(f"Zebu {route} is not documented for OAuth, skipped")
            return None
        url = f"{zebu_oauth.API_BASE}{route}"
        validate_api_call(url, "POST")
        body = dict(payload)
        if route not in _ROUTES_WITHOUT_UID:
            body["uid"] = self._user_id

        for attempt in range(2):
            token = self._session_token
            if not token:
                return None
            status, result = await self._send_rest(url, route, body, token)
            if not self._is_token_refused(status, result):
                return result if status == 200 else None
            if attempt or not await self._renew(token):
                logger.warning(f"Zebu {route}: access token refused")
                return None
        return None

    async def _send_rest(self, url: str, route: str, body: dict, token: str):
        try:
            async with self._rest_slots, zebu_oauth.http_client() as client:
                response = await client.post(
                    url,
                    content=zebu_oauth.encode_jdata(body),
                    headers={"Content-Type": "text/plain", "Authorization": f"Bearer {token}"},
                )
        except Exception as e:
            logger.warning(f"Zebu {route} failed: {type(e).__name__}")
            return None, None
        if response.status_code != 200:
            logger.warning(f"Zebu {route} returned HTTP {response.status_code}")
        try:
            # Zebu sometimes sends names that are not valid UTF-8.
            return response.status_code, json.loads(response.content.decode("utf-8", "replace"))
        except ValueError:
            return response.status_code, None

    @staticmethod
    def _is_token_refused(status: Optional[int], result) -> bool:
        if status == 401:
            return True
        message = str(result.get("emsg") or "").lower() if isinstance(result, dict) else ""
        return "session expired" in message or "invalid session key" in message

    async def _load_mappings(self, symbols) -> None:
        """Look up exchange tokens in the NSE master contract file."""
        try:
            from services.contract_loader import ensure_nse_equity_mappings

            await ensure_nse_equity_mappings(list(symbols))
        except Exception as e:
            logger.debug(f"NSE master contract lookup failed: {e}")

    async def _resolve_symbol(self, canonical: str) -> Optional[dict]:
        """Exchange and token for a symbol, or None when the master files lack it."""
        symbol = str(canonical or "").strip().upper()
        if not canonical_to_zebu(symbol):
            await self._load_mappings([symbol])
        return canonical_to_zebu(symbol)

    def _extract_quote_metrics(
        self, data: dict, lp: float, prev_cache: Optional[dict] = None
    ) -> dict:
        """
        Build change fields from Zebu quote payloads without inventing values.

        Zebu sends previous close as "c" for many NSE payloads, while BSE
        payloads commonly expose percent change as "pc". If only "pc" is
        present, derive previous close/change from Zebu's own LTP and percent.
        """
        prev_cache = prev_cache or {}

        def first_float(*keys):
            for key in keys:
                if key in data and data.get(key) is not None:
                    parsed = self._safe_float(data.get(key))
                    if parsed is not None:
                        return parsed
            return None

        prev_close = first_float("c", "prev_close", "prevClose", "previous_close", "close")
        if prev_close is None:
            prev_close = self._safe_float(prev_cache.get("prev_close"))
        if prev_close is not None and prev_close <= 0:
            prev_close = None

        change = first_float("change", "net_change", "netChange", "price_change")
        change_pct = first_float(
            "pc",
            "change_percent",
            "changePercent",
            "pct_change",
            "pChange",
            "percent_change",
        )

        if change is None and prev_close:
            change = lp - prev_close
        if change_pct is None and prev_close:
            change_pct = (lp - prev_close) / prev_close * 100

        if (prev_close is None or prev_close <= 0) and change is not None:
            derived_prev = lp - change
            if derived_prev > 0:
                prev_close = derived_prev
                if change_pct is None:
                    change_pct = (change / prev_close) * 100

        if (prev_close is None or prev_close <= 0) and change_pct is not None:
            denominator = 1 + (change_pct / 100)
            if denominator > 0:
                prev_close = lp / denominator
                if prev_close > 0 and change is None:
                    change = lp - prev_close

        return {
            "prev_close": round(prev_close, 2) if prev_close is not None else None,
            "change": round(change, 2) if change is not None else None,
            "change_percent": round(change_pct, 2) if change_pct is not None else None,
        }

    async def get_rest_quote(self, symbol: str) -> Optional[dict]:
        """
        Fetch a single quote via Zebu REST /GetQuotes endpoint.
        Used when WebSocket cache has no data yet — broker token required.
        """
        symbol = self._fmt(symbol)
        mapping = await self._resolve_symbol(symbol)
        if not mapping:
            logger.warning(f"No Zebu mapping for REST quote: {symbol}")
            return None

        data = await self._rest_post(
            "/GetQuotes",
            {
                "exch": mapping["exchange"],
                "token": mapping["token"],
            },
        )
        if not isinstance(data, dict) or data.get("stat") != "Ok":
            return None

        lp = self._safe_float(data.get("lp"))
        if lp is None or lp <= 0:
            return None

        metrics = self._extract_quote_metrics(data, lp)
        prev_close = metrics["prev_close"]

        quote = {
            "symbol": symbol,
            "name": data.get("tsym", symbol).replace("-EQ", ""),
            "price": lp,
            "change": metrics["change"],
            "change_percent": metrics["change_percent"],
            "open": self._safe_float(data.get("o", 0)),
            "high": self._safe_float(data.get("h", 0)),
            "low": self._safe_float(data.get("l", 0)),
            "close": prev_close,
            "prev_close": prev_close,
            "volume": int(self._safe_float(data.get("v", 0)) or 0),
            "bid_price": self._safe_float(data.get("bp1", 0)),
            "ask_price": self._safe_float(data.get("sp1", 0)),
            "bid_qty": int(self._safe_float(data.get("bq1", 0)) or 0),
            "ask_qty": int(self._safe_float(data.get("sq1", 0)) or 0),
            "oi": int(self._safe_float(data.get("oi", 0)) or 0),
            "market_cap": 0,
            "exchange": mapping["exchange"],
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "last_trade_time": data.get("ltt") or data.get("ft"),
        }

        # Update local cache so future get_quote() calls return this
        self._price_cache[symbol] = quote
        return quote

    async def get_quote(self, symbol: str) -> Optional[dict]:
        """
        Get latest quote — WebSocket cache first, then REST fallback.
        Also auto-subscribes the symbol to the WS feed if not already tracked.
        """
        symbol = self._fmt(symbol)

        # 1. Cached quote from a tick or a recent REST call
        cached = self._price_cache.get(symbol)
        if cached and not self._is_quote_stale(cached):
            return cached

        # 2. REST. STRICT_ZEBU_MARKET_DATA keeps prices on the live feed alone, which
        # only makes sense while there is a live feed.
        from config.settings import settings

        quote = None
        if not settings.STRICT_ZEBU_MARKET_DATA or not self._endpoints:
            quote = await self.get_rest_quote(symbol)

        # 3. Subscribe, so the next quotes arrive as ticks
        if symbol not in self._subscribed_symbols:
            await self.subscribe([symbol])
        return quote

    # ── Historical data (Zebu REST) ─────────────────────────────────

    # Map API interval strings to Zebu TPSeries intervals (minutes)
    # TPSeries only supports: 1, 3, 5, 10, 15, 30, 60, 120, 240
    # Daily data uses EODChartData endpoint instead
    _INTERVAL_MAP = {
        "1m": "1",
        "3m": "3",
        "5m": "5",
        "10m": "10",
        "15m": "15",
        "30m": "30",
        "1h": "60",
        "2h": "120",
        "4h": "240",
        "1d": "D",  # sentinel — routes to EODChartData
        "1wk": "D",  # sentinel — routes to EODChartData
        "1mo": "D",  # sentinel — routes to EODChartData
    }

    # Map period strings to number of calendar days
    _PERIOD_DAYS = {
        "1d": 1,
        "5d": 5,
        "1mo": 30,
        "3mo": 90,
        "6mo": 180,
        "1y": 365,
        "2y": 730,
        "3y": 1095,
        "5y": 1825,
        "max": 3650,
    }

    async def get_historical_data(
        self, symbol: str, period: str = "1mo", interval: str = "1d"
    ) -> list:
        """
        Fetch historical OHLCV candle data from Zebu REST API.

        Uses /TPSeries for intraday intervals and /EODChartData for daily+.
        Returns list of dicts: [{time, open, high, low, close, volume}, ...]
        """
        symbol = self._fmt(symbol)
        mapping = await self._resolve_symbol(symbol)
        if not mapping:
            logger.warning(f"No Zebu mapping for history: {symbol}")
            return []

        # Calculate time range
        days = self._PERIOD_DAYS.get(period, 30)
        end_time = datetime.now()
        start_time = end_time - timedelta(days=days)
        st_epoch = int(start_time.timestamp())
        et_epoch = int(end_time.timestamp())

        zebu_interval = self._INTERVAL_MAP.get(interval, "D")

        logger.info(
            f"Zebu history: {symbol} exch={mapping['exchange']} token={mapping['token']} "
            f"interval={zebu_interval} period={period} days={days} "
            f"st={st_epoch} et={et_epoch}"
        )

        if interval == "2m":
            # Zebu does not expose a native 2-minute interval here.
            # Build it from 1-minute candles so the UI can render 2m charts
            # after restarts and during live sessions.
            one_minute_candles = await self._fetch_tp_series(
                mapping["exchange"],
                mapping["token"],
                st_epoch,
                et_epoch,
                self._INTERVAL_MAP["1m"],
            )
            candles = self._aggregate_intraday_candles(one_minute_candles, 2)
            logger.info(
                f"Zebu history: {symbol} → {len(candles)} aggregated 2m candles"
            )
            return candles

        if zebu_interval == "D":
            # Use EODChartData for daily data — needs trading_symbol
            candles = await self._fetch_eod_data(
                mapping["exchange"], mapping["trading_symbol"], st_epoch, et_epoch
            )
        else:
            # Use TPSeries for intraday data — needs token
            candles = await self._fetch_tp_series(
                mapping["exchange"], mapping["token"], st_epoch, et_epoch, zebu_interval
            )

        logger.info(f"Zebu history: {symbol} → {len(candles)} candles")
        return candles

    async def _fetch_tp_series(
        self, exchange: str, token: str, st_epoch: int, et_epoch: int, interval: str
    ) -> list:
        """
        Fetch intraday candles from Zebu /TPSeries endpoint.

        interval: minutes as string — valid: 1, 3, 5, 10, 15, 30, 60, 120, 240
        """
        payload = {
            "exch": exchange,
            "token": token,
            "st": str(st_epoch),
            "et": str(et_epoch),
            "intrv": interval,
        }
        logger.info(
            f"Zebu TPSeries request: exch={payload['exch']} token={payload['token']} intrv={interval}"
        )
        data = await self._rest_post("/TPSeries", payload)

        if not data:
            logger.warning("Zebu TPSeries returned None/empty")
            return []

        # TPSeries normally returns candle dicts directly, but some exchange
        # segments can mirror EODChartData and return JSON strings.
        if isinstance(data, list):
            parsed = []
            for item in data:
                if isinstance(item, str):
                    try:
                        parsed.append(json.loads(item))
                    except json.JSONDecodeError:
                        continue
                elif isinstance(item, dict):
                    parsed.append(item)
            return self._parse_candles(parsed)

        # Single dict — could be an error or a single candle
        if isinstance(data, dict):
            if data.get("stat") == "Not_Ok":
                logger.warning("Zebu TPSeries returned no candles")
                return []
            return self._parse_candles([data])

        return []

    async def _fetch_eod_data(
        self, exchange: str, trading_symbol: str, st_epoch: int, et_epoch: int
    ) -> list:
        """
        Fetch daily candles from Zebu /EODChartData endpoint.

        Uses sym=EXCHANGE:TRADING_SYMBOL, from=epoch, to=epoch format.
        """
        sym_str = f"{exchange}:{trading_symbol}"
        payload = {
            "sym": sym_str,
            "from": st_epoch,
            "to": et_epoch,
        }
        logger.info(f"Zebu EODChartData request: sym={sym_str}")
        data = await self._rest_post("/EODChartData", payload)

        if not data:
            logger.warning("Zebu EODChartData returned None/empty")
            return []

        # EODChartData returns a list of JSON *strings*, not dicts.
        # Each element like: '{"time":"02-MAR-2026", "into":"1375.50", ...}'
        if isinstance(data, list):
            parsed = []
            for item in data:
                if isinstance(item, str):
                    try:
                        parsed.append(json.loads(item))
                    except json.JSONDecodeError:
                        continue
                elif isinstance(item, dict):
                    parsed.append(item)
            logger.debug(
                f"Zebu EODChartData parsed {len(parsed)} candle dicts from {len(data)} items"
            )
            return self._parse_candles(parsed)

        if isinstance(data, dict):
            if data.get("stat") == "Not_Ok":
                logger.warning("Zebu EODChartData returned no candles")
                return []
            return self._parse_candles([data])

        return []

    @staticmethod
    def _raw_candle_field(c: dict, *names: str):
        """Case-insensitive candle field lookup (Zebu keys vary by segment)."""
        if not c:
            return None
        lower_map = {str(k).lower(): v for k, v in c.items()}
        for name in names:
            key = str(name).lower()
            if key in lower_map:
                return lower_map[key]
        return None

    @staticmethod
    def _resolve_bar_volume(c: dict, prev_cumulative_v: int | None) -> tuple[int, int | None]:
        """
        Resolve per-bar volume from Zebu candle fields.

        Index feeds (NIFTY/SENSEX) often send intv=0 and only cumulative session
        volume in `v`. Convert cumulative → interval delta for chart histograms.
        """
        bar_vol = 0
        next_cumulative = prev_cumulative_v

        intv_raw = ZebuProvider._raw_candle_field(c, "intv", "INTV", "intervalvolume")
        if intv_raw is not None and str(intv_raw).strip() != "":
            intv_val = int(ZebuProvider._safe_float(intv_raw) or 0)
            if intv_val > 0:
                return intv_val, next_cumulative

        cum_raw = ZebuProvider._raw_candle_field(c, "v", "V", "vol", "volume", "ttv", "tq")
        if cum_raw is not None and str(cum_raw).strip() != "":
            cum_v = int(ZebuProvider._safe_float(cum_raw) or 0)
            if cum_v > 0:
                if prev_cumulative_v is None:
                    # First candle in a response window: treat as bar volume.
                    # This avoids dropping the first non-zero bar to 0.
                    bar_vol = cum_v
                elif cum_v >= prev_cumulative_v:
                    # Monotonic cumulative session volume -> per-bar delta.
                    bar_vol = cum_v - prev_cumulative_v
                else:
                    # Some feeds reset/restart cumulative volume mid-series, or
                    # intermittently send per-bar values in `v`. Keep the candle
                    # tradable by falling back to the reported value.
                    bar_vol = cum_v
                next_cumulative = cum_v
                return max(0, bar_vol), next_cumulative

        for alt_key in ("vo", "trdqty", "dq", "qty"):
            alt_raw = ZebuProvider._raw_candle_field(c, alt_key)
            if alt_raw is not None and str(alt_raw).strip() != "":
                alt = int(ZebuProvider._safe_float(alt_raw) or 0)
                if alt > 0:
                    return alt, next_cumulative

        oi_raw = ZebuProvider._raw_candle_field(c, "oi", "OI")
        oi_val = int(ZebuProvider._safe_float(oi_raw or 0) or 0)
        return max(0, oi_val), next_cumulative

    @staticmethod
    def _convert_monotonic_volumes_to_deltas(candles: list[dict]) -> list[dict]:
        """If volumes look like cumulative session totals, convert to bar deltas."""
        if not candles or len(candles) < 2:
            return candles

        vols = [int(c.get("volume") or 0) for c in candles]
        positives = [v for v in vols if v > 0]
        if len(positives) < 3:
            return candles

        monotonic = all(positives[i] <= positives[i + 1] for i in range(len(positives) - 1))
        if not monotonic or positives[-1] <= positives[0]:
            return candles

        prev = 0
        out = []
        for c in candles:
            raw_v = int(c.get("volume") or 0)
            if raw_v > prev:
                bar_v = raw_v - prev
                prev = raw_v
            else:
                bar_v = max(0, raw_v)
                if raw_v > 0:
                    prev = raw_v
            out.append({**c, "volume": max(0, bar_v)})
        return out

    def _parse_candles(self, raw_candles: list) -> list:
        """
        Parse Zebu candle data into lightweight-charts format.

        Zebu TPSeries response per candle:
            {"stat":"Ok","time":"14-02-2025 09:15:00","into":"1290.00",
             "inth":"1295.00","intl":"1285.00","intc":"1292.00","intv":"12345",
             "intvwap":"1290.50","oi":"0","ssboe":"1739506500","v":"123456"}
        Also supports EOD format with slightly different keys.
        """
        candles = []
        prev_cumulative_v: int | None = None
        last_log_ts: int | None = None
        for c in raw_candles:
            if not isinstance(c, dict):
                continue

            # Parse timestamp — Zebu sends multiple formats:
            #   TPSeries:  "DD-MM-YYYY HH:MM:SS" or epoch in ssboe
            #   EODChart:  "DD-MMM-YYYY" e.g. "02-MAR-2026"
            # Return canonical Unix seconds (UTC epoch). Do not pre-shift
            # to IST here; frontend/chart should use one consistent timeline.
            ts = None
            if "ssboe" in c:
                try:
                    ts = int(c["ssboe"])
                except (ValueError, TypeError):
                    pass
            if ts is None and "time" in c:
                for fmt in ("%d-%m-%Y %H:%M:%S", "%d-%b-%Y", "%d-%m-%Y"):
                    try:
                        dt = datetime.strptime(c["time"], fmt)
                        # Intraday TPSeries timestamps include clock time and are IST wall-clock.
                        # Date-only EOD timestamps should remain on their calendar date boundary,
                        # so store them at UTC midnight to avoid off-by-one-day shifts later.
                        if "%H" in fmt:
                            dt_value = dt.replace(
                                tzinfo=timezone(timedelta(hours=5, minutes=30))
                            )
                        else:
                            dt_value = dt.replace(tzinfo=timezone.utc)
                        ts = int(dt_value.timestamp())
                        break
                    except (ValueError, TypeError):
                        continue

            if ts is None:
                continue

            # Parse OHLCV — Zebu uses into/inth/intl/intc/intv for intraday
            # NOTE: Use explicit key checks — Python's `or` chain treats 0, "",
            # and 0.0 as falsy, which incorrectly skips valid zero values and
            # falls through to cumulative fields (e.g. intv=0 → uses cum. vol v).
            o = self._safe_float(c["into"] if "into" in c else c.get("o"))
            h = self._safe_float(c["inth"] if "inth" in c else c.get("h"))
            l = self._safe_float(c["intl"] if "intl" in c else c.get("l"))
            cl = self._safe_float(c["intc"] if "intc" in c else c.get("c"))

            bar_vol, prev_cumulative_v = self._resolve_bar_volume(c, prev_cumulative_v)

            if o is None or h is None or l is None or cl is None:
                continue

            candles.append(
                {
                    "time": ts,
                    "open": o,
                    "high": h,
                    "low": l,
                    "close": cl,
                    "volume": bar_vol,
                }
            )

            # Index-only debug: inspect raw cumulative/intv to validate bar-volume conversion.
            ts_log = int(ts // 60) if ts is not None else None
            raw_sym = str(c.get("ts") or c.get("symbol") or "").upper()
            if raw_sym.startswith(("NIFTY", "SENSEX", "BANKNIFTY")) and ts_log != last_log_ts:
                last_log_ts = ts_log
                logger.debug(
                    "Zebu index volume parse sym=%s ts=%s intv=%s v=%s bar=%s prev_cum=%s",
                    raw_sym,
                    ts,
                    ZebuProvider._raw_candle_field(c, "intv", "INTV", "intervalvolume"),
                    ZebuProvider._raw_candle_field(c, "v", "V", "vol", "volume", "ttv", "tq"),
                    bar_vol,
                    prev_cumulative_v,
                )

        # Sort by time ascending (lightweight-charts requires sorted data)
        candles.sort(key=lambda x: x["time"])
        return self._convert_monotonic_volumes_to_deltas(candles)

    @staticmethod
    def _aggregate_intraday_candles(candles: list[dict], minutes: int) -> list[dict]:
        """Aggregate 1m candles into larger intraday buckets."""
        if not candles or minutes <= 1:
            return candles or []

        bucket_seconds = minutes * 60
        aggregated: list[dict] = []
        current_bucket = None
        current = None

        for candle in candles:
            try:
                ts = int(candle.get("time"))
                o = float(candle.get("open"))
                h = float(candle.get("high"))
                l = float(candle.get("low"))
                cl = float(candle.get("close"))
                v = int(float(candle.get("volume", 0) or 0))
            except (TypeError, ValueError):
                continue

            bucket = (ts // bucket_seconds) * bucket_seconds
            if current_bucket is None or bucket != current_bucket:
                if current is not None:
                    aggregated.append(current)
                current_bucket = bucket
                current = {
                    "time": bucket,
                    "open": o,
                    "high": h,
                    "low": l,
                    "close": cl,
                    "volume": v,
                }
                continue

            current["high"] = max(float(current["high"]), h, o, cl, l)
            current["low"] = min(float(current["low"]), l, o, cl, h)
            current["close"] = cl
            current["volume"] = int(current.get("volume", 0)) + v

        if current is not None:
            aggregated.append(current)

        return aggregated

    async def health(self) -> ProviderHealth:
        uptime = (time.time() - self._started_at) if self._started_at else 0
        last_tick = (
            datetime.utcfromtimestamp(self._last_tick_at).isoformat()
            if self._last_tick_at
            else None
        )
        return ProviderHealth(
            status=self._status,
            provider_name="zebu",
            subscribed_symbols=len(self._subscribed_symbols),
            last_tick_at=last_tick,
            uptime_seconds=uptime,
            reconnect_count=self._reconnect_count,
        )

    # ── Helpers ─────────────────────────────────────────────────────

    @staticmethod
    def _fmt(symbol: str) -> str:
        """Normalise symbol to canonical form.

        NSE equities get .NS suffix.
        MCX commodities, derivatives, and indices are left as-is.
        """
        clean = str(symbol or "").strip().upper()
        if not clean:
            return clean

        if clean.startswith("^") or clean.endswith((".NS", ".BO", "=F")):
            return clean
        if is_mcx_symbol(clean):
            return clean

        if re.search(r"\d", clean) and re.search(r"(FUT|CE|PE)$", clean):
            return clean

        return f"{clean}.NS"

    @staticmethod
    def _safe_float(val) -> Optional[float]:
        """Safely parse a float from string or number."""
        if val is None:
            return None
        try:
            return float(val)
        except (ValueError, TypeError):
            return None

    @classmethod
    def _is_quote_stale(cls, quote: dict) -> bool:
        if not isinstance(quote, dict):
            return True

        raw_ts = quote.get("timestamp")
        if not raw_ts:
            return True

        quote_epoch = None
        if isinstance(raw_ts, (int, float)):
            quote_epoch = float(raw_ts)
        else:
            raw_str = str(raw_ts).strip()
            try:
                if raw_str.endswith("Z"):
                    raw_str = raw_str[:-1] + "+00:00"
                quote_epoch = datetime.fromisoformat(raw_str).timestamp()
            except Exception:
                try:
                    quote_epoch = float(raw_str)
                except (ValueError, TypeError):
                    quote_epoch = None

        if quote_epoch is None:
            return True

        return (time.time() - quote_epoch) > cls.QUOTE_STALE_SECONDS

    @staticmethod
    def _build_scrip_list(symbols: set[str]) -> str:
        """
        Build Zebu scrip list string from canonical symbols.

        Format: "NSE|2885#NSE|11536"  (exchange|token pairs joined by #)
        """
        parts = []
        for sym in sorted(symbols):
            mapping = canonical_to_zebu(sym)
            if mapping:
                parts.append(f"{mapping['exchange']}|{mapping['token']}")
            else:
                logger.warning(f"No Zebu mapping for symbol: {sym}")
        return "#".join(parts)
