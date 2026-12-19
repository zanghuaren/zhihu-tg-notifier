from __future__ import annotations

from zhihu_bot.bot.views import (
    fmt_followers,
    fmt_time,
    format_feed_event_html,
    render_login_panel,
    render_proxy_panel,
    render_start_panel,
    render_sub_detail_panel,
    render_sub_list_panel,
)
from zhihu_bot.parser import EventCategory, FeedEvent, SubscriptionMode
from zhihu_bot.storage import Subscription, UserRecord
from zhihu_bot.zhihu_client import AuthToken, ZhihuSession


def _make_user(*, proxy_url: str = "", paused_reason: str = "") -> UserRecord:
    return UserRecord(
        tg_user_id=42,
        chat_id=42,
        proxy_url=proxy_url,
        session=ZhihuSession.new_for_user(seed_key=42),
        paused_reason=paused_reason,
        last_poll_at=1797579000,
        created_at=1797500000,
        updated_at=1797579000,
    )


def _make_sub() -> Subscription:
    return Subscription(
        tg_user_id=42,
        member_id="m_123",
        url_token="alice-demo",
        name="Alice <Test>",
        headline="Writer & Engineer",
        follower_count=12500,
        mode=SubscriptionMode.ORIGIN,
        enabled=True,
        last_activity_at=1797579000,
        last_checked_at=1797579100,
        created_at=1797500000,
    )


def test_format_helpers_and_html_escaping() -> None:
    assert fmt_time(0) == "-"
    assert fmt_followers(950) == "950 关注"
    assert fmt_followers(12500) == "1.2 万关注"

    event = FeedEvent(
        event_id="ev1",
        member_id="m1",
        author_name="<script>Author</script>",
        verb="MEMBER_ANSWER_QUESTION",
        action_text="回答了问题",
        category=EventCategory.ORIGIN,
        target_type="answer",
        target_id="a1",
        target_key="answer:a1",
        target_author_id="m1",
        is_self_interaction=False,
        is_sticky=False,
        created_time=1797579000,
        title="A & B <Question>",
        excerpt="1 < 2 & 3 > 2",
        url='https://www.zhihu.com/question/1/answer/a1?x="1"',
    )
    rendered = format_feed_event_html(event)
    assert "<script>" not in rendered
    assert "&lt;script&gt;Author&lt;/script&gt;" in rendered
    assert "A &amp; B &lt;Question&gt;" in rendered
    assert "1 &lt; 2 &amp; 3 &gt; 2" in rendered
    assert "&quot;1&quot;" in rendered


def test_panel_renderers_mask_credentials_and_escape_fields() -> None:
    no_proxy_user = _make_user(proxy_url="")
    sess = no_proxy_user.session
    text, _ = render_start_panel(no_proxy_user, sess, subs_count=0)
    assert "未配置" in text

    proxied_user = _make_user(proxy_url="socks5://alice:supersecret@1.1.1.1:1080")
    proxy_text, _ = render_proxy_panel(proxied_user, sess)
    assert "supersecret" not in proxy_text
    proxy_code = "<code>socks5://alice:***@1.1.1.1:1080</code>"
    assert f"地址： {proxy_code}" in proxy_text

    sess.token = AuthToken(
        access_token="tok",
        refresh_token="ref",
        expires_at=1999999999,
        uid="u1",
        user_name="<b>Bob</b>",
        url_token="bob-demo",
    )
    login_text, _ = render_login_panel(proxied_user, sess)
    assert "supersecret" not in login_text
    assert "&lt;b&gt;Bob&lt;/b&gt;" in login_text

    sub = _make_sub()
    list_text, _ = render_sub_list_panel(proxied_user, [sub])
    assert "订阅列表" in list_text

    detail_text, _ = render_sub_detail_panel(sub)
    assert "Alice &lt;Test&gt;" in detail_text
    assert "Writer &amp; Engineer" in detail_text
    assert "1.2 万关注" in detail_text


def test_account_panel_spacing_outside_code() -> None:
    user = _make_user(proxy_url="socks5://alice:pass@1.1.1.1:1080")
    session = user.session
    proxy = "代理： <code>socks5://alice:***@1.1.1.1:1080</code>"
    device = f"机型：\u2009<code>{session.device.brand} {session.device.model}</code>"
    for token in (None, AuthToken(access_token="tok", refresh_token="ref", expires_at=1999999999)):
        session.token = token
        login, _ = render_login_panel(user, session)
        start, _ = render_start_panel(user, session, subs_count=0)
        assert device in login.splitlines()
        assert proxy in login.splitlines()
        assert proxy in start.splitlines()
        if token:
            assert f"有效至： <code>{fmt_time(token.expires_at)}</code>" in login.splitlines()
