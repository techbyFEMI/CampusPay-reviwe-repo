import hashlib
import hmac
import re
import time

from app.core.config import settings


_HEX_SHA512_RE = re.compile(r"^[0-9a-f]{128}$")
_TIMESTAMP_RE = re.compile(r"^[0-9]{1,12}$")


def verify_paystack_signature(
    raw_payload: bytes,
    signature_header: str | None,
    legacy_signature_header: str | None = None,
    *,
    now: int | None = None,
) -> bool:
    """Verify Paystack's timestamped signing-secret or legacy API-key HMAC.

    The modern ``Paystack-Signature`` takes precedence when present. Never
    downgrade to the legacy header after a malformed modern signature.
    """
    if not isinstance(raw_payload, bytes):
        return False

    # Keep direct callers of the original two-argument helper working. The
    # HTTP route passes legacy x-paystack-signature separately below.
    if (
        signature_header is not None
        and legacy_signature_header is None
        and _HEX_SHA512_RE.fullmatch(signature_header)
    ):
        legacy_signature_header = signature_header
        signature_header = None

    if signature_header is not None:
        timestamp = None
        signatures: list[str] = []
        for part in signature_header.split(","):
            key, separator, value = part.strip().partition("=")
            if not separator:
                continue
            if key == "t":
                if timestamp is not None or not _TIMESTAMP_RE.fullmatch(value):
                    return False
                timestamp = int(value)
            elif key == "v1":
                key_id, separator, digest = value.partition(":")
                if (
                    separator
                    and key_id.startswith("whk_")
                    and _HEX_SHA512_RE.fullmatch(digest)
                ):
                    signatures.append(digest)

        secrets = [
            secret
            for secret in (
                settings.PAYSTACK_WEBHOOK_SECRET,
                settings.PAYSTACK_WEBHOOK_SECRET_PREVIOUS,
            )
            if isinstance(secret, str) and secret
        ]
        current_time = int(time.time()) if now is None else now
        if (
            timestamp is None
            or abs(current_time - timestamp) > 300
            or not signatures
            or not secrets
        ):
            return False

        signed_payload = str(timestamp).encode() + b"." + raw_payload
        for secret in secrets:
            expected = hmac.new(
                secret.encode(), signed_payload, hashlib.sha512
            ).hexdigest()
            if any(hmac.compare_digest(expected, signature) for signature in signatures):
                return True
        return False

    secret = settings.PAYSTACK_SECRET_KEY
    if (
        not legacy_signature_header
        or not secret
        or not _HEX_SHA512_RE.fullmatch(legacy_signature_header)
    ):
        return False
    expected = hmac.new(secret.encode(), raw_payload, hashlib.sha512).hexdigest()
    return hmac.compare_digest(expected, legacy_signature_header)
