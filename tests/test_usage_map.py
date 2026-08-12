"""Sanity checks for quota mapping (no DB)."""
import os

os.environ.setdefault("SECRET_KEY", "unit-test-secret-key-32chars-min!!")
os.environ.setdefault("DEBUG", "true")

from app.usage import _QUOTA_MAP


def test_quota_map_covers_all_kinds():
    expected = {"chat", "tts_chars", "asr", "asr_bytes", "asr_stream"}
    assert set(_QUOTA_MAP.keys()) == expected
    for col, limit_attr, field in _QUOTA_MAP.values():
        assert col
        assert limit_attr.startswith("daily_")
        assert field
