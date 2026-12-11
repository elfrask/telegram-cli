"""E2E de ``tgc menu`` y ``tgc form``: navegación real vía IPC + callbacks."""

from __future__ import annotations

import json
import time

import pytest

from conftest import CMD_TIMEOUT, TgcContext, wait_for
from e2e_helpers import (
    baseline,
    button_by_text,
    click,
    wait_edit,
    wait_message,
    wait_sent,
)

MENU = {
    "name": "e2e-menu",
    "start": "main",
    "nodes": {
        "main": {
            "text": "Menú principal",
            "options": [
                {"label": "Ir a sub", "value": "sub", "next": "sub"},
                {"label": "Terminar", "value": "fin"},
            ],
        },
        "sub": {"text": "Submenú", "options": ["Opción X"]},
    },
}

FORM = {
    "name": "e2e-form",
    "title": "Contacto",
    "questions": [
        {"id": "nombre", "text": "Nombre", "type": "text", "validate": "^[A-Za-z]+$"},
        {"id": "edad", "text": "Edad", "type": "number"},
        {
            "id": "color",
            "text": "Color",
            "type": "choice",
            "options": [
                {"label": "Rojo", "value": "Rojo"},
                {"label": "Azul", "value": "blue"},
            ],
        },
        {"id": "ok", "text": "¿Confirmas?", "type": "confirm"},
    ],
}


# ---------------------------------------------------------------------------
# Menú
# ---------------------------------------------------------------------------
def test_menu_navigation_back_and_completion(linked_ctx: TgcContext, shared_fake) -> None:
    since = baseline(shared_fake)
    process = linked_ctx.start("menu", "--inline", json.dumps(MENU, ensure_ascii=False),
                               "--timeout", "30", "--json")
    try:
        sent = wait_message(shared_fake, "Menú principal", since=since, timeout=20)
        message_id = sent["message_id"]
        # Entrar al submenú (edita el MISMO mensaje).
        click(shared_fake, sent, text="Ir a sub")
        sub = wait_edit(shared_fake, "Submenú", since=since, timeout=15)
        assert sub["message_id"] == message_id
        assert button_by_text(sub["markup"], "Atrás")
        # Volver atrás.
        click(shared_fake, sub, text="Atrás")
        back = wait_edit(shared_fake, "Menú principal", since=since, timeout=15)
        assert back["message_id"] == message_id
        # Terminar.
        click(shared_fake, back, text="Terminar")
        result = process.wait(timeout=CMD_TIMEOUT)
    except BaseException:
        process.kill()
        raise
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"
    payload = result.json()
    assert payload["status"] == "completed"
    assert payload["ok"] is True
    assert payload["answers"] == {"main": "fin"}
    assert payload["path"] == ["main"]
    assert payload["final_node"] == "main"
    assert payload["message_id"] == message_id
    final = wait_edit(shared_fake, "✅", since=since, timeout=10)
    assert final["message_id"] == message_id
    assert final["markup"] == {"inline_keyboard": []}
    # No se envió un mensaje nuevo al navegar: solo el inicial.
    menu_messages = [
        entry for entry in shared_fake.sent[since:]
        if entry["method"] == "sendMessage" and "Menú principal" in (entry.get("text") or "")
    ]
    assert len(menu_messages) == 1


def test_menu_cancel(linked_ctx: TgcContext, shared_fake) -> None:
    since = baseline(shared_fake)
    process = linked_ctx.start("menu", "--inline", json.dumps(MENU, ensure_ascii=False),
                               "--timeout", "30", "--json")
    try:
        sent = wait_message(shared_fake, "Menú principal", since=since, timeout=20)
        click(shared_fake, sent, text="Cancelar")
        result = process.wait(timeout=CMD_TIMEOUT)
    except BaseException:
        process.kill()
        raise
    assert result.code == 3, f"{result.stdout}\n{result.stderr}"
    payload = result.json()
    assert payload["status"] == "cancelled"
    assert "cancelado" in (wait_edit(shared_fake, "cancelado", since=since, timeout=10)["text"]).lower()


def test_menu_timeout(linked_ctx: TgcContext, shared_fake) -> None:
    since = baseline(shared_fake)
    started = time.monotonic()
    result = linked_ctx.run("menu", "--inline", json.dumps(MENU, ensure_ascii=False),
                            "--timeout", "1", "--json", timeout=CMD_TIMEOUT)
    assert result.code == 3, f"{result.code}\n{result.stdout}\n{result.stderr}"
    assert result.json()["status"] == "timeout"
    assert time.monotonic() - started < 20
    wait_edit(shared_fake, "caducado", since=since, timeout=10)


