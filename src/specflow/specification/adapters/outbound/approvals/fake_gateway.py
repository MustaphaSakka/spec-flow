from __future__ import annotations

from ....application.dto import ApprovalDecisionData, ApprovalRequestData


class InMemoryApprovalGateway:
    """Adaptateur de test/dev pour Human Approval (aucune décision humaine réelle en M2)."""

    def __init__(self) -> None:
        self.requests: list[ApprovalRequestData] = []
        self.decisions: dict[str, ApprovalDecisionData] = {}
        self._next_ref = 1

    def request_approval(self, request: ApprovalRequestData) -> str:
        self.requests.append(request)
        approval_ref = f"human-approval-{self._next_ref}"
        self._next_ref += 1
        return approval_ref

    def set_decision(self, approval_ref: str, decision: ApprovalDecisionData) -> None:
        self.decisions[approval_ref] = decision

    def get_decision(self, approval_ref: str) -> ApprovalDecisionData | None:
        return self.decisions.get(approval_ref)
