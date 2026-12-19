from __future__ import annotations

import asyncio
import json
import re
import uuid
from pathlib import Path

import pytest

from zhihu_bot.zhihu_client import (
    DEVICE_MODELS,
    AuthToken,
    DeviceProfile,
    SessionStore,
    ZhihuClient,
    ZhihuError,
    ZhihuProxyRequiredError,
    ZhihuSession,
    ZhihuTransport,
    is_sensitive_body_route,
    mask_proxy_url,
    normalize_phone_number,
    parse_and_normalize_proxy_url,
    parse_user_identifier,
    validate_proxy_address,
)
from zhihu_protocol import ENCRYPT_VERSION, OAUTH_CLIENT_ID, decrypt_sensitive_body


def test_normalize_phone_number() -> None:
    assert normalize_phone_number("13800138000") == "+8613800138000"
    assert normalize_phone_number("138-0013-8000") == "+8613800138000"
    assert normalize_phone_number("+86 138 0013 8000") == "+8613800138000"
    assert normalize_phone_number("+14155552671") == "+14155552671"
    with pytest.raises(ZhihuError):
        normalize_phone_number("12345")
    with pytest.raises(ZhihuError):
        normalize_phone_number("+abc")
    with pytest.raises(ZhihuError):
        normalize_phone_number("+123")


def test_parse_user_identifier() -> None:
    assert parse_user_identifier("https://www.zhihu.com/people/zhang-jia-wei") == "zhang-jia-wei"
    assert (
        parse_user_identifier("https://www.zhihu.com/people/zhang-jia-wei/answers")
        == "zhang-jia-wei"
    )
    assert parse_user_identifier("https://www.zhihu.com/org/zhihu-official") == "zhihu-official"
    assert parse_user_identifier("zhang-jia-wei") == "zhang-jia-wei"
    with pytest.raises(ZhihuError):
        parse_user_identifier("https://www.zhihu.com/question/12345")
    with pytest.raises(ZhihuError):
        parse_user_identifier("../self")


def test_device_catalog_consistency_across_all_models() -> None:
    assert len(DEVICE_MODELS) >= 20

    for model_key, spec in DEVICE_MODELS.items():
        prof = DeviceProfile.generate(model=model_key)
        assert prof.brand == spec.brand
        assert prof.model == spec.model
        assert prof.device_name == spec.device_name
        assert prof.os_release == spec.os_release
        assert prof.build_id == spec.build_id
        assert prof.width == spec.width
        assert prof.height == spec.height

        # User-Agent & x-app-za coherence
        assert f"Android {spec.os_release}; {spec.model} Build/{spec.build_id}" in prof.user_agent
        assert f"Model={spec.model.replace(' ', '+')}" in prof.x_app_za
        assert f"Brand={spec.brand}" in prof.x_app_za
        assert f"Width={spec.width}&Height={spec.height}" in prof.x_app_za

        # Brand-authentic OAID check
        assert prof.oaid and "000000" not in prof.oaid
        if spec.brand in ("Xiaomi", "Redmi"):
            assert re.fullmatch(r"[0-9a-f]{16}", prof.oaid)
        elif spec.brand == "vivo":
            assert re.fullmatch(r"[0-9a-f]{64}", prof.oaid)
        elif spec.brand in ("HUAWEI", "HONOR", "samsung"):
            uuid.UUID(prof.oaid)
        else:
            assert re.fullmatch(r"[A-Za-z0-9]{64}", prof.oaid)

        # CloudID & ZST cross-payload storage/hardware consistency
        cid = prof.cloudid_form_fields()
        zst = json.loads(prof.zst_fingerprint_json())
        assert cid["ph_br"] == zst["phone_brand"] == spec.brand
        assert cid["ph_md"] == zst["phone_model"] == spec.model
        assert cid["d_n"] == zst["device_name"] == spec.device_name
        assert cid["tt_st"] == zst["total_storage"]
        assert cid["fr_st"] == zst["free_storage"]
        assert cid["oaid"] == prof.oaid
        assert zst["screen_resolution"] == f"{spec.width}x{spec.height}"

    # Deterministic user distribution across catalog
    assigned_models = {DeviceProfile.generate(seed_key=10000 + i).model for i in range(60)}
    assert len(assigned_models) >= 12


def test_sensitive_body_route_matching() -> None:
    assert is_sensitive_body_route("api.zhihu.com", "POST", "/api/account/prod/sign_in")
    assert is_sensitive_body_route("api.zhihu.com", "POST", "/api/account/prod/auth/digits")
    assert is_sensitive_body_route("api.zhihu.com", "POST", "/api/account/prod/init/udid")
    assert not is_sensitive_body_route("api.zhihu.com", "GET", "/api/account/prod/account")
    assert not is_sensitive_body_route("api.zhihu.com", "GET", "/people/self")
    assert is_sensitive_body_route("api.zhihu.com", "PUT", "/people/self")
    assert not is_sensitive_body_route("api.zhihu.com", "POST", "/zst/events/s")
    assert not is_sensitive_body_route("appcloud.zhihu.com", "PUT", "/v1/device")


