from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt, StrictStr

_ACTION = Annotated[StrictStr, Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$")]
_STATE = Literal["open", "closed"]


class LabelPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: StrictStr = Field(min_length=1, max_length=100)


class UserPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    login: StrictStr = Field(min_length=1, max_length=100)


class RepositoryPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: StrictInt = Field(gt=0)
    full_name: StrictStr = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    default_branch: StrictStr = Field(min_length=1, max_length=255)


class InstallationPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: StrictInt = Field(gt=0)


class IssuePayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: StrictInt = Field(gt=0)
    number: StrictInt = Field(gt=0)
    title: StrictStr = Field(min_length=1, max_length=1024)
    body: Annotated[StrictStr, Field(max_length=65536)] | None = None
    user: UserPayload
    labels: list[LabelPayload] = Field(default_factory=list, max_length=100)
    state: _STATE
    html_url: StrictStr = Field(min_length=1, max_length=2048)
    created_at: AwareDatetime
    updated_at: AwareDatetime


class GitHubIssueEventPayload(BaseModel):
    """Sous-ensemble strict du payload GitHub `issues` (champs inconnus ignorés)."""

    model_config = ConfigDict(extra="ignore")

    action: _ACTION
    repository: RepositoryPayload
    installation: InstallationPayload
    issue: IssuePayload
