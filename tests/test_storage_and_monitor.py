from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from telegram.error import NetworkError
from telegram.request import HTTPXRequest

from zhihu_bot.bot import ResilientTelegramRequest
from zhihu_bot.monitor import ActivityMonitor
from zhihu_bot.parser import FeedEvent, SubscriptionMode
from zhihu_bot.storage import Subscription, SubscriptionStorage
from zhihu_bot.zhihu_client import (
    AuthToken,
    ZhihuAuthError,
    ZhihuError,
    ZhihuProxyRequiredError,
)


class FakePerUserClient:
    def __init__(
        self,
        uid: int,
        storage: SubscriptionStorage,
        profiles: dict[str, dict[str, Any]],
        feeds: dict[str, list[dict[str, Any]]],
    ) -> None:
        self.uid = uid
        self.store = storage.user_session_store(uid)
        self.session = self.store.load()
        self.profiles = profiles
        self.feeds = feeds
        self.raise_error: Exception | None = None
        self.activity_calls = 0

    def set_logged_in(self, name: str) -> None:
        self.session.token = AuthToken(
            access_token=f"tok_{self.uid}",
            refresh_token=f"ref_{self.uid}",
            expires_at=1999999999,
            uid=str(self.uid),
            user_name=name,
        )
        self.store.save(self.session)

    async def get_user_profile(self, identifier: str) -> dict[str, Any]:
        if self.raise_error:
            raise self.raise_error
        return self.profiles[identifier]

    async def get_user_activities(
        self, member_id: str, *, limit: int = 20, **_: Any
    ) -> dict[str, Any]:
        self.activity_calls += 1
        if self.raise_error:
            raise self.raise_error
        return {"data": list(self.feeds.get(member_id, [])), "paging": {"is_end": True}}


class FakeUserClientManager:
    def __init__(
        self,
        storage: SubscriptionStorage,
        profiles: dict[str, dict[str, Any]],
        feeds: dict[str, list[dict[str, Any]]],
    ) -> None:
        self.storage = storage
        self.profiles = profiles
        self.feeds = feeds
        self.clients: dict[int, FakePerUserClient] = {}
        self.locks: dict[int, asyncio.Lock] = {}

    def get_client(self, tg_user_id: int) -> FakePerUserClient:
        c = self.clients.get(tg_user_id)
        if c is None:
            c = FakePerUserClient(tg_user_id, self.storage, self.profiles, self.feeds)
            self.clients[tg_user_id] = c
        return c

    def user_lock(self, tg_user_id: int) -> asyncio.Lock:
        lock = self.locks.get(tg_user_id)
        if lock is None:
            lock = asyncio.Lock()
            self.locks[tg_user_id] = lock
        return lock

    async def evict_idle(self) -> int:
        return 0


def test_multitenant_user_and_subscription_isolation(tmp_path: Path) -> None:
    storage = SubscriptionStorage(tmp_path / "test.db")
    try:
        u1 = storage.ensure_user(1001, 1001)
        u2 = storage.ensure_user(2002, 2002)

        # Distinct isolated virtual device identities
        assert u1.session.device.guid != u2.session.device.guid
        assert u1.session.device.uuid != u2.session.device.uuid

        storage.upsert_subscription(
            1001,
            member_id="m_shared",
            url_token="creator-a",
            name="答主A",
            mode=SubscriptionMode.ORIGIN,
        )
        storage.upsert_subscription(
            2002,
            member_id="m_shared",
            url_token="creator-a",
            name="答主A",
            mode=SubscriptionMode.ALL,
        )
        storage.mark_targets_seen(1001, "m_shared", ["answer:1"])
        storage.mark_targets_seen(2002, "m_shared", ["answer:1", "article:2"])

        # Removing User 1's subscription must NOT affect User 2's subscription or seen_targets
        assert storage.remove_subscription(1001, "m_shared")
        assert storage.get_subscription(1001, "m_shared") is None
        assert storage.get_seen_targets(1001, "m_shared") == set()

        sub2 = storage.get_subscription(2002, "m_shared")
        assert sub2 is not None
        assert sub2.mode == SubscriptionMode.ALL
        assert storage.get_seen_targets(2002, "m_shared") == {"answer:1", "article:2"}
    finally:
        storage.close()


