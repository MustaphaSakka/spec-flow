from __future__ import annotations

import base64
import json
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

from github_support import FakeGitHubState, generate_rsa_key_pem, make_transport
from specflow.github_integration.adapters.outbound.github.app_auth import CachingGitHubTokenProvider
from specflow.github_integration.adapters.outbound.github.jwt_signer import Rs256JwtSigner
from specflow.github_integration.adapters.outbound.github.rest_client import GitHubRestApi, GitHubRestConfig
from specflow.github_integration.application.outbound import (
    EnsurePullRequestCommand,
    InstallationToken,
)
from specflow.github_integration.application.outbound_service import GitHubOutboundService
from specflow.github_integration.domain.errors import (
    GitHubAuthError,
    GitHubBranchError,
    GitHubOutboundConfigurationError,
    GitHubPermissionError,
    GitHubPullRequestAlreadyExistsError,
    GitHubRepositoryNotAllowedError,
    GitHubTransientError,
    GitHubValidationError,
    InvalidValueError,
)
from specflow.github_integration.domain.model import RegisteredRepository
from specflow.github_integration.domain.outbound import PullRequestEventRecord, PullRequestRecord, RemotePullRequest
from specflow.github_integration.domain.value_objects import InstallationId, LabelName, RepositoryId
from specflow.shared.clock import Clock
from specflow.shared.ids import Uuid4Generator


class MutableClock(Clock):
    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now = self._now + timedelta(seconds=seconds)


class RecordingLogger:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def info(self, event: str, **fields: object) -> None:
        self.events.append((event, dict(fields)))

    def warning(self, event: str, **fields: object) -> None:
        self.events.append((event, dict(fields)))

    def error(self, event: str, **fields: object) -> None:
        self.events.append((event, dict(fields)))


def _clock() -> MutableClock:
    return MutableClock(datetime(2026, 12, 18, 15, 0, tzinfo=UTC))


@pytest.fixture(scope="module")
def rsa_pem() -> str:
    return generate_rsa_key_pem(1024)


def test_rs256_jwt_signer_signs_github_app_claims_and_rejects_bad_keys(rsa_pem: str) -> None:
    signer = Rs256JwtSigner(app_id=4242, private_key_pem=rsa_pem)
    assert "PRIVATE KEY" not in repr(signer)
    now = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)
    token = signer.create_jwt(now)
    header_part, payload_part, signature_part = token.split(".")
    header = json.loads(base64.urlsafe_b64decode(header_part + "=="))
    payload = json.loads(base64.urlsafe_b64decode(payload_part + "=="))
    assert header == {"alg": "RS256", "typ": "JWT"}
    assert payload["iss"] == 4242
    assert payload["iat"] == int(now.timestamp()) - 60
    assert payload["exp"] == int(now.timestamp()) + 540
    assert payload["exp"] - payload["iat"] <= 600
    signing_input = f"{header_part}.{payload_part}".encode()

    def _decode(value: str) -> bytes:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))

    signature = _decode(signature_part)
    assert signer.verify_signature(signing_input, signature) is True
    assert signer.verify_signature(signing_input + b".tampered", signature) is False
    assert signer.verify_signature(signing_input, signature[:-1] + b"\x00") is False
    with pytest.raises(GitHubOutboundConfigurationError):
        Rs256JwtSigner(app_id=1, private_key_pem="not a key")
    with pytest.raises(GitHubOutboundConfigurationError):
        Rs256JwtSigner(app_id=0, private_key_pem=rsa_pem)


