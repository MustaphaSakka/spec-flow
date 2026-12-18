from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from .errors import InvalidApprovalRequestError, InvalidDecisionError

_HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
MAX_COMMENT_LENGTH = 2000
RESERVED_SIMULATED_OPERATOR_ID = "simulated-approver"
APPROVAL_READ_PERMISSION = "approval.read"
APPROVAL_DECIDE_PERMISSION = "approval.decide"
ALLOWED_OPERATOR_ROLES = frozenset({"maintainer", "operator"})


class GateType(StrEnum):
    SPEC = "SPEC"
    PLAN = "PLAN"
    PR = "PR"


class TargetType(StrEnum):
    ARTIFACT = "ARTIFACT"
    WORKFLOW_GATE = "WORKFLOW_GATE"


class ApprovalStatus(StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class DecisionOutcome(StrEnum):
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


EXPECTED_ARTIFACT_TYPE_BY_GATE: dict[GateType, str] = {
    GateType.SPEC: "FUNCTIONAL_SPECIFICATION",
    GateType.PLAN: "IMPLEMENTATION_PLAN",
}


def target_type_for_gate(gate_type: GateType) -> TargetType:
    return TargetType.WORKFLOW_GATE if gate_type is GateType.PR else TargetType.ARTIFACT


def status_for_decision(outcome: DecisionOutcome) -> ApprovalStatus:
    return ApprovalStatus.APPROVED if outcome is DecisionOutcome.APPROVED else ApprovalStatus.REJECTED


def validate_comment(comment: str | None) -> str | None:
    if comment is None:
        return None
    trimmed = comment.strip()
    if not trimmed:
        return None
    if len(trimmed) > MAX_COMMENT_LENGTH:
        raise InvalidDecisionError(f"comment must be at most {MAX_COMMENT_LENGTH} characters")
    return trimmed


@dataclass(frozen=True, slots=True)
class OperatorPrincipal:
    """Identité locale d'opérateur (autorisation locale, pas d'authentification réelle)."""

    operator_id: str
    roles: frozenset[str]
    permissions: frozenset[str]

    def __post_init__(self) -> None:
        if not self.operator_id or not self.operator_id.strip():
            raise InvalidDecisionError("operator_id must not be blank")
        if self.operator_id == RESERVED_SIMULATED_OPERATOR_ID:
            raise InvalidDecisionError("simulated-approver cannot be used for real human approvals")
        if not self.roles:
            raise InvalidDecisionError("operator requires at least one role")
        if not self.permissions:
            raise InvalidDecisionError("operator requires at least one permission")

    @property
    def kind(self) -> str:
        return "HUMAN"

    def can_read(self) -> bool:
        return bool(self.roles.intersection(ALLOWED_OPERATOR_ROLES)) and APPROVAL_READ_PERMISSION in self.permissions

    def can_decide(self, gate_type: GateType) -> bool:
        if not self.roles.intersection(ALLOWED_OPERATOR_ROLES):
            return False
        gate_permission = f"{APPROVAL_DECIDE_PERMISSION}.{gate_type.value.lower()}"
        return APPROVAL_DECIDE_PERMISSION in self.permissions or gate_permission in self.permissions


@dataclass(frozen=True, slots=True)
class ArtifactTarget:
    scope_id: UUID
    artifact_id: UUID
    artifact_type: str
    version: int
    version_id: UUID
    content_hash: str
    schema_version: int

    def __post_init__(self) -> None:
        if self.version <= 0 or self.schema_version <= 0:
            raise InvalidApprovalRequestError("artifact version and schema_version must be positive")
        if not _HASH_RE.match(self.content_hash):
            raise InvalidApprovalRequestError("artifact content_hash must be a sha256 hash")
        if not self.artifact_type:
            raise InvalidApprovalRequestError("artifact_type is required")

    def identity(self) -> tuple[UUID, UUID, int, str, int]:
        return (self.artifact_id, self.version_id, self.version, self.content_hash, self.schema_version)


_FULL_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,198}[A-Za-z0-9._/-]$|^[A-Za-z0-9]$")
_COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")


def _validate_proposal_branch(value: str, field: str) -> str:
    if not isinstance(value, str) or not _BRANCH_RE.match(value) or ".." in value or "//" in value:
        raise InvalidApprovalRequestError(f"{field} must be a safe git branch name")
    if value.endswith("/") or value.endswith(".") or value.endswith(".lock"):
        raise InvalidApprovalRequestError(f"{field} must be a safe git branch name")
    return value


