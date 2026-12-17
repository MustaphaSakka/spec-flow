from __future__ import annotations

import json
from typing import Any

import pytest

from specflow.specification.domain.canonical import (
    CANON_SPEC_VERSION,
    canonicalize_content,
    compute_content_hash,
    parse_canonical_json,
    verify_content_hash,
)
from specflow.specification.domain.errors import CanonicalizationError


def test_key_order_and_minimal_separators_are_deterministic() -> None:
    first = canonicalize_content({"b": 1, "a": {"z": True, "y": [3, 2, 1]}})
    second = canonicalize_content({"a": {"y": [3, 2, 1], "z": True}, "b": 1})
    assert first == second == b'{"a":{"y":[3,2,1],"z":true},"b":1}'
    assert b" " not in first
    assert CANON_SPEC_VERSION == "SPEC-CANON-JSON v1"


def test_unicode_nfc_normalization_is_applied_to_keys_and_values() -> None:
    decomposed = canonicalize_content({"text": "e\u0301", "cafe\u0301": "ok"})
    composed = canonicalize_content({"text": "\u00e9", "caf\u00e9": "ok"})
    assert decomposed == composed
    assert b"\\u" not in decomposed


def test_duplicate_keys_after_nfc_are_rejected() -> None:
    with pytest.raises(CanonicalizationError):
        canonicalize_content({"e\u0301": 1, "\u00e9": 2})


def test_special_characters_are_escaped_minimally_and_round_trip() -> None:
    content = {"text": 'quote " backslash \\ newline \n tab \t control \x01'}
    canonical = canonicalize_content(content)
    parsed = parse_canonical_json(canonical)
    assert parsed == content


def test_nested_structures_and_integer_boundaries() -> None:
    content: dict[str, Any] = {
        "nested": {"list": [{"b": 2, "a": 1}, None, True, False, -5, 0, 2**63 - 1, -(2**63)]},
        "s": "value",
    }
    assert canonicalize_content(content) == canonicalize_content(content)
    assert parse_canonical_json(canonicalize_content(content)) == content


@pytest.mark.parametrize(
    "bad",
    [
        {"x": 1.0},
        {"x": 0.5},
        {"x": float("nan")},
        {"x": float("inf")},
        {"x": float("-inf")},
        {"x": object()},
        {1: "non-string-key"},
        {"x": "ok", "y": b"bytes"},
        {"x": ["mixed", {"a": 1.2}]},
    ],
)
def test_invalid_json_values_are_rejected(bad: dict[Any, Any]) -> None:
    with pytest.raises(CanonicalizationError):
        canonicalize_content(bad)


def test_integers_outside_supported_range_are_rejected() -> None:
    with pytest.raises(CanonicalizationError):
        canonicalize_content({"x": 2**63})
    with pytest.raises(CanonicalizationError):
        canonicalize_content({"x": -(2**63) - 1})


def test_depth_and_size_limits_are_enforced() -> None:
    deep: dict[str, Any] = {}
    cursor = deep
    for _ in range(10):
        child: dict[str, Any] = {}
        cursor["nested"] = child
        cursor = child
    with pytest.raises(CanonicalizationError):
        canonicalize_content(deep, max_depth=3)
    with pytest.raises(CanonicalizationError):
        canonicalize_content({"x": "a" * 100}, max_bytes=20)


def test_top_level_must_be_an_object() -> None:
    for value in ([], "text", 1, None):
        with pytest.raises(CanonicalizationError):
            canonicalize_content(value)


@pytest.mark.parametrize(
    "raw",
    [
        b"\xef\xbb\xbf{}",
        b"{ }",
        b'{\n"a":1}',
        b'{"a":1,"a":2}',
        b'{"a":1.0}',
        b'{"a":NaN}',
        b"[1,2]",
        b"\xff",
        b"not-json",
    ],
)
def test_parse_canonical_json_rejects_non_canonical_or_invalid_inputs(raw: bytes) -> None:
    with pytest.raises(CanonicalizationError):
        parse_canonical_json(raw)


def test_parse_canonical_json_accepts_canonical_bytes() -> None:
    canonical = canonicalize_content({"b": "v", "a": 1})
    assert parse_canonical_json(canonical) == {"a": 1, "b": "v"}


def test_hash_is_deterministic_and_domain_separated() -> None:
    canonical = canonicalize_content({"a": 1})
    first = compute_content_hash("PRD", 1, canonical)
    second = compute_content_hash("PRD", 1, canonical)
    assert first == second
    assert first.startswith("sha256:") and len(first) == 71
    assert compute_content_hash("FUNCTIONAL_SPECIFICATION", 1, canonical) != first
    assert compute_content_hash("PRD", 2, canonical) != first
    assert verify_content_hash("PRD", 1, canonical, first) is True
    assert verify_content_hash("PRD", 1, canonical + b" ", first) is False


def test_property_generated_documents_have_stable_canonical_round_trip() -> None:
    samples: list[dict[str, Any]] = [{"list": [i, {"nested": i * 2}]} for i in range(20)]
    for sample in samples:
        canonical = canonicalize_content(sample)
        parsed = json.loads(canonical)
        assert canonicalize_content(parsed) == canonical
        assert parse_canonical_json(canonical) == parsed
