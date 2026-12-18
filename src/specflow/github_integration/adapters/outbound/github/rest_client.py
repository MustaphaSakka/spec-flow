from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol
from urllib.parse import quote, urlparse

import httpx

from .....shared.clock import Clock, SystemClock
from .....shared.tracing import NoOpTracer, TechnicalTracer, span_attributes
from ....application.outbound import GitHubOutboundLogger, InstallationToken, NullGitHubOutboundLogger
from ....domain.errors import (
    GitHubAuthError,
    GitHubOutboundConfigurationError,
    GitHubOutboundError,
    GitHubPermissionError,
    GitHubPullRequestAlreadyExistsError,
    GitHubTransientError,
    GitHubValidationError,
)
from ....domain.outbound import RemotePullRequest, validate_commit_sha
from .jwt_signer import Rs256JwtSigner, normalize_github_timestamp


class GitHubAppJwtSource(Protocol):
    def create_jwt(self, now: datetime) -> str: ...


@dataclass(frozen=True, slots=True)
class GitHubRestConfig:
    api_base_url: str = "https://api.github.com"
    timeout_seconds: float = 15.0
    max_attempts: int = 3
    base_backoff_seconds: float = 0.5
    max_backoff_seconds: float = 10.0
    jitter_ratio: float = 0.2
    user_agent: str = "specflow-github-app/0.1"
    api_version: str = "2022-11-28"

    def __post_init__(self) -> None:
        parsed = urlparse(self.api_base_url)
        if parsed.scheme not in ("https", "http"):
            raise GitHubOutboundConfigurationError(
                "GitHub API URL must use HTTP(S)", error_code="GITHUB_API_URL_INVALID"
            )
        if parsed.scheme == "http" and parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise GitHubOutboundConfigurationError(
                "GitHub API URL must use HTTPS except for loopback test servers",
                error_code="GITHUB_API_URL_INVALID",
            )
        if self.timeout_seconds <= 0 or self.max_attempts < 1 or self.base_backoff_seconds < 0:
            raise GitHubOutboundConfigurationError(
                "invalid GitHub REST retry configuration", error_code="GITHUB_CONFIG_INVALID"
            )
        if self.max_backoff_seconds < self.base_backoff_seconds or not 0.0 <= self.jitter_ratio <= 1.0:
            raise GitHubOutboundConfigurationError(
                "invalid GitHub REST backoff configuration", error_code="GITHUB_CONFIG_INVALID"
            )