@dataclass(frozen=True, slots=True)
class PullRequestProposal:
    """Proposition de Pull Request liée de façon immuable à une approbation humaine PR."""

    repository_full_name: str
    installation_id: int
    source_branch: str
    base_branch: str
    commit_sha: str
    title: str
    body: str
    issue_number: int
    artifact_references: tuple[str, ...] = ()
    task_references: tuple[str, ...] = ()
    test_references: tuple[str, ...] = ()
    evidence_references: tuple[str, ...] = ()
    architecture_decisions: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.repository_full_name, str) or not _FULL_NAME_RE.match(self.repository_full_name):
            raise InvalidApprovalRequestError("proposal repository_full_name must be owner/repo")
        if (
            isinstance(self.installation_id, bool)
            or not isinstance(self.installation_id, int)
            or self.installation_id <= 0
        ):
            raise InvalidApprovalRequestError("proposal installation_id must be positive")
        _validate_proposal_branch(self.source_branch, "source_branch")
        _validate_proposal_branch(self.base_branch, "base_branch")
        if self.source_branch == self.base_branch:
            raise InvalidApprovalRequestError("proposal source_branch must differ from base_branch")
        if not isinstance(self.commit_sha, str) or not _COMMIT_SHA_RE.match(self.commit_sha):
            raise InvalidApprovalRequestError("proposal commit_sha must be a lowercase git commit SHA")
        if not self.source_branch.startswith("specflow/"):
            raise InvalidApprovalRequestError("proposal source_branch must be a controlled specflow/ branch")
        if not isinstance(self.title, str) or not 1 <= len(self.title.strip()) <= 256:
            raise InvalidApprovalRequestError("proposal title must be a non-empty string of at most 256 characters")
        if not isinstance(self.body, str) or not 1 <= len(self.body.strip()) <= 16384:
            raise InvalidApprovalRequestError("proposal body must be non-empty and at most 16384 characters")
        if isinstance(self.issue_number, bool) or not isinstance(self.issue_number, int) or self.issue_number <= 0:
            raise InvalidApprovalRequestError("proposal issue_number must be positive")
        for name, values in (
            ("artifact_references", self.artifact_references),
            ("task_references", self.task_references),
            ("test_references", self.test_references),
            ("evidence_references", self.evidence_references),
            ("architecture_decisions", self.architecture_decisions),
        ):
            if not isinstance(values, tuple) or len(values) > 200:
                raise InvalidApprovalRequestError(f"proposal {name} must be a bounded tuple")
            if any(not isinstance(item, str) or not item.strip() or len(item) > 300 for item in values):
                raise InvalidApprovalRequestError(f"proposal {name} entries must be non-empty bounded strings")
        if not self.artifact_references or not self.task_references:
            raise InvalidApprovalRequestError("proposal requires artifact and task references")
        if not self.test_references or not self.evidence_references:
            raise InvalidApprovalRequestError("proposal requires test and evidence references")

    def to_payload(self) -> dict[str, object]:
        return {
            "schema_version": "1",
            "repository_full_name": self.repository_full_name,
            "installation_id": self.installation_id,
            "source_branch": self.source_branch,
            "base_branch": self.base_branch,
            "commit_sha": self.commit_sha,
            "title": self.title,
            "body": self.body,
            "issue_number": self.issue_number,
            "artifact_references": list(self.artifact_references),
            "task_references": list(self.task_references),
            "test_references": list(self.test_references),
            "evidence_references": list(self.evidence_references),
            "architecture_decisions": list(self.architecture_decisions),
        }

    def content_hash(self) -> str:
        import json
        from hashlib import sha256

        encoded = json.dumps(
            self.to_payload(), ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
        ).encode("utf-8")
        return "sha256:" + sha256(encoded).hexdigest()

    @classmethod
    def from_payload(cls, payload: dict[str, object]) -> PullRequestProposal:
        if payload.get("schema_version") != "1":
            raise InvalidApprovalRequestError("unsupported proposal schema_version")

        def text(key: str) -> str:
            value = payload.get(key)
            if not isinstance(value, str):
                raise InvalidApprovalRequestError(f"proposal {key} must be a string")
            return value

        def integer(key: str) -> int:
            value = payload.get(key)
            if isinstance(value, bool) or not isinstance(value, int):
                raise InvalidApprovalRequestError(f"proposal {key} must be an integer")
            return value

        def refs(key: str) -> tuple[str, ...]:
            value = payload.get(key, [])
            if not isinstance(value, (list, tuple)):
                raise InvalidApprovalRequestError(f"proposal {key} must be a list")
            if any(not isinstance(item, str) for item in value):
                raise InvalidApprovalRequestError(f"proposal {key} entries must be strings")
            return tuple(value)

        return cls(
            repository_full_name=text("repository_full_name"),
            installation_id=integer("installation_id"),
            source_branch=text("source_branch"),
            base_branch=text("base_branch"),
            commit_sha=text("commit_sha"),
            title=text("title"),
            body=text("body"),
            issue_number=integer("issue_number"),
            artifact_references=refs("artifact_references"),
            task_references=refs("task_references"),
            test_references=refs("test_references"),
            evidence_references=refs("evidence_references"),
            architecture_decisions=refs("architecture_decisions"),
        )
