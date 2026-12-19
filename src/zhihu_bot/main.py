#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import sys

from .bot import ZhihuTelegramBot
from .config import AppConfig
from .monitor import ActivityMonitor
from .parser import FeedEvent
from .storage import Subscription, SubscriptionStorage
from .zhihu_client import UserClientManager


def _configure_logging(level_name: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, level_name.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("telegram").setLevel(logging.INFO)


async def run_service(config: AppConfig | None = None) -> None:
    cfg = config or AppConfig.from_env()
    logging.getLogger().setLevel(getattr(logging, cfg.log_level, logging.INFO))
    if not cfg.telegram_bot_token:
        raise RuntimeError(
            "未配置 ZHIHU_TG_BOT_TOKEN，请在 .env 文件或环境变量中设置 Telegram Bot Token"
        )

    async with contextlib.AsyncExitStack() as cleanup:
        storage = SubscriptionStorage(cfg.db_path)
        cleanup.callback(storage.close)
        clients = UserClientManager(
            storage.user_session_store, storage.get_user_proxy, require_proxy=True
        )
        cleanup.push_async_callback(clients.aclose)
        await _serve(cfg, storage, clients, cleanup)


async def _serve(
    cfg: AppConfig,
    storage: SubscriptionStorage,
    clients: UserClientManager,
    cleanup: contextlib.AsyncExitStack,
) -> None:
    async def _on_event(sub: Subscription, event: FeedEvent) -> None:
        await tg_bot.push_feed_event(sub, event)

    async def _on_alert(tg_user_id: int, text: str) -> None:
        await tg_bot.push_system_alert(tg_user_id, text)

    monitor = ActivityMonitor(
        clients=clients,
        storage=storage,
        on_event=_on_event,
        on_alert=_on_alert,
        poll_interval_seconds=cfg.poll_interval_seconds,
        max_subs_per_user=cfg.max_subs_per_user,
        max_concurrency=cfg.max_poll_concurrency,
    )
    tg_bot = ZhihuTelegramBot(
        config=cfg,
        clients=clients,
        storage=storage,
        monitor=monitor,
    )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)
            cleanup.callback(loop.remove_signal_handler, sig)

    await cleanup.enter_async_context(tg_bot.app)
    await tg_bot.setup_commands()
    await tg_bot.app.start()
    cleanup.push_async_callback(tg_bot.app.stop)
    if tg_bot.app.updater is None:
        raise RuntimeError("缺少 Telegram Updater")
    await tg_bot.app.updater.start_polling(drop_pending_updates=False)
    cleanup.push_async_callback(tg_bot.app.updater.stop)
    monitor.start()
    cleanup.push_async_callback(monitor.stop)

    me = await tg_bot.app.bot.get_me()
    users = storage.list_users()
    proxy_ready_cnt = sum(1 for u in users if u.proxy_url)
    logged_in_cnt = sum(1 for u in users if u.session.is_logged_in)
    logging.getLogger(__name__).info(
        "Service running: Telegram=@%s | Users=%d (proxy_ready=%d, logged_in=%d) | Subscriptions=%d",
        me.username,
        len(users),
        proxy_ready_cnt,
        logged_in_cnt,
        storage.count_all_subscriptions(),
    )

    await stop_event.wait()
    logging.getLogger(__name__).info("Shutting down service...")


def main() -> None:
    _configure_logging()
    try:
        asyncio.run(run_service())
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
