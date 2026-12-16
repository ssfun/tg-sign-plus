"""Application-scoped Kurigram storage, update backpressure and RPC defaults."""

import asyncio
import logging
import os
import random
from pathlib import Path

from pyrogram import Client, raw
from pyrogram.storage import SQLiteStorage

logger = logging.getLogger("tg-signer")


def _number(name, default, minimum=0):
    try:
        return max(type(default)(os.getenv(name, default)), minimum)
    except ValueError:
        return default


_difference_slots = asyncio.Semaphore(_number("TG_CHANNEL_DIFF_CONCURRENCY", 2, 1))
_rpc_retries = _number("TG_RPC_RETRIES", 2)
_rpc_timeout = _number("TG_RPC_TIMEOUT", 30.0, 1.0)


def _network_error(exc):
    return isinstance(exc, TimeoutError) or any(
        term in str(exc).lower() for term in ("timeout", "connection", "network")
    )


class SessionStorage(SQLiteStorage):
    # Kurigram assigns conn before schema upgrades and VACUUM. Apply the
    # timeout here so those first statements also honor the lock budget.
    @SQLiteStorage.conn.setter
    def conn(self, value):
        if value is not None:
            value.execute("PRAGMA busy_timeout=30000")
        SQLiteStorage.conn.fset(self, value)


class TelegramClient(Client):
    def __init__(self, name, *args, **kwargs):
        super().__init__(name, *args, **kwargs)
        if (
            kwargs.get("storage_engine") is None
            and type(self.storage) is SQLiteStorage
            and not self.storage.in_memory
        ):
            self.storage = SessionStorage(self.name, Path(self.workdir), use_wal=True)

    async def handle_updates(self, *args, **kwargs):
        try:
            return await super().handle_updates(*args, **kwargs)
        except Exception as exc:
            if not _network_error(exc):
                raise
            logger.debug("Drop Telegram update batch due to network error: %s", exc)

    async def invoke(self, query, *args, **kwargs):
        if not args:
            kwargs.setdefault("retries", _rpc_retries)
        if len(args) < 2:
            kwargs.setdefault("timeout", _rpc_timeout)
        updates = raw.functions.updates
        if not isinstance(query, (updates.GetChannelDifference, updates.GetDifference)):
            return await super().invoke(query, *args, **kwargs)
        if len(args) < 3:
            kwargs.setdefault("sleep_threshold", _number("TG_SLEEP_THRESHOLD", 120))
        async with _difference_slots:
            for attempt in range(3):
                try:
                    return await super().invoke(query, *args, **kwargs)
                except Exception as exc:
                    flood = "flood" in str(exc).lower()
                    if not flood and not _network_error(exc):
                        raise
                    if attempt < 2:
                        delay = 2**attempt + random.uniform(0, 1)
                        if flood and hasattr(exc, "value"):
                            delay = min(exc.value, 3.0)
                        await asyncio.sleep(delay)
                        continue
                    logger.warning(
                        "Drop updates for %s due to error: %s",
                        type(query).__name__,
                        exc,
                    )
                    if isinstance(query, updates.GetChannelDifference):
                        return raw.types.updates.ChannelDifferenceEmpty(
                            pts=query.pts, timeout=0, final=True
                        )
                    return raw.types.updates.DifferenceEmpty(
                        date=query.date, seq=query.pts
                    )
