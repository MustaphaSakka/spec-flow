from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from sqlalchemy import Engine
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ...event_delivery.adapters.observability import InMemoryMetricsCollector, JsonDeliveryLogger
from ...event_delivery.adapters.persistence.tables import inbox_messages
from ...shared.clock import Clock
from ...specification.adapters.outbound.approvals.fake_gateway import InMemoryApprovalGateway
from ...specification.application.contracts.commands import (
    ApplyApprovalDecisionCommand,
    RequestArtifactApprovalCommand,
)
from ...specification.application.contracts.commands import CallerModel as SddCallerModel
from ...specification.application.dto import ApprovalDecisionData
from ...specification.application.engine import SpecificationEngine
from ...specification.domain.value_objects import (
    ActorKind,
    ApprovalDecisionOutcome,
    ArtifactType,
)
from ..application.ports import WorkflowUnitOfWorkFactory
from ..domain.model import WorkflowRun
from ..domain.value_objects import WorkflowState

WORKFLOW_CONSUMER_NAME = "workflow"


@dataclass(frozen=True, slots=True)
class SimulatedApprovalConfig:
    """Scénario d'approbations simulées MVP-1 (aucune approbation humaine réelle)."""

    spec_rejections: int = 0
    plan_rejections: int = 0
    pr_rejections: int = 0
    simulated_approver_id: str = "simulated-approver"
    inbox_max_attempts: int = 5

    def __post_init__(self) -> None:
        if self.spec_rejections < 0 or self.plan_rejections < 0 or self.pr_rejections < 0:
            raise ValueError("simulated rejection counts must be non-negative")
        if self.inbox_max_attempts <= 0:
            raise ValueError("inbox_max_attempts must be positive")


@dataclass
class SimulatedApprovalStats:
    decisions: int = 0
    approved: int = 0
    rejected: int = 0
    synthetic_events: int = 0


