from __future__ import annotations

import base64
import json
import random
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote

import httpx

from specflow.agent_execution.application.cognitive_agents import build_untrusted_user_message
from specflow.agent_execution.application.contracts import AgentContext
from specflow.agent_execution.application.llm_contracts import LlmRequest
from specflow.agent_execution.application.prompts import PromptRegistry

_CONTEXT_RE = re.compile(r"<untrusted_context>\s*(\{.*?\})\s*</untrusted_context>", re.DOTALL)


# ------------------------------------------------------------------ RSA test key


def _is_probable_prime(n: int, rng: random.Random, rounds: int = 20) -> bool:
    if n < 2:
        return False
    small_primes = (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37, 41, 43, 47, 53, 59, 61, 67, 71)
    for prime in small_primes:
        if n == prime:
            return True
        if n % prime == 0:
            return False
    d = n - 1
    s = 0
    while d % 2 == 0:
        s += 1
        d //= 2
    for _ in range(rounds):
        a = rng.randrange(2, n - 2)
        x = pow(a, d, n)
        if x in (1, n - 1):
            continue
        for _ in range(s - 1):
            x = pow(x, 2, n)
            if x == n - 1:
                break
        else:
            return False
    return True


def _random_prime(bits: int, rng: random.Random) -> int:
    while True:
        candidate = rng.getrandbits(bits) | (1 << (bits - 1)) | 1
        if _is_probable_prime(candidate, rng):
            return candidate


def _der_length(length: int) -> bytes:
    if length < 0x80:
        return bytes([length])
    encoded = length.to_bytes((length.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(encoded)]) + encoded


def _der_integer(value: int) -> bytes:
    if value == 0:
        raw = b"\x00"
    else:
        raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
        if raw[0] & 0x80:
            raw = b"\x00" + raw
    return b"\x02" + _der_length(len(raw)) + raw


def _der_sequence(items: list[bytes]) -> bytes:
    body = b"".join(items)
    return b"\x30" + _der_length(len(body)) + body


def generate_rsa_key_pem(bits: int = 1024, *, seed: int = 424242) -> str:
    """Génère une clé RSA PKCS#1 de test à l'exécution (aucune clé privée dans le dépôt)."""
    rng = random.Random(seed)
    e = 65537
    half = bits // 2
    while True:
        p = _random_prime(half, rng)
        q = _random_prime(half, rng)
        if p == q:
            continue
        n = p * q
        if n.bit_length() != bits:
            continue
        phi = (p - 1) * (q - 1)
        if phi % e == 0:
            continue
        try:
            d = pow(e, -1, phi)
        except ValueError:
            continue
        dp = d % (p - 1)
        dq = d % (q - 1)
        q_inv = pow(q, -1, p)
        der = _der_sequence(
            [
                _der_integer(0),
                _der_integer(n),
                _der_integer(e),
                _der_integer(d),
                _der_integer(p),
                _der_integer(q),
                _der_integer(dp),
                _der_integer(dq),
                _der_integer(q_inv),
            ]
        )
        b64 = base64.b64encode(der).decode("ascii")
        lines = [b64[index : index + 64] for index in range(0, len(b64), 64)]
        return "-----BEGIN RSA PRIVATE KEY-----\n" + "\n".join(lines) + "\n-----END RSA PRIVATE KEY-----\n"


def parse_context(request: LlmRequest) -> dict[str, Any]:
    for message in request.messages:
        for match in _CONTEXT_RE.finditer(message.content):
            try:
                parsed = json.loads(match.group(1))
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                return parsed
    return {}


def untrusted_context_for(context: AgentContext) -> str:
    prompt = PromptRegistry.load_builtin().get(context.agent_name)
    return build_untrusted_user_message(context, prompt)


# ------------------------------------------------------------ fake GitHub server


