"""LangGraph BaseStore wrapper: gate every PutOp, receipts in a sidecar.

Hook batch/abatch only. Deletes are PutOp(value=None). index and ttl pass through.

Actor is namespace[0], or namespace[1] when the layout is LangMem
("memories", user_id). That value must come from auth, not the agent body.

SQLite sidecar is for local/dev. generate_postgres_store writes receipts to a
Postgres table on DATABASE_URL so replicas share them. NER is not in this cut.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from langgraph.store.base import BaseStore, PutOp, get_text_at_path
from langgraph.store.memory import InMemoryStore

from rakho.gate import PolicyGate, mask_preview
from rakho.models import Decision, ForgetReceipt, Mutation, Refusal
from rakho.storage import value_fingerprint
from rakho.store import Rakho, coerce_gate

OnSkip = Literal["drop", "raise"]
KEY_PATH = "__key__"
LANGMEM_ROOT = "memories"


class GatedSkip(RuntimeError):
    """Raised when on_skip='raise' and the gate refuses a write."""

    def __init__(self, *, actor_id: str, key: str, reason: str, labels: list[str]):
        self.actor_id = actor_id
        self.key = key
        self.reason = reason
        self.labels = labels
        super().__init__(f"gated skip actor={actor_id!r} key={key!r} reason={reason}")


@dataclass
class ForgetUserResult:
    namespaces: int
    items_deleted: int
    tombstones_cleared: int
    sidecar: Any = None
    receipt: ForgetReceipt | None = None


@dataclass
class _Receipt:
    kind: Literal["skip", "redact"]
    actor_id: str
    op: PutOp
    decision: Decision | None = None
    blob: str = ""
    content_blob: str = ""
    tombstone: bool = True
    labels: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)


@dataclass
class _Prepared:
    forwarded: list[Any]
    results: list[Any]
    index_map: list[int]
    receipts: list[_Receipt]
    error: GatedSkip | None = None


class GatedStore(BaseStore):
    """Wrap any LangGraph BaseStore. Does not replace TTL cleanup on the inner store."""

    def __init__(
        self,
        inner: BaseStore,
        *,
        sidecar: str | Path | Rakho | Any = "rakho-gate.db",
        gate: PolicyGate | str | None = None,
        fields: list[str] | None = None,
        on_skip: OnSkip = "drop",
        require_actor: bool = True,
    ) -> None:
        if on_skip not in ("drop", "raise"):
            raise ValueError("on_skip must be 'drop' or 'raise'")
        self.inner = inner
        self.gate = coerce_gate(gate)
        self.fields = fields
        self.on_skip = on_skip
        self.require_actor = require_actor
        if hasattr(sidecar, "storage") and hasattr(sidecar, "forget"):
            self.sidecar = sidecar
        else:
            self.sidecar = Rakho(sidecar)
        self.supports_ttl = bool(getattr(inner, "supports_ttl", False))
        self.ttl_config = getattr(inner, "ttl_config", None)

    def batch(self, ops: Iterable[Any]) -> list[Any]:
        prepared = self._prepare(list(ops))
        if prepared.error:
            self._commit_receipts(prepared.receipts)
            raise prepared.error
        if prepared.forwarded:
            inner_results = self.inner.batch(prepared.forwarded)
            for dest, value in zip(prepared.index_map, inner_results):
                prepared.results[dest] = value
        self._commit_receipts(prepared.receipts)
        return prepared.results

    async def abatch(self, ops: Iterable[Any]) -> list[Any]:
        ops_list = list(ops)
        prepared = await asyncio.to_thread(self._prepare, ops_list)
        if prepared.error:
            await asyncio.to_thread(self._commit_receipts, prepared.receipts)
            raise prepared.error
        if prepared.forwarded:
            inner_results = await self.inner.abatch(prepared.forwarded)
            for dest, value in zip(prepared.index_map, inner_results):
                prepared.results[dest] = value
        await asyncio.to_thread(self._commit_receipts, prepared.receipts)
        return prepared.results

    def forget_user(self, actor_id: str, *, page_size: int = 100) -> ForgetUserResult:
        actor_id = _require_forget_actor(actor_id)
        prefixes = _forget_prefixes(self.inner, actor_id, page_size=page_size)
        receipt = _pending_receipt(actor_id, prefixes)
        self.sidecar.storage.put_forget_receipt(receipt)
        deleted = 0
        for prefix in prefixes:
            deleted += _delete_prefix_pages(self.inner, prefix, page_size=page_size)
        leftover = _count_remaining(self.inner, prefixes)
        _finalize_receipt(receipt, deleted=deleted, leftover=leftover)
        self.sidecar.storage.put_forget_receipt(receipt)
        return self._after_forget(actor_id, receipt, prefixes)

    async def aforget_user(self, actor_id: str, *, page_size: int = 100) -> ForgetUserResult:
        actor_id = _require_forget_actor(actor_id)
        prefixes = await _aforget_prefixes(self.inner, actor_id, page_size=page_size)
        receipt = _pending_receipt(actor_id, prefixes)
        await asyncio.to_thread(self.sidecar.storage.put_forget_receipt, receipt)
        deleted = 0
        for prefix in prefixes:
            deleted += await _adelete_prefix_pages(self.inner, prefix, page_size=page_size)
        leftover = await _acount_remaining(self.inner, prefixes)
        _finalize_receipt(receipt, deleted=deleted, leftover=leftover)
        await asyncio.to_thread(self.sidecar.storage.put_forget_receipt, receipt)
        return await asyncio.to_thread(self._after_forget, actor_id, receipt, prefixes)

    def close(self) -> None:
        closer = getattr(self.sidecar, "close", None)
        if callable(closer):
            closer()
        inner_close = getattr(self.inner, "close", None)
        if callable(inner_close):
            inner_close()

    def _after_forget(
        self, actor_id: str, receipt: ForgetReceipt, prefixes: list[tuple[str, ...]]
    ) -> ForgetUserResult:
        sidecar_result = self.sidecar.forget(actor_id=actor_id)
        tombstones = self.sidecar.storage.clear_tombstones(actor_id=actor_id)
        self.sidecar.storage.put_mutation(
            Mutation(
                op="forget",
                actor_id=actor_id,
                detail={
                    "kind": "forget_user",
                    "request_id": receipt.request_id,
                    "items_deleted": receipt.deleted,
                    "namespaces": [str(p) for p in prefixes],
                },
            )
        )
        return ForgetUserResult(
            namespaces=len(prefixes),
            items_deleted=receipt.deleted,
            tombstones_cleared=tombstones,
            sidecar=sidecar_result,
            receipt=receipt,
        )

    def _prepare(self, ops: list[Any]) -> _Prepared:
        forwarded: list[Any] = []
        results: list[Any] = [None] * len(ops)
        index_map: list[int] = []
        receipts: list[_Receipt] = []
        for i, op in enumerate(ops):
            if isinstance(op, PutOp) and op.value is not None:
                gated, receipt, error = self._inspect_put(op)
                if error:
                    skip = [receipt] if receipt and receipt.kind == "skip" else []
                    return _Prepared([], results, [], skip, error)
                if receipt:
                    receipts.append(receipt)
                if gated is None:
                    continue
                forwarded.append(gated)
                index_map.append(i)
            else:
                forwarded.append(op)
                index_map.append(i)
        return _Prepared(forwarded, results, index_map, receipts)

    def _inspect_put(self, op: PutOp) -> tuple[PutOp | None, _Receipt | None, GatedSkip | None]:
        actor_id = _actor_from_namespace(op.namespace, require=self.require_actor)
        scanned = list(self._texts_to_scan(op))
        content_blob = "\n".join(text for path, text in scanned if path != KEY_PATH)
        blob = "\n".join(text for _, text in scanned)
        if not blob.strip():
            return op, None, None

        fp = value_fingerprint(content_blob) if content_blob.strip() else ""
        if fp and self.sidecar.storage.has_tombstone(actor_id=actor_id, fingerprint=fp):
            decision = Decision(action="skip", content="", reason="tombstone", labels=["tombstone"])
            return (
                None,
                _Receipt(
                    "skip",
                    actor_id,
                    op,
                    decision=decision,
                    blob=blob,
                    content_blob=content_blob,
                ),
                self._maybe_raise(actor_id, op, decision),
            )

        rewritten = copy.deepcopy(dict(op.value))
        labels: list[str] = []
        reasons: list[str] = []
        any_redact = False
        for path, text in scanned:
            decision = self.gate.inspect(text, {"actor_id": actor_id, "key": op.key})
            key_bad = path == KEY_PATH and decision.action != "store"
            if decision.action == "skip" or key_bad:
                skip = decision if decision.action == "skip" else Decision(
                    action="skip",
                    content="",
                    reason=decision.reason or "key_not_clean",
                    labels=list(decision.labels) or ["key"],
                )
                return (
                    None,
                    _Receipt(
                        "skip",
                        actor_id,
                        op,
                        decision=skip,
                        blob=blob,
                        content_blob=content_blob,
                        tombstone=not key_bad,
                    ),
                    self._maybe_raise(actor_id, op, skip),
                )
            if decision.action == "redact":
                if "*" in path or path.endswith("]") or "#" in path:
                    skip = Decision(
                        action="skip",
                        content="",
                        reason=decision.reason or "indexed_path_not_clean",
                        labels=list(decision.labels),
                    )
                    return (
                        None,
                        _Receipt(
                            "skip",
                            actor_id,
                            op,
                            decision=skip,
                            blob=blob,
                            content_blob=content_blob,
                        ),
                        self._maybe_raise(actor_id, op, skip),
                    )
                _set_path(rewritten, path, decision.content)
                any_redact = True
                labels.extend(decision.labels)
                if decision.reason:
                    reasons.append(decision.reason)

        if any_redact:
            return (
                op._replace(value=rewritten),
                _Receipt("redact", actor_id, op, labels=list(dict.fromkeys(labels)), reasons=reasons),
                None,
            )
        return op, None, None

    def _maybe_raise(self, actor_id: str, op: PutOp, decision: Decision) -> GatedSkip | None:
        if self.on_skip != "raise":
            return None
        return GatedSkip(
            actor_id=actor_id,
            key=op.key,
            reason=decision.reason,
            labels=list(decision.labels),
        )

    def _commit_receipts(self, receipts: list[_Receipt]) -> None:
        for receipt in receipts:
            if receipt.kind == "skip" and receipt.decision is not None:
                self._write_skip(receipt)
            elif receipt.kind == "redact":
                self.sidecar.storage.put_mutation(
                    Mutation(
                        op="redact",
                        actor_id=receipt.actor_id,
                        target_id=receipt.op.key,
                        detail={"labels": receipt.labels, "reasons": receipt.reasons},
                    )
                )

    def _write_skip(self, receipt: _Receipt) -> None:
        decision = receipt.decision
        assert decision is not None
        refusal = Refusal(
            actor_id=receipt.actor_id,
            reason=decision.reason,
            labels=list(decision.labels),
            preview=mask_preview(receipt.blob, decision),
        )
        self.sidecar.storage.put_refusal(refusal)
        if receipt.tombstone and receipt.content_blob.strip():
            self.sidecar.storage.put_tombstone(
                actor_id=receipt.actor_id,
                fingerprint=value_fingerprint(receipt.content_blob),
                reason=decision.reason,
                labels=list(decision.labels),
            )
        self.sidecar.storage.put_mutation(
            Mutation(
                op="skip",
                actor_id=receipt.actor_id,
                target_id=receipt.op.key,
                detail={"reason": decision.reason, "labels": list(decision.labels)},
            )
        )
        _attach_skip_to_trace(refusal)

    def _texts_to_scan(self, op: PutOp) -> Iterable[tuple[str, str]]:
        seen: set[tuple[str, str]] = set()
        if op.key and str(op.key).strip():
            item = (KEY_PATH, str(op.key))
            seen.add(item)
            yield item

        index_fields = _index_fields(op, self.inner)
        scan_all = self.fields is None or "$" in index_fields
        value = dict(op.value)
        if scan_all:
            for item in _walk_scalars(value):
                if item not in seen:
                    seen.add(item)
                    yield item
            return

        paths: list[str] = []
        for path in list(self.fields or []) + index_fields:
            if path and path not in paths:
                paths.append(path)
        for field_path in paths:
            for item in _texts_at_path(value, field_path):
                if item not in seen:
                    seen.add(item)
                    yield item


def _require_forget_actor(actor_id: str) -> str:
    actor_id = (actor_id or "").strip()
    if not actor_id:
        raise ValueError("forget_user needs actor_id")
    return actor_id


def _actor_from_namespace(namespace: tuple[str, ...], *, require: bool) -> str:
    if len(namespace) >= 2 and namespace[0] == LANGMEM_ROOT:
        actor = namespace[1]
    else:
        actor = namespace[0] if namespace else ""
    if require and not actor:
        raise ValueError(
            "namespace must carry the authenticated actor_id "
            "(namespace[0], or namespace[1] for LangMem ('memories', user_id)). "
            "Set it in @auth.on.store, not from the agent body."
        )
    return actor or "unknown"


def _is_scalar(obj: Any) -> bool:
    return isinstance(obj, str) or (isinstance(obj, (int, float)) and not isinstance(obj, bool))


def _as_text(obj: Any) -> str:
    if isinstance(obj, str):
        return obj
    if isinstance(obj, bool):
        return str(obj)
    if isinstance(obj, int):
        return str(obj)
    if isinstance(obj, float) and obj.is_integer():
        return str(int(obj))
    return str(obj)


def _walk_scalars(obj: Any, prefix: str = "") -> Iterable[tuple[str, str]]:
    if _is_scalar(obj):
        text = _as_text(obj)
        if prefix and text.strip():
            yield prefix, text
        return
    if isinstance(obj, Mapping):
        for key, value in obj.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            yield from _walk_scalars(value, path)
        return
    if isinstance(obj, list):
        for i, value in enumerate(obj):
            path = f"{prefix}[{i}]" if prefix else f"[{i}]"
            yield from _walk_scalars(value, path)


def _index_fields(op: PutOp, inner: Any) -> list[str]:
    if op.index is False:
        return []
    if isinstance(op.index, list):
        return list(op.index)
    cfg = getattr(inner, "index_config", None)
    if not cfg:
        return []
    fields = cfg.get("fields") if isinstance(cfg, Mapping) else None
    if not fields:
        return ["$"]
    return list(fields)


def _texts_at_path(value: Mapping[str, Any], field_path: str) -> Iterable[tuple[str, str]]:
    if field_path == "$" or any(ch in field_path for ch in "[*{") or "[*]" in field_path:
        texts = get_text_at_path(dict(value), field_path)
        for i, text in enumerate(texts):
            if str(text).strip():
                yield f"{field_path}#{i}", str(text)
        return
    found = _get_path(value, field_path)
    if found is None:
        return
    if _is_scalar(found):
        text = _as_text(found)
        if text.strip():
            yield field_path, text
        return
    yield from _walk_scalars(found, prefix=field_path)


def _get_path(obj: Any, path: str) -> Any:
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, Mapping) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _set_path(obj: dict[str, Any], path: str, value: Any) -> None:
    if path == KEY_PATH or "#" in path:
        return
    parts = [p for p in path.replace("]", "").replace("[", ".").split(".") if p]
    cur: Any = obj
    for i, part in enumerate(parts[:-1]):
        nxt = parts[i + 1]
        if part.isdigit():
            cur = cur[int(part)]
            continue
        cur = cur[part]
        if nxt.isdigit() and isinstance(cur, list):
            continue
    last = parts[-1]
    if last.isdigit() and isinstance(cur, list):
        cur[int(last)] = value
    elif isinstance(cur, dict):
        cur[last] = value


def _forget_prefixes(store: Any, actor_id: str, *, page_size: int) -> list[tuple[str, ...]]:
    prefixes: list[tuple[str, ...]] = [(actor_id,), (LANGMEM_ROOT, actor_id)]
    try:
        extra = store.list_namespaces(suffix=(actor_id,), limit=page_size) or []
    except Exception:
        extra = []
    for ns in extra:
        if ns and ns not in prefixes:
            prefixes.append(tuple(ns))
    return prefixes


async def _aforget_prefixes(store: Any, actor_id: str, *, page_size: int) -> list[tuple[str, ...]]:
    prefixes: list[tuple[str, ...]] = [(actor_id,), (LANGMEM_ROOT, actor_id)]
    try:
        extra = await store.alist_namespaces(suffix=(actor_id,), limit=page_size) or []
    except Exception:
        extra = []
    for ns in extra:
        if ns and ns not in prefixes:
            prefixes.append(tuple(ns))
    return prefixes


def _pending_receipt(actor_id: str, prefixes: list[tuple[str, ...]]) -> ForgetReceipt:
    return ForgetReceipt(
        actor_id=actor_id,
        status="pending",
        namespaces=[repr(p) for p in prefixes],
        places={
            "store": "pending",
            "checkpointer": "out_of_scope",
            "traces": "out_of_scope",
            "backups": "out_of_scope",
        },
    )


def _finalize_receipt(receipt: ForgetReceipt, *, deleted: int, leftover: int) -> None:
    receipt.deleted = deleted
    receipt.matched = deleted > 0
    if deleted == 0:
        receipt.status = "nothing_matched"
        receipt.verified = 0
        receipt.places["store"] = "nothing_matched"
    elif leftover:
        receipt.status = "incomplete"
        receipt.verified = 0
        receipt.places["store"] = "incomplete"
    else:
        receipt.status = "complete"
        receipt.verified = deleted
        receipt.places["store"] = "verified"


def _delete_prefix_pages(store: Any, prefix: tuple[str, ...], *, page_size: int) -> int:
    deleted = 0
    while True:
        items = store.search(prefix, limit=page_size, offset=0)
        if not items:
            break
        store.batch([PutOp(item.namespace, str(item.key), None) for item in items])
        deleted += len(items)
        if len(items) < page_size:
            break
    return deleted


async def _adelete_prefix_pages(store: Any, prefix: tuple[str, ...], *, page_size: int) -> int:
    deleted = 0
    while True:
        items = await store.asearch(prefix, limit=page_size, offset=0)
        if not items:
            break
        await store.abatch([PutOp(item.namespace, str(item.key), None) for item in items])
        deleted += len(items)
        if len(items) < page_size:
            break
    return deleted


def _count_remaining(store: Any, prefixes: list[tuple[str, ...]]) -> int:
    leftover = 0
    for prefix in prefixes:
        leftover += len(store.search(prefix, limit=1) or [])
    return leftover


async def _acount_remaining(store: Any, prefixes: list[tuple[str, ...]]) -> int:
    leftover = 0
    for prefix in prefixes:
        leftover += len(await store.asearch(prefix, limit=1) or [])
    return leftover


def _attach_skip_to_trace(refusal: Refusal) -> None:
    try:
        from langsmith.run_helpers import get_current_run_tree
    except ImportError:
        return
    tree = get_current_run_tree()
    if tree is None:
        return
    add = getattr(tree, "add_metadata", None)
    if callable(add):
        add({"rakho_skip": refusal.to_public_dict()})


@contextlib.asynccontextmanager
async def generate_store():
    """langgraph.json store.path: rakho.gated_store:generate_store (InMemory spike)."""
    inner = InMemoryStore()
    store = GatedStore(inner, sidecar="rakho-gate.db")
    try:
        yield store
    finally:
        store.close()


@contextlib.asynccontextmanager
async def generate_postgres_store():
    """langgraph.json store.path: receipts live in Postgres next to the store."""
    from langgraph.store.postgres.aio import AsyncPostgresStore

    from rakho.pg_receipts import PostgresReceiptStore

    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        raise RuntimeError("DATABASE_URL is required for generate_postgres_store")
    async with AsyncPostgresStore.from_conn_string(db_url) as inner:
        setup = getattr(inner, "setup", None)
        if callable(setup):
            await setup()
        receipts = PostgresReceiptStore(db_url)
        store = GatedStore(inner, sidecar=receipts)
        try:
            yield store
        finally:
            store.close()
