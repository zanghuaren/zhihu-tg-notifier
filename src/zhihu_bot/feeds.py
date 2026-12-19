"""Read a complete, account-scoped activity window before committing any progress."""

from __future__ import annotations

import time
from collections import OrderedDict
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .parser import FeedEvent, parse_activity_item
from .storage import Subscription
from .zhihu_client import ZhihuClient, ZhihuError

PAGE_SIZE = 20
MAX_PAGES = 25


def parse_page(response: dict[str, Any], member: str, name: str) -> list[FeedEvent]:
    items = response.get("data")
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ZhihuError("动态列表格式异常")
    return [
        event
        for item in items
        if (event := parse_activity_item(item, subscribed_member_id=member, subscribed_name=name))
        is not None
    ]


def next_cursor(response: dict[str, Any]) -> tuple[str, int | None] | None:
    paging = response.get("paging") or {}
    if paging.get("is_end") is True:
        return None
    link = paging.get("next")
    if not link:
        if paging.get("is_end") is False or len(response["data"]) >= PAGE_SIZE:
            raise ZhihuError("缺少下一页游标，保留上次进度")
        return None
    # Only pass cursor parameters to the existing client. Never follow a supplied URL.
    query = parse_qs(urlsplit(link).query)
    offsets = query.get("offset")
    if not offsets:
        raise ZhihuError("分页游标无效")
    page = query.get("page_num")
    return offsets[0], int(page[0]) if page else None


class FeedReader:
    def __init__(self, ttl: float) -> None:
        self.ttl = ttl
        self._cache: OrderedDict[tuple[int, str], tuple[float, int, list[FeedEvent]]] = (
            OrderedDict()
        )

    def invalidate(self, uid: int) -> None:
        for key in list(self._cache):
            if key[0] == uid:
                del self._cache[key]

    async def read(self, client: ZhihuClient, sub: Subscription) -> list[FeedEvent]:
        key = sub.tg_user_id, sub.member_id
        entry = self._cache.get(key)
        if entry:
            expires, watermark, cached = entry
            if time.monotonic() < expires and sub.last_activity_at >= watermark:
                self._cache.move_to_end(key)
                return cached
            del self._cache[key]
        seen: set[tuple[str, int | None]] = set()
        cursor = None
        events: list[FeedEvent] = []
        for _ in range(MAX_PAGES):
            if cursor is None:
                response = await client.get_user_activities(sub.member_id, limit=PAGE_SIZE)
            else:
                response = await client.get_user_activities(
                    sub.member_id, limit=PAGE_SIZE, offset=cursor[0], page_num=cursor[1]
                )
            page = parse_page(response, sub.member_id, sub.name)
            events.extend(page)
            if any(
                not e.is_sticky and 0 < e.created_time < sub.last_activity_at - 60 for e in page
            ):
                break
            cursor = next_cursor(response)
            if cursor is None:
                break
            if cursor in seen:
                raise ZhihuError("分页游标重复，保留上次进度")
            seen.add(cursor)
        else:
            raise ZhihuError("超过单次分页上限，保留上次进度")
        if self.ttl > 0 and len(events) <= PAGE_SIZE:
            self._cache[key] = time.monotonic() + self.ttl, sub.last_activity_at, events
            if len(self._cache) > 512:
                self._cache.popitem(last=False)
        return events
