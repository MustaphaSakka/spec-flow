from __future__ import annotations

import hashlib
import hmac
import re

_SHA256_SIGNATURE_RE = re.compile(r"^sha256=([0-9a-f]{64})$")


class HmacSignatureVerifier:
    """Vérifie `X-Hub-Signature-256` (HMAC-SHA256 du corps brut), temps constant, secret courant + précédent."""

    def __init__(self, current_secret: str, previous_secret: str | None = None) -> None:
        if not isinstance(current_secret, str) or not current_secret:
            raise ValueError("current webhook secret must be a non-empty string")
        if previous_secret is not None and (not isinstance(previous_secret, str) or not previous_secret):
            raise ValueError("previous webhook secret must be a non-empty string when provided")
        self._secrets: tuple[str, ...] = (
            (current_secret, previous_secret) if previous_secret is not None else (current_secret,)
        )

    def verify(self, signature: str | None, raw_body: bytes) -> bool:
        if not isinstance(signature, str):
            return False
        match = _SHA256_SIGNATURE_RE.fullmatch(signature)
        if match is None:
            return False
        provided = match.group(1)
        is_valid = False
        for secret in self._secrets:
            expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
            if hmac.compare_digest(expected, provided):
                is_valid = True
        return is_valid
