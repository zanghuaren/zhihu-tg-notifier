from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from weakref import WeakValueDictionary

from .delivery import EventCallback, deliver_pending, stage_events
from .feeds import PAGE_SIZE, FeedReader, parse_page
from .parser import FeedEvent, SubscriptionMode
from .storage import TELEGRAM_UNREACHABLE, Subscription, SubscriptionStorage
from .zhihu_client import (
    UserClientManager,
    ZhihuAuthError,
    ZhihuCaptchaRequiredError,
    ZhihuError,
    ZhihuProxyRequiredError,
)

logger = logging.getLogger(__name__)

AlertCallback = Callable[[int, str], Awaitable[None]]


@dataclass(slots=True)
class PollSummary:
    checked_users: int = 0
    unique_creators: int = 0
    pushed_events: int = 0
    failed_users: int = 0
    paused_reason: str | None = None


class ActivityMonitor:
    """Multi-tenant activity poller with account-scoped polling and durable delivery."""

    def __init__(
        self,
        *,
        clients: UserClientManager,
        storage: SubscriptionStorage,
        on_event: EventCallback,
        on_alert: AlertCallback | None = None,
        poll_interval_seconds: int = 180,
        max_subs_per_user: int = 30,
        max_concurrency: int = 3,
        inter_request_delay: tuple[float, float] = (0.8, 2.0),
        feed_cache_ttl_seconds: float = 45.0,
    ) -> None:
        self.clients = clients
        self.storage = storage
        self.on_event = on_event
        self.on_alert = on_alert
        self.poll_interval_seconds = max(30, poll_interval_seconds)
        self.max_subs_per_user = max(1, max_subs_per_user)
        self.max_concurrency = max(1, max_concurrency)
        self.inter_request_delay = inter_request_delay

        self._global_poll_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._reader = FeedReader(feed_cache_ttl_seconds)
        # Serialize a user's manual and scheduled passes, including sends. Other
        # accounts proceed independently. Feed delivery runs outside the client lock.
        self._passes: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()
        self._slots = asyncio.Semaphore(self.max_concurrency)

    def invalidate_feed(self, uid: int) -> None:
        self._reader.invalidate(uid)

    async def _trip_user_circuit_breaker(self, uid: int, exc: Exception) -> str:
        user = self.storage.get_user(uid)
        if user and user.paused_reason:
            return user.paused_reason
        reason = "需要人工验证" if isinstance(exc, ZhihuCaptchaRequiredError) else "知乎登录已失效"
        self.storage.set_user_paused(uid, reason)
        self.invalidate_feed(uid)
        logger.warning("Polling paused for user %d (%s)", uid, type(exc).__name__)
        if self.on_alert is not None:
            try:
                await self.on_alert(uid, f"{reason}，轮询已暂停。请发送 /login 验证或重新登录。")
            except Exception as error:
                logger.warning("Alert failed for user %d (%s)", uid, type(error).__name__)
        return reason

    async def add_or_refresh_subscription(
        self,
        tg_user_id: int,
        identifier_or_url: str,
        *,
        mode: SubscriptionMode = SubscriptionMode.ORIGIN,
    ) -> tuple[Subscription, bool]:
        async with self.clients.user_lock(tg_user_id):
            user = self.storage.get_user(tg_user_id)
            if not user or not user.proxy_url:
                raise ZhihuProxyRequiredError("请先发送 /proxy 配置代理")
            client = self.clients.get_client(tg_user_id)
            if user.paused_reason or not client.session.is_logged_in:
                raise ZhihuAuthError("请先发送 /login 验证或登录知乎账号")
            try:
                profile = await client.get_user_profile(identifier_or_url)
                member = str(profile.get("id") or "").strip()
                if not member:
                    raise ZhihuError("未能解析知乎用户 ID")
                existing = self.storage.get_subscription(tg_user_id, member)
                name = str(
                    profile.get("name") or profile.get("url_token") or identifier_or_url
                ).strip()
                baseline: list[FeedEvent] = []
                if existing is None:
                    if self.storage.count_subscriptions(tg_user_id) >= self.max_subs_per_user:
                        raise ZhihuError(f"订阅数量已达上限（{self.max_subs_per_user} 人）")
                    response = await client.get_user_activities(member, limit=PAGE_SIZE)
                    baseline = parse_page(response, member, name)
                    self.invalidate_feed(tg_user_id)
            except (ZhihuAuthError, ZhihuCaptchaRequiredError) as exc:
                await self._trip_user_circuit_breaker(tg_user_id, exc)
                raise
            watermark = max(
                (e.created_time for e in baseline if not e.is_sticky and e.created_time > 0),
                default=int(time.time()),
            )
            return self.storage.upsert_subscription(
                tg_user_id,
                member_id=member,
                url_token=str(profile.get("url_token") or identifier_or_url).strip(),
                name=name,
                headline=str(profile.get("headline") or "").strip(),
                follower_count=int(profile.get("follower_count") or 0),
                mode=mode,
                last_activity_at=watermark,
                baseline_keys=(e.target_key for e in baseline),
            )

    def _pause_reason(self, uid: int) -> str:
        user = self.storage.get_user(uid)
        if not user or not user.proxy_url:
            return "未配置代理"
        if user.paused_reason:
            return user.paused_reason
        if not user.session.is_logged_in:
            return "未登录知乎账号"
        return ""

    async def _poll_subscription(
        self, sub: Subscription, summary: PollSummary, delay: bool
    ) -> None:
        uid = sub.tg_user_id
        # Replay an interrupted batch even if the remote feed has since changed.
        async for _ in deliver_pending(self.storage, sub, self.on_event):
            summary.pushed_events += 1
        async with self.clients.user_lock(uid):
            if self._pause_reason(uid):
                return
            current = self.storage.get_subscription(uid, sub.member_id)
            if not current or not current.enabled:
                return
            if delay and self.inter_request_delay[1] > 0:
                await asyncio.sleep(random.uniform(*self.inter_request_delay))
            client = self.clients.get_client(uid)
            try:
                events = await self._reader.read(client, current)
            except (ZhihuAuthError, ZhihuCaptchaRequiredError) as exc:
                await self._trip_user_circuit_breaker(uid, exc)
                raise
            updated = self.storage.get_subscription(uid, sub.member_id)
            if not updated or not updated.enabled or self._pause_reason(uid):
                return
            stage_events(self.storage, updated, events)
        async for _ in deliver_pending(self.storage, updated, self.on_event):
            summary.pushed_events += 1
        summary.checked_users += 1

    async def _poll_user(self, uid: int, *, manual: bool) -> PollSummary:
        summary = PollSummary()
        async with self._passes.setdefault(uid, asyncio.Lock()):
            reason = self._pause_reason(uid)
            if manual and reason == TELEGRAM_UNREACHABLE:
                self.storage.set_user_paused(uid, "")
                reason = self._pause_reason(uid)
            if reason:
                return PollSummary(paused_reason=reason)
            subs = self.storage.list_subscriptions(uid, enabled_only=True)
            summary.unique_creators = len(subs)
            for index, sub in enumerate(subs):
                try:
                    async with self._slots:
                        await self._poll_subscription(sub, summary, delay=not manual or index > 0)
                except Exception as exc:
                    summary.failed_users += 1
                    logger.warning(
                        "Poll failed for user %d, member %s (%s)",
                        uid,
                        sub.member_id,
                        type(exc).__name__,
                    )
                if reason := self._pause_reason(uid):
                    summary.paused_reason = reason
                    break
            if not summary.paused_reason:
                self.storage.update_user_last_poll(uid)
        return summary

    async def poll_user_once(self, tg_user_id: int) -> PollSummary:
        return await self._poll_user(tg_user_id, manual=True)

    async def poll_all_once(self) -> PollSummary:
        async with self._global_poll_lock:
            subs = self.storage.list_pollable_subscriptions()
            uids = {sub.tg_user_id for sub in subs}
            results = await asyncio.gather(*(self._poll_user(uid, manual=False) for uid in uids))
            await self.clients.evict_idle()
            return PollSummary(
                unique_creators=len({sub.member_id for sub in subs}),
                checked_users=sum(r.checked_users for r in results),
                failed_users=sum(r.failed_users for r in results),
                pushed_events=sum(r.pushed_events for r in results),
            )

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run_loop(), name="zhihu-activity-monitor")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run_loop(self) -> None:
        logger.info("ActivityMonitor started (interval=%ss)", self.poll_interval_seconds)
        while not self._stop_event.is_set():
            try:
                summary = await self.poll_all_once()
                if summary.checked_users or summary.failed_users:
                    logger.info(
                        "Poll pass finished: creators=%d subs=%d pushed=%d failed=%d",
                        summary.unique_creators,
                        summary.checked_users,
                        summary.pushed_events,
                        summary.failed_users,
                    )
            except Exception:
                logger.exception("Unexpected error in monitor poll loop")

            jittered_sleep = self.poll_interval_seconds * random.uniform(0.88, 1.12)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=jittered_sleep)
            except TimeoutError:
                continue
