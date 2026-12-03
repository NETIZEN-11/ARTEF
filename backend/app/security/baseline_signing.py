import base64
import hashlib
import json
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from app.core.config import get_settings


def _canonical_payload(baseline: Any, items: list[Any]) -> bytes:
    payload = {
        "id": str(baseline.id),
        "suite_id": str(baseline.suite_id),
        "suite_version": baseline.suite_version,
        "run_id": str(baseline.run_id),
        "name": baseline.name,
        "description": baseline.description,
        "framework_version": baseline.framework_version,
        "model_versions": baseline.model_versions or {},
        "prompt_versions": baseline.prompt_versions or {},
        "approved_by": str(baseline.approved_by),
        "approved_at": baseline.approved_at.isoformat(),
        "items": [
            {
                "test_case_id": str(item.test_case_id),
                "verdict": item.verdict.value,
                "confidence": item.confidence,
                "evidence": item.evidence or [],
            }
            for item in sorted(items, key=lambda row: str(row.test_case_id))
        ],
    }
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _key_id(public_key: Ed25519PublicKey) -> str:
    raw_key = public_key.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return hashlib.sha256(raw_key).hexdigest()


def sign_baseline(baseline: Any, items: list[Any]) -> dict[str, str] | None:
    settings = get_settings()
    path = settings.BASELINE_SIGNING_PRIVATE_KEY_PATH
    if not path:
        if settings.is_production:
            raise RuntimeError("Baseline signing private key is not configured")
        return None
    with open(path, "rb") as key_file:
        private_key = serialization.load_pem_private_key(key_file.read(), password=None)
    if not isinstance(private_key, Ed25519PrivateKey):
        raise ValueError("Baseline signing key must be Ed25519")
    signature = private_key.sign(_canonical_payload(baseline, items))
    return {
        "signature": base64.b64encode(signature).decode("ascii"),
        "signature_algorithm": "Ed25519",
        "signature_key_id": _key_id(private_key.public_key()),
    }


def verify_baseline_signature(baseline: Any, items: list[Any]) -> bool:
    settings = get_settings()
    if (
        not baseline.signature
        or baseline.signature_algorithm != "Ed25519"
        or not settings.BASELINE_SIGNING_PUBLIC_KEY_PATH
    ):
        return False
    with open(settings.BASELINE_SIGNING_PUBLIC_KEY_PATH, "rb") as key_file:
        public_key = serialization.load_pem_public_key(key_file.read())
    if not isinstance(public_key, Ed25519PublicKey):
        raise ValueError("Baseline verification key must be Ed25519")
    if _key_id(public_key) != baseline.signature_key_id:
        return False
    try:
        public_key.verify(
            base64.b64decode(baseline.signature, validate=True),
            _canonical_payload(baseline, items),
        )
    except (InvalidSignature, ValueError, TypeError):
        return False
    return True
