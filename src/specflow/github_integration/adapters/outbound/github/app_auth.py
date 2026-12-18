from __future__ import annotations

import threading
from datetime import timedelta

from .....shared.clock import Clock, SystemClock
from .....shared.tracing import NoOpTracer, TechnicalTracer, span_attributes
from ....application.outbound import GitHubApiPort, InstallationToken


class CachingGitHubTokenProvider:
    """Cache mémoire éphémère des jetons d'installation GitHub, jamais persistés ni journalisés."""

    def __init__(
        self,
        *,
        api: GitHubApiPort,
        clock: Clock | None = None,
        refresh_margin_seconds: int = 60,
        tracer: TechnicalTracer | None = None,
    ) -> None:
        if refresh_margin_seconds < 0:
            raise ValueError("refresh_margin_seconds must be non-negative")
        self._api = api
        self._clock = clock if clock is not None else SystemClock()
        self._margin = timedelta(seconds=refresh_margin_seconds)
        self._lock = threading.Lock()
        self._cache: dict[tuple[int, str], InstallationToken] = {}
        self._tracer = tracer if tracer is not None else NoOpTracer()

    @property
    def cache_size(self) -> int:
        with self._lock:
            return len(self._cache)

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()

    def get_token(self, installation_id: int, repository_full_name: str) -> InstallationToken:
        key = (installation_id, repository_full_name)
        now = self._clock.now()
        with self._tracer.start_span(
            "github.auth.token",
            span_attributes(
                installation_id=installation_id,
                repository_full_name=repository_full_name,
            ),
        ) as span:
            with self._lock:
                cached = self._cache.get(key)
                if cached is not None and cached.expires_at > now + self._margin:
                    span.set_attribute("cached", True)
                    return cached
                if cached is not None:
                    self._cache.pop(key, None)
            fresh = self._api.issue_installation_token(installation_id, repository_full_name)
            if fresh.installation_id != installation_id or fresh.repository_full_name != repository_full_name:
                raise RuntimeError("GitHub installation token scope mismatch")
            with self._lock:
                self._cache[key] = fresh
            span.set_attribute("cached", False)
            span.set_attribute("expires_at", fresh.expires_at.isoformat())
            return fresh


__all__ = ["CachingGitHubTokenProvider"]
