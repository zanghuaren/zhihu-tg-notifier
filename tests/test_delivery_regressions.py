"""Offline regression tests for account isolation, delivery and restart recovery."""

import asyncio
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telegram.error import Forbidden

from test_storage_and_monitor import FakeUserClientManager
from zhihu_bot.bot import ZhihuTelegramBot
from zhihu_bot.monitor import ActivityMonitor
from zhihu_bot.parser import FeedEvent
from zhihu_bot.storage import Subscription, SubscriptionStorage
from zhihu_bot.zhihu_client import ZhihuCaptchaRequiredError

UID = 42


@pytest.fixture
def storage(tmp_path: Path) -> Iterator[SubscriptionStorage]:
    store = SubscriptionStorage(tmp_path / "test.db")
    try:
        yield store
    finally:
        store.close()


def make_monitor(storage: SubscriptionStorage, count: int = 1) -> ActivityMonitor:
    manager = FakeUserClientManager(storage, {}, {})
    manager.get_client(UID).set_logged_in("tester")
    storage.set_user_proxy(UID, "socks5://1.1.1.1:1080")
    for index in range(count):
        member = str(index)
        storage.upsert_subscription(
            UID, member_id=member, url_token=f"writer-{index}", name="Test", last_activity_at=1000
        )
        manager.feeds[member] = [
            {
                "id": "303",
                "verb": "MEMBER_ANSWER_QUESTION",
                "action_text": "回答了问题",
                "created_time": 2000,
                "target": {
                    "id": "42",
                    "type": "answer",
                    "author": {"id": member},
                    "question": {"id": "1", "title": "Title"},
                    "excerpt": "text",
                },
            }
        ]
    return ActivityMonitor(
        clients=manager,  # type: ignore[arg-type]
        storage=storage,
        on_event=AsyncMock(),
        on_alert=AsyncMock(),
        max_concurrency=3,
        inter_request_delay=(0.01, 0.01),
    )


def test_forbidden_preserves_undelivered_event(storage: SubscriptionStorage) -> None:
    monitor = make_monitor(storage)
    # 只使用真实发送方法，跳过 Telegram 应用初始化。
    bot = object.__new__(ZhihuTelegramBot)
    bot.storage = storage
    send = AsyncMock(side_effect=Forbidden("blocked"))
    bot.app = SimpleNamespace(bot=SimpleNamespace(send_message=send))
    monitor.on_event = bot.push_feed_event
    summary = asyncio.run(monitor.poll_all_once())
    send.assert_awaited_once()
    assert storage.get_user(UID).paused_reason
    sub = storage.get_subscription(UID, "0")
    assert (summary.pushed_events, sub.last_activity_at, storage.get_seen_targets(UID, "0")) == (
        0,
        1000,
        set(),
    )


def test_manual_poll_during_background_delivery(storage: SubscriptionStorage) -> None:
    async def run() -> None:
        monitor = make_monitor(storage)
        first_send = asyncio.Event()
        release = asyncio.Event()
        sent: list[str] = []

        async def deliver(sub: Subscription, event: FeedEvent) -> None:
            sent.append(event.target_key)
            first_send.set()
            await release.wait()

        monitor.on_event = deliver
        async with asyncio.timeout(3):
            async with asyncio.TaskGroup() as group:
                group.create_task(monitor.poll_all_once())
                await first_send.wait()
                group.create_task(monitor.poll_user_once(UID))
                # Start the manual pass while the scheduled send is in flight.
                await asyncio.sleep(0)
                release.set()
        assert sent == ["answer:42"]

    asyncio.run(run())


def test_captcha_stops_queued_requests_for_same_user(storage: SubscriptionStorage) -> None:
    monitor = make_monitor(storage, count=3)
    client = monitor.clients.get_client(UID)
    client.raise_error = ZhihuCaptchaRequiredError("test")
    alert = AsyncMock()
    monitor.on_alert = alert
    asyncio.run(monitor.poll_all_once())
    assert storage.get_user(UID).paused_reason
    assert (client.activity_calls, alert.await_count) == (1, 1)


def test_captcha_cannot_be_cleared_by_manual_poll(storage: SubscriptionStorage) -> None:
    monitor = make_monitor(storage)
    client = monitor.clients.get_client(UID)
    client.raise_error = ZhihuCaptchaRequiredError("captcha")
    summary = asyncio.run(monitor.poll_all_once())
    assert summary.failed_users == 1
    client.raise_error = None
    result = asyncio.run(monitor.poll_user_once(UID))
    assert result.paused_reason == storage.get_user(UID).paused_reason
    assert result.paused_reason
    assert client.activity_calls == 1


