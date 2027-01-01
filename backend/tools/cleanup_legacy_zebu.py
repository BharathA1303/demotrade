#!/usr/bin/env python3
"""Remove what the old Zebu password login stored. Zebu rows only.

Usage (from the backend folder, after the release with Zebu OAuth is running):
    python -m tools.cleanup_legacy_zebu            # dry run, only counts
    python -m tools.cleanup_legacy_zebu --apply    # delete

Safe to repeat. New OAuth sessions and every other broker are left alone. The output
holds counts only, never account ids or secrets. Back up the database first.
"""

import argparse
import asyncio

from sqlalchemy import and_, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from models.broker import BrokerAccount
from services.zebu_connection import BROKER, LEGACY_CLEARED_VALUES, OAUTH, legacy_row

# An OAuth row can still carry credentials from before the user reconnected.
_LEFTOVER = and_(
    BrokerAccount.broker == BROKER,
    BrokerAccount.auth_method == OAUTH,
    BrokerAccount.credentials_enc.isnot(None),
)


async def cleanup(db: AsyncSession, *, apply: bool) -> dict[str, int]:
    """Count, and with `apply` delete, legacy Zebu data. Returns the affected row counts."""
    steps = {
        "legacy_connections": (legacy_row(), LEGACY_CLEARED_VALUES),
        "leftover_credentials_on_oauth_rows": (_LEFTOVER, {"credentials_enc": None}),
    }
    counts = {}
    for name, (where, values) in steps.items():
        if apply:
            # The condition is part of the UPDATE, so a user who reconnects meanwhile is safe
            result = await db.execute(
                update(BrokerAccount)
                .where(where)
                .values(**values)
                .execution_options(synchronize_session=False)
            )
            counts[name] = result.rowcount
        else:
            counts[name] = await db.scalar(
                select(func.count()).select_from(BrokerAccount).where(where)
            )
    await db.commit()
    return counts


async def main() -> None:
    from database.connection import async_session_factory

    parser = argparse.ArgumentParser(description="Remove legacy Zebu login data")
    parser.add_argument("--apply", action="store_true", help="delete instead of counting")
    args = parser.parse_args()

    async with async_session_factory() as db:
        counts = await cleanup(db, apply=args.apply)
    for name, count in counts.items():
        print(f"{name}: {count}")
    print("Deleted." if args.apply else "Dry run, nothing changed. Use --apply to delete.")


if __name__ == "__main__":
    asyncio.run(main())
