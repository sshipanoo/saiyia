"""Unit tests for auth tokens and rate-limit keying (no DB / network)."""
from __future__ import annotations

import os
from typing import Optional

# Settings load at import time for some modules; use a safe secret.
os.environ.setdefault("SECRET_KEY", "unit-test-secret-key-32chars-min!!")
os.environ.setdefault("DEBUG", "true")
os.environ.setdefault("QUOTA_ENABLED", "false")

from app.security import (
    create_access_token,
    decode_token,
    generate_device_token,
    hash_device_token,
    is_device_token,
    verify_password,
    get_password_hash,
)
from app.ratelimit import _user_or_ip_key


class _FakeRequest:
    def __init__(self, authorization: Optional[str] = None, client_host: str = "1.2.3.4"):
        self.headers = {}
        if authorization:
            self.headers["authorization"] = authorization
        self.client = type("C", (), {"host": client_host})()


def test_password_roundtrip():
    h = get_password_hash("goodpassword1")
    assert verify_password("goodpassword1", h)
    assert not verify_password("wrongpassword1", h)


def test_jwt_roundtrip():
    token = create_access_token({"sub": "42", "tv": 0})
    payload = decode_token(token)
    assert payload is not None
    assert payload["sub"] == "42"
    assert payload["tv"] == 0
    assert "jti" in payload


def test_device_token_shape_and_hash():
    plain, th, hint = generate_device_token()
    assert is_device_token(plain)
    assert plain.startswith("saiyia_d_")
    assert hash_device_token(plain) == th
    assert len(hint) == 12
    assert not is_device_token("eyJhbGciOiJIUzI1NiJ9.fake.jwt")


def test_rate_limit_key_separates_device_and_jwt():
    jwt = create_access_token({"sub": "7", "tv": 0})
    plain, _, _ = generate_device_token()
    plain2, _, _ = generate_device_token()

    k_jwt = _user_or_ip_key(_FakeRequest(f"Bearer {jwt}"))
    k_d1 = _user_or_ip_key(_FakeRequest(f"Bearer {plain}"))
    k_d2 = _user_or_ip_key(_FakeRequest(f"Bearer {plain2}"))
    k_ip = _user_or_ip_key(_FakeRequest(None))

    assert k_jwt == "user:7"
    assert k_d1.startswith("device:")
    assert k_d2.startswith("device:")
    assert k_d1 != k_d2
    assert k_ip == "1.2.3.4"


def test_hmac_audio_sig_style():
    """Mirrors proxy._audio_sig without importing the full FastAPI stack (keeps unit tests light)."""
    import hashlib
    import hmac

    secret = b"unit-test-secret-key-32chars-min!!"

    def sig(audio_id: str, exp: int) -> str:
        return hmac.new(secret, f"{audio_id}:{exp}".encode(), hashlib.sha256).hexdigest()

    a = sig("abc.wav", 1700000000)
    b = sig("abc.wav", 1700000000)
    c = sig("abc.wav", 1700000001)
    assert a == b
    assert a != c
    assert len(a) == 64
