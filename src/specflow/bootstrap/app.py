from __future__ import annotations

from fastapi import FastAPI

from ..github_integration.adapters.inbound.http.router import build_webhook_router
from ..github_integration.application.ports.inbound import ReceiveGitHubWebhook
from .config import Settings
from .container import build_use_case


def create_app(use_case: ReceiveGitHubWebhook, *, max_body_bytes: int = 1_048_576) -> FastAPI:
    app = FastAPI(title="SpecFlow", version="0.1.0")
    app.include_router(build_webhook_router(use_case, max_body_bytes=max_body_bytes))
    return app


def build_app(settings: Settings) -> FastAPI:
    return create_app(build_use_case(settings), max_body_bytes=settings.webhook_max_body_bytes)
