"""Helpers para los E2E del modo túnel (v1.3).

El ``bridge`` es un proceso que habla **NDJSON por stdin/stdout** con el plugin;
los tests lo lanzan como subproceso contra la Bot API falsa y hablan con él igual
que lo haría un plugin real (DSH/opencode/pi).
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Mapping

from conftest import REPO_ROOT

TUNNEL_OPEN_PREFIX = "🛰️"
TUNNEL_CLOSED_PREFIX = "🔌"
ASSISTANT_PREFIX = "🤖"
USER_PREFIX = "🧑"
TOOL_PREFIX = "🔧"
TOOL_OK_PREFIX = "✅"
TOOL_FAIL_PREFIX = "❌"
STATUS_BUSY = "⏳"
STATUS_IDLE = "💤"
ERROR_PREFIX = "⚠️"
COMMAND_PENDING_PREFIX = "⚡"
COMMAND_OK_PREFIX = "✅"


class BridgeError(RuntimeError):
    """Fallo de arranque/comunicación con el bridge."""


class Bridge:
    """``tgc tunnel bridge`` vivo, con lectura NDJSON en un hilo."""

    def __init__(
        self,
        env: dict[str, str],
        *,
        agent: str = "dsh",
        session: str | None = None,
        title: str | None = None,
        cwd: str | None = None,
        extra: Iterable[str] = (),
    ) -> None:
        self.agent = agent
        self.session = session or f"test-{int(time.time() * 1000)}"
        args = [
            sys.executable,
            "-m",
            "telegram_cli",
            "tunnel",
            "bridge",
            "--agent",
            agent,
            "--session",
            self.session,
            *extra,
        ]
        if title:
            args.extend(["--title", title])
        if cwd:
            args.extend(["--cwd", cwd])
        self.args = args
        self.proc = subprocess.Popen(
            args,
            cwd=str(REPO_ROOT),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        self._lines: list[str] = []
        self._events: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._stdout_thread = threading.Thread(target=self._pump_stdout, daemon=True)
        self._stderr_thread = threading.Thread(target=self._pump_stderr, daemon=True)
        self._stdout_thread.start()
        self._stderr_thread.start()
        self.stderr_lines: list[str] = []

    # -- hilos de lectura ---------------------------------------------------
    def _pump_stdout(self) -> None:
        stream = self.proc.stdout
        if stream is None:
            return
        try:
            for line in iter(stream.readline, ""):
                text = line.rstrip("\n")
                if not text.strip():
                    continue
                with self._lock:
                    self._lines.append(text)
                    try:
                        event = json.loads(text)
                    except ValueError:
                        event = None
                    if isinstance(event, dict):
                        self._events.append(event)
        except (OSError, ValueError):
            pass
        finally:
            self._closed.set()

    def _pump_stderr(self) -> None:
        stream = self.proc.stderr
        if stream is None:
            return
        try:
            for line in iter(stream.readline, ""):
                self.stderr_lines.append(line)
        except (OSError, ValueError):
            pass

    # -- lectura ------------------------------------------------------------
    def lines(self) -> list[str]:
        with self._lock:
            return list(self._lines)

    def events(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._events)

    def find(self, type_: str, timeout: float = 20.0, predicate: Any = None) -> dict[str, Any]:
        """Espera una línea JSON con ``type == type_`` (o que cumpla predicate)."""
        deadline = time.monotonic() + timeout
        while True:
            for event in self.events():
                if event.get("type") == type_ and (
                    predicate is None or predicate(event)
                ):
                    return event
            if self.proc.poll() is not None:
                raise BridgeError(
                    f"bridge terminó (exit {self.proc.returncode}) sin {type_!r}\n"
                    f"stdout: {self.lines()}\nstderr: {''.join(self.stderr_lines)}"
                )
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"sin evento {type_!r} en {timeout}s\n"
                    f"stdout: {self.lines()}\nstderr: {''.join(self.stderr_lines)}"
                )
            time.sleep(0.02)

    def wait_ready(self, timeout: float = 25.0) -> dict[str, Any]:
        return self.find("ready", timeout=timeout)

    def wait_prompt(self, text_contains: str | None = None, timeout: float = 25.0) -> dict[str, Any]:
        def matches(event: Mapping[str, Any]) -> bool:
            return text_contains is None or text_contains in str(event.get("text") or "")

        return self.find("prompt", timeout=timeout, predicate=matches)

    def wait_command(self, line_contains: str | None = None, timeout: float = 25.0) -> dict[str, Any]:
        """Espera un ``command`` del daemon (con ``id`` y ``line``)."""
        def matches(event: Mapping[str, Any]) -> bool:
            return line_contains is None or line_contains in str(event.get("line") or "")

        return self.find("command", timeout=timeout, predicate=matches)

    # -- escritura ----------------------------------------------------------
    def send(self, payload: Mapping[str, Any]) -> None:
        """Envía una línea NDJSON al stdin del bridge (como haría el plugin)."""
        self.send_raw(json.dumps(payload, ensure_ascii=False))

    def send_raw(self, line: str) -> None:
        if self.proc.stdin is None:
            raise BridgeError("bridge sin stdin")
        try:
            self.proc.stdin.write(line.rstrip("\n") + "\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise BridgeError(f"no se pudo escribir al bridge: {exc}") from exc

    def hello(self, **overrides: Any) -> None:
        payload: dict[str, Any] = {
            "type": "hello",
            "agent": self.agent,
            "session": self.session,
            "title": "sesión de prueba",
            "cwd": str(REPO_ROOT),
            "capabilities": {"input": True, "cancel": True, "commands": True, "media": True},
        }
        payload.update(overrides)
        self.send(payload)

    # -- cierre -------------------------------------------------------------
    def close_stdin(self) -> None:
        try:
            if self.proc.stdin is not None:
                self.proc.stdin.close()
        except OSError:
            pass

    def wait_exit(self, timeout: float = 25.0) -> int:
        try:
            code = self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.kill()
            raise
        self._stdout_thread.join(timeout=2)
        self._stderr_thread.join(timeout=2)
        return code

    def poll(self) -> int | None:
        return self.proc.poll()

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
        self.close_stdin()

    def stderr_text(self) -> str:
        return "".join(self.stderr_lines)

    def __enter__(self) -> "Bridge":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.kill()


# ---------------------------------------------------------------------------
# Registro local de túneles y limpieza
# ---------------------------------------------------------------------------
def tunnels_dir(home: Path) -> Path:
    return Path(home) / "tunnels"


def registry_files(home: Path) -> list[Path]:
    directory = tunnels_dir(home)
    if not directory.is_dir():
        return []
    return sorted(directory.glob("*.json"))


def registry_data(home: Path) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for path in registry_files(home):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            items.append(data)
    return items


def wait_registry(home: Path, count: int, timeout: float = 20.0) -> list[dict[str, Any]]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        items = registry_data(home)
        if len(items) >= count:
            return items
        time.sleep(0.05)
    raise TimeoutError(f"no hay {count} túneles registrados en {tunnels_dir(home)}")


def _cleanup_daemon_tunnels(home: Path) -> None:
    """Cierra los túneles que siga contando el daemon (aunque el registro local
    se haya borrado): evita que un test deje cupo ocupado para el siguiente
    (TUNNEL_MAX_OPEN) si el bridge murió antes de su ``TUNNEL_CLOSE``."""
    try:
        from telegram_cli import config, transport
        from telegram_cli.protocol import Op

        client = transport.Client(config.Paths(home), auto_start=False)
        try:
            listed = client.call(Op.TUNNEL_LIST, {}, timeout=10.0)
            for item in listed.get("items") or []:
                tunnel_id = str((item or {}).get("tunnel_id") or "")
                if not tunnel_id:
                    continue
                try:
                    client.call(
                        Op.TUNNEL_CLOSE,
                        {"tunnel_id": tunnel_id, "reason": "cleanup test"},
                        timeout=10.0,
                    )
                except Exception:
                    continue
        finally:
            try:
                client.close()
            except Exception:
                pass
    except Exception:
        pass


def cleanup_tunnels(tgc: Any) -> None:
    """Cierra túneles/registros residuales sin tocar ~/.tgc real."""
    try:
        result = tgc.run("tunnel", "list", "--json", timeout=20)
        if result.code == 0:
            items = result.json().get("items") or []
            for item in items:
                tunnel_id = item.get("tunnel_id")
                if tunnel_id:
                    tgc.run("tunnel", "stop", str(tunnel_id), "--json", timeout=20)
    except Exception:
        pass
    _cleanup_daemon_tunnels(Path(tgc.home))
    for path in registry_files(tgc.home):
        try:
            path.unlink()
        except OSError:
            pass


def bot_messages(fake: Any, since: int = 0) -> list[Any]:
    return [
        entry for entry in fake.sent[since:] if entry["method"] == "sendMessage"
    ]


def bot_edits(fake: Any, message_id: int, since: int = 0) -> list[Any]:
    return [
        entry
        for entry in fake.sent[since:]
        if entry["method"] == "editMessageText" and entry["message_id"] == message_id
    ]


def wait_bot_message(
    fake: Any,
    text_contains: str,
    *,
    since: int = 0,
    timeout: float = 25.0,
) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for entry in bot_messages(fake, since):
            if text_contains in (entry.get("text") or ""):
                return entry
        time.sleep(0.02)
    raise TimeoutError(
        f"no llegó mensaje del bot con {text_contains!r}; últimos: "
        f"{[(e.get('text') or '')[:60] for e in bot_messages(fake, since)[-8:]]}"
    )


def wait_bot_method(
    fake: Any,
    method: str,
    *,
    since: int = 0,
    timeout: float = 25.0,
) -> Any:
    """Espera una llamada del bot con un método concreto (sendPhoto, ...)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for entry in fake.sent[since:]:
            if entry.get("method") == method:
                return entry
        time.sleep(0.02)
    raise TimeoutError(
        f"sin llamada {method!r}; métodos: "
        f"{[entry.get('method') for entry in fake.sent[since:]][-10:]}"
    )


def wait_bot_edit(
    fake: Any,
    message_id: int,
    text_contains: str = "",
    *,
    since: int = 0,
    timeout: float = 25.0,
) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        edits = bot_edits(fake, message_id, since)
        for entry in reversed(edits):
            if text_contains in (entry.get("text") or ""):
                return entry
        time.sleep(0.02)
    raise TimeoutError(
        f"sin edición de {message_id} con {text_contains!r}; ediciones: "
        f"{[(e.get('text') or '')[:60] for e in bot_edits(fake, message_id, since)]}"
    )


def strip_html(text: str | None) -> str:
    raw = re.sub(r"<[^>]+>", "", str(text or ""))
    return raw.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
