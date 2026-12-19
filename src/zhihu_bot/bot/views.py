from __future__ import annotations

import datetime as dt
import html

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from ..parser import FeedEvent, SubscriptionMode
from ..storage import Subscription, UserRecord
from ..zhihu_client import ZhihuSession, mask_proxy_url


def fmt_time(epoch_sec: int) -> str:
    if epoch_sec <= 0:
        return "-"
    return dt.datetime.fromtimestamp(epoch_sec).strftime("%Y-%m-%d %H:%M")


def fmt_followers(count: int) -> str:
    if count >= 10000:
        return f"{count / 10000:.1f} 万关注"
    return f"{count} 关注"


def mode_label(mode: SubscriptionMode) -> str:
    return "仅原创" if mode == SubscriptionMode.ORIGIN else "全动态"


def format_feed_event_html(event: FeedEvent) -> str:
    author = html.escape(event.author_name)
    action = html.escape(event.action_text)
    url = html.escape(event.url, quote=True)

    lines = [f"<b>{author}</b> {action}"]
    if event.title:
        title = html.escape(event.title)
        lines.append(f'<a href="{url}"><b>{title}</b></a>')
    if event.excerpt:
        lines.append("")
        lines.append(html.escape(event.excerpt))
    if event.created_time > 0:
        lines.append("")
        lines.append(fmt_time(event.created_time))
    return "\n".join(lines)


def cancel_kb(back_cb: str = "sub:list") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("取消", callback_data=f"cancel:{back_cb}")]])


def proxy_prompt_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("设置代理", callback_data="proxy:set")]])


def login_prompt_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("短信登录", callback_data="auth:sms")]])


def render_start_panel(
    user: UserRecord,
    session: ZhihuSession,
    subs_count: int,
) -> tuple[str, InlineKeyboardMarkup]:
    if not user.proxy_url:
        return "<b>知乎订阅</b>\n\n代理：未配置", proxy_prompt_kb()

    proxy_disp = html.escape(mask_proxy_url(user.proxy_url))
    if session.is_logged_in and session.token:
        account_str = html.escape(session.token.user_name or session.token.uid)
        text = (
            "<b>知乎订阅</b>\n\n"
            f"账号：{account_str}\n"
            f"订阅：{subs_count} 人\n"
            f"代理： <code>{proxy_disp}</code>"
        )
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("订阅管理", callback_data="sub:list"),
                    InlineKeyboardButton("账号状态", callback_data="auth:panel"),
                ],
                [InlineKeyboardButton("代理配置", callback_data="proxy:panel")],
            ]
        )
        return text, kb

    text = f"<b>知乎订阅</b>\n\n代理： <code>{proxy_disp}</code>\n状态：未登录"
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("登录知乎", callback_data="auth:sms"),
                InlineKeyboardButton("代理配置", callback_data="proxy:panel"),
            ]
        ]
    )
    return text, kb


def render_proxy_panel(
    user: UserRecord,
    session: ZhihuSession,
    extra_note: str = "",
) -> tuple[str, InlineKeyboardMarkup]:
    lines: list[str] = ["<b>代理配置</b>"]
    if extra_note:
        lines.extend(["", extra_note])

    lines.append("")
    if user.proxy_url:
        masked = html.escape(mask_proxy_url(user.proxy_url))
        lines.append("状态：已配置")
        lines.append(f"地址： <code>{masked}</code>")
        next_btn = (
            InlineKeyboardButton("订阅管理", callback_data="sub:list")
            if session.is_logged_in
            else InlineKeyboardButton("账号状态", callback_data="auth:panel")
        )
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("检测连通", callback_data="proxy:test"),
                    InlineKeyboardButton("修改代理", callback_data="proxy:set"),
                ],
                [
                    InlineKeyboardButton("清除代理", callback_data="proxy:clear"),
                    next_btn,
                ],
            ]
        )
    else:
        lines.append("状态：未配置")
        kb = proxy_prompt_kb()
    return "\n".join(lines), kb


