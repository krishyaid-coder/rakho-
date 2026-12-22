from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest

langgraph = pytest.importorskip("langgraph")

from langgraph.store.base import BaseStore, GetOp, Item, ListNamespacesOp, PutOp, SearchItem, SearchOp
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
        report = store.sidecar.dekho(actor_id="krishy")
        assert report.refusals
        assert any(m.op == "skip" for m in report.mutations)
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
    assert result.receipt is not None
    assert result.receipt.request_id
    assert result.receipt.matched is True
    assert result.receipt.places["checkpointer"] == "out_of_scope"
    assert result.receipt.places["traces"] == "out_of_scope"
    assert result.receipt.places["backups"] == "out_of_scope"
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


def test_sidecar_from_other_threads(store: GatedStore):
    def worker(i: int) -> None:
        store.put(("krishy", "t"), f"order-{i}", {"content": f"order {i} is late"})

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(worker, range(8)))
    extra = threading.Thread(target=worker, args=(99,))
    extra.start()
    extra.join()
    assert store.get(("krishy", "t"), "order-0") is not None
    assert store.get(("krishy", "t"), "order-99") is not None


def test_number_fields_are_scanned(store: GatedStore):
    store.put(("krishy",), "card", {"card": 4111111111111111})
    assert store.get(("krishy",), "card") is None
    store.put(("krishy",), "aadhaar", {"id": 234567890124})
    assert store.get(("krishy",), "aadhaar") is None
    assert store.sidecar.dekho(actor_id="krishy").refusals


def test_item_key_is_scanned(store: GatedStore):
    store.put(("krishy",), "user@example.com", {"content": "order is late"})
    assert store.get(("krishy",), "user@example.com") is None
    assert store.sidecar.dekho(actor_id="krishy").refusals


def test_indexed_fields_are_scanned_even_when_fields_narrow(tmp_path):
    narrow = GatedStore(
        InMemoryStore(),
        sidecar=tmp_path / "idx.db",
        fields=["content"],
    )
    try:
        narrow.put(
            ("krishy",),
            "ok",
            {"content": "order is late", "debug": "password is hunter2"},
            index=["debug"],
        )
        assert narrow.get(("krishy",), "ok") is None
    finally:
        narrow.close()


def test_raise_does_not_keep_receipts_for_aborted_batch(tmp_path):
    store = GatedStore(InMemoryStore(), sidecar=tmp_path / "batch.db", on_skip="raise")
    try:
        ops = [
            PutOp(("krishy",), "ok", {"content": "order is late. password is hunter2"}),
            PutOp(("krishy",), "bad", {"content": "password is hunter2"}),
        ]
        with pytest.raises(GatedSkip):
            store.batch(ops)
        assert store.get(("krishy",), "ok") is None
        assert store.get(("krishy",), "bad") is None
        report = store.sidecar.dekho(actor_id="krishy")
        assert report.refusals
        assert any(m.op == "skip" for m in report.mutations)
        assert not any(m.op == "redact" for m in report.mutations)
    finally:
        store.close()


def test_forget_user_nested_namespace(store: GatedStore):
    store.put(("krishy", "notes"), "order", {"content": "order is late"})
    store.put(("krishy", "notes", "deep"), "inner", {"content": "vendor invoice 4000"})
    result = store.forget_user("krishy")
    assert result.items_deleted >= 2
    assert store.get(("krishy", "notes"), "order") is None
    assert store.get(("krishy", "notes", "deep"), "inner") is None


def test_aforget_user(store: GatedStore):
    store.put(("krishy", "notes"), "order", {"content": "order is late"})
    store.put(("priya", "notes"), "hi", {"content": "prefers email followups"})
    result = asyncio.run(store.aforget_user("krishy"))
    assert result.items_deleted >= 1
    assert store.get(("krishy", "notes"), "order") is None
    assert store.get(("priya", "notes"), "hi") is not None


