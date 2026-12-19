#!/usr/bin/env python3
"""知乎 Android 11.20.0 (42010) 客户端协议纯 Python 独立算法模块。

零原厂 APK / SO / Frida / ADB / Unidbg 依赖，仅依赖 Python 标准库与 cryptography：
1. Bangcle LAES-128-CBC 代数等价标准 AES-128-CBC/PKCS7Padding 加解密 (sf0.a / c7.c / libbangcle_crypto_tool.so)
2. X-Zse-96 / X-Zse-93 请求摘要签名算法 (com.zhihu.android.net.interceptors.s)
3. X-Zse-93 敏感路由请求体整包加解密 (com.zhihu.android.net.interceptors.f + net.config.a)
4. CloudID (x-udid) 参数重排与 HMAC-SHA1 签名 (CloudIDHelper + gz.a + libencrypt.so)
5. OAuth v3 授权签名 (com.zhihu.android.api.model.Authorisation)
6. x-rsp-hash 响应校验、st_ruid -> X-ZST-81/82 解码及 x-at-df-if 设备指纹报头封装
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import hmac
import json
import sys
from collections.abc import Mapping
from urllib.parse import unquote_plus, urlsplit

from cryptography.hazmat.primitives import padding as sym_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

# 协议版本与客户端基础常量 (OkHttpFamilyProviderImpl / mj.a / account.config.c)
ENCRYPT_VERSION = "101_1_1.0"
ZSE96_PREFIX = "1.0_"
APP_PACKAGE = "com.zhihu.android"
APP_VERSION = "11.20.0"
APP_BUILD = "42010"
API_VERSION = "3.0.93"

# 从 zf0.b 解密还原的客户端密钥常量
CLOUDID_APP_ID = "1355"
CLOUDID_APP_SECRET = "dd49a835-56e7-4a0f-95b5-efd51ea5397f"
OAUTH_CLIENT_ID = "8d5227e0aaaa4797a763ac64e0c3b8"
OAUTH_CLIENT_SECRET = "ecbefbf6b17e47ecb9035107866380"

ZST_PLATFORM_ID = "12"
ZST_AES256_KEY = b"8pf7FMb1hwkFj9ue7kqwnm84azWd5rE6"
ZST_HMAC_KEY = b"F1LiufZpstUlhDjSGu8PrgRQWyLd1d9E"

# 从 c7.c + libbangcle_crypto_tool.so 线性对合变换抵消后代数还原的标准 AES-128 密钥与 IV
SF0_AES128_KEY = bytes.fromhex("aff800f7c0fbcc0a1b3a01222155d46a")
SF0_AES128_IV = b"f0551856aa575faa"

RUID_AES128_KEY = bytes.fromhex("18df3016faf4869cde256658abd78d74")
RUID_AES128_IV = b"18df3016faf4869c"

CLOUDID_NOKEY_UUID = "d1c3ac6b-758b-331c-1ca9-c4a484ed5294"


def aes_cbc_pkcs7_encrypt(
    plaintext: bytes,
    key: bytes = SF0_AES128_KEY,
    iv: bytes = SF0_AES128_IV,
) -> bytes:
    """等价复现 sf0.a.b(byte[]) -> c7.c.b -> CryptoTool.laesEncryptByteArr."""
    padder = sym_padding.PKCS7(128).padder()
    padded = padder.update(plaintext) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return encryptor.update(padded) + encryptor.finalize()


def aes_cbc_pkcs7_decrypt(
    ciphertext: bytes,
    key: bytes = SF0_AES128_KEY,
    iv: bytes = SF0_AES128_IV,
) -> bytes:
    """等价复现 sf0.a.a(byte[]) -> c7.c.a -> CryptoTool.laesDecryptByteArr."""
    decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    padded = decryptor.update(ciphertext) + decryptor.finalize()
    unpadder = sym_padding.PKCS7(128).unpadder()
    return unpadder.update(padded) + unpadder.finalize()


def build_zse96_signing_string(
    url: str,
    app_version: str | None = "11.20.0",
    authorization: str | None = None,
    x_udid: str | None = None,
    body: bytes | None = None,
    encrypt_version: str = ENCRYPT_VERSION,
) -> str:
    """复现 com.zhihu.android.net.interceptors.s.f() + d() 签名原文拼接规则.

    注意：url 应保持实际发送时的 encodedPath 与 encodedQuery（不额外做二次 URL 解码）。
    当 body 非空且 0 < len(body) <= 4096 时附加 UTF-8 请求体原文。
    """
    parsed = urlsplit(url)
    encoded_path = parsed.path or "/"
    path_and_query = f"{encoded_path}?{parsed.query}" if parsed.query else encoded_path

    parts: list[str] = [encrypt_version, path_and_query]
    if app_version is not None:
        parts.append(app_version)
    if authorization is not None:
        parts.append(authorization)
    if x_udid is not None:
        parts.append(x_udid)
    if body is not None and 0 < len(body) <= 4096:
        parts.append(body.decode("utf-8", errors="replace"))
    return "+".join(parts)


def generate_zse96_headers(
    url: str,
    app_version: str | None = "11.20.0",
    authorization: str | None = None,
    x_udid: str | None = None,
    body: bytes | None = None,
    encrypt_version: str = ENCRYPT_VERSION,
) -> dict[str, str]:
    """复现 SignInterceptor (s.k) 生成 X-Zse-96 与 X-Zse-93 请求头."""
    signing_str = build_zse96_signing_string(
        url=url,
        app_version=app_version,
        authorization=authorization,
        x_udid=x_udid,
        body=body,
        encrypt_version=encrypt_version,
    )
    md5_hex_lower = hashlib.md5(signing_str.encode("utf-8")).hexdigest().lower()
    ct = aes_cbc_pkcs7_encrypt(md5_hex_lower.encode("ascii"))
    b64 = base64.b64encode(ct).decode("ascii")
    return {
        "signing_string": signing_str,
        "md5_hex": md5_hex_lower,
        "X-Zse-93": encrypt_version,
        "X-Zse-96": f"{ZSE96_PREFIX}{b64}",
    }


def encrypt_sensitive_body(
    raw_body: bytes, encrypt_version: str = ENCRYPT_VERSION
) -> dict[str, str]:
    """复现 EncryptInterceptor (com.zhihu.android.net.interceptors.f) 敏感接口请求体加密."""
    ct = aes_cbc_pkcs7_encrypt(raw_body)
    b64 = base64.b64encode(ct).decode("ascii")
    return {
        "X-Zse-93": encrypt_version,
        "encrypted_body_b64": b64,
    }


def decrypt_sensitive_body(encrypted_body_b64: str) -> bytes:
    """解密由 EncryptInterceptor (X-Zse-93) 加密的 Base64 请求体."""
    return aes_cbc_pkcs7_decrypt(base64.b64decode(encrypted_body_b64))


def sort_cloudid_form_body(form_data: str | Mapping[str, str]) -> str:
    """复现 gz.a 对 CloudID 表单做 URL 解码并按 key 字典序重排为 'k1=v1&k2=v2'."""
    if isinstance(form_data, Mapping):
        items = [(str(k), str(v)) for k, v in form_data.items()]
    else:
        if not form_data:
            return ""
        items = []
        for pair in form_data.split("&"):
            if not pair:
                continue
            if "=" in pair:
                k, v = pair.split("=", 1)
                items.append((unquote_plus(k), unquote_plus(v)))
            else:
                items.append((unquote_plus(pair), ""))
    items.sort(key=lambda kv: kv[0])
    return "&".join(f"{k}={v}" for k, v in items)


def sign_cloudid_request(
    sign_version: str,
    udid: str,
    old_udid: str,
    sorted_form_body: str,
    app_id: str,
    req_ts: str,
    app_secret: str,
) -> str:
    """复现 libencrypt.so -> Java_com_zhihu_android_cloudid_CloudIDHelper_encrypt."""
    effective_udid = udid if udid else (old_udid if old_udid else "")
    msg = f"{app_id}{sign_version}{sorted_form_body}{effective_udid}{req_ts}".encode()
    return hmac.new(app_secret.encode("utf-8"), msg, hashlib.sha1).hexdigest().lower()


def cloudid_encrypt_without_securekey(text: str) -> str:
    """复现 libencrypt.so -> Java_com_zhihu_android_cloudid_CloudIDHelper_encryptWithoutSecurekey."""
    wrapped_key = f"{CLOUDID_NOKEY_UUID}{text}{CLOUDID_NOKEY_UUID}".encode()
    digest = hmac.new(wrapped_key, CLOUDID_NOKEY_UUID.encode("utf-8"), hashlib.sha1).digest()
    nul = digest.find(0)
    if nul != -1:
        digest = digest[:nul]
    return base64.b64encode(digest).decode("ascii")


def sign_oauth_authorisation(
    grant_type: str,
    client_id: str,
    source: str,
    timestamp: str,
    client_secret: str,
) -> str:
    """复现 Authorisation.calculateRFC2104HMAC(grantType + clientId + source + timestamp, clientSecret)."""
    msg = f"{grant_type}{client_id}{source}{timestamp}".encode()
    return hmac.new(client_secret.encode("utf-8"), msg, hashlib.sha1).hexdigest().lower()


def compute_rsp_hash(authorization: str, x_udid: str) -> str:
    """复现 AccountDecorator 响应头完整性校验 x-rsp-hash = SHA256(authorization + x-udid)."""
    return hashlib.sha256(f"{authorization}{x_udid}".encode()).hexdigest().lower()


def decrypt_st_ruid(st_ruid_b64: str) -> dict[str, str]:
    """复现 fingerprint.utils.r 解密本地 st_ruid 并拆分为 X-ZST-82 与 X-ZST-81."""
    raw = aes_cbc_pkcs7_decrypt(
        base64.b64decode(st_ruid_b64),
        key=RUID_AES128_KEY,
        iv=RUID_AES128_IV,
    ).decode("utf-8")
    parts = raw.split("|", 1)
    zst_82 = parts[0]
    zst_81 = parts[1] if len(parts) > 1 else ""
    return {"raw": raw, "X-ZST-82": zst_82, "X-ZST-81": zst_81}


def encrypt_dfp_header(device_json: str, aes256_key: bytes = ZST_AES256_KEY) -> str:
    """复现 fingerprint.device.f.b() -> x-at-df-if (GZIP + AES-256-CBC/PKCS7 + URLSafe Base64)."""
    if len(aes256_key) != 32:
        raise ValueError("aes256_key must be 32 bytes")
    compressed = gzip.compress(device_json.encode("utf-8"))
    ct = aes_cbc_pkcs7_encrypt(compressed, key=aes256_key, iv=aes256_key[:16])
    return base64.urlsafe_b64encode(ct).decode("ascii")


def decrypt_dfp_header(dfp_header_b64: str, aes256_key: bytes = ZST_AES256_KEY) -> str:
    """逆向解包 x-at-df-if 请求头为原始 JSON 字符串."""
    if len(aes256_key) != 32:
        raise ValueError("aes256_key must be 32 bytes")
    pad_len = (-len(dfp_header_b64)) % 4
    ct = base64.urlsafe_b64decode(dfp_header_b64 + ("=" * pad_len))
    compressed = aes_cbc_pkcs7_decrypt(ct, key=aes256_key, iv=aes256_key[:16])
    return gzip.decompress(compressed).decode("utf-8")


def encrypt_zst_events_payload(device_json: str, aes256_key: bytes = ZST_AES256_KEY) -> str:
    """复现 fingerprint.utils.q.l() -> /zst/events/s|d 请求体封装 (URLSafeB64 + '=' 补齐 16 字节 + AES-256-CBC/NoPadding)."""
    if len(aes256_key) != 32:
        raise ValueError("aes256_key must be 32 bytes")
    b64_inner = base64.urlsafe_b64encode(device_json.encode("utf-8")).decode("ascii")
    rem = len(b64_inner) % 16
    if rem != 0:
        b64_inner += "=" * (16 - rem)
    encryptor = Cipher(algorithms.AES(aes256_key), modes.CBC(aes256_key[:16])).encryptor()
    ct = encryptor.update(b64_inner.encode("ascii")) + encryptor.finalize()
    return base64.urlsafe_b64encode(ct).decode("ascii")


def sign_zst_events_request(
    encrypted_body: str,
    req_ts_ms: str,
    udid: str = "",
    zst_82: str = "",
    app_id: str = CLOUDID_APP_ID,
    platform_id: str = ZST_PLATFORM_ID,
    hmac_key: bytes = ZST_HMAC_KEY,
) -> str:
    """复现 fingerprint.utils.q.m() + d.c() 生成 /zst/events/* 的 X-REQ-SIGNATURE.

    注：d.d("HmacSHA256") 通过故意触发 codePointAt(10) 越界异常在 catch 分支计算
    "HmacSHA" + (256 >> 8) = "HmacSHA1"，实际签名算法为 HMAC-SHA1。
    """
    msg = f"{app_id}{platform_id}{req_ts_ms}{encrypted_body}{udid}{zst_82}".encode()
    return hmac.new(hmac_key, msg, hashlib.sha1).hexdigest().lower()


def main() -> None:
    parser = argparse.ArgumentParser(description="Zhihu 11.20.0 standalone protocol CLI")
    parser.add_argument(
        "--mode", required=True, choices=["zse96", "body-encrypt", "laes-raw", "cloudid-auth"]
    )
    parser.add_argument("--url", default="")
    parser.add_argument("--app-version", default="11.20.0")
    parser.add_argument("--authorization", default="")
    parser.add_argument("--udid", default="")
    parser.add_argument("--old-udid", default="")
    parser.add_argument("--body", default="")
    parser.add_argument("--plaintext", default="")
    parser.add_argument("--app-id", default=CLOUDID_APP_ID)
    parser.add_argument("--sign-version", default="2")
    parser.add_argument("--timestamp", default="1700000000")
    parser.add_argument("--secret", default="test_secret_key")
    parser.add_argument("--grant-type", default="password")
    args = parser.parse_args()

    if args.mode == "laes-raw":
        raw = args.plaintext.encode("utf-8")
        ct = aes_cbc_pkcs7_encrypt(raw)
        rt = aes_cbc_pkcs7_decrypt(ct)
        out = {
            "mode": "laes-raw",
            "plaintext": args.plaintext,
            "cipher_hex": ct.hex(),
            "cipher_b64": base64.b64encode(ct).decode("ascii"),
            "roundtrip_ok": rt == raw,
        }
    elif args.mode == "zse96":
        body_bytes = args.body.encode("utf-8") if args.body else None
        res = generate_zse96_headers(
            url=args.url,
            app_version=args.app_version or None,
            authorization=args.authorization or None,
            x_udid=args.udid or None,
            body=body_bytes,
        )
        out = {"mode": "zse96", **res}
    elif args.mode == "body-encrypt":
        raw_body = args.body.encode("utf-8")
        enc = encrypt_sensitive_body(raw_body)
        dec = decrypt_sensitive_body(enc["encrypted_body_b64"])
        out = {
            "mode": "body-encrypt",
            "X-Zse-93": enc["X-Zse-93"],
            "encrypted_body_b64": enc["encrypted_body_b64"],
            "roundtrip_utf8": dec.decode("utf-8"),
        }
    else:
        sorted_body = sort_cloudid_form_body(args.body)
        cid_sig = sign_cloudid_request(
            sign_version=args.sign_version,
            udid=args.udid,
            old_udid=args.old_udid,
            sorted_form_body=sorted_body,
            app_id=args.app_id,
            req_ts=args.timestamp,
            app_secret=args.secret,
        )
        nokey_sig = cloudid_encrypt_without_securekey(args.plaintext or "hello_zhihu_11_20_0")
        oauth_sig = sign_oauth_authorisation(
            grant_type=args.grant_type,
            client_id="client_demo",
            source="com.zhihu.android",
            timestamp=args.timestamp,
            client_secret=args.secret,
        )
        rsp_hash = compute_rsp_hash(
            args.authorization or "oauth client_demo", args.udid or "udid_demo"
        )
        out = {
            "mode": "cloudid-auth",
            "x_req_signature": cid_sig,
            "without_securekey": nokey_sig,
            "oauth_signature": oauth_sig,
            "x_rsp_hash": rsp_hash,
        }

    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
