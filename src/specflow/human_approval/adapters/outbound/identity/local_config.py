from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ....domain.errors import IdentityProviderUnavailableError, InvalidDecisionError
from ....domain.value_objects import OperatorPrincipal


def _parse_operator(operator_id: str, raw: Any) -> OperatorPrincipal:
    if not isinstance(raw, dict):
        raise InvalidDecisionError(f"operator {operator_id!r} configuration must be an object")
    allowed_keys = {"roles", "permissions"}
    extra = set(raw) - allowed_keys
    if extra:
        raise InvalidDecisionError(f"operator {operator_id!r} has unknown keys: {sorted(extra)}")
    roles = raw.get("roles")
    permissions = raw.get("permissions")
    if not isinstance(roles, list) or not all(isinstance(item, str) and item.strip() for item in roles):
        raise InvalidDecisionError(f"operator {operator_id!r} roles must be a list of non-empty strings")
    if not isinstance(permissions, list) or not all(isinstance(item, str) and item.strip() for item in permissions):
        raise InvalidDecisionError(f"operator {operator_id!r} permissions must be a list of non-empty strings")
    return OperatorPrincipal(
        operator_id=operator_id,
        roles=frozenset(item.strip() for item in roles),
        permissions=frozenset(item.strip() for item in permissions),
    )


def parse_local_operators(raw: Any) -> dict[str, OperatorPrincipal]:
    if not isinstance(raw, dict) or "operators" not in raw:
        raise InvalidDecisionError("operators configuration must contain an 'operators' object")
    operators_raw = raw["operators"]
    principals: dict[str, OperatorPrincipal] = {}
    if isinstance(operators_raw, dict):
        for operator_id, config in operators_raw.items():
            if not isinstance(operator_id, str) or not operator_id.strip():
                raise InvalidDecisionError("operator ids must be non-empty strings")
            principals[operator_id] = _parse_operator(operator_id, config)
        return principals
    if isinstance(operators_raw, list):
        for entry in operators_raw:
            if not isinstance(entry, dict) or not isinstance(entry.get("operator_id"), str):
                raise InvalidDecisionError("operator entries require an operator_id")
            operator_id = str(entry["operator_id"])
            payload = {key: value for key, value in entry.items() if key != "operator_id"}
            if operator_id in principals:
                raise InvalidDecisionError(f"duplicate operator id {operator_id!r}")
            principals[operator_id] = _parse_operator(operator_id, payload)
        return principals
    raise InvalidDecisionError("'operators' must be an object or a list")


def load_local_operators(path: Path) -> dict[str, OperatorPrincipal]:
    if not path.is_file():
        raise IdentityProviderUnavailableError(f"operators configuration file not found: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise IdentityProviderUnavailableError(f"operators configuration cannot be read: {path}") from exc
    try:
        return parse_local_operators(raw)
    except InvalidDecisionError as exc:
        raise IdentityProviderUnavailableError(str(exc)) from exc


class LocalIdentityProvider:
    """Fournisseur d'identité locale configurée (autorisation uniquement, pas d'authentification)."""

    def __init__(self, operators: Mapping[str, OperatorPrincipal]) -> None:
        self._operators = dict(operators)

    @classmethod
    def from_file(cls, path: Path) -> LocalIdentityProvider:
        return cls(load_local_operators(path))

    def resolve(self, operator_id: str) -> OperatorPrincipal | None:
        return self._operators.get(operator_id)

    def operator_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._operators))
