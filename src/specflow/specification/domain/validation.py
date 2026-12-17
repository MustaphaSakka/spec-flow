from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .configurations import ValidationRuleSet
from .errors import InvalidValueError
from .value_objects import (
    ArtifactRef,
    ElementKey,
    FindingSeverity,
    SchemaVersion,
    TraceElementKind,
    ValidationOutcome,
    ValidationReportId,
    ensure_aware,
)

_FORBIDDEN_HTML_RE = re.compile(
    r"<\s*/?\s*(script|style|iframe|object|embed|svg|html|body)\b|javascript:", re.IGNORECASE
)
_TAG_RE = re.compile(r"<\s*[A-Za-z][^>]*>")


@dataclass(frozen=True, slots=True)
class ValidationFinding:
    code: str
    severity: FindingSeverity
    path: str
    message: str
    blocking: bool

    def __post_init__(self) -> None:
        if not self.code or not self.path or not self.message:
            raise InvalidValueError("validation finding code, path and message are required")
        if not isinstance(self.severity, FindingSeverity):
            raise InvalidValueError("finding severity is invalid")
        if not isinstance(self.blocking, bool):
            raise InvalidValueError("finding blocking flag must be boolean")


@dataclass(frozen=True, slots=True)
class SemanticAdvisoryFinding:
    code: str
    message: str
    severity: str = "INFO"

    def __post_init__(self) -> None:
        if not self.code or not self.message:
            raise InvalidValueError("semantic advisory finding requires code and message")


@dataclass(frozen=True, slots=True)
class SemanticAdvisory:
    available: bool
    findings: tuple[SemanticAdvisoryFinding, ...]
    model: str | None = None
    prompt_version: str | None = None
    input_hashes: tuple[str, ...] = ()
    notes: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.available, bool):
            raise InvalidValueError("semantic advisory available must be boolean")
        if not isinstance(self.findings, tuple):
            raise InvalidValueError("semantic findings must be a tuple")


@dataclass(frozen=True, slots=True)
class ValidationReport:
    id: ValidationReportId
    target_ref: ArtifactRef
    schema_version: SchemaVersion
    rule_set_version: str
    profile_version: str
    outcome: ValidationOutcome
    deterministic_findings: tuple[ValidationFinding, ...]
    engine_version: str
    input_hashes: tuple[str, ...]
    created_at: datetime
    semantic_advisory: SemanticAdvisory | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, ValidationReportId):
            raise InvalidValueError("validation report id is invalid")
        if not isinstance(self.target_ref, ArtifactRef):
            raise InvalidValueError("target_ref must be an ArtifactRef")
        if not isinstance(self.outcome, ValidationOutcome):
            raise InvalidValueError("validation outcome is invalid")
        if not isinstance(self.deterministic_findings, tuple):
            raise InvalidValueError("deterministic_findings must be a tuple")
        ensure_aware(self.created_at, "created_at")
        if not self.engine_version or not self.input_hashes:
            raise InvalidValueError("engine_version and input_hashes are required")


@dataclass(frozen=True, slots=True)
class TraceElementSpec:
    kind: TraceElementKind
    key: ElementKey
    parent_key: ElementKey | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, TraceElementKind):
            raise InvalidValueError("trace element kind is invalid")
        if not isinstance(self.key, ElementKey):
            raise InvalidValueError("trace element key is invalid")
        if self.parent_key is not None and not isinstance(self.parent_key, ElementKey):
            raise InvalidValueError("parent key is invalid")


def find_forbidden_markup(content: Any, *, path: str = "$") -> list[tuple[str, str]]:
    """Retourne les chemins contenant du HTML brut, script ou URI exécutable."""
    findings: list[tuple[str, str]] = []
    if isinstance(content, str):
        if _FORBIDDEN_HTML_RE.search(content) is not None or _TAG_RE.search(content) is not None:
            findings.append((path, "raw HTML/script or executable URI is forbidden"))
    elif isinstance(content, dict):
        for key, value in content.items():
            findings.extend(find_forbidden_markup(value, path=f"{path}.{key}"))
    elif isinstance(content, list):
        for index, value in enumerate(content):
            findings.extend(find_forbidden_markup(value, path=f"{path}[{index}]"))
    return findings


