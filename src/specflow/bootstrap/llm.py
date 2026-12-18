from __future__ import annotations

import random
import time
from collections.abc import Callable
from typing import Literal

import httpx
from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from ..agent_execution.adapters.llm_deterministic import DeterministicLlmGateway
from ..agent_execution.adapters.llm_openai_compatible import (
    OpenAICompatibleLlmAdapter,
    OpenAICompatibleLlmConfig,
)
from ..agent_execution.adapters.simulated import SimulatedAgentBehavior, default_simulated_agents
from ..agent_execution.application.cognitive_agents import build_cognitive_agents
from ..agent_execution.application.execution_agents import (
    CodingAgentConfig,
    TestingAgentConfig,
    build_execution_agents,
)
from ..agent_execution.application.execution_tools import CodingToolbox, TestingToolbox
from ..agent_execution.application.llm_contracts import LlmGenerationConfig
from ..agent_execution.application.llm_runtime import (
    LlmBudgetPolicy,
    LlmLogger,
    LlmMetrics,
    LlmRetryPolicy,
    ResilientLlmGateway,
)
from ..agent_execution.application.mvp5_agents import build_mvp5_agents
from ..agent_execution.application.ports import AgentPort, LlmGateway
from ..agent_execution.application.prompts import PromptRegistry, default_prompt_registry
from ..agent_execution.domain.value_objects import AgentName
from ..shared.tracing import TechnicalTracer


def _env(*names: str) -> AliasChoices:
    return AliasChoices(*names)


