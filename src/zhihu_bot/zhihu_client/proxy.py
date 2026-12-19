from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from urllib.parse import quote, unquote

import httpx

from .exceptions import ZhihuError

SUPPORTED_PROXY_SCHEMES = frozenset({"http", "https", "socks5", "socks5h"})


def _is_public_ip(addr: str) -> bool:
    ip = ipaddress.ip_address(addr)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(
        ip.is_global
        and not ip.is_loopback
        and not ip.is_private
        and not ip.is_link_local
        and not ip.is_reserved
        and not ip.is_multicast
        and not ip.is_unspecified
    )


def _split_host_port(hostport: str) -> tuple[str, int]:
    if not hostport:
        raise ZhihuError("代理地址缺少主机与端口")

    if hostport.startswith("["):
        end_bracket = hostport.find("]")
        if end_bracket == -1:
            raise ZhihuError("IPv6 代理地址格式无效")
        host = hostport[1:end_bracket].strip()
        rest = hostport[end_bracket + 1 :]
        if not rest.startswith(":"):
            raise ZhihuError("代理地址缺少端口号")
        port_raw = rest[1:]
    else:
        if ":" not in hostport:
            raise ZhihuError("代理地址缺少端口号")
        host, port_raw = hostport.rsplit(":", 1)
        host = host.strip()

    if not host:
        raise ZhihuError("代理主机名不能为空")
    if not port_raw.isdigit():
        raise ZhihuError("代理端口号必须为数字")
    port = int(port_raw)
    if not (1 <= port <= 65535):
        raise ZhihuError("代理端口号超出范围（1-65535）")
    return host, port


def parse_and_normalize_proxy_url(raw: str) -> str:
    """Parses, validates syntax, and canonicalizes an HTTP/HTTPS/SOCKS5 proxy URL."""
    text = raw.strip()
    if not text:
        raise ZhihuError("代理地址不能为空")
    if re.search(r"\s", text):
        raise ZhihuError("代理地址不能包含空格或换行")
    if "://" not in text:
        raise ZhihuError("格式无效，需以 http:// 或 socks5:// 开头")

    scheme_raw, remainder = text.split("://", 1)
    scheme = scheme_raw.lower()
    # Only allow standard http/https proxy schemes
    if scheme not in SUPPORTED_PROXY_SCHEMES:
        raise ZhihuError("仅支持 http://、https://、socks5:// 或 socks5h:// 代理")

    remainder = remainder.rstrip("/")
    if not remainder:
        raise ZhihuError("代理地址格式无效")

    if "@" in remainder:
        userinfo, _, hostport = remainder.rpartition("@")
        if not userinfo:
            raise ZhihuError("代理认证信息格式无效")
        if ":" in userinfo:
            raw_user, raw_pass = userinfo.split(":", 1)
            enc_user = quote(unquote(raw_user), safe="")
            enc_pass = quote(unquote(raw_pass), safe="")
            auth_prefix = f"{enc_user}:{enc_pass}@"
        else:
            enc_user = quote(unquote(userinfo), safe="")
            auth_prefix = f"{enc_user}@"
    else:
        auth_prefix = ""
        hostport = remainder

    if "/" in hostport or "?" in hostport or "#" in hostport:
        raise ZhihuError("代理地址格式无效")

    host, port = _split_host_port(hostport)
    host_fmt = f"[{host}]" if ":" in host else host
    canonical = f"{scheme}://{auth_prefix}{host_fmt}:{port}"

    try:
        parsed = httpx.URL(canonical)
    except Exception as exc:
        raise ZhihuError(f"代理地址格式无效：{exc}") from exc
    if not parsed.host:
        raise ZhihuError("代理地址缺少主机或端口")
    return canonical


async def validate_proxy_address(raw: str, *, allow_private: bool = False) -> str:
    """Validates proxy URL syntax and ensures target proxy host resolves to a public IP."""
    canonical = parse_and_normalize_proxy_url(raw)
    if allow_private:
        return canonical

    parsed = httpx.URL(canonical)
    host = (parsed.host or "").strip().lower()
    port = parsed.port or (443 if parsed.scheme == "https" else 80)

    host_no_dot = host.rstrip(".")
    if host_no_dot == "localhost" or host_no_dot.endswith(".localhost"):
        raise ZhihuError("不支持本机或内网代理地址")

    try:
        ipaddress.ip_address(host)
        is_literal_ip = True
    except ValueError:
        is_literal_ip = False

    if is_literal_ip:
        if not _is_public_ip(host):
            raise ZhihuError("不支持本机或内网代理地址")
        return canonical

    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ZhihuError(f"无法解析代理域名：{host}") from exc

    if not infos:
        raise ZhihuError(f"无法解析代理域名：{host}")

    for info in infos:
        sockaddr = info[4]
        resolved_ip = str(sockaddr[0]).split("%", 1)[0]
        if not _is_public_ip(resolved_ip):
            raise ZhihuError("不支持本机或内网代理地址")

    return canonical


def mask_proxy_url(proxy_url: str) -> str:
    """Masks password in proxy URL for clean UI display."""
    cleaned = proxy_url.strip()
    if not cleaned:
        return "未配置"
    try:
        u = httpx.URL(cleaned)
    except Exception:
        return cleaned
    host = u.host or ""
    host_fmt = f"[{host}]" if ":" in host else host
    resolved_port = u.port
    if resolved_port is None and ":" in cleaned.split("://", 1)[-1].rpartition("@")[-1]:
        try:
            _, resolved_port = _split_host_port(cleaned.split("://", 1)[-1].rpartition("@")[-1])
        except ZhihuError:
            resolved_port = None
    port_part = f":{resolved_port}" if resolved_port else ""
    if u.username or u.password:
        user_disp = unquote(u.username) if u.username else ""
        auth_disp = f"{user_disp}:***" if user_disp else "***"
        return f"{u.scheme}://{auth_disp}@{host_fmt}{port_part}"
    return f"{u.scheme}://{host_fmt}{port_part}"
