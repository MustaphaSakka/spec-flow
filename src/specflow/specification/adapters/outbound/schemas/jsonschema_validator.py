from __future__ import annotations

from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from ....domain.errors import InvalidValueError


class JsonSchema202012Validator:
    """Adaptateur de validation JSON Schema 2020-12."""

    def validate(self, schema: dict[str, Any], content: dict[str, Any]) -> list[str]:
        try:
            validator = Draft202012Validator(schema)
            errors = sorted(validator.iter_errors(content), key=lambda error: list(error.absolute_path))
        except SchemaError as exc:
            raise InvalidValueError("invalid JSON schema definition") from exc
        results: list[str] = []
        for error in errors:
            path = "$" + "".join(f"[{part}]" if isinstance(part, int) else f".{part}" for part in error.absolute_path)
            results.append(f"{path}: {error.message}")
        return results
