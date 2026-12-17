from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from .errors import InvalidTraceLinkError, InvalidValueError
from .value_objects import (
    ArtifactRef,
    ElementKey,
    ExternalRef,
    ExternalReferenceId,
    ExternalReferenceKind,
    ScopeId,
    TraceElementKind,
    TraceLinkId,
    TraceNodeRef,
    TraceNodeType,
    TraceRelation,
    ensure_aware,
    safe_identifier,
)


@dataclass(frozen=True, slots=True)
class ExternalReference:
    id: ExternalReferenceId
    scope_id: ScopeId
    ref: ExternalRef
    source_context: str
    created_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.id, ExternalReferenceId):
            raise InvalidValueError("external reference id is invalid")
        if not isinstance(self.scope_id, ScopeId):
            raise InvalidValueError("scope_id must be a ScopeId")
        if not isinstance(self.ref, ExternalRef):
            raise InvalidValueError("ref must be an ExternalRef")
        safe_identifier(self.source_context, "source_context")
        ensure_aware(self.created_at, "created_at")


@dataclass(slots=True)
class TraceLink:
    id: TraceLinkId
    scope_id: ScopeId
    from_node: TraceNodeRef
    to_node: TraceNodeRef
    relation: TraceRelation
    created_by: str
    idempotency_key: str
    created_at: datetime
    status: str = "ACTIVE"
    retracted_at: datetime | None = None
    retraction_reason: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, TraceLinkId):
            raise InvalidValueError("trace link id is invalid")
        if not isinstance(self.scope_id, ScopeId):
            raise InvalidValueError("scope_id must be a ScopeId")
        if not isinstance(self.from_node, TraceNodeRef) or not isinstance(self.to_node, TraceNodeRef):
            raise InvalidValueError("trace link nodes must be TraceNodeRef")
        if not isinstance(self.relation, TraceRelation):
            raise InvalidValueError("trace relation is invalid")
        safe_identifier(self.created_by, "created_by")
        safe_identifier(self.idempotency_key, "idempotency_key")
        ensure_aware(self.created_at, "created_at")
        if self.status not in ("ACTIVE", "RETRACTED"):
            raise InvalidValueError("trace link status must be ACTIVE or RETRACTED")
        if self.from_node.canonical_key() == self.to_node.canonical_key():
            raise InvalidTraceLinkError("a trace link cannot point to itself")
        if self.retracted_at is not None:
            ensure_aware(self.retracted_at, "retracted_at")
        if self.status == "RETRACTED" and (
            self.retracted_at is None or self.retraction_reason is None or not self.retraction_reason.strip()
        ):
            raise InvalidValueError("retracted links require retracted_at and retraction_reason")

    def retract(self, *, actor_id: str, reason: str, at: datetime) -> None:
        if self.status == "RETRACTED":
            raise InvalidTraceLinkError("trace link is already retracted")
        safe_identifier(actor_id, "actor_id")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
            raise InvalidValueError("retraction reason must be a non-empty string of at most 500 characters")
        ensure_aware(at, "at")
        self.status = "RETRACTED"
        self.retracted_at = at
        self.retraction_reason = reason


@dataclass(frozen=True, slots=True)
class RequirementInput:
    artifact_ref: ArtifactRef
    requirement_key: str


@dataclass(frozen=True, slots=True)
class TaskInput:
    artifact_ref: ArtifactRef
    task_key: str
    is_chore: bool = False
    chore_justified: bool = False


@dataclass(frozen=True, slots=True)
class RequirementCoverage:
    artifact_ref: ArtifactRef
    requirement_key: str
    covered: bool
    has_task: bool
    has_evidence: bool
    gaps: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class OrphanTask:
    artifact_ref: ArtifactRef
    task_key: str
    chore_allowed: bool


@dataclass(frozen=True, slots=True)
class CoverageReport:
    requirements: tuple[RequirementCoverage, ...]
    orphan_tasks: tuple[OrphanTask, ...]

    @property
    def uncovered_requirements(self) -> tuple[RequirementCoverage, ...]:
        return tuple(item for item in self.requirements if not item.covered)

    @property
    def covered_count(self) -> int:
        return sum(1 for item in self.requirements if item.covered)


