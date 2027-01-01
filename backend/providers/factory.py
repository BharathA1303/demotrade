"""
Provider Factory — Create MarketProvider instances by broker type.

Each user gets their own provider instance managed by BrokerSessionManager.
"""

import logging
from typing import Optional

from providers.base import MarketProvider

logger = logging.getLogger(__name__)

# The addresses MYNT serves its feed from. Zebu's docs name none for OAuth tokens.
_ZEBU_FEEDS = ("wss://go.mynt.in/NorenWSAPI/", "wss://go.mynt.in/NorenWSTP/")


async def create_provider(broker: str, user_id: str, creds: dict) -> Optional[MarketProvider]:
    """
    Dispatch to the correct broker provider factory.

    creds dict structure:
        zebu:       { user_id (uid), broker_user_id (actid), session_token, renew_token }
        aliceblue:  { user_id, session_token }  (access_token stored as session_token)
        zerodha:    { api_key, access_token }
    """
    broker = (broker or "").lower().strip()
    if broker == "zebu":
        return await create_zebu_provider(
            uid=creds["user_id"],
            actid=creds["broker_user_id"],
            access_token=creds["session_token"],
            renew_token=creds.get("renew_token"),
        )
    if broker == "aliceblue":
        return await create_alice_blue_provider(
            user_id=user_id,
            user_id_broker=creds.get("user_id", user_id),
            session_token=creds.get("session_token", ""),
        )
    if broker == "zerodha":
        return await create_zerodha_provider(
            user_id=creds.get("user_id", user_id),
            api_key=creds.get("api_key", ""),
            access_token=creds.get("session_token", ""),
        )
    logger.warning(f"Unknown broker: {broker}")
    return None


async def create_zebu_provider(
    uid: str, actid: str, access_token: str, renew_token=None
) -> MarketProvider:
    from config.settings import settings
    from providers.zebu_provider import ZebuProvider
    from cache.redis_client import get_redis

    configured = settings.ZEBU_OAUTH_WS_URL.strip()
    if configured.lower() == "off":
        feeds = ()
    else:
        feeds = (configured,) if configured else _ZEBU_FEEDS
    return ZebuProvider(
        user_id=uid,
        account_id=actid,
        session_token=access_token,
        ws_urls=feeds,
        redis_client=await get_redis(settings.REDIS_URL),
        renew_token=renew_token,
    )


async def create_alice_blue_provider(
    user_id: str,
    user_id_broker: str,
    session_token: str,
) -> MarketProvider:
    from config.settings import settings
    from providers.alice_blue_provider import AliceBlueProvider
    from cache.redis_client import get_redis

    redis_cache = await get_redis(settings.REDIS_URL)
    provider = AliceBlueProvider(
        ws_url=settings.ALICE_BLUE_WS_URL,
        api_url=settings.ALICE_BLUE_API_URL,
        user_id=user_id_broker,
        session_token=session_token,
        redis_client=redis_cache,
    )
    logger.info(f"Created AliceBlueProvider for user {str(user_id)[:8] if user_id else '?'}...")
    return provider


async def create_zerodha_provider(
    user_id: str,
    api_key: str,
    access_token: str,
) -> MarketProvider:
    from config.settings import settings
    from providers.zerodha_provider import ZerodhaProvider
    from cache.redis_client import get_redis

    redis_cache = await get_redis(settings.REDIS_URL)
    provider = ZerodhaProvider(
        ws_url=settings.ZERODHA_WS_URL,
        api_key=api_key or settings.ZERODHA_API_KEY,
        access_token=access_token,
        user_id=user_id,
        api_url=settings.ZERODHA_API_URL,
        redis_client=redis_cache,
    )
    logger.info(f"Created ZerodhaProvider for user {str(user_id)[:8] if user_id else '?'}...")
    return provider
