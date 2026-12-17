from __future__ import annotations

from dataclasses import dataclass

from . import reasons
from .errors import InvalidValueError
from .value_objects import IssueSnapshot, LabelName

RELEVANT_ISSUE_ACTIONS: frozenset[str] = frozenset({"opened", "labeled", "reopened"})


def event_irrelevance_reason(event_type: str, action: str | None) -> str | None:
    """Retourne le code de raison si l'événement/action n'est pas déclenchant, sinon None."""
    if event_type != "issues":
        return reasons.UNSUPPORTED_EVENT
    if action not in RELEVANT_ISSUE_ACTIONS:
        return reasons.UNSUPPORTED_ACTION
    return None


@dataclass(frozen=True, slots=True)
class ActivationDecision:
    activated: bool
    reason_code: str
    label: LabelName
    policy_version: str

    def __post_init__(self) -> None:
        if not isinstance(self.activated, bool):
            raise InvalidValueError("activated must be a boolean")
        reasons.validate_reason_code(self.reason_code)
        if not isinstance(self.policy_version, str) or not 1 <= len(self.policy_version) <= 50:
            raise InvalidValueError("policy_version must be a string of length 1..50")


@dataclass(frozen=True, slots=True)
class ActivationPolicy:
    activation_label: LabelName
    policy_version: str = "1"

    def __post_init__(self) -> None:
        if not isinstance(self.policy_version, str) or not 1 <= len(self.policy_version) <= 50:
            raise InvalidValueError("policy_version must be a string of length 1..50")

    def evaluate(self, *, event_type: str, action: str | None, issue: IssueSnapshot) -> ActivationDecision:
        """Applique la politique opt-in par label et retourne une décision motivée."""
        irrelevance = event_irrelevance_reason(event_type, action)
        if irrelevance is not None:
            return ActivationDecision(
                activated=False,
                reason_code=irrelevance,
                label=self.activation_label,
                policy_version=self.policy_version,
            )
        if issue.state != "open":
            return ActivationDecision(
                activated=False,
                reason_code=reasons.ISSUE_NOT_OPEN,
                label=self.activation_label,
                policy_version=self.policy_version,
            )
        if self.activation_label.value not in issue.labels:
            return ActivationDecision(
                activated=False,
                reason_code=reasons.ACTIVATION_LABEL_ABSENT,
                label=self.activation_label,
                policy_version=self.policy_version,
            )
        return ActivationDecision(
            activated=True,
            reason_code=reasons.ACCEPTED,
            label=self.activation_label,
            policy_version=self.policy_version,
        )
