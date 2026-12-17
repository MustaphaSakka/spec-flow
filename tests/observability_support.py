from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from specflow.shared.tracing import SpanAttributeValue, SpanHandle


@dataclass
class RecordedSpan:
    name: str
    attributes: dict[str, SpanAttributeValue] = field(default_factory=dict)
    exceptions: list[str] = field(default_factory=list)
    exited: bool = False


class RecordingSpan:
    def __init__(self, record: RecordedSpan) -> None:
        self._record = record

    def set_attribute(self, key: str, value: SpanAttributeValue) -> None:
        self._record.attributes[key] = value

    def record_exception(self, exception: BaseException) -> None:
        self._record.exceptions.append(type(exception).__name__)


class RecordingTracer:
    def __init__(self) -> None:
        self._records: list[RecordedSpan] = []

    @property
    def records(self) -> list[RecordedSpan]:
        return list(self._records)

    def spans(self, name: str | None = None) -> list[RecordedSpan]:
        if name is None:
            return self.records
        return [record for record in self._records if record.name == name]

    def start_span(
        self,
        name: str,
        attributes: Mapping[str, SpanAttributeValue] | None = None,
    ) -> _SpanContext:
        record = RecordedSpan(name=name, attributes=dict(attributes or {}))
        self._records.append(record)
        return _SpanContext(record, RecordingSpan(record))


class _SpanContext:
    def __init__(self, record: RecordedSpan, span: RecordingSpan) -> None:
        self._record = record
        self._span = span

    def __enter__(self) -> SpanHandle:
        return self._span

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: object,
    ) -> bool | None:
        self._record.exited = True
        if exc is not None and type(exc).__name__ not in self._record.exceptions:
            self._record.exceptions.append(type(exc).__name__)
        return None
