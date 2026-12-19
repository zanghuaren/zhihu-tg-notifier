from __future__ import annotations

from zhihu_bot.bot import format_feed_event_html
from zhihu_bot.parser import (
    EventCategory,
    SubscriptionMode,
    parse_activity_item,
    should_deliver_event,
)

AUTHOR_ID = "f9de84865e3e8455a09af78bfe4d1da5"


def test_parse_answer_creation_and_self_collect_dedup() -> None:
    create_raw = {
        "id": "1797579024882",
        "type": "feed",
        "verb": "MEMBER_ANSWER_QUESTION",
        "action_text": "回答了问题",
        "created_time": 1797579024,
        "is_sticky": False,
        "target": {
            "id": 2117280564378088948,
            "type": "answer",
            "author": {"id": AUTHOR_ID, "name": "张佳玮"},
            "question": {"id": 2117184939502343941, "title": "如何评价伦纳德手术？"},
            "excerpt": "<p>莱纳德<b>关节镜手术</b>。两个月后评估。</p>",
            "content": '<p>正文</p><img src="https://pic1.zhimg.com/v2-abc_720w.jpg"/>',
        },
    }
    ev_create = parse_activity_item(
        create_raw, subscribed_member_id=AUTHOR_ID, subscribed_name="张佳玮"
    )
    assert ev_create is not None
    assert ev_create.category == EventCategory.ORIGIN
    assert not ev_create.is_self_interaction
    assert ev_create.target_key == "answer:2117280564378088948"
    assert (
        ev_create.url
        == "https://www.zhihu.com/question/2117184939502343941/answer/2117280564378088948"
    )
    assert ev_create.images == ["https://pic1.zhimg.com/v2-abc_720w.jpg"]
    assert "莱纳德关节镜手术" in ev_create.excerpt

    seen: set[str] = set()
    assert should_deliver_event(
        ev_create,
        mode=SubscriptionMode.ORIGIN,
        watermark_ts=1797500000,
        seen_target_keys=seen,
    )
    seen.add(ev_create.target_key)

    # User then collects or upvotes their OWN answer -> produces a second feed item with a new event id
    self_collect_raw = {
        "id": "1797579099999",
        "type": "feed",
        "verb": "MEMBER_COLLECT_ANSWER",
        "action_text": "收藏了回答",
        "created_time": 1797579099,
        "target": create_raw["target"],
    }
    ev_collect = parse_activity_item(
        self_collect_raw, subscribed_member_id=AUTHOR_ID, subscribed_name="张佳玮"
    )
    assert ev_collect is not None
    assert ev_collect.category == EventCategory.INTERACTION
    assert ev_collect.is_self_interaction
    assert ev_collect.target_key == ev_create.target_key

    # Blocked even in ALL mode (both by target_key dedup AND by self-interaction suppression)
    assert not should_deliver_event(
        ev_collect,
        mode=SubscriptionMode.ALL,
        watermark_ts=1797500000,
        seen_target_keys=set(),
    )
    assert not should_deliver_event(
        ev_collect,
        mode=SubscriptionMode.ALL,
        watermark_ts=1797500000,
        seen_target_keys=seen,
    )


def test_parse_pin_and_empty_verb_follow_question() -> None:
    pin_raw = {
        "id": "1797257584161",
        "verb": "MEMBER_CREATE_PIN",
        "action_text": "发布了想法",
        "created_time": 1797257584,
        "is_sticky": True,
        "target": {
            "id": "2115932059512447552",
            "type": "pin",
            "author": {"id": AUTHOR_ID, "name": "马力"},
            "content": [
                {"type": "text", "content": "<p>在知乎里，我来讲讲微博。</p>"},
                {"type": "image", "original_url": "https://pic2.zhimg.com/v2-pin_orig.jpg"},
            ],
        },
    }
    ev_pin = parse_activity_item(pin_raw, subscribed_member_id=AUTHOR_ID, subscribed_name="马力")
    assert ev_pin is not None
    assert ev_pin.category == EventCategory.ORIGIN
    assert ev_pin.is_sticky
    assert ev_pin.url == "https://www.zhihu.com/pin/2115932059512447552"
    assert "我来讲讲微博" in ev_pin.excerpt
    assert ev_pin.images == ["https://pic2.zhimg.com/v2-pin_orig.jpg"]

    # Old sticky pin (created_time <= watermark_ts) must NOT be delivered
    assert not should_deliver_event(
        ev_pin,
        mode=SubscriptionMode.ORIGIN,
        watermark_ts=1797500000,
        seen_target_keys=set(),
    )
    # Brand-new sticky pin (created_time > watermark_ts) MUST be delivered once
    assert should_deliver_event(
        ev_pin,
        mode=SubscriptionMode.ORIGIN,
        watermark_ts=1797000000,
        seen_target_keys=set(),
    )

    # Empty verb "关注了问题" discovered in live sampling
    follow_q_raw = {
        "id": "1797520163616",
        "verb": "",
        "action_text": "关注了问题",
        "created_time": 1797520163,
        "target": {
            "id": 2116829571647664587,
            "type": "question",
            "title": "胖东来洗发水事件",
            "author": {"id": "other_user_id"},
        },
    }
    ev_follow = parse_activity_item(
        follow_q_raw, subscribed_member_id=AUTHOR_ID, subscribed_name="warfalcon"
    )
    assert ev_follow is not None
    assert ev_follow.category == EventCategory.INTERACTION
    assert not should_deliver_event(
        ev_follow,
        mode=SubscriptionMode.ORIGIN,
        watermark_ts=1797500000,
        seen_target_keys=set(),
    )
    assert should_deliver_event(
        ev_follow,
        mode=SubscriptionMode.ALL,
        watermark_ts=1797500000,
        seen_target_keys=set(),
    )

    rendered = format_feed_event_html(ev_pin)
    assert rendered.startswith("<b>马力</b> 发布了想法")
    assert all(ord(ch) < 0x1F000 for ch in rendered)


def test_parse_activity_handles_malformed_fields_gracefully() -> None:
    raw = {
        "id": "evt_1",
        "verb": "MEMBER_CREATE_PIN",
        "created_time": "not-a-timestamp",
        "target": {
            "id": "pin_1",
            "type": "pin",
            "author": None,
            "content": [{"type": "text", "content": "Hello"}],
            "origin_pin": {
                "author": None,
                "content": [{"type": "text", "content": "Nested"}],
            },
        },
    }
    ev = parse_activity_item(raw, subscribed_member_id="m1")
    assert ev is not None
    assert ev.created_time == 0
    assert "Hello" in ev.excerpt
    assert "原作者" in ev.excerpt
