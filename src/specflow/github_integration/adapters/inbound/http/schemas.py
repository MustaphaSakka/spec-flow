from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class WebhookAcceptedResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    outcome: Literal["accepted", "duplicate", "ignored"]
    intake_id: str | None = Field(default=None, alias="intakeId")
    reason_code: str | None = Field(default=None, alias="reasonCode")


class WebhookErrorResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    error: str
    correlation_id: str | None = Field(default=None, alias="correlationId")