def test_transport_zse96_and_zse93_exclusivity() -> None:
    session = ZhihuSession(udid="test_udid_123", zst_82="zst82_val")
    transport = ZhihuTransport(session)

    get_req = transport.build_signed_request(
        "GET",
        "/people/zhang-jia-wei/activities",
        params={"action_feed": "true", "limit": 10},
    )
    assert get_req.headers["X-Zse-93"] == ENCRYPT_VERSION
    assert get_req.headers["X-Zse-96"].startswith("1.0_")
    assert get_req.headers["Authorization"] == f"oauth {OAUTH_CLIENT_ID}"
    assert get_req.headers["x-udid"] == "test_udid_123"
    assert get_req.headers["X-ZST-82"] == "zst82_val"

    post_req = transport.build_signed_request(
        "POST",
        "/api/account/prod/auth/digits",
        form_data={"username": "+8613800138000", "sms_type": "text", "client_id": OAUTH_CLIENT_ID},
    )
    assert post_req.headers["X-Zse-93"] == ENCRYPT_VERSION
    assert "X-Zse-96" not in post_req.headers
    decrypted = decrypt_sensitive_body(post_req.content.decode("ascii")).decode("utf-8")
    assert "username=%2B8613800138000" in decrypted
    assert f"client_id={OAUTH_CLIENT_ID}" in decrypted


def test_session_store_roundtrip_and_logout_preserves_device(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "session.json")
    client = ZhihuClient(store)
    orig_model = client.session.device.model
    orig_guid = client.session.device.guid

    client.session.udid = "udid_persisted"
    client.session.zst_82 = "zst82_persisted"
    client.session.cookies["capsion_ticket"] = "ticket_xyz"
    client.session.cookies["z_c0"] = "zc0_secret"
    client.session.cookies["_xsrf"] = "xsrf_device"
    client.session.token = AuthToken(
        access_token="acc_tok",
        refresh_token="ref_tok",
        expires_at=1999999999,
        uid="12345",
        user_name="测试用户",
    )
    store.save(client.session)

    reloaded = store.load()
    assert reloaded.udid == "udid_persisted"
    assert reloaded.cookies["capsion_ticket"] == "ticket_xyz"
    assert reloaded.is_logged_in
    assert reloaded.authorization_header == "Bearer acc_tok"

    # Logout clears OAuth token & auth cookies while keeping device identity & udid intact
    client.logout()
    after_logout = store.load()
    assert not after_logout.is_logged_in
    assert after_logout.token is None
    assert "z_c0" not in after_logout.cookies
    assert "capsion_ticket" not in after_logout.cookies
    assert after_logout.cookies.get("_xsrf") == "xsrf_device"
    assert after_logout.udid == "udid_persisted"
    assert after_logout.zst_82 == "zst82_persisted"
    assert after_logout.device.model == orig_model
    assert after_logout.device.guid == orig_guid


def test_proxy_validation_masking_and_ssrf_blocking() -> None:
    assert parse_and_normalize_proxy_url("socks5://1.1.1.1:1080/") == "socks5://1.1.1.1:1080"
    assert (
        parse_and_normalize_proxy_url("http://alice:p@ss#1@8.8.8.8:8080")
        == "http://alice:p%40ss%231@8.8.8.8:8080"
    )
    assert mask_proxy_url("http://alice:p%40ss%231@8.8.8.8:8080") == "http://alice:***@8.8.8.8:8080"

    for bad_syntax in ("1.1.1.1:1080", "ftp://1.1.1.1:21", "socks5://1.1.1.1", ""):
        with pytest.raises(ZhihuError):
            parse_and_normalize_proxy_url(bad_syntax)

    async def _check_ips() -> None:
        assert await validate_proxy_address("socks5://1.1.1.1:1080") == "socks5://1.1.1.1:1080"
        assert (
            await validate_proxy_address("http://[2606:4700:4700::1111]:8080")
            == "http://[2606:4700:4700::1111]:8080"
        )
        for forbidden in (
            "socks5://127.0.0.1:7890",
            "socks5://localhost:7890",
            "http://[::1]:7890",
            "http://10.0.0.2:8080",
            "http://172.16.0.5:8080",
            "http://192.168.1.10:8080",
            "http://100.64.0.1:8080",
            "http://169.254.169.254:80",
        ):
            with pytest.raises(ZhihuError, match="本机或内网"):
                await validate_proxy_address(forbidden, allow_private=False)

    asyncio.run(_check_ips())


def test_transport_blocks_direct_connection_when_proxy_required() -> None:
    async def _run() -> None:
        session = ZhihuSession(udid="test_udid")
        transport = ZhihuTransport(session, proxy_url=None, require_proxy=True)
        try:
            with pytest.raises(ZhihuProxyRequiredError):
                await transport.request_raw("GET", "/people/self")
        finally:
            await transport.aclose()

    asyncio.run(_run())
