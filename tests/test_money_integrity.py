import hashlib
import hmac

from app.core.security_webhook import verify_paystack_signature
from app.models.models import wallets


def test_paystack_signature_verification(monkeypatch):
    signing_key = "sk_test_paystack-test-signing-value-2026"  # pragma: allowlist secret
    monkeypatch.setattr("app.core.config.settings.PAYSTACK_SECRET_KEY", signing_key)
    raw_payload = b'{"event":"charge.success","data":{"amount":5000}}'
    signature = hmac.new(signing_key.encode(), raw_payload, hashlib.sha512).hexdigest()

    assert verify_paystack_signature(raw_payload, signature)
    assert not verify_paystack_signature(raw_payload, "incorrect-signature")
    assert not verify_paystack_signature(raw_payload, None)


def test_paystack_timestamped_signature_verification(monkeypatch):
    signing_key = "whsec_paystack-test-webhook-signing-value"  # pragma: allowlist secret
    raw_payload = b'{"event":"charge.success","data":{"amount":5000}}'
    timestamp = 1_794_500_000
    signed_payload = str(timestamp).encode() + b"." + raw_payload
    signature = hmac.new(signing_key.encode(), signed_payload, hashlib.sha512).hexdigest()
    monkeypatch.setattr("app.core.config.settings.PAYSTACK_WEBHOOK_SECRET", signing_key)
    monkeypatch.setattr("app.core.config.settings.PAYSTACK_WEBHOOK_SECRET_PREVIOUS", None)

    assert verify_paystack_signature(
        raw_payload,
        f"t={timestamp},v1=whk_current:{signature}",
        now=timestamp,
    )
    assert not verify_paystack_signature(
        raw_payload,
        f"t={timestamp - 301},v1=whk_current:{signature}",
        now=timestamp,
    )
    assert verify_paystack_signature(
        raw_payload,
        f"t={timestamp},v1=whk_current:{signature}",
        legacy_signature_header="invalid",
        now=timestamp,
    )
    legacy_key = "sk_test_paystack-test-signing-value-2026"
    legacy_signature = hmac.new(
        legacy_key.encode(), raw_payload, hashlib.sha512
    ).hexdigest()
    assert not verify_paystack_signature(
        raw_payload,
        f"t=invalid,v1=whk_current:{signature}",
        legacy_signature_header=legacy_signature,
        now=timestamp,
    )


def test_paystack_timestamped_signature_accepts_rotation_overlap(monkeypatch):
    raw_payload = b'{"event":"transfer.success"}'
    timestamp = 1_794_500_000
    previous_secret = "whsec_previous-webhook-secret"  # pragma: allowlist secret
    digest = hmac.new(
        previous_secret.encode(),
        str(timestamp).encode() + b"." + raw_payload,
        hashlib.sha512,
    ).hexdigest()
    monkeypatch.setattr(
        "app.core.config.settings.PAYSTACK_WEBHOOK_SECRET", "whsec_current"
    )
    monkeypatch.setattr(
        "app.core.config.settings.PAYSTACK_WEBHOOK_SECRET_PREVIOUS", previous_secret
    )

    assert verify_paystack_signature(
        raw_payload,
        f"t={timestamp},v1=whk_previous:{digest}",
        now=timestamp,
    )


def test_wallet_stores_exact_integer_kobo():
    wallet = wallets(user_id="student-id", balance_kobo=15_050)

    assert isinstance(wallet.balance_kobo, int)
    assert wallet.balance_kobo == 15_050