def test_caching_token_provider_caches_refreshes_on_expiry_without_exposing_token() -> None:
    clock = _clock()
    calls: list[tuple[int, str]] = []

    class Api:
        def issue_installation_token(self, installation_id: int, repository_full_name: str) -> InstallationToken:
            calls.append((installation_id, repository_full_name))
            return InstallationToken(
                token=f"token-value-{len(calls)}",
                expires_at=clock.now() + timedelta(seconds=150),
                installation_id=installation_id,
                repository_full_name=repository_full_name,
            )

        def get_branch_head(self, repository_full_name: str, branch: str, token: InstallationToken) -> str | None:
            raise AssertionError("not used")

        def find_open_pull_request(
            self,
            repository_full_name: str,
            source_branch: str,
            base_branch: str,
            token: InstallationToken,
        ) -> RemotePullRequest | None:
            raise AssertionError("not used")

        def create_pull_request(
            self,
            repository_full_name: str,
            source_branch: str,
            base_branch: str,
            title: str,
            body: str,
            token: InstallationToken,
        ) -> RemotePullRequest:
            raise AssertionError("not used")

    api = Api()
    provider = CachingGitHubTokenProvider(api=api, clock=clock, refresh_margin_seconds=60)
    first = provider.get_token(1, "org/repo")
    second = provider.get_token(1, "org/repo")
    assert first is second
    assert len(calls) == 1
    assert "token-value" not in repr(first)
    clock.advance(100)
    third = provider.get_token(1, "org/repo")
    assert third is not first
    assert len(calls) == 2
    assert provider.cache_size == 1
    provider.clear()
    assert provider.cache_size == 0


def _rest_api(
    state: FakeGitHubState,
    rsa_pem: str,
    clock: MutableClock | None = None,
    *,
    max_attempts: int = 3,
) -> tuple[GitHubRestApi, list[float], RecordingLogger]:
    sleeps: list[float] = []
    logger = RecordingLogger()
    api = GitHubRestApi(
        config=GitHubRestConfig(
            api_base_url="https://github.test",
            timeout_seconds=1.0,
            max_attempts=max_attempts,
            base_backoff_seconds=0.5,
            max_backoff_seconds=2.0,
            jitter_ratio=0.0,
        ),
        app_jwt=Rs256JwtSigner(app_id=42, private_key_pem=rsa_pem),
        clock=clock or _clock(),
        transport=make_transport(state),
        sleep=sleeps.append,
        rng=random.Random(1),
        logger=logger,
    )
    return api, sleeps, logger


def _state(rsa_pem: str) -> tuple[FakeGitHubState, str]:
    del rsa_pem
    base_sha = "a" * 40
    head_sha = "b" * 40
    state = FakeGitHubState(bare_repo=Path("."))
    branch_map = {"main": base_sha}
    state.branch_sha = lambda branch: branch_map.get(branch)  # type: ignore[method-assign]

    def _create(title: str, body: str, head: str, base: str) -> dict[str, Any]:
        pr = {
            "id": 5000 + state.next_number,
            "number": state.next_number,
            "html_url": f"https://github.com/org/sample/pull/{state.next_number}",
            "state": "open",
            "title": title,
            "body": body,
            "head_ref": head,
            "base_ref": base,
            "head_sha": branch_map.get(head, head_sha),
            "base_sha": branch_map.get(base, base_sha),
        }
        state.prs[state.next_number] = pr
        state.next_number += 1
        return pr

    state.create_pull_request = _create  # type: ignore[method-assign]
    return state, head_sha