def test_retry_after_restart_only_sends_unconfirmed_events(tmp_path: Path) -> None:
    path = tmp_path / "restart.db"
    with closing(SubscriptionStorage(path)) as store:
        monitor = make_monitor(store)
        feed = monitor.clients.feeds["0"]
        second = deepcopy(feed[0])
        second["target"]["id"] = "43"
        second["created_time"] = 2010
        feed.insert(0, second)
        monitor.on_event = AsyncMock(side_effect=[None, TimeoutError()])
        summary = asyncio.run(monitor.poll_all_once())
        assert summary.failed_users == 1
        assert summary.pushed_events == 1
        assert store.get_seen_targets(UID, "0") == {"answer:42"}
        assert store.get_subscription(UID, "0").last_activity_at == 1000

    with closing(SubscriptionStorage(path)) as reopened:
        # The remote feed no longer contains either event.
        clients = FakeUserClientManager(reopened, {}, {})
        sender = AsyncMock()
        retry = ActivityMonitor(
            storage=reopened, clients=clients, on_event=sender, inter_request_delay=(0, 0)
        )
        result = asyncio.run(retry.poll_all_once())
        assert result.pushed_events == 1
        sender.assert_awaited_once()
        assert sender.await_args.args[1].target_key == "answer:43"
        sub = reopened.get_subscription(UID, "0")
        assert sub.last_activity_at == 2010
        assert not reopened.pending_events(sub)
        assert reopened.get_seen_targets(UID, "0") == {"answer:42", "answer:43"}


def test_unsubscribe_discards_pending_batch(storage: SubscriptionStorage) -> None:
    monitor = make_monitor(storage)
    monitor.on_event = AsyncMock(side_effect=TimeoutError())
    asyncio.run(monitor.poll_all_once())
    sub = storage.get_subscription(UID, "0")
    assert storage.pending_events(sub)
    storage.remove_subscription(UID, "0")
    assert not storage.pending_events(sub)


def test_catchup_uses_cursor_and_orders_pages(storage: SubscriptionStorage) -> None:
    monitor = make_monitor(storage)
    client = monitor.clients.get_client(UID)
    latest = client.feeds["0"][0]
    older = deepcopy(latest)
    older["target"]["id"] = "41"
    older["created_time"] = 1500
    client.get_user_activities = AsyncMock(
        side_effect=[
            {
                "data": [latest],
                "paging": {
                    "is_end": False,
                    "next": "https://example.org/path?offset=a%2Bb&page_num=2",
                },
            },
            {"data": [older, latest], "paging": {"is_end": True}},
        ]
    )
    summary = asyncio.run(monitor.poll_all_once())
    assert summary.pushed_events == 2
    assert client.get_user_activities.await_args.kwargs == {
        "offset": "a+b",
        "page_num": 2,
        "limit": 20,
    }
    assert [call.args[1].target_id for call in monitor.on_event.await_args_list] == ["41", "42"]
    assert storage.get_subscription(UID, "0").last_activity_at == 2000


@pytest.mark.parametrize("failure", ["missing", "cycle", "network", "malformed"])
def test_incomplete_page_keeps_cursor(storage: SubscriptionStorage, failure: str) -> None:
    monitor = make_monitor(storage)
    client = monitor.clients.get_client(UID)
    page = {"data": client.feeds["0"], "paging": {"is_end": False, "next": "?offset=A"}}
    last = {
        "missing": {"data": [], "paging": {"is_end": False}},
        "cycle": page,
        "network": TimeoutError(),
        "malformed": {"error": "no feed"},
    }[failure]
    client.get_user_activities = AsyncMock(side_effect=[page, last])
    assert asyncio.run(monitor.poll_all_once()).failed_users == 1
    monitor.on_event.assert_not_awaited()
    assert storage.get_subscription(UID, "0").last_activity_at == 1000
    assert not storage.get_seen_targets(UID, "0")


def test_feed_and_cache_never_cross_users(storage: SubscriptionStorage) -> None:
    monitor = make_monitor(storage)
    other = monitor.clients.get_client(43)
    other.set_logged_in("other")
    other.feeds = {"0": []}
    storage.set_user_proxy(43, "socks5://1.1.1.1:1080")
    storage.upsert_subscription(
        43, member_id="0", url_token="writer-0", name="Test", last_activity_at=1000
    )
    asyncio.run(monitor.poll_user_once(UID))
    asyncio.run(monitor.poll_user_once(43))
    monitor.on_event.assert_awaited_once()
    assert monitor.on_event.await_args.args[0].tg_user_id == UID
    assert other.activity_calls == 1
    assert not storage.get_seen_targets(43, "0")


