#!/usr/bin/env python
"""Prueba E2E REAL contra api.telegram.org (opcional; requiere tu móvil).

Este script no es parte de la suite (la suite usa una Bot API falsa y no toca la
red). Sirve para la aceptación final: vincula un bot de verdad y comprueba que
los mensajes llegan a tu Telegram.

Requisitos:
  * Un bot creado con @BotFather y su token en la variable TGC_BOT_TOKEN
    (o en un archivo indicado con --token-file).
  * Tu móvil con Telegram para pulsar Start y responder.

Uso:

    set TGC_BOT_TOKEN=123456:ABC...        # PowerShell: $env:TGC_BOT_TOKEN="..."
    python scripts/e2e_live.py
    python scripts/e2e_live.py --home .scratch/live --timeout 120

Pasos: `tgc set token` (guarda el bot en ~/.tgc/key.token) -> `tgc login`
(te muestra deep link/QR/código para fijar la cuenta destino en secrets.json) ->
`tgc send` -> `tgc ask` (te pide pulsar un botón, con timeout) -> status/doctor ->
`tgc notify done` -> `tgc stop`.

Si algo falla, el script imprime el comando exacto y su salida para diagnosticar.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from typing import Any

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CODE_RE = re.compile(r"C[oó]digo de vinculaci[oó]n:\s*([A-Z0-9]{6,12})")


def _banner(text: str) -> None:
    print()
    print("=" * 70)
    print(f"  {text}")
    print("=" * 70)


def _cli(env: dict[str, str], *args: str, timeout: float = 180.0, json_mode: bool = True):
    argv = [sys.executable, "-m", "telegram_cli", *args]
    if json_mode:
        argv.append("--json")
    return subprocess.run(
        argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=env, cwd=ROOT, timeout=timeout,
    )


def _json(proc: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    try:
        return json.loads(proc.stdout or "{}")
    except Exception:
        return {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="E2E real opcional de telegram-cli.")
    parser.add_argument("--home", help="TGC_HOME a usar (por defecto uno temporal)")
    parser.add_argument("--token-file", help="archivo con el token del bot")
    parser.add_argument("--timeout", type=float, default=180.0,
                        help="segundos para vincular y para el ask (por defecto 180)")
    parser.add_argument("--skip-link", action="store_true",
                        help="el bot ya está vinculado en --home: no re-vincular")
    args = parser.parse_args(argv)

    token = (os.environ.get("TGC_BOT_TOKEN") or "").strip()
    if not token and args.token_file:
        try:
            token = open(args.token_file, encoding="utf-8").read().strip()
        except OSError as exc:
            print(f"No se pudo leer --token-file: {exc}")
    if not token:
        print("SKIP: falta TGC_BOT_TOKEN (o --token-file).")
        print("Este script es la prueba real opcional; la suite no lo necesita.")
        print('  PowerShell: $env:TGC_BOT_TOKEN="123456:ABC..."; python scripts/e2e_live.py')
        return 0

    home = args.home or os.path.join(
        tempfile.gettempdir(), f"tgc-live-{os.getpid()}-{int(time.time())}"
    )
    os.makedirs(home, exist_ok=True)
    env = dict(os.environ, TGC_HOME=home, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    print(f"TGC_HOME: {home}")
    failures: list[str] = []

    # 1) token del bot (getMe) → ~/.tgc/key.token
    _banner("1/6 · Guardar el token del bot (tgc set token)")
    proc = _cli(env, "set", "token", token, "--json")
    data = _json(proc)
    if proc.returncode != 0 or not data.get("ok"):
        failures.append("set token")
        print(f"  ERROR: set token exit {proc.returncode}: {data}")
    else:
        bot = data.get("bot") or {}
        print(f"  OK: @{bot.get('username')} -> {data.get('token_file')} "
              f"(cifrado: {data.get('encrypted')})")

    # 2) login: la cuenta destino recibe los mensajes (~/.tgc/secrets.json)
    if args.skip_link:
        _banner("2/6 · Login (--skip-link: ya logueado)")
    else:
        _banner("2/6 · Login: escanea el QR o abre el enlace y pulsa Start")
        proc = subprocess.Popen(
            [sys.executable, "-m", "telegram_cli", "--json", "login",
             "--method", "code", "--timeout", str(int(args.timeout))],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding="utf-8", errors="replace", env=env, cwd=ROOT,
        )
        code_seen: list[str] = []

        def pump() -> None:
            assert proc.stderr is not None
            try:
                for line in proc.stderr:
                    print(f"  | {line.rstrip()}")
                    match = CODE_RE.search(line)
                    if match:
                        code_seen.append(match.group(1))
            except ValueError:
                pass

        import threading

        threading.Thread(target=pump, daemon=True).start()
        try:
            out, _ = proc.communicate(timeout=args.timeout + 30)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, _ = proc.communicate()
        try:
            data = json.loads(out or "{}")
        except Exception:
            data = {}
        if proc.returncode != 0 or not data.get("ok"):
            failures.append("login")
            print(f"  ERROR: login exit {proc.returncode}: {data}")
        else:
            print(f"  OK: sesion de {(data.get('owner') or {}).get('username')} en "
                  f"{data.get('secrets_file')} (bot @{data.get('bot_username')})")

    # 3) send
    _banner("3/6 · Enviar un mensaje (debe llegar a tu móvil)")
    proc = _cli(env, "send", "✅ e2e_live: mensaje de prueba de telegram-cli")
    data = _json(proc)
    if proc.returncode != 0 or not data.get("ok"):
        failures.append("send")
        print(f"  ERROR: {proc.returncode}: {data}")
    else:
        print(f"  OK: message_ids={data.get('message_ids')}")

    # 4) ask real encadenado (requiere que el humano pulse botones)
    _banner("4/6 · Preguntas encadenadas: responde las 2 en tu móvil")
    proc = _cli(env, "ask", "¿Funciona telegram-cli?",
                "--option", "si,Sí, funciona", "--option", "no,No funciona",
                "--next", "¿Te gusta el formato de preguntas encadenadas?",
                "--option", "si,Sí", "--option", "no,No",
                "--timeout", str(int(args.timeout)))
    data = _json(proc)
    responses = data.get("responses") or []
    if proc.returncode != 0 or data.get("status") != "answered" or len(responses) < 2:
        failures.append("ask")
        print(f"  ERROR/tiempo agotado: {proc.returncode}: {data}")
    else:
        print("  OK: respuestas -> " + ", ".join(
            f"{r.get('question')}: {r.get('value') or r.get('text')}" for r in responses))

    # 5) status/doctor y 6) notify + limpieza
    _banner("5/6 · Diagnóstico (status/doctor)")
    for args_list in (("status",), ("doctor",)):
        proc = _cli(env, *args_list)
        data = _json(proc)
        interesting = data.get("checks") or []
        summary = data.get("session") or data.get("daemon") or data
        print(f"  {args_list[0]}: ok={data.get('ok')} "
              f"logged_in={data.get('logged_in')} "
              f"healthy={data.get('healthy')}")
        if interesting:
            bad = [c for c in interesting if c.get("status") != "ok"]
            for check in bad:
                print(f"    [{check.get('status')}] {check.get('name')}: {check.get('detail')}")
        elif isinstance(summary, dict) and summary:
            print(f"    session: { {k: summary.get(k) for k in ('logged_in', 'method', 'owner')} }")

    _banner("6/6 · Notificación de fin y parada del daemon")
    proc = _cli(env, "notify", "done", "e2e_live completado",
                "--duration", "5", "--details", "prueba=real")
    if proc.returncode != 0:
        failures.append("notify")
        print(f"  ERROR: {proc.returncode}: {_json(proc)}")
    else:
        print("  OK: notificación enviada")
    _cli(env, "stop", timeout=30, json_mode=False)

    print()
    if failures:
        print("RESULTADO: FAIL ->", ", ".join(failures))
        print("Revisa `tgc logs --lines 100` y `tgc doctor --json` en", home)
        return 1
    print("RESULTADO: PASS (revisa tu móvil: mensaje, pregunta y notificación)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
