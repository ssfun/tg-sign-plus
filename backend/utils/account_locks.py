from __future__ import annotations

import asyncio
from weakref import WeakValueDictionary

_ACCOUNT_LOCKS: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


def get_account_lock(account_name: str) -> asyncio.Lock:
    lock = _ACCOUNT_LOCKS.get(account_name)
    if lock is None:
        lock = asyncio.Lock()
        _ACCOUNT_LOCKS[account_name] = lock
    return lock