def render_login_panel(
    user: UserRecord,
    session: ZhihuSession,
    extra_note: str = "",
) -> tuple[str, InlineKeyboardMarkup]:
    dev_str = html.escape(f"{session.device.brand} {session.device.model}")
    # Keep the thin space outside the copyable device text.
    device_line = f"机型：\u2009<code>{dev_str}</code>"
    proxy_str = html.escape(mask_proxy_url(user.proxy_url))

    lines: list[str] = ["<b>知乎账号</b>"]
    if extra_note:
        lines.extend(["", extra_note])

    lines.append("")
    if session.is_logged_in and session.token is not None:
        tok = session.token
        name = html.escape(tok.user_name or "已登录")
        ut = html.escape(tok.url_token or tok.uid)
        lines.append("状态：已登录")
        lines.append(f"账号：{name} (<code>{ut}</code>)")
        lines.append(device_line)
        lines.append(f"代理： <code>{proxy_str}</code>")
        lines.append(f"有效至： <code>{fmt_time(tok.expires_at)}</code>")
        if user.paused_reason:
            lines.extend(["", f"轮询已暂停：{html.escape(user.paused_reason)}"])
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("验证状态", callback_data="auth:check"),
                    InlineKeyboardButton("切换账号", callback_data="auth:sms"),
                ],
                [
                    InlineKeyboardButton("退出登录", callback_data="auth:logout"),
                    InlineKeyboardButton("订阅管理", callback_data="sub:list"),
                ],
                [InlineKeyboardButton("代理配置", callback_data="proxy:panel")],
            ]
        )
    else:
        lines.append("状态：未登录")
        lines.append(device_line)
        lines.append(f"代理： <code>{proxy_str}</code>")
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("短信登录", callback_data="auth:sms")],
                [
                    InlineKeyboardButton("代理配置", callback_data="proxy:panel"),
                    InlineKeyboardButton("订阅管理", callback_data="sub:list"),
                ],
            ]
        )

    return "\n".join(lines), kb


def render_sub_list_panel(
    user: UserRecord,
    subs: list[Subscription],
    extra_note: str = "",
) -> tuple[str, InlineKeyboardMarkup]:
    lines: list[str] = [f"<b>订阅列表</b>（{len(subs)}）"]
    if user.last_poll_at > 0:
        lines.append(f"最近巡检：<code>{fmt_time(user.last_poll_at)}</code>")
    if user.paused_reason:
        lines.append(f"轮询已暂停：{html.escape(user.paused_reason)}")
    if extra_note:
        lines.extend(["", extra_note])

    rows: list[list[InlineKeyboardButton]] = []
    if not subs:
        lines.extend(["", "暂无订阅"])
    else:
        for sub in subs:
            tag = mode_label(sub.mode) if sub.enabled else "已暂停"
            btn_text = f"{sub.name} · {tag}"
            rows.append([InlineKeyboardButton(btn_text, callback_data=f"sub:v:{sub.member_id}")])

    rows.append(
        [
            InlineKeyboardButton("添加订阅", callback_data="sub:add"),
            InlineKeyboardButton("立即巡检", callback_data="sub:poll"),
        ]
    )
    return "\n".join(lines), InlineKeyboardMarkup(rows)


def render_sub_detail_panel(
    sub: Subscription,
    extra_note: str = "",
) -> tuple[str, InlineKeyboardMarkup]:
    profile_url = f"https://www.zhihu.com/people/{html.escape(sub.url_token, quote=True)}"
    status_str = "监控中" if sub.enabled else "已暂停"

    lines: list[str] = [
        f'<b><a href="{profile_url}">{html.escape(sub.name)}</a></b>',
        f"{fmt_followers(sub.follower_count)} · <code>{html.escape(sub.url_token)}</code>",
    ]
    if sub.headline:
        lines.append(html.escape(sub.headline))
    if extra_note:
        lines.extend(["", extra_note])
    lines.extend(
        [
            "",
            f"状态：{status_str}",
            f"模式：{mode_label(sub.mode)}",
            f"最新动态：<code>{fmt_time(sub.last_activity_at)}</code>",
            f"最近检查：<code>{fmt_time(sub.last_checked_at)}</code>",
        ]
    )

    next_mode_label = "全动态" if sub.mode == SubscriptionMode.ORIGIN else "仅原创"
    toggle_status_label = "暂停监控" if sub.enabled else "恢复监控"

    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    f"切换为{next_mode_label}",
                    callback_data=f"sub:m:{sub.member_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    toggle_status_label,
                    callback_data=f"sub:t:{sub.member_id}",
                ),
                InlineKeyboardButton(
                    "取消订阅",
                    callback_data=f"sub:d:{sub.member_id}",
                ),
            ],
            [InlineKeyboardButton("返回列表", callback_data="sub:list")],
        ]
    )
    return "\n".join(lines), kb
