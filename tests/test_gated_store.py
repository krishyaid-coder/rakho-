from __future__ import annotations

import pytest

langgraph = pytest.importorskip("langgraph")

from langgraph.store.memory import InMemoryStore

from rakho.gated_store import GatedSkip, GatedStore
from rakho.storage import value_fingerprint


@pytest.fixture
def store(tmp_path):
    gated = GatedStore(InMemoryStore(), sidecar=tmp_path / "sidecar.db")
    yield gated
    gated.close()


def test_clean_put_roundtrip(store: GatedStore):
    store.put(("krishy", "notes"), "order", {"content": "order is late"})
    item = store.get(("krishy", "notes"), "order")
    assert item is not None
    assert item.value["content"] == "order is late"
    hits = store.search(("krishy",))
    assert any(h.key == "order" for h in hits)


def test_skip_does_not_write_and_records_refusal(store: GatedStore):
    store.put(
        ("krishy", "notes"),
        "secret",
        {"content": "password is hunter2"},
    )
    assert store.get(("krishy", "notes"), "secret") is None
    assert store.search(("krishy",)) == []
    report = store.sidecar.dekho(actor_id="krishy")
    assert report.refusals
    assert all("hunter2" not in r.preview for r in report.refusals)
    assert any(m.op == "skip" for m in report.mutations)


def test_nested_langmem_shape_is_scanned(store: GatedStore):
    store.put(
        ("krishy", "mem"),
        "nested",
        {"content": {"kind": "note", "text": "sk-abcdefghijklmnopqrstuvwxyz0123456789"}},
    )
    assert store.get(("krishy", "mem"), "nested") is None
    assert store.sidecar.dekho(actor_id="krishy").refusals


def test_field_list_ignores_other_strings(tmp_path):
    narrow = GatedStore(
        InMemoryStore(),
        sidecar=tmp_path / "narrow.db",
        fields=["content"],
    )
    try:
        narrow.put(
            ("krishy", "mem"),
            "ok",
            {
                "content": "order is late",
                "debug": "password is hunter2",
            },
        )
        item = narrow.get(("krishy", "mem"), "ok")
        assert item is not None
        assert "hunter2" in item.value["debug"]
    finally:
        narrow.close()


def test_on_skip_raise(tmp_path):
    store = GatedStore(InMemoryStore(), sidecar=tmp_path / "raise.db", on_skip="raise")
    try:
        with pytest.raises(GatedSkip) as caught:
            store.put(("krishy",), "x", {"content": "password is hunter2"})
        assert caught.value.reason
        assert store.get(("krishy",), "x") is None
        assert store.sidecar.dekho(actor_id="krishy").refusals
    finally:
        store.close()


def test_delete_is_not_gated(store: GatedStore):
    store.put(("krishy", "notes"), "order", {"content": "order is late"})
    store.delete(("krishy", "notes"), "order")
    assert store.get(("krishy", "notes"), "order") is None


def test_actor_is_namespace_zero(store: GatedStore):
    store.put(("krishy", "notes"), "secret", {"content": "password is hunter2"})
    store.put(("priya", "notes"), "ok", {"content": "order is late"})
    assert store.get(("krishy", "notes"), "secret") is None
    assert store.get(("priya", "notes"), "ok") is not None


def test_index_and_ttl_pass_through(store: GatedStore):
    store.put(("krishy",), "a", {"content": "order is late"}, index=False)
    item = store.get(("krishy",), "a")
    assert item is not None
    store.supports_ttl = True
    store.put(("krishy",), "b", {"content": "vendor invoice"}, ttl=5)
    assert store.get(("krishy",), "b") is not None


def test_forget_user_deletes_prefix_and_tombstones(store: GatedStore):
    store.put(("krishy", "notes"), "order", {"content": "order is late"})
    store.put(("krishy", "prefs"), "theme", {"content": "dark theme please"})
    store.put(("priya", "notes"), "hi", {"content": "prefers email followups"})
    store.put(("krishy", "notes"), "secret", {"content": "password is hunter2"})
    blob = "password is hunter2"
    assert store.sidecar.storage.has_tombstone(
        actor_id="krishy", fingerprint=value_fingerprint(blob)
    )

    result = store.forget_user("krishy")
    assert result.items_deleted >= 2
    assert store.get(("krishy", "notes"), "order") is None
    assert store.get(("krishy", "prefs"), "theme") is None
    assert store.get(("priya", "notes"), "hi") is not None
    assert store.sidecar.storage.has_tombstone(
        actor_id="krishy", fingerprint=value_fingerprint(blob)
    ) is False
    report = store.sidecar.dekho(actor_id="krishy")
    assert report.refusals
    assert any(m.op == "forget" for m in report.mutations)


def test_redact_writes_masked_value(store: GatedStore):
    store.put(
        ("krishy",),
        "mixed",
        {"content": "order is late. password is hunter2"},
    )
    item = store.get(("krishy",), "mixed")
    assert item is not None
    assert "hunter2" not in item.value["content"]
    assert "late" in item.value["content"].lower()
