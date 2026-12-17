from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

_SENSITIVE_KEY_PARTS = (
    "secret",
    "signature",
    "token",
    "password",
    "authorization",
    "payload",
    "body",
    "title",
    "content",
)


class JsonDeliveryLogger:
    """Logs structurés JSON avec corrélation et rédaction des champs sensibles."""

    def __init__(self, logger_name: str = "specflow.event_delivery") -> None:
        self._logger = logging.getLogger(logger_name)

    def info(self, event: str, **fields: object) -> None:
        self._emit(logging.INFO, event, fields)

    def warning(self, event: str, **fields: object) -> None:
        self._emit(logging.WARNING, event, fields)

    def error(self, event: str, **fields: object) -> None:
        self._emit(logging.ERROR, event, fields)

    def _emit(self, level: int, event: str, fields: dict[str, object]) -> None:
        payload: dict[str, object] = {
            "event": event,
            "level": logging.getLevelName(level).lower(),
            "timestamp": datetime.now(tz=UTC).isoformat(),
        }
        for key, value in fields.items():
            if any(part in key.lower() for part in _SENSITIVE_KEY_PARTS):
                payload[key] = "[REDACTED]"
            else:
                payload[key] = value
        self._logger.log(level, json.dumps(payload, ensure_ascii=False, default=str, sort_keys=True))


class InMemoryMetricsCollector:
    """Métriques opérationnelles en mémoire (compteurs, jauges, histogrammes simples)."""

    def __init__(self) -> None:
        self._counters: dict[str, int] = {}
        self._gauges: dict[str, float] = {}
        self._observations: dict[str, list[float]] = {}

    def increment(self, name: str, value: int = 1) -> None:
        self._counters[name] = self._counters.get(name, 0) + value

    def set_gauge(self, name: str, value: float) -> None:
        self._gauges[name] = value

    def observe_seconds(self, name: str, seconds: float) -> None:
        self._observations.setdefault(name, []).append(seconds)

    def snapshot(self) -> dict[str, Any]:
        return {
            "counters": dict(self._counters),
            "gauges": dict(self._gauges),
            "observations": {name: list(values) for name, values in self._observations.items()},
        }

    def counter(self, name: str) -> int:
        return self._counters.get(name, 0)