def test_github_rest_integration_token_permissions_retries_and_no_merge(rsa_pem: str) -> None:
    state, head_sha = _state(rsa_pem)
    api, sleeps, logger = _rest_api(state, rsa_pem)
    token = api.issue_installation_token(1, "org/sample")
    assert token.token == state.installation_token
    assert state.token_requests[0]["repositories"] == ["sample"]
    assert state.token_requests[0]["permissions"] == {
        "metadata": "read",
        "contents": "write",
        "pull_requests": "write",
    }
    assert "JWT" not in json.dumps(state.token_requests)
    assert "Bearer " not in json.dumps([fields for _, fields in logger.events], default=str)

    assert api.get_branch_head("org/sample", "main", token) == "a" * 40
    assert api.get_branch_head("org/sample", "missing", token) is None

    # Création + recherche d'une PR existante.
    created = api.create_pull_request("org/sample", "specflow/run-1", "main", "Title", "Body", token)
    assert created.number == 1 and created.head_sha == head_sha
    found = api.find_open_pull_request("org/sample", "specflow/run-1", "main", token)
    assert found is not None and found.number == 1
    assert all("/merge" not in path for _, path in state.requests)

    # 422 déjà existante -> erreur normalisée sans recréer aveuglément.
    with pytest.raises(GitHubPullRequestAlreadyExistsError):
        api.create_pull_request("org/sample", "specflow/run-1", "main", "Title", "Body", token)

    # GET 5xx -> retries avec backoff puis succès.
    state.fail_find_5xx_times = 2
    assert api.find_open_pull_request("org/sample", "specflow/run-1", "main", token) is not None
    assert len(sleeps) >= 2

    # Timeout lors d'un POST de création : aucun retry interne aveugle.
    post_attempts = 0

    def failing_post(request: httpx.Request) -> httpx.Response:
        nonlocal post_attempts
        if request.method == "POST" and request.url.path.endswith("/pulls"):
            post_attempts += 1
            raise httpx.ReadTimeout("ambiguous timeout")
        return state.handler(request)

    api_no_retry = GitHubRestApi(
        config=GitHubRestConfig(api_base_url="https://github.test", max_attempts=3, base_backoff_seconds=0.0),
        app_jwt=Rs256JwtSigner(app_id=42, private_key_pem=rsa_pem),
        clock=_clock(),
        transport=httpx.MockTransport(failing_post),
        sleep=lambda _: None,
    )
    with pytest.raises(GitHubTransientError) as excinfo:
        api_no_retry.create_pull_request("org/sample", "specflow/run-2", "main", "T", "B", token)
    assert excinfo.value.error_code == "GITHUB_TIMEOUT"
    assert post_attempts == 1

    # 401 est une erreur d'authentification permanente (aucun retry aveugle).
    state.reject_token_once = True
    with pytest.raises(GitHubAuthError):
        api.issue_installation_token(1, "org/sample")

    def auth_fail(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"message": "bad"})

    api_auth = GitHubRestApi(
        config=GitHubRestConfig(api_base_url="https://github.test"),
        app_jwt=Rs256JwtSigner(app_id=42, private_key_pem=rsa_pem),
        transport=httpx.MockTransport(auth_fail),
    )
    with pytest.raises(GitHubAuthError):
        api_auth.issue_installation_token(1, "org/sample")
    with pytest.raises(GitHubAuthError):
        api_auth.get_branch_head("org/sample", "main", token)

    def permission_denied(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"message": "Resource not accessible"})

    api_perm = GitHubRestApi(
        config=GitHubRestConfig(api_base_url="https://github.test"),
        app_jwt=Rs256JwtSigner(app_id=42, private_key_pem=rsa_pem),
        transport=httpx.MockTransport(permission_denied),
    )
    with pytest.raises(GitHubPermissionError):
        api_perm.get_branch_head("org/sample", "main", token)

    rate_calls = 0

    def rate_limit(request: httpx.Request) -> httpx.Response:
        nonlocal rate_calls
        rate_calls += 1
        if rate_calls == 1:
            return httpx.Response(429, headers={"retry-after": "1"}, json={"message": "rate"})
        return httpx.Response(200, json={"object": {"sha": "a" * 40}})

    rate_sleeps: list[float] = []
    api_rate = GitHubRestApi(
        config=GitHubRestConfig(api_base_url="https://github.test", max_attempts=2),
        app_jwt=Rs256JwtSigner(app_id=42, private_key_pem=rsa_pem),
        transport=httpx.MockTransport(rate_limit),
        sleep=rate_sleeps.append,
    )
    assert api_rate.get_branch_head("org/sample", "main", token) == "a" * 40
    assert rate_sleeps == [1.0]


def test_github_rest_config_refuses_non_loopback_http_and_never_logs_secret(rsa_pem: str) -> None:
    with pytest.raises(GitHubOutboundConfigurationError):
        GitHubRestConfig(api_base_url="http://github.example.com")
    state, _ = _state(rsa_pem)
    api, _, logger = _rest_api(state, rsa_pem)
    token = api.issue_installation_token(1, "org/sample")
    api.get_branch_head("org/sample", "main", token)
    logged = json.dumps([fields for _, fields in logger.events], default=str, sort_keys=True)
    assert token.token not in logged
    assert rsa_pem.splitlines()[1] not in logged
    assert "Authorization" not in logged


class InMemoryStore:
    def __init__(self) -> None:
        self.records: dict[Any, PullRequestRecord] = {}
        self.events: list[PullRequestEventRecord] = []

    def create_uow(self) -> InMemoryStoreUnitOfWork:
        return InMemoryStoreUnitOfWork(self)


