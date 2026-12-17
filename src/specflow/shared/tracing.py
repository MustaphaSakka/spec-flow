from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from typing import Protocol

SpanAttributeValue = str | int | float | bool


class SpanHandle(Protocol):
    """Span technique minimal (OpenTelemetry ou implémentation de test)."""

    def set_attribute(self, key: str, value: SpanAttributeValue) -> None: ...

    def record_exception(self, exception: BaseException) -> None: ...


class TechnicalTracer(Protocol):
    """Tracer d'observabilité technique uniquement (jamais l'observabilité IA/Langfuse)."""

    def start_span(
        self,
        name: str,
        attributes: Mapping[str, SpanAttributeValue] | None = None,
    ) -> AbstractContextManager[SpanHandle]: ...


class _NoOpSpan:
    def set_attribute(self, key: str, value: SpanAttributeValue) -> None:
        _ = (key, value)

    def record_exception(self, exception: BaseException) -> None:
        _ = exception


class NoOpTracer:
    @contextmanager
    def start_span(
        self,
        name: str,
        attributes: Mapping[str, SpanAttributeValue] | None = None,
    ) -> Iterator[SpanHandle]:
        _ = (name, attributes)
        yield _NoOpSpan()


def span_attributes(**fields: object) -> dict[str, SpanAttributeValue]:
    """Filtre les valeurs absentes et ne conserve que les attributs scalaires OTel."""

    attributes: dict[str, SpanAttributeValue] = {}
    for key, value in fields.items():
        if isinstance(value, (str, int, float, bool)):
            attributes[key] = value
    return attributes


__all__ = [
    "NoOpTracer",
    "SpanAttributeValue",
    "SpanHandle",
    "TechnicalTracer",
    "span_attributes",
    "_NoOpSpan",
]
