from __future__ import annotations

import contextlib
import json
import os
import secrets
import time
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Protocol, runtime_checkable
from urllib.parse import quote_plus

from zhihu_protocol import (
    API_VERSION,
    APP_BUILD,
    APP_PACKAGE,
    APP_VERSION,
    CLOUDID_APP_ID,
    OAUTH_CLIENT_ID,
    ZST_PLATFORM_ID,
)

from .devices import (
    WEBVIEW_CHROME_VERSIONS,
    generate_install_time_ms,
    generate_memory_and_storage_mb,
    generate_oaid_for_brand,
    select_model_spec,
)


@dataclass(slots=True)
class DeviceProfile:
    brand: str = "Redmi"
    model: str = "M2104K10AC"
    device_name: str = "chopin"
    os_release: str = "13"
    build_id: str = "TP1A.220624.014"
    width: int = 1080
    height: int = 2400
    installer: str = "zhihuwap64"
    cpu_freq_khz: int = 2600000
    total_mem_mb: int = 7812
    free_mem_mb: int = 3840
    total_storage_mb: int = 238450
    free_storage_mb: int = 118420
    chrome_version: str = "120.0.6099.144"
    oaid: str = ""
    uuid: str = field(default_factory=lambda: str(uuid.uuid4()))
    guid: str = field(default_factory=lambda: secrets.token_hex(8))
    install_time_ms: int = field(default_factory=generate_install_time_ms)

    @classmethod
    def generate(
        cls,
        *,
        seed_key: str | int | None = None,
        model: str | None = None,
    ) -> DeviceProfile:
        """Generates a self-consistent C2+C3 Android device profile from the model catalog."""
        spec = select_model_spec(seed_key=seed_key, model=model)
        tt_mem, fr_mem, tt_st, fr_st = generate_memory_and_storage_mb(spec)
        return cls(
            brand=spec.brand,
            model=spec.model,
            device_name=spec.device_name,
            os_release=spec.os_release,
            build_id=spec.build_id,
            width=spec.width,
            height=spec.height,
            installer="zhihuwap64",
            cpu_freq_khz=spec.cpu_freq_khz,
            total_mem_mb=tt_mem,
            free_mem_mb=fr_mem,
            total_storage_mb=tt_st,
            free_storage_mb=fr_st,
            chrome_version=secrets.choice(WEBVIEW_CHROME_VERSIONS),
            oaid=generate_oaid_for_brand(spec.brand),
            uuid=str(uuid.uuid4()),
            guid=secrets.token_hex(8),
            install_time_ms=generate_install_time_ms(),
        )

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> DeviceProfile:
        valid_keys = {f.name for f in fields(cls)}
        filtered = {k: v for k, v in raw.items() if k in valid_keys}
        return cls(**filtered)

    @property
    def user_agent(self) -> str:
        return (
            f"{APP_PACKAGE}/Futureve/{APP_VERSION} "
            f"Mozilla/5.0 (Linux; Android {self.os_release}; {self.model} Build/{self.build_id}; wv) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 "
            f"Chrome/{self.chrome_version} Mobile Safari/537.36"
        )

    @property
    def x_app_za(self) -> str:
        return (
            f"OS=Android"
            f"&Release={quote_plus(self.os_release)}"
            f"&Model={quote_plus(self.model)}"
            f"&VersionName={quote_plus(APP_VERSION)}"
            f"&VersionCode={APP_BUILD}"
            f"&Product={APP_PACKAGE}"
            f"&Width={self.width}"
            f"&Height={self.height}"
            f"&Installer={quote_plus(self.installer)}"
            f"&DeviceType=AndroidPhone"
            f"&Brand={quote_plus(self.brand)}"
        )

    def cloudid_form_fields(self) -> dict[str, str]:
        """Sorted key-value map matching DeviceInfo.Builder.transForm()."""
        form: dict[str, str] = {
            "android_id": self.guid,
            "app_build": APP_BUILD,
            "app_install_time": str(self.install_time_ms),
            "app_version": APP_VERSION,
            "app_ticket": "interface is empty",
            "bt_ck": "0",
            "bundle_id": APP_PACKAGE,
            "cp_ct": "8",
            "cp_fq": str(self.cpu_freq_khz),
            "cp_tp": "arm64-v8a",
            "cp_us": "12",
            "d_n": self.device_name,
            "fr_mem": str(self.free_mem_mb),
            "fr_st": str(self.free_storage_mb),
            "latitude": "0.0",
            "longitude": "0.0",
            "nt_st": "1",
            "ph_br": self.brand,
            "ph_md": self.model,
            "ph_os": f"Android {self.os_release}",
            "ph_sn": "unknown",
            "pre_install": "InterfaceIsNull",
            "tt_mem": str(self.total_mem_mb),
            "tt_st": str(self.total_storage_mb),
            "tz_of": "28800",
            "uuid": self.uuid,
            "zx_expired": "0",
        }
        if self.oaid:
            form["oaid"] = self.oaid
        return dict(sorted(form.items(), key=lambda kv: kv[0]))

    def zst_fingerprint_json(self, action: str = "APP_LAUNCH") -> str:
        """Device fingerprint payload matching com.zhihu.android.library.fingerprint.a.j()."""
        payload = {
            "guid": self.guid,
            "app_id": CLOUDID_APP_ID,
            "app_version": APP_VERSION,
            "app_build": APP_BUILD,
            "api_version": API_VERSION,
            "platform_id": ZST_PLATFORM_ID,
            "timezone": "8",
            "action": action,
            "total_storage": str(self.total_storage_mb),
            "free_storage": str(self.free_storage_mb),
            "noti_settings": "1",
            "device_name": self.device_name,
            "phone_brand": self.brand,
            "phone_model": self.model,
            "phone_os": f"Android {self.os_release}",
            "phone_sn": "unknown",
            "icid": "0",
            "cpu_usage": "12",
            "is_dbg": "0",
            "is_jail_break": "0",
            "user_agent": self.user_agent,
            "network_type": "WIFI",
            "screen_width": str(self.width),
            "screen_length": str(self.height),
            "screen_resolution": f"{self.width}x{self.height}",
        }
        return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)


