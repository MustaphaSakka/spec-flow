from __future__ import annotations

from collections.abc import Mapping, Sequence

from ..application.contracts import Subscription


class StaticSubscriptionRegistry:
    """Registre de souscriptions en mémoire (source_module, event_type) -> consommateurs."""

    def __init__(
        self,
        subscriptions: Mapping[tuple[str, str], Sequence[Subscription]] | None = None,
    ) -> None:
        self._subscriptions: dict[tuple[str, str], tuple[Subscription, ...]] = {}
        if subscriptions:
            for key, values in subscriptions.items():
                self._subscriptions[key] = tuple(values)

    def register(self, source_module: str, event_type: str, subscription: Subscription) -> None:
        key = (source_module, event_type)
        existing = list(self._subscriptions.get(key, ()))
        existing.append(subscription)
        self._subscriptions[key] = tuple(existing)

    def subscriptions_for(self, source_module: str, event_type: str) -> tuple[Subscription, ...]:
        exact = self._subscriptions.get((source_module, event_type), ())
        wildcard = self._subscriptions.get((source_module, "*"), ())
        wildcard_any = self._subscriptions.get(("*", "*"), ())
        merged: dict[str, Subscription] = {}
        for item in (*exact, *wildcard, *wildcard_any):
            current = merged.get(item.consumer_name)
            if current is None or item.max_attempts > current.max_attempts:
                merged[item.consumer_name] = item
        return tuple(merged.values())