def test_multitenant_account_scoped_feeds_quota_and_isolated_circuit_breaker(
    tmp_path: Path,
) -> None:
    async def _scenario() -> None:
        storage = SubscriptionStorage(tmp_path / "sub.db")
        profiles: dict[str, dict[str, Any]] = {}
        feeds: dict[str, list[dict[str, Any]]] = {}
        mgr = FakeUserClientManager(storage, profiles, feeds)

        # User 1001 & User 2002 both log in on their isolated devices AND configure proxies
        c1 = mgr.get_client(1001)
        c2 = mgr.get_client(2002)
        c1.set_logged_in("用户甲")
        c2.set_logged_in("用户乙")

        member_id = "uid_hash_zhang"
        profiles["zhang-jia-wei"] = {
            "id": member_id,
            "url_token": "zhang-jia-wei",
            "name": "张佳玮",
            "headline": "写字的人",
            "follower_count": 3460000,
        }
        profiles["other-writer"] = {
            "id": "uid_other",
            "url_token": "other-writer",
            "name": "另一位答主",
            "headline": "",
            "follower_count": 100,
        }

        feeds[member_id] = [
            {
                "id": "100",
                "verb": "MEMBER_CREATE_PIN",
                "action_text": "发布了想法",
                "created_time": 1700000000,
                "is_sticky": True,
                "target": {
                    "id": "pin_old",
                    "type": "pin",
                    "author": {"id": member_id},
                    "content": [],
                },
            },
            {
                "id": "200",
                "verb": "MEMBER_ANSWER_QUESTION",
                "action_text": "回答了问题",
                "created_time": 1790000100,
                "target": {
                    "id": "ans_baseline",
                    "type": "answer",
                    "author": {"id": member_id},
                    "question": {"id": "q1", "title": "旧问题"},
                    "excerpt": "旧回答",
                },
            },
        ]

        delivered_by_user: dict[int, list[FeedEvent]] = {1001: [], 2002: []}
        alerts_by_user: dict[int, list[str]] = {1001: [], 2002: []}

        async def on_event(sub: Subscription, ev: FeedEvent) -> None:
            delivered_by_user[sub.tg_user_id].append(ev)

        async def on_alert(uid: int, msg: str) -> None:
            alerts_by_user[uid].append(msg)

        monitor = ActivityMonitor(
            clients=mgr,  # type: ignore[arg-type]
            storage=storage,
            on_event=on_event,
            on_alert=on_alert,
            max_subs_per_user=1,
            inter_request_delay=(0.0, 0.0),
            feed_cache_ttl_seconds=0.0,
        )

        # 0. Without proxy configured, adding subscriptions and polling are strictly blocked
        with pytest.raises(ZhihuProxyRequiredError):
            await monitor.add_or_refresh_subscription(1001, "zhang-jia-wei")
        no_proxy_poll = await monitor.poll_user_once(1001)
        assert no_proxy_poll.paused_reason == "未配置代理"
        assert c1.activity_calls == 0

        # Configure proxies for both users
        storage.set_user_proxy(1001, "socks5://1.1.1.1:1080")
        storage.set_user_proxy(2002, "socks5://8.8.8.8:1080")

        # 1. Both users subscribe to the same creator; User 1001=ORIGIN, User 2002=ALL
        await monitor.add_or_refresh_subscription(
            1001, "zhang-jia-wei", mode=SubscriptionMode.ORIGIN
        )
        await monitor.add_or_refresh_subscription(2002, "zhang-jia-wei", mode=SubscriptionMode.ALL)

        # Quota check: max_subs_per_user=1 blocks adding a 2nd distinct creator, but allows refreshing existing
        with pytest.raises(ZhihuError, match="上限"):
            await monitor.add_or_refresh_subscription(1001, "other-writer")
        _, created_again = await monitor.add_or_refresh_subscription(1001, "zhang-jia-wei")
        assert not created_again

        # Reset call counters before polling pass
        c1.activity_calls = 0
        c2.activity_calls = 0

        # 2. Creator posts a new original answer + self-collects it + upvotes an external answer
        new_answer_target = {
            "id": "ans_new_1",
            "type": "answer",
            "author": {"id": member_id},
            "question": {"id": "q2", "title": "新问题标题"},
            "excerpt": "新回答摘要",
        }
        feeds[member_id] = [
            feeds[member_id][0],
            {
                "id": "303",
                "verb": "MEMBER_VOTEUP_ANSWER",
                "action_text": "赞同了回答",
                "created_time": 1790000500,
                "target": {
                    "id": "ans_other",
                    "type": "answer",
                    "author": {"id": "someone_else"},
                    "question": {"id": "q3", "title": "别人的问题"},
                    "excerpt": "别人的回答",
                },
            },
            {
                "id": "302",
                "verb": "MEMBER_COLLECT_ANSWER",
                "action_text": "收藏了回答",
                "created_time": 1790000400,
                "target": new_answer_target,
            },
            {
                "id": "301",
                "verb": "MEMBER_ANSWER_QUESTION",
                "action_text": "回答了问题",
                "created_time": 1790000300,
                "target": new_answer_target,
            },
            feeds[member_id][1],
        ]

        summary = await monitor.poll_all_once()
        assert summary.unique_creators == 1
        assert summary.checked_users == 2
        # Authenticated feeds must be acquired in each subscriber’s account.
        assert c1.activity_calls == c2.activity_calls == 1
        # User 1001 (ORIGIN) receives only the 1 original answer; User 2002 (ALL) receives original + external upvote (2)
        assert [e.target_key for e in delivered_by_user[1001]] == ["answer:ans_new_1"]
        assert [e.target_key for e in delivered_by_user[2002]] == [
            "answer:ans_new_1",
            "answer:ans_other",
        ]

        # 3. Isolated circuit breaker: User 1001's token expires (401), while User 2002 remains healthy!
        c1.raise_error = ZhihuAuthError("token 失效", status_code=401)
        feeds[member_id].insert(
            1,
            {
                "id": "401",
                "verb": "MEMBER_CREATE_ARTICLE",
                "action_text": "发表了文章",
                "created_time": 1790000900,
                "target": {
                    "id": "art_99",
                    "type": "article",
                    "author": {"id": member_id},
                    "title": "新专栏文章",
                    "excerpt": "文章内容",
                },
            },
        )

        # Check the failing account first:
        manual_res = await monitor.poll_user_once(1001)
        assert manual_res.paused_reason is not None
        assert len(alerts_by_user[1001]) == 1
        assert len(alerts_by_user[2002]) == 0
        u1_record = storage.get_user(1001)
        u2_record = storage.get_user(2002)
        assert u1_record is not None and u1_record.paused_reason != ""
        assert u2_record is not None and u2_record.paused_reason == ""

        # Global poll skips paused User 1001 and delivers the new article to healthy User 2002!
        summary_after = await monitor.poll_all_once()
        assert summary_after.checked_users == 1
        assert summary_after.pushed_events == 1
        assert delivered_by_user[2002][-1].target_key == "article:art_99"
        assert len(delivered_by_user[1001]) == 1

        # 4. If User 2002 clears their proxy, background polling immediately stops for User 2002 (0 direct connections)
        storage.set_user_proxy(2002, "")
        c2.activity_calls = 0
        summary_no_proxy = await monitor.poll_all_once()
        assert summary_no_proxy.checked_users == 0
        assert c2.activity_calls == 0

        storage.close()

    asyncio.run(_scenario())


def test_resilient_telegram_request_retries_transient_network_error(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    calls = 0

    async def fake_do_request(self, **kwargs):  # type: ignore[no-untyped-def]
        nonlocal calls
        calls += 1
        if calls < 3:
            raise NetworkError("transient proxy drop") from httpx.ConnectError("connect failed")
        return 200, b'{"ok":true,"result":true}'

    monkeypatch.setattr(HTTPXRequest, "do_request", fake_do_request)

    async def _run() -> None:
        req = ResilientTelegramRequest(max_attempts=3)
        status, body = await req.do_request(
            url="https://api.telegram.org/botX/sendMessage",
            method="POST",
        )
        assert status == 200
        assert b'"ok":true' in body
        assert calls == 3

    asyncio.run(_run())
