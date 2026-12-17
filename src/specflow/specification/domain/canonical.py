"""SPEC-CANON-JSON v1 : canonicalisation JSON déterministe et hash SHA-256.

Règles (ADR-0015) :
- UTF-8 sans BOM, chaînes normalisées NFC ;
- clés d'objet triées par point de code ;
- clés dupliquées, flottants, NaN/Infinity et clés non-chaînes rejetés ;
- entiers uniquement (plage signée 64 bits) ;
- séparateurs et échappements minimaux ;
- profondeur et taille bornées.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Mapping
from hashlib import sha256
from typing import Any

from .errors import CanonicalizationError

CANON_SPEC_VERSION = "SPEC-CANON-JSON v1"
DEFAULT_MAX_DEPTH = 32
DEFAULT_MAX_BYTES = 1_048_576
MIN_INT = -(2**63)
MAX_INT = 2**63 - 1
_HASH_DOMAIN_PREFIX = "specflow:sdd:v1"


def _normalize_text(value: str) -> str:
    try:
        return unicodedata.normalize("NFC", value)
    except (TypeError, ValueError) as exc:  # pragma: no cover - defensive
        raise CanonicalizationError("string cannot be normalized") from exc


def _normalize_value(value: Any, *, depth: int, max_depth: int) -> Any:
    if depth > max_depth:
        raise CanonicalizationError("maximum nesting depth exceeded")
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        if value < MIN_INT or value > MAX_INT:
            raise CanonicalizationError("integer out of supported range")
        return value
    if isinstance(value, float):
        raise CanonicalizationError("floating point numbers are forbidden")
    if isinstance(value, str):
        normalized = _normalize_text(value)
        try:
            normalized.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise CanonicalizationError("string is not valid UTF-8") from exc
        return normalized
    if isinstance(value, list | tuple):
        return [_normalize_value(item, depth=depth + 1, max_depth=max_depth) for item in value]
    if isinstance(value, Mapping):
        normalized_map: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise CanonicalizationError("object keys must be strings")
            normalized_key = _normalize_text(key)
            if normalized_key in normalized_map:
                raise CanonicalizationError("duplicate object key after Unicode normalization")
            normalized_map[normalized_key] = _normalize_value(item, depth=depth + 1, max_depth=max_depth)
        return normalized_map
    raise CanonicalizationError(f"unsupported JSON value type: {type(value).__name__}")


def canonicalize_content(
    content: object,
    *,
    max_depth: int = DEFAULT_MAX_DEPTH,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> bytes:
    """Canonicalise un document JSON-compatible en octets UTF-8 déterministes."""
    if not isinstance(content, Mapping):
        raise CanonicalizationError("top-level content must be a JSON object")
    normalized = _normalize_value(content, depth=1, max_depth=max_depth)
    if not isinstance(normalized, dict):
        raise CanonicalizationError("top-level content must be a JSON object")
    ordered = _sort_objects(normalized)
    try:
        text = json.dumps(ordered, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:  # pragma: no cover - defensive
        raise CanonicalizationError("content cannot be serialized canonically") from exc
    encoded = text.encode("utf-8")
    if len(encoded) > max_bytes:
        raise CanonicalizationError("canonical content exceeds maximum byte size")
    return encoded


def _sort_objects(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _sort_objects(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [_sort_objects(item) for item in value]
    return value


def _reject_duplicate_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        normalized_key = unicodedata.normalize("NFC", key)
        if normalized_key in result:
            raise CanonicalizationError("duplicate object key")
        result[normalized_key] = value
    return result


def parse_canonical_json(raw: bytes) -> dict[str, Any]:
    """Lit des octets canoniques en rejetant BOM, doublons, flottants et constantes interdites."""
    if not isinstance(raw, bytes | bytearray):
        raise CanonicalizationError("canonical content must be bytes")
    raw_bytes = bytes(raw)
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        raise CanonicalizationError("UTF-8 BOM is forbidden")
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CanonicalizationError("canonical content is not valid UTF-8") from exc

    def _reject_float(value: str) -> Any:
        raise CanonicalizationError("floating point numbers are forbidden")

    def _reject_constant(value: str) -> Any:
        raise CanonicalizationError("NaN/Infinity are forbidden")

    try:
        parsed = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_pairs,
            parse_float=_reject_float,
            parse_constant=_reject_constant,
        )
    except CanonicalizationError:
        raise
    except json.JSONDecodeError as exc:
        raise CanonicalizationError("invalid JSON content") from exc
    if not isinstance(parsed, dict):
        raise CanonicalizationError("top-level content must be a JSON object")
    # Vérifie que les octets sont bien sous forme canonique (idempotence, pas d'espaces superflus).
    if canonicalize_content(parsed) != raw_bytes:
        raise CanonicalizationError("content is not in canonical form")
    return parsed


def compute_content_hash(
    artifact_type: str,
    schema_version: int,
    canonical_bytes: bytes,
) -> str:
    """Hash avec séparation de domaine type/schemaVersion : `sha256:<64 hex>`."""
    if not artifact_type or schema_version <= 0:
        raise CanonicalizationError("artifact_type and positive schema_version are required")
    prefix = f"{_HASH_DOMAIN_PREFIX}:{artifact_type}:{schema_version}\n".encode()
    return f"sha256:{sha256(prefix + canonical_bytes).hexdigest()}"


def verify_content_hash(
    artifact_type: str,
    schema_version: int,
    canonical_bytes: bytes,
    expected_hash: str,
) -> bool:
    return compute_content_hash(artifact_type, schema_version, canonical_bytes) == expected_hash
