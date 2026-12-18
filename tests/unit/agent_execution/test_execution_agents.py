from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from specflow.agent_execution.adapters.llm_deterministic import DeterministicLlmGateway
from specflow.agent_execution.application.contracts import (
    AgentArtifactInput,
    AgentContext,
    AgentStatus,
    AgentWorkspaceContext,
)
from specflow.agent_execution.application.execution_agents import (
    CodingAgent,
    CodingAgentConfig,
    TestingAgent,
    TestingAgentConfig,
)
from specflow.agent_execution.application.execution_tools import (
    AgentCommandDescriptor,
    CodingCommandResult,
    CodingCommitResult,
    TestingCommandResult,
)
from specflow.agent_execution.application.llm_contracts import (
    LlmRequest,
    LlmResponse,
    LlmUsage,
)
from specflow.agent_execution.application.ports import LlmGateway
from specflow.agent_execution.application.prompts import PromptRegistry
from specflow.agent_execution.domain.value_objects import (
    AgentArtifactType,
    AgentExternalReferenceKind,
    AgentName,
)
from specflow.bootstrap.llm import build_hybrid_agent_roster

HASH = "sha256:" + "a" * 64
SHA = "b" * 40


def _artifact(artifact_type: AgentArtifactType) -> AgentArtifactInput:
    return AgentArtifactInput(
        artifact_type=artifact_type,
        artifact_id=uuid4(),
        version_id=uuid4(),
        version=1,
        content_hash=HASH,
        schema_version=1,
        status="VALIDATED",
        freshness="FRESH",
        approval_valid=True,
        usable=True,
        revision=1,
        content={"kind": artifact_type.value},
    )


def _context(agent_name: AgentName, *, workspace: bool = True) -> AgentContext:
    types = (
        [
            AgentArtifactType.PRD,
            AgentArtifactType.FUNCTIONAL_SPECIFICATION,
            AgentArtifactType.ARCHITECTURE_DOCUMENT,
            AgentArtifactType.TECHNICAL_SPECIFICATION,
            AgentArtifactType.IMPLEMENTATION_PLAN,
            AgentArtifactType.TASK,
        ]
        if agent_name is AgentName.CODING
        else [
            AgentArtifactType.FUNCTIONAL_SPECIFICATION,
            AgentArtifactType.TECHNICAL_SPECIFICATION,
            AgentArtifactType.IMPLEMENTATION_PLAN,
        ]
    )
    step = "implement" if agent_name is AgentName.CODING else "test"
    return AgentContext(
        invocation_id="wf:step:attempt-1",
        workflow_run_id=uuid4(),
        step_id=uuid4(),
        step_name=step,
        attempt=1,
        agent_name=agent_name,
        scope_id=uuid4(),
        correlation_id="corr-exec-unit",
        repository_id=77,
        issue_number=42,
        artifacts=tuple(_artifact(item) for item in types),
        workspace=(
            AgentWorkspaceContext(
                workspace_id=uuid4(),
                repository_id=77,
                branch_name=f"specflow/{uuid4()}",
                base_commit_sha=SHA,
                head_commit_sha=SHA,
            )
            if workspace
            else None
        ),
    )


class _ScriptedGateway(LlmGateway):
    def __init__(self, outputs: list[dict[str, Any] | Exception]) -> None:
        self._outputs = list(outputs)
        self.requests: list[LlmRequest] = []

    @property
    def provider(self) -> str:
        return "scripted-provider"

    @property
    def model(self) -> str:
        return "scripted-model"

    def complete(self, request: LlmRequest) -> LlmResponse:
        self.requests.append(request)
        outcome = self._outputs.pop(0) if self._outputs else {"action": "finish", "summary": "default"}
        if isinstance(outcome, Exception):
            raise outcome
        return LlmResponse(
            text="{}",
            structured_output=outcome,
            provider=self.provider,
            model=self.model,
            usage=LlmUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            finish_reason="stop",
            request_id=f"req-{len(self.requests)}",
            latency_ms=3.0,
        )


class _FakeCodingToolbox:
    def __init__(self) -> None:
        self.writes: list[tuple[str, str, bool]] = []
        self.commits: list[tuple[str, tuple[str, ...], str]] = []
        self.commands: list[str] = []
        self.denied_paths: set[str] = set()

    def available_commands(self) -> tuple[AgentCommandDescriptor, ...]:
        return (AgentCommandDescriptor("code:lint", "Run lint", 10.0),)

    def list_files(self, workspace_id: Any, path: str) -> tuple[str, ...]:
        del workspace_id, path
        return ("README.md", "src/app.py")

    def read_file(self, workspace_id: Any, path: str) -> str:
        del workspace_id
        if path in self.denied_paths:
            raise PermissionError("path denied")
        return "content"

    def search_text(self, workspace_id: Any, query: str) -> tuple[str, ...]:
        del workspace_id
        return (f"src/app.py:1: {query}",)

    def write_file(self, workspace_id: Any, path: str, content: str, *, create_only: bool) -> None:
        del workspace_id
        self.writes.append((path, content, create_only))

    def commit(
        self, workspace_id: Any, *, message: str, task_keys: tuple[str, ...], idempotency_key: str
    ) -> CodingCommitResult:
        del idempotency_key
        self.commits.append((message, task_keys, message))
        return CodingCommitResult(
            workspace_id=workspace_id,
            branch_name=f"specflow/{workspace_id}",
            commit_sha=SHA,
            parent_commit_sha="c" * 40,
            files_changed=("specflow_change.py",),
            change_hash=HASH,
            message=message,
        )

    def run_command(self, workspace_id: Any, command_id: str, *, idempotency_key: str) -> CodingCommandResult:
        del workspace_id, idempotency_key
        self.commands.append(command_id)
        return CodingCommandResult(command_id, "PASS", 0, 4, "ok")


