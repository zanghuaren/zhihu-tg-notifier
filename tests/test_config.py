from __future__ import annotations

from pathlib import Path

import pytest

from zhihu_bot.config import AppConfig


def test_config_loads_dotenv_and_env_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "# Comment line",
                "ZHIHU_TG_BOT_TOKEN='file_token_123'",
                'ZHIHU_POLL_INTERVAL="120"',
                "ZHIHU_ALLOW_PRIVATE_PROXY=true",
                "ZHIHU_LOG_LEVEL=debug",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.delenv("ZHIHU_TG_BOT_TOKEN", raising=False)
    monkeypatch.delenv("ZHIHU_POLL_INTERVAL", raising=False)
    monkeypatch.delenv("ZHIHU_ALLOW_PRIVATE_PROXY", raising=False)
    monkeypatch.delenv("ZHIHU_LOG_LEVEL", raising=False)
    monkeypatch.delenv("ZHIHU_TG_PROXY_URL", raising=False)
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    monkeypatch.delenv("https_proxy", raising=False)
    monkeypatch.delenv("ALL_PROXY", raising=False)
    monkeypatch.delenv("all_proxy", raising=False)

    cfg = AppConfig.from_env(data_dir=tmp_path / "data", env_file=env_file)
    assert cfg.telegram_bot_token == "file_token_123"
    assert cfg.poll_interval_seconds == 120
    assert cfg.allow_private_proxy is True
    assert cfg.log_level == "DEBUG"
    assert cfg.telegram_proxy_url is None

    # Explicit environment variable overrides .env file and clamps minimums
    monkeypatch.setenv("ZHIHU_TG_BOT_TOKEN", "env_token_456")
    monkeypatch.setenv("ZHIHU_POLL_INTERVAL", "5")
    monkeypatch.setenv("ZHIHU_MANUAL_POLL_COOLDOWN", "1")
    cfg2 = AppConfig.from_env(data_dir=tmp_path / "data", env_file=env_file)
    assert cfg2.telegram_bot_token == "env_token_456"
    assert cfg2.poll_interval_seconds == 30
    assert cfg2.manual_poll_cooldown_seconds == 5


def test_config_rejects_invalid_int_and_log_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_env = tmp_path / ".env"
    empty_env.write_text("", encoding="utf-8")

    monkeypatch.setenv("ZHIHU_POLL_INTERVAL", "not_a_number")
    with pytest.raises(ValueError, match="ZHIHU_POLL_INTERVAL"):
        AppConfig.from_env(data_dir=tmp_path / "data", env_file=empty_env)

    monkeypatch.delenv("ZHIHU_POLL_INTERVAL", raising=False)
    monkeypatch.setenv("ZHIHU_LOG_LEVEL", "VERBOSE")
    with pytest.raises(ValueError, match="ZHIHU_LOG_LEVEL"):
        AppConfig.from_env(data_dir=tmp_path / "data", env_file=empty_env)
