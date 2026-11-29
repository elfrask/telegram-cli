"""Historial local de interacciones (``history.jsonl``).

Cada linea es un ``protocol.HistoryRecord`` serializado. Reglas:

* ``append`` es thread-safe y **redacta** antes de escribir (el historial nunca
  contiene tokens ni codigos de vinculacion).
* Rotacion simple de una generacion: al superar ``max_bytes`` el archivo pasa a
  ``history.jsonl.1`` (se reemplaza el anterior) y se empieza uno nuevo.
* ``tail`` tolera lineas corruptas y devuelve los ultimos registros validos.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

from . import config, crypto
from .protocol import HistoryRecord, to_dict

__all__ = ["History"]

log = logging.getLogger(__name__)


class History:
    """Cola append-only de ``HistoryRecord`` con rotacion por tamano."""

    def __init__(self, paths: config.Paths, *, max_bytes: int = 5_000_000) -> None:
        self.paths = paths
        self.path = Path(paths.history_file)
        self.max_bytes = max(64 * 1024, int(max_bytes))
        self._lock = threading.RLock()

    # ------------------------------------------------------------------
    def append(self, record: HistoryRecord) -> None:
        """Anade un registro (redactado) de forma thread-safe."""
        if not isinstance(record, HistoryRecord):
            raise TypeError("History.append espera un HistoryRecord")
        record.ts = float(record.ts or time.time())
        payload = self._sanitize(record)
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        raw = line.encode("utf-8")
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self._rotate_if_needed(len(raw))
                with open(self.path, "a+b") as handle:
                    handle.write(raw)
            except OSError as exc:  # pragma: no cover - disco lleno/permisos
                log.warning("no se pudo escribir el historial: %s", exc)

    # ------------------------------------------------------------------
    def tail(self, limit: int = 50) -> list[HistoryRecord]:
        """Ultimos ``limit`` registros (mas antiguo primero)."""
        limit = max(0, int(limit))
        if limit == 0:
            return []
        with self._lock:
            try:
                with open(self.path, "rb") as handle:
                    data = handle.read()
            except OSError:
                return []
        records: list[HistoryRecord] = []
        for raw_line in data.splitlines():
            if not raw_line.strip():
                continue
            try:
                payload = json.loads(raw_line.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            if not isinstance(payload, dict):
                continue
            try:
                records.append(HistoryRecord(**{
                    key: value
                    for key, value in payload.items()
                    if key in _HISTORY_FIELDS
                }))
            except (TypeError, ValueError):
                continue
        return records[-limit:]

    # ------------------------------------------------------------------
    def clear(self) -> None:
        """Borra el historial (y su generacion rotada)."""
        with self._lock:
            for candidate in (self.path, self._rotated_path()):
                try:
                    candidate.unlink()
                except FileNotFoundError:
                    pass
                except OSError as exc:  # pragma: no cover
                    log.warning("no se pudo borrar %s: %s", candidate, exc)

    # ------------------------------------------------------------------
    # Internos
    # ------------------------------------------------------------------
    def _rotated_path(self) -> Path:
        return self.path.with_name(self.path.name + ".1")

    def _rotate_if_needed(self, incoming: int) -> None:
        try:
            current = os.path.getsize(self.path)
        except OSError:
            return
        if current <= 0:
            return
        if current + incoming <= self.max_bytes:
            return
        rotated = self._rotated_path()
        try:
            os.replace(self.path, rotated)
        except OSError as exc:  # pragma: no cover - archivo bloqueado
            log.warning("no se pudo rotar el historial: %s", exc)
            return
        log.debug("historial rotado a %s", rotated)

    @staticmethod
    def _sanitize(record: HistoryRecord) -> dict[str, Any]:
        payload = to_dict(record)
        for key in ("text", "error"):
            value = payload.get(key)
            if isinstance(value, str):
                payload[key] = crypto.redact(value)
        meta = payload.get("meta")
        if isinstance(meta, dict):
            payload["meta"] = crypto.redact_deep(meta)
        return payload


_HISTORY_FIELDS = set(HistoryRecord.__dataclass_fields__.keys())
