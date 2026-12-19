"""Select events and track durable delivery separately from feed acquisition."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable

from .parser import EventCategory, FeedEvent, should_deliver_event
from .storage import Subscription, SubscriptionStorage

EventCallback = Callable[[Subscription, FeedEvent], Awaitable[None]]


def stage_events(store: SubscriptionStorage, sub: Subscription, events: list[FeedEvent]) -> None:
    seen = store.get_seen_targets(sub.tg_user_id, sub.member_id, {e.target_key for e in events})
    matched: list[FeedEvent] = []
    skipped: set[str] = set()
    watermark = sub.last_activity_at
    for event in sorted(events, key=lambda e: (e.created_time, e.category != EventCategory.ORIGIN)):
        if not event.is_sticky:
            watermark = max(watermark, event.created_time)
        if event.target_key in seen:
            continue
        if should_deliver_event(
            event, mode=sub.mode, watermark_ts=sub.last_activity_at, seen_target_keys=seen
        ):
            matched.append(event)
            seen.add(event.target_key)
            skipped.discard(event.target_key)
        elif event.created_time >= sub.last_activity_at:
            skipped.add(event.target_key)
    store.stage_delivery(sub, matched, skipped, watermark)


async def deliver_pending(
    store: SubscriptionStorage, sub: Subscription, send: EventCallback
) -> AsyncIterator[FeedEvent]:
    for delivery_id, event in store.pending_events(sub):
        if not store.delivery_active(delivery_id):
            break
        await send(sub, event)
        store.acknowledge_delivery(sub, delivery_id)
        yield event
