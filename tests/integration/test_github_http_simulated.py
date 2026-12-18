from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

from github_support import generate_rsa_key_pem
from specflow.github_integration.adapters.outbound.github.jwt_signer import Rs256JwtSigner
from specflow.github_integration.adapters.outbound.github.rest_client import GitHubRestApi, GitHubRestConfig


def test_github_rest_client_over_real_loopback_http_simulated_server() -> None:
    class FixedClock:
        def now(self) -> datetime:
            return datetime(2026, 12, 18, 15, 0, tzinfo=UTC)

    state: dict[str, object] = {
        "token_calls": 0,
        "create_calls": 0,
        "found": False,
        "authorization": [],
    }
    head_sha = "b" * 40

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return None

        def _send(self, status: int, payload: object) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            payload = json.loads(raw.decode("utf-8"))
            state["authorization"].append(self.headers.get("Authorization", ""))
            if path == "/app/installations/1/access_tokens":
                state["token_calls"] = int(state["token_calls"]) + 1
                assert payload["permissions"] == {
                    "metadata": "read",
                    "contents": "write",
                    "pull_requests": "write",
                }
                self._send(
                    201,
                    {"token": "loopback-token-value", "expires_at": "2099-01-01T00:00:00Z"},
                )
                return
            if path == "/repos/org/sample/pulls":
                state["create_calls"] = int(state["create_calls"]) + 1
                state["found"] = True
                self._send(
                    201,
                    {
                        "id": 7001,
                        "number": 3,
                        "html_url": "https://github.com/org/sample/pull/3",
                        "state": "open",
                        "title": str(payload["title"]),
                        "head": {"ref": payload["head"], "sha": head_sha},
                        "base": {"ref": payload["base"], "sha": "a" * 40},
                    },
                )
                return
            self._send(404, {"message": "Not Found"})

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            state["authorization"].append(self.headers.get("Authorization", ""))
            if parsed.path.startswith("/repos/org/sample/git/ref/heads/"):
                branch = unquote(parsed.path.rsplit("/", 1)[-1])
                if branch == "main":
                    self._send(200, {"object": {"sha": "a" * 40}})
                elif branch == "specflow/run-1":
                    self._send(200, {"object": {"sha": head_sha}})
                else:
                    self._send(404, {"message": "Not Found"})
                return
            if parsed.path == "/repos/org/sample/pulls":
                if state["found"]:
                    self._send(
                        200,
                        [
                            {
                                "id": 7001,
                                "number": 3,
                                "html_url": "https://github.com/org/sample/pull/3",
                                "state": "open",
                                "title": "SpecFlow change",
                                "head": {"ref": "specflow/run-1", "sha": head_sha},
                                "base": {"ref": "main", "sha": "a" * 40},
                            }
                        ],
                    )
                else:
                    self._send(200, [])
                return
            self._send(404, {"message": "Not Found"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        pem = generate_rsa_key_pem(1024, seed=13579)
        api = GitHubRestApi(
            config=GitHubRestConfig(api_base_url=f"http://127.0.0.1:{port}", timeout_seconds=5.0),
            app_jwt=Rs256JwtSigner(app_id=42, private_key_pem=pem),
            clock=FixedClock(),
        )
        token = api.issue_installation_token(1, "org/sample")
        assert token.token == "loopback-token-value"
        assert api.get_branch_head("org/sample", "main", token) == "a" * 40
        assert api.get_branch_head("org/sample", "specflow/run-1", token) == head_sha
        assert api.find_open_pull_request("org/sample", "specflow/run-1", "main", token) is None
        created = api.create_pull_request("org/sample", "specflow/run-1", "main", "SpecFlow change", "Body", token)
        assert created.number == 3
        found = api.find_open_pull_request("org/sample", "specflow/run-1", "main", token)
        assert found is not None and found.number == 3
        assert state["token_calls"] == 1
        assert state["create_calls"] == 1
        auth_values = list(state["authorization"])
        assert len(auth_values) == 6
        assert auth_values[0].startswith("Bearer ") and auth_values[0][7:].count(".") == 2
        assert auth_values[1:] == ["Bearer loopback-token-value"] * 5
    finally:
        server.shutdown()
        server.server_close()