class InMemoryStoreUnitOfWork:
    def __init__(self, store: InMemoryStore) -> None:
        self._store = store

    def begin(self) -> None:
        return None

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None

    def get_by_idempotency_key(self, idempotency_key: str) -> PullRequestRecord | None:
        return next((r for r in self._store.records.values() if r.idempotency_key == idempotency_key), None)

    def get_by_natural_key(
        self,
        repository_full_name: str,
        source_branch: str,
        base_branch: str,
        commit_sha: str,
    ) -> PullRequestRecord | None:
        return next(
            (
                r
                for r in self._store.records.values()
                if r.repository_full_name == repository_full_name
                and r.source_branch == source_branch
                and r.base_branch == base_branch
                and r.commit_sha == commit_sha
            ),
            None,
        )

    def get_by_github_number(self, repository_full_name: str, number: int) -> PullRequestRecord | None:
        return next(
            (
                r
                for r in self._store.records.values()
                if r.repository_full_name == repository_full_name and r.github_pr_number == number
            ),
            None,
        )

    def insert(self, record: PullRequestRecord) -> None:
        self._store.records[record.id] = record

    def update(self, record: PullRequestRecord) -> None:
        self._store.records[record.id] = record

    def append_event(self, event: PullRequestEventRecord) -> None:
        self._store.events.append(event)


class InMemoryStoreFactory:
    def __init__(self, store: InMemoryStore) -> None:
        self._store = store

    def create(self) -> InMemoryStoreUnitOfWork:
        return self._store.create_uow()


class StaticTokenProvider:
    def __init__(self, clock: MutableClock) -> None:
        self._clock = clock
        self._token = InstallationToken(
            token="token-value",
            expires_at=clock.now() + timedelta(hours=1),
            installation_id=1,
            repository_full_name="org/sample",
        )

    def get_token(self, installation_id: int, repository_full_name: str) -> InstallationToken:
        del installation_id, repository_full_name
        return self._token


class FakeOutboundApi:
    def __init__(self, token_sha: str) -> None:
        self.branch_heads: dict[str, str] = {"main": "a" * 40}
        self.prs: list[RemotePullRequest] = []
        self.find_calls = 0
        self.create_calls = 0
        self.next_number = 1
        self.token_sha = token_sha
        self.raise_after_create: Exception | None = None

    def get_branch_head(self, repository_full_name: str, branch: str, token: InstallationToken) -> str | None:
        del repository_full_name, token
        return self.branch_heads.get(branch)

    def find_open_pull_request(
        self,
        repository_full_name: str,
        source_branch: str,
        base_branch: str,
        token: InstallationToken,
    ) -> RemotePullRequest | None:
        del repository_full_name, token
        self.find_calls += 1
        for pr in self.prs:
            if pr.source_branch == source_branch and pr.base_branch == base_branch and pr.state == "open":
                return pr
        return None

    def create_pull_request(
        self,
        repository_full_name: str,
        source_branch: str,
        base_branch: str,
        title: str,
        body: str,
        token: InstallationToken,
    ) -> RemotePullRequest:
        del repository_full_name, body, token
        self.create_calls += 1
        pr = RemotePullRequest(
            github_pr_id=9000 + self.next_number,
            number=self.next_number,
            html_url=f"https://github.com/org/sample/pull/{self.next_number}",
            state="open",
            source_branch=source_branch,
            base_branch=base_branch,
            head_sha=self.branch_heads[source_branch],
            title=title,
        )
        self.next_number += 1
        self.prs.append(pr)
        if self.raise_after_create is not None:
            raise self.raise_after_create
        return pr


class FakePusher:
    def __init__(self, api: FakeOutboundApi, workspace_path: Path) -> None:
        self._api = api
        self._workspace_path = workspace_path
        self.calls: list[dict[str, Any]] = []

    def push(
        self,
        *,
        workspace_path: Path,
        remote_url: str,
        branch: str,
        commit_sha: str,
        token: InstallationToken,
    ) -> None:
        del token
        assert workspace_path == self._workspace_path
        self.calls.append({"remote_url": remote_url, "branch": branch, "commit_sha": commit_sha})
        self._api.branch_heads[branch] = commit_sha