class LlmSettings(BaseSettings):
    """Configuration LLM explicitement fournie par l'environnement (aucun secret commité)."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
        case_sensitive=False,
    )

    mode: Literal["deterministic", "openai_compatible"] = Field(
        default="deterministic",
        validation_alias=_env("SPECFLOW_LLM_MODE", "LLM_MODE", "mode"),
    )
    provider_name: str = Field(
        default="openai_compatible",
        min_length=1,
        max_length=128,
        validation_alias=_env("SPECFLOW_LLM_PROVIDER_NAME", "LLM_PROVIDER_NAME", "provider_name"),
    )
    base_url: str | None = Field(
        default=None,
        validation_alias=_env("SPECFLOW_LLM_BASE_URL", "LLM_BASE_URL", "base_url"),
    )
    api_key: SecretStr | None = Field(
        default=None,
        validation_alias=_env("SPECFLOW_LLM_API_KEY", "LLM_API_KEY", "api_key"),
    )
    model: str | None = Field(
        default=None,
        validation_alias=_env("SPECFLOW_LLM_MODEL", "LLM_MODEL", "model"),
    )
    structured_output_mode: Literal["json_schema", "json_object", "none"] = Field(
        default="json_schema",
        validation_alias=_env(
            "SPECFLOW_LLM_STRUCTURED_OUTPUT_MODE", "LLM_STRUCTURED_OUTPUT_MODE", "structured_output_mode"
        ),
    )
    max_tokens_field: Literal["max_tokens", "max_completion_tokens"] = Field(
        default="max_tokens",
        validation_alias=_env("SPECFLOW_LLM_MAX_TOKENS_FIELD", "LLM_MAX_TOKENS_FIELD", "max_tokens_field"),
    )
    timeout_seconds: float = Field(
        default=30.0,
        gt=0,
        validation_alias=_env("SPECFLOW_LLM_TIMEOUT_SECONDS", "LLM_TIMEOUT_SECONDS", "timeout_seconds"),
    )
    max_attempts: int = Field(
        default=3,
        ge=1,
        le=10,
        validation_alias=_env("SPECFLOW_LLM_MAX_ATTEMPTS", "LLM_MAX_ATTEMPTS", "max_attempts"),
    )
    base_backoff_seconds: float = Field(
        default=1.0,
        ge=0,
        validation_alias=_env("SPECFLOW_LLM_BASE_BACKOFF_SECONDS", "LLM_BASE_BACKOFF_SECONDS"),
    )
    max_backoff_seconds: float = Field(
        default=30.0,
        ge=0,
        validation_alias=_env("SPECFLOW_LLM_MAX_BACKOFF_SECONDS", "LLM_MAX_BACKOFF_SECONDS"),
    )
    jitter_ratio: float = Field(
        default=0.2,
        ge=0.0,
        le=1.0,
        validation_alias=_env("SPECFLOW_LLM_JITTER_RATIO", "LLM_JITTER_RATIO", "jitter_ratio"),
    )
    temperature: float = Field(
        default=0.0,
        ge=0.0,
        le=2.0,
        validation_alias=_env("SPECFLOW_LLM_TEMPERATURE", "LLM_TEMPERATURE", "temperature"),
    )
    max_prompt_characters: int = Field(
        default=48_000,
        gt=0,
        validation_alias=_env("SPECFLOW_LLM_MAX_PROMPT_CHARACTERS", "LLM_MAX_PROMPT_CHARACTERS"),
    )
    max_output_tokens: int = Field(
        default=4096,
        gt=0,
        validation_alias=_env("SPECFLOW_LLM_MAX_OUTPUT_TOKENS", "LLM_MAX_OUTPUT_TOKENS"),
    )
    max_total_tokens: int | None = Field(
        default=None,
        gt=0,
        validation_alias=_env("SPECFLOW_LLM_MAX_TOTAL_TOKENS", "LLM_MAX_TOTAL_TOKENS", "max_total_tokens"),
    )
    max_estimated_cost_usd: float | None = Field(
        default=None,
        ge=0.0,
        validation_alias=_env("SPECFLOW_LLM_MAX_ESTIMATED_COST_USD", "LLM_MAX_ESTIMATED_COST_USD"),
    )
    max_duration_seconds: float | None = Field(
        default=60.0,
        gt=0,
        validation_alias=_env("SPECFLOW_LLM_MAX_DURATION_SECONDS", "LLM_MAX_DURATION_SECONDS"),
    )
    input_cost_per_million_tokens: float | None = Field(
        default=None,
        ge=0.0,
        validation_alias=_env("SPECFLOW_LLM_INPUT_COST_PER_MILLION", "LLM_INPUT_COST_PER_MILLION"),
    )
    output_cost_per_million_tokens: float | None = Field(
        default=None,
        ge=0.0,
        validation_alias=_env("SPECFLOW_LLM_OUTPUT_COST_PER_MILLION", "LLM_OUTPUT_COST_PER_MILLION"),
    )

    @field_validator("base_url", "model")
    @classmethod
    def _strip_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @model_validator(mode="after")
    def _validate_real_provider_configuration(self) -> LlmSettings:
        if self.mode == "openai_compatible":
            missing: list[str] = []
            if not self.base_url:
                missing.append("SPECFLOW_LLM_BASE_URL")
            if self.api_key is None or not self.api_key.get_secret_value().strip():
                missing.append("SPECFLOW_LLM_API_KEY")
            if not self.model:
                missing.append("SPECFLOW_LLM_MODEL")
            if missing:
                raise ValueError("openai_compatible real mode requires explicit configuration: " + ", ".join(missing))
        return self


def build_llm_gateway(
    settings: LlmSettings,
    *,
    tracer: TechnicalTracer | None = None,
    logger: LlmLogger | None = None,
    metrics: LlmMetrics | None = None,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] = time.sleep,
    rng: random.Random | None = None,
    monotonic: Callable[[], float] = time.monotonic,
) -> ResilientLlmGateway:
    retry_policy = LlmRetryPolicy(
        max_attempts=settings.max_attempts,
        base_delay_seconds=settings.base_backoff_seconds,
        max_delay_seconds=settings.max_backoff_seconds,
        jitter_ratio=settings.jitter_ratio,
    )
    budget_policy = LlmBudgetPolicy(
        max_prompt_characters=settings.max_prompt_characters,
        max_output_tokens=settings.max_output_tokens,
        max_total_tokens=settings.max_total_tokens,
        max_estimated_cost_usd=settings.max_estimated_cost_usd,
        max_duration_seconds=settings.max_duration_seconds,
    )
    inner: LlmGateway
    if settings.mode == "deterministic":
        inner = DeterministicLlmGateway()
    else:
        assert settings.base_url is not None and settings.api_key is not None and settings.model is not None
        inner = OpenAICompatibleLlmAdapter(
            OpenAICompatibleLlmConfig(
                base_url=settings.base_url,
                model=settings.model,
                api_key=settings.api_key.get_secret_value(),
                provider_name=settings.provider_name,
                structured_output_mode=settings.structured_output_mode,
                max_tokens_field=settings.max_tokens_field,
                input_cost_per_million_tokens=settings.input_cost_per_million_tokens,
                output_cost_per_million_tokens=settings.output_cost_per_million_tokens,
            ),
            timeout_seconds=settings.timeout_seconds,
            transport=transport,
        )
    return ResilientLlmGateway(
        inner,
        retry_policy=retry_policy,
        budget_policy=budget_policy,
        tracer=tracer,
        logger=logger,
        metrics=metrics,
        sleep=sleep,
        rng=rng,
        monotonic=monotonic,
    )


def llm_generation_config(settings: LlmSettings) -> LlmGenerationConfig:
    return LlmGenerationConfig(
        temperature=settings.temperature,
        max_output_tokens=settings.max_output_tokens,
    )


def build_hybrid_agent_roster(
    *,
    llm_gateway: LlmGateway,
    prompt_registry: PromptRegistry | None = None,
    generation: LlmGenerationConfig | None = None,
    simulated_behavior: SimulatedAgentBehavior | None = None,
    coding_toolbox: CodingToolbox | None = None,
    testing_toolbox: TestingToolbox | None = None,
    coding_config: CodingAgentConfig | None = None,
    testing_config: TestingAgentConfig | None = None,
    include_review_pr: bool = False,
) -> dict[AgentName, AgentPort]:
    if (coding_toolbox is None) != (testing_toolbox is None):
        raise ValueError("coding and testing toolboxes must be provided together")
    registry = prompt_registry if prompt_registry is not None else default_prompt_registry()
    cognitive = build_cognitive_agents(gateway=llm_gateway, prompts=registry, generation=generation)
    simulated = default_simulated_agents(simulated_behavior)
    roster: dict[AgentName, AgentPort] = dict(cognitive)
    if coding_toolbox is not None and testing_toolbox is not None:
        execution = build_execution_agents(
            gateway=llm_gateway,
            prompts=registry,
            coding_toolbox=coding_toolbox,
            testing_toolbox=testing_toolbox,
            generation=generation,
            coding_config=coding_config,
            testing_config=testing_config,
        )
        roster[AgentName.CODING] = execution[AgentName.CODING]
        roster[AgentName.TESTING] = execution[AgentName.TESTING]
        if include_review_pr:
            roster.update(build_mvp5_agents(gateway=llm_gateway, prompts=registry, generation=generation))
        else:
            for name in (AgentName.REVIEW, AgentName.PR):
                roster[name] = simulated[name]
    else:
        if include_review_pr:
            raise ValueError("real review/pr agents require coding and testing toolboxes")
        for name in (AgentName.CODING, AgentName.TESTING, AgentName.REVIEW, AgentName.PR):
            roster[name] = simulated[name]
    if set(roster) != set(AgentName) or len(roster) != 8:
        raise ValueError("hybrid roster must contain exactly the 8 MVP agents")
    return roster


def agent_roster_from_llm_settings(
    settings: LlmSettings,
    *,
    tracer: TechnicalTracer | None = None,
    logger: LlmLogger | None = None,
    metrics: LlmMetrics | None = None,
    transport: httpx.BaseTransport | None = None,
    prompt_registry: PromptRegistry | None = None,
    simulated_behavior: SimulatedAgentBehavior | None = None,
    sleep: Callable[[float], None] = time.sleep,
    rng: random.Random | None = None,
    monotonic: Callable[[], float] = time.monotonic,
) -> tuple[dict[AgentName, AgentPort], LlmGateway]:
    gateway = build_llm_gateway(
        settings,
        tracer=tracer,
        logger=logger,
        metrics=metrics,
        transport=transport,
        sleep=sleep,
        rng=rng,
        monotonic=monotonic,
    )
    roster = build_hybrid_agent_roster(
        llm_gateway=gateway,
        prompt_registry=prompt_registry,
        generation=llm_generation_config(settings),
        simulated_behavior=simulated_behavior,
    )
    return roster, gateway


__all__ = [
    "LlmSettings",
    "agent_roster_from_llm_settings",
    "build_hybrid_agent_roster",
    "build_llm_gateway",
    "llm_generation_config",
]
