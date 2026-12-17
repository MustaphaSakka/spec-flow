from __future__ import annotations

import time

from ...shared.clock import Clock
from ...shared.ids import IdGenerator
from ..domain import reasons
from ..domain.activation import ActivationPolicy, event_irrelevance_reason
from ..domain.model import DeliveryOutcome, IssueIntake, RegisteredRepository, WebhookDelivery
from ..domain.value_objects import CorrelationId, IntakeId
from .contracts.workflow_requested import WorkflowRequestedV1
from .dto import DecodedWebhook, RawWebhookRequest, ReceiveWebhookResult, ResultOutcome
from .errors import InvalidSignatureError, MalformedWebhookError
from .ports.outbound import (
    GitHubWebhookDecoder,
    RepositoryRegistry,
    SignatureVerifier,
    StructuredLogger,
    UnitOfWork,
    UnitOfWorkFactory,
)


class ReceiveGitHubWebhookUseCase:
    """Cas d'usage M1 : authentifier, valider, activer et préparer un WorkflowRequested."""

    def __init__(
        self,
        *,
        signature_verifier: SignatureVerifier,
        decoder: GitHubWebhookDecoder,
        repository_registry: RepositoryRegistry,
        uow_factory: UnitOfWorkFactory,
        clock: Clock,
        id_generator: IdGenerator,
        logger: StructuredLogger,
        app_id: int | None = None,
    ) -> None:
        self._signature_verifier = signature_verifier
        self._decoder = decoder
        self._registry = repository_registry
        self._uow_factory = uow_factory
        self._clock = clock
        self._ids = id_generator
        self._logger = logger
        self._app_id = app_id

    def execute(self, request: RawWebhookRequest) -> ReceiveWebhookResult:
        started = time.perf_counter()
        correlation_id = self._resolve_correlation_id(request)
        trace_id = self._resolve_trace_id(request) or correlation_id

        try:
            if not self._signature_verifier.verify(request.signature, request.raw_body):
                self._logger.security(
                    "github_webhook_rejected",
                    reason_code=reasons.INVALID_SIGNATURE,
                    trace_id=trace_id,
                    correlation_id=correlation_id,
                    duration_ms=self._elapsed_ms(started),
                )
                raise InvalidSignatureError("invalid webhook signature")

            try:
                decoded = self._decoder.decode(request)
            except MalformedWebhookError:
                self._logger.warning(
                    "github_webhook_rejected",
                    reason_code=reasons.MALFORMED_PAYLOAD,
                    trace_id=trace_id,
                    correlation_id=correlation_id,
                    duration_ms=self._elapsed_ms(started),
                )
                raise

            return self._process(decoded, correlation_id, trace_id, started)
        except (InvalidSignatureError, MalformedWebhookError):
            raise
        except Exception as exc:
            self._logger.error(
                "github_webhook_error",
                error_type=type(exc).__name__,
                trace_id=trace_id,
                correlation_id=correlation_id,
                duration_ms=self._elapsed_ms(started),
            )
            raise

    # ------------------------------------------------------------------ internals

    def _process(
        self,
        decoded: DecodedWebhook,
        correlation_id: str,
        trace_id: str,
        started: float,
    ) -> ReceiveWebhookResult:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            uow.deliveries.acquire_lock(decoded.delivery_id)
            existing = uow.deliveries.find_by_id(decoded.delivery_id)
            if existing is not None:
                uow.commit()
                result = self._result_from_existing(existing)
                self._log_outcome(result, decoded, correlation_id, trace_id, started)
                return result

            irrelevance = event_irrelevance_reason(decoded.event_type, decoded.action)
            if irrelevance is not None:
                result = ReceiveWebhookResult(outcome=ResultOutcome.IGNORED, reason_code=irrelevance)
                self._persist_delivery_and_commit(
                    uow,
                    decoded,
                    outcome=DeliveryOutcome.IGNORED,
                    reason_code=irrelevance,
                    intake_id=None,
                    correlation_id=correlation_id,
                )
                self._log_outcome(result, decoded, correlation_id, trace_id, started)
                return result

            if (
                decoded.repository_id is None
                or decoded.repository_full_name is None
                or decoded.installation_id is None
                or decoded.issue is None
            ):
                raise MalformedWebhookError("incomplete issue event")

            registered = self._registry.find_by_repository_id(decoded.repository_id)
            auth_reason = self._authorization_reason(decoded, registered)
            if auth_reason is not None or registered is None:
                reason = auth_reason or reasons.REPOSITORY_NOT_ALLOWED
                result = ReceiveWebhookResult(outcome=ResultOutcome.REJECTED, reason_code=reason)
                self._persist_delivery_and_commit(
                    uow,
                    decoded,
                    outcome=DeliveryOutcome.REJECTED_POLICY,
                    reason_code=reason,
                    intake_id=None,
                    correlation_id=correlation_id,
                )
                self._log_outcome(result, decoded, correlation_id, trace_id, started)
                return result

            policy = ActivationPolicy(
                activation_label=registered.activation_label,
                policy_version=registered.policy_version,
            )
            decision = policy.evaluate(event_type=decoded.event_type, action=decoded.action, issue=decoded.issue)
            if not decision.activated:
                result = ReceiveWebhookResult(outcome=ResultOutcome.IGNORED, reason_code=decision.reason_code)
                self._persist_delivery_and_commit(
                    uow,
                    decoded,
                    outcome=DeliveryOutcome.IGNORED,
                    reason_code=decision.reason_code,
                    intake_id=None,
                    correlation_id=correlation_id,
                )
                self._log_outcome(result, decoded, correlation_id, trace_id, started)
                return result

            intake = IssueIntake(
                id=IntakeId(self._ids.new_uuid()),
                repository=registered.to_repository_ref(),
                issue=decoded.issue,
                activation=decision,
                source_delivery_id=decoded.delivery_id,
                created_at=self._clock.now(),
            )
            insert_result = uow.intakes.insert_if_absent(intake)
            if not insert_result.created:
                existing_intake_id = insert_result.existing_intake_id
                if existing_intake_id is None:
                    raise RuntimeError("duplicate intake without existing reference")
                result = ReceiveWebhookResult(
                    outcome=ResultOutcome.DUPLICATE,
                    intake_id=existing_intake_id,
                    reason_code=reasons.DUPLICATE_ISSUE,
                )
                self._persist_delivery_and_commit(
                    uow,
                    decoded,
                    outcome=DeliveryOutcome.DUPLICATE,
                    reason_code=reasons.DUPLICATE_ISSUE,
                    intake_id=existing_intake_id,
                    correlation_id=correlation_id,
                )
                self._log_outcome(result, decoded, correlation_id, trace_id, started)
                return result

            event = WorkflowRequestedV1.from_intake(
                intake=intake,
                event_id=self._ids.new_uuid(),
                occurred_at=self._clock.now(),
                correlation_id=correlation_id,
                app_id=self._app_id,
            )
            uow.outbox.append(event)
            result = ReceiveWebhookResult(
                outcome=ResultOutcome.ACCEPTED,
                intake_id=intake.id,
                reason_code=reasons.ACCEPTED,
            )
            self._persist_delivery_and_commit(
                uow,
                decoded,
                outcome=DeliveryOutcome.ACCEPTED_FOR_WORKFLOW,
                reason_code=reasons.ACCEPTED,
                intake_id=intake.id,
                correlation_id=correlation_id,
            )
            self._log_outcome(result, decoded, correlation_id, trace_id, started)
            return result
        except Exception:
            uow.rollback()
            raise

    def _persist_delivery_and_commit(
        self,
        uow: UnitOfWork,
        decoded: DecodedWebhook,
        *,
        outcome: DeliveryOutcome,
        reason_code: str,
        intake_id: IntakeId | None,
        correlation_id: str,
    ) -> None:
        now = self._clock.now()
        delivery = WebhookDelivery(
            delivery_id=decoded.delivery_id,
            event_type=decoded.event_type,
            payload_hash=decoded.payload_hash,
            received_at=now,
            outcome=outcome,
            action=decoded.action,
            repository_id=decoded.repository_id,
            installation_id=decoded.installation_id,
            reason_code=reason_code,
            intake_id=intake_id,
            processed_at=now,
            correlation_id=CorrelationId(correlation_id),
        )
        uow.deliveries.insert(delivery)
        uow.commit()

    def _authorization_reason(
        self,
        decoded: DecodedWebhook,
        registered: RegisteredRepository | None,
    ) -> str | None:
        if registered is None or not registered.active:
            return reasons.REPOSITORY_NOT_ALLOWED
        if decoded.installation_id is None or registered.installation_id != decoded.installation_id:
            return reasons.INSTALLATION_MISMATCH
        if decoded.repository_full_name != registered.full_name:
            return reasons.REPOSITORY_MISMATCH
        if decoded.target_type is not None and decoded.target_type != "integration":
            return reasons.APPLICATION_MISMATCH
        if (
            self._app_id is not None
            and decoded.target_application_id is not None
            and decoded.target_application_id != self._app_id
        ):
            return reasons.APPLICATION_MISMATCH
        return None

    def _result_from_existing(self, existing: WebhookDelivery) -> ReceiveWebhookResult:
        if existing.outcome is DeliveryOutcome.ACCEPTED_FOR_WORKFLOW:
            return ReceiveWebhookResult(
                outcome=ResultOutcome.DUPLICATE,
                intake_id=existing.intake_id,
                reason_code=reasons.DUPLICATE_DELIVERY,
            )
        if existing.outcome is DeliveryOutcome.DUPLICATE:
            return ReceiveWebhookResult(
                outcome=ResultOutcome.DUPLICATE,
                intake_id=existing.intake_id,
                reason_code=existing.reason_code or reasons.DUPLICATE_DELIVERY,
            )
        if existing.outcome is DeliveryOutcome.IGNORED:
            return ReceiveWebhookResult(
                outcome=ResultOutcome.IGNORED,
                reason_code=existing.reason_code or reasons.DUPLICATE_DELIVERY,
            )
        return ReceiveWebhookResult(
            outcome=ResultOutcome.REJECTED,
            reason_code=existing.reason_code or reasons.DUPLICATE_DELIVERY,
        )

    def _log_outcome(
        self,
        result: ReceiveWebhookResult,
        decoded: DecodedWebhook,
        correlation_id: str,
        trace_id: str,
        started: float,
    ) -> None:
        fields: dict[str, object] = {
            "delivery_id": decoded.delivery_id.value,
            "repository_id": decoded.repository_id.value if decoded.repository_id is not None else None,
            "issue_number": decoded.issue.number.value if decoded.issue is not None else None,
            "outcome": result.outcome.value,
            "reason_code": result.reason_code,
            "duration_ms": self._elapsed_ms(started),
            "trace_id": trace_id,
            "correlation_id": correlation_id,
        }
        if result.outcome is ResultOutcome.REJECTED:
            self._logger.warning("github_webhook_processed", **fields)
        else:
            self._logger.info("github_webhook_processed", **fields)

    def _resolve_correlation_id(self, request: RawWebhookRequest) -> str:
        candidate = request.correlation_id
        if candidate:
            try:
                return CorrelationId(candidate).value
            except Exception:
                pass
        return str(self._ids.new_uuid())

    def _resolve_trace_id(self, request: RawWebhookRequest) -> str | None:
        candidate = request.trace_id
        if not candidate:
            return None
        try:
            return CorrelationId(candidate).value
        except Exception:
            return None

    @staticmethod
    def _elapsed_ms(started: float) -> float:
        return round((time.perf_counter() - started) * 1000.0, 3)
