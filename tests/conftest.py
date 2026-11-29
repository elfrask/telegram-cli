"""Fixtures y utilidades comunes de la suite de ``telegram-cli``.

Reglas que se respetan aquí:

* **Cero red externa**: la Bot API es ``tests/fake_bot_api.FakeBot``.
* **Cero contacto con ``~/.telegram-cli`` real**: cada test usa su propio
  ``TGC_HOME`` bajo ``tmp_path``.
* **Cero procesos huérfanos**: al terminar cada test se parada el daemon por su
  ``runtime/daemon.json`` (SIGTERM y, si no muere, ``taskkill /F`` en Windows).
* Sin ``sleep`` largos: todas las esperas son sondeos con deadline corto.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

import pytest

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
for _path in (str(REPO_ROOT), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

# Deadlines: suficientes para arrancar daemon/procesos en frío, cortos para que
# un fallo no deje la suite colgada.
LINK_TIMEOUT = 40.0
CMD_TIMEOUT = 30.0
WAIT_TIMEOUT = 15.0
DAEMON_BOOT_TIMEOUT = 25.0

_CODE_RE = re.compile(r"C[óo]digo de vinculaci[óo]n:\s*([A-Z0-9]{8})")
# Alias por si el CLI usa el texto sin acentos (consola cp1252).
_CODE_RE_ASCII = re.compile(r"Codigo de vinculacion:\s*([A-Z0-9]{8})")


# ---------------------------------------------------------------------------
# Utilidades genéricas
# ---------------------------------------------------------------------------
def wait_for(
    predicate: Callable[[], Any],
    timeout: float = WAIT_TIMEOUT,
    *,
    interval: float = 0.02,
    message: str = "condición no cumplida",
) -> Any:
    """Sondea ``predicate`` hasta que sea verdadero o expire el deadline."""
    deadline = time.monotonic() + max(0.0, timeout)
    last_error: BaseException | None = None
    while True:
        try:
            value = predicate()
            if value:
                return value
        except BaseException as exc:  # pragma: no cover - diagnóstico
            last_error = exc
        if time.monotonic() >= deadline:
            detail = f" ({last_error})" if last_error else ""
            raise TimeoutError(f"{message} en {timeout}s{detail}")
        time.sleep(min(interval, max(0.0, deadline - time.monotonic())))


def json_stdout(result: "CliResult") -> Any:
    """Extrae el JSON de stdout (el CLI lo imprime como bloque o línea)."""
    text = (result.stdout or "").strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        return json.loads(text[start : end + 1])
    raise AssertionError(
        f"stdout no contiene JSON válido:\n--- stdout ---\n{text}\n"
        f"--- stderr ---\n{result.stderr}"
    )


# Raíz de temporales de la suite: SIEMPRE dentro del workspace. El temp del
# sistema puede estar bloqueado por el sandbox de la sesión y, además, deja
# basura fuera del repo si el test se cae. Se limpia por test.
_WORKSPACE_TMP_ROOT = REPO_ROOT / ".tmp" / "pytest"


@pytest.fixture()
def tmp_path(request: pytest.FixtureRequest) -> Iterator[Path]:
    """``tmp_path`` aislado bajo ``<repo>/.tmp/pytest`` (sandbox-safe)."""
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", request.node.nodeid).strip("-")
    name = (safe[-100:] or "test").strip("-")
    path = _WORKSPACE_TMP_ROOT / f"{name}-{uuid.uuid4().hex[:10]}"
    path.mkdir(parents=True, exist_ok=True)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def make_env(home: Path, api_base: str | None = None) -> dict[str, str]:
    """Entorno limpio para subprocesos del producto (sin TGC_* heredados)."""
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("TGC_")}
    env.update(
        {
            "TGC_HOME": str(home),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
            "PYTHONUNBUFFERED": "1",
            "NO_COLOR": "1",
            "TERM": "dumb",
            # Nunca debe usarse el home real ni el token real del entorno.
            "TGC_JSON": "0",
        }
    )
    env.pop("TGC_BOT_TOKEN", None)
    if api_base:
        env["TGC_API_BASE"] = api_base
    return env


# ---------------------------------------------------------------------------
# Limpieza de procesos
# ---------------------------------------------------------------------------
def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            handle = kernel32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                exit_code = wintypes.DWORD()
                ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
                return bool(ok) and exit_code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            pass
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def kill_pid(pid: int) -> None:
    """Mata un proceso por PID, forzando en Windows si hace falta."""
    if not pid_alive(pid):
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
    try:
        wait_for(lambda: not pid_alive(pid), timeout=2.0, interval=0.05)
        return
    except TimeoutError:
        pass
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                capture_output=True,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    else:  # pragma: no cover - Windows es el objetivo
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def daemon_info(home: Path) -> dict[str, Any] | None:
    """Lee ``runtime/daemon.json`` (None si no existe o está corrupto)."""
    path = home / "runtime" / "daemon.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def daemon_pid(home: Path) -> int | None:
    info = daemon_info(home)
    if not info:
        return None
    try:
        pid = int(info.get("pid"))
    except (TypeError, ValueError):
        return None
    return pid if pid_alive(pid) else None


def stop_daemon_hard(home: Path) -> None:
    """Para el daemon del ``home`` (IPC shutdown, SIGTERM y kill de respaldo)."""
    # 1) Intento limpio por IPC si el producto ya es importable.
    try:
        from telegram_cli.config import Paths  # noqa: WPS433 (import perezoso)
        from telegram_cli.transport import Client

        paths = Paths(home)
        client = Client(paths, auto_start=False)
        try:
            client.call("shutdown", timeout=3)
        finally:
            try:
                client.close()
            except Exception:
                pass
    except Exception:
        pass

    info = daemon_info(home)
    if not info:
        return
    try:
        pid = int(info.get("pid"))
    except (TypeError, ValueError):
        return
    kill_pid(pid)
    # Espera breve a que desaparezca daemon.json (el daemon lo borra al salir).
    try:
        wait_for(
            lambda: not (home / "runtime" / "daemon.json").exists() or not pid_alive(pid),
            timeout=3.0,
            interval=0.05,
        )
    except TimeoutError:
        pass


def cleanup_home(home: Path) -> None:
    """Para cualquier daemon y borra el home temporal del test."""
    stop_daemon_hard(home)
    shutil.rmtree(home, ignore_errors=True)


# ---------------------------------------------------------------------------
# Ejecución del CLI como subproceso
# ---------------------------------------------------------------------------
class CliResult:
    """Resultado de una ejecución del CLI."""

    def __init__(self, args: Iterable[str], completed: subprocess.CompletedProcess[str]):
        self.args = list(args)
        self.code = completed.returncode
        self.stdout = completed.stdout or ""
        self.stderr = completed.stderr or ""

    def __repr__(self) -> str:  # pragma: no cover - ayuda de fallo
        return (
            f"CliResult(args={self.args!r}, code={self.code}, "
            f"stdout={self.stdout!r}, stderr={self.stderr!r})"
        )

    @property
    def output(self) -> str:
        return self.stdout + self.stderr

    def json(self) -> Any:
        return json_stdout(self)

    def assert_ok(self, *, code: int = 0) -> "CliResult":
        assert self.code == code, (
            f"exit {self.code} != {code} para {self.args}\n"
            f"stdout: {self.stdout}\nstderr: {self.stderr}"
        )
        return self

    def assert_fail(self, *, code: int) -> "CliResult":
        assert self.code == code, (
            f"exit {self.code} != {code} para {self.args}\n"
            f"stdout: {self.stdout}\nstderr: {self.stderr}"
        )
        return self


class CliProcess:
    """Proceso CLI vivo con lectura de stdout/stderr en hilos."""

    def __init__(self, args: list[str], proc: subprocess.Popen[str], env: dict[str, str]):
        self.args = list(args)
        self.proc = proc
        self.env = env
        self.stdout_lines: list[str] = []
        self.stderr_lines: list[str] = []
        self._lock = threading.Lock()
        self._threads = [
            threading.Thread(target=self._pump, args=(proc.stdout, self.stdout_lines), daemon=True),
            threading.Thread(target=self._pump, args=(proc.stderr, self.stderr_lines), daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    def _pump(self, stream: Any, sink: list[str]) -> None:
        if stream is None:
            return
        try:
            for line in iter(stream.readline, ""):
                with self._lock:
                    sink.append(line)
        except (ValueError, OSError):
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    # -- lectura ------------------------------------------------------------
    @property
    def pid(self) -> int | None:
        return self.proc.pid

    def stdout_text(self) -> str:
        with self._lock:
            return "".join(self.stdout_lines)

    def stderr_text(self) -> str:
        with self._lock:
            return "".join(self.stderr_lines)

    def output_text(self) -> str:
        return self.stdout_text() + self.stderr_text()

    def wait_for_output(self, pattern: str | re.Pattern[str], timeout: float = WAIT_TIMEOUT) -> re.Match[str]:
        """Espera a que stdout+stderr acumulados casen con ``pattern``."""
        regex = re.compile(pattern) if isinstance(pattern, str) else pattern
        deadline = time.monotonic() + timeout

        def find() -> re.Match[str] | None:
            return regex.search(self.output_text())

        while True:
            match = find()
            if match:
                return match
            if self.proc.poll() is not None:
                match = find()
                if match:
                    return match
                raise AssertionError(
                    f"el proceso terminó (exit {self.proc.returncode}) sin casar {regex.pattern!r}\n"
                    f"stdout: {self.stdout_text()}\nstderr: {self.stderr_text()}"
                )
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"no apareció {regex.pattern!r} en {timeout}s\n"
                    f"stdout: {self.stdout_text()}\nstderr: {self.stderr_text()}"
                )
            time.sleep(0.02)

    def wait(self, timeout: float = CMD_TIMEOUT) -> CliResult:
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.kill()
            raise
        for thread in self._threads:
            thread.join(timeout=2.0)
        return CliResult(
            self.args,
            subprocess.CompletedProcess(
                args=self.args,
                returncode=self.proc.returncode,
                stdout=self.stdout_text(),
                stderr=self.stderr_text(),
            ),
        )

    def poll(self) -> int | None:
        return self.proc.poll()

    def terminate(self) -> None:
        if self.proc.poll() is None:
            try:
                self.proc.terminate()
            except OSError:
                pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.kill()
        finally:
            for thread in self._threads:
                thread.join(timeout=1.0)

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

    def __enter__(self) -> "CliProcess":
        return self

    def __exit__(self, *exc_info: object) -> None:
        if self.proc.poll() is None:
            self.kill()


class TgcContext:
    """Home temporal + entorno + acceso al CLI y a la Bot API falsa."""

    def __init__(self, home: Path, env: dict[str, str], fake: Any):
        self.home = home
        self.env = env
        self.fake = fake
        self._live: list[CliProcess] = []

    # -- lanzadores ---------------------------------------------------------
    def start(self, *args: str) -> CliProcess:
        cmd = [sys.executable, "-m", "telegram_cli", *args]
        proc = subprocess.Popen(
            cmd,
            cwd=str(REPO_ROOT),
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        handle = CliProcess(list(args), proc, self.env)
        self._live.append(handle)
        return handle

    def run(
        self,
        *args: str,
        timeout: float = CMD_TIMEOUT,
        input_text: str | None = None,
        devnull_stdin: bool = False,
    ) -> CliResult:
        cmd = [sys.executable, "-m", "telegram_cli", *args]
        stdin = subprocess.DEVNULL if devnull_stdin else None
        completed = subprocess.run(
            cmd,
            cwd=str(REPO_ROOT),
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            input=input_text,
            stdin=stdin,
        )
        return CliResult(args, completed)

    def run_json(self, *args: str, timeout: float = CMD_TIMEOUT) -> tuple[CliResult, Any]:
        result = self.run(*args, "--json", timeout=timeout)
        return result, result.json()

    # -- vinculación --------------------------------------------------------
    def link(
        self,
        *,
        token: str | None = None,
        method: str = "token",
        extra: Iterable[str] = (),
        timeout: float = LINK_TIMEOUT,
        expect_code: int = 0,
    ) -> CliResult:
        """Ejecuta ``tgc link``, coge el código del stderr y simula ``/start``."""
        token = token or self.fake.token
        args = ["link", "--method", method, "--token", token, *extra]
        process = self.start(*args)
        try:
            match = self.wait_for_code(process, timeout=timeout)
            self.fake.send_text(f"/start {match.group(1)}")
            result = process.wait(timeout=timeout)
        except BaseException:
            process.kill()
            raise
        assert result.code == expect_code, (
            f"link: exit {result.code} != {expect_code}\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
        return result

    def wait_for_code(self, process: CliProcess, *, timeout: float = LINK_TIMEOUT) -> re.Match[str]:
        deadline = time.monotonic() + timeout
        while True:
            match = _CODE_RE.search(process.output_text()) or _CODE_RE_ASCII.search(
                process.output_text()
            )
            if match:
                return match
            if process.poll() is not None:
                raise AssertionError(
                    f"el CLI terminó sin imprimir el código de vinculación "
                    f"(exit {process.poll()})\nstdout: {process.stdout_text()}\n"
                    f"stderr: {process.stderr_text()}"
                )
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"sin código de vinculación en {timeout}s\n"
                    f"stdout: {process.stdout_text()}\nstderr: {process.stderr_text()}"
                )
            time.sleep(0.02)

    # -- autenticación en dos pasos (v1.1) ----------------------------------
    def set_token(
        self,
        token: str | None = None,
        *,
        extra: Iterable[str] = (),
        timeout: float = CMD_TIMEOUT,
    ) -> CliResult:
        """Ejecuta ``tgc set token`` con ``--json`` (no valida nada aquí)."""
        args = ["set", "token"]
        if token is not None:
            args.append(token)
        args.extend(str(item) for item in extra)
        args.append("--json")
        return self.run(*args, timeout=timeout)

    def login(
        self,
        *,
        token: str | None = None,
        method: str = "code",
        extra: Iterable[str] = (),
        timeout: float = LINK_TIMEOUT,
        expect_code: int = 0,
        wait_code: bool = True,
    ) -> CliResult:
        """Ejecuta ``tgc login``, coge el código del stderr y simula ``/start``."""
        args = ["login", "--method", method]
        if token is not None:
            args.append("--token")
            args.append(token)
        args.extend(str(item) for item in extra)
        process = self.start(*args)
        try:
            if wait_code:
                match = self.wait_for_code(process, timeout=timeout)
                self.fake.send_text(f"/start {match.group(1)}")
            result = process.wait(timeout=timeout)
        except BaseException:
            process.kill()
            raise
        assert result.code == expect_code, (
            f"login: exit {result.code} != {expect_code}\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
        return result

    def logout(
        self,
        *,
        delete_all: bool = False,
        extra: Iterable[str] = (),
        timeout: float = CMD_TIMEOUT,
    ) -> CliResult:
        args = ["logout", "--yes"]
        if delete_all:
            args.append("--all")
        args.extend(str(item) for item in extra)
        args.append("--json")
        return self.run(*args, timeout=timeout)

    # -- almacenamiento v1.1 ------------------------------------------------
    @property
    def paths(self) -> Any:
        from telegram_cli import config

        try:
            return config.Paths(self.home)
        except TypeError:  # pragma: no cover - firma antigua
            return config.Paths()

    @property
    def token_file(self) -> Path:
        """``key.token`` (texto plano o blob AES-GCM)."""
        return Path(getattr(self.paths, "token_file", self.home / "key.token"))

    @property
    def secrets_file(self) -> Path:
        """``secrets.json`` (sesión, nunca contiene el token)."""
        return Path(getattr(self.paths, "secrets_file", self.home / "secrets.json"))

    @property
    def legacy_link_file(self) -> Path:
        return Path(getattr(self.paths, "legacy_link_file", self.home / "link.json"))

    @property
    def backups_dir(self) -> Path:
        return Path(getattr(self.paths, "backups_dir", self.home / "backups"))

    def token_raw(self) -> str | None:
        """Contenido crudo de ``key.token`` (``None`` si no existe)."""
        try:
            return self.token_file.read_text(encoding="utf-8").strip()
        except OSError:
            return None

    def token_plain(self) -> str | None:
        """Token en claro (descifra ``key.token`` si es un blob)."""
        raw = self.token_raw()
        if raw is None:
            return None
        if raw.startswith("{"):
            from telegram_cli import crypto

            return crypto.decrypt_secret(self.paths, json.loads(raw))
        return raw

    def token_blob(self) -> dict[str, Any] | None:
        raw = self.token_raw()
        if raw and raw.startswith("{"):
            try:
                data = json.loads(raw)
            except ValueError:
                return None
            return data if isinstance(data, dict) else None
        return None

    def secrets_data(self) -> dict[str, Any]:
        try:
            data = json.loads(self.secrets_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def session_data(self) -> dict[str, Any] | None:
        session = self.secrets_data().get("session")
        return session if isinstance(session, dict) else None

    def backup_dirs(self) -> list[Path]:
        if not self.backups_dir.is_dir():
            return []
        return sorted(path for path in self.backups_dir.iterdir() if path.is_dir())

    # -- estado -------------------------------------------------------------
    def link_data(self) -> dict[str, Any]:
        """Vista compuesta de credenciales (key.token + secrets.json).

        En v1.1 NUNCA se lee ``link.json`` (salvo en el test de migración, que
        usa ``legacy_link_file``). Se mantienen las claves de conveniencia que
        usan los E2E (``owner``, ``bot_username``...) para no duplicar lógica.
        """
        raw = self.token_raw()
        secrets = self.secrets_data()
        if raw is not None or secrets:
            blob = self.token_blob()
            session = secrets.get("session") if isinstance(secrets.get("session"), dict) else {}
            bot = session.get("bot") if isinstance(session.get("bot"), dict) else {}
            owner = session.get("owner")
            logged_in_at = session.get("logged_in_at")
            return {
                "version": secrets.get("version", 1),
                "api_base": secrets.get("api_base"),
                "bot_id": bot.get("id"),
                "bot_username": bot.get("username"),
                "bot_name": bot.get("name"),
                "owner": owner,
                "method": session.get("method"),
                "logged_in_at": logged_in_at,
                # alias compatibles con los tests v1.0
                "linked_at": logged_in_at,
                "link_method": session.get("method"),
                "token_enc": blob,
                "token_encrypted": bool(blob),
                "token_fingerprint": session.get("token_fingerprint"),
                "token_present": raw is not None,
                "session": session,
                "secrets": secrets,
            }
        # Compat temporal: layout v1.0 mientras los módulos migran.
        legacy = self.home / "link.json"
        assert legacy.exists(), f"no hay credenciales en {self.home}"
        return json.loads(legacy.read_text(encoding="utf-8"))

    def state_data(self) -> dict[str, Any]:
        path = self.home / "state.json"
        if not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))

    def daemon_info(self) -> dict[str, Any] | None:
        return daemon_info(self.home)

    def daemon_pid(self) -> int | None:
        return daemon_pid(self.home)

    def stop_daemon(self) -> None:
        stop_daemon_hard(self.home)

    # -- limpieza -----------------------------------------------------------
    def cleanup(self) -> None:
        for process in self._live:
            if process.poll() is None:
                process.kill()
        self._live.clear()
        cleanup_home(self.home)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
@pytest.fixture()
def fake_bot():
    """Bot API falsa arrancada en un puerto efímero."""
    from fake_bot_api import FakeBot

    bot = FakeBot()
    try:
        yield bot
    finally:
        bot.close()


@pytest.fixture()
def tgc(tmp_path: Path, fake_bot: Any):
    """Contexto CLI con TGC_HOME temporal y TGC_API_BASE apuntando al fake."""
    home = tmp_path / "tgc-home"
    home.mkdir(parents=True, exist_ok=True)
    env = make_env(home, fake_bot.base_url)
    context = TgcContext(home, env, fake_bot)
    try:
        yield context
    finally:
        context.cleanup()


@pytest.fixture()
def linked(tgc: TgcContext):
    """Contexto ya vinculado con el owner simulado del fake."""
    tgc.link()
    return tgc


# ---------------------------------------------------------------------------
# Fixtures compartidas por módulo (E2E rápidos: se vincula una sola vez)
# ---------------------------------------------------------------------------
def _shared_root(name: str) -> Path:
    root = _WORKSPACE_TMP_ROOT / f"shared-{name}-{uuid.uuid4().hex[:8]}"
    (root / "home").mkdir(parents=True, exist_ok=True)
    return root


@pytest.fixture(scope="module")
def shared_fake():
    """Una única Bot API falsa por módulo de tests."""
    from fake_bot_api import FakeBot

    bot = FakeBot()
    try:
        yield bot
    finally:
        bot.close()


@pytest.fixture(scope="module")
def shared_linked(shared_fake: Any, request: pytest.FixtureRequest):
    """``TgcContext`` vinculado una sola vez por módulo (link real por CLI)."""
    module_name = re.sub(r"[^A-Za-z0-9_.-]+", "-", request.node.name)[-60:]
    root = _shared_root(module_name)
    home = root / "home"
    env = make_env(home, shared_fake.base_url)
    context = TgcContext(home, env, shared_fake)
    try:
        context.link()
        yield context
    finally:
        context.cleanup()


@pytest.fixture()
def linked_ctx(shared_linked: TgcContext):
    """Home compartido del módulo.

    El daemon se deja vivo entre tests del mismo módulo (arrancarlo cuesta ~1,5 s
    por test y la suite debe ser rápida). Se para y se borra el home al terminar
    el módulo, dentro de ``shared_linked``. Los tests usan marcadores únicos para
    no confundir mensajes de otros tests.
    """
    return shared_linked
