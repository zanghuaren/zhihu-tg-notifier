from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import TypeVar

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.error import BadRequest, Forbidden, RetryAfter

from ..parser import FeedEvent
from ..storage import TELEGRAM_UNREACHABLE, Subscription, SubscriptionStorage
from .views import format_feed_event_html

logger = logging.getLogger(__name__)
_T = TypeVar("_T")


@dataclass(slots=True)
class TelegramSender:
    bot: Bot
    storage: SubscriptionStorage

    async def push_feed_event(self, sub: Subscription, event: FeedEvent) -> None:
        user = self.storage.get_user(sub.tg_user_id)
        if user is None:
            raise LookupError("Telegram user unavailable")

        text_html = format_feed_event_html(event)
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("查看原文", url=event.url)]])

        try:
            if event.images and len(text_html) <= 980:
                try:
                    await self._send_with_retry(
                        lambda: self.bot.send_photo(
                            chat_id=user.chat_id,
                            photo=event.images[0],
                            caption=text_html,
                            parse_mode=ParseMode.HTML,
                            reply_markup=kb,
                        )
                    )
                    return
                except BadRequest:
                    logger.debug("Photo rejected, retrying as text")

            await self._send_with_retry(
                lambda: self.bot.send_message(
                    chat_id=user.chat_id,
                    text=text_html,
                    parse_mode=ParseMode.HTML,
                    reply_markup=kb,
                    disable_web_page_preview=False,
                )
            )
        except Forbidden:
            logger.warning(
                "Telegram bot blocked by tg_user_id=%d; pausing user polling",
                sub.tg_user_id,
            )
            if not self.storage.ensure_user(sub.tg_user_id).paused_reason:
                self.storage.set_user_paused(sub.tg_user_id, TELEGRAM_UNREACHABLE)
            raise

    async def push_system_alert(self, tg_user_id: int, message: str) -> None:
        user = self.storage.get_user(tg_user_id)
        if user is None:
            return
        try:
            await self._send_with_retry(
                lambda: self.bot.send_message(chat_id=user.chat_id, text=message)
            )
        except Forbidden:
            if not user.paused_reason:
                self.storage.set_user_paused(tg_user_id, TELEGRAM_UNREACHABLE)

    async def _send_with_retry(self, coro_factory: Callable[[], Awaitable[_T]]) -> _T:
        try:
            return await coro_factory()
        except RetryAfter as exc:
            retry = exc.retry_after
            seconds = retry.total_seconds() if isinstance(retry, timedelta) else float(retry)
            await asyncio.sleep(seconds + 1.0)
            return await coro_factory()