@dataclass
class SimulatedApprovalProcessor:
    """Simule les portes humaines MVP-1 à partir des états suspendus persistés.

    Ce composant n'est pas un agent et n'expose aucune commande de décision.
    - Portes SPEC/PLAN : décision simulée appliquée via le flux d'approbation M2 existant
      (gateway en mémoire + commande SYSTEM de consommation de décision) ; l'événement
      `ArtifactApproved` résulte du moteur M2.
    - Porte PR : événement synthétique `human_approval`/`ApprovalGranted|Rejected`
      (cible `WORKFLOW_GATE`) injecté dans l'inbox, comme dans les tests M3.1.
    """

    engine: Engine
    specification_engine: SpecificationEngine
    approval_gateway: InMemoryApprovalGateway
    uow_factory: WorkflowUnitOfWorkFactory
    clock: Clock
    logger: JsonDeliveryLogger
    metrics: InMemoryMetricsCollector
    config: SimulatedApprovalConfig = field(default_factory=SimulatedApprovalConfig)
    _decision_counts: dict[tuple[UUID, str], int] = field(default_factory=dict, init=False)

    def process_pending_approvals(self) -> SimulatedApprovalStats:
        stats = SimulatedApprovalStats()
        runs = self._suspended_runs()
        for run in runs:
            if run.state is WorkflowState.AWAITING_SPEC_APPROVAL:
                self._process_artifact_gate(
                    run_id=run.id.value,
                    scope_id=run.scope_id,
                    correlation_id=run.correlation_id,
                    gate_key="SPEC",
                    artifact_type=ArtifactType.FUNCTIONAL_SPECIFICATION,
                    rejections=self.config.spec_rejections,
                    stats=stats,
                )
            elif run.state is WorkflowState.AWAITING_PLAN_APPROVAL:
                self._process_artifact_gate(
                    run_id=run.id.value,
                    scope_id=run.scope_id,
                    correlation_id=run.correlation_id,
                    gate_key="PLAN",
                    artifact_type=ArtifactType.IMPLEMENTATION_PLAN,
                    rejections=self.config.plan_rejections,
                    stats=stats,
                )
            elif run.state is WorkflowState.AWAITING_PR_APPROVAL:
                self._process_pr_gate(
                    run_id=run.id.value,
                    correlation_id=run.correlation_id,
                    rejections=self.config.pr_rejections,
                    stats=stats,
                )
        return stats

    def _suspended_runs(self) -> list[WorkflowRun]:
        uow = self.uow_factory.create()
        uow.begin()
        try:
            return [
                run
                for run in uow.list_active_workflows()
                if run.state
                in (
                    WorkflowState.AWAITING_SPEC_APPROVAL,
                    WorkflowState.AWAITING_PLAN_APPROVAL,
                    WorkflowState.AWAITING_PR_APPROVAL,
                )
            ]
        finally:
            uow.rollback()

    def _next_decision(self, workflow_id: UUID, gate_key: str, rejections: int) -> ApprovalDecisionOutcome:
        key = (workflow_id, gate_key)
        count = self._decision_counts.get(key, 0)
        self._decision_counts[key] = count + 1
        if count < rejections:
            return ApprovalDecisionOutcome.REJECTED
        return ApprovalDecisionOutcome.APPROVED

    def _process_artifact_gate(
        self,
        *,
        run_id: UUID,
        scope_id: UUID,
        correlation_id: str,
        gate_key: str,
        artifact_type: ArtifactType,
        rejections: int,
        stats: SimulatedApprovalStats,
    ) -> None:
        views = self.specification_engine.list_artifacts(scope_id)
        target_view = next(
            (view for view in views if view.artifact_type == artifact_type.value),
            None,
        )
        if target_view is None:
            return
        candidate_versions = [version for version in target_view.versions if version.status == "VALIDATED"]
        if not candidate_versions:
            return
        version = max(candidate_versions, key=lambda item: item.version_number)
        decision = self._next_decision(run_id, gate_key, rejections)
        now = self.clock.now()
        request_key = _key(
            f"sim-req:{run_id}:{gate_key}:{target_view.artifact_id}:{version.version_number}:{decision.value}"
        )
        requester = SddCallerModel(
            kind=ActorKind.HUMAN,
            role="maintainer",
            actor_id="simulated-approval-requester",
        )
        try:
            request = self.specification_engine.request_artifact_approval(
                RequestArtifactApprovalCommand(
                    artifact_id=target_view.artifact_id,
                    version_id=version.version_id,
                    caller=requester,
                    idempotency_key=request_key,
                )
            )
        except Exception as exc:  # pragma: no cover - defensive simulation error logging
            self.logger.error(
                "simulated_approval_request_failed",
                workflow_run_id=str(run_id),
                gate_key=gate_key,
                error_type=type(exc).__name__,
            )
            return
        if request.approval_ref is None:
            return
        self.approval_gateway.set_decision(
            request.approval_ref,
            ApprovalDecisionData(
                approval_ref=request.approval_ref,
                decision=decision,
                content_hash=version.content_hash,
                schema_version=version.schema_version,
                approver_id=self.config.simulated_approver_id,
                decided_at=now,
                expires_at=now + timedelta(hours=1),
                policy_version="mvp@v1-simulated",
                rationale="simulated MVP-1 decision",
            ),
        )
        apply_key = _key(f"sim-apply:{run_id}:{gate_key}:{request.approval_ref}:{decision.value}")
        try:
            applied = self.specification_engine.apply_approval_decision(
                ApplyApprovalDecisionCommand(
                    approval_ref=request.approval_ref,
                    artifact_id=target_view.artifact_id,
                    version_id=version.version_id,
                    caller=SddCallerModel(
                        kind=ActorKind.SYSTEM,
                        role="system",
                        actor_id="simulated-approval-adapter",
                    ),
                    idempotency_key=apply_key,
                )
            )
        except Exception as exc:  # pragma: no cover - defensive simulation error logging
            self.logger.error(
                "simulated_approval_apply_failed",
                workflow_run_id=str(run_id),
                gate_key=gate_key,
                error_type=type(exc).__name__,
            )
            return
        stats.decisions += 1
        if applied.outcome == "APPROVED":
            stats.approved += 1
        elif applied.outcome == "REJECTED":
            stats.rejected += 1
            inserted = self._publish_synthetic_workflow_gate_event(
                run_id=run_id,
                correlation_id=correlation_id,
                gate_key=gate_key,
                event_type="ApprovalRejected",
                reason="simulated rejection",
                now=now,
                dedup_suffix=(
                    f"{decision.value}:{self._decision_counts[(run_id, gate_key)]}:{version.version_number}"
                ),
            )
            if inserted:
                stats.synthetic_events += 1
        self.metrics.increment("simulated_approvals_total")
        self.logger.info(
            "simulated_approval_applied",
            workflow_run_id=str(run_id),
            gate_key=gate_key,
            decision=decision.value,
            outcome=applied.outcome,
        )

    def _process_pr_gate(
        self,
        *,
        run_id: UUID,
        correlation_id: str,
        rejections: int,
        stats: SimulatedApprovalStats,
    ) -> None:
        decision = self._next_decision(run_id, "PR", rejections)
        now = self.clock.now()
        event_type = "ApprovalGranted" if decision is ApprovalDecisionOutcome.APPROVED else "ApprovalRejected"
        inserted = self._publish_synthetic_workflow_gate_event(
            run_id=run_id,
            correlation_id=correlation_id,
            gate_key="PR",
            event_type=event_type,
            reason="simulated PR gate decision",
            now=now,
            dedup_suffix=f"{decision.value}:{self._decision_counts[(run_id, 'PR')]}",
        )
        if inserted:
            stats.synthetic_events += 1
            stats.decisions += 1
            if decision is ApprovalDecisionOutcome.APPROVED:
                stats.approved += 1
            else:
                stats.rejected += 1
            self.metrics.increment("simulated_approvals_total")
            self.logger.info(
                "simulated_approval_applied",
                workflow_run_id=str(run_id),
                gate_key="PR",
                decision=decision.value,
                outcome=decision.value,
            )

    def _publish_synthetic_workflow_gate_event(
        self,
        *,
        run_id: UUID,
        correlation_id: str,
        gate_key: str,
        event_type: str,
        reason: str,
        now: datetime,
        dedup_suffix: str = "",
    ) -> bool:
        event_id = uuid5(
            NAMESPACE_URL,
            f"specflow:simulated-approval:{run_id}:{gate_key}:{event_type}:{dedup_suffix}",
        )
        payload = {
            "requestId": f"simulated-{gate_key.lower()}-{run_id}",
            "target": {
                "type": "WORKFLOW_GATE",
                "workflowRunId": str(run_id),
                "gateKey": gate_key,
            },
            "status": "APPROVED" if event_type == "ApprovalGranted" else "REJECTED",
            "correlationId": correlation_id,
            "reason": reason,
        }
        payload_hash = _hash(payload)
        statement = (
            pg_insert(inbox_messages)
            .values(
                id=uuid4(),
                consumer_name=WORKFLOW_CONSUMER_NAME,
                source_module="human_approval",
                source_event_id=event_id,
                envelope_version="1",
                event_type=event_type,
                schema_version="1",
                occurred_at=now,
                aggregate_type="approval_request",
                aggregate_id=event_id,
                idempotency_key=f"simulated-approval:{event_id}",
                correlation_id=correlation_id,
                causation_id=None,
                payload=payload,
                payload_hash=payload_hash,
                received_at=now,
                status="PENDING",
                attempts=0,
                max_attempts=self.config.inbox_max_attempts,
                next_attempt_at=now,
                lease_epoch=0,
            )
            .on_conflict_do_nothing(index_elements=["consumer_name", "source_module", "source_event_id"])
            .returning(inbox_messages.c.id)
        )
        with self.engine.begin() as connection:
            row = connection.execute(statement).first()
        return row is not None


def _key(raw: str) -> str:
    return "sim:" + sha256(raw.encode("utf-8")).hexdigest()[:100]


def _hash(payload: Any) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode(
        "utf-8"
    )
    return "sha256:" + sha256(encoded).hexdigest()
