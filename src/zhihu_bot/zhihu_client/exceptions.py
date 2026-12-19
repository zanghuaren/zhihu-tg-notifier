from __future__ import annotations

from typing import Any


class ZhihuError(Exception):
    """Base error for Zhihu client operations."""


class ZhihuProxyRequiredError(ZhihuError):
    """Raised when attempting to access Zhihu without a configured user proxy."""


class ZhihuApiError(ZhihuError):
    """HTTP or structured API error returned by Zhihu."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 0,
        error_code: int | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.payload = payload

    def __str__(self) -> str:
        parts = [super().__str__()]
        if self.status_code:
            parts.append(f"http={self.status_code}")
        if self.error_code is not None:
            parts.append(f"code={self.error_code}")
        return f"{parts[0]} ({', '.join(parts[1:])})" if len(parts) > 1 else parts[0]


class ZhihuAuthError(ZhihuApiError):
    """Authentication token missing, expired, or rejected."""


class ZhihuCaptchaRequiredError(ZhihuApiError):
    """Server requested human verification / CAPTCHA challenge."""
