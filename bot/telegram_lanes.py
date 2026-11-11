"""One lane per chat for Telegram updates (FR-54).

The library's default handles every update one after another, so a /stop waited behind a long assistant answer, a
report or a briefing in any chat. Handling everything at once would instead let two commands from the same chat
overtake each other (a /stop sent right after a Confirm for Auto could be applied first and leave the bot in Auto).
So: updates of the same chat keep their order, different chats do not wait for each other, and slow work (the
assistant, reports, analysis) is started on the side by its handler so its chat's lane moves on.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from typing import Any
from weakref import WeakValueDictionary

from telegram.ext import BaseUpdateProcessor


def chat_of(update: object) -> int | None:
    chat = getattr(update, "effective_chat", None)
    return getattr(chat, "id", None)


class ChatLanes(BaseUpdateProcessor):
    def __init__(self, max_concurrent_updates: int = 32):
        super().__init__(max_concurrent_updates)
        self._locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()

    def lock_for(self, chat_id: int) -> asyncio.Lock:
        lock = self._locks.get(chat_id)
        if lock is None:
            lock = self._locks[chat_id] = asyncio.Lock()
        return lock

    async def do_process_update(self, update: object, coroutine: Awaitable[Any]) -> None:
        chat_id = chat_of(update)
        if chat_id is None:  # no chat to order by
            await coroutine
            return
        lock = self.lock_for(chat_id)  # held by this frame: the weak dictionary keeps it while anyone waits
        async with lock:
            await coroutine

    async def initialize(self) -> None:
        return None

    async def shutdown(self) -> None:
        return None