def _service(
    tmp_path: Path,
    *,
    repo: RegisteredRepository | None = None,
) -> tuple[GitHubOutboundService, FakeOutboundApi, FakePusher, InMemoryStore, MutableClock]:
    clock = _clock()
    api = FakeOutboundApi("c" * 40)
    workspace = tmp_path / "workspace"
    workspace.mkdir(exist_ok=True)
    pusher = FakePusher(api, workspace)
    store = InMemoryStore()
    target_repo = repo or RegisteredRepository(
        repository_id=RepositoryId(101),
        installation_id=InstallationId(1),
        full_name="org/sample",
        default_branch="main",
        activation_label=LabelName("specflow"),
        active=True,
        policy_version="mvp-5-github@v1",
        push_remote_url="/tmp/remote.git",
        pr_enabled=True,
    )

    class Registry:
        def find_by_repository_id(self, repository_id: int) -> RegisteredRepository | None:
            return target_repo if repository_id == target_repo.repository_id.value else None

    service = GitHubOutboundService(
        registry=Registry(),
        api=api,
        token_provider=StaticTokenProvider(clock),
        pusher=pusher,
        uow_factory=InMemoryStoreFactory(store),
        clock=clock,
        id_generator=Uuid4Generator(),
    )
    return service, api, pusher, store, clock


def _command(tmp_path: Path, *, workflow_id: Any = None, commit_sha: str = "c" * 40) -> EnsurePullRequestCommand:
    run_id = workflow_id or uuid4()
    return EnsurePullRequestCommand(
        workflow_run_id=run_id,
        workflow_step_id=uuid4(),
        attempt=1,
        repository_id=101,
        title="SpecFlow change",
        body="Body from SDD artifacts",
        source_branch=f"specflow/{run_id}",
        base_branch="main",
        commit_sha=commit_sha,
        proposal_hash="sha256:" + "d" * 64,
        idempotency_key=f"pr:{run_id}:{commit_sha}:{'d' * 64}",
        workspace_path=tmp_path / "workspace",
    )


def test_outbound_service_pushes_once_persists_pr_and_replays_idempotently(tmp_path: Path) -> None:
    service, api, pusher, store, _ = _service(tmp_path)
    command = _command(tmp_path)
    result = service.ensure_pull_request(command)
    assert result.created is True and result.branch_pushed is True
    assert result.record.state == "OPEN"
    assert result.record.github_pr_number == 1
    assert result.record.github_url == "https://github.com/org/sample/pull/1"
    assert len(pusher.calls) == 1
    assert pusher.calls[0]["branch"] == command.source_branch
    assert api.branch_heads[command.source_branch] == command.commit_sha
    assert api.create_calls == 1
    events = [event.event_type for event in store.events]
    assert events[0] == "pr_attempt" and "pr_created" in events

    replay = service.ensure_pull_request(command)
    assert replay.created is False
    assert replay.record.id == result.record.id
    assert api.create_calls == 1
    assert len(pusher.calls) == 1
    assert api.find_calls == 1  # aucune nouvelle recherche distante nécessaire pour un OPEN local


def test_outbound_service_reconciles_remote_pr_after_ambiguous_create_and_never_duplicates(tmp_path: Path) -> None:
    service, api, pusher, store, _ = _service(tmp_path)
    api.raise_after_create = GitHubTransientError("lost response", error_code="GITHUB_TIMEOUT")
    command = _command(tmp_path)
    with pytest.raises(GitHubTransientError):
        service.ensure_pull_request(command)
    pending = [record for record in store.records.values()]
    assert len(pending) == 1
    assert pending[0].state == "PENDING"
    assert pending[0].last_error_code == "GITHUB_TIMEOUT"
    assert len(api.prs) == 1

    api.raise_after_create = None
    reconciled = service.ensure_pull_request(command)
    assert reconciled.created is False
    assert reconciled.reconciled is True
    assert reconciled.record.state == "OPEN"
    assert reconciled.record.github_pr_number == 1
    assert len(api.prs) == 1
    assert api.create_calls == 1
    assert len(pusher.calls) == 1
    assert any(event.event_type == "pr_reconciled" for event in store.events)


