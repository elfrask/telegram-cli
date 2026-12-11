#!/usr/bin/env python
"""Demo offline de `telegram-cli`: todo el flujo, sin red ni teléfono.

Arranca una **Bot API de Telegram falsa** en localhost (``tests/fake_bot_api.py``)
y simula a la persona dueña del bot desde el "móvil": pulsa botones inline,
escribe texto y envía archivos. La salida es una transcripción legible de lo que
vería el usuario en Telegram y de lo que recibe el agente en ``stdout`` (JSON).

Recorre la autenticación en dos pasos (``tgc set token`` + ``tgc login``) y luego
notify, ask, menú encadenado, formulario, envío de archivo e inbox.

Uso (desde la raíz del repo):

    python scripts/demo_offline.py            # demo completa
    python scripts/demo_offline.py --fast     # sin pausas
    python scripts/demo_offline.py --keep     # conserva el TGC_HOME temporal

No usa red externa, no toca ``~/.tgc`` y no necesita token de @BotFather.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

from fake_bot_api import FakeBot  # noqa: E402

CODE_RE = re.compile(r"C[oó]digo de vinculaci[oó]n:\s*([A-Z0-9]{6,12})")
PAUSE = 0.45


def _banner(title: str) -> None:
    print()
    print("=" * 74)
    print(f"  {title}")
    print("=" * 74)


def _step(text: str) -> None:
    print(f"\n> {text}")


def _phone(text: str, *, prefix: str = "Telegram <- bot") -> None:
    body = text.replace("\n", "\n" + " " * 8)
    print(f"  [movil] {prefix}: {body}")


def _agent(prefix: str, text: str) -> None:
    print(f"  [agente] {prefix}: {text}")


class Demo:
    """Orquesta fake Bot API + daemon + CLI y simula al usuario del móvil."""

    def __init__(self, *, fast: bool = False) -> None:
        self.fake = FakeBot()
        self.home = os.path.join(
            tempfile.gettempdir(), f"tgc-demo-{os.getpid()}-{int(time.time() * 1000)}"
        )
        os.makedirs(self.home, exist_ok=True)
        self.env = dict(
            os.environ,
            TGC_HOME=self.home,
            TGC_API_BASE=self.fake.base_url,
            PYTHONIOENCODING="utf-8",
            PYTHONUTF8="1",
            PYTHONUNBUFFERED="1",
        )
        self.fast = fast

    # -- infraestructura ----------------------------------------------------
    def pause(self, seconds: float = PAUSE) -> None:
        if not self.fast:
            time.sleep(seconds)

    def cli(self, *args: str, timeout: float = 90.0) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "telegram_cli", *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=self.env, cwd=ROOT, timeout=timeout,
        )

    def cli_json(self, *args: str, timeout: float = 90.0) -> tuple[int, dict[str, Any]]:
        proc = self.cli(*args, "--json", timeout=timeout)
        try:
            return proc.returncode, json.loads(proc.stdout)
        except Exception:
            print("  ! salida inesperada:", (proc.stdout or "")[:500])
            print("  ! stderr:", (proc.stderr or "")[-500:])
            return proc.returncode, {}

    def start_cli(self, *args: str) -> subprocess.Popen[str]:
        return subprocess.Popen(
            [sys.executable, "-m", "telegram_cli", *args],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding="utf-8", errors="replace", env=self.env, cwd=ROOT,
        )

    @staticmethod
    def pump(stream, sink: list[str]) -> threading.Thread:
        def run() -> None:
            try:
                for line in stream:
                    sink.append(line.rstrip())
            except ValueError:
                pass

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return thread

    def wait_for(self, predicate: Callable[[], Any], timeout: float = 25.0) -> Any:
        deadline = time.time() + timeout
        while time.time() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(0.08)
        return None

    # -- "móvil" simulado ---------------------------------------------------
    def newest_bot_message(self) -> dict[str, Any]:
        """Último mensaje enviado/editado por el bot (lo que ve el móvil)."""
        for sent in reversed(self.fake.sent):
            method = sent.get("method")
            if method not in {"sendMessage", "editMessageText", "editMessageReplyMarkup"}:
                continue
            message_id = sent.get("message_id")
            if not message_id:
                continue
            message = self.fake.messages.get(int(message_id))
            if message:
                return message
        return {}

    def wait_message_containing(self, needle: str, timeout: float = 25.0) -> dict[str, Any] | None:
        """Espera a que el móvil reciba un mensaje que contenga ``needle``."""

        def attempt() -> dict[str, Any] | None:
            message = self.newest_bot_message()
            text = str(message.get("text") or message.get("caption") or "")
            return message if needle.lower() in text.lower() else None

        return self.wait_for(attempt, timeout=timeout)

    def phone_show_new(self) -> None:
        """Imprime en pantalla lo último que recibió el móvil."""
        message = self.newest_bot_message()
        text = str(message.get("text") or message.get("caption") or "").strip()
        if text:
            _phone(text)
        buttons = [
            str(b.get("text"))
            for row in ((message.get("reply_markup") or {}).get("inline_keyboard") or [])
            for b in row
        ]
        if buttons:
            print(f"    [botones: {' | '.join(buttons)}]")

    def phone_click(self, label: str, timeout: float = 25.0) -> bool:
        """Pulsa el botón inline cuyo texto contiene ``label``."""

        def attempt() -> bool:
            message = self.newest_bot_message()
            for row in ((message.get("reply_markup") or {}).get("inline_keyboard") or []):
                for button in row:
                    if label.lower() in str(button.get("text", "")).lower():
                        data = str(button.get("callback_data") or "")
                        if data.startswith("tgc:"):
                            self.fake.click(data, message_id=message.get("message_id"))
                            print(f"  [movil] pulsa «{button.get('text')}»")
                            return True
            return False

        return bool(self.wait_for(attempt, timeout=timeout))

    def phone_type(self, text: str) -> None:
        print(f"  [movil] escribe: {text!r}")
        self.fake.send_text(text)

    def phone_send_file(self, data: bytes, name: str) -> None:
        print(f"  [movil] envia el archivo {name!r} ({len(data)} bytes)")
        self.fake.send_document(data, name)

    # -- flujos -------------------------------------------------------------
    def flow_auth(self) -> bool:
        _banner("1/7 - Autenticacion en dos pasos (set token + login)")
        _step("Paso 1: el agente ejecuta `tgc set token` (bot -> ~/.tgc/key.token)")
        code, info = self.cli_json(
            "set", "token", self.fake.token, "--api-base", self.fake.base_url,
        )
        token_file = os.path.join(self.home, "key.token")
        stored = ""
        if os.path.exists(token_file):
            stored = open(token_file, encoding="utf-8").read().strip()
        token_ok = stored == self.fake.token
        print(f"    key.token existe: {os.path.exists(token_file)}")
        print(f"    contiene el token del bot: {token_ok}")
        _agent("tgc set token --json", json.dumps(
            {"ok": info.get("ok"), "bot": info.get("bot"),
             "token_file": info.get("token_file"), "encrypted": info.get("encrypted")},
            ensure_ascii=False)[:240])
        if code != 0 or not info.get("ok") or not token_ok:
            return False

        _step("Paso 2: el agente ejecuta `tgc login` (cuenta destino -> secrets.json)")
        proc = self.start_cli("--json", "login", "--method", "code", "--timeout", "60")
        lines: list[str] = []
        self.pump(proc.stderr, lines)
        pairing_code = self.wait_for(
            lambda: next(
                (m.group(1) for line in list(lines) for m in [CODE_RE.search(line)] if m),
                None,
            ),
            timeout=30,
        )
        if not pairing_code:
            print("  ! no aparecio el codigo de vinculacion")
            proc.kill()
            return False
        _step("El CLI imprime a stderr el deep link, el codigo y el QR ASCII:")
        for line in list(lines)[:16]:
            print(f"    {line}")
        _step(f"El usuario abre t.me y pulsa Start (envia /start {pairing_code})")
        self.phone_type(f"/start {pairing_code}")
        out, _ = proc.communicate(timeout=60)
        try:
            data = json.loads(out)
        except Exception:
            data = {}
        ok = proc.returncode == 0 and bool(data.get("ok"))
        if ok:
            owner = data.get("owner") or {}
            _agent("tgc login --json", json.dumps(
                {"ok": True, "logged_in": data.get("logged_in"),
                 "bot_username": data.get("bot_username"),
                 "owner": owner.get("username") or owner.get("user_id")},
                ensure_ascii=False))
            _step("Verificacion: key.token guarda el bot y secrets.json la sesion (sin token)")
            secrets_raw = open(os.path.join(self.home, "secrets.json"), encoding="utf-8").read()
            secrets = json.loads(secrets_raw)
            session = secrets.get("session") or {}
            print(f"    owner en secrets.json: {(session.get('owner') or {}).get('user_id')}")
            print(f"    token en claro dentro de secrets.json: {self.fake.token in secrets_raw}"
                  "  (esperado: False)")
        return ok

    def flow_notify(self) -> bool:
        _banner("2/7 - Aviso de «tarea terminada»")
        _step("El agente ejecuta: tgc notify done ...")
        code, data = self.cli_json(
            "notify", "done", "Migracion completada",
            "--details", "filas=1240", "--details", "tablas=8", "--duration", "312",
        )
        self.pause()
        self.phone_show_new()
        _agent("tgc notify --json", json.dumps(data, ensure_ascii=False)[:200])
        return code == 0 and bool(data.get("ok"))

    def flow_ask(self) -> bool:
        _banner("3/7 - Varias preguntas encadenadas en UN solo comando")
        _step('El agente ejecuta: tgc ask "¿Despliego?" --option si --option no '
              '--next "¿A que entorno?" --option staging --option production '
              '--next "¿Alguna nota para el equipo?"')
        proc = self.start_cli(
            "--json", "ask",
            "¿Despliego a produccion a las 18:00?",
            "--option", "si,Sí, adelante", "--option", "no,Mejor esperar",
            "--next", "¿A que entorno?",
            "--option", "staging,Staging", "--option", "production,Produccion",
            "--next", "¿Alguna nota para el equipo?",
            "--timeout", "120",
        )
        out_lines: list[str] = []
        self.pump(proc.stdout, out_lines)
        steps: list[tuple[str, str, str]] = [
            ("Despliego a produccion", "click", "Sí"),
            ("A que entorno", "click", "Staging"),
            ("Alguna nota para el equipo", "text", "avisa a soporte"),
        ]
        for marker, kind, value in steps:
            if not self.wait_message_containing(marker, timeout=30):
                print(f"  ! no llego la pregunta que contiene {marker!r}")
                proc.kill()
                return False
            self.pause()
            self.phone_show_new()
            if kind == "click":
                self.phone_click(value)
            else:
                self.phone_type(value)
        try:
            proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            proc.kill()
            return False
        out = "".join(out_lines).strip()
        try:
            data = json.loads(out)
        except Exception:
            data = {}
        responses = data.get("responses") or []
        _agent("tgc ask --json", json.dumps(
            {"status": data.get("status"), "total": data.get("total"),
             "responses": [{k: r.get(k) for k in ("index", "value", "text")} for r in responses]},
            ensure_ascii=False)[:400])
        return (
            proc.returncode == 0
            and data.get("status") == "answered"
            and len(responses) == 3
            and responses[0].get("value") == "si"
            and responses[1].get("value") == "staging"
            and responses[2].get("text") == "avisa a soporte"
        )

    def flow_menu(self) -> bool:
        _banner("4/7 - Menu encadenado (mismo mensaje editado, con Atras/Cancelar)")
        _step("El agente ejecuta: tgc menu --file examples/deploy.yaml")
        proc = self.start_cli("--json", "menu", "--file", os.path.join("examples", "deploy.yaml"))
        if not self.wait_message_containing("Panel de despliegue", timeout=30):
            proc.kill()
            return False
        self.pause()
        self.phone_show_new()
        out_lines: list[str] = []
        self.pump(proc.stdout, out_lines)
        for label in ("Desplegar", "Sí", "Staging"):
            self.pause(0.4)
            self.phone_click(label)
            self.pause(0.6)
            self.phone_show_new()
        try:
            proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            proc.kill()
        out = "".join(out_lines).strip()
        try:
            data = json.loads(out)
        except Exception:
            data = {}
        _agent("tgc menu --json", json.dumps(
            {"status": data.get("status"), "path": data.get("path"),
             "answers": data.get("answers"), "final_node": data.get("final_node")},
            ensure_ascii=False))
        return proc.returncode == 0 and data.get("status") == "completed"

    def flow_form(self) -> bool:
        _banner("5/7 - Formulario de varias preguntas con validacion y resumen")
        _step("El agente ejecuta: tgc form --file examples/briefing.yaml")
        proc = self.start_cli("--json", "form", "--file", os.path.join("examples", "briefing.yaml"))
        if not self.wait_message_containing("Briefing del proyecto", timeout=30):
            proc.kill()
            return False
        self.pause()
        self.phone_show_new()
        out_lines: list[str] = []
        self.pump(proc.stdout, out_lines)
        # Guion alineado con examples/briefing.yaml:
        # proyecto(texto) -> entorno(choice) -> presupuesto(numero) -> alertas(confirm)
        # -> notas(texto, opcional) -> resumen(Confirmar)
        plan: list[tuple[str, str]] = [
            ("text", "mi-proyecto"),
            ("click", "Staging"),
            ("text", "500"),
            ("click", "Sí"),
            ("text", "sin notas"),
            ("click", "Confirmar"),
        ]
        for kind, value in plan:
            self.pause(0.5)
            if kind == "text":
                self.phone_type(value)
            else:
                self.phone_click(value)
            self.pause(0.6)
            self.phone_show_new()
        try:
            proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            proc.kill()
        out = "".join(out_lines).strip()
        try:
            data = json.loads(out)
        except Exception:
            data = {}
        _agent("tgc form --json", json.dumps(
            {"status": data.get("status"), "responses": data.get("responses")},
            ensure_ascii=False)[:400])
        return proc.returncode == 0 and data.get("status") == "completed"

    def flow_send_file(self) -> bool:
        _banner("6/7 - Enviar un reporte con adjunto")
        report = os.path.join(self.home, "informe-final.txt")
        with open(report, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("Informe final del agente\n" + "-" * 30 + "\n")
            for index in range(1, 6):
                handle.write(f"linea {index}: todo correcto\n")
        _step("El agente ejecuta: tgc send 'Informe final' --file informe-final.txt")
        code, data = self.cli_json("send", "Informe final del agente", "--file", report,
                                   "--caption", "Reporte adjunto")
        self.pause()
        sent = [item for item in self.fake.sent if item.get("method") in
                {"sendDocument", "sendPhoto", "sendVideo", "sendAudio"}]
        if sent:
            item = sent[-1]
            raw = item.get("file_bytes")
            size = len(raw) if isinstance(raw, (bytes, bytearray)) else raw
            print(f"  [movil] Telegram <- bot: documento «{item.get('file_name')}» "
                  f"({size} bytes)")
        _agent("tgc send --json", json.dumps(data, ensure_ascii=False)[:200])
        return code == 0 and bool(data.get("ok"))

    def flow_inbox(self) -> bool:
        _banner("7/7 - El usuario escribe y envia un archivo (bandeja del agente)")
        payload = b"notas del usuario para el agente\n" * 4
        self.phone_send_file(payload, "notas.txt")
        deadline = time.time() + 25
        items: list[dict[str, Any]] = []
        while time.time() < deadline:
            _, data = self.cli_json("inbox", "list", "--limit", "5")
            items = data.get("items") or []
            if items:
                break
            time.sleep(0.3)
        if not items:
            _agent("tgc inbox list --json", '{"items": []}  <- no llego el archivo')
            return False
        # El mismo mensaje genera una entrada de archivo (type=file) y otra de
        # mensaje (type=message): para el archivo usamos la entrada de archivo.
        item = next(
            (candidate for candidate in items if candidate.get("type") == "file"),
            items[0],
        )
        _, detail = self.cli_json("inbox", "get", str(item.get("id")))
        got = detail.get("item") or {}
        path = got.get("path") or got.get("local_path")
        _step("El agente ejecuta: tgc inbox list / tgc inbox get <id>")
        _agent("tgc inbox list --json", json.dumps(
            {"count": len(items),
             "primero": {k: item.get(k) for k in ("id", "type", "name", "kind", "size", "received_at")}},
            ensure_ascii=False))
        if path:
            print(f"    ruta local: {path}")
            print(f"    existe: {os.path.exists(path)}")
            try:
                content = open(path, "rb").read()
                print(f"    contenido recibido: {len(content)} bytes (original {len(payload)})")
            except OSError:
                pass
        file_ok = bool(path) and os.path.exists(path)

        # v1.4: el owner tambien puede escribir texto; el agente lo recibe por la
        # cola persistida del servidor local (sin plugins ni procesos extra).
        _step("El usuario escribe un mensaje de texto en Telegram")
        message = "hola agente, revisa las notas por favor"
        self.phone_type(message)
        deadline = time.time() + 25
        received: dict[str, Any] = {}
        while time.time() < deadline:
            _, data = self.cli_json("inbox", "list", "--unread", "--type", "messages", "--limit", "5")
            for candidate in data.get("items") or []:
                if message in str(candidate.get("text") or ""):
                    received = candidate
                    break
            if received:
                break
            time.sleep(0.3)
        if not received:
            _agent("tgc inbox list --unread --json", '{"items": []}  <- no llego el mensaje')
            return False
        _, detail = self.cli_json("inbox", "get", str(received.get("id")))
        _step("El agente ejecuta: tgc inbox list --unread / tgc inbox get <id>")
        _agent("tgc inbox list --unread --json", json.dumps(
            {"unread": 1,
             "primero": {k: received.get(k) for k in ("id", "type", "text", "reply_to", "received_at")}},
            ensure_ascii=False))
        print(f"    mensaje recibido: {received.get('text')!r}")
        return file_ok and bool((detail.get("item") or {}).get("read"))

    # -- ciclo de vida ------------------------------------------------------
    def run(self) -> int:
        _banner("telegram-cli - demo offline")
        print(f"  Bot API falsa : {self.fake.base_url}")
        print(f"  TGC_HOME      : {self.home}")
        print("  Nada de red externa ni telefono: el 'usuario' se simula aqui.")
        flows = [
            ("autenticacion", self.flow_auth),
            ("notify", self.flow_notify),
            ("ask", self.flow_ask),
            ("menu", self.flow_menu),
            ("formulario", self.flow_form),
            ("archivo", self.flow_send_file),
            ("inbox", self.flow_inbox),
        ]
        results: list[tuple[str, bool]] = []
        try:
            for name, flow in flows:
                try:
                    ok = bool(flow())
                except Exception as exc:  # noqa: BLE001 - demo tolerante
                    print(f"  ! excepcion en {name}: {type(exc).__name__}: {exc}")
                    ok = False
                results.append((name, ok))
        finally:
            self.cli("server", "shutdown", "--json", timeout=30)
            self.fake.close()
        _banner("Resumen de la demo")
        for name, ok in results:
            print(f"  {'OK ' if ok else 'FALLO'} {name}")
        failed = [name for name, ok in results if not ok]
        print()
        print("RESULTADO:", "PASS" if not failed else f"FAIL ({', '.join(failed)})")
        return 0 if not failed else 1

    def cleanup(self, *, keep: bool) -> None:
        if keep:
            print(f"\nTGC_HOME conservado en: {self.home}")
            return
        shutil.rmtree(self.home, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Demo offline de telegram-cli (sin red ni movil).")
    parser.add_argument("--fast", action="store_true", help="sin pausas dramaticas")
    parser.add_argument("--keep", action="store_true", help="conservar el TGC_HOME temporal")
    args = parser.parse_args(argv)
    demo = Demo(fast=args.fast)
    try:
        return demo.run()
    finally:
        demo.cleanup(keep=args.keep)


if __name__ == "__main__":
    raise SystemExit(main())
