"""Small query helpers shared by the repositories."""

from typing import Any

from sqlalchemy import text
from sqlmodel import func, select
from sqlmodel.ext.asyncio.session import AsyncSession


async def lock_key(session: AsyncSession, key: str) -> None:
    """Wait for, and hold, a named lock until the transaction ends."""
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key})


async def lock_company(session: AsyncSession, company_id: str) -> None:
    """Serialize the operations that move stock, money or document codes for
    one company until the current transaction commits or rolls back.

    Take it *before* reading anything the operation is going to change: rows
    loaded earlier in the session are not re-read, so locking late would leave
    the caller working with stale numbers.
    """
    await lock_key(session, company_id)


async def count_rows(session: AsyncSession, query: Any) -> int:
    """How many rows `query` matches, counted by Postgres instead of being
    loaded into memory just to call len() on them."""
    result = await session.exec(select(func.count()).select_from(query.order_by(None).subquery()))  # type: ignore
    return int(result.one())
