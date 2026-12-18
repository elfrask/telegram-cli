"""E2E de la mini app y ``tgc webform`` con Bot API falsa y HTTP local."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from conftest import CMD_TIMEOUT, wait_for
from e2e_helpers import baseline, wait_message


def _http(
    url: str,
    *,
    method: str = "GET",
    data: dict | None = None,
    token: str | None = None,
):
    headers: dict[str, str] = {}
    body = None
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["X-TGC-Token"] = token
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status, response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")


def _verify_start(setup: dict[str, Any]) -> None:
    status, body = _http(
        setup["local_url"] + "/api/verify",
        method="POST",
        data={"code": setup["code"]},
    )
    assert status == 200, body
    assert json.loads(body)["verified"] is True


def _telegram_init_data(token: str, user_id: int) -> str:
    fields = {
        "auth_date": str(int(time.time())),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps(
            {"id": user_id, "first_name": "Owner", "username": "owner_test"},
            separators=(",", ":"),
        ),
    }
    check = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret = hmac.new(b"WebAppData", token.encode("utf-8"), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode("utf-8"), hashlib.sha256).hexdigest()
    return urllib.parse.urlencode(fields)


@pytest.fixture(scope="module")
def mini_env(shared_linked, shared_fake):
    """Home compartido con la mini app ya asociada y verificada."""
    ctx = shared_linked
    result = ctx.run(
        "setup-app",
        "--host",
        "127.0.0.1",
        "--port",
        "0",
        "--dns-provider",
        "none",
        "--json",
        timeout=CMD_TIMEOUT,
    )
    assert result.code == 0, f"setup-app falló:\n{result.stdout}\n{result.stderr}"
    setup = result.json()
    assert setup["ok"] is True
    assert setup["available"] is False
    assert setup["already_available"] is False
    assert len(setup["code"]) == 4 and setup["code"].isdigit()
    assert setup["url"].startswith("http://")
    assert setup["local_url"].startswith("http://127.0.0.1:")
    _verify_start(setup)
    status = ctx.run("status", "--json", timeout=CMD_TIMEOUT)
    assert status.code == 0, status.stderr
    status_payload = status.json()
    assert status_payload["app"]["available"] is True
    assert status_payload["app"]["server_running"] is True
    assert status_payload["app"]["url"] == setup["url"]
    return {
        "ctx": ctx,
        "fake": shared_fake,
        "setup": setup,
        "local_url": setup["local_url"],
    }


def _deploy_cli(ctx, *args: str) -> dict[str, Any]:
    result = ctx.run("webform", *args, "--json", timeout=CMD_TIMEOUT)
    assert result.code == 0, f"webform falló:\n{result.stdout}\n{result.stderr}"
    return result.json()


def test_setup_app_reports_available_and_is_idempotent(mini_env) -> None:
    ctx = mini_env["ctx"]
    result = ctx.run("status", "--json", timeout=CMD_TIMEOUT)
    payload = result.json()
    assert payload["ok"] is True
    app = payload["app"]
    assert app["configured"] is True
    assert app["available"] is True
    assert app["usable"] is True
    assert app["host"] == "127.0.0.1"
    assert app["scheme"] == "http"
    assert app["dns_provider"] == "none"
    assert app["server_running"] is True
    assert "Mini app" in ctx.run("status", timeout=CMD_TIMEOUT).stdout
    again = ctx.run("setup-app", "--json", timeout=CMD_TIMEOUT)
    assert again.code == 0, again.stderr
    data = again.json()
    assert data["already_available"] is True
    assert data["available"] is True
    assert "code" not in data
    # Si se piden flags de configuración se exige volver a verificar. No se usa
    # en este test para no alterar el estado compartido del módulo.


def test_webform_creates_sends_chat_and_serves_routes(mini_env, tmp_path) -> None:
    ctx = mini_env["ctx"]
    local = mini_env["local_url"]
    fake = mini_env["fake"]
    nombre = json.dumps(
        {"id": "nombre", "type": "text", "label": "Nombre", "required": True}
    )
    temas = json.dumps(
        {
            "id": "temas",
            "type": "multiselect",
            "label": "Temas",
            "options": ["A", "B"],
        }
    )
    foto = json.dumps({"id": "foto", "type": "image", "label": "Foto", "max_mb": 1})
    image_file = tmp_path / "panel-e2e.png"
    image_file.write_bytes(b"panel-e2e")
    since = baseline(fake)
    payload = _deploy_cli(
        ctx,
        "--id",
        "e2e-contacto",
        "--title",
        "Contacto E2E",
        "--description",
        "**Contanos** cómo te fue.",
        "--legend",
        "Tus datos se guardan en esta máquina.",
        "--markdown",
        "## Instrucciones\n\nRespondé con calma.",
        "--image",
        str(image_file),
        "--field",
        nombre,
        "--field",
        temas,
        "--field",
        foto,
    )
    assert payload["ok"] is True
    assert payload["form_id"] == "e2e-contacto"
    assert payload["url"].endswith("/form/e2e-contacto")
    assert payload["message_ids"]
    assert payload["sent"] is True
    assert payload["webapp_button"] is False  # enlace HTTP
    form_dir = ctx.home / "form" / "e2e-contacto"
    assert (form_dir / "json-form").is_file()
    manifest = json.loads((form_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"] == 1
    assert manifest["id"] == "e2e-contacto"
    assert manifest["name"] == "e2e-contacto"
    state = json.loads((form_dir / "state.json").read_text(encoding="utf-8"))
    assert state["available"] is True
    assert state["max_uses"] == 1
    assert state["uses_remaining"] == 1
    assert state["cancelled"] is False

    sent = wait_message(fake, payload["url"], since=since, timeout=20)
    markup = sent.get("markup") or {}
    buttons = [
        button
        for row in markup.get("inline_keyboard", [])
        for button in row
    ]
    assert any(button.get("url") == payload["url"] for button in buttons)
    assert all("web_app" not in button for button in buttons)
    assert "Contacto E2E" in sent["text"]

    base = local + "/form/e2e-contacto"
    status, page = _http(base)
    assert status == 200
    assert "form-bootstrap" in page
    assert "Contacto E2E" in page
    assert "/form/e2e-contacto/assets/panel-e2e.png" in page
    assert (form_dir / "assets" / "panel-e2e.png").read_bytes() == b"panel-e2e"
    status, raw = _http(base + "/json-form")
    assert status == 200
    spec = json.loads(raw)
    fields = {field["id"]: field for field in spec["fields"]}
    assert fields["nombre"]["type"] == "text"
    assert fields["temas"]["type"] == "multiselect"
    assert fields["foto"]["type"] == "image"
    assert json.loads((_http(base + "/manifest.json")[1]))["id"] == "e2e-contacto"
    assert json.loads((_http(base + "/state.json")[1]))["available"] is True
    status, _body = _http(base + "/responses")
    assert status == 403
    info = webform_info(ctx, "e2e-contacto")
    status, admin = _http(base + "/responses", token=info)
    assert status == 200
    assert json.loads(admin)["count"] == 0

    data_uri = "data:image/png;base64," + base64.b64encode(b"png-e2e").decode()
    submission = {
        "submission_id": "e2e-contacto-0001",
        "client_id": "browser-e2e",
        "values": {
            "nombre": "Ana",
            "temas": ["A"],
            "foto": [{"name": "foto.png", "type": "image/png", "data": data_uri}],
        },
    }
    status, body = _http(base + "/submit", method="POST", data=submission)
    assert status == 201, body
    submitted = json.loads(body)
    assert submitted["status"] == "completed"
    response_file = ctx.home / "form" / "e2e-contacto" / "responses" / "e2e-contacto-0001.json"
    assert response_file.is_file()
    assert json.loads((_http(base + "/state.json")[1]))["status"] == "completed"
    # Un segundo envio queda rechazado por ser de un solo uso.
    second = dict(submission, submission_id="e2e-contacto-0002")
    status, body = _http(base + "/submit", method="POST", data=second)
    assert status == 409, body


def webform_info(ctx: Any, form_id: str) -> str:
    """Lee el token privado del formulario desde su access.json local."""
    info = json.loads((ctx.home / "form" / form_id / "access.json").read_text(encoding="utf-8"))
    return str(info["token"])


def test_webform_json_input_copy_and_all_field_types(mini_env, tmp_path) -> None:
    ctx = mini_env["ctx"]
    local = mini_env["local_url"]
    image = tmp_path / "logo.png"
    image.write_bytes(b"logo-e2e")
    spec = {
        "name": "e2e-json",
        "title": "JSON completo",
        "description": "Markdown **con** bloque.",
        "uses": 2,
        "content": [
            {"type": "markdown", "text": "## Bloque"},
            {"type": "image", "src": "asset://logo.png", "caption": "Logo"},
            {"type": "audio", "src": "https://example.test/sonido.mp3"},
        ],
        "fields": [
            {"id": "a", "type": "text", "label": "Texto"},
            {"id": "b", "type": "textarea", "label": "Textarea"},
            {"id": "c", "type": "number", "label": "Número"},
            {"id": "d", "type": "select", "label": "Selector", "options": ["x", "y"]},
            {"id": "e", "type": "multiselect", "label": "Multi", "options": ["m", "n"]},
            {"id": "f", "type": "file", "label": "Archivo"},
            {"id": "g", "type": "camera", "label": "Cámara", "mode": "both"},
            {"id": "h", "type": "audio", "label": "Audio"},
            {"id": "i", "type": "motion", "label": "Movimiento"},
            {"id": "j", "type": "location", "label": "Ubicación"},
            {"id": "k", "type": "signature", "label": "Firma"},
            {"id": "l", "type": "rating", "label": "Estrellas"},
            {"id": "m", "type": "range", "label": "Rango"},
            {"id": "n", "type": "checkbox", "label": "Acepto"},
        ],
    }
    source = tmp_path / "form.json"
    raw_text = json.dumps(spec, ensure_ascii=False, indent=3) + "\n"
    source.write_text(raw_text, encoding="utf-8")
    payload = _deploy_cli(
        ctx,
        "--json-input",
        str(source),
        "--asset",
        str(image),
        "--id",
        "e2e-json",
    )
    assert payload["form_id"] == "e2e-json"
    assert payload["created"] is True
    stored = ctx.home / "form" / "e2e-json" / "json-form"
    assert stored.read_text(encoding="utf-8") == raw_text
    assert (ctx.home / "form" / "e2e-json" / "assets" / "logo.png").read_bytes() == b"logo-e2e"
    state = json.loads((ctx.home / "form" / "e2e-json" / "state.json").read_text(encoding="utf-8"))
    assert state["uses_remaining"] == 2
    status, page = _http(local + "/form/e2e-json")
    assert status == 200
    assert "form-bootstrap" in page
    assert "/form/e2e-json/assets/logo.png" in page
    # Reutilizar por id conserva el ciclo actual y reenvía el enlace al chat.
    reused = _deploy_cli(ctx, "--id", "e2e-json")
    assert reused["reused"] is True
    assert reused["reopened"] is False
    assert reused["state"]["uses_remaining"] == 2


def test_webform_json_input_inline_and_temp_cleanup(mini_env) -> None:
    ctx = mini_env["ctx"]
    spec = {
        "name": "inline-e2e",
        "title": "Inline E2E",
        "fields": [{"id": "a", "type": "text", "label": "A"}],
    }
    payload = _deploy_cli(
        ctx,
        "--json-input",
        json.dumps(spec, ensure_ascii=False),
        "--id",
        "e2e-inline",
    )
    assert payload["form_id"] == "e2e-inline"
    stored = json.loads(
        (ctx.home / "form" / "e2e-inline" / "json-form").read_text(encoding="utf-8")
    )
    assert stored == spec
    leftovers = list((ctx.home / "runtime").glob("webform-input-*"))
    assert leftovers == []


def test_webform_reuse_after_completion_cancel_and_reopen(mini_env) -> None:
    ctx = mini_env["ctx"]
    local = mini_env["local_url"]
    payload = _deploy_cli(
        ctx,
        "--id",
        "e2e-ciclo",
        "--title",
        "Ciclo",
        "--field",
        "nota:text:Nota",
    )
    assert payload["state"]["available"] is True
    base = local + "/form/e2e-ciclo"
    submission = {
        "submission_id": "e2e-ciclo-0001",
        "client_id": "browser-ciclo",
        "values": {"nota": "listo"},
    }
    status, body = _http(base + "/submit", method="POST", data=submission)
    assert status == 201, body
    assert json.loads(body)["status"] == "completed"
    status, closed = _http(base)
    assert status == 200
    assert "Formulario completado" in closed
    reopened = _deploy_cli(ctx, "--id", "e2e-ciclo")
    assert reopened["reused"] is True
    assert reopened["reopened"] is True
    assert reopened["uses_remaining"] == 1
    assert "message_ids" in reopened
    cancelled = _deploy_cli(ctx, "--id", "e2e-ciclo", "--cancel")
    assert cancelled["action"] == "cancel"
    state = json.loads((ctx.home / "form" / "e2e-ciclo" / "state.json").read_text(encoding="utf-8"))
    assert state["cancelled"] is True
    assert state["status"] == "cancelled"
    status, closed = _http(base)
    assert "Formulario cancelado" in closed
    reopened2 = _deploy_cli(ctx, "--id", "e2e-ciclo")
    assert reopened2["reopened"] is True
    assert reopened2["state"]["available"] is True
    assert (ctx.home / "form" / "e2e-ciclo" / "responses" / "e2e-ciclo-0001.json").is_file()


def test_mini_app_survives_daemon_restart(mini_env) -> None:
    ctx = mini_env["ctx"]
    local = mini_env["local_url"]
    result = ctx.run("server", "restart", "--json", timeout=90)
    assert result.code == 0, result.stderr
    assert result.json()["restarted"] is True

    def home_ok():
        status, page = _http(local + "/")
        return status == 200 and "Mini app asociada" in page

    wait_for(home_ok, timeout=20, message="la mini app no volvió tras reiniciar el daemon")
    status = ctx.run("status", "--json", timeout=CMD_TIMEOUT)
    assert status.code == 0, status.stderr
    app = status.json()["app"]
    assert app["available"] is True
    assert app["server_running"] is True
    assert app["url"] == mini_env["setup"]["url"]


def test_webform_requires_mini_app(linked) -> None:
    result = linked.run(
        "webform",
        "--title",
        "Sin app",
        "--field",
        "a:text:A",
        "--json",
        timeout=CMD_TIMEOUT,
    )
    assert result.code != 0
    output = (result.stdout + result.stderr).lower()
    assert "mini app" in output
    assert "setup-app" in output


def test_setup_app_https_loopback_requires_dns_host(linked) -> None:
    result = linked.run(
        "setup-app",
        "--https",
        "--host",
        "127.0.0.1",
        "--port",
        "0",
        "--dns-provider",
        "none",
        "--json",
        timeout=CMD_TIMEOUT,
    )
    assert result.code == 2, f"{result.stdout}\n{result.stderr}"
    output = (result.stdout + result.stderr).lower()
    assert "hostname dns" in output or "lets encrypt" in output or "let's encrypt" in output


def test_setup_app_auto_initializes_from_telegram(linked) -> None:
    result = linked.run(
        "setup-app",
        "--host",
        "127.0.0.1",
        "--port",
        "0",
        "--dns-provider",
        "none",
        "--json",
        timeout=CMD_TIMEOUT,
    )
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"
    setup = result.json()
    assert setup["available"] is False
    local_url = setup["local_url"]

    # Aunque el daemon se reinicie antes de abrir la app, el servidor sigue
    # disponible para inicializarse desde Telegram (el codigo temporal se pierde).
    restart = linked.run("server", "restart", "--json", timeout=90)
    assert restart.code == 0, restart.stderr

    def pending_page():
        status_code, page = _http(local_url + "/")
        return status_code == 200 and "telegram-init-status" in page

    wait_for(pending_page, timeout=20, message="el servidor de la mini app no volvió a abrir")

    wrong_owner = _telegram_init_data(linked.fake.token, linked.fake.owner_user_id + 1)
    status, body = _http(
        local_url + "/api/telegram-init",
        method="POST",
        data={"init_data": wrong_owner},
    )
    assert status == 403, body

    good = _telegram_init_data(linked.fake.token, linked.fake.owner_user_id)
    status, body = _http(
        local_url + "/api/telegram-init",
        method="POST",
        data={"init_data": good},
    )
    assert status == 200, body
    payload = json.loads(body)
    assert payload["available"] is True
    assert payload["via"] == "telegram"

    status_res = linked.run("status", "--json", timeout=CMD_TIMEOUT)
    assert status_res.code == 0, status_res.stderr
    app = status_res.json()["app"]
    assert app["available"] is True
    assert app["server_running"] is True
    assert app["url"] == setup["url"]


def test_setup_app_wait_and_state_after_daemon_shutdown(linked) -> None:
    process = linked.start(
        "setup-app",
        "--host",
        "127.0.0.1",
        "--port",
        "0",
        "--dns-provider",
        "none",
        "--wait",
        "--timeout",
        "30",
        "--json",
    )
    try:
        match = process.wait_for_output(
            r"C[oó]digo de 4 d[ií]gitos:\s*(\d{4})",
            timeout=25,
        )
        code = match.group(1)
        url_match = re.search(r"URL local:\s*(\S+)", process.output_text())
        assert url_match, process.output_text()
        local_url = url_match.group(1)
        status, body = _http(
            local_url + "/api/verify", method="POST", data={"code": code}
        )
        assert status == 200, body
        result = process.wait(timeout=CMD_TIMEOUT)
    except BaseException:
        process.kill()
        raise
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert payload["verified"] is True
    assert payload["available"] is True
    assert payload["waited"] is True
    assert "code" not in payload
    # El estado asociado queda persistido aunque el daemon se detenga.
    stopped = linked.run("server", "shutdown", "--json", timeout=45)
    assert stopped.code == 0, stopped.stderr
    wait_for(
        lambda: linked.daemon_pid() is None,
        timeout=15,
        message="el daemon no se detuvo tras server shutdown",
    )

    def web_down():
        try:
            _http(local_url + "/")
            return False
        except Exception:
            return True

    wait_for(web_down, timeout=10, message="el servidor web siguió abierto tras shutdown")
    status_result = linked.run("status", "--json", timeout=CMD_TIMEOUT)
    assert status_result.code == 0, status_result.stderr
    app = status_result.json()["app"]
    assert app["available"] is True
    assert app["server_running"] is False
    assert app["url"].startswith("http://")