def test_menu_invalid_spec_exit_error(linked_ctx: TgcContext) -> None:
    result = linked_ctx.run("menu", "--inline", '{"nodes": {}}', "--json")
    assert result.code != 0
    assert "menu" in result.stdout.lower() or "menu" in result.stderr.lower()


# ---------------------------------------------------------------------------
# Formulario
# ---------------------------------------------------------------------------
def test_form_full_flow(linked_ctx: TgcContext, shared_fake) -> None:
    since = baseline(shared_fake)
    process = linked_ctx.start("form", "--inline", json.dumps(FORM, ensure_ascii=False),
                               "--timeout", "40", "--json")
    try:
        sent = wait_message(shared_fake, "Pregunta 1/4", since=since, timeout=20)
        message_id = sent["message_id"]
        shared_fake.send_text("123")  # falla la validación regex
        edit = wait_edit(shared_fake, "no cumple el formato", since=since, timeout=15)
        assert edit["message_id"] == message_id

        shared_fake.send_text("Ana")
        wait_edit(shared_fake, "Pregunta 2/4", since=since, timeout=15)
        shared_fake.send_text("no-numero")
        wait_edit(shared_fake, "número válido", since=since, timeout=15)
        shared_fake.send_text("42")
        third = wait_edit(shared_fake, "Pregunta 3/4", since=since, timeout=15)

        click(shared_fake, third, text="Azul")
        fourth = wait_edit(shared_fake, "Pregunta 4/4", since=since, timeout=15)
        click(shared_fake, fourth, text="Sí")
        summary = wait_edit(shared_fake, "¿Todo correcto?", since=since, timeout=15)
        shared_fake.send_text("si")
        result = process.wait(timeout=CMD_TIMEOUT)
        final = wait_edit(shared_fake, "Confirmado", since=since, timeout=10)
    except BaseException:
        process.kill()
        raise
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"
    payload = result.json()
    assert payload["status"] == "completed"
    assert payload["ok"] is True
    assert payload["responses"] == {
        "nombre": "Ana",
        "edad": "42",
        "color": "blue",
        "ok": "si",
    }
    assert payload["message_id"] == message_id
    assert final["message_id"] == message_id
    assert final["markup"] == {"inline_keyboard": []}
    assert summary["message_id"] == message_id


def test_form_cancel(linked_ctx: TgcContext, shared_fake) -> None:
    since = baseline(shared_fake)
    process = linked_ctx.start("form", "--inline", json.dumps(FORM, ensure_ascii=False),
                               "--timeout", "30", "--json")
    try:
        sent = wait_message(shared_fake, "Pregunta 1/4", since=since, timeout=20)
        click(shared_fake, sent, text="Cancelar")
        result = process.wait(timeout=CMD_TIMEOUT)
    except BaseException:
        process.kill()
        raise
    assert result.code == 3, f"{result.stdout}\n{result.stderr}"
    assert result.json()["status"] == "cancelled"
    wait_edit(shared_fake, "cancelado", since=since, timeout=10)


def test_form_and_menu_spec_kind_mismatch(linked_ctx: TgcContext) -> None:
    result = linked_ctx.run("menu", "--inline", json.dumps(FORM, ensure_ascii=False), "--json")
    assert result.code == 2, f"{result.code}\n{result.stdout}\n{result.stderr}"
    result = linked_ctx.run("form", "--inline", json.dumps(MENU, ensure_ascii=False), "--json")
    assert result.code == 2, f"{result.code}\n{result.stdout}\n{result.stderr}"


def test_spec_file_missing_uses_usage_error(linked_ctx: TgcContext, tmp_path) -> None:
    """Regresión: `--file` resolvía la ruta con un ``ctx`` inexistente (NameError).

    Debe ser exit 2 (uso) con el error de spec faltante, nunca exit 1 por
    ``NameError``.
    """
    missing = tmp_path / "no-existe.yaml"
    for command in ("menu", "form"):
        result = linked_ctx.run(command, "--file", str(missing), "--json")
        assert result.code == 2, f"{command}: {result.code}\n{result.stdout}\n{result.stderr}"
        assert "NameError" not in result.output
        assert "no existe" in result.output.lower() or "no encontrado" in result.output.lower()