def artifact_node(artifact_ref: ArtifactRef) -> TraceNodeRef:
    return TraceNodeRef(node_type=TraceNodeType.ARTIFACT, artifact_ref=artifact_ref)


def requirement_node(artifact_ref: ArtifactRef, key: str) -> TraceNodeRef:
    return TraceNodeRef(
        node_type=TraceNodeType.ELEMENT,
        artifact_ref=artifact_ref,
        element_kind=TraceElementKind.REQUIREMENT,
        element_key=ElementKey(key),
    )


def would_create_cycle(links: Sequence[TraceLink], new_link: TraceLink) -> bool:
    """Détecte si l'ajout du lien crée un cycle dans le graphe des liens actifs."""
    adjacency: dict[str, set[str]] = {}
    for link in links:
        if link.status != "ACTIVE" or link.scope_id != new_link.scope_id:
            continue
        adjacency.setdefault(link.from_node.canonical_key(), set()).add(link.to_node.canonical_key())
    start = new_link.to_node.canonical_key()
    target = new_link.from_node.canonical_key()
    if start == target:
        return True
    visited: set[str] = {start}
    queue: deque[str] = deque([start])
    while queue:
        current = queue.popleft()
        for neighbour in adjacency.get(current, set()):
            if neighbour == target:
                return True
            if neighbour not in visited:
                visited.add(neighbour)
                queue.append(neighbour)
    return False


def compute_coverage(
    *,
    requirements: Sequence[RequirementInput],
    tasks: Sequence[TaskInput],
    links: Sequence[TraceLink],
    external_references: Sequence[ExternalReference],
    require_evidence: bool,
) -> CoverageReport:
    """Calcule la couverture déterministe exigence → tâche → (preuve) et les tâches orphelines."""
    adjacency: dict[str, set[str]] = {}
    incoming_requirement_links: set[str] = set()
    for link in links:
        if link.status != "ACTIVE":
            continue
        source = link.from_node.canonical_key()
        target = link.to_node.canonical_key()
        adjacency.setdefault(source, set()).add(target)
        if (
            link.from_node.node_type is TraceNodeType.ELEMENT
            and link.from_node.element_kind is TraceElementKind.REQUIREMENT
        ):
            incoming_requirement_links.add(target)

    external_kind_by_key: Mapping[str, ExternalReferenceKind] = {
        TraceNodeRef(
            node_type=TraceNodeType.EXTERNAL_REFERENCE, external_reference_id=ref.id
        ).canonical_key(): ref.ref.kind
        for ref in external_references
    }
    task_keys = {artifact_node(task.artifact_ref).canonical_key() for task in tasks}

    requirement_results: list[RequirementCoverage] = []
    for requirement in requirements:
        start = requirement_node(requirement.artifact_ref, requirement.requirement_key).canonical_key()
        reachable: set[str] = set()
        queue: deque[str] = deque([start])
        while queue:
            current = queue.popleft()
            for neighbour in adjacency.get(current, set()):
                if neighbour not in reachable:
                    reachable.add(neighbour)
                    queue.append(neighbour)
        has_task = bool(reachable & task_keys)
        has_evidence = any(
            external_kind_by_key.get(node_key) in (ExternalReferenceKind.TEST, ExternalReferenceKind.EVIDENCE)
            for node_key in reachable
        )
        gaps: list[str] = []
        if not has_task:
            gaps.append("task")
        if require_evidence and not has_evidence:
            gaps.append("test/evidence")
        covered = has_task and (has_evidence or not require_evidence)
        requirement_results.append(
            RequirementCoverage(
                artifact_ref=requirement.artifact_ref,
                requirement_key=requirement.requirement_key,
                covered=covered,
                has_task=has_task,
                has_evidence=has_evidence,
                gaps=tuple(gaps),
            )
        )

    orphan_tasks: list[OrphanTask] = []
    for task in tasks:
        task_node_key = artifact_node(task.artifact_ref).canonical_key()
        linked = task_node_key in incoming_requirement_links
        chore_allowed = task.is_chore and task.chore_justified
        if not linked and not chore_allowed:
            orphan_tasks.append(
                OrphanTask(
                    artifact_ref=task.artifact_ref,
                    task_key=task.task_key,
                    chore_allowed=False,
                )
            )
    return CoverageReport(requirements=tuple(requirement_results), orphan_tasks=tuple(orphan_tasks))