@dataclass(slots=True)
class AuthToken:
    access_token: str
    refresh_token: str
    expires_at: int
    uid: str = ""
    user_id: int = 0
    z_c0: str = ""
    phone: str = ""
    user_name: str = ""
    url_token: str = ""

    @property
    def is_expired(self) -> bool:
        return self.expires_at > 0 and time.time() >= (self.expires_at - 300)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> AuthToken:
        valid_keys = {f.name for f in fields(cls)}
        filtered = {k: v for k, v in raw.items() if k in valid_keys}
        return cls(**filtered)

    @classmethod
    def from_token_response(cls, data: dict[str, Any], phone: str = "") -> AuthToken:
        now = int(time.time())
        expires_in = int(data.get("expires_in") or 2592000)
        cookie_obj = data.get("cookie")
        z_c0 = ""
        if isinstance(cookie_obj, dict):
            z_c0 = str(cookie_obj.get("z_c0") or "")
        return cls(
            access_token=str(data["access_token"]),
            refresh_token=str(data.get("refresh_token") or ""),
            expires_at=now + expires_in,
            uid=str(data.get("uid") or ""),
            user_id=int(data.get("user_id") or 0),
            z_c0=z_c0,
            phone=phone,
        )


@dataclass(slots=True)
class ZhihuSession:
    device: DeviceProfile = field(default_factory=DeviceProfile.generate)
    udid: str = ""
    zst_82: str = ""
    zst_81: str = ""
    cookies: dict[str, str] = field(default_factory=dict)
    token: AuthToken | None = None

    @classmethod
    def new_for_user(
        cls,
        seed_key: str | int | None = None,
        *,
        model: str | None = None,
    ) -> ZhihuSession:
        return cls(device=DeviceProfile.generate(seed_key=seed_key, model=model))

    @property
    def is_logged_in(self) -> bool:
        return self.token is not None and bool(self.token.access_token)

    @property
    def authorization_header(self) -> str:
        if self.token and self.token.access_token:
            return f"Bearer {self.token.access_token}"
        return f"oauth {OAUTH_CLIENT_ID}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "device": asdict(self.device),
            "udid": self.udid,
            "zst_82": self.zst_82,
            "zst_81": self.zst_81,
            "cookies": dict(self.cookies),
            "token": asdict(self.token) if self.token else None,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ZhihuSession:
        dev_raw = raw.get("device")
        tok_raw = raw.get("token")
        cookies_raw = raw.get("cookies")
        cookies = (
            {str(k): str(v) for k, v in cookies_raw.items()}
            if isinstance(cookies_raw, dict)
            else {}
        )
        device = (
            DeviceProfile.from_dict(dev_raw)
            if isinstance(dev_raw, dict) and dev_raw
            else DeviceProfile.generate()
        )
        token = AuthToken.from_dict(tok_raw) if isinstance(tok_raw, dict) and tok_raw else None
        return cls(
            device=device,
            udid=str(raw.get("udid") or ""),
            zst_82=str(raw.get("zst_82") or ""),
            zst_81=str(raw.get("zst_81") or ""),
            cookies=cookies,
            token=token,
        )

    @classmethod
    def from_json(cls, raw_json: str) -> ZhihuSession:
        return cls.from_dict(json.loads(raw_json))


@runtime_checkable
class SessionStoreProtocol(Protocol):
    def load(self) -> ZhihuSession: ...
    def save(self, session: ZhihuSession) -> None: ...


class SessionStore:
    """Persists a standalone ZhihuSession atomically on disk with 0600 permissions (for CLI)."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> ZhihuSession:
        if not self.path.exists():
            session = ZhihuSession.new_for_user()
            self.save(session)
            return session
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        return ZhihuSession.from_dict(raw)

    def save(self, session: ZhihuSession) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        content = json.dumps(session.to_dict(), ensure_ascii=False, indent=2) + "\n"
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(content)
            os.replace(tmp_path, self.path)
        except Exception:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)
            raise
