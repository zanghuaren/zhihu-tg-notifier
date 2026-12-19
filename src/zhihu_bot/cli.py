#!/usr/bin/env python3
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import sys
from pathlib import Path

from .config import AppConfig
from .storage import SubscriptionStorage
from .zhihu_client import (
    SessionStore,
    SessionStoreProtocol,
    ZhihuApiError,
    ZhihuCaptchaRequiredError,
    ZhihuClient,
    ZhihuError,
    ZhihuProxyRequiredError,
    mask_proxy_url,
    normalize_phone_number,
    parse_and_normalize_proxy_url,
)


def _format_ts(epoch_sec: int) -> str:
    if epoch_sec <= 0:
        return "未知"
    return dt.datetime.fromtimestamp(epoch_sec).strftime("%Y-%m-%d %H:%M:%S")


async def _cmd_init_device(client: ZhihuClient, store_label: str, force: bool) -> int:
    session = await client.ensure_device_initialized(force=force)
    print("[OK] 设备初始化完成")
    print(f"  会话存储 : {store_label}")
    print(f"  代理地址 : {mask_proxy_url(client.transport.proxy_url or '')}")
    print(
        f"  设备机型 : {session.device.brand} {session.device.model} (Android {session.device.os_release})"
    )
    print(f"  x-udid   : {session.udid}")
    print(
        f"  X-ZST-82 : {session.zst_82[:28]}..."
        if len(session.zst_82) > 28
        else f"  X-ZST-82 : {session.zst_82}"
    )
    print(f"  X-ZST-81 : {'已获取' if session.zst_81 else '未设置'}")
    return 0


async def _cmd_status(client: ZhihuClient, store_label: str) -> int:
    session = client.session
    print(f"会话存储 : {store_label}")
    print(f"代理地址 : {mask_proxy_url(client.transport.proxy_url or '')}")
    print(
        f"设备机型 : {session.device.brand} {session.device.model} (Android {session.device.os_release})"
    )
    print(f"x-udid   : {session.udid or '未初始化'}")
    print(f"X-ZST-82 : {'已就绪' if session.zst_82 else '未初始化'}")
    if not session.is_logged_in or session.token is None:
        print("登录状态 : 未登录")
        return 0

    tok = session.token
    print(f"登录状态 : 已保存登录凭证 (过期时间: {_format_ts(tok.expires_at)})")
    if not client.transport.proxy_url:
        print("在线校验 : 跳过 (该用户尚未配置代理，拒绝服务器直连)")
        return 0

    await client.ensure_device_initialized()
    me = await client.get_self_profile()
    name = me.get("name") or tok.user_name or "未知"
    uid = me.get("uid") or me.get("id") or tok.uid
    url_token = me.get("url_token") or tok.url_token
    headline = me.get("headline") or ""
    print(f"当前账号 : {name} (uid={uid}, url_token={url_token})")
    if headline:
        print(f"个人简介 : {headline}")
    return 0


async def _cmd_send_sms(client: ZhihuClient, phone: str, sms_type: str) -> int:
    normalized = normalize_phone_number(phone)
    await client.ensure_device_initialized()
    res = await client.send_sms_code(normalized, sms_type=sms_type)
    print(f"[OK] 验证码请求已提交至 {normalized} (方式: {sms_type}, 响应: {res})")
    print(f"收到验证码后可执行: zhihu-cli --proxy <代理> verify-sms {normalized} <验证码>")
    return 0


async def _cmd_verify_sms(client: ZhihuClient, store_label: str, phone: str, code: str) -> int:
    normalized = normalize_phone_number(phone)
    token = await client.login_with_sms_code(normalized, code)
    print("[OK] 知乎登录成功！")
    print(f"  用户昵称 : {token.user_name or '(已登录)'}")
    print(f"  用户 UID : {token.uid or token.user_id}")
    if token.url_token:
        print(f"  主页标识 : {token.url_token}")
    print(f"  过期时间 : {_format_ts(token.expires_at)}")
    print(f"  会话存储 : {store_label}")
    return 0


