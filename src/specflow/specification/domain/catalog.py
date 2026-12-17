"""Catalogue intégré des types d'artefacts, profils et jeux de règles (v1)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from . import roles
from .configurations import (
    ArtifactProfile,
    ArtifactTypeDefinition,
    RuleSpec,
    ValidationRuleSet,
)
from .value_objects import ApprovalMode, ArtifactType, SchemaVersion

BUILTIN_PUBLISHED_AT = datetime(2026, 12, 17, 0, 0, tzinfo=UTC)

_STRING = {"type": "string", "minLength": 1, "maxLength": 16384}
_STRING_LIST = {"type": "array", "items": _STRING}
_SHORT_STRING = {"type": "string", "minLength": 1, "maxLength": 255}


def _object(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "additionalProperties": False,
        "properties": properties,
        "required": required,
    }


def _prd_schema() -> dict[str, Any]:
    return _object(
        {
            "problem": _STRING,
            "goals": {**_STRING_LIST, "minItems": 1, "maxItems": 50},
            "nonGoals": {**_STRING_LIST, "maxItems": 50},
            "actors": {**_STRING_LIST, "maxItems": 50},
            "useCases": {**_STRING_LIST, "maxItems": 100},
            "constraints": {**_STRING_LIST, "maxItems": 100},
            "assumptions": {**_STRING_LIST, "maxItems": 100},
            "openQuestions": {**_STRING_LIST, "maxItems": 100},
            "scopeReference": _SHORT_STRING,
        },
        [
            "problem",
            "goals",
            "nonGoals",
            "actors",
            "useCases",
            "constraints",
            "assumptions",
            "openQuestions",
            "scopeReference",
        ],
    )


def _functional_schema() -> dict[str, Any]:
    acceptance = _object(
        {
            "id": {"type": "string", "pattern": "^AC-[A-Z0-9-]+$", "maxLength": 64},
            "given": _STRING,
            "when": _STRING,
            "then": _STRING,
        },
        ["id", "given", "when", "then"],
    )
    requirement = _object(
        {
            "id": {"type": "string", "pattern": "^REQ-[A-Z0-9-]+$", "maxLength": 64},
            "statement": _STRING,
            "acceptanceCriteria": {"type": "array", "items": acceptance, "minItems": 1, "maxItems": 50},
        },
        ["id", "statement", "acceptanceCriteria"],
    )
    return _object(
        {
            "requirements": {"type": "array", "items": requirement, "minItems": 1, "maxItems": 300},
            "edgeCases": {**_STRING_LIST, "maxItems": 100},
            "outOfScope": {**_STRING_LIST, "maxItems": 100},
            "questions": {**_STRING_LIST, "maxItems": 100},
            "sources": {**_STRING_LIST, "maxItems": 100},
        },
        ["requirements", "edgeCases", "outOfScope", "questions", "sources"],
    )


def _technical_schema() -> dict[str, Any]:
    interface = _object({"name": _SHORT_STRING, "description": _STRING}, ["name", "description"])
    return _object(
        {
            "designOverview": _STRING,
            "interfaces": {"type": "array", "items": interface, "maxItems": 100},
            "dataModel": _STRING,
            "constraints": {**_STRING_LIST, "maxItems": 100},
            "testStrategy": _STRING,
            "securityConsiderations": _STRING,
            "knownRisks": {**_STRING_LIST, "maxItems": 100},
            "references": {**_STRING_LIST, "maxItems": 100},
        },
        [
            "designOverview",
            "interfaces",
            "dataModel",
            "constraints",
            "testStrategy",
            "securityConsiderations",
            "knownRisks",
            "references",
        ],
    )


def _architecture_schema() -> dict[str, Any]:
    decision = _object(
        {
            "id": {"type": "string", "pattern": "^DECISION-[A-Z0-9-]+$", "maxLength": 64},
            "title": _SHORT_STRING,
            "context": _STRING,
            "decision": _STRING,
            "alternatives": {**_STRING_LIST, "minItems": 1, "maxItems": 50},
            "consequences": _STRING,
        },
        ["id", "title", "context", "decision", "alternatives", "consequences"],
    )
    return _object(
        {
            "context": _STRING,
            "decisions": {"type": "array", "items": decision, "minItems": 1, "maxItems": 100},
            "componentImpacts": {**_STRING_LIST, "maxItems": 100},
            "risks": {**_STRING_LIST, "maxItems": 100},
            "references": {**_STRING_LIST, "maxItems": 100},
        },
        ["context", "decisions", "componentImpacts", "risks", "references"],
    )


def _plan_schema() -> dict[str, Any]:
    coverage = _object(
        {"requirement": {"type": "string", "pattern": "^REQ-[A-Z0-9-]+$"}, "tasks": {**_STRING_LIST}},
        ["requirement", "tasks"],
    )
    return _object(
        {
            "summary": _STRING,
            "steps": {**_STRING_LIST, "minItems": 1, "maxItems": 200},
            "ordering": {**_STRING_LIST, "maxItems": 200},
            "verificationStrategy": _STRING,
            "risks": {**_STRING_LIST, "maxItems": 100},
            "rollback": _STRING,
            "requirementCoverage": {"type": "array", "items": coverage, "maxItems": 300},
            "references": {**_STRING_LIST, "maxItems": 100},
        },
        ["summary", "steps", "ordering", "verificationStrategy", "risks", "requirementCoverage", "references"],
    )


def _task_schema() -> dict[str, Any]:
    return _object(
        {
            "taskKey": {"type": "string", "pattern": "^TASK-[A-Z0-9-]+$", "maxLength": 64},
            "title": _SHORT_STRING,
            "description": _STRING,
            "kind": {"type": "string", "enum": ["feature", "fix", "test", "chore", "docs"]},
            "dependsOn": {**_STRING_LIST, "maxItems": 100},
            "verificationCriteria": {**_STRING_LIST, "minItems": 1, "maxItems": 50},
            "expectedTouches": {**_STRING_LIST, "maxItems": 100},
            "requirementRefs": {
                "type": "array",
                "items": {"type": "string", "pattern": "^REQ-[A-Z0-9-]+$"},
                "maxItems": 100,
            },
            "choreJustification": _STRING,
        },
        [
            "taskKey",
            "title",
            "description",
            "kind",
            "dependsOn",
            "verificationCriteria",
            "expectedTouches",
            "requirementRefs",
        ],
    )


def _validation_report_schema() -> dict[str, Any]:
    return _object(
        {
            "targetRef": {"type": "object"},
            "outcome": {"type": "string", "enum": ["PASSED", "FAILED", "NEEDS_REVIEW"]},
            "engineVersion": _SHORT_STRING,
            "summary": _STRING,
        },
        ["targetRef", "outcome", "engineVersion", "summary"],
    )


_SCHEMA_BUILDERS = {
    ArtifactType.PRD: _prd_schema,
    ArtifactType.FUNCTIONAL_SPECIFICATION: _functional_schema,
    ArtifactType.TECHNICAL_SPECIFICATION: _technical_schema,
    ArtifactType.ARCHITECTURE_DOCUMENT: _architecture_schema,
    ArtifactType.IMPLEMENTATION_PLAN: _plan_schema,
    ArtifactType.TASK: _task_schema,
    ArtifactType.VALIDATION_REPORT: _validation_report_schema,
}

_PRODUCERS = {
    ArtifactType.PRD: frozenset({roles.PRODUCT_AGENT, roles.HUMAN, roles.MAINTAINER, roles.OPERATOR}),
    ArtifactType.FUNCTIONAL_SPECIFICATION: frozenset(
        {roles.SPECIFICATION_AGENT, roles.HUMAN, roles.MAINTAINER, roles.OPERATOR}
    ),
    ArtifactType.TECHNICAL_SPECIFICATION: frozenset(
        {roles.SPECIFICATION_AGENT, roles.ARCHITECTURE_AGENT, roles.HUMAN, roles.MAINTAINER, roles.OPERATOR}
    ),
    ArtifactType.ARCHITECTURE_DOCUMENT: frozenset(
        {roles.ARCHITECTURE_AGENT, roles.HUMAN, roles.MAINTAINER, roles.OPERATOR}
    ),
    ArtifactType.IMPLEMENTATION_PLAN: frozenset({roles.PLANNING_AGENT, roles.HUMAN, roles.MAINTAINER, roles.OPERATOR}),
    ArtifactType.TASK: frozenset({roles.PLANNING_AGENT, roles.HUMAN, roles.MAINTAINER, roles.OPERATOR}),
    ArtifactType.VALIDATION_REPORT: frozenset({roles.SYSTEM}),
}

_APPROVAL_MODES = {
    ArtifactType.PRD: ApprovalMode.HUMAN,
    ArtifactType.FUNCTIONAL_SPECIFICATION: ApprovalMode.HUMAN,
    ArtifactType.TECHNICAL_SPECIFICATION: ApprovalMode.HUMAN,
    ArtifactType.ARCHITECTURE_DOCUMENT: ApprovalMode.HUMAN,
    ArtifactType.IMPLEMENTATION_PLAN: ApprovalMode.HUMAN,
    ArtifactType.TASK: ApprovalMode.POLICY_AUTO,
    ArtifactType.VALIDATION_REPORT: ApprovalMode.NOT_APPLICABLE,
}


def builtin_type_definitions() -> tuple[ArtifactTypeDefinition, ...]:
    return tuple(
        ArtifactTypeDefinition(
            artifact_type=artifact_type,
            schema_version=SchemaVersion(1),
            schema_json=json.dumps(_SCHEMA_BUILDERS[artifact_type](), ensure_ascii=False, sort_keys=True),
            allowed_producer_roles=_PRODUCERS[artifact_type],
            default_approval_mode=_APPROVAL_MODES[artifact_type],
            required_upstream_types=(),
            published_at=BUILTIN_PUBLISHED_AT,
        )
        for artifact_type in ArtifactType
    )


def builtin_rule_sets() -> tuple[ValidationRuleSet, ...]:
    return (
        ValidationRuleSet(
            rule_set_key="default",
            version=1,
            rules=(
                RuleSpec("no_raw_html"),
                RuleSpec("unique_element_keys"),
                RuleSpec("acceptance_criteria_per_requirement"),
                RuleSpec("task_requirement_or_chore"),
                RuleSpec("min_requirements", (("min", 1),)),
            ),
            published_at=BUILTIN_PUBLISHED_AT,
        ),
    )


def builtin_profiles() -> tuple[ArtifactProfile, ...]:
    standard = ArtifactProfile(
        profile_key="standard",
        version=1,
        required_types=frozenset(
            {ArtifactType.FUNCTIONAL_SPECIFICATION, ArtifactType.IMPLEMENTATION_PLAN, ArtifactType.TASK}
        ),
        optional_types=frozenset(
            {ArtifactType.PRD, ArtifactType.TECHNICAL_SPECIFICATION, ArtifactType.ARCHITECTURE_DOCUMENT}
        ),
        required_upstream=(
            (ArtifactType.TECHNICAL_SPECIFICATION, (ArtifactType.FUNCTIONAL_SPECIFICATION,)),
            (ArtifactType.ARCHITECTURE_DOCUMENT, (ArtifactType.FUNCTIONAL_SPECIFICATION,)),
            (ArtifactType.IMPLEMENTATION_PLAN, (ArtifactType.FUNCTIONAL_SPECIFICATION,)),
            (ArtifactType.TASK, (ArtifactType.IMPLEMENTATION_PLAN,)),
        ),
        approval_overrides=(),
        semantic_review_required=False,
        require_evidence=True,
        rule_set_key="default",
        rule_set_version=1,
        published_at=BUILTIN_PUBLISHED_AT,
    )
    minimal = ArtifactProfile(
        profile_key="minimal",
        version=1,
        required_types=frozenset({ArtifactType.FUNCTIONAL_SPECIFICATION}),
        optional_types=frozenset(
            {
                ArtifactType.PRD,
                ArtifactType.TECHNICAL_SPECIFICATION,
                ArtifactType.ARCHITECTURE_DOCUMENT,
                ArtifactType.IMPLEMENTATION_PLAN,
                ArtifactType.TASK,
                ArtifactType.VALIDATION_REPORT,
            }
        ),
        required_upstream=(),
        approval_overrides=(),
        semantic_review_required=False,
        require_evidence=False,
        rule_set_key="default",
        rule_set_version=1,
        published_at=BUILTIN_PUBLISHED_AT,
    )
    mvp = ArtifactProfile(
        profile_key="mvp",
        version=1,
        required_types=frozenset(),
        optional_types=frozenset(ArtifactType),
        required_upstream=(),
        approval_overrides=(),
        semantic_review_required=False,
        require_evidence=False,
        rule_set_key="default",
        rule_set_version=1,
        published_at=BUILTIN_PUBLISHED_AT,
    )
    return (standard, minimal, mvp)
