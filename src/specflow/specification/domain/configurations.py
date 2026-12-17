from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .errors import InvalidValueError
from .value_objects import (
    ApprovalMode,
    ArtifactType,
    SchemaVersion,
    ensure_aware,
    safe_identifier,
)


@dataclass(frozen=True, slots=True)
class RuleSpec:
    code: str
    params: tuple[tuple[str, int | bool | str], ...] = ()

    def __post_init__(self) -> None:
        safe_identifier(self.code, "rule code")

    def param(self, name: str, default: int | bool | str) -> int | bool | str:
        for key, value in self.params:
            if key == name:
                return value
        return default


@dataclass(frozen=True, slots=True)
class ValidationRuleSet:
    rule_set_key: str
    version: int
    rules: tuple[RuleSpec, ...]
    published_at: datetime

    def __post_init__(self) -> None:
        safe_identifier(self.rule_set_key, "rule_set_key")
        if isinstance(self.version, bool) or not isinstance(self.version, int) or self.version <= 0:
            raise InvalidValueError("rule set version must be positive")
        if not isinstance(self.rules, tuple):
            raise InvalidValueError("rules must be a tuple")
        ensure_aware(self.published_at, "published_at")

    def find_rule(self, code: str) -> RuleSpec | None:
        for rule in self.rules:
            if rule.code == code:
                return rule
        return None


@dataclass(frozen=True, slots=True)
class ArtifactTypeDefinition:
    artifact_type: ArtifactType
    schema_version: SchemaVersion
    schema_json: str
    allowed_producer_roles: frozenset[str]
    default_approval_mode: ApprovalMode
    required_upstream_types: tuple[ArtifactType, ...]
    published_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.artifact_type, ArtifactType):
            raise InvalidValueError("artifact_type is invalid")
        if not isinstance(self.schema_version, SchemaVersion):
            raise InvalidValueError("schema_version is invalid")
        try:
            parsed = json.loads(self.schema_json)
        except (TypeError, ValueError) as exc:
            raise InvalidValueError("schema_json must be valid JSON") from exc
        if not isinstance(parsed, dict):
            raise InvalidValueError("schema_json must encode a JSON object")
        for role in self.allowed_producer_roles:
            safe_identifier(role, "allowed producer role")
        if not isinstance(self.default_approval_mode, ApprovalMode):
            raise InvalidValueError("default_approval_mode is invalid")
        if not isinstance(self.required_upstream_types, tuple):
            raise InvalidValueError("required_upstream_types must be a tuple")
        ensure_aware(self.published_at, "published_at")

    @property
    def schema(self) -> dict[str, Any]:
        parsed = json.loads(self.schema_json)
        if not isinstance(parsed, dict):  # pragma: no cover - validated in __post_init__
            raise InvalidValueError("schema_json must encode a JSON object")
        return parsed


@dataclass(frozen=True, slots=True)
class ArtifactProfile:
    profile_key: str
    version: int
    required_types: frozenset[ArtifactType]
    optional_types: frozenset[ArtifactType]
    required_upstream: tuple[tuple[ArtifactType, tuple[ArtifactType, ...]], ...]
    approval_overrides: tuple[tuple[ArtifactType, ApprovalMode], ...]
    semantic_review_required: bool
    require_evidence: bool
    rule_set_key: str
    rule_set_version: int
    published_at: datetime

    def __post_init__(self) -> None:
        safe_identifier(self.profile_key, "profile_key")
        if isinstance(self.version, bool) or not isinstance(self.version, int) or self.version <= 0:
            raise InvalidValueError("profile version must be positive")
        if not isinstance(self.required_types, frozenset) or not isinstance(self.optional_types, frozenset):
            raise InvalidValueError("profile types must be frozensets")
        if self.required_types & self.optional_types:
            raise InvalidValueError("required_types and optional_types must be disjoint")
        for artifact_type in self.required_types | self.optional_types:
            if not isinstance(artifact_type, ArtifactType):
                raise InvalidValueError("profile contains invalid artifact type")
        if not isinstance(self.semantic_review_required, bool) or not isinstance(self.require_evidence, bool):
            raise InvalidValueError("profile flags must be booleans")
        safe_identifier(self.rule_set_key, "rule_set_key")
        if (
            isinstance(self.rule_set_version, bool)
            or not isinstance(self.rule_set_version, int)
            or self.rule_set_version <= 0
        ):
            raise InvalidValueError("rule_set_version must be positive")
        ensure_aware(self.published_at, "published_at")

    def approval_mode_for(self, artifact_type: ArtifactType, default: ApprovalMode) -> ApprovalMode:
        for candidate, mode in self.approval_overrides:
            if candidate == artifact_type:
                return mode
        return default

    def required_upstream_for(self, artifact_type: ArtifactType) -> tuple[ArtifactType, ...]:
        for candidate, upstream in self.required_upstream:
            if candidate == artifact_type:
                return upstream
        return ()

    def upstream_map(self) -> Mapping[ArtifactType, tuple[ArtifactType, ...]]:
        return dict(self.required_upstream)
