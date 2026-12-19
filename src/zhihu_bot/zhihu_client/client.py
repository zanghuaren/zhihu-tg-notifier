from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from zhihu_protocol import (
    APP_PACKAGE,
    CLOUDID_APP_ID,
    CLOUDID_APP_SECRET,
    OAUTH_CLIENT_ID,
    OAUTH_CLIENT_SECRET,
    ZST_PLATFORM_ID,
    decrypt_st_ruid,
    encrypt_zst_events_payload,
    sign_cloudid_request,
    sign_oauth_authorisation,
    sign_zst_events_request,
)

from .exceptions import (
    ZhihuApiError,
    ZhihuAuthError,
    ZhihuCaptchaRequiredError,
    ZhihuError,
    ZhihuProxyRequiredError,
)
from .session import AuthToken, SessionStoreProtocol, ZhihuSession
from .transport import ZhihuTransport, encode_form_body

logger = logging.getLogger(__name__)

_E164_RE = re.compile(r"\+[1-9]\d{6,14}")
_INVALID_IDENTIFIER_RE = re.compile(r"[\s/?#\\]")


def normalize_phone_number(phone: str) -> str:
    """Normalizes mainland 11-digit phone numbers to '+86...' or keeps valid E.164 '+<cc><num>'."""
    cleaned = re.sub(r"[\s\-()]+", "", phone.strip())
    if not cleaned:
        raise ZhihuError("手机号不能为空")
    if cleaned.startswith("+"):
        if _E164_RE.fullmatch(cleaned):
            return cleaned
        raise ZhihuError(
            f"手机号格式无效: {phone!r}（大陆号码请直接输入 11 位数字，国际号码请带 +区号）"
        )
    if cleaned.startswith("86") and len(cleaned) == 13 and cleaned.isdigit():
        return f"+{cleaned}"
    if len(cleaned) == 11 and cleaned.isdigit() and cleaned.startswith("1"):
        return f"+86{cleaned}"
    raise ZhihuError(
        f"手机号格式无效: {phone!r}（大陆号码请直接输入 11 位数字，国际号码请带 +区号）"
    )


def parse_user_identifier(identifier: str) -> str:
    """Extracts and validates member url_token or uid from a Zhihu profile URL or raw identifier."""
    text = identifier.strip()
    if not text:
        raise ZhihuError("用户标识不能为空")
    candidate = text
    if text.startswith(("http://", "https://")):
        parsed = urlsplit(text)
        segments = [seg for seg in parsed.path.split("/") if seg]
        for idx, seg in enumerate(segments):
            if seg in ("people", "org") and idx + 1 < len(segments):
                candidate = segments[idx + 1]
                break
        else:
            raise ZhihuError(f"无法从链接解析知乎用户标识: {identifier!r}")
    else:
        candidate = text.strip("/")
    if not candidate or candidate in (".", "..") or _INVALID_IDENTIFIER_RE.search(candidate):
        raise ZhihuError(f"知乎用户标识格式无效: {identifier!r}")
    return candidate


