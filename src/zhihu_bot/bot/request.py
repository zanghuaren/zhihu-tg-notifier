from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx
from telegram.error import BadRequest, NetworkError
from telegram.request import HTTPXRequest, RequestData

logger = logging.getLogger(__name__)


class ResilientTelegramRequest(HTTPXRequest):
    """HTTPXRequest with short keepalive expiry and automatic retry on transient proxy drops."""

    def __init__(
        self,
        *,
        proxy: str | None = None,
        connect_timeout: float = 15.0,
        read_timeout: float = 30.0,
        write_timeout: float = 20.0,
        max_attempts: int = 3,
    ) -> None:
        self._max_attempts = max(1, max_attempts)
        limits = httpx.Limits(
            max_connections=32,
            max_keepalive_connections=8,
            keepalive_expiry=15.0,
        )
        super().__init__(
            connection_pool_size=32,
            connect_timeout=connect_timeout,
            read_timeout=read_timeout,
            write_timeout=write_timeout,
            pool_timeout=5.0,
            proxy=proxy,
            httpx_kwargs={"limits": limits},
        )

    async def do_request(
        self,
        url: str,
        method: str,
        request_data: RequestData | None = None,
        read_timeout: Any = HTTPXRequest.DEFAULT_NONE,
        write_timeout: Any = HTTPXRequest.DEFAULT_NONE,
        connect_timeout: Any = HTTPXRequest.DEFAULT_NONE,
        pool_timeout: Any = HTTPXRequest.DEFAULT_NONE,
    ) -> tuple[int, bytes]:
        is_get_updates = url.endswith("/getUpdates")
        attempts = 1 if is_get_updates else self._max_attempts
        delays = (0.6, 1.5, 3.0)
        last_err: Exception | None = None

        for attempt in range(attempts):
            try:
                return await super().do_request(
                    url=url,
                    method=method,
                    request_data=request_data,
                    read_timeout=read_timeout,
                    write_timeout=write_timeout,
                    connect_timeout=connect_timeout,
                    pool_timeout=pool_timeout,
                )
            except BadRequest:
                raise
            except NetworkError as exc:
                # After a write or read timeout, Telegram may have accepted a send.
                # The durable queue will retry it on the next pass.
                if url.endswith(("/sendMessage", "/sendPhoto")) and not isinstance(
                    exc.__cause__, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
                ):
                    raise
                last_err = exc
                if attempt + 1 >= attempts:
                    raise
                delay = delays[min(attempt, len(delays) - 1)]
                endpoint = url.rsplit("/", 1)[-1]
                logger.warning(
                    "Transient Telegram proxy error on %s (attempt %d/%d: %s), retrying in %.1fs",
                    endpoint,
                    attempt + 1,
                    attempts,
                    type(exc).__name__,
                    delay,
                )
                await asyncio.sleep(delay)

        assert last_err is not None
        raise last_err