class _FakeTestingToolbox:
    def __init__(self, outcome: str = "PASS") -> None:
        self.outcome = outcome
        self.calls: list[str] = []

    def available_commands(self) -> tuple[AgentCommandDescriptor, ...]:
        return (AgentCommandDescriptor("test:pytest", "Run tests", 30.0),)

    def run_command(self, workspace_id: Any, command_id: str, *, idempotency_key: str) -> TestingCommandResult:
        del idempotency_key
        self.calls.append(command_id)
        outcome = self.outcome
        return TestingCommandResult(
            workspace_id=workspace_id,
            commit_sha=SHA,
            run_id=str(uuid4()),
            command_id=command_id,
            outcome=outcome,
            exit_code=0 if outcome == "PASS" else 1,
            duration_ms=5,
            tests_total=2,
            tests_passed=2 if outcome == "PASS" else 1,
            tests_failed=0 if outcome == "PASS" else 1,
            tests_skipped=0,
            summary=f"{outcome} summary",
            error_code=None,
            test_external_id="test-run:1",
            test_content_hash=HASH,
            evidence_external_id="evidence:1",
            evidence_content_hash=HASH,
        )


def _prompts() -> PromptRegistry:
    return PromptRegistry.load_builtin()


def test_coding_agent_executes_bounded_tool_loop_and_returns_code_change() -> None:
    toolbox = _FakeCodingToolbox()
    gateway = _ScriptedGateway(
        [
            {"action": "list_files", "path": "."},
            {"action": "write_file", "path": "specflow_change.py", "content": "VALUE = 1\n"},
            {"action": "commit", "message": "Implement task", "task_keys": ["TASK-001"]},
            {"action": "finish", "summary": "Change implemented"},
        ]
    )
    agent = CodingAgent(
        gateway=gateway,
        prompt=_prompts().get(AgentName.CODING),
        toolbox=toolbox,
        config=CodingAgentConfig(max_iterations=5),
    )
    result = agent.invoke(_context(AgentName.CODING))
    assert result.status is AgentStatus.OK
    assert result.summary == "Change implemented"
    assert len(toolbox.writes) == 1 and toolbox.writes[0][0] == "specflow_change.py"
    assert len(toolbox.commits) == 1 and toolbox.commits[0][1] == ("TASK-001",)
    assert len(result.external_references) == 1
    ref = result.external_references[0]
    assert ref.kind is AgentExternalReferenceKind.CODE_CHANGE
    assert ref.external_version == SHA and ref.content_hash == HASH
    assert result.invocation is not None
    assert result.invocation.provider == "scripted-provider"
    assert result.invocation.prompt_version == "coding@v1"
    assert result.invocation.total_tokens == 60
    assert len(gateway.requests) == 4
    assert gateway.requests[0].schema_name == "coding_action_output"
    assert "allowed_commands" in gateway.requests[0].messages[1].content


def test_coding_agent_bounds_loop_and_refuses_finish_without_commit() -> None:
    toolbox = _FakeCodingToolbox()
    exhausted = CodingAgent(
        gateway=_ScriptedGateway([{"action": "list_files", "path": "."}] * 3),
        prompt=_prompts().get(AgentName.CODING),
        toolbox=toolbox,
        config=CodingAgentConfig(max_iterations=2),
    )
    result = exhausted.invoke(_context(AgentName.CODING))
    assert result.status is AgentStatus.FAILED
    assert result.error_code == "CODING_LOOP_EXHAUSTED"
    assert len(toolbox.writes) == 0

    no_commit = CodingAgent(
        gateway=_ScriptedGateway([{"action": "finish", "summary": "done"}]),
        prompt=_prompts().get(AgentName.CODING),
        toolbox=toolbox,
    )
    no_commit_result = no_commit.invoke(_context(AgentName.CODING))
    assert no_commit_result.status is AgentStatus.FAILED
    assert no_commit_result.error_code == "CODE_CHANGE_MISSING"


