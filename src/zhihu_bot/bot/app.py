from __future__ import annotations

import contextlib
import html
import logging
import time
from dataclasses import dataclass
from enum import StrEnum

import httpx
from telegram import (
    BotCommand,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    Update,
)
from telegram.constants import ParseMode
from telegram.error import BadRequest, TelegramError
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from ..config import AppConfig
from ..monitor import ActivityMonitor
from ..parser import FeedEvent, SubscriptionMode
from ..storage import Subscription, SubscriptionStorage, UserRecord
from ..zhihu_client import (
    UserClientManager,
    ZhihuApiError,
    ZhihuAuthError,
    ZhihuCaptchaRequiredError,
    ZhihuError,
    ZhihuProxyRequiredError,
    normalize_phone_number,
    validate_proxy_address,
)
from .request import ResilientTelegramRequest
from .sender import TelegramSender
from .views import (
    cancel_kb,
    login_prompt_kb,
    mode_label,
    proxy_prompt_kb,
    render_login_panel,
    render_proxy_panel,
    render_start_panel,
    render_sub_detail_panel,
    render_sub_list_panel,
)

logger = logging.getLogger(__name__)


class InputStep(StrEnum):
    IDLE = "idle"
    AWAIT_PROXY = "await_proxy"
    AWAIT_PHONE = "await_phone"
    AWAIT_SMS_CODE = "await_sms_code"
    AWAIT_SUB_INPUT = "await_sub_input"


@dataclass(slots=True)
class ChatFlowState:
    step: InputStep = InputStep.IDLE
    pending_phone: str = ""


