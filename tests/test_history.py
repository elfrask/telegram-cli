"""Unitarios de ``telegram_cli.history`` (historial redactado y rotación)."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from telegram_cli import config, history
from telegram_cli.protocol import HistoryRecord

TOKEN = "123456789:AAFakeLocalBotTokenForTests_0123456789"


@pytest.fixture()
def paths(tmp_path: Path) -> config.Paths:
    return config.Paths(tmp_path / "home")


@pytest.fixture()
def store(paths: config.Paths) -> history.History:
    return history.History(paths)


# ---------------------------------------------------------------------------
# append / tail
# ---------------------------------------------------------------------------
def test_append_and_tail_order(store: history.History) -> None:
    for index in range(5):
        store.append(HistoryRecord(direction="out", text=f"mensaje {index}"))
    records = store.tail(10)
    assert [record.text for record in records] == [f"mensaje {index}" for index in range(5)]
    assert all(record.ok is True for record in records)
    assert [record.text for record in store.tail(2)] == ["mensaje 3", "mensaje 4"]
    assert store.tail(0) == []


def test_append_empty_store(store: history.History) -> None:
    assert store.tail() == []
    assert not store.path.exists()


def test_append_requires_history_record(store: history.History) -> None:
    with pytest.raises(TypeError):
        store.append({"text": "no es record"})  # type: ignore[arg-type]


def test_append_sets_timestamp_when_missing(store: history.History) -> None:
    store.append(HistoryRecord(text="sin ts"))
    (record,) = store.tail(1)
    assert record.ts > 1_600_000_000


def test_append_does_not_mutate_ts_contract(store: history.History) -> None:
    record = HistoryRecord(ts=123.0, text="x")
    store.append(record)
    (stored,) = store.tail(1)
    assert stored.ts == 123.0


# ---------------------------------------------------------------------------
# Redacción
# ---------------------------------------------------------------------------
def test_append_redacts_text_and_meta(store: history.History) -> None:
    store.append(
        HistoryRecord(
            direction="out",
            text=f"enviando con token {TOKEN}",
            error=f"fallo con {TOKEN}",
            meta={"token": TOKEN, "code": "ABCD2345", "n": 1},
        )
    )
    (record,) = store.tail(1)
    assert TOKEN not in (record.text or "")
    assert TOKEN not in (record.error or "")
    assert TOKEN not in json.dumps(record.meta)
    assert "ABCD2345" not in json.dumps(record.meta)
    assert record.meta["n"] == 1
    raw = store.path.read_text(encoding="utf-8")
    assert TOKEN not in raw


# ---------------------------------------------------------------------------
# Tolerancia a corrupción
# ---------------------------------------------------------------------------
def test_tail_ignores_corrupt_lines(store: history.History) -> None:
    store.append(HistoryRecord(text="primero"))
    with open(store.path, "a", encoding="utf-8") as handle:
        handle.write("esto no es json\n")
        handle.write('{"text": "segundo"}\n')
        handle.write('{"campo_desconocido": 1, "text": "tercero"}\n')
        handle.write("\n")
    records = store.tail(10)
    assert [record.text for record in records] == ["primero", "segundo", "tercero"]


def test_tail_on_corrupt_utf8(store: history.History) -> None:
    store.append(HistoryRecord(text="ok"))
    with open(store.path, "ab") as handle:
        handle.write(b"\xff\xfe\x00\n")
    assert store.tail(5)[0].text == "ok"


# ---------------------------------------------------------------------------
# Rotación y clear
# ---------------------------------------------------------------------------
def test_rotation_keeps_one_generation(paths: config.Paths) -> None:
    # max_bytes se normaliza al mínimo de 64 KiB: escribimos ~80 KiB.
    store = history.History(paths, max_bytes=64 * 1024)
    big_text = "x" * 3000
    for index in range(30):
        store.append(HistoryRecord(text=f"{index}-{big_text}"))
    rotated = paths.history_file.with_name(paths.history_file.name + ".1")
    assert rotated.is_file(), "debería haberse rotado el historial"
    assert store.path.is_file()
    # La generación actual contiene los últimos registros, en orden.
    tail = store.tail(3)
    assert len(tail) == 3
    assert tail[-1].text.startswith("29-")
    assert [record.text.split("-", 1)[0] for record in tail] == ["27", "28", "29"]


def test_clear_removes_current_and_rotated(paths: config.Paths) -> None:
    store = history.History(paths, max_bytes=64 * 1024)
    big = "y" * 4000
    for index in range(25):
        store.append(HistoryRecord(text=f"{index}-{big}"))
    rotated = paths.history_file.with_name(paths.history_file.name + ".1")
    assert rotated.exists()
    store.clear()
    assert not store.path.exists()
    assert not rotated.exists()
    assert store.tail() == []
    # clear sobre historial inexistente no falla.
    store.clear()


# ---------------------------------------------------------------------------
# Concurrencia
# ---------------------------------------------------------------------------
def test_append_is_thread_safe(store: history.History) -> None:
    def worker(worker_id: int) -> None:
        for index in range(25):
            store.append(HistoryRecord(text=f"w{worker_id}-{index}"))

    threads = [threading.Thread(target=worker, args=(worker_id,)) for worker_id in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    records = store.tail(1000)
    assert len(records) == 100
    # Cada línea del archivo es JSON válido (no hubo escrituras entrelazadas).
    lines = [line for line in store.path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 100
    for line in lines:
        assert isinstance(json.loads(line), dict)
    texts = {record.text for record in records}
    assert len(texts) == 100
