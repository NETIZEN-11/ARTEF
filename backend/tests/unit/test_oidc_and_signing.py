import base64
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa
from fastapi import HTTPException
from jose import jwt

from app.api.v1.auth import (
    _decode_oidc_identity,
    _pkce_challenge,
    _validate_oidc_endpoint,
)
from app.domain.enums import Verdict
from app.models.baseline import Baseline, BaselineItem
from app.security.baseline_signing import sign_baseline, verify_baseline_signature


def _b64url_integer(value: int) -> str:
    encoded = value.to_bytes((value.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(encoded).rstrip(b"=").decode("ascii")


def test_pkce_challenge_and_oidc_endpoint_allowlist():
    assert _pkce_challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") == (
        "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    )
    assert _validate_oidc_endpoint(
        "https://issuer.example/.well-known/jwks",
        "https://issuer.example",
        production=True,
    )
    with pytest.raises(HTTPException, match="untrusted"):
        _validate_oidc_endpoint(
            "https://attacker.example/jwks",
            "https://issuer.example",
            production=True,
        )


@pytest.mark.asyncio
async def test_oidc_identity_requires_signed_id_token_and_matching_nonce():
    issuer = "https://issuer.example"
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    numbers = key.public_key().public_numbers()
    jwk = {
        "kty": "RSA",
        "kid": "oidc-test-key",
        "use": "sig",
        "n": _b64url_integer(numbers.n),
        "e": _b64url_integer(numbers.e),
    }
    token = jwt.encode(
        {
            "iss": issuer,
            "aud": "client-id",
            "exp": int(time.time()) + 300,
            "nonce": "expected-nonce",
            "sub": "provider-user",
            "email": "user@example.test",
            "email_verified": True,
        },
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
        algorithm="RS256",
        headers={"kid": "oidc-test-key"},
    )
    response = SimpleNamespace(
        json=lambda: {"keys": [jwk]},
        raise_for_status=lambda: None,
    )
    client = SimpleNamespace(get=AsyncMock(return_value=response))
    metadata = {"issuer": issuer, "jwks_uri": f"{issuer}/keys"}

    claims = await _decode_oidc_identity(token, "expected-nonce", metadata, "client-id", client)
    assert claims["sub"] == "provider-user"

    with pytest.raises(HTTPException) as error:
        await _decode_oidc_identity(token, "wrong-nonce", metadata, "client-id", client)
    assert error.value.status_code == 401


def test_baseline_signature_detects_mutation(tmp_path):
    private_key = ed25519.Ed25519PrivateKey.generate()
    public_key = private_key.public_key()
    private_path = tmp_path / "private.pem"
    public_path = tmp_path / "public.pem"
    private_path.write_bytes(
        private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    public_path.write_bytes(
        public_key.public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    settings = SimpleNamespace(
        BASELINE_SIGNING_PRIVATE_KEY_PATH=str(private_path),
        BASELINE_SIGNING_PUBLIC_KEY_PATH=str(public_path),
        is_production=False,
    )
    baseline = Baseline(
        id=str(uuid4()),
        suite_id=str(uuid4()),
        suite_version=1,
        run_id=str(uuid4()),
        name="signed",
        framework_version="1",
        model_versions={},
        prompt_versions={},
        approved_by=str(uuid4()),
        approved_at=datetime.now(UTC),
    )
    item = BaselineItem(
        id=str(uuid4()),
        baseline_id=baseline.id,
        test_case_id=str(uuid4()),
        verdict=Verdict.PASS,
        confidence=0.99,
        evidence=[{"source": "test", "text": "safe"}],
    )

    with patch("app.security.baseline_signing.get_settings", return_value=settings):
        for field, value in sign_baseline(baseline, [item]).items():
            setattr(baseline, field, value)
        assert verify_baseline_signature(baseline, [item]) is True
        item.evidence = [{"source": "test", "text": "changed"}]
        assert verify_baseline_signature(baseline, [item]) is False
