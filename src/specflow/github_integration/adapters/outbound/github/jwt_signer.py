from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime

from ....domain.errors import GitHubAuthError, GitHubOutboundConfigurationError

_SHA256_DIGEST_INFO_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _read_tlv(data: bytes, offset: int) -> tuple[int, bytes, int]:
    if offset >= len(data):
        raise ValueError("truncated ASN.1 element")
    tag = data[offset]
    offset += 1
    if offset >= len(data):
        raise ValueError("truncated ASN.1 length")
    length_byte = data[offset]
    offset += 1
    if length_byte < 0x80:
        length = length_byte
    else:
        count = length_byte & 0x7F
        if count == 0 or count > 4 or offset + count > len(data):
            raise ValueError("unsupported ASN.1 length")
        length = int.from_bytes(data[offset : offset + count], "big")
        offset += count
    end = offset + length
    if end > len(data):
        raise ValueError("truncated ASN.1 value")
    return tag, data[offset:end], end


def _read_sequence(data: bytes) -> list[tuple[int, bytes]]:
    tag, contents, end = _read_tlv(data, 0)
    if tag != 0x30 or end != len(data):
        raise ValueError("expected ASN.1 SEQUENCE")
    items: list[tuple[int, bytes]] = []
    offset = 0
    while offset < len(contents):
        item_tag, value, offset = _read_tlv(contents, offset)
        items.append((item_tag, value))
    return items


def _decode_der_integer(value: bytes) -> int:
    if not value:
        raise ValueError("empty ASN.1 integer")
    if value[0] & 0x80:
        raise ValueError("negative ASN.1 integer")
    return int.from_bytes(value, "big")


def _parse_pkcs1_rsa(der: bytes) -> tuple[int, int, int]:
    items = _read_sequence(der)
    if len(items) < 4 or any(tag != 0x02 for tag, _ in items[:4]):
        raise ValueError("not an RSA private key")
    version = _decode_der_integer(items[0][1])
    modulus = _decode_der_integer(items[1][1])
    public_exponent = _decode_der_integer(items[2][1])
    private_exponent = _decode_der_integer(items[3][1])
    if version != 0 or modulus <= 0 or public_exponent <= 1 or private_exponent <= 0:
        raise ValueError("invalid RSA private key parameters")
    if private_exponent >= modulus:
        raise ValueError("invalid RSA private exponent")
    return modulus, public_exponent, private_exponent


def _parse_der_private_key(der: bytes) -> tuple[int, int, int]:
    try:
        return _parse_pkcs1_rsa(der)
    except ValueError:
        pass
    items = _read_sequence(der)
    if len(items) < 3 or items[0][0] != 0x02 or items[1][0] != 0x30 or items[2][0] != 0x04:
        raise ValueError("unsupported private key format")
    return _parse_pkcs1_rsa(items[2][1])


def _decode_pem(pem: str) -> bytes:
    lines = [line.strip() for line in pem.replace("\\n", "\n").splitlines() if line.strip()]
    body: list[str] = []
    inside = False
    for line in lines:
        if line.startswith("-----BEGIN ") and line.endswith("PRIVATE KEY-----"):
            inside = True
            body = []
            continue
        if line.startswith("-----END ") and line.endswith("PRIVATE KEY-----"):
            inside = False
            break
        if inside:
            body.append(line)
    if not body:
        raise ValueError("no PEM private key block found")
    return base64.b64decode("".join(body), validate=True)


class Rs256JwtSigner:
    """Signe les JWT GitHub App (RS256) en Python standard, sans dépendance externe."""

    def __init__(self, *, app_id: int, private_key_pem: str) -> None:
        if isinstance(app_id, bool) or not isinstance(app_id, int) or app_id <= 0:
            raise GitHubOutboundConfigurationError(
                "GitHub App ID must be a positive integer",
                error_code="GITHUB_APP_ID_INVALID",
            )
        if not isinstance(private_key_pem, str) or not private_key_pem.strip():
            raise GitHubOutboundConfigurationError(
                "GitHub App private key is required",
                error_code="GITHUB_APP_PRIVATE_KEY_MISSING",
            )
        try:
            der = _decode_pem(private_key_pem)
            modulus, public_exponent, private_exponent = _parse_der_private_key(der)
        except Exception as exc:
            raise GitHubOutboundConfigurationError(
                "GitHub App private key could not be parsed",
                error_code="GITHUB_APP_PRIVATE_KEY_INVALID",
            ) from exc
        if modulus.bit_length() < 1024:
            raise GitHubOutboundConfigurationError(
                "GitHub App RSA key is too small",
                error_code="GITHUB_APP_PRIVATE_KEY_INVALID",
            )
        self._app_id = app_id
        self._n = modulus
        self._e = public_exponent
        self._d = private_exponent
        self._key_size = (modulus.bit_length() + 7) // 8

    def __repr__(self) -> str:
        return f"Rs256JwtSigner(app_id={self._app_id})"

    def create_jwt(self, now: datetime) -> str:
        issued_at = int(now.timestamp())
        header = {"alg": "RS256", "typ": "JWT"}
        payload = {"iat": issued_at - 60, "exp": issued_at + 540, "iss": self._app_id}
        header_part = _b64url(json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8"))
        payload_part = _b64url(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
        signing_input = f"{header_part}.{payload_part}".encode("ascii")
        digest = hashlib.sha256(signing_input).digest()
        t_len = len(_SHA256_DIGEST_INFO_PREFIX) + len(digest)
        padding_length = self._key_size - 3 - t_len
        if padding_length < 8:
            raise GitHubAuthError("RSA key is too small for SHA-256 signature", error_code="GITHUB_JWT_SIGNING_FAILED")
        encoded_message = b"\x00\x01" + (b"\xff" * padding_length) + b"\x00" + _SHA256_DIGEST_INFO_PREFIX + digest
        signature = pow(int.from_bytes(encoded_message, "big"), self._d, self._n).to_bytes(self._key_size, "big")
        return f"{header_part}.{payload_part}.{_b64url(signature)}"

    def verify_signature(self, message: bytes, signature: bytes) -> bool:
        """Vérification interne (tests) avec l'exposant public de la clé privée chargée."""
        if len(signature) != self._key_size:
            return False
        em = pow(int.from_bytes(signature, "big"), self._e, self._n).to_bytes(self._key_size, "big")
        expected = self._pkcs1_v15(message)
        return em == expected

    def _pkcs1_v15(self, message: bytes) -> bytes:
        digest = hashlib.sha256(message).digest()
        prefix = _SHA256_DIGEST_INFO_PREFIX
        padding_length = self._key_size - 3 - len(prefix) - len(digest)
        return b"\x00\x01" + (b"\xff" * padding_length) + b"\x00" + prefix + digest


def normalize_github_timestamp(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


__all__ = ["Rs256JwtSigner", "normalize_github_timestamp"]