def test_outbound_service_adopts_existing_remote_pr_and_skips_push_when_branch_matches(tmp_path: Path) -> None:
    service, api, pusher, store, _ = _service(tmp_path)
    command = _command(tmp_path)
    api.branch_heads[command.source_branch] = command.commit_sha
    remote = RemotePullRequest(
        github_pr_id=777,
        number=12,
        html_url="https://github.com/org/sample/pull/12",
        state="open",
        source_branch=command.source_branch,
        base_branch="main",
        head_sha=command.commit_sha,
        title=command.title,
    )
    api.prs.append(remote)
    result = service.ensure_pull_request(command)
    assert result.created is False
    assert result.reconciled is True
    assert result.branch_pushed is False
    assert pusher.calls == []
    assert api.create_calls == 0
    assert result.record.github_pr_number == 12
    assert len(store.records) == 1


def test_outbound_service_refuses_protected_diverged_or_unauthorized_operations(tmp_path: Path) -> None:
    service, api, pusher, store, _ = _service(tmp_path)
    command = _command(tmp_path)
    api.branch_heads[command.source_branch] = "e" * 40
    with pytest.raises(GitHubBranchError) as excinfo:
        service.ensure_pull_request(command)
    assert excinfo.value.error_code == "GITHUB_REMOTE_BRANCH_DIVERGED"
    assert pusher.calls == []
    assert api.create_calls == 0

    service_unknown, _, _, _, _ = _service(
        tmp_path,
        repo=RegisteredRepository(
            repository_id=RepositoryId(102),
            installation_id=InstallationId(1),
            full_name="org/other",
            default_branch="main",
            activation_label=LabelName("specflow"),
            active=True,
            policy_version="mvp-5-github@v1",
            pr_enabled=False,
        ),
    )
    with pytest.raises(GitHubRepositoryNotAllowedError):
        service_unknown.ensure_pull_request(command)

    service_disabled, _, _, _, _ = _service(
        tmp_path,
        repo=RegisteredRepository(
            repository_id=RepositoryId(101),
            installation_id=InstallationId(1),
            full_name="org/sample",
            default_branch="main",
            activation_label=LabelName("specflow"),
            active=True,
            policy_version="mvp-5-github@v1",
            pr_enabled=False,
        ),
    )
    with pytest.raises(GitHubRepositoryNotAllowedError) as disabled_exc:
        service_disabled.ensure_pull_request(command)
    assert disabled_exc.value.error_code == "GITHUB_PR_DISABLED"

    with pytest.raises(GitHubValidationError) as base_exc:
        service.ensure_pull_request(
            EnsurePullRequestCommand(
                workflow_run_id=command.workflow_run_id,
                workflow_step_id=command.workflow_step_id,
                attempt=1,
                repository_id=101,
                title=command.title,
                body=command.body,
                source_branch=command.source_branch,
                base_branch="release",
                commit_sha=command.commit_sha,
                proposal_hash=command.proposal_hash,
                idempotency_key=command.idempotency_key + "-base",
                workspace_path=command.workspace_path,
            )
        )
    assert base_exc.value.error_code == "GITHUB_BASE_BRANCH_MISMATCH"


def test_github_branch_publisher_rejects_invalid_remote_and_protected_branch(tmp_path: Path) -> None:
    from specflow.github_integration.adapters.outbound.github.push import CliGitBranchPublisher

    publisher = CliGitBranchPublisher()
    token = InstallationToken(
        token="token-value",
        expires_at=datetime(2099, 1, 1, tzinfo=UTC),
        installation_id=1,
        repository_full_name="org/sample",
    )
    with pytest.raises(GitHubOutboundConfigurationError):
        publisher.push(
            workspace_path=tmp_path,
            remote_url="relative/path",
            branch="specflow/x",
            commit_sha="c" * 40,
            token=token,
        )
    with pytest.raises(InvalidValueError):
        publisher.push(
            workspace_path=tmp_path,
            remote_url="/tmp/remote.git",
            branch="main",
            commit_sha="c" * 40,
            token=token,
        )
    publisher.close()
