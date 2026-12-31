from unittest.mock import AsyncMock, patch

import pytest

from cache.redis_client import PriceCache
from config.settings import settings
from workers.market_worker import MarketDataWorker


@pytest.mark.asyncio
async def test_history_throttle_keeps_live_quotes_and_candles(monkeypatch):
    worker = MarketDataWorker()
    monkeypatch.setattr(worker, "HISTORY_PERSIST_INTERVAL", 30)
    with (
        patch("cache.redis_client.set_prices_batch", new_callable=AsyncMock) as prices,
        patch("cache.redis_client.set_history", new_callable=AsyncMock) as history,
        patch("market.quote_coordinator.quote_coordinator.ingest_equity_quote",
              new_callable=AsyncMock) as ingest,
    ):
        for price in (101, 102):
            await worker._publish_quotes(
                {"TEST": {"price": price, "timestamp": 1700000000}}, "live_ws"
            )
        assert prices.await_count == ingest.await_count == 2
        assert all(call.kwargs["emit_event"] for call in ingest.await_args_list)
        assert history.await_count == 5
        assert {call.args[2] for call in history.await_args_list} == {"1m", "2m", "3m", "5m"}
        assert worker._current_and_history_candles("TEST", "1m")[-1]["close"] == 102
        assert "TEST" in worker._dirty_history_symbols


@pytest.mark.asyncio
async def test_aggregate_cache_lifetime(monkeypatch):
    cache = PriceCache()
    cache._redis = AsyncMock()
    monkeypatch.setattr(settings, "MARKET_DATA_CACHE_SECONDS", 17)
    for method in (cache.set_ticker, cache.set_indices, cache.set_commodities):
        await method([{"symbol": "TEST", "price": 101}])
    assert [call.args[1] for call in cache._redis.setex.await_args_list] == [17] * 3


@pytest.mark.asyncio
async def test_watchlist_refresh_is_independent_of_aggregate_writes(monkeypatch):
    from workers.market_worker import MarketState

    worker = MarketDataWorker()
    monkeypatch.setattr(settings, "PRICE_STREAM_INTERVAL", 2)
    provider = AsyncMock()
    provider.get_batch_quotes.return_value = {"TEST": {"price": 101}}
    ticks = 0

    async def advance(seconds):
        nonlocal ticks
        ticks += 1
        if ticks >= 21:
            await worker.stop()

    with (
        patch.object(worker, "_load_watchlist_symbols", side_effect=[{"TEST"}, {"NEW"}]),
        patch.object(worker, "_hydrate_history_from_redis"),
        patch.object(worker, "_provider_health_status", return_value="connected"),
        patch.object(worker, "_publish_quotes") as publish,
        patch.object(worker, "_build_ticker_items", return_value=[{"kind": "index"}]),
        patch("workers.market_worker.market_session.get_current_state", return_value=MarketState.OPEN),
        patch("services.broker_session.broker_session_manager.get_any_session", return_value=provider),
        patch("workers.market_worker.asyncio.sleep", side_effect=advance),
        patch("workers.market_worker.time") as clock,
        patch("cache.redis_client.set_ticker") as ticker,
        patch("cache.redis_client.set_indices"),
        patch("cache.redis_client.set_commodities"),
    ):
        clock.monotonic.side_effect = lambda: ticks
        await worker.run()
        assert publish.await_count >= 21
        assert ticker.await_count == 11
        assert any("NEW" in call.args[0] for call in provider.get_batch_quotes.await_args_list)
