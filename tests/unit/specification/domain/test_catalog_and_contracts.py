from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from specflow.specification.adapters.outbound.schemas.jsonschema_validator import JsonSchema202012Validator
from specflow.specification.application.contracts.commands import CallerModel, ProposeArtifactVersionCommand
from specflow.specification.application.contracts.content import CONTENT_MODELS
from specflow.specification.domain.catalog import (
    builtin_profiles,
    builtin_rule_sets,
    builtin_type_definitions,
)
from specflow.specification.domain.value_objects import ActorKind, ArtifactType
from specification_support import (
    architecture_content,
    functional_content,
    plan_content,
    prd_content,
    task_content,
    technical_content,
    validation_report_content,
)

SAMPLES: dict[str, dict[str, Any]] = {
    "PRD": prd_content(),
    "FUNCTIONAL_SPECIFICATION": functional_content(),
    "TECHNICAL_SPECIFICATION": technical_content(),
    "ARCHITECTURE_DOCUMENT": architecture_content(),
    "IMPLEMENTATION_PLAN": plan_content(),
    "TASK": task_content(),
    "VALIDATION_REPORT": validation_report_content(),
}


def test_builtin_catalog_is_complete_and_versioned() -> None:
    definitions = builtin_type_definitions()
    assert {definition.artifact_type for definition in definitions} == set(ArtifactType)
    assert all(definition.schema_version.value == 1 for definition in definitions)
    assert {definition.artifact_type.value for definition in definitions} == set(SAMPLES)
    assert {definition.artifact_type.value for definition in definitions} == set(CONTENT_MODELS)
    assert len(builtin_rule_sets()) >= 1
    assert {profile.profile_key for profile in builtin_profiles()} >= {"standard", "minimal"}


def test_json_schema_pydantic_parity_for_valid_samples() -> None:
    definitions = {definition.artifact_type.value: definition for definition in builtin_type_definitions()}
    validator = JsonSchema202012Validator()
    for artifact_type, sample in SAMPLES.items():
        schema = definitions[artifact_type].schema
        model_cls = CONTENT_MODELS[artifact_type]
        model_required = {name for name, field in model_cls.model_fields.items() if field.is_required()}
        assert set(schema["required"]) == model_required
        assert schema["type"] == "object"
        assert validator.validate(schema, sample) == []
        parsed = model_cls.model_validate(sample)
        assert parsed is not None


@pytest.mark.parametrize("artifact_type", sorted(SAMPLES))
def test_json_schema_and_pydantic_agree_on_missing_required_field(artifact_type: str) -> None:
    definitions = {definition.artifact_type.value: definition for definition in builtin_type_definitions()}
    model_cls = CONTENT_MODELS[artifact_type]
    schema = definitions[artifact_type].schema
    validator = JsonSchema202012Validator()
    sample = dict(SAMPLES[artifact_type])
    missing_key = next(iter(schema["required"]))
    sample.pop(missing_key)
    assert validator.validate(schema, sample) != []
    with pytest.raises(ValidationError):
        model_cls.model_validate(sample)


@pytest.mark.parametrize("artifact_type", sorted(SAMPLES))
def test_json_schema_and_pydantic_agree_on_wrong_type(artifact_type: str) -> None:
    definitions = {definition.artifact_type.value: definition for definition in builtin_type_definitions()}
    model_cls = CONTENT_MODELS[artifact_type]
    schema = definitions[artifact_type].schema
    validator = JsonSchema202012Validator()
    sample = dict(SAMPLES[artifact_type])
    first_key = next(iter(schema["required"]))
    sample[first_key] = 12345
    assert validator.validate(schema, sample) != []
    with pytest.raises(ValidationError):
        model_cls.model_validate(sample)


def test_json_schema_rejects_unknown_properties_and_format_violations() -> None:
    definitions = {definition.artifact_type.value: definition for definition in builtin_type_definitions()}
    validator = JsonSchema202012Validator()
    functional_schema = definitions["FUNCTIONAL_SPECIFICATION"].schema
    sample = functional_content(
        [
            {
                "id": "BAD",
                "statement": "x",
                "acceptanceCriteria": [{"id": "AC-001-1", "given": "g", "when": "w", "then": "t"}],
            }
        ]
    )
    assert validator.validate(functional_schema, sample) != []
    extra = dict(functional_content())
    extra["unexpected"] = True
    assert validator.validate(functional_schema, extra) != []


def test_versioned_configurations_are_immutable() -> None:
    definition = builtin_type_definitions()[0]
    profile = builtin_profiles()[0]
    rule_set = builtin_rule_sets()[0]
    with pytest.raises(FrozenInstanceError):
        definition.schema_version = definition.schema_version  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        profile.version = 2  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        rule_set.version = 2  # type: ignore[misc]


def test_profiles_allow_optional_types_and_overrides() -> None:
    profiles = {profile.profile_key: profile for profile in builtin_profiles()}
    minimal = profiles["minimal"]
    standard = profiles["standard"]
    assert minimal.required_types == frozenset({ArtifactType.FUNCTIONAL_SPECIFICATION})
    assert ArtifactType.PRD in minimal.optional_types
    assert minimal.required_types.isdisjoint(minimal.optional_types)
    assert standard.required_upstream_for(ArtifactType.TECHNICAL_SPECIFICATION) == (
        ArtifactType.FUNCTIONAL_SPECIFICATION,
    )
    assert (
        standard.approval_mode_for(
            ArtifactType.TASK,
            minimal.approval_mode_for(
                ArtifactType.TASK,
                __import__(
                    "specflow.specification.domain.value_objects", fromlist=["ApprovalMode"]
                ).ApprovalMode.POLICY_AUTO,
            ),
        )
        == __import__("specflow.specification.domain.value_objects", fromlist=["ApprovalMode"]).ApprovalMode.POLICY_AUTO
    )


def test_pydantic_command_validation_and_caller_provenance() -> None:
    with pytest.raises(ValidationError):
        CallerModel(kind=ActorKind.AGENT, role="specification_agent", actor_id="agent-1")
    caller = CallerModel(
        kind=ActorKind.AGENT,
        role="specification_agent",
        actor_id="agent-1",
        agent_version="1.0.0",
        invocation_id="inv-1",
    )
    command = ProposeArtifactVersionCommand(
        scope_id="10000000-0000-0000-0000-000000000001",  # type: ignore[arg-type]
        artifact_type=ArtifactType.FUNCTIONAL_SPECIFICATION,
        schema_version=1,
        content=functional_content(),
        caller=caller,
        idempotency_key="key-1",
    )
    assert command.schema_version == 1
    with pytest.raises(ValidationError):
        ProposeArtifactVersionCommand(
            scope_id="10000000-0000-0000-0000-000000000001",  # type: ignore[arg-type]
            artifact_type=ArtifactType.PRD,
            schema_version=0,
            content=prd_content(),
            caller=caller,
            idempotency_key="key-2",
        )
    assert datetime(2026, 1, 1, tzinfo=UTC).year == 2026
