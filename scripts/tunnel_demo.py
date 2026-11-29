#!/usr/bin/env python
"""Demo offline del modo túnel/watch de ``telegram-cli`` (v1.3), sin red.

Arranca una **Bot API falsa** local y un túnel real: el proceso
``tgc tunnel bridge`` habla NDJSON (como un plugin de DSH/opencode/pi) mientras
el daemon espeja la sesión en Telegram y reenvía al agente lo que escribe el
owner desde el "móvil". Todo local, sin teléfono ni token real.

Uso::

    python scripts/tunnel_demo.py

Imprime dos transcripciones entrelazadas: lo que ve el móvil (Telegram) y lo que
ve el agente en su terminal.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
for _path in (str(REPO_ROOT), str(REPO_ROOT / "tests")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from fake_bot_api import FakeBot  # noqa: E402
from telegram_cli.formats import safe_write  # noqa: E402
from tunnel_helpers import Bridge, strip_html  # noqa: E402

DEMO_ROOT = REPO_ROOT / ".tmp" / "tunnel-demo"
CODE_RE = re.compile(r"C[óo]digo de vinculaci[óo]n:\s*([A-Z0-9]{8})")
LINE = "─" * 70


# ---------------------------------------------------------------------------
# Salida segura y utilidades
# ---------------------------------------------------------------------------
def out(text: str = "") -> None:
    safe_write(sys.stdout, str(text) + "\n")


def section(title: str) -> None:
    out()
    out(LINE)
    out(f" {title}")
    out(LINE)


def clip(text: Any, limit: int = 100) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def mobile(text: str) -> None:
    out(f"  📱 móvil  │ {clip(text)}")


def agent(text: str) -> None:
    out(f"  🖥  agente │ {clip(text)}")


def build_env(home: Path, fake: FakeBot) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith("TGC_")}
    env.update(
        {
            "TGC_HOME": str(home),
            "TGC_API_BASE": fake.base_url,
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
            "PYTHONUNBUFFERED": "1",
            "NO_COLOR": "1",
            "TERM": "dumb",
        }
    )
    return env


class Cli:
    """Ejecuta ``tgc`` capturando stdout/stderr en vivo (para el código de link)."""

    def __init__(self, env: dict[str, str], args: list[str]) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "telegram_cli", *args],
            cwd=str(REPO_ROOT),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        self.lines: list[str] = []
        self._lock = threading.Lock()
        self._threads = [
            threading.Thread(target=self._pump, args=(self.proc.stdout,), daemon=True),
            threading.Thread(target=self._pump, args=(self.proc.stderr,), daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    def _pump(self, stream: Any) -> None:
        if stream is None:
            return
        try:
            for line in iter(stream.readline, ""):
                with self._lock:
                    self.lines.append(line)
        except (OSError, ValueError):
            pass

    def output(self) -> str:
        with self._lock:
            return "".join(self.lines)

    def wait_for(self, pattern: re.Pattern[str], timeout: float = 25.0) -> re.Match[str]:
        deadline = time.monotonic() + timeout
        while True:
            match = pattern.search(self.output())
            if match:
                return match
            if self.proc.poll() is not None:
                raise RuntimeError(f"CLI terminó sin casar {pattern.pattern!r}: {self.output()}")
            if time.monotonic() >= deadline:
                raise TimeoutError(f"sin {pattern.pattern!r} en {timeout}s")
            time.sleep(0.02)

    def wait(self, timeout: float = 60.0) -> int:
        try:
            code = self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            raise
        for thread in self._threads:
            thread.join(timeout=1)
        return code

    def kill(self) -> None:
        if self.proc.poll() is None:
            try:
                self.proc.kill()
            except OSError:
                pass
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:  # pragma: no cover
                pass


def link_bot(env: dict[str, str], fake: FakeBot) -> None:
    section("1) Vinculación del bot (one-time por código)")
    cli = Cli(env, ["link", "--token", fake.token, "--no-qr"])
    try:
        match = cli.wait_for(CODE_RE)
        code = match.group(1)
        agent(f"código de vinculación: {code}")
        mobile(f"mando /start {code} al bot")
        fake.send_text(f"/start {code}")
        code_exit = cli.wait(timeout=40)
    finally:
        cli.kill()
    assert code_exit == 0, f"link falló con exit {code_exit}"
    agent("vinculación completada (token cifrado en key.token)")
    stop_bot_echo(fake)


def stop_bot_echo(fake: FakeBot) -> None:
    """Muestra el saludo del bot al owner en la transcripción del móvil."""
    for entry in fake.sent:
        if entry.get("method") == "sendMessage" and "Sesion iniciada" in (
            entry.get("text") or ""
        ):
            mobile(strip_html(entry.get("text")))


def describe_mirror(entry: Any) -> None:
    """Pinta en la transcripción un envío/edición del bot (vista del móvil)."""
    method = entry.get("method")
    text = strip_html(entry.get("text"))
    if method == "sendMessage":
        mobile(text)
    elif method == "editMessageText":
        mobile(f"(editado) {text}")
    elif method == "editMessageReplyMarkup":
        mobile("(actualiza teclado)")


def run_demo() -> int:
    out("╔" + "═" * 68 + "╗")
    out("║  telegram-cli · DEMO TÚNEL/WATCH v1.3 (fake bot, sin red ni móvil)  ║")
    out("╚" + "═" * 68 + "╝")
    shutil.rmtree(DEMO_ROOT, ignore_errors=True)
    home = DEMO_ROOT / "home"
    home.mkdir(parents=True)
    fake = FakeBot()
    env = build_env(home, fake)
    bridge: Bridge | None = None
    try:
        link_bot(env, fake)

        section("2) El agente abre el túnel desde su sesión (/tgc-tunnel)")
        session = f"demo-{int(time.time())}"
        bridge = Bridge(env, agent="dsh", session=session)
        ready = bridge.wait_ready(timeout=40)
        agent(f"tgc tunnel bridge listo · tunnel_id={ready['tunnel_id']} · "
              f"session={session}")
        bridge.hello()
        cursor = len(fake.sent)

        def flush() -> int:
            nonlocal cursor
            for entry in fake.sent[cursor:]:
                describe_mirror(entry)
            cursor = len(fake.sent)
            return cursor

        time.sleep(0.4)
        flush()

        section("3) El agente trabaja y el móvil lo ve en vivo")
        bridge.send({"type": "status", "state": "busy"})
        bridge.send({"type": "assistant_start", "id": "a1"})
        bridge.send({"type": "tool_start", "id": "t1", "name": "bash",
                     "summary": "python -m pytest -q"})
        bridge.send({"type": "assistant_delta", "id": "a1",
                     "text": "Reviso la suite… "})
        bridge.send({"type": "assistant_delta", "id": "a1",
                     "text": "hay 428 tests en verde."})
        bridge.send({"type": "assistant_end", "id": "a1",
                     "text": "Reviso la suite… hay 428 tests en verde."})
        bridge.send({"type": "tool_end", "id": "t1", "ok": True,
                     "summary": "exit 0 · 428 passed"})
        bridge.send({"type": "note", "text": "Podés pedirme otra cosa desde el móvil."})
        time.sleep(0.8)
        flush()

        section("4) El owner escribe desde el móvil → el agente lo recibe")
        instruction = "Corré también los tests de lint, por favor"
        mobile(f"escribo: {instruction}")
        fake.send_text(instruction)
        prompt = bridge.wait_prompt(instruction, timeout=25)
        agent(f"prompt recibido del owner: {clip(prompt['text'])}")
        bridge.send({"type": "user_message", "text": instruction})
        bridge.send({"type": "status", "state": "busy"})
        bridge.send({"type": "assistant_start", "id": "a2"})
        bridge.send({"type": "assistant_end", "id": "a2",
                     "text": "Hecho: lint en verde (0 errores)."})
        bridge.send({"type": "status", "state": "idle"})
        time.sleep(0.8)
        flush()

        section("5) Slash del owner y cierre del túnel")
        mobile("escribo: /tgc-status")
        fake.send_text("/tgc-status")
        deadline = time.monotonic() + 10
        status_text = ""
        while time.monotonic() < deadline and not status_text:
            for entry in fake.sent[cursor:]:
                text = strip_html(entry.get("text"))
                if "Estado:" in text or "Estado :" in text or "túnel" in text.lower():
                    status_text = text
                    break
            time.sleep(0.05)
        if status_text:
            mobile(status_text)
        agent("el daemon responde /tgc-status (el bridge no lo recibe como prompt)")

        mobile("escribo: /tgc-detach")
        fake.send_text("/tgc-detach")
        detach = bridge.find("detach", timeout=25)
        code = bridge.wait_exit(timeout=25)
        agent(f"bridge recibió detach ({detach.get('reason') or 'sin motivo'}) → exit {code}")
        time.sleep(0.4)
        flush()
        assert code == 0

        section("Resumen")
        out("  ✅ Vinculación one-time + token cifrado")
        out("  ✅ Bridge NDJSON real hablando con el daemon (como un plugin)")
        out("  ✅ Espejo en Telegram: assistant stream editado, tools, status, nota")
        out("  ✅ Input del owner (texto) → prompt para el agente, sin duplicado")
        out("  ✅ /tgc-status y /tgc-detach; túnel cerrado y registro limpio")
        out()
        out("  Todo local: Bot API falsa, sin red externa ni teléfono.")
        out("  Demo completada ✅")
        return 0
    finally:
        if bridge is not None:
            bridge.kill()
        try:
            Cli(env, ["stop", "--json"]).wait(timeout=20)
        except Exception:
            pass
        fake.close()
        shutil.rmtree(DEMO_ROOT, ignore_errors=True)


if __name__ == "__main__":
    try:
        raise SystemExit(run_demo())
    except KeyboardInterrupt:  # pragma: no cover
        print("\nDemo interrumpida.", file=sys.stderr)
        raise SystemExit(130)
