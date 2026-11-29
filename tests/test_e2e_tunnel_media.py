"""E2E de adjuntos en el túnel (v1.5): fotos/vídeos/audio/documentos.

Entrada: el owner manda un archivo por Telegram → el daemon lo descarga a
``~/.tgc/inbox/...`` y el bridge lo entrega al plugin como ``{"type":"media"}``.
Salida: el plugin puede empujar ``{"type":"media_out",...}`` y el daemon lo envía
a Telegram con el método adecuado (photo/document/video/audio).
"""

from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Any

import pytest

from conftest import TgcContext
from tunnel_helpers import (
    Bridge,
    cleanup_tunnels,
    strip_html,
    wait_bot_message,
    wait_bot_method,
)


@pytest.fixture()
def tunnel_home(linked_ctx: TgcContext):
    cleanup_tunnels(linked_ctx)
    try:
        yield linked_ctx
    finally:
        cleanup_tunnels(linked_ctx)


@pytest.fixture()
def bridges(tunnel_home: TgcContext):
    created: list[Bridge] = []

    def factory(*, session: str | None = None, **kwargs: Any) -> Bridge:
        bridge = Bridge(tunnel_home.env, session=session, **kwargs)
        created.append(bridge)
        return bridge

    try:
        yield factory
    finally:
        for bridge in created:
            bridge.kill()
        cleanup_tunnels(tunnel_home)


def _mark(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


# ---------------------------------------------------------------------------
# 1) Foto del owner → media con ruta local descargada
# ---------------------------------------------------------------------------
def test_owner_photo_reaches_plugin(tunnel_home: TgcContext, shared_fake, bridges) -> None:
    mark = _mark("PHOTO")
    bridge = bridges(session=f"test-{mark}")
    ready = bridge.wait_ready()
    assert "media" in (ready.get("capabilities") or [])
    bridge.hello()
    time.sleep(0.2)

    payload = b"\x89PNG\r\n\x1a\n" + b"foto-de-prueba" * 10
    shared_fake.send_photo(payload, filename="captura.png", caption=f"{mark} mira esto")

    media = bridge.find("media", timeout=25)
    assert media["caption"] == f"{mark} mira esto", media
    assert len(media["files"]) == 1
    entry = media["files"][0]
    assert entry["kind"] == "photo"
    # Telegram no da nombre a las fotos: el daemon usa uno legible.
    assert entry["name"] == "foto.jpg", entry
    local = Path(entry["path"])
    assert local.is_file(), entry
    assert local.read_bytes() == payload
    # El archivo también queda indexado en el inbox local.
    inbox = tunnel_home.run("inbox", "list", "--json")
    assert inbox.code == 0
    assert any(
        item.get("path") == str(local) for item in inbox.json().get("items") or []
    )

    bridge.send({"type": "bye"})
    assert bridge.wait_exit(timeout=25) == 0


# ---------------------------------------------------------------------------
# 2) Documento genérico (cualquier archivo) y nombre/mime
# ---------------------------------------------------------------------------
def test_owner_document_reaches_plugin(tunnel_home: TgcContext, shared_fake, bridges) -> None:
    mark = _mark("DOC")
    bridge = bridges(session=f"test-{mark}")
    bridge.wait_ready()
    bridge.hello()
    time.sleep(0.2)

    payload = b"contenido del informe " * 20
    shared_fake.send_document(payload, filename="informe.txt")
    media = bridge.find("media", timeout=25)
    entry = media["files"][0]
    assert entry["kind"] == "document"
    assert entry["name"] == "informe.txt"
    assert Path(entry["path"]).read_bytes() == payload

    bridge.send({"type": "bye"})
    assert bridge.wait_exit(timeout=25) == 0


# ---------------------------------------------------------------------------
# 3) Plugin antiguo (sin capability media) → aviso, no se pierde el archivo
# ---------------------------------------------------------------------------
def test_old_plugin_media_rejected(tunnel_home: TgcContext, shared_fake, bridges) -> None:
    mark = _mark("OLDMEDIA")
    since = len(shared_fake.sent)
    bridge = bridges(session=f"test-{mark}")
    bridge.wait_ready()
    bridge.hello(capabilities={"input": True, "cancel": True})
    time.sleep(0.2)

    shared_fake.send_photo(b"foto" * 10, filename="x.png")
    warning = wait_bot_message(shared_fake, "no soporta adjuntos", since=since)
    assert "plugin" in strip_html(warning.get("text")).lower()
    assert not [event for event in bridge.events() if event.get("type") == "media"]

    bridge.send({"type": "bye"})
    assert bridge.wait_exit(timeout=25) == 0


# ---------------------------------------------------------------------------
# 4) Agente → Telegram: media_out con tipo photo/document
# ---------------------------------------------------------------------------
def test_agent_media_out_sent_to_telegram(
    tunnel_home: TgcContext, shared_fake, bridges, tmp_path: Path
) -> None:
    mark = _mark("OUT")
    since = len(shared_fake.sent)
    bridge = bridges(session=f"test-{mark}")
    bridge.wait_ready()
    bridge.hello()
    time.sleep(0.2)

    image = tmp_path / "grafico.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\nsalida")
    bridge.send(
        {
            "type": "media_out",
            "path": str(image),
            "kind": "image",
            "caption": f"{mark} listo",
        }
    )
    photo = wait_bot_method(shared_fake, "sendPhoto", since=since)
    assert photo.get("caption") == f"{mark} listo"

    doc = tmp_path / "informe.txt"
    doc.write_text("hola", encoding="utf-8")
    bridge.send({"type": "media_out", "path": str(doc), "kind": "file"})
    wait_bot_method(shared_fake, "sendDocument", since=since)

    bridge.send({"type": "bye"})
    assert bridge.wait_exit(timeout=25) == 0


# ---------------------------------------------------------------------------
# 5) media_out con ruta inexistente → aviso en el chat, sin romper el túnel
# ---------------------------------------------------------------------------
def test_agent_media_out_missing_path(
    tunnel_home: TgcContext, shared_fake, bridges, tmp_path: Path
) -> None:
    mark = _mark("MISS")
    since = len(shared_fake.sent)
    bridge = bridges(session=f"test-{mark}")
    bridge.wait_ready()
    bridge.hello()
    time.sleep(0.2)

    bridge.send(
        {"type": "media_out", "path": str(tmp_path / "no-existe.png"), "kind": "image"}
    )
    warning = wait_bot_message(shared_fake, "No encontré el adjunto", since=since)
    assert "no-existe.png" in strip_html(warning.get("text"))

    bridge.send({"type": "bye"})
    assert bridge.wait_exit(timeout=25) == 0
