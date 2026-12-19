from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

import httpx

from zhihu_protocol import (
    API_VERSION,
    APP_PACKAGE,
    APP_VERSION,
    ENCRYPT_VERSION,
    encrypt_sensitive_body,
    generate_zse96_headers,
)

from .exceptions import (
    ZhihuApiError,
    ZhihuAuthError,
    ZhihuCaptchaRequiredError,
    ZhihuProxyRequiredError,
)
from .session import ZhihuSession

API_BASE_URL = "https://api.zhihu.com"

# Route patterns from com.zhihu.android.net.config.a (classes4.dex)
SENSITIVE_BODY_PATTERNS: tuple[tuple[str | None, ...], ...] = tuple(
    tuple(None if seg == "*" else seg for seg in pat.lstrip("/").split("/"))
    for pat in (
        "auth/digits",
        "sms/digits",
        "sign_in",
        "sign_in/environment",
        "account/unlock/request/sms",
        "account/unlock/request/voice",
        "account/unlock/request/email",
        "api/account/phone_no",
        "account/email",
        "api/security_center/trust_devices",
        "messages",
        "collections",
        "coin/recharges",
        "account/unlock/digits",
        "account/password",
        "people/self",
        "payments/*",
        "collections/lite/contents",
        "questions",
        "comments",
        "wallet-halley/sku/*/reviews",
        "books/*/reviews",
        "account/attach_info",
        "drama/*",
        "drama/*/*",
        "drama/*/*/*",
        "drama/*/*/*/*",
        "drama/*/*/*/*/*",
        "drama/*/*/*/*/*/*",
        "promus/audios/info",
        "event14d/task/trigger",
        "clubs/*/posts",
        "clubs/*/tags/top",
        "clubs/*/tags",
        "pluton/videos/info",
        "pluton/audio/info",
        "remix/well/*/sections/*/manga",
        "/order/v1/purchase",
        "/order/v1/purchase/*",
        "/slytherin/marketing/set_simple_tag",
        "/slytherin/marketing/outside/report",
        "/unipay/order/create",
        "api/account/prod/*",
        "api/account/prod/*/*",
        "api/account/prod/*/*/*",
        "api/account/prod/*/*/*/*",
        "api/account/prod/*/*/*/*/*",
        "api/account/prod/*/*/*/*/*/*",
        "alliance/zcode/url",
        "/api/user/prod/user/info/collections/upload",
        "education/videos/info",
        "education/audio/info",
        "km-indep-home/manuscript/decode",
        "km-indep-home/products/*/*/section/*/resource",
        "km-indep-home/products/*/*/section/*/resource/*",
        "km-indep-home-comm/products/*/*/section/*/resource/*",
        "km-indep-home/video/media",
        "km-ravenclaw/task/finish",
        "kmap/share_restore",
        "remix-web/products/*/*/section/*/resource",
    )
)

CAPTCHA_ERROR_CODES = {120001, 120002, 120005, 40352, 40362}


def is_sensitive_body_route(host: str, method: str, path: str) -> bool:
    """Replicates EncryptInterceptor.a(Request) + net.config.b.b(Request)."""
    if host != "api.zhihu.com" or method.upper() == "GET":
        return False
    segments = [seg for seg in path.split("/") if seg]
    for pattern in SENSITIVE_BODY_PATTERNS:
        if len(pattern) != len(segments):
            continue
        if all(p is None or p == s for p, s in zip(pattern, segments, strict=True)):
            return True
    return False


def encode_form_body(fields: Mapping[str, Any]) -> str:
    """Encodes form key-values using percent-encoding (%20 for space) like OkHttp FormBody."""
    parts: list[str] = []
    for k, v in fields.items():
        if v is None:
            continue
        if isinstance(v, str) and v == "":
            continue
        encoded_key = quote(str(k), safe="")
        encoded_val = quote(str(v), safe="")
        parts.append(f"{encoded_key}={encoded_val}")
    return "&".join(parts)


