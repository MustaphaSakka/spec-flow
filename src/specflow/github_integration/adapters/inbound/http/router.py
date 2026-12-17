from __future__ import annotations

import re
from uuid import uuid4

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ....application.dto import RawWebhookRequest, ResultOutcome
from ....application.errors import InvalidSignatureError, MalformedWebhookError
from ....application.ports.inbound import ReceiveGitHubWebhook
from .schemas import WebhookAcceptedResponse, WebhookErrorResponse

_TRACEPARENT_RE = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")


def build_webhook_router(use_case: ReceiveGitHubWebhook, *, max_body_bytes: int) -> APIRouter:
    """Adaptateur HTTP mince : transport, limites, mapping des résultats/erreurs. Aucune logique métier."""
    if max_body_bytes <= 0:
        raise ValueError("max_body_bytes must be positive")
    router = APIRouter()

    @router.post("/webhooks/github", status_code=202)
    async def receive_github_webhook(request: Request) -> JSONResponse:  # noqa: ANN202 (async route testable)
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                declared_length = int(content_length)
            except ValueError:
                return _error_response(400, "invalid_request")
            if declared_length < 0:
                return _error_response(400, "invalid_request")
            if declared_length > max_body_bytes:
                return _error_response(413, "payload_too_large")

        content_type = request.headers.get("content-type")
        media_type = content_type.split(";", 1)[0].strip().lower() if content_type else ""
        if media_type != "application/json":
            return _error_response(415, "unsupported_media_type")

        raw_body = await request.body()
        if len(raw_body) > max_body_bytes:
            return _error_response(413, "payload_too_large")

        trace_id = _parse_traceparent(request.headers.get("traceparent"))
        correlation_id = trace_id or str(uuid4())
        raw_request = RawWebhookRequest(
            raw_body=raw_body,
            signature=request.headers.get("x-hub-signature-256"),
            event_type=request.headers.get("x-github-event"),
            delivery_id=request.headers.get("x-github-delivery"),
            target_type=request.headers.get("x-github-hook-installation-target-type"),
            target_id=request.headers.get("x-github-hook-installation-target-id"),
            correlation_id=correlation_id,
            trace_id=trace_id,
        )
        try:
            result = await run_in_threadpool(use_case.execute, raw_request)
        except InvalidSignatureError:
            return _error_response(401, "unauthorized")
        except MalformedWebhookError:
            return _error_response(400, "invalid_request")
        except Exception:
            return _error_response(500, "internal_error", correlation_id=correlation_id)

        if result.outcome is ResultOutcome.REJECTED:
            return _error_response(403, "forbidden")

        body = WebhookAcceptedResponse.model_validate(
            {
                "outcome": result.outcome.value,
                "intakeId": str(result.intake_id) if result.intake_id is not None else None,
                "reasonCode": result.reason_code,
            }
        )
        return JSONResponse(status_code=202, content=body.model_dump(by_alias=True, exclude_none=True))

    return router


def _parse_traceparent(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    match = _TRACEPARENT_RE.fullmatch(value)
    if match is None:
        return None
    trace_id = match.group(1)
    if trace_id == "0" * 32:
        return None
    return trace_id


def _error_response(status_code: int, error: str, *, correlation_id: str | None = None) -> JSONResponse:
    body = WebhookErrorResponse.model_validate({"error": error, "correlationId": correlation_id})
    return JSONResponse(status_code=status_code, content=body.model_dump(by_alias=True, exclude_none=True))
