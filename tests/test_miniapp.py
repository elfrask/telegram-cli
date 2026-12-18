"""Pruebas unitarias de la mini app local (sin Telegram ni red externa)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

from telegram_cli import config, errors, miniapp, webform


@pytest.fixture()
def paths(tmp_path: Path) -> config.Paths:
    p = config.Paths(tmp_path / "home")
    p.ensure()
    return p


def _http(url: str, *, method: str = "GET", data: bytes | None = None, headers=None):
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers=headers or {},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")


def _start(
    paths: config.Paths,
    *,
    verification: bool = True,
    server_options: dict | None = None,
    **params,
):
    options = {"host": "127.0.0.1", "port": 0, "dns_provider": "none"}
    options.update(params)
    cfg, warnings = miniapp.prepare_setup(options, existing=None)
    server = miniapp.MiniAppServer(
        paths, cfg, verification=verification, **(server_options or {})
    )
    server.start()
    return server, cfg, warnings


def test_build_public_host_ipv4_and_ipv6() -> None:
    assert miniapp.build_public_host("2001:4860:4860:8888:8888:8888:8888:8888", "sslip.io") == (
        "2001-4860-4860-8888-8888-8888-8888-8888.sslip.io"
    )
    assert miniapp.build_public_host("2001:db8::1", "nip.io") == "2001-db8-0-0-0-0-0-1.nip.io"
    assert miniapp.build_public_host("1.2.3.4", "sslip.io") == "1-2-3-4.sslip.io"
    assert miniapp.build_public_host("2001:db8::1", "none") == "2001:db8::1"
    with pytest.raises(errors.UsageError):
        miniapp.build_public_host("1.2.3.4", "inventado")


def test_build_url_brackets_ipv6_and_omits_default_ports() -> None:
    assert miniapp.build_url("http", "::1", 80) == "http://[::1]"
    assert miniapp.build_url("http", "::1", 8787) == "http://[::1]:8787"
    assert miniapp.build_url("https", "2001:db8::1", 443) == "https://[2001:db8::1]"
    assert miniapp.build_url("http", "example.test", 80) == "http://example.test"


def test_prepare_setup_loopback_and_defaults(paths: config.Paths) -> None:
    cfg, warnings = miniapp.prepare_setup(
        {"host": "127.0.0.1", "port": 0, "dns_provider": "none"}, existing=None
    )
    assert cfg.available is False
    assert cfg.host == "127.0.0.1"
    assert cfg.bind_host == "127.0.0.1"
    assert cfg.public_host == "localhost"
    assert cfg.scheme == "http"
    assert cfg.port == 0
    assert cfg.public_url == "http://localhost"
    assert cfg.local_url == "http://127.0.0.1"
    assert isinstance(cfg.warnings, list)


def test_prepare_setup_requires_ipv6_when_no_host(monkeypatch) -> None:
    monkeypatch.setattr(miniapp, "detect_global_ipv6", lambda: None)
    with pytest.raises(miniapp.MiniAppError):
        miniapp.prepare_setup({}, existing=None)


def test_prepare_setup_tls_requires_both_files(paths: config.Paths) -> None:
    with pytest.raises(errors.UsageError):
        miniapp.prepare_setup(
            {"host": "127.0.0.1", "tls_cert": str(paths.root / "no.pem")},
            existing=None,
        )


def test_prepare_setup_auto_tls_requires_dns_hostname(paths: config.Paths) -> None:
    with pytest.raises(errors.UsageError):
        miniapp.prepare_setup(
            {
                "host": "127.0.0.1",
                "port": 0,
                "dns_provider": "none",
                "scheme": "https",
            },
            existing=None,
        )
    cfg, _warnings = miniapp.prepare_setup(
        {
            "host": "127.0.0.1",
            "port": 0,
            "public_host": "example.test",
            "scheme": "https",
            "auto_tls": True,
        },
        existing=None,
    )
    assert cfg.scheme == "https"
    assert cfg.tls_auto is True
    assert cfg.tls_cert is None and cfg.tls_key is None
    assert cfg.public_url == "https://example.test"
    assert "Let's Encrypt" in " ".join(cfg.warnings)


def test_stable_ipv6_is_preferred(monkeypatch) -> None:
    monkeypatch.setattr(
        miniapp,
        "_os_stable_ipv6_addresses",
        lambda: ["2001:4860:4860::8888"],
    )
    ordered = miniapp._prefer_stable_ipv6(
        ["2001:4860:4860::8844", "2001:4860:4860::8888"]
    )
    assert ordered[0] == "2001:4860:4860::8888"
    assert set(ordered) == {"2001:4860:4860::8844", "2001:4860:4860::8888"}


def test_acme_challenge_server_serves_token_locally() -> None:
    from telegram_cli import acme

    server = acme._ChallengeServer(0)
    server.set_token("token-123", "token-123.thumbprint")
    server.start()
    try:
        address = server._httpd.server_address[0] if server._httpd else "::"
        # El servidor enlaza wildcard IPv6 (dual-stack) o IPv4 según el SO.
        family = server._httpd.address_family if server._httpd else socket.AF_INET
        host = "127.0.0.1" if family == socket.AF_INET else "::1"
        base = f"http://[{host}]:{server.port}" if ":" in host else f"http://{host}:{server.port}"
        assert address in {"::", "0.0.0.0"}
        status, body = _http(
            base + "/.well-known/acme-challenge/token-123",
        )
        assert status == 200
        assert body == "token-123.thumbprint"
        status, _body = _http(base + "/.well-known/acme-challenge/otro")
        assert status == 404
    finally:
        server.stop()


def test_acme_jws_signature_is_valid() -> None:
    acme = pytest.importorskip("telegram_cli.acme")
    if not acme.has_acme():
        pytest.skip("cryptography no está disponible")
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric import utils as asym_utils

    key = ec.generate_private_key(ec.SECP256R1())
    jwk = acme._jwk_public(key.public_key())
    assert set(jwk) == {"crv", "kty", "x", "y"}
    data = b"protected.payload"
    raw = acme._jws_signature(key, data)
    assert len(raw) == 64
    r = int.from_bytes(raw[:32], "big")
    s = int.from_bytes(raw[32:], "big")
    key.public_key().verify(
        asym_utils.encode_dss_signature(r, s), data, ec.ECDSA(hashes.SHA256())
    )


TELEGRAM_TEST_TOKEN = "123456:AAFakeTelegramInitDataTestToken_0123456789"
TELEGRAM_TEST_OWNER = 424242


def _telegram_init_data(
    token: str = TELEGRAM_TEST_TOKEN,
    *,
    user_id: int = TELEGRAM_TEST_OWNER,
    auth_date: int | None = None,
    signature: str | None = "firma-de-prueba",
) -> str:
    fields: dict[str, str] = {
        "auth_date": str(int(time.time()) if auth_date is None else auth_date),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps(
            {"id": user_id, "first_name": "Owner", "username": "owner_test"},
            separators=(",", ":"),
        ),
    }
    if signature is not None:
        fields["signature"] = signature
    check = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret = hmac.new(b"WebAppData", token.encode("utf-8"), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode("utf-8"), hashlib.sha256).hexdigest()
    return urllib.parse.urlencode(fields)


def test_validate_telegram_init_data() -> None:
    valid = _telegram_init_data()
    info = miniapp.validate_telegram_init_data(
        valid,
        bot_token=TELEGRAM_TEST_TOKEN,
        owner_user_id=TELEGRAM_TEST_OWNER,
    )
    assert info["user_id"] == TELEGRAM_TEST_OWNER
    assert info["username"] == "owner_test"
    assert info["query_id"] == "AAHdF6IQAAAAAN0XohDhrOrc"

    with pytest.raises(miniapp.TelegramInitError) as exc_info:
        miniapp.validate_telegram_init_data(
            valid,
            bot_token="999:otro-token",
            owner_user_id=TELEGRAM_TEST_OWNER,
        )
    assert exc_info.value.http_status == 401
    assert "firma" in str(exc_info.value).lower()

    wrong_owner = _telegram_init_data(user_id=TELEGRAM_TEST_OWNER + 1)
    with pytest.raises(miniapp.TelegramInitError) as exc_info:
        miniapp.validate_telegram_init_data(
            wrong_owner,
            bot_token=TELEGRAM_TEST_TOKEN,
            owner_user_id=TELEGRAM_TEST_OWNER,
        )
    assert exc_info.value.http_status == 403

    expired = _telegram_init_data(auth_date=int(time.time()) - 7200)
    with pytest.raises(miniapp.TelegramInitError, match="expir"):
        miniapp.validate_telegram_init_data(
            expired,
            bot_token=TELEGRAM_TEST_TOKEN,
            owner_user_id=TELEGRAM_TEST_OWNER,
        )

    tampered = valid.replace("owner_test", "otro_user")
    with pytest.raises(miniapp.TelegramInitError, match="firma"):
        miniapp.validate_telegram_init_data(
            tampered,
            bot_token=TELEGRAM_TEST_TOKEN,
            owner_user_id=TELEGRAM_TEST_OWNER,
        )


def test_server_auto_init_from_telegram_endpoint_after_code_expiry(paths: config.Paths) -> None:
    server, cfg, _warnings = _start(
        paths,
        verification=True,
        server_options={
            "bot_token_provider": lambda: TELEGRAM_TEST_TOKEN,
            "owner_user_id": TELEGRAM_TEST_OWNER,
        },
    )
    try:
        assert server._verification is not None
        server._verification["expires_at"] = time.time() - 1.0
        # La pagina pendiente incluye el JS de auto-inicializacion.
        status, html = _http(cfg.local_url + "/")
        assert status == 200
        assert "telegram-init-status" in html
        assert "/api/telegram-init" in html
        assert server.verification_info()["expired"] is True

        bad = _telegram_init_data(user_id=TELEGRAM_TEST_OWNER + 1)
        status, body = _http(
            cfg.local_url + "/api/telegram-init",
            method="POST",
            data=json.dumps({"init_data": bad}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert status == 403, body
        assert miniapp.load_config(paths).available is False

        good = _telegram_init_data()
        status, body = _http(
            cfg.local_url + "/api/telegram-init",
            method="POST",
            data=json.dumps({"init_data": good}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert status == 200, body
        result = json.loads(body)
        assert result["ok"] is True
        assert result["available"] is True
        assert result["via"] == "telegram"
        assert miniapp.load_config(paths).available is True

        status, html = _http(cfg.local_url + "/")
        assert status == 200
        assert "Mini app asociada" in html
    finally:
        server.stop()


def test_server_auto_init_requires_token_provider(paths: config.Paths) -> None:
    server, cfg, _warnings = _start(paths, verification=True)
    try:
        status, body = _http(
            cfg.local_url + "/api/telegram-init",
            method="POST",
            data=json.dumps({"init_data": _telegram_init_data()}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert status == 503
        assert json.loads(body)["status"] == "telegram_unavailable"
        assert miniapp.load_config(paths).available is False
    finally:
        server.stop()


def test_pending_form_page_also_auto_initializes(paths: config.Paths) -> None:
    server, cfg, _warnings = _start(
        paths,
        verification=False,
        server_options={
            "bot_token_provider": lambda: TELEGRAM_TEST_TOKEN,
            "owner_user_id": TELEGRAM_TEST_OWNER,
        },
    )
    try:
        webform.deploy_form(
            paths,
            {
                "id": "autoinit-form",
                "spec": {
                    "name": "autoinit-form",
                    "title": "Formulario de prueba",
                    "fields": [
                        {
                            "id": "nombre",
                            "type": "text",
                            "label": "Nombre",
                            "required": True,
                        }
                    ],
                },
            },
            public_url=cfg.public_url,
            local_url=cfg.local_url,
        )
        form_url = cfg.local_url + "/form/autoinit-form"
        status, html = _http(form_url)
        assert status == 200
        assert "Formulario de prueba" in html
        assert "telegram-init-status" in html
        assert "/api/telegram-init" in html

        good = _telegram_init_data()
        status, body = _http(
            cfg.local_url + "/api/telegram-init",
            method="POST",
            data=json.dumps({"init_data": good}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert status == 200, body
        assert miniapp.load_config(paths).available is True
        status, html = _http(form_url)
        assert status == 200
        assert "Formulario de prueba" in html
        assert "telegram-init-status" not in html
    finally:
        server.stop()


def test_server_verification_flow_and_restart(paths: config.Paths) -> None:
    server, cfg, _warnings = _start(paths)
    try:
        assert server.started is True
        code = server.verification_code
        assert code and len(code) == 4 and code.isdigit()
        status, home = _http(cfg.local_url + "/")
        assert status == 200
        assert "verify-code" in home
        wrong = "0000" if code != "0000" else "1111"
        status, body = _http(
            cfg.local_url + "/api/verify",
            method="POST",
            data=json.dumps({"code": wrong}).encode(),
            headers={"Content-Type": "application/json"},
        )
        assert status == 401
        assert json.loads(body)["status"] == "invalid"
        status, body = _http(
            cfg.local_url + "/api/verify",
            method="POST",
            data=json.dumps({"code": code}).encode(),
            headers={"Content-Type": "application/json"},
        )
        assert status == 200
        assert json.loads(body)["verified"] is True
        assert miniapp.load_config(paths).available is True
        assert cfg.available is True
        status, home = _http(cfg.local_url + "/")
        assert "Mini app asociada" in home
        assert "verify-code" not in home
    finally:
        server.stop()
    # La configuracion verificada sobrevive a un reinicio del servidor.
    loaded = miniapp.load_config(paths)
    assert loaded.available is True
    restarted = miniapp.MiniAppServer(paths, loaded, verification=False)
    restarted.start()
    try:
        status, home = _http(loaded.local_url + "/")
        assert status == 200
        assert "Mini app asociada" in home
    finally:
        restarted.stop()


def test_server_verification_expires_and_locks(paths: config.Paths) -> None:
    server, cfg, _warnings = _start(
        paths, server_options={"verification_ttl": 600, "max_attempts": 2}
    )
    try:
        assert server._verification is not None
        server._verification["expires_at"] = time.time() - 1
        result = server.verify_code("1234")
        assert result["status"] == "expired"
        assert server.wait_verified(0.1) is False
    finally:
        server.stop()
    server2, cfg2, _warnings = _start(
        paths, server_options={"verification_ttl": 600, "max_attempts": 2}
    )
    try:
        code = server2.verification_code
        wrong = "0000" if code != "0000" else "1111"
        assert server2.verify_code(wrong)["status"] == "invalid"
        assert server2.verify_code(wrong)["status"] == "locked"
        assert server2.verify_code(code)["status"] == "locked"
    finally:
        server2.stop()


def test_http_form_routes_submit_and_admin(paths: config.Paths) -> None:
    server, cfg, _warnings = _start(paths)
    try:
        server.verify_code(server.verification_code)
        info = webform.deploy_form(
            paths,
            {
                "id": "httpdemo",
                "spec": {
                    "name": "httpdemo",
                    "title": "HTTP demo",
                    "description": "Una prueba **completa**",
                    "max_uses": 1,
                    "fields": [
                        {"id": "nombre", "type": "text", "required": True},
                        {
                            "id": "foto",
                            "type": "image",
                            "label": "Foto",
                            "max_mb": 1,
                        },
                    ],
                },
            },
            public_url=cfg.public_url,
            local_url=cfg.local_url,
        )
        base = cfg.local_url + "/form/httpdemo"
        status, page = _http(base)
        assert status == 200
        assert "form-bootstrap" in page
        assert "HTTP demo" in page
        status, raw = _http(base + "/json-form")
        assert status == 200
        assert json.loads(raw)["title"] == "HTTP demo"
        status, manifest = _http(base + "/manifest.json")
        assert status == 200
        assert json.loads(manifest)["id"] == "httpdemo"
        status, state = _http(base + "/state.json")
        assert status == 200
        assert json.loads(state)["available"] is True
        status, _body = _http(base + "/responses")
        assert status == 403
        token = webform.get_access_token(paths, "httpdemo")
        status, admin = _http(base + "/responses", headers={"X-TGC-Token": token})
        assert status == 200
        assert json.loads(admin)["count"] == 0
        data_uri = "data:image/png;base64," + base64.b64encode(b"png-data").decode()
        payload = {
            "submission_id": "http-resp-0001",
            "client_id": "client-1",
            "values": {
                "nombre": "Ana",
                "foto": [{"name": "foto.png", "type": "image/png", "data": data_uri}],
            },
        }
        status, body = _http(
            base + "/submit",
            method="POST",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        assert status == 201, body
        submitted = json.loads(body)
        assert submitted["response_id"] == "http-resp-0001"
        assert submitted["status"] == "completed"
        status, detail = _http(
            base + "/responses/http-resp-0001", headers={"X-TGC-Token": token}
        )
        assert status == 200
        detail_json = json.loads(detail)
        assert detail_json["values"]["nombre"] == "Ana"
        # La ruta de archivo expuesta por la respuesta es relativa al form.
        status, response_file = _http(
            base + "/responses/http-resp-0001/files/foto/"
            + detail_json["values"]["foto"][0]["path"].rsplit("/", 1)[-1],
            headers={"X-TGC-Token": token},
        )
        assert status == 200
        assert response_file == "png-data"
        # Segundo envio: el formulario de un uso ya esta completo.
        payload2 = dict(payload)
        payload2["submission_id"] = "http-resp-0002"
        status, body = _http(
            base + "/submit",
            method="POST",
            data=json.dumps(payload2).encode(),
            headers={"Content-Type": "application/json"},
        )
        assert status == 409
        # Reintento idempotente del primer envio: 201 sin consumir otro uso.
        status, body = _http(
            base + "/submit",
            method="POST",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        assert status == 201
        assert json.loads(body)["idempotent"] is True
        status, body = _http(
            base + "/state.json",
        )
        assert json.loads(body)["status"] == "completed"
    finally:
        server.stop()


def test_http_form_validation_response(paths: config.Paths) -> None:
    server, cfg, _warnings = _start(paths)
    try:
        server.verify_code(server.verification_code)
        webform.deploy_form(
            paths,
            {
                "id": "invalidhttp",
                "spec": {"fields": [{"id": "n", "type": "number", "required": True}]},
            },
            public_url=cfg.public_url,
        )
        status, body = _http(
            cfg.local_url + "/form/invalidhttp/submit",
            method="POST",
            data=json.dumps({"submission_id": "invalid-0001", "values": {"n": "abc"}}).encode(),
            headers={"Content-Type": "application/json"},
        )
        assert status == 422
        payload = json.loads(body)
        assert "n" in payload["errors"]
        assert payload["errors"]["n"]
    finally:
        server.stop()
