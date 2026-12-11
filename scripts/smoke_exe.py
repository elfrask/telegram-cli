#!/usr/bin/env python
"""Smoke test end-to-end del EXE congelado de ``tgc`` (Windows).

Comprueba lo que de verdad demuestra que el soporte ``frozen`` funciona:

1. ``tgc.exe version --json`` / ``--help`` / ``capabilities --json``.
2. ``tgc.exe server --json`` con un ``TGC_HOME`` temporal vinculado contra la
   Bot API falsa de ``tests/``: esto **arranca el daemon real** con
   ``spawn_daemon``, que en un EXE se relanza a si mismo como
   ``tgc.exe __daemon-bootstrap`` (sin interprete Python).
3. ``tgc.exe status --json`` responde ``running: true`` (IPC vivo), y
   ``tgc.exe skill``/``inbox list``/``server status`` validan los datos
   empaquetados y la bandeja.
4. ``tgc.exe server shutdown --json`` lo para y ``status`` vuelve a
   ``running: false``.

Uso::

    python scripts/smoke_exe.py --exe dist/tgc.exe
    python scripts/smoke_exe.py --exe dist/tgc/tgc.exe --timeout 90 --keep-home

Sin red externa: usa ``tests/fake_bot_api.FakeBot`` (127.0.0.1 efimero).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
TESTS_DIR = ROOT / "tests"
for _path in (str(ROOT), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from tests.fake_bot_api import FakeBot  # noqa: E402
from telegram_cli import config, crypto  # noqa: E402
from telegram_cli.protocol import VERSION, LinkInfo, Owner  # noqa: E402

FAILED = 0
_LAST_ERRORS: list[str] = []


def _check(condition: bool, message: str) -> None:
    global FAILED
    if condition:
        print(f"  OK  {message}")
    else:
        FAILED += 1
        print(f"  FAIL {message}", file=sys.stderr)


def _load_json(text: str) -> Any:
    """El CLI en modo JSON imprime solo el objeto, pero toleramos ruido."""
    text = (text or "").strip()
    try:
        return json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            return json.loads(text[start : end + 1])
        raise


def _run(
    exe: Path, args: list[str], env: dict[str, str], timeout: float
) -> tuple[int, str, str]:
    completed = subprocess.run(
        [str(exe), *args],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if completed.returncode != 0 and (completed.stderr or "").strip():
        first_line = completed.stderr.strip().splitlines()[0]
        _LAST_ERRORS.append(f"tgc.exe {' '.join(args)}: {first_line}")
    return completed.returncode, completed.stdout, completed.stderr


def _prepare_home(home: Path, api_base: str, token: str) -> config.Paths:
    """Crea un hogar ya vinculado (token + sesion) contra la API falsa."""
    paths = config.Paths(home)
    paths.ensure()
    link = LinkInfo(
        version=1,
        bot_id=1,
        bot_username="tgc_smoke_bot",
        bot_name="TGC Smoke",
        linked_at=time.time(),
        link_method="smoke",
        api_base=api_base,
        owner=Owner(
            user_id=4242,
            chat_id=4242,
            username="smoke_owner",
            first_name="Smoke",
            linked_at=time.time(),
            link_method="smoke",
        ),
        token_enc={"v": 1, "alg": crypto.ALG_PLAIN_B64, "data": crypto.b64e(token.encode())},
    )
    config.save_link(paths, link)
    return paths


def _tail_log(home: Path, lines: int = 25) -> str:
    log_file = home / "logs" / "daemon.log"
    try:
        text = log_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "(sin logs/daemon.log)"
    return "\n".join(text.splitlines()[-lines:])


def _daemon_alive(home: Path) -> bool:
    try:
        info = json.loads((home / "runtime" / "daemon.json").read_text(encoding="utf-8"))
        pid = int(info.get("pid") or 0)
    except (OSError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            handle = kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return False
            try:
                code = wintypes.DWORD()
                ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
                return bool(ok) and code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _force_stop(home: Path) -> None:
    try:
        info = json.loads((home / "runtime" / "daemon.json").read_text(encoding="utf-8"))
        pid = int(info.get("pid") or 0)
    except (OSError, ValueError):
        return
    if pid <= 0:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
        else:  # pragma: no cover - el EXE de esta tarea es Windows
            os.kill(pid, 15)
    except (OSError, subprocess.SubprocessError):
        pass


def run(exe: Path, home: Path, timeout: float) -> int:
    bot = FakeBot()
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("TGC_")}
    env.update(
        {
            "TGC_HOME": str(home),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
            "NO_COLOR": "1",
            "TGC_JSON": "0",
        }
    )
    try:
        print(f"[smoke] exe={exe}")
        print(f"[smoke] home={home}")
        print(f"[smoke] fake bot API={bot.base_url}")
        _prepare_home(home, bot.base_url, bot.token)

        code, out, err = _run(exe, ["version", "--json"], env, timeout)
        version = _load_json(out) if code == 0 else {}
        _check(code == 0, f"version --json exit={code}")
        _check(version.get("version") == VERSION, f"version del EXE = {version.get('version')} (esperado {VERSION})")

        code, out, err = _run(exe, ["--help"], env, timeout)
        _check(code == 0, "--help exit=0")

        code, out, err = _run(exe, ["capabilities", "--json"], env, timeout)
        caps = _load_json(out) if code == 0 else {}
        _check(code == 0 and bool(caps.get("ok")), "capabilities --json ok")
        _check(isinstance(caps.get("count"), int) and caps["count"] >= 20, f"capabilities.count = {caps.get('count')}")
        help_text = str(caps)
        _check("daemon-bootstrap" not in help_text, "flag interno fuera de capabilities")

        # Datos empaquetados: skill copiada junto al paquete.
        code, out, err = _run(exe, ["skill"], env, timeout)
        _check(code == 0 and "tgc server" in out, "skill (SKILL.md empaquetado)")
        code, out, err = _run(exe, ["skill", "--json"], env, timeout)
        skill_json = _load_json(out) if code == 0 and out.strip() else {}
        _check(bool(skill_json.get("content")), "skill --json devuelve el contenido")

        # --- el punto clave: `server` arranca el daemon congelado (spawn) ----
        code, out, err = _run(exe, ["server", "--json"], env, max(timeout, 60.0))
        served = _load_json(out) if code == 0 and out.strip() else {}
        _check(code == 0 and bool(served.get("ok")), f"server --json exit={code} (spawn frozen)")
        _check(bool(served.get("started")) or bool(served.get("already_running")), "daemon arrancado")

        deadline = time.monotonic() + max(15.0, timeout / 2)
        status: dict[str, Any] = {}
        while time.monotonic() < deadline:
            code, out, err = _run(exe, ["status", "--json"], env, timeout)
            status = _load_json(out) if code == 0 and out.strip() else {}
            if status.get("running"):
                break
            time.sleep(0.5)
        _check(bool(status.get("running")), "status --json: daemon running")
        _check(_daemon_alive(home), "runtime/daemon.json con pid vivo (spawn frozen OK)")

        # --- estado del servidor y bandeja de entrada ------------------------
        code, out, err = _run(exe, ["server", "status", "--json"], env, timeout)
        server_status = _load_json(out) if code == 0 and out.strip() else {}
        _check(code == 0 and bool(server_status.get("running")), "server status --json running")
        _check("unread_messages" in server_status, "server status expone unread_messages")
        code, out, err = _run(exe, ["inbox", "list", "--json"], env, timeout)
        inbox = _load_json(out) if code == 0 and out.strip() else {}
        _check(code == 0 and bool(inbox.get("ok")), "inbox list --json ok")

        # --- parada ordenada por IPC -----------------------------------------
        code, out, err = _run(exe, ["server", "shutdown", "--json"], env, timeout)
        _check(code == 0, f"server shutdown --json exit={code}")
        deadline = time.monotonic() + max(10.0, timeout / 3)
        stopped = False
        while time.monotonic() < deadline:
            code, out, err = _run(exe, ["status", "--json"], env, timeout)
            current = _load_json(out) if code == 0 and out.strip() else {}
            if not current.get("running"):
                stopped = True
                break
            time.sleep(0.5)
        _check(stopped, "status --json tras server shutdown: sin daemon")
    finally:
        _force_stop(home)
        bot.close()

    if FAILED:
        if _LAST_ERRORS:
            print("\n[smoke] --- errores del EXE ---", file=sys.stderr)
            for message in _LAST_ERRORS[:5]:
                print(f"  {message}", file=sys.stderr)
        print("\n[smoke] --- logs/daemon.log (cola) ---", file=sys.stderr)
        print(_tail_log(home), file=sys.stderr)
        print(f"[smoke] FALLARON {FAILED} comprobaciones", file=sys.stderr)
        return 1
    print("[smoke] TODO OK: el EXE congelado arranca el daemon y responde por IPC.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="smoke_exe.py",
        description="Smoke test del EXE congelado de tgc (incluye daemon frozen real).",
    )
    parser.add_argument(
        "--exe",
        default=str(ROOT / "dist" / "tgc.exe"),
        help="ruta del EXE (por defecto dist/tgc.exe)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=60.0,
        metavar="S",
        help="timeout por comando en segundos (por defecto 60)",
    )
    parser.add_argument(
        "--home",
        default=None,
        metavar="DIR",
        help="TGC_HOME a usar (por defecto uno temporal bajo .tmp/)",
    )
    parser.add_argument(
        "--keep-home",
        action="store_true",
        help="no borrar el TGC_HOME temporal al terminar (para depurar)",
    )
    args = parser.parse_args(argv)

    exe = Path(args.exe)
    if not exe.is_absolute():
        exe = ROOT / exe
    exe = exe.resolve()
    if not exe.is_file():
        print(f"ERROR: no existe el EXE {exe}", file=sys.stderr)
        return 1

    if args.home:
        home = Path(args.home).resolve()
        cleanup = bool(args.keep_home)
    else:
        home = ROOT / ".tmp" / f"exe-smoke-{uuid.uuid4().hex[:8]}"
        cleanup = not bool(args.keep_home)
    if home.exists():
        shutil.rmtree(home, ignore_errors=True)
    home.mkdir(parents=True, exist_ok=True)

    try:
        return run(exe, home, max(5.0, float(args.timeout)))
    finally:
        if cleanup:
            shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