def _git_output(*args: str) -> str | None:
    completed = subprocess.run(
        ["git", *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()


@dataclass
class FakeGitHubState:
    bare_repo: Path
    repository_full_name: str = "org/sample"
    installation_id: int = 1
    installation_token: str = "installation-token-for-tests"
    prs: dict[int, dict[str, Any]] = field(default_factory=dict)
    next_number: int = 1
    requests: list[tuple[str, str]] = field(default_factory=list)
    merge_calls: int = 0
    create_post_count: int = 0
    token_request_count: int = 0
    token_requests: list[dict[str, Any]] = field(default_factory=list)
    authorization_headers: list[str] = field(default_factory=list)
    fail_create_5xx_times: int = 0
    fail_create_after_store_times: int = 0
    fail_find_5xx_times: int = 0
    reject_token_once: bool = False

    @property
    def owner(self) -> str:
        return self.repository_full_name.split("/", 1)[0]

    @property
    def repo(self) -> str:
        return self.repository_full_name.split("/", 1)[1]

    def branch_sha(self, branch: str) -> str | None:
        return _git_output("--git-dir", str(self.bare_repo), "rev-parse", "--verify", f"refs/heads/{branch}")

    def _remote_pr(self, number: int, pr: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": pr["id"],
            "number": number,
            "html_url": pr["html_url"],
            "state": pr["state"],
            "title": pr["title"],
            "head": {"ref": pr["head_ref"], "sha": pr["head_sha"]},
            "base": {"ref": pr["base_ref"], "sha": pr["base_sha"]},
        }

    def create_pull_request(self, title: str, body: str, head: str, base: str) -> dict[str, Any]:
        pr = {
            "id": 5000 + self.next_number,
            "number": self.next_number,
            "html_url": f"https://github.com/{self.repository_full_name}/pull/{self.next_number}",
            "state": "open",
            "title": title,
            "body": body,
            "head_ref": head,
            "base_ref": base,
            "head_sha": self.branch_sha(head) or "",
            "base_sha": self.branch_sha(base) or "",
        }
        self.prs[self.next_number] = pr
        self.next_number += 1
        return pr

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        self.requests.append((method, path))
        if "/merge" in path:
            self.merge_calls += 1
            return httpx.Response(501, json={"message": "merge is not simulated"})
        auth = request.headers.get("authorization", "")
        self.authorization_headers.append(auth)
        token_path = f"/app/installations/{self.installation_id}/access_tokens"
        if method == "POST" and path == token_path:
            self.token_request_count += 1
            if self.reject_token_once:
                self.reject_token_once = False
                return httpx.Response(401, json={"message": "Bad credentials"})
            if not auth.startswith("Bearer ") or auth[7:].count(".") != 2:
                return httpx.Response(401, json={"message": "invalid app jwt"})
            body_json = json.loads(request.content.decode("utf-8")) if request.content else {}
            self.token_requests.append(body_json)
            return httpx.Response(
                201,
                json={
                    "token": self.installation_token,
                    "expires_at": "2099-01-01T00:00:00Z",
                },
            )
        if auth != f"Bearer {self.installation_token}":
            return httpx.Response(401, json={"message": "bad installation token"})
        prefix = f"/repos/{self.owner}/{self.repo}"
        if method == "GET" and path.startswith(prefix + "/git/ref/heads/"):
            branch = unquote(path[len(prefix + "/git/ref/heads/") :])
            sha = self.branch_sha(branch)
            if sha is None:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json={"ref": f"refs/heads/{branch}", "object": {"sha": sha}})
        if method == "GET" and path == prefix + "/pulls":
            if self.fail_find_5xx_times > 0:
                self.fail_find_5xx_times -= 1
                return httpx.Response(502, json={"message": "simulated 502"})
            query = parse_qs(request.url.query.decode("utf-8"))
            state = query.get("state", ["open"])[0]
            head_filter = query.get("head", [""])[0]
            base_filter = query.get("base", [""])[0]
            results: list[dict[str, Any]] = []
            for number, pr in sorted(self.prs.items()):
                if state and pr["state"] != state:
                    continue
                if head_filter and head_filter != f"{self.owner}:{pr['head_ref']}":
                    continue
                if base_filter and base_filter != pr["base_ref"]:
                    continue
                results.append(self._remote_pr(number, pr))
            return httpx.Response(200, json=results)
        if method == "POST" and path == prefix + "/pulls":
            self.create_post_count += 1
            if self.fail_create_5xx_times > 0:
                self.fail_create_5xx_times -= 1
                return httpx.Response(502, json={"message": "simulated 502"})
            payload = json.loads(request.content.decode("utf-8"))
            head = str(payload.get("head", ""))
            base = str(payload.get("base", ""))
            if any(
                pr["head_ref"] == head and pr["base_ref"] == base and pr["state"] == "open" for pr in self.prs.values()
            ):
                return httpx.Response(
                    422,
                    json={
                        "message": "Validation Failed",
                        "errors": [{"message": "A pull request already exists for this head and base"}],
                    },
                )
            pr = self.create_pull_request(str(payload.get("title", "")), str(payload.get("body", "")), head, base)
            if self.fail_create_after_store_times > 0:
                self.fail_create_after_store_times -= 1
                return httpx.Response(502, json={"message": "lost response after create"})
            return httpx.Response(201, json=self._remote_pr(pr["number"], pr))
        return httpx.Response(404, json={"message": "Not Found"})


def make_transport(state: FakeGitHubState) -> httpx.MockTransport:
    return httpx.MockTransport(state.handler)