class ZhihuTelegramBot:
    """Multi-user Telegram interactive bot (/proxy, /login & /sub) and notification pusher."""

    def __init__(
        self,
        *,
        config: AppConfig,
        clients: UserClientManager,
        storage: SubscriptionStorage,
        monitor: ActivityMonitor,
    ) -> None:
        if not config.telegram_bot_token:
            raise ValueError("未配置 ZHIHU_TG_BOT_TOKEN")
        self.config = config
        self.clients = clients
        self.storage = storage
        self.monitor = monitor
        self._flows: dict[int, ChatFlowState] = {}
        self._manual_poll_ts: dict[int, float] = {}

        api_request = ResilientTelegramRequest(
            proxy=config.telegram_proxy_url,
            connect_timeout=15.0,
            read_timeout=30.0,
            write_timeout=20.0,
            max_attempts=3,
        )
        updates_request = ResilientTelegramRequest(
            proxy=config.telegram_proxy_url,
            connect_timeout=15.0,
            read_timeout=45.0,
            write_timeout=20.0,
            max_attempts=1,
        )

        self.app: Application = (
            ApplicationBuilder()
            .token(config.telegram_bot_token)
            .request(api_request)
            .get_updates_request(updates_request)
            .build()
        )
        self._register_handlers()

    def _register_handlers(self) -> None:
        self.app.add_handler(CommandHandler("start", self._on_start))
        self.app.add_handler(CommandHandler("proxy", self._on_proxy_cmd))
        self.app.add_handler(CommandHandler("login", self._on_login_cmd))
        self.app.add_handler(CommandHandler("sub", self._on_sub_cmd))
        self.app.add_handler(CallbackQueryHandler(self._on_callback))
        self.app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self._on_text_input))
        self.app.add_error_handler(self._on_error)

    async def _on_error(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        # Avoid logging repr(update) because message text may contain proxy credentials or OTPs.
        update_id = getattr(update, "update_id", None)
        chat = getattr(update, "effective_chat", None)
        chat_id = getattr(chat, "id", None)
        logger.error(
            "Telegram update handler error (update_id=%r, chat_id=%r): %s",
            update_id,
            chat_id,
            type(context.error).__name__,
        )

    async def setup_commands(self) -> None:
        await self.app.bot.set_my_commands(
            [
                BotCommand("sub", "订阅管理"),
                BotCommand("login", "账号状态"),
                BotCommand("proxy", "代理配置"),
            ]
        )

    def _resolve_private_user(self, update: Update) -> UserRecord | None:
        user = update.effective_user
        chat = update.effective_chat
        if user is None or chat is None or chat.type != "private":
            return None
        return self.storage.ensure_user(user.id, chat.id)

    async def _reject_non_private(self, update: Update) -> None:
        if update.effective_message:
            await update.effective_message.reply_text("请私聊机器人使用。")

    def _get_flow(self, tg_user_id: int) -> ChatFlowState:
        flow = self._flows.get(tg_user_id)
        if flow is None:
            flow = ChatFlowState()
            self._flows[tg_user_id] = flow
        return flow

    def _reset_flow(self, tg_user_id: int) -> None:
        self._flows.pop(tg_user_id, None)

    def _proxy_panel(
        self, tg_user_id: int, extra_note: str = ""
    ) -> tuple[str, InlineKeyboardMarkup]:
        user = self.storage.ensure_user(tg_user_id)
        sess = self.clients.get_client(tg_user_id).session
        return render_proxy_panel(user, sess, extra_note=extra_note)

    def _login_panel(
        self, tg_user_id: int, extra_note: str = ""
    ) -> tuple[str, InlineKeyboardMarkup]:
        user = self.storage.ensure_user(tg_user_id)
        sess = self.clients.get_client(tg_user_id).session
        return render_login_panel(user, sess, extra_note=extra_note)

    def _sub_list_panel(
        self, tg_user_id: int, extra_note: str = ""
    ) -> tuple[str, InlineKeyboardMarkup]:
        user = self.storage.ensure_user(tg_user_id)
        subs = self.storage.list_subscriptions(tg_user_id)
        return render_sub_list_panel(user, subs, extra_note=extra_note)

    # -------------------- Push Notifications --------------------

    async def push_feed_event(self, sub: Subscription, event: FeedEvent) -> None:
        await TelegramSender(self.app.bot, self.storage).push_feed_event(sub, event)

    async def push_system_alert(self, tg_user_id: int, message: str) -> None:
        await TelegramSender(self.app.bot, self.storage).push_system_alert(tg_user_id, message)

    async def _edit_or_reply(
        self,
        target_msg: Message,
        text: str,
        reply_markup: InlineKeyboardMarkup | None = None,
        *,
        prefer_edit: bool = True,
    ) -> None:
        if prefer_edit:
            try:
                await target_msg.edit_text(
                    text=text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=reply_markup,
                    disable_web_page_preview=True,
                )
                return
            except BadRequest as exc:
                if "Message is not modified" in str(exc):
                    return
        await target_msg.reply_text(
            text=text,
            parse_mode=ParseMode.HTML,
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )

    # -------------------- Command & Callback Handlers --------------------

    async def _on_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = self._resolve_private_user(update)
        if user is None:
            await self._reject_non_private(update)
            return
        self._reset_flow(user.tg_user_id)
        msg = update.effective_message
        if msg is None:
            return

        sess = self.clients.get_client(user.tg_user_id).session
        subs_cnt = self.storage.count_subscriptions(user.tg_user_id)
        text, kb = render_start_panel(user, sess, subs_cnt)
        await msg.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)

    async def _on_proxy_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = self._resolve_private_user(update)
        if user is None:
            await self._reject_non_private(update)
            return
        self._reset_flow(user.tg_user_id)
        msg = update.effective_message
        if msg is None:
            return

        if context.args:
            await self._handle_proxy_input(
                user.tg_user_id,
                msg,
                " ".join(context.args),
                interactive=False,
            )
            return

        text, kb = self._proxy_panel(user.tg_user_id)
        await msg.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)

    async def _on_login_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = self._resolve_private_user(update)
        if user is None:
            await self._reject_non_private(update)
            return
        self._reset_flow(user.tg_user_id)
        msg = update.effective_message
        if msg is None:
            return
        if not user.proxy_url:
            await msg.reply_text("请先配置代理。", reply_markup=proxy_prompt_kb())
            return
        text, kb = self._login_panel(user.tg_user_id)
        await msg.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)

    async def _on_sub_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = self._resolve_private_user(update)
        if user is None:
            await self._reject_non_private(update)
            return
        self._reset_flow(user.tg_user_id)
        msg = update.effective_message
        if msg is None:
            return
        if not user.proxy_url:
            await msg.reply_text("请先配置代理。", reply_markup=proxy_prompt_kb())
            return

        if context.args:
            await self._handle_add_subscription_input(
                user.tg_user_id,
                msg,
                " ".join(context.args),
            )
            return

        text, kb = self._sub_list_panel(user.tg_user_id)
        await msg.reply_text(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
            disable_web_page_preview=True,
        )

    async def _on_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None:
            return
        user = self._resolve_private_user(update)
        if user is None:
            await query.answer("请私聊机器人使用", show_alert=True)
            return

        uid = user.tg_user_id
        data = query.data or ""
        msg = query.message
        if not isinstance(msg, Message):
            await query.answer()
            return

        if data.startswith("cancel:"):
            self._reset_flow(uid)
            await query.answer("已取消")
            target_panel = data.removeprefix("cancel:")
            if target_panel == "proxy:panel" or not user.proxy_url:
                text, kb = self._proxy_panel(uid)
            elif target_panel == "auth:panel":
                text, kb = self._login_panel(uid)
            else:
                text, kb = self._sub_list_panel(uid)
            await self._edit_or_reply(msg, text, kb)
            return

        if data.startswith("proxy:"):
            await self._proxy_callback(user, query, msg, data)
            return
        # Mandatory proxy gate for all other features (/login, /sub, polling, etc.)
        if not user.proxy_url:
            self._reset_flow(uid)
            await query.answer("请先配置代理", show_alert=True)
            await self._edit_or_reply(msg, "请先配置代理。", proxy_prompt_kb())
            return

        if data.startswith("auth:"):
            await self._auth_callback(uid, query, msg, data)
        elif data.startswith("sub:"):
            await self._subscription_callback(uid, query, msg, data)
        else:
            await query.answer()

    async def _proxy_callback(
        self, user: UserRecord, query: CallbackQuery, msg: Message, data: str
    ) -> None:
        uid = user.tg_user_id
        if data == "proxy:panel":
            self._reset_flow(uid)
            await query.answer()
            text, kb = self._proxy_panel(uid)
            await self._edit_or_reply(msg, text, kb)
            return

        if data == "proxy:set":
            flow = self._get_flow(uid)
            flow.step = InputStep.AWAIT_PROXY
            flow.pending_phone = ""
            await query.answer()
            await self._edit_or_reply(
                msg,
                "发送代理地址（http:// 或 socks5://）：",
                cancel_kb("proxy:panel"),
            )
            return

        if data == "proxy:test":
            if not user.proxy_url:
                await query.answer("请先设置代理", show_alert=True)
                text, kb = self._proxy_panel(uid)
                await self._edit_or_reply(msg, text, kb)
                return
            await query.answer("正在检测...")
            try:
                async with self.clients.user_lock(uid):
                    latency_ms = await self.clients.get_client(uid).probe_connectivity()
                note = f"连通正常（{latency_ms} ms）"
            except Exception as exc:
                note = f"连接失败：{html.escape(str(exc))}"
            text, kb = self._proxy_panel(uid, extra_note=note)
            await self._edit_or_reply(msg, text, kb)
            return

        if data == "proxy:clear":
            self._reset_flow(uid)
            async with self.clients.user_lock(uid):
                self.storage.set_user_proxy(uid, "")
                self.monitor.invalidate_feed(uid)
                await self.clients.invalidate_client(uid)
            await query.answer("已清除代理")
            text, kb = self._proxy_panel(uid, extra_note="已清除代理")
            await self._edit_or_reply(msg, text, kb)
            return

        await query.answer()

    async def _auth_callback(self, uid: int, query: CallbackQuery, msg: Message, data: str) -> None:
        if data == "auth:panel":
            self._reset_flow(uid)
            await query.answer()
            text, kb = self._login_panel(uid)
            await self._edit_or_reply(msg, text, kb)
            return

        if data == "auth:check":
            client = self.clients.get_client(uid)
            if not client.session.is_logged_in:
                await query.answer("请先登录", show_alert=True)
                text, kb = self._login_panel(uid)
                await self._edit_or_reply(msg, text, kb)
                return
            await query.answer("正在验证...")
            try:
                async with self.clients.user_lock(uid):
                    me = await client.get_self_profile()
                    name = str(me.get("name") or "")
                    if client.session.token and name:
                        client.session.token.user_name = name
                        client.store.save(client.session)
                self.storage.set_user_paused(uid, "")
                self.monitor.invalidate_feed(uid)
                note = f"状态正常（{html.escape(name or '有效')}）"
            except (ZhihuCaptchaRequiredError, ZhihuAuthError) as exc:
                self.storage.set_user_paused(uid, "需要重新验证知乎账号")
                note = f"校验失败：{html.escape(str(exc))}"
            except Exception as exc:
                note = f"校验失败：{html.escape(str(exc))}"
            text, kb = self._login_panel(uid, extra_note=note)
            await self._edit_or_reply(msg, text, kb)
            return

        if data == "auth:logout":
            self._reset_flow(uid)
            client = self.clients.get_client(uid)
            async with self.clients.user_lock(uid):
                client.logout()
                self.monitor.invalidate_feed(uid)
            self.storage.set_user_paused(uid, "")
            await query.answer("已退出登录")
            text, kb = self._login_panel(uid, extra_note="已退出登录")
            await self._edit_or_reply(msg, text, kb)
            return

        if data == "auth:sms":
            flow = self._get_flow(uid)
            flow.step = InputStep.AWAIT_PHONE
            flow.pending_phone = ""
            await query.answer()
            await self._edit_or_reply(
                msg,
                "发送登录手机号：",
                cancel_kb("auth:panel"),
            )
            return

        await query.answer()

    async def _subscription_callback(
        self, uid: int, query: CallbackQuery, msg: Message, data: str
    ) -> None:
        if data == "sub:list":
            self._reset_flow(uid)
            await query.answer()
            text, kb = self._sub_list_panel(uid)
            await self._edit_or_reply(msg, text, kb)
            return

        if data == "sub:add":
            client = self.clients.get_client(uid)
            if not client.session.is_logged_in:
                await query.answer("请先登录知乎账号", show_alert=True)
                await self._edit_or_reply(msg, "请先登录知乎账号。", login_prompt_kb())
                return
            flow = self._get_flow(uid)
            flow.step = InputStep.AWAIT_SUB_INPUT
            await query.answer()
            await self._edit_or_reply(
                msg,
                "发送知乎主页链接或 url_token：",
                cancel_kb("sub:list"),
            )
            return

        if data == "sub:poll":
            client = self.clients.get_client(uid)
            if not client.session.is_logged_in:
                await query.answer("请先登录知乎账号", show_alert=True)
                await self._edit_or_reply(msg, "请先登录知乎账号。", login_prompt_kb())
                return

            now_mono = time.monotonic()
            last_manual = self._manual_poll_ts.get(uid)
            if (
                last_manual is not None
                and now_mono - last_manual < self.config.manual_poll_cooldown_seconds
            ):
                await query.answer("操作频繁，请稍后再试", show_alert=True)
                return
            self._manual_poll_ts[uid] = now_mono

            await query.answer("正在巡检...")
            summary = await self.monitor.poll_user_once(uid)
            if summary.paused_reason:
                note = f"巡检暂停：{html.escape(summary.paused_reason)}"
            else:
                note = (
                    f"巡检完成：检查 {summary.checked_users} 人，新增 {summary.pushed_events} 条"
                    + (f"，失败 {summary.failed_users} 人" if summary.failed_users else "")
                )
            text, kb = self._sub_list_panel(uid, extra_note=note)
            await self._edit_or_reply(msg, text, kb)
            return

        if data.startswith("sub:v:"):
            member_id = data.removeprefix("sub:v:")
            sub = self.storage.get_subscription(uid, member_id)
            await query.answer()
            if sub is None:
                text, kb = self._sub_list_panel(uid, extra_note="订阅不存在")
            else:
                text, kb = render_sub_detail_panel(sub)
            await self._edit_or_reply(msg, text, kb)
            return

        if data.startswith("sub:m:"):
            member_id = data.removeprefix("sub:m:")
            sub = self.storage.get_subscription(uid, member_id)
            if sub is None:
                await query.answer("订阅不存在", show_alert=True)
                text, kb = self._sub_list_panel(uid)
                await self._edit_or_reply(msg, text, kb)
                return
            new_mode = (
                SubscriptionMode.ALL
                if sub.mode == SubscriptionMode.ORIGIN
                else SubscriptionMode.ORIGIN
            )
            updated = self.storage.set_mode(uid, member_id, new_mode)
            if updated is None:
                await query.answer("订阅不存在", show_alert=True)
                text, kb = self._sub_list_panel(uid)
            else:
                await query.answer(f"已切换为{mode_label(new_mode)}")
                text, kb = render_sub_detail_panel(updated)
            await self._edit_or_reply(msg, text, kb)
            return

        if data.startswith("sub:t:"):
            member_id = data.removeprefix("sub:t:")
            sub = self.storage.get_subscription(uid, member_id)
            if sub is None:
                await query.answer("订阅不存在", show_alert=True)
                text, kb = self._sub_list_panel(uid)
                await self._edit_or_reply(msg, text, kb)
                return
            updated = self.storage.set_enabled(uid, member_id, not sub.enabled)
            if updated is None:
                await query.answer("订阅不存在", show_alert=True)
                text, kb = self._sub_list_panel(uid)
            else:
                await query.answer("已恢复" if updated.enabled else "已暂停")
                text, kb = render_sub_detail_panel(updated)
            await self._edit_or_reply(msg, text, kb)
            return

        if data.startswith("sub:d:"):
            member_id = data.removeprefix("sub:d:")
            sub = self.storage.get_subscription(uid, member_id)
            await query.answer()
            if sub is None:
                text, kb = self._sub_list_panel(uid)
                await self._edit_or_reply(msg, text, kb)
                return
            confirm_kb = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("确认取消", callback_data=f"sub:dc:{sub.member_id}"),
                        InlineKeyboardButton("返回", callback_data=f"sub:v:{sub.member_id}"),
                    ]
                ]
            )
            await self._edit_or_reply(
                msg,
                f"确认取消订阅 <b>{html.escape(sub.name)}</b>？",
                confirm_kb,
            )
            return

        if data.startswith("sub:dc:"):
            member_id = data.removeprefix("sub:dc:")
            sub = self.storage.get_subscription(uid, member_id)
            removed_name = sub.name if sub else member_id
            self.storage.remove_subscription(uid, member_id)
            self.monitor.invalidate_feed(uid)
            await query.answer("已取消订阅")
            text, kb = self._sub_list_panel(
                uid,
                extra_note=f"已取消订阅：{html.escape(removed_name)}",
            )
            await self._edit_or_reply(msg, text, kb)
            return

        await query.answer()

    # -------------------- Text Flow Handlers --------------------

    async def _on_text_input(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = self._resolve_private_user(update)
        if user is None:
            return
        msg = update.effective_message
        if msg is None or not msg.text:
            return

        uid = user.tg_user_id
        raw_text = msg.text.strip()
        flow = self._get_flow(uid)

        if flow.step == InputStep.AWAIT_PROXY:
            await self._handle_proxy_input(uid, msg, raw_text, interactive=True)
            return

        if not user.proxy_url:
            self._reset_flow(uid)
            await msg.reply_text("请先发送 /proxy 配置代理。", reply_markup=proxy_prompt_kb())
            return

        if flow.step == InputStep.AWAIT_PHONE:
            await self._handle_phone_input(uid, msg, raw_text)
            return

        if flow.step == InputStep.AWAIT_SMS_CODE:
            await self._handle_sms_code_input(uid, msg, raw_text)
            return

        if flow.step == InputStep.AWAIT_SUB_INPUT:
            self._reset_flow(uid)
            await self._handle_add_subscription_input(uid, msg, raw_text)
            return

        if "zhihu.com/people/" in raw_text or "zhihu.com/org/" in raw_text:
            await self._handle_add_subscription_input(uid, msg, raw_text)
            return

        await msg.reply_text("发送 /sub 管理订阅，或直接粘贴知乎主页链接。")

    async def _handle_proxy_input(
        self,
        tg_user_id: int,
        msg: Message,
        raw_proxy: str,
        *,
        interactive: bool = True,
    ) -> None:
        try:
            normalized = await validate_proxy_address(
                raw_proxy,
                allow_private=self.config.allow_private_proxy,
            )
        except ZhihuError as exc:
            if interactive:
                await msg.reply_text(
                    f"代理无效：{html.escape(str(exc))}\n请重新发送代理地址：",
                    parse_mode=ParseMode.HTML,
                    reply_markup=cancel_kb("proxy:panel"),
                )
            else:
                await msg.reply_text(
                    f"代理无效：{html.escape(str(exc))}",
                    parse_mode=ParseMode.HTML,
                )
            return

        status_msg: Message | None = None
        with contextlib.suppress(TelegramError):
            status_msg = await msg.reply_text("正在验证代理...")

        try:
            async with self.clients.user_lock(tg_user_id):
                latency_ms = await self.clients.probe_candidate_proxy(tg_user_id, normalized)
                self.storage.set_user_proxy(tg_user_id, normalized)
                self.monitor.invalidate_feed(tg_user_id)
                await self.clients.invalidate_client(tg_user_id)
        except Exception as exc:
            if interactive:
                err_text = f"代理连接失败：{html.escape(str(exc))}\n请重新发送代理地址："
                err_kb: InlineKeyboardMarkup | None = cancel_kb("proxy:panel")
            else:
                err_text = f"代理连接失败：{html.escape(str(exc))}"
                err_kb = None
            if status_msg is not None:
                await self._edit_or_reply(status_msg, err_text, err_kb)
            else:
                await self._edit_or_reply(msg, err_text, err_kb, prefer_edit=False)
            return

        self._reset_flow(tg_user_id)
        text, kb = self._proxy_panel(tg_user_id, extra_note=f"代理已生效（{latency_ms} ms）")
        if status_msg is not None:
            await self._edit_or_reply(status_msg, text, kb)
        else:
            await self._edit_or_reply(msg, text, kb, prefer_edit=False)

    async def _handle_phone_input(
        self,
        tg_user_id: int,
        msg: Message,
        raw_phone: str,
    ) -> None:
        client = self.clients.get_client(tg_user_id)
        try:
            normalized = normalize_phone_number(raw_phone)
            async with self.clients.user_lock(tg_user_id):
                await client.send_sms_code(normalized)
        except ZhihuProxyRequiredError:
            self._reset_flow(tg_user_id)
            await msg.reply_text("请先配置代理。", reply_markup=proxy_prompt_kb())
            return
        except ZhihuAuthError:
            self.storage.set_user_paused(tg_user_id, "需要重新验证知乎账号")
            self._reset_flow(tg_user_id)
            await msg.reply_text("账号验证失败，轮询已暂停，请发送 /login 重新登录。")
            return
        except ZhihuCaptchaRequiredError as exc:
            self.storage.set_user_paused(tg_user_id, "需要人工验证")
            self._reset_flow(tg_user_id)
            await msg.reply_text(f"触发图形验证，已停止请求：{exc}")
            return
        except (ZhihuApiError, ZhihuError, httpx.HTTPError) as exc:
            await msg.reply_text(
                f"发送失败：{html.escape(str(exc))}\n请重新输入手机号：",
                parse_mode=ParseMode.HTML,
                reply_markup=cancel_kb("auth:panel"),
            )
            return

        flow = self._get_flow(tg_user_id)
        flow.step = InputStep.AWAIT_SMS_CODE
        flow.pending_phone = normalized
        await msg.reply_text(
            f"验证码已发送至 <code>{html.escape(normalized)}</code>，回复 6 位验证码：",
            parse_mode=ParseMode.HTML,
            reply_markup=cancel_kb("auth:panel"),
        )

    async def _handle_sms_code_input(
        self,
        tg_user_id: int,
        msg: Message,
        raw_code: str,
    ) -> None:
        flow = self._get_flow(tg_user_id)
        phone = flow.pending_phone
        client = self.clients.get_client(tg_user_id)
        try:
            async with self.clients.user_lock(tg_user_id):
                tok = await client.login_with_sms_code(phone, raw_code)
                self.monitor.invalidate_feed(tg_user_id)
        except ZhihuProxyRequiredError:
            self._reset_flow(tg_user_id)
            await msg.reply_text("请先配置代理。", reply_markup=proxy_prompt_kb())
            return
        except ZhihuAuthError:
            self.storage.set_user_paused(tg_user_id, "需要重新验证知乎账号")
            self._reset_flow(tg_user_id)
            await msg.reply_text("账号验证失败，轮询已暂停，请发送 /login 重新登录。")
            return
        except ZhihuCaptchaRequiredError as exc:
            self.storage.set_user_paused(tg_user_id, "需要人工验证")
            self._reset_flow(tg_user_id)
            await msg.reply_text(f"触发图形验证，已停止请求：{exc}")
            return
        except (ZhihuApiError, ZhihuError, httpx.HTTPError) as exc:
            await msg.reply_text(
                f"登录失败：{html.escape(str(exc))}\n请重新输入验证码：",
                parse_mode=ParseMode.HTML,
                reply_markup=cancel_kb("auth:panel"),
            )
            return

        self._reset_flow(tg_user_id)
        self.storage.set_user_paused(tg_user_id, "")
        text, kb = self._login_panel(
            tg_user_id,
            extra_note=f"登录成功：{html.escape(tok.user_name or tok.uid)}",
        )
        await msg.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)

    async def _handle_add_subscription_input(
        self,
        tg_user_id: int,
        msg: Message,
        raw_input: str,
    ) -> None:
        targets = list(dict.fromkeys(part.strip() for part in raw_input.split() if part.strip()))
        if not targets:
            return

        if not self.storage.get_user_proxy(tg_user_id):
            await msg.reply_text("请先配置代理。", reply_markup=proxy_prompt_kb())
            return

        client = self.clients.get_client(tg_user_id)
        if not client.session.is_logged_in:
            await msg.reply_text("请先登录知乎账号。", reply_markup=login_prompt_kb())
            return

        status_msg: Message | None = None
        try:
            status_msg = await msg.reply_text("正在获取用户信息...")
        except TelegramError as exc:
            logger.warning("Subscription progress reply failed (%s)", type(exc).__name__)

        last_sub: Subscription | None = None
        notes: list[str] = []

        for item in targets:
            try:
                sub, created_new = await self.monitor.add_or_refresh_subscription(
                    tg_user_id,
                    item,
                )
                last_sub = sub
                action_word = "已添加" if created_new else "已更新"
                logger.info(
                    "Subscription %s for tg_user_id=%d: %s (%s, mode=%s)",
                    action_word,
                    tg_user_id,
                    sub.name,
                    sub.url_token,
                    sub.mode.value,
                )
                notes.append(f"{action_word}：{html.escape(sub.name)}")
            except (ZhihuProxyRequiredError, ZhihuAuthError, ZhihuCaptchaRequiredError) as exc:
                logger.warning(
                    "Subscription paused for %d (%s)",
                    tg_user_id,
                    type(exc).__name__,
                )
                notes.append(f"<code>{html.escape(item)}</code> 失败：{html.escape(str(exc))}")
                break
            except Exception as exc:
                logger.warning(
                    "Failed adding subscription for %d (%s)", tg_user_id, type(exc).__name__
                )
                notes.append(f"<code>{html.escape(item)}</code> 失败：{html.escape(str(exc))}")

        if len(targets) == 1 and last_sub is not None:
            text, kb = render_sub_detail_panel(last_sub)
        else:
            text, kb = self._sub_list_panel(tg_user_id, extra_note="\n".join(notes))

        if status_msg is not None:
            await self._edit_or_reply(status_msg, text, kb)
        else:
            await self._edit_or_reply(msg, text, kb, prefer_edit=False)
