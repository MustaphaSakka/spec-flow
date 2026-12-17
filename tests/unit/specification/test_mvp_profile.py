from __future__ import annotations

from pathlib import Path

from specflow.specification.application.contracts.commands import (
    ArtifactRefModel,
    CreateScopeCommand,
    ProposeArtifactVersionCommand,
    SubmitForValidationCommand,
)
from specflow.specification.domain.catalog import builtin_profiles
from specflow.specification.domain.value_objects import ArtifactType
from specification_support import (
    admin_caller,
    caller_model,
    functional_content,
    make_engine_harness,
    prd_content,
)


def test_mvp_profile_is_additive_versioned_and_non_blocking() -> None:
    profiles = {profile.profile_key: profile for profile in builtin_profiles()}
    assert {"minimal", "standard", "mvp"} <= set(profiles)
    mvp = profiles["mvp"]
    assert mvp.version == 1
    assert mvp.required_types == frozenset()
    assert mvp.required_upstream == ()
    assert mvp.optional_types == frozenset(ArtifactType)
    assert profiles["minimal"].required_types == frozenset({ArtifactType.FUNCTIONAL_SPECIFICATION})
    assert profiles["standard"].required_types == frozenset(
        {
            ArtifactType.FUNCTIONAL_SPECIFICATION,
            ArtifactType.IMPLEMENTATION_PLAN,
            ArtifactType.TASK,
        }
    )


def test_mvp_profile_allows_sequential_intermediate_validation_and_list_artifacts(tmp_path: Path) -> None:
    harness = make_engine_harness(tmp_path)
    scope_id = harness.engine.create_scope(
        CreateScopeCommand(
            scope_id=__import__("uuid").UUID("20000000-0000-0000-0000-000000000001"),
            project_key="forge",
            change_key="issue-1",
            profile_key="mvp",
            profile_version=1,
            caller=admin_caller(),
            idempotency_key="mvp-scope",
        )
    ).scope_id
    prd = harness.engine.propose_artifact_version(
        ProposeArtifactVersionCommand(
            scope_id=scope_id,
            artifact_type=ArtifactType.PRD,
            schema_version=1,
            content=prd_content(),
            caller=caller_model("product_agent"),
            idempotency_key="mvp-prd",
        )
    )
    prd_validation = harness.engine.submit_for_validation(
        SubmitForValidationCommand(
            artifact_id=prd.artifact_id,
            version_id=prd.version_id,
            caller=caller_model("product_agent"),
            idempotency_key="mvp-validate-prd",
        )
    )
    assert prd_validation.outcome == "PASSED"
    functional = harness.engine.propose_artifact_version(
        ProposeArtifactVersionCommand(
            scope_id=scope_id,
            artifact_type=ArtifactType.FUNCTIONAL_SPECIFICATION,
            schema_version=1,
            content=functional_content(),
            caller=caller_model("specification_agent"),
            idempotency_key="mvp-functional",
            upstream_refs=[
                ArtifactRefModel(
                    artifact_id=prd.artifact_id,
                    version=prd.version_number,
                    content_hash=prd.content_hash,
                    schema_version=prd.schema_version,
                )
            ],
        )
    )
    functional_validation = harness.engine.submit_for_validation(
        SubmitForValidationCommand(
            artifact_id=functional.artifact_id,
            version_id=functional.version_id,
            caller=caller_model("specification_agent"),
            idempotency_key="mvp-validate-functional",
        )
    )
    assert functional_validation.outcome == "PASSED"
    artifacts = harness.engine.list_artifacts(scope_id)
    assert {artifact.artifact_type for artifact in artifacts} == {
        ArtifactType.PRD.value,
        ArtifactType.FUNCTIONAL_SPECIFICATION.value,
    }
    assert all(artifact.versions for artifact in artifacts)