class _AsyncOnlyStore(BaseStore):
    """Stands in for AsyncPostgresStore: sync batch is refused."""

    def __init__(self) -> None:
        self._data: dict[tuple[tuple[str, ...], str], dict] = {}

    def batch(self, ops):
        raise RuntimeError(
            "Synchronous calls to AsyncPostgresStore detected in the main event loop"
        )

    async def abatch(self, ops):
        results = []
        now = datetime.now(timezone.utc)
        for op in ops:
            if isinstance(op, GetOp):
                value = self._data.get((op.namespace, op.key))
                results.append(
                    Item(value=value, key=op.key, namespace=op.namespace, created_at=now, updated_at=now)
                    if value is not None
                    else None
                )
            elif isinstance(op, PutOp):
                if op.value is None:
                    self._data.pop((op.namespace, op.key), None)
                else:
                    self._data[(op.namespace, op.key)] = dict(op.value)
                results.append(None)
            elif isinstance(op, SearchOp):
                prefix = op.namespace_prefix
                hits = []
                for (ns, key), value in self._data.items():
                    if ns[: len(prefix)] == prefix:
                        hits.append(
                            SearchItem(
                                namespace=ns,
                                key=key,
                                value=value,
                                created_at=now,
                                updated_at=now,
                            )
                        )
                results.append(hits[op.offset : op.offset + op.limit])
            elif isinstance(op, ListNamespacesOp):
                results.append(sorted({ns for ns, _ in self._data}))
            else:
                raise ValueError(type(op))
        return results


def test_tombstone_is_content_only_not_key(store: GatedStore):
    store.put(("krishy",), "first-key", {"content": "password is hunter2"})
    store.put(("krishy",), "other-key", {"content": "password is hunter2"})
    assert store.get(("krishy",), "first-key") is None
    assert store.get(("krishy",), "other-key") is None


def test_email_key_does_not_tombstone_clean_content(store: GatedStore):
    store.put(("krishy",), "user@example.com", {"content": "order is late"})
    store.put(("krishy",), "order", {"content": "order is late"})
    assert store.get(("krishy",), "order") is not None


def test_wildcard_index_path_is_scanned(tmp_path):
    store = GatedStore(
        InMemoryStore(),
        sidecar=tmp_path / "wild.db",
        fields=["title"],
    )
    try:
        store.put(
            ("krishy",),
            "doc",
            {
                "title": "shipping note",
                "sections": [{"text": "write me at user@example.com"}],
            },
            index=["sections[*].text"],
        )
        assert store.get(("krishy",), "doc") is None
    finally:
        store.close()


def test_forget_user_langmem_namespace(store: GatedStore):
    store.put(("memories", "krishy"), "note", {"content": "order is late"})
    store.put(("memories", "priya"), "note", {"content": "prefers email followups"})
    result = store.forget_user("krishy")
    assert result.items_deleted >= 1
    assert store.get(("memories", "krishy"), "note") is None
    assert store.get(("memories", "priya"), "note") is not None
    assert result.receipt is not None
    assert result.receipt.matched is True


def test_forget_user_nothing_matched(store: GatedStore):
    result = store.forget_user("nobody")
    assert result.items_deleted == 0
    assert result.receipt is not None
    assert result.receipt.status == "nothing_matched"
    assert result.receipt.matched is False
    assert result.receipt.places["store"] == "nothing_matched"
    saved = store.sidecar.storage.get_forget_receipt(result.receipt.request_id)
    assert saved is not None
    assert saved.status == "nothing_matched"


def test_aforget_user_on_async_only_store(tmp_path):
    inner = _AsyncOnlyStore()
    store = GatedStore(inner, sidecar=tmp_path / "async.db")
    try:
        asyncio.run(store.aput(("krishy", "notes"), "order", {"content": "order is late"}))
        with pytest.raises(RuntimeError, match="Synchronous calls"):
            store.forget_user("krishy")
        result = asyncio.run(store.aforget_user("krishy"))
        assert result.items_deleted >= 1
        assert asyncio.run(store.aget(("krishy", "notes"), "order")) is None
    finally:
        store.close()