class GitHubRestApi:
    """Adaptateur REST GitHub App minimal : auth, branche, recherche et création de PR."""

    def __init__(
        self,
        *,
        config: GitHubRestConfig,
        app_jwt: GitHubAppJwtSource,
        clock: Clock | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
        tracer: TechnicalTracer | None = None,
        logger: GitHubOutboundLogger | None = None,
    ) -> None:
        self._config = config
        self._app_jwt = app_jwt
        self._clock = clock if clock is not None else SystemClock()
        self._transport = transport
        self._sleep = sleep
        self._rng = rng if rng is not None else random.Random()
        self._tracer = tracer if tracer is not None else NoOpTracer()
        self._logger: GitHubOutboundLogger = logger if logger is not None else NullGitHubOutboundLogger()

    def issue_installation_token(self, installation_id: int, repository_full_name: str) -> InstallationToken:
        owner, repo_name = self._split_full_name(repository_full_name)
        del owner
        app_jwt = self._app_jwt.create_jwt(self._clock.now())
        payload: dict[str, Any] = {
            "repositories": [repo_name],
            "permissions": {"metadata": "read", "contents": "write", "pull_requests": "write"},
        }
        with self._tracer.start_span(
            "github.auth.token.issue",
            span_attributes(installation_id=installation_id, repository_full_name=repository_full_name),
        ) as span:
            data = self._request_json(
                "POST",
                f"/app/installations/{installation_id}/access_tokens",
                app_jwt=app_jwt,
                json_body=payload,
                retryable=True,
                allow_not_found=False,
                operation="token",
            )
            if not isinstance(data, dict):
                raise GitHubAuthError("GitHub token response is invalid", error_code="GITHUB_AUTH_RESPONSE_INVALID")
            token_value = data.get("token")
            expires_raw = data.get("expires_at")
            if not isinstance(token_value, str) or not token_value or not isinstance(expires_raw, str):
                raise GitHubAuthError(
                    "GitHub token response is missing fields", error_code="GITHUB_AUTH_RESPONSE_INVALID"
                )
            try:
                expires_at = normalize_github_timestamp(expires_raw)
            except ValueError as exc:
                raise GitHubAuthError(
                    "GitHub token expiry is invalid", error_code="GITHUB_AUTH_RESPONSE_INVALID"
                ) from exc
            span.set_attribute("expires_at", expires_at.isoformat())
            return InstallationToken(
                token=token_value,
                expires_at=expires_at,
                installation_id=installation_id,
                repository_full_name=repository_full_name,
            )

    def get_branch_head(self, repository_full_name: str, branch: str, token: InstallationToken) -> str | None:
        owner, repo_name = self._split_full_name(repository_full_name)
        path = f"/repos/{quote(owner, safe='')}/{quote(repo_name, safe='')}/git/ref/heads/{quote(branch, safe='')}"
        data = self._request_json(
            "GET",
            path,
            token=token,
            retryable=True,
            allow_not_found=True,
            operation="branch_verify",
        )
        if data is None:
            return None
        if not isinstance(data, dict):
            raise GitHubValidationError(
                "GitHub branch response is invalid", error_code="GITHUB_BRANCH_RESPONSE_INVALID"
            )
        obj = data.get("object")
        if not isinstance(obj, dict) or not isinstance(obj.get("sha"), str):
            raise GitHubValidationError(
                "GitHub branch response has no commit SHA", error_code="GITHUB_BRANCH_RESPONSE_INVALID"
            )
        try:
            return validate_commit_sha(str(obj["sha"]))
        except Exception as exc:
            raise GitHubValidationError(
                "GitHub branch response SHA is invalid", error_code="GITHUB_BRANCH_RESPONSE_INVALID"
            ) from exc

    def find_open_pull_request(
        self,
        repository_full_name: str,
        source_branch: str,
        base_branch: str,
        token: InstallationToken,
    ) -> RemotePullRequest | None:
        owner, repo_name = self._split_full_name(repository_full_name)
        path = f"/repos/{quote(owner, safe='')}/{quote(repo_name, safe='')}/pulls"
        params = {
            "state": "open",
            "head": f"{owner}:{source_branch}",
            "base": base_branch,
            "per_page": "100",
        }
        data = self._request_json(
            "GET",
            path,
            token=token,
            params=params,
            retryable=True,
            allow_not_found=False,
            operation="pr_find",
        )
        if not isinstance(data, list):
            raise GitHubValidationError(
                "GitHub pull request list response is invalid", error_code="GITHUB_PR_RESPONSE_INVALID"
            )
        matches: list[RemotePullRequest] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            parsed = self._parse_remote(item)
            if parsed.state == "open" and parsed.source_branch == source_branch and parsed.base_branch == base_branch:
                matches.append(parsed)
        if not matches:
            return None
        if len(matches) > 1:
            raise GitHubValidationError(
                "multiple open pull requests exist for the same branch",
                error_code="GITHUB_PR_AMBIGUOUS",
            )
        return matches[0]

    def create_pull_request(
        self,
        repository_full_name: str,
        source_branch: str,
        base_branch: str,
        title: str,
        body: str,
        token: InstallationToken,
    ) -> RemotePullRequest:
        owner, repo_name = self._split_full_name(repository_full_name)
        path = f"/repos/{quote(owner, safe='')}/{quote(repo_name, safe='')}/pulls"
        data = self._request_json(
            "POST",
            path,
            token=token,
            json_body={"title": title, "body": body, "head": source_branch, "base": base_branch},
            retryable=False,
            allow_not_found=False,
            operation="pr_create",
        )
        if not isinstance(data, dict):
            raise GitHubValidationError(
                "GitHub pull request response is invalid", error_code="GITHUB_PR_RESPONSE_INVALID"
            )
        parsed = self._parse_remote(data)
        if parsed.source_branch != source_branch or parsed.base_branch != base_branch:
            raise GitHubValidationError(
                "GitHub pull request response branches do not match",
                error_code="GITHUB_PR_RESPONSE_INVALID",
            )
        return parsed

    @staticmethod
    def _split_full_name(repository_full_name: str) -> tuple[str, str]:
        parts = repository_full_name.split("/")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise GitHubOutboundConfigurationError(
                "GitHub repository must be owner/repo", error_code="GITHUB_REPOSITORY_INVALID"
            )
        return parts[0], parts[1]

    @staticmethod
    def _parse_remote(item: dict[str, Any]) -> RemotePullRequest:
        head = item.get("head")
        base = item.get("base")
        if not isinstance(head, dict) or not isinstance(base, dict):
            raise GitHubValidationError(
                "GitHub pull request response has no head/base", error_code="GITHUB_PR_RESPONSE_INVALID"
            )
        raw_id = item.get("id")
        raw_number = item.get("number")
        if isinstance(raw_id, bool) or not isinstance(raw_id, int) or raw_id <= 0:
            raise GitHubValidationError(
                "GitHub pull request response id is invalid", error_code="GITHUB_PR_RESPONSE_INVALID"
            )
        if isinstance(raw_number, bool) or not isinstance(raw_number, int) or raw_number <= 0:
            raise GitHubValidationError(
                "GitHub pull request response number is invalid", error_code="GITHUB_PR_RESPONSE_INVALID"
            )
        html_url = item.get("html_url")
        state = item.get("state")
        if not isinstance(html_url, str) or not isinstance(state, str):
            raise GitHubValidationError(
                "GitHub pull request response fields are invalid", error_code="GITHUB_PR_RESPONSE_INVALID"
            )
        try:
            return RemotePullRequest(
                github_pr_id=raw_id,
                number=raw_number,
                html_url=html_url,
                state="open" if state == "open" else "closed",
                source_branch=str(head.get("ref", "")),
                base_branch=str(base.get("ref", "")),
                head_sha=str(head.get("sha", "")),
                title=str(item.get("title", "")),
            )
        except Exception as exc:
            raise GitHubValidationError(
                "GitHub pull request response is invalid", error_code="GITHUB_PR_RESPONSE_INVALID"
            ) from exc

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        token: InstallationToken | None = None,
        app_jwt: str | None = None,
        params: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        retryable: bool,
        allow_not_found: bool,
        operation: str,
    ) -> Any | None:
        attempts = self._config.max_attempts if retryable else 1
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": self._config.api_version,
            "User-Agent": self._config.user_agent,
        }
        if token is not None:
            headers["Authorization"] = f"Bearer {token.token}"
        elif app_jwt is not None:
            headers["Authorization"] = f"Bearer {app_jwt}"
        else:
            raise GitHubOutboundConfigurationError(
                "GitHub request requires an authentication token", error_code="GITHUB_AUTH_REQUIRED"
            )
        base = self._config.api_base_url.rstrip("/")
        url = base + path
        last_error: GitHubOutboundError | None = None
        for attempt in range(1, attempts + 1):
            with self._tracer.start_span(
                "github.api.request",
                span_attributes(
                    operation=operation,
                    method=method,
                    endpoint=path,
                    attempt=attempt,
                ),
            ) as span:
                response: httpx.Response | None = None
                retry_after: float | None = None
                try:
                    with httpx.Client(
                        transport=self._transport,
                        timeout=self._config.timeout_seconds,
                        follow_redirects=False,
                    ) as client:
                        response = client.request(
                            method,
                            url,
                            headers=headers,
                            params=params,
                            json=json_body,
                        )
                except httpx.TimeoutException:
                    timeout_error = GitHubTransientError(
                        "GitHub API request timed out", error_code="GITHUB_TIMEOUT"
                    )
                    span.set_attribute("outcome", "timeout")
                    span.set_attribute("error_code", timeout_error.error_code)
                    last_error = timeout_error
                except (httpx.HTTPError, OSError):
                    network_error = GitHubTransientError(
                        "GitHub API network error", error_code="GITHUB_NETWORK"
                    )
                    span.set_attribute("outcome", "network_error")
                    span.set_attribute("error_code", network_error.error_code)
                    last_error = network_error
                else:
                    span.set_attribute("status_code", response.status_code)
                    classified, retry_after = self._classify_response(
                        response, allow_not_found=allow_not_found
                    )
                    if classified is None:
                        if allow_not_found and response.status_code == 404:
                            span.set_attribute("outcome", "not_found")
                            return None
                        try:
                            data = response.json()
                        except ValueError as exc:
                            invalid = GitHubValidationError(
                                "GitHub API response is not valid JSON",
                                error_code="GITHUB_RESPONSE_INVALID",
                            )
                            span.set_attribute("outcome", "invalid_json")
                            span.set_attribute("error_code", invalid.error_code)
                            raise invalid from exc
                        span.set_attribute("outcome", "ok")
                        return data
                    span.set_attribute("outcome", "error")
                    span.set_attribute("error_code", classified.error_code)
                    last_error = classified
                if last_error is None or not isinstance(last_error, GitHubTransientError) or attempt >= attempts:
                    assert last_error is not None
                    self._logger.warning(
                        "github_api_request_failed",
                        operation=operation,
                        method=method,
                        endpoint=path,
                        attempt=attempt,
                        error_code=last_error.error_code,
                        transient=isinstance(last_error, GitHubTransientError),
                    )
                    raise last_error
                delay = self._backoff_delay(attempt, retry_after)
                self._logger.info(
                    "github_api_request_retry",
                    operation=operation,
                    method=method,
                    endpoint=path,
                    attempt=attempt,
                    error_code=last_error.error_code,
                    delay_seconds=round(delay, 3),
                )
                self._sleep(delay)
        assert last_error is not None
        raise last_error

    def _classify_response(
        self, response: httpx.Response, *, allow_not_found: bool
    ) -> tuple[GitHubOutboundError | None, float | None]:
        status = response.status_code
        if 200 <= status < 300:
            return None, None
        retry_after = self._parse_retry_after(response)
        if status == 404 and allow_not_found:
            return None, None
        if status == 401:
            return GitHubAuthError("GitHub authentication failed", error_code="GITHUB_AUTH_FAILED"), None
        if status == 403:
            remaining = response.headers.get("x-ratelimit-remaining")
            if remaining == "0" or retry_after is not None:
                return (
                    GitHubTransientError("GitHub rate limit exceeded", error_code="GITHUB_RATE_LIMITED"),
                    retry_after,
                )
            return GitHubPermissionError("GitHub permission denied", error_code="GITHUB_PERMISSION_DENIED"), None
        if status == 429:
            return (
                GitHubTransientError("GitHub rate limit exceeded", error_code="GITHUB_RATE_LIMITED"),
                retry_after,
            )
        if status >= 500:
            return (
                GitHubTransientError("GitHub server error", error_code="GITHUB_API_5XX"),
                retry_after,
            )
        if status == 404:
            return GitHubValidationError("GitHub resource not found", error_code="GITHUB_NOT_FOUND"), None
        if status == 422:
            if self._mentions_existing_pull_request(response):
                return (
                    GitHubPullRequestAlreadyExistsError(
                        "GitHub pull request already exists", error_code="GITHUB_PR_ALREADY_EXISTS"
                    ),
                    None,
                )
            return GitHubValidationError("GitHub validation failed", error_code="GITHUB_VALIDATION_FAILED"), None
        return GitHubValidationError(f"GitHub API returned HTTP {status}", error_code=f"GITHUB_HTTP_{status}"), None

    @staticmethod
    def _mentions_existing_pull_request(response: httpx.Response) -> bool:
        try:
            data = response.json()
        except ValueError:
            return False
        if not isinstance(data, dict):
            return False
        haystack_parts: list[str] = []
        message = data.get("message")
        if isinstance(message, str):
            haystack_parts.append(message)
        errors = data.get("errors")
        if isinstance(errors, list):
            for item in errors:
                if isinstance(item, dict):
                    for key in ("message", "code", "field"):
                        value = item.get(key)
                        if isinstance(value, str):
                            haystack_parts.append(value)
        text = " ".join(haystack_parts).lower()
        return "already exists" in text or "pull request already exists" in text

    def _parse_retry_after(self, response: httpx.Response) -> float | None:
        raw = response.headers.get("retry-after")
        if raw is None:
            return None
        try:
            value = float(raw.strip())
        except ValueError:
            return None
        if value < 0:
            return None
        return value

    def _backoff_delay(self, attempt: int, retry_after: float | None) -> float:
        if retry_after is not None:
            return float(min(self._config.max_backoff_seconds, retry_after))
        raw = min(self._config.max_backoff_seconds, self._config.base_backoff_seconds * (2 ** (attempt - 1)))
        jitter = raw * self._config.jitter_ratio
        return float(max(0.0, raw + self._rng.uniform(-jitter, jitter)))


__all__ = ["GitHubRestApi", "GitHubRestConfig", "Rs256JwtSigner", "datetime", "UTC"]
