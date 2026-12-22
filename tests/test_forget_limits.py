from __future__ import annotations

import json
import sqlite3

import pytest

from rakho import Rakho
from rakho.cli import main


@pytest.fixture
def db(tmp_path):
    store = Rakho(tmp_path / "limits.db")
    yield store
    store.close()


def test_checkpoint_completed_when_idle(db: Rakho):
    db.keep("order is late", actor_id="krishy")
    result = db.forget(actor_id="krishy")
    assert result.checkpoint_requested is True
    assert result.checkpoint_busy == 0
    assert result.checkpoint_completed is True
    assert db.recall("order", actor_id="krishy") == []
    assert result.receipt is not None
    assert result.receipt.request_id
    saved = db.storage.get_forget_receipt(result.receipt.request_id)
    assert saved is not None
    assert saved.status in {"complete", "incomplete"}


def test_checkpoint_reports_busy_with_open_reader(tmp_path):
    path = tmp_path / "busy.db"
    db = Rakho(path)
    db.keep("order is late", actor_id="krishy")
    reader = sqlite3.connect(str(path))
    try:
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM memories").fetchone()
        result = db.forget(actor_id="krishy")
        assert result.checkpoint_requested is True
        assert result.checkpoint_completed is False
        assert result.checkpoint_busy == 1
    finally:
        reader.execute("COMMIT")
        reader.close()
        db.close()


def test_cli_bhoolo_json_reports_checkpoint(tmp_path, capsys):
    db_path = str(tmp_path / "cli.db")
    store = Rakho(db_path)
    store.keep("order is late", actor_id="krishy")
    store.close()
    assert main(["--db", db_path, "--json", "bhoolo", "--actor", "krishy"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["memories_deleted"] >= 1
    assert payload["checkpoint"]["requested"] is True
    assert "completed" in payload["checkpoint"]