async def _cmd_interactive_login(
    client: ZhihuClient,
    store_label: str,
    phone_arg: str | None,
    sms_type: str,
) -> int:
    print("正在通过代理检查并初始化知乎客户端设备凭证 (x-udid / ZST)...")
    session = await client.ensure_device_initialized()
    print(f"[OK] 设备就绪: {session.device.brand} {session.device.model} | x-udid={session.udid}")

    raw_phone = (
        phone_arg or input("请输入手机号 (大陆 11 位号码直接输入，国际号码带 +区号): ").strip()
    )
    normalized = normalize_phone_number(raw_phone)

    print(f"正在向 {normalized} 发送短信验证码...")
    await client.send_sms_code(normalized, sms_type=sms_type)
    print("[OK] 短信验证码已发送，请查收手机短信。")

    code = input("请输入收到的 6 位数字验证码: ").strip()
    print("正在提交验证码登录...")
    return await _cmd_verify_sms(client, store_label, normalized, code)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="zhihu-cli",
        description="知乎 Android 11.20.0 协议客户端与短信验证码登录工具 (强制代理)",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="数据与会话存储目录 (默认: ./data 或 ZHIHU_DATA_DIR)",
    )
    parser.add_argument(
        "--user-id",
        type=int,
        default=None,
        help="操作多用户数据库中指定 Telegram 用户 ID 的会话",
    )
    parser.add_argument(
        "--proxy",
        default=None,
        help="HTTP/SOCKS5 代理地址 (例如 socks5://user:pass@ip:port)",
    )

    sub = parser.add_subparsers(dest="command")

    p_login = sub.add_parser("login", help="交互式手机号 + 短信验证码登录 (默认命令)")
    p_login.add_argument("--phone", default=None, help="手机号")
    p_login.add_argument("--sms-type", default="text", choices=["text", "voice"], help="验证码类型")

    p_send = sub.add_parser("send-sms", help="第一步：向指定手机号发送短信验证码")
    p_send.add_argument("phone", help="手机号 (如 13800138000 或 +8613800138000)")
    p_send.add_argument("--sms-type", default="text", choices=["text", "voice"], help="验证码类型")

    p_verify = sub.add_parser("verify-sms", help="第二步：使用手机号 + 验证码完成登录")
    p_verify.add_argument("phone", help="手机号")
    p_verify.add_argument("code", help="收到的数字验证码")

    p_init = sub.add_parser("init-device", help="仅初始化设备 x-udid 与 ZST 风控标识")
    p_init.add_argument("--force", action="store_true", help="强制重新注册设备标识")

    sub.add_parser("status", help="查看当前设备凭证、代理与账号登录状态")
    return parser


async def _async_main(args: argparse.Namespace) -> int:
    cfg = AppConfig.from_env(data_dir=args.data_dir)

    storage: SubscriptionStorage | None = None
    store: SessionStoreProtocol
    proxy_url: str | None = parse_and_normalize_proxy_url(args.proxy) if args.proxy else None

    if args.user_id is not None:
        storage = SubscriptionStorage(cfg.db_path)
        store = storage.user_session_store(args.user_id)
        if proxy_url is None:
            stored_proxy = storage.get_user_proxy(args.user_id)
            proxy_url = stored_proxy or None
        store_label = f"{cfg.db_path} (tg_user_id={args.user_id})"
    else:
        store = SessionStore(cfg.session_path)
        store_label = str(cfg.session_path)

    try:
        async with ZhihuClient(store, proxy_url=proxy_url, require_proxy=True) as client:
            cmd = args.command or "login"
            if cmd == "init-device":
                return await _cmd_init_device(client, store_label, force=bool(args.force))
            if cmd == "status":
                return await _cmd_status(client, store_label)
            if cmd == "send-sms":
                return await _cmd_send_sms(client, args.phone, args.sms_type)
            if cmd == "verify-sms":
                return await _cmd_verify_sms(client, store_label, args.phone, args.code)
            if cmd == "login":
                return await _cmd_interactive_login(
                    client,
                    store_label,
                    getattr(args, "phone", None),
                    getattr(args, "sms_type", "text"),
                )
            raise ZhihuError(f"未知子命令: {cmd}")
    finally:
        if storage is not None:
            storage.close()


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        code = asyncio.run(_async_main(args))
    except KeyboardInterrupt:
        print("\n已取消操作。", file=sys.stderr)
        sys.exit(130)
    except ZhihuProxyRequiredError as exc:
        print(
            f"\n[拒绝直连] 未配置代理，请通过 --proxy 指定代理或先在机器人 /proxy 设置: {exc}",
            file=sys.stderr,
        )
        sys.exit(3)
    except ZhihuCaptchaRequiredError as exc:
        print(
            f"\n[风控拦截] 知乎服务端要求人机图形验证，已按安全准则停止自动请求: {exc}",
            file=sys.stderr,
        )
        sys.exit(2)
    except (ZhihuApiError, ZhihuError) as exc:
        print(f"\n[错误] {exc}", file=sys.stderr)
        sys.exit(1)
    sys.exit(code)


if __name__ == "__main__":
    main()