def test_coding_agent_observes_tool_denials_and_invalid_llm_output() -> None:
    toolbox = _FakeCodingToolbox()
    toolbox.denied_paths.add("secret.txt")
    gateway = _ScriptedGateway(
        [
            {"action": "read_file", "path": "secret.txt"},
            {"action": "write_file", "path": "specflow_change.py", "content": "ok"},
            {"action": "commit", "message": "Implement"},
            {"action": "finish", "summary": "done"},
        ]
    )
    agent = CodingAgent(gateway=gateway, prompt=_prompts().get(AgentName.CODING), toolbox=toolbox)
    result = agent.invoke(_context(AgentName.CODING))
    assert result.status is AgentStatus.OK
    observations = [message.content for message in gateway.requests[1].messages if message.role.value == "user"]
    assert "PermissionError" in observations[-1]
    assert "untrusted_tool_observation" in observations[-1]

    invalid = CodingAgent(
        gateway=_ScriptedGateway([{"action": "write_file"}]),
        prompt=_prompts().get(AgentName.CODING),
        toolbox=toolbox,
    )
    invalid_result = invalid.invoke(_context(AgentName.CODING))
    assert invalid_result.status is AgentStatus.FAILED
    assert invalid_result.error_code == "LLM_OUTPUT_INVALID"
    missing_workspace = CodingAgent(
        gateway=_ScriptedGateway([]),
        prompt=_prompts().get(AgentName.CODING),
        toolbox=toolbox,
    ).invoke(_context(AgentName.CODING, workspace=False))
    assert missing_workspace.error_code == "WORKSPACE_CONTEXT_MISSING"


@pytest.mark.parametrize(
    ("toolbox_outcome", "expected_outcome", "passed"),
    [("PASS", "PASS", True), ("FAIL", "FAIL", False), ("BLOCKED", "BLOCKED", False), ("ERROR", "ERROR", False)],
)
def test_testing_agent_maps_real_tool_outcomes_to_evidence_and_feedback(
    toolbox_outcome: str, expected_outcome: str, passed: bool
) -> None:
    toolbox = _FakeTestingToolbox(toolbox_outcome)
    gateway = _ScriptedGateway(
        [
            {"command_ids": ["test:pytest"], "rationale": "run suite"},
            {
                "summary": f"analysis {toolbox_outcome}",
                "failure_category": "CODE" if toolbox_outcome == "FAIL" else "UNCLEAR",
                "recommendations": ["fix"],
            },
        ]
    )
    agent = TestingAgent(
        gateway=gateway,
        prompt=_prompts().get(AgentName.TESTING),
        toolbox=toolbox,
        config=TestingAgentConfig(max_commands_per_run=2),
    )
    result = agent.invoke(_context(AgentName.TESTING))
    assert result.status is AgentStatus.OK
    assert result.test_result is not None
    assert result.test_result.outcome == expected_outcome
    assert result.test_result.passed is passed
    assert result.test_result.commands == ("test:pytest",)
    assert [ref.kind for ref in result.external_references] == [
        AgentExternalReferenceKind.TEST,
        AgentExternalReferenceKind.EVIDENCE,
    ]
    assert result.feedback == (f"analysis {toolbox_outcome}" if not passed else None)
    assert gateway.requests[1].schema_name == "testing_analysis_output"
    assert result.invocation is not None and result.invocation.prompt_version == "testing@v1"


def test_testing_agent_rejects_unauthorized_plan_without_execution() -> None:
    toolbox = _FakeTestingToolbox()
    gateway = _ScriptedGateway([{"command_ids": ["shell:rm"], "rationale": "bad"}])
    agent = TestingAgent(gateway=gateway, prompt=_prompts().get(AgentName.TESTING), toolbox=toolbox)
    result = agent.invoke(_context(AgentName.TESTING))
    assert result.status is AgentStatus.FAILED
    assert result.error_code == "TEST_PLAN_INVALID"
    assert toolbox.calls == []
    assert result.external_references == ()


def test_deterministic_gateway_drives_coding_and_testing_actions() -> None:
    registry = _prompts()
    gateway = DeterministicLlmGateway()
    toolbox_coding = _FakeCodingToolbox()
    coding = CodingAgent(gateway=gateway, prompt=registry.get(AgentName.CODING), toolbox=toolbox_coding)
    result = coding.invoke(_context(AgentName.CODING))
    assert result.status is AgentStatus.OK
    assert result.external_references[0].kind is AgentExternalReferenceKind.CODE_CHANGE
    assert len(toolbox_coding.writes) == 1 and len(toolbox_coding.commits) == 1

    toolbox_testing = _FakeTestingToolbox("PASS")
    testing = TestingAgent(gateway=gateway, prompt=registry.get(AgentName.TESTING), toolbox=toolbox_testing)
    test_result = testing.invoke(_context(AgentName.TESTING))
    assert test_result.status is AgentStatus.OK
    assert test_result.test_result is not None and test_result.test_result.passed is True
    assert toolbox_testing.calls == ["test:pytest"]


def test_hybrid_roster_uses_real_coding_and_testing_agents_when_toolboxes_are_provided() -> None:
    roster = build_hybrid_agent_roster(
        llm_gateway=DeterministicLlmGateway(),
        prompt_registry=_prompts(),
        coding_toolbox=_FakeCodingToolbox(),
        testing_toolbox=_FakeTestingToolbox(),
    )
    assert len(roster) == 8
    assert isinstance(roster[AgentName.CODING], CodingAgent)
    assert isinstance(roster[AgentName.TESTING], TestingAgent)
    assert not isinstance(roster[AgentName.REVIEW], TestingAgent)