def test_upgrade_unversioned_database(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    with closing(SubscriptionStorage(path)) as store:
        make_monitor(store)
        store.mark_targets_seen(UID, "0", ["answer:old"])
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript("DROP TABLE pending_deliveries; PRAGMA user_version = 0;")
    with closing(SubscriptionStorage(path)) as upgraded:
        assert upgraded.get_seen_targets(UID, "0") == {"answer:old"}
        assert upgraded.get_user(UID).session.is_logged_in
        assert upgraded.pending_events(upgraded.get_subscription(UID, "0")) == []
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        conn.execute("PRAGMA user_version = 99")
    with pytest.raises(RuntimeError, match="99"):
        SubscriptionStorage(path)


def test_refresh_keeps_unread_events(storage: SubscriptionStorage) -> None:
    monitor = make_monitor(storage)
    monitor.clients.profiles["writer-0"] = {"id": "0", "name": "Renamed"}
    sub, created = asyncio.run(monitor.add_or_refresh_subscription(UID, "writer-0"))
    assert not created
    assert sub.last_activity_at == 1000
    assert asyncio.run(monitor.poll_user_once(UID)).pushed_events == 1


def test_telegram_timeout_is_not_immediately_replayed(monkeypatch: pytest.MonkeyPatch) -> None:
    from telegram.error import TimedOut
    from telegram.request import HTTPXRequest

    from zhihu_bot.bot import ResilientTelegramRequest

    async def run() -> None:
        send = AsyncMock(side_effect=TimedOut())
        monkeypatch.setattr(HTTPXRequest, "do_request", send)
        async with ResilientTelegramRequest(max_attempts=3) as request:
            with pytest.raises(TimedOut):
                await request.do_request(url="https://example.org/sendMessage", method="POST")
        send.assert_awaited_once()

    asyncio.run(run())


def test_photo_timeout_does_not_send_duplicate_text(storage: SubscriptionStorage) -> None:
    from telegram.error import TimedOut

    from zhihu_bot.bot.sender import TelegramSender

    monitor = make_monitor(storage)
    telegram = SimpleNamespace(
        send_photo=AsyncMock(side_effect=TimedOut()), send_message=AsyncMock()
    )
    sender = TelegramSender(telegram, storage)

    async def with_photo(sub: Subscription, event: FeedEvent) -> None:
        event.images = ["https://example.org/photo.jpg"]
        await sender.push_feed_event(sub, event)

    monitor.on_event = with_photo
    assert asyncio.run(monitor.poll_all_once()).failed_users == 1
    telegram.send_photo.assert_awaited_once()
    telegram.send_message.assert_not_awaited()
    assert not storage.get_seen_targets(UID, "0")


def test_failed_baseline_rolls_back_subscription(storage: SubscriptionStorage) -> None:
    def broken_keys() -> Iterator[str]:
        yield "answer:first"
        raise RuntimeError("reading baseline")

    with pytest.raises(RuntimeError, match="reading baseline"):
        storage.upsert_subscription(
            UID, member_id="new", url_token="new", name="New", baseline_keys=broken_keys()
        )
    assert storage.get_subscription(UID, "new") is None


def test_captcha_during_initialization_stops_immediately(tmp_path: Path) -> None:
    from zhihu_bot.zhihu_client import SessionStore, ZhihuClient

    async def run() -> None:
        async with ZhihuClient(SessionStore(tmp_path / "session.json")) as client:
            request = AsyncMock(side_effect=ZhihuCaptchaRequiredError("human verification"))
            client.transport.request_json = request
            with pytest.raises(ZhihuCaptchaRequiredError):
                await client.init_udid()
            request.assert_awaited_once()

    asyncio.run(run())


def test_resubscribe_during_send_does_not_replay_old_batch(storage: SubscriptionStorage) -> None:
    monitor = make_monitor(storage)
    feed = monitor.clients.feeds["0"]
    second = deepcopy(feed[0])
    second["target"]["id"] = "43"
    second["created_time"] = 2010
    feed.append(second)
    sent = []

    async def replace_subscription(sub: Subscription, event: FeedEvent) -> None:
        sent.append(event.target_key)
        storage.remove_subscription(UID, sub.member_id)
        storage.upsert_subscription(
            UID, member_id=sub.member_id, url_token="new", name="Replacement", last_activity_at=3000
        )

    monitor.on_event = replace_subscription
    asyncio.run(monitor.poll_all_once())
    assert sent == ["answer:42"]
    assert storage.get_seen_targets(UID, "0") == set()
    assert storage.get_subscription(UID, "0").last_activity_at == 3000


def test_reachable_telegram_replays_blocked_batch(storage: SubscriptionStorage) -> None:
    monitor = make_monitor(storage)
    bot = object.__new__(ZhihuTelegramBot)
    bot.storage = storage
    send = AsyncMock(side_effect=[Forbidden("blocked"), None])
    bot.app = SimpleNamespace(bot=SimpleNamespace(send_message=send))
    monitor.on_event = bot.push_feed_event
    asyncio.run(monitor.poll_all_once())
    assert asyncio.run(monitor.poll_all_once()).pushed_events == 0
    assert asyncio.run(monitor.poll_user_once(UID)).pushed_events == 1
    assert send.await_count == 2
    assert storage.get_user(UID).paused_reason == ""
    assert storage.get_seen_targets(UID, "0") == {"answer:42"}
