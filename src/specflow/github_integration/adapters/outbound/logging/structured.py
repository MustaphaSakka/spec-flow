from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

_SENSITIVE_KEY_PARTS = (
    "secret",
    "signature",
    "token",
    "password",
    "authorization",
    "body",
    "title",
    "content",
)


class JsonStructuredLogger:
    """Journalisation JSON corrélée avec garde-fou de rédaction des clés sensibles."""

    def __init__(self, logger_name: str = "specflow.github_integration") -> None:
        self._logger = logging.getLogger(logger_name)

    def info(self, event: str, **fields: object) -> None:
        self._emit(logging.INFO, event, fields, security=False)

    def warning(self, event: str, **fields: object) -> None:
        self._emit(logging.WARNING, event, fields, security=False)

    def error(self, event: str, **fields: object) -> None:
        self._emit(logging.ERROR, event, fields, security=False)

    def security(self, event: str, **fields: object) -> None:
        self._emit(logging.WARNING, event, fields, security=True)

    def _emit(self, level: int, event: str, fields: dict[str, object], *, security: bool) -> None:
        payload: dict[str, object] = {
            "event": event,
            "level": logging.getLevelName(level).lower(),
            "timestamp": datetime.now(tz=UTC).isoformat(),
        }
        if security:
            payload["security"] = True
        for key, value in fields.items():
            if not isinstance(key, str) or not key:
                continue
            if any(part in key.lower() for part in _SENSITIVE_KEY_PARTS):
                payload[key] = "[REDACTED]"
            else:
                payload[key] = value
        self._logger.log(level, json.dumps(payload, ensure_ascii=False, default=str, sort_keys=True))