class ZhihuTransport:
    """Async HTTP transport replicating OkHttpFamily.API() interceptor pipeline."""

    def __init__(
        self,
        session: ZhihuSession,
        *,
        proxy_url: str | None = None,
        timeout: float = 20.0,
        require_proxy: bool = True,
    ) -> None:
        self.session = session
        self.proxy_url = (proxy_url or "").strip() or None
        self.require_proxy = require_proxy
        jar = httpx.Cookies()
        for cname, cval in self.session.cookies.items():
            jar.set(cname, cval, domain=".zhihu.com", path="/")
        limits = httpx.Limits(
            max_connections=10,
            max_keepalive_connections=2,
            keepalive_expiry=30.0,
        )
        self._client = httpx.AsyncClient(
            cookies=jar,
            proxy=self.proxy_url,
            trust_env=False,
            timeout=timeout,
            follow_redirects=False,
            limits=limits,
        )

    def clear_auth_cookies(self) -> None:
        """Clears user login cookies while keeping device-level session cookies."""
        for key in ("z_c0", "capsion_ticket"):
            self.session.cookies.pop(key, None)
        fresh_jar = httpx.Cookies()
        for cname, cval in self.session.cookies.items():
            fresh_jar.set(cname, cval, domain=".zhihu.com", path="/")
        self._client.cookies = fresh_jar

    async def aclose(self) -> None:
        await self._client.aclose()

    def _build_global_headers(
        self, extra_headers: Mapping[str, str] | None = None
    ) -> httpx.Headers:
        headers = httpx.Headers(
            {
                "User-Agent": self.session.device.user_agent,
                "x-api-version": API_VERSION,
                "x-app-version": APP_VERSION,
                "x-app-za": self.session.device.x_app_za,
                "x-app-bundleid": APP_PACKAGE,
                "x-app-flavor": self.session.device.installer,
                "x-app-build": "release",
                "x-network-type": "WiFi",
                "Authorization": self.session.authorization_header,
            }
        )
        if self.session.udid:
            headers["x-udid"] = self.session.udid
        if self.session.zst_82:
            headers["X-ZST-82"] = self.session.zst_82
        if self.session.zst_81:
            headers["X-ZST-81"] = self.session.zst_81
        if extra_headers:
            for k, v in extra_headers.items():
                headers[k] = v
        return headers

    def build_signed_request(
        self,
        method: str,
        url_or_path: str,
        *,
        params: Mapping[str, Any] | None = None,
        form_data: Mapping[str, Any] | None = None,
        raw_body: bytes | None = None,
        content_type: str | None = None,
        headers: Mapping[str, str] | None = None,
        skip_body_encryption: bool = False,
    ) -> httpx.Request:
        method_upper = method.upper()
        full_url = (
            url_or_path
            if url_or_path.startswith(("http://", "https://"))
            else f"{API_BASE_URL}/{url_or_path.lstrip('/')}"
        )
        built_url = httpx.URL(full_url, params=params) if params else httpx.URL(full_url)
        final_url_str = str(built_url)

        req_headers = self._build_global_headers(headers)

        body_bytes = raw_body
        if form_data is not None:
            encoded_form = encode_form_body(form_data)
            body_bytes = encoded_form.encode("utf-8")
            req_headers.setdefault(
                "Content-Type", "application/x-www-form-urlencoded; charset=UTF-8"
            )
        elif content_type:
            req_headers.setdefault("Content-Type", content_type)

        # Stage 1: EncryptInterceptor (com.zhihu.android.net.interceptors.f)
        if (
            not skip_body_encryption
            and body_bytes is not None
            and is_sensitive_body_route(built_url.host, method_upper, built_url.path)
        ):
            enc = encrypt_sensitive_body(body_bytes, encrypt_version=ENCRYPT_VERSION)
            req_headers["X-Zse-93"] = enc["X-Zse-93"]
            wire_body: bytes | None = enc["encrypted_body_b64"].encode("ascii")
        else:
            # Stage 2: SignInterceptor (com.zhihu.android.net.interceptors.s)
            wire_body = body_bytes
            if "/lab/api/config" not in built_url.path:
                sig_headers = generate_zse96_headers(
                    url=final_url_str,
                    app_version=req_headers.get("x-app-version"),
                    authorization=req_headers.get("Authorization"),
                    x_udid=req_headers.get("x-udid"),
                    body=body_bytes,
                    encrypt_version=ENCRYPT_VERSION,
                )
                req_headers["X-Zse-93"] = sig_headers["X-Zse-93"]
                req_headers["X-Zse-96"] = sig_headers["X-Zse-96"]

        return self._client.build_request(
            method=method_upper,
            url=built_url,
            content=wire_body,
            headers=req_headers,
        )

    async def request_raw(
        self,
        method: str,
        url_or_path: str,
        **kwargs: Any,
    ) -> httpx.Response:
        if self.require_proxy and not self.proxy_url:
            raise ZhihuProxyRequiredError("请先发送 /proxy 配置代理")
        req = self.build_signed_request(method, url_or_path, **kwargs)
        resp = await self._client.send(req)
        for cookie in self._client.cookies.jar:
            if (
                cookie.name
                and cookie.value is not None
                and (not cookie.domain or cookie.domain.endswith("zhihu.com"))
            ):
                self.session.cookies[cookie.name] = cookie.value
        self._raise_for_api_error(resp)
        return resp

    async def request_json(
        self,
        method: str,
        url_or_path: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        resp = await self.request_raw(method, url_or_path, **kwargs)
        if not resp.content:
            return {}
        data = resp.json()
        if not isinstance(data, dict):
            return {"data": data}
        return data

    @staticmethod
    def _raise_for_api_error(resp: httpx.Response) -> None:
        if 200 <= resp.status_code < 300:
            return

        payload: dict[str, Any] | None = None
        err_code: int | None = None
        err_msg = f"HTTP {resp.status_code}"
        try:
            parsed = resp.json()
            if isinstance(parsed, dict):
                payload = parsed
                err_obj = parsed.get("error")
                if isinstance(err_obj, dict):
                    raw_code = err_obj.get("code")
                    if isinstance(raw_code, int):
                        err_code = raw_code
                    err_msg = str(err_obj.get("message") or err_msg)
                elif "message" in parsed:
                    err_msg = str(parsed["message"])
        except (ValueError, UnicodeDecodeError):
            text_preview = resp.text[:200].strip()
            if text_preview:
                err_msg = f"{err_msg}: {text_preview}"

        if err_code in CAPTCHA_ERROR_CODES:
            raise ZhihuCaptchaRequiredError(
                err_msg,
                status_code=resp.status_code,
                error_code=err_code,
                payload=payload,
            )
        if resp.status_code == 401:
            raise ZhihuAuthError(
                err_msg,
                status_code=resp.status_code,
                error_code=err_code,
                payload=payload,
            )
        raise ZhihuApiError(
            err_msg,
            status_code=resp.status_code,
            error_code=err_code,
            payload=payload,
        )
