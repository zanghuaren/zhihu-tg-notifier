from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _default_project_root() -> Path:
    """Returns the repository root in a source checkout, or cwd when installed."""
    candidate = Path(__file__).resolve().parent.parent.parent
    if (candidate / "pyproject.toml").is_file():
        return candidate
    return Path.cwd()


PROJECT_ROOT = _default_project_root()

VALID_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})


def _load_dotenv_file(dotenv_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not dotenv_path.is_file():
        return values
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            values[key] = val
    return values


def _parse_int_env(name: str, raw: str, *, minimum: int) -> int:
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"环境变量 {name} 必须为整数，当前值: {raw!r}") from exc
    return max(minimum, value)


@dataclass(slots=True)
class AppConfig:
    data_dir: Path
    session_path: Path
    db_path: Path
    telegram_bot_token: str = ""
    poll_interval_seconds: int = 180
    max_subs_per_user: int = 30
    max_poll_concurrency: int = 3
    manual_poll_cooldown_seconds: int = 30
    allow_private_proxy: bool = False
    telegram_proxy_url: str | None = None
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, data_dir: Path | None = None, env_file: Path | None = None) -> AppConfig:
        file_vars = _load_dotenv_file(env_file or (PROJECT_ROOT / ".env"))

        def get_var(name: str, default: str = "") -> str:
            if name in os.environ:
                return os.environ[name].strip()
            return file_vars.get(name, default).strip()

        resolved_data_dir = Path(
            data_dir or get_var("ZHIHU_DATA_DIR") or (PROJECT_ROOT / "data")
        ).resolve()
        poll_raw = get_var("ZHIHU_POLL_INTERVAL", "180") or "180"
        max_subs_raw = get_var("ZHIHU_MAX_SUBS_PER_USER", "30") or "30"
        max_conc_raw = get_var("ZHIHU_MAX_POLL_CONCURRENCY", "3") or "3"
        cooldown_raw = get_var("ZHIHU_MANUAL_POLL_COOLDOWN", "30") or "30"
        allow_priv = get_var("ZHIHU_ALLOW_PRIVATE_PROXY", "").lower() in ("1", "true", "yes")
        log_level = (get_var("ZHIHU_LOG_LEVEL", "INFO") or "INFO").upper()
        if log_level not in VALID_LOG_LEVELS:
            raise ValueError(
                f"环境变量 ZHIHU_LOG_LEVEL 无效: {log_level!r}（可选: {', '.join(sorted(VALID_LOG_LEVELS))}）"
            )
        tg_proxy = (
            get_var("ZHIHU_TG_PROXY_URL")
            or os.environ.get("HTTPS_PROXY", "").strip()
            or os.environ.get("https_proxy", "").strip()
            or os.environ.get("ALL_PROXY", "").strip()
            or os.environ.get("all_proxy", "").strip()  # noqa: SIM112 - lowercase proxy convention
            or None
        )
        return cls(
            data_dir=resolved_data_dir,
            session_path=resolved_data_dir / "cli_session.json",
            db_path=resolved_data_dir / "subscriptions.db",
            telegram_bot_token=get_var("ZHIHU_TG_BOT_TOKEN"),
            poll_interval_seconds=_parse_int_env("ZHIHU_POLL_INTERVAL", poll_raw, minimum=30),
            max_subs_per_user=_parse_int_env("ZHIHU_MAX_SUBS_PER_USER", max_subs_raw, minimum=1),
            max_poll_concurrency=_parse_int_env(
                "ZHIHU_MAX_POLL_CONCURRENCY", max_conc_raw, minimum=1
            ),
            manual_poll_cooldown_seconds=_parse_int_env(
                "ZHIHU_MANUAL_POLL_COOLDOWN", cooldown_raw, minimum=5
            ),
            allow_private_proxy=allow_priv,
            telegram_proxy_url=tg_proxy,
            log_level=log_level,
        )