class ZhihuClient:
    """High-level Zhihu Android 11.20.0 API client."""

    def __init__(
        self,
        store: SessionStoreProtocol,
        *,
        proxy_url: str | None = None,
        require_proxy: bool = True,
    ) -> None:
        self.store = store
        self.session: ZhihuSession = store.load()
        self.transport = ZhihuTransport(
            self.session,
            proxy_url=proxy_url,
            require_proxy=require_proxy,
        )

    async def __aenter__(self) -> ZhihuClient:
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self.transport.aclose()

    def _persist(self) -> None:
        self.store.save(self.session)

    def logout(self) -> None:
        """Clears OAuth token and login cookies while keeping bound device identity intact."""
        self.session.token = None
        self.transport.clear_auth_cookies()
        self._persist()

    async def probe_connectivity(self) -> int:
        """Verifies live Zhihu API reachability through the configured proxy. Returns latency in ms."""
        t0 = time.monotonic()
        try:
            if not self.session.udid or not self.session.zst_82:
                await self.ensure_device_initialized()
            else:
                await self.transport.request_raw("GET", "/zst/events/p")
        except (ZhihuApiError, ZhihuProxyRequiredError, ZhihuError):
            raise
        except httpx.TimeoutException as exc:
            raise ZhihuError("代理连接超时") from exc
        except httpx.ProxyError as exc:
            raise ZhihuError(f"代理转发或认证失败：{exc}") from exc
        except httpx.HTTPError as exc:
            raise ZhihuError(f"代理无法连接知乎：{exc}") from exc
        return max(1, int((time.monotonic() - t0) * 1000))

    async def ensure_device_initialized(self, *, force: bool = False) -> ZhihuSession:
        """Initializes CloudID (x-udid) and ZST risk-control tokens (X-ZST-82/81) if missing."""
        if force or not self.session.udid:
            await self.init_udid()
        if force or not self.session.zst_82:
            await self.init_zst_tokens()
        return self.session

    async def init_udid(self) -> str:
        """Registers device CloudID (x-udid) via /api/account/prod/init/udid (with udid_guest fallback)."""
        form_fields = self.session.device.cloudid_form_fields()
        encoded_form = encode_form_body(form_fields)
        req_ts = str(int(time.time()))
        sig = sign_cloudid_request(
            sign_version="2",
            udid=self.session.udid,
            old_udid="",
            sorted_form_body=encoded_form,
            app_id=CLOUDID_APP_ID,
            req_ts=req_ts,
            app_secret=CLOUDID_APP_SECRET,
        )
        cid_headers = {
            "x-req-ts": req_ts,
            "x-app-id": CLOUDID_APP_ID,
            "x-sign-version": "2",
            "x-req-signature": sig,
            # Device init always uses client oauth header even before login
            "Authorization": f"oauth {OAUTH_CLIENT_ID}",
        }

        data: dict[str, Any] = {}
        last_err: Exception | None = None
        for endpoint in (
            "/api/account/prod/init/udid",
            "/api/account/prod/init/udid_guest",
        ):
            try:
                data = await self.transport.request_json(
                    "POST",
                    endpoint,
                    raw_body=encoded_form.encode("utf-8"),
                    content_type="application/x-www-form-urlencoded; charset=UTF-8",
                    headers=cid_headers,
                )
                if data.get("udid"):
                    break
            except (ZhihuCaptchaRequiredError, ZhihuAuthError):
                raise
            except ZhihuApiError as exc:
                last_err = exc

        udid = str(data.get("udid") or "").strip()
        if not udid:
            if last_err is not None:
                raise last_err
            raise ZhihuError("初始化设备 udid 失败")

        self.session.udid = udid
        self._persist()
        return udid

    async def init_zst_tokens(self, action: str = "APP_LAUNCH") -> tuple[str, str]:
        """Executes /zst/events/p -> /zst/events/s|d handshake to obtain X-ZST-82 and X-ZST-81."""
        use_s_route = True
        try:
            toggle_resp = await self.transport.request_raw("GET", "/zst/events/p")
            toggle_raw = toggle_resp.text.strip().strip('"')
            if toggle_raw:
                dec = decrypt_st_ruid(toggle_raw)
                use_s_route = dec["X-ZST-82"] == "True"
        except (ZhihuProxyRequiredError, ZhihuCaptchaRequiredError):
            raise
        except Exception as exc:
            logger.warning("ZST toggle probe failed (%s)", type(exc).__name__)
            use_s_route = False

        fp_json = self.session.device.zst_fingerprint_json(action=action)
        enc_body = encrypt_zst_events_payload(fp_json)
        req_ts_ms = str(int(time.time() * 1000))
        req_sig = sign_zst_events_request(
            encrypted_body=enc_body,
            req_ts_ms=req_ts_ms,
            udid=self.session.udid,
            zst_82=self.session.zst_82,
            app_id=CLOUDID_APP_ID,
            platform_id=ZST_PLATFORM_ID,
        )
        zst_headers = {
            "X-APP-ID": CLOUDID_APP_ID,
            "X-PLATFORM-ID": ZST_PLATFORM_ID,
            "X-REQ-TS": req_ts_ms,
            "X-REQ-SIGNATURE": req_sig,
        }
        if self.session.udid:
            zst_headers["X-UDID"] = self.session.udid
        if self.session.zst_82:
            zst_headers["X-ZST-82"] = self.session.zst_82
        if use_s_route and self.session.zst_81:
            zst_headers["X-ZST-81"] = self.session.zst_81

        target_path = "/zst/events/s" if use_s_route else "/zst/events/d"
        data = await self.transport.request_json(
            "POST",
            target_path,
            raw_body=enc_body.encode("ascii"),
            content_type="application/x-www-form-urlencoded",
            headers=zst_headers,
        )
        st_ruid = str(data.get("st_ruid") or "").strip()
        if not st_ruid:
            raise ZhihuError("获取 ZST 风控标识失败")

        if use_s_route:
            parsed = decrypt_st_ruid(st_ruid)
            self.session.zst_82 = parsed["X-ZST-82"]
            self.session.zst_81 = parsed["X-ZST-81"]
        else:
            self.session.zst_82 = st_ruid
            self.session.zst_81 = ""

        self._persist()
        return self.session.zst_82, self.session.zst_81

    async def ensure_captcha_session(self) -> None:
        """Executes CaptchaService.checkCaptcha (GET /captcha) to obtain capsion_ticket cookie.

        In NewLogin1Fragment, Zhihu Android always calls GET /captcha prior to sending SMS.
        When no human challenge is needed, the server sets `capsion_ticket` cookie and returns
        `{"show_captcha": false}`. Without `capsion_ticket`, `/api/account/prod/auth/digits`
        fails with 401 code=120001 ("验证码已过期，请刷新重试").
        """
        data = await self.transport.request_json(
            "GET",
            "/captcha",
            headers={"Authorization": f"oauth {OAUTH_CLIENT_ID}"},
        )
        self._persist()
        if data.get("show_captcha"):
            raise ZhihuCaptchaRequiredError(
                "知乎登录接口当前要求完成图形验证码校验 (show_captcha=true)",
                status_code=200,
                payload=data,
            )

    async def send_sms_code(self, phone: str, sms_type: str = "text") -> dict[str, Any]:
        """Requests SMS login verification digits via POST /api/account/prod/auth/digits."""
        if sms_type not in ("text", "voice"):
            raise ZhihuError(f"不支持的验证码类型: {sms_type!r}（可选: text, voice）")
        await self.ensure_device_initialized()
        await self.ensure_captcha_session()
        normalized_phone = normalize_phone_number(phone)
        form = {
            "username": normalized_phone,
            "sms_type": sms_type,
            "client_id": OAUTH_CLIENT_ID,
        }
        res = await self.transport.request_json(
            "POST",
            "/api/account/prod/auth/digits",
            form_data=form,
            headers={
                "x-app-id": CLOUDID_APP_ID,
                "Authorization": f"oauth {OAUTH_CLIENT_ID}",
            },
        )
        self._persist()
        return res

    async def login_with_sms_code(self, phone: str, code: str) -> AuthToken:
        """Exchanges phone + SMS verification code for OAuth Bearer token via POST /api/account/prod/sign_in."""
        await self.ensure_device_initialized()
        if "capsion_ticket" not in self.session.cookies:
            await self.ensure_captcha_session()
        normalized_phone = normalize_phone_number(phone)
        cleaned_code = code.strip()
        if not cleaned_code.isdigit():
            raise ZhihuError("短信验证码必须为纯数字")

        grant_type = "digits"
        timestamp = str(int(time.time()))
        signature = sign_oauth_authorisation(
            grant_type=grant_type,
            client_id=OAUTH_CLIENT_ID,
            source=APP_PACKAGE,
            timestamp=timestamp,
            client_secret=OAUTH_CLIENT_SECRET,
        )
        form = {
            "app_scene": "verification_regist",
            "client_id": OAUTH_CLIENT_ID,
            "digits": cleaned_code,
            "grant_type": grant_type,
            "signature": signature,
            "source": APP_PACKAGE,
            "timestamp": timestamp,
            "username": normalized_phone,
        }
        data = await self.transport.request_json(
            "POST",
            "/api/account/prod/sign_in",
            form_data=form,
            headers={
                "x-app-id": CLOUDID_APP_ID,
                "Authorization": f"oauth {OAUTH_CLIENT_ID}",
            },
        )
        if "access_token" not in data:
            raise ZhihuError("登录未返回 access_token")

        token = AuthToken.from_token_response(data, phone=normalized_phone)
        self.session.token = token
        self._persist()

        try:
            me = await self.get_self_profile()
            token.user_name = str(me.get("name") or "")
            token.url_token = str(me.get("url_token") or "")
            if not token.uid and me.get("uid"):
                token.uid = str(me["uid"])
            self._persist()
        except (ZhihuCaptchaRequiredError, ZhihuAuthError):
            raise
        except Exception as exc:
            logger.warning("Profile lookup failed (%s)", type(exc).__name__)

        return token

    async def refresh_access_token(self) -> AuthToken:
        """Refreshes expired Bearer token using persisted refresh_token."""
        if not self.session.token or not self.session.token.refresh_token:
            raise ZhihuAuthError("当前无可用的 refresh_token，请重新登录")
        await self.ensure_device_initialized()

        grant_type = "refresh_token"
        timestamp = str(int(time.time()))
        signature = sign_oauth_authorisation(
            grant_type=grant_type,
            client_id=OAUTH_CLIENT_ID,
            source=APP_PACKAGE,
            timestamp=timestamp,
            client_secret=OAUTH_CLIENT_SECRET,
        )
        form = {
            "client_id": OAUTH_CLIENT_ID,
            "grant_type": grant_type,
            "refresh_token": self.session.token.refresh_token,
            "signature": signature,
            "source": APP_PACKAGE,
            "timestamp": timestamp,
        }
        prev_phone = self.session.token.phone
        prev_name = self.session.token.user_name
        prev_url_token = self.session.token.url_token
        data = await self.transport.request_json(
            "POST",
            "/api/account/prod/sign_in",
            form_data=form,
            headers={
                "x-app-id": CLOUDID_APP_ID,
                "Authorization": f"oauth {OAUTH_CLIENT_ID}",
            },
        )
        if "access_token" not in data:
            raise ZhihuAuthError("刷新登录凭证失败，响应缺少 access_token")
        token = AuthToken.from_token_response(data, phone=prev_phone)
        token.user_name = prev_name
        token.url_token = prev_url_token
        self.session.token = token
        self._persist()
        return token

    async def _request_authenticated_json(
        self,
        method: str,
        url_or_path: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        await self.ensure_device_initialized()
        if (
            self.session.token
            and self.session.token.is_expired
            and self.session.token.refresh_token
        ):
            await self.refresh_access_token()
        try:
            return await self.transport.request_json(method, url_or_path, **kwargs)
        except ZhihuAuthError:
            if self.session.token and self.session.token.refresh_token:
                await self.refresh_access_token()
                return await self.transport.request_json(method, url_or_path, **kwargs)
            raise

    async def get_self_profile(self) -> dict[str, Any]:
        """Fetches currently authenticated user's profile via GET /people/self."""
        return await self._request_authenticated_json(
            "GET",
            "/people/self",
            headers={"x-app-id": CLOUDID_APP_ID},
        )

    async def get_hot_list(self, limit: int = 2) -> dict[str, Any]:
        """Lightweight public API connectivity probe."""
        await self.ensure_device_initialized()
        return await self.transport.request_json(
            "GET",
            "/topstory/hot-lists/total",
            params={"limit": limit},
        )

    async def get_user_profile(self, member_id_or_url: str) -> dict[str, Any]:
        """Fetches target user's profile (accepts profile URL, url_token, or hash id)."""
        member_id = parse_user_identifier(member_id_or_url)
        encoded = quote(member_id, safe="")
        return await self._request_authenticated_json("GET", f"/people/{encoded}")

    async def get_user_activities(
        self,
        member_id: str,
        *,
        limit: int = 20,
        offset: str | None = None,
        page_num: int | None = None,
    ) -> dict[str, Any]:
        """Fetches user's activity stream via GET /people/{member_id}/activities.

        Note: Zhihu's `paging.next` returns `offset=<cursor>&page_num=<n>` against an internal
        `web_moments` path; passing those query parameters back to `/people/{member_id}/activities`
        cleanly fetches subsequent pages.
        """
        params: dict[str, Any] = {"action_feed": "true", "limit": limit}
        if offset:
            params["offset"] = offset
        if page_num is not None:
            params["page_num"] = page_num
        return await self._request_authenticated_json(
            "GET",
            f"/people/{member_id}/activities",
            params=params,
        )

    async def get_user_moments_activities(
        self, member_id: str, *, limit: int = 20
    ) -> dict[str, Any]:
        """Fetches user's moments activities via GET /moments/{member_id}/activities."""
        return await self._request_authenticated_json(
            "GET",
            f"/moments/{member_id}/activities",
            params={"limit": limit},
        )

    async def get_user_moments_origin(self, member_id: str, *, limit: int = 20) -> dict[str, Any]:
        """Fetches user's original creations stream via GET /moments/{member_id}/origin."""
        return await self._request_authenticated_json(
            "GET",
            f"/moments/{member_id}/origin",
            params={"limit": limit},
        )


class UserClientManager:
    """Manages isolated per-user ZhihuClient instances bound to each user's configured proxy."""

    def __init__(
        self,
        store_factory: Callable[[int], SessionStoreProtocol],
        proxy_getter: Callable[[int], str],
        *,
        require_proxy: bool = True,
        max_cached_clients: int = 128,
    ) -> None:
        self._store_factory = store_factory
        self._proxy_getter = proxy_getter
        self._require_proxy = require_proxy
        self._max_cached_clients = max(16, max_cached_clients)
        self._clients: dict[int, ZhihuClient] = {}
        self._last_used: dict[int, float] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self._closing_tasks: set[asyncio.Task[None]] = set()

    def _schedule_close(self, client: ZhihuClient) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(client.aclose())
        self._closing_tasks.add(task)
        task.add_done_callback(self._closing_tasks.discard)

    def get_client(self, tg_user_id: int) -> ZhihuClient:
        desired_proxy = (self._proxy_getter(tg_user_id) or "").strip() or None
        client = self._clients.get(tg_user_id)
        if client is not None and client.transport.proxy_url != desired_proxy:
            self._clients.pop(tg_user_id, None)
            self._schedule_close(client)
            client = None

        if client is None:
            client = ZhihuClient(
                self._store_factory(tg_user_id),
                proxy_url=desired_proxy,
                require_proxy=self._require_proxy,
            )
            self._clients[tg_user_id] = client
        self._last_used[tg_user_id] = time.monotonic()
        return client

    async def invalidate_client(self, tg_user_id: int) -> None:
        client = self._clients.pop(tg_user_id, None)
        self._last_used.pop(tg_user_id, None)
        if client is not None:
            await client.aclose()

    async def probe_candidate_proxy(self, tg_user_id: int, candidate_proxy_url: str) -> int:
        """Tests a candidate proxy URL against Zhihu using the user's session store before committing."""
        async with ZhihuClient(
            self._store_factory(tg_user_id),
            proxy_url=candidate_proxy_url,
            require_proxy=True,
        ) as probe_client:
            return await probe_client.probe_connectivity()

    def user_lock(self, tg_user_id: int) -> asyncio.Lock:
        lock = self._locks.get(tg_user_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[tg_user_id] = lock
        return lock

    async def evict_idle(self, max_idle_seconds: float = 3600.0) -> int:
        if len(self._clients) <= self._max_cached_clients:
            return 0
        now = time.monotonic()
        evicted = 0
        for uid, last_ts in list(self._last_used.items()):
            if now - last_ts < max_idle_seconds:
                continue
            lock = self._locks.get(uid)
            if lock is not None and lock.locked():
                continue
            client = self._clients.pop(uid, None)
            self._last_used.pop(uid, None)
            if lock is not None and not lock.locked():
                self._locks.pop(uid, None)
            if client is not None:
                await client.aclose()
                evicted += 1
        return evicted

    async def aclose(self) -> None:
        clients = list(self._clients.values())
        self._clients.clear()
        self._last_used.clear()
        for client in clients:
            await client.aclose()
        if self._closing_tasks:
            await asyncio.gather(*list(self._closing_tasks), return_exceptions=True)
