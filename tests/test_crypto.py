"""Unitarios de ``telegram_cli.crypto`` (cifrado del token, códigos, redacción)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from telegram_cli import config, crypto

# Token con la forma real de Telegram (<digits>:<sufijo>).
TOKEN = "123456789:AAFakeLocalBotTokenForTests_0123456789"


@pytest.fixture()
def paths(tmp_path: Path) -> config.Paths:
    return config.Paths(tmp_path / "home")


# ---------------------------------------------------------------------------
# base64
# ---------------------------------------------------------------------------
def test_b64_roundtrip() -> None:
    for data in (b"", b"\x00\x01\xff", b"texto con acentos", os.urandom(64)):
        assert crypto.b64d(crypto.b64e(data)) == data


def test_b64d_accepts_standard_and_unpadded() -> None:
    assert crypto.b64d("aG9sYQ==") == b"hola"
    assert crypto.b64d("aG9sYQ") == b"hola"  # sin padding
    assert crypto.b64d(b"aG9sYQ") == b"hola"  # type: ignore[arg-type]
    assert crypto.b64d("") == b""
    with pytest.raises(ValueError):
        crypto.b64d("a")  # base64 truncado/inválido


# ---------------------------------------------------------------------------
# Códigos y comparaciones
# ---------------------------------------------------------------------------
def test_random_code_shape() -> None:
    alphabet = set(crypto.CODE_ALPHABET)
    assert alphabet == set("ABCDEFGHJKMNPQRSTUVWXYZ23456789")
    codes = {crypto.random_code() for _ in range(40)}
    assert len(codes) == 40
    assert all(len(code) == 8 for code in codes)
    assert all(set(code) <= alphabet for code in codes)
    assert crypto.random_code(12) and len(crypto.random_code(12)) == 12
    assert len(crypto.random_code(1)) == 4  # mínimo
    assert len(crypto.random_code(100)) == 64  # máximo


def test_hash_code_normalizes_and_is_sha256() -> None:
    digest = crypto.hash_code(" abcd2345 ")
    assert digest == crypto.hash_code("ABCD2345")
    assert len(digest) == 64
    assert all(char in "0123456789abcdef" for char in digest)
    assert crypto.hash_code("ABCD2345") != crypto.hash_code("ABCD2346")


def test_constant_time_eq() -> None:
    assert crypto.constant_time_eq("secreto", "secreto") is True
    assert crypto.constant_time_eq("secreto", "secret0") is False
    assert crypto.constant_time_eq("", "") is True
    assert crypto.constant_time_eq(123, "123") is True  # coercion tolerante


def test_random_secret() -> None:
    secret = crypto.random_secret(16)
    assert len(secret) == 32
    assert secret != crypto.random_secret(16)
    assert all(char in "0123456789abcdef" for char in secret)


# ---------------------------------------------------------------------------
# Redacción
# ---------------------------------------------------------------------------
def test_redact_masks_tokens_and_codes() -> None:
    text = f"token={TOKEN} code=ABCD2345"
    redacted = crypto.redact(text)
    assert TOKEN not in redacted
    assert "AAFakeLocalBotTokenForTests" not in redacted
    assert "ABCD2345" not in redacted
    assert "***" in redacted
    assert redacted != ""


def test_redact_handles_none_and_plain_text() -> None:
    assert crypto.redact(None) is None
    plain = "mensaje normal sin secretos"
    assert crypto.redact(plain) == plain
    assert crypto.redact("hola 123456789:AAFakeTokenForTests_123456789012") == "hola 123456789:***"


def test_redact_masks_json_values_and_urls() -> None:
    payload = json.dumps({"token": "super-secreto", "secret": "otro", "ok": 1})
    redacted = crypto.redact(payload)
    assert "super-secreto" not in redacted
    assert "otro" not in redacted
    assert '"ok": 1' in redacted or '"ok":1' in redacted
    url = "http://127.0.0.1:5555/pair?secret=abc123&x=1"
    assert "abc123" not in crypto.redact(url)
    assert "secret=***" in crypto.redact(url)


def test_redact_does_not_eat_normal_upper_words() -> None:
    # Palabras normales de <=7 letras o con minúsculas no se tocan.
    assert crypto.redact("HOLA MUNDO") == "HOLA MUNDO"
    assert crypto.redact("TOKEN") == "TOKEN"
    assert crypto.redact("vinculación") == "vinculación"


def test_redact_deep() -> None:
    data = {"token": TOKEN, "items": [TOKEN, {"code": "ABCD2345"}], "n": 3}
    redacted = crypto.redact_deep(data)
    assert TOKEN not in json.dumps(redacted, ensure_ascii=False)
    assert "ABCD2345" not in json.dumps(redacted, ensure_ascii=False)
    assert redacted["n"] == 3
    assert isinstance(redacted["items"], list)
    assert crypto.redact_deep(7) == 7


# ---------------------------------------------------------------------------
# Clave local
# ---------------------------------------------------------------------------
def test_ensure_key_creates_and_reuses(paths: config.Paths) -> None:
    key = crypto.ensure_key(paths)
    assert isinstance(key, bytes) and len(key) == 32
    assert paths.key_file.is_file()
    assert crypto.ensure_key(paths) == key


def test_ensure_key_rejects_wrong_size(paths: config.Paths) -> None:
    paths.ensure()
    paths.key_file.write_bytes(b"corta")
    with pytest.raises(crypto.CryptoError):
        crypto.ensure_key(paths)


# ---------------------------------------------------------------------------
# Cifrado / descifrado
# ---------------------------------------------------------------------------
def test_encrypt_decrypt_roundtrip(paths: config.Paths) -> None:
    blob = crypto.encrypt_secret(paths, TOKEN)
    assert blob["v"] == 1
    assert blob["alg"] == "aes-256-gcm"
    assert blob["nonce"] and blob["data"]
    # El token NO viaja en claro en el blob.
    assert TOKEN not in json.dumps(blob)
    assert crypto.decrypt_secret(paths, blob) == TOKEN


def test_encrypt_uses_fresh_nonce(paths: config.Paths) -> None:
    first = crypto.encrypt_secret(paths, TOKEN)
    second = crypto.encrypt_secret(paths, TOKEN)
    assert first["nonce"] != second["nonce"]
    assert first["data"] != second["data"]
    assert crypto.decrypt_secret(paths, first) == TOKEN
    assert crypto.decrypt_secret(paths, second) == TOKEN


def test_decrypt_with_other_key_fails(tmp_path: Path) -> None:
    paths_a = config.Paths(tmp_path / "a")
    paths_b = config.Paths(tmp_path / "b")
    blob = crypto.encrypt_secret(paths_a, TOKEN)
    with pytest.raises(crypto.CryptoError):
        crypto.decrypt_secret(paths_b, blob)


def test_encrypt_empty_secret_fails(paths: config.Paths) -> None:
    with pytest.raises(crypto.CryptoError):
        crypto.encrypt_secret(paths, "")
    with pytest.raises(crypto.CryptoError):
        crypto.encrypt_secret(paths, None)  # type: ignore[arg-type]


def test_decrypt_corrupt_blobs_raise(paths: config.Paths) -> None:
    with pytest.raises(crypto.CryptoError):
        crypto.decrypt_secret(paths, None)
    with pytest.raises(crypto.CryptoError):
        crypto.decrypt_secret(paths, {})
    with pytest.raises(crypto.CryptoError):
        crypto.decrypt_secret(paths, {"alg": "aes-256-gcm", "data": "abc"})
    with pytest.raises(crypto.CryptoError):
        crypto.decrypt_secret(paths, {"alg": "aes-256-gcm", "nonce": "abc", "data": "abc"})
    with pytest.raises(crypto.CryptoError):
        crypto.decrypt_secret(paths, {"alg": "desconocido", "data": "abc"})
    with pytest.raises(crypto.CryptoError):
        crypto.decrypt_secret(paths, {"alg": "plain-b64", "data": "a"})


def test_plain_b64_fallback_roundtrip(paths: config.Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(crypto, "_crypto_checked", True)
    monkeypatch.setattr(crypto, "_crypto_backend", None)
    assert crypto.has_crypto_backend() is False
    blob = crypto.encrypt_secret(paths, TOKEN)
    assert blob["alg"] == "plain-b64"
    assert "nonce" not in blob
    assert crypto.b64d(blob["data"]).decode("utf-8") == TOKEN
    assert crypto.decrypt_secret(paths, blob) == TOKEN


def test_decrypt_plain_b64_blob_without_alg(paths: config.Paths) -> None:
    blob = {"v": 1, "data": crypto.b64e(b"otro-token")}
    assert crypto.decrypt_secret(paths, blob) == "otro-token"


def test_has_crypto_backend_type() -> None:
    assert isinstance(crypto.has_crypto_backend(), bool)


def test_aes_decrypt_requires_backend(paths: config.Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    blob = crypto.encrypt_secret(paths, TOKEN)
    monkeypatch.setattr(crypto, "_crypto_checked", True)
    monkeypatch.setattr(crypto, "_crypto_backend", None)
    with pytest.raises(crypto.CryptoError):
        crypto.decrypt_secret(paths, blob)
