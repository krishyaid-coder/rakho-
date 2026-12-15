from __future__ import annotations

import json

import pytest

from rakho import Rakho
from rakho.embeddings import HashingEmbedder, JinaEmbedder
from rakho.mcp_server import _db, bind_tools


@pytest.fixture
def tools(tmp_path):
    db = Rakho(tmp_path / "mcp.db")
    yield bind_tools(db)
    db.close()


def test_mcp_tools_keep_recall_forget_audit(tools):
    kept = json.loads(tools["keep"]("order is late", "krishy"))
    assert kept["action"] == "store"
    assert "late" in kept["content"]

    skipped = json.loads(tools["rakho"]("password is hunter2", "krishy"))
    assert skipped["action"] == "skip"
    assert "hunter2" not in skipped.get("preview", "")

    hits = json.loads(tools["nikaalo"]("order", "krishy"))
    notes = hits["memories"] if isinstance(hits, dict) else hits
    assert notes
    assert all("hunter2" not in h["content"] for h in notes)
    assert hits["skipped"] == 0

    report = json.loads(tools["dekho"]("krishy"))
    assert report["stored_count"] >= 1
    assert report["refused_count"] >= 1

    forgotten = json.loads(tools["bhoolo"]("krishy"))
    assert forgotten["memories_deleted"] >= 1
    assert forgotten["checkpoint"]["requested"] is True
    assert "completed" in forgotten["checkpoint"]
    empty = json.loads(tools["audit"]("krishy"))
    assert empty["stored_count"] == 0
    assert empty["refused_count"] >= 1
    assert empty["mutation_count"] >= 1


def test_mcp_stays_offline_even_when_jina_key_is_set(tmp_path, monkeypatch):
    monkeypatch.setenv("JINA_API_KEY", "jina_should_not_phone_home")
    monkeypatch.delenv("RAKHO_EMBEDDER", raising=False)
    store = _db(path=str(tmp_path / "offline.db"))
    try:
        assert isinstance(store.embedder, HashingEmbedder)
    finally:
        store.close()


def test_mcp_jina_only_when_operator_asks(tmp_path, monkeypatch):
    monkeypatch.setenv("JINA_API_KEY", "jina_test")
    store = _db(path=str(tmp_path / "jina.db"), embedder="jina")
    try:
        assert isinstance(store.embedder, JinaEmbedder)
    finally:
        store.close()


def test_mcp_tool_names(tmp_path):
    db = Rakho(tmp_path / "names.db")
    try:
        names = set(bind_tools(db))
    finally:
        db.close()
    assert names == {
        "keep",
        "rakho",
        "recall",
        "nikaalo",
        "forget",
        "bhoolo",
        "audit",
        "dekho",
        "graph",
    }