def extract_trace_elements(
    artifact_type: str,
    content: dict[str, Any],
) -> tuple[list[TraceElementSpec], list[str]]:
    """Extraction déterministe des éléments traçables et détection des doublons internes.

    Retourne (éléments, erreurs de doublons).
    """
    elements: list[TraceElementSpec] = []
    errors: list[str] = []
    if artifact_type == "FUNCTIONAL_SPECIFICATION":
        seen_req: set[str] = set()
        seen_ac: set[str] = set()
        requirements = content.get("requirements")
        if isinstance(requirements, list):
            for requirement in requirements:
                if not isinstance(requirement, dict):
                    continue
                req_id = requirement.get("id")
                if isinstance(req_id, str):
                    if req_id in seen_req:
                        errors.append(f"duplicate requirement id: {req_id}")
                    else:
                        seen_req.add(req_id)
                        try:
                            elements.append(TraceElementSpec(TraceElementKind.REQUIREMENT, ElementKey(req_id)))
                        except InvalidValueError:
                            errors.append(f"invalid requirement id: {req_id}")
                criteria = requirement.get("acceptanceCriteria")
                if isinstance(criteria, list):
                    for criterion in criteria:
                        if not isinstance(criterion, dict):
                            continue
                        ac_id = criterion.get("id")
                        if isinstance(ac_id, str):
                            if ac_id in seen_ac:
                                errors.append(f"duplicate acceptance criterion id: {ac_id}")
                            else:
                                seen_ac.add(ac_id)
                                parent: ElementKey | None = None
                                if isinstance(req_id, str):
                                    try:
                                        parent = ElementKey(req_id)
                                    except InvalidValueError:
                                        parent = None
                                try:
                                    elements.append(
                                        TraceElementSpec(
                                            TraceElementKind.ACCEPTANCE_CRITERION, ElementKey(ac_id), parent
                                        )
                                    )
                                except InvalidValueError:
                                    errors.append(f"invalid acceptance criterion id: {ac_id}")
    elif artifact_type == "ARCHITECTURE_DOCUMENT":
        seen_dec: set[str] = set()
        decisions = content.get("decisions")
        if isinstance(decisions, list):
            for decision in decisions:
                if not isinstance(decision, dict):
                    continue
                decision_id = decision.get("id")
                if isinstance(decision_id, str):
                    if decision_id in seen_dec:
                        errors.append(f"duplicate architecture decision id: {decision_id}")
                    else:
                        seen_dec.add(decision_id)
                        try:
                            elements.append(
                                TraceElementSpec(TraceElementKind.ARCHITECTURE_DECISION, ElementKey(decision_id))
                            )
                        except InvalidValueError:
                            errors.append(f"invalid architecture decision id: {decision_id}")
    return elements, errors


def evaluate_business_rules(
    *,
    artifact_type: str,
    content: dict[str, Any],
    rule_set: ValidationRuleSet,
) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []

    def add(code: str, path: str, message: str) -> None:
        findings.append(
            ValidationFinding(code=code, severity=FindingSeverity.BLOCKING, path=path, message=message, blocking=True)
        )

    if rule_set.find_rule("no_raw_html") is not None:
        for path, message in find_forbidden_markup(content):
            add("NO_RAW_HTML", path, message)

    elements, duplicate_errors = extract_trace_elements(artifact_type, content)
    if rule_set.find_rule("unique_element_keys") is not None:
        for error in duplicate_errors:
            add("DUPLICATE_ELEMENT_KEY", "$", error)

    if artifact_type == "FUNCTIONAL_SPECIFICATION":
        min_rule = rule_set.find_rule("min_requirements")
        min_requirements = int(min_rule.param("min", 1)) if min_rule is not None else 1
        requirements = content.get("requirements")
        if not isinstance(requirements, list) or len(requirements) < min_requirements:
            add("MIN_REQUIREMENTS", "$.requirements", f"at least {min_requirements} requirement(s) required")
        if rule_set.find_rule("acceptance_criteria_per_requirement") is not None and isinstance(requirements, list):
            for index, requirement in enumerate(requirements):
                if not isinstance(requirement, dict):
                    add("REQUIREMENT_SHAPE", f"$.requirements[{index}]", "requirement must be an object")
                    continue
                criteria = requirement.get("acceptanceCriteria")
                if not isinstance(criteria, list) or not criteria:
                    add(
                        "ACCEPTANCE_CRITERIA_REQUIRED",
                        f"$.requirements[{index}].acceptanceCriteria",
                        "each requirement must have at least one acceptance criterion",
                    )

    if artifact_type == "TASK" and rule_set.find_rule("task_requirement_or_chore") is not None:
        requirement_refs = content.get("requirementRefs")
        is_chore = content.get("kind") == "chore"
        justification = content.get("choreJustification")
        has_justification = isinstance(justification, str) and bool(justification.strip())
        if not isinstance(requirement_refs, list) or not requirement_refs:
            if not (is_chore and has_justification):
                add(
                    "ORPHAN_TASK",
                    "$.requirementRefs",
                    "a task without requirement references must be a chore with a justification",
                )
    return findings
