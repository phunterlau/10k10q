from __future__ import annotations

import os
import random
import time
from pathlib import Path
from typing import Any

import requests

from .utils import ensure_dir, sha256_bytes, write_json

# Retry only transient server-side failures and rate limiting; never 404 (used for XBRL probing).
_RETRY_STATUSES: frozenset[int] = frozenset({429, 500, 502, 503, 504})
_BACKOFF_DELAYS: tuple[float, ...] = (0.5, 2.0, 8.0)


class SECClientError(RuntimeError):
    pass


class SECClient:
    """Small SEC HTTP client with fair-access user-agent and simple rate limiting."""

    def __init__(
        self,
        user_agent: str | None = None,
        rate_per_second: float = 8.0,
        timeout: int = 30,
    ) -> None:
        self.user_agent = user_agent or os.environ.get(
            "SEC_AGENT_USER_AGENT", "sec-codex-report-agent contact@example.com"
        )
        self.rate_per_second = rate_per_second
        self.timeout = timeout
        self._last_request_at = 0.0
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": self.user_agent,
                "Accept-Encoding": "gzip, deflate",
                "Accept": "application/json,text/html,application/xhtml+xml,text/plain,*/*",
            }
        )

    def _wait(self) -> None:
        if self.rate_per_second <= 0:
            return
        min_gap = 1.0 / self.rate_per_second
        elapsed = time.time() - self._last_request_at
        if elapsed < min_gap:
            time.sleep(min_gap - elapsed)
        self._last_request_at = time.time()

    def get(self, url: str) -> requests.Response:
        self._wait()
        resp = self.session.get(url, timeout=self.timeout)
        for delay in _BACKOFF_DELAYS:
            if resp.status_code not in _RETRY_STATUSES:
                break
            time.sleep(delay + random.uniform(0, 0.5))
            self._wait()
            resp = self.session.get(url, timeout=self.timeout)
        if resp.status_code >= 400:
            raise SECClientError(f"GET {url} failed: HTTP {resp.status_code}: {resp.text[:200]}")
        return resp

    def get_json(self, url: str) -> Any:
        return self.get(url).json()

    def get_text(self, url: str) -> str:
        resp = self.get(url)
        resp.encoding = resp.encoding or "utf-8"
        return resp.text

    def download(self, url: str, path: str | Path) -> dict[str, Any]:
        resp = self.get(url)
        data = resp.content
        p = Path(path)
        ensure_dir(p.parent)
        p.write_bytes(data)
        return {
            "url": url,
            "path": str(p),
            "bytes": len(data),
            "sha256": sha256_bytes(data),
            "content_type": resp.headers.get("content-type"),
        }

    def download_json(self, url: str, path: str | Path) -> dict[str, Any]:
        obj = self.get_json(url)
        write_json(path, obj)
        return {"url": url, "path": str(path)}
