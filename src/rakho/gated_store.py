"""LangGraph BaseStore wrapper: gate every PutOp, receipts in a Rakho sidecar.

Hook batch/abatch only. put/get/search/delete route through those. A delete is
PutOp(value=None) and is not inspected. index and ttl pass through untouched.

Actor is namespace[0]. That value must come from auth (@auth.on.store), not
from whatever the agent writes. This wrapper does not invent identity.

Spike sidecar is SQLite with one connection per thread. Production receipts
belong in a table next to AsyncPostgresStore. NER is not in this cut: the
gate is pluggable.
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

from langgraph.store.base import BaseStore, PutOp
from langgraph.store.memory import InMemoryStore

from rakho.gate import PolicyGate, mask_preview
from rakho.models import Decision, Mutation, Refusal
from rakho.storage import value_fingerprint
from rakho.store import Rakho, coerce_gate

OnSkip = Literal["drop", "raise"]
KEY_PATH = "__key__"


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


@dataclass
class _Receipt:
    kind: Literal["skip", "redact"]
    actor_id: str
    op: PutOp
    decision: Decision | None = None
    blob: str = ""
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
        sidecar: str | Path | Rakho = "rakho-gate.db",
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
        self.sidecar = sidecar if isinstance(sidecar, Rakho) else Rakho(sidecar)
        # Inner store owns TTL sweep. Copy the flags so BaseStore.put allows ttl.
        self.supports_ttl = bool(getattr(inner, "supports_ttl", False))
        self.ttl_config = getattr(inner, "ttl_config", None)

    def batch(self, ops: Iterable[Any]) -> list[Any]:
        prepared = self._prepare(list(ops))
        if prepared.error:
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
            raise prepared.error
        if prepared.forwarded:
            inner_results = await self.inner.abatch(prepared.forwarded)
            for dest, value in zip(prepared.index_map, inner_results):
                prepared.results[dest] = value
        await asyncio.to_thread(self._commit_receipts, prepared.receipts)
        return prepared.results

    def forget_user(self, actor_id: str, *, page_size: int = 100) -> ForgetUserResult:
        """GDPR-style erasure. Per-key delete is store.delete. This is the prefix wipe.

        BaseStore has no prefix delete, so paginated search+delete under (actor,).
        Tombstone hashes for that actor are dropped; they can count as personal
        data after erasure. Masked refusals stay.
        """
        actor_id = _require_forget_actor(actor_id)
        namespaces = _list_all_namespaces(self.inner, prefix=(actor_id,), page_size=page_size)
        deleted = _delete_prefix(self.inner, (actor_id,), page_size=page_size)
        return self._sidecar_forget(actor_id, deleted, len(namespaces))

    async def aforget_user(self, actor_id: str, *, page_size: int = 100) -> ForgetUserResult:
        """Async twin of forget_user for AsyncPostgresStore / the event loop."""
        actor_id = _require_forget_actor(actor_id)
        namespaces = await _alist_all_namespaces(self.inner, prefix=(actor_id,), page_size=page_size)
        deleted = await _adelete_prefix(self.inner, (actor_id,), page_size=page_size)
        return await asyncio.to_thread(self._sidecar_forget, actor_id, deleted, len(namespaces))

    def close(self) -> None:
        self.sidecar.close()
        closer = getattr(self.inner, "close", None)
        if callable(closer):
            closer()

    def _sidecar_forget(self, actor_id: str, deleted: int, namespaces: int) -> ForgetUserResult:
        sidecar_result = self.sidecar.forget(actor_id=actor_id)
        tombstones = self.sidecar.storage.clear_tombstones(actor_id=actor_id)
        self.sidecar.storage.put_mutation(
            Mutation(
                op="forget",
                actor_id=actor_id,
                detail={"kind": "forget_user", "items_deleted": deleted, "namespaces": namespaces},
            )
        )
        return ForgetUserResult(
            namespaces=namespaces,
            items_deleted=deleted,
            tombstones_cleared=tombstones,
            sidecar=sidecar_result,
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
                    return _Prepared([], results, [], [], error)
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
        blob = "\n".join(text for _, text in scanned)
        if not blob.strip():
            return op, None, None

        fp = value_fingerprint(blob)
        if self.sidecar.storage.has_tombstone(actor_id=actor_id, fingerprint=fp):
            decision = Decision(action="skip", content="", reason="tombstone", labels=["tombstone"])
            return None, _Receipt("skip", actor_id, op, decision=decision, blob=blob), self._maybe_raise(
                actor_id, op, decision
            )

        rewritten = copy.deepcopy(dict(op.value))
        labels: list[str] = []
        reasons: list[str] = []
        any_redact = False
        for path, text in scanned:
            decision = self.gate.inspect(text, {"actor_id": actor_id, "key": op.key})
            if decision.action == "skip" or (path == KEY_PATH and decision.action != "store"):
                skip = decision if decision.action == "skip" else Decision(
                    action="skip",
                    content="",
                    reason=decision.reason or "key_not_clean",
                    labels=list(decision.labels) or ["key"],
                )
                return None, _Receipt("skip", actor_id, op, decision=skip, blob=blob), self._maybe_raise(
                    actor_id, op, skip
                )
            if decision.action == "redact":
                _set_path(rewritten, path, decision.content)
                any_redact = True
                labels.extend(decision.labels)
                if decision.reason:
                    reasons.append(decision.reason)

        if any_redact:
            receipt = _Receipt(
                "redact",
                actor_id,
                op,
                labels=list(dict.fromkeys(labels)),
                reasons=reasons,
            )
            return op._replace(value=rewritten), receipt, None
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
        self.sidecar.storage.put_tombstone(
            actor_id=receipt.actor_id,
            fingerprint=value_fingerprint(receipt.blob),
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
            found = _get_path(value, field_path)
            if found is None:
                continue
            if _is_scalar(found):
                item = (field_path, _as_text(found))
                if item[1].strip() and item not in seen:
                    seen.add(item)
                    yield item
            else:
                for item in _walk_scalars(found, prefix=field_path):
                    if item not in seen:
                        seen.add(item)
                        yield item


def _require_forget_actor(actor_id: str) -> str:
    actor_id = (actor_id or "").strip()
    if not actor_id:
        raise ValueError("forget_user needs actor_id")
    return actor_id


def _actor_from_namespace(namespace: tuple[str, ...], *, require: bool) -> str:
    actor = namespace[0] if namespace else ""
    if require and not actor:
        raise ValueError(
            "namespace[0] must be the authenticated actor_id. "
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
    """Field paths the inner store will embed. '$' means the whole item."""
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


def _get_path(obj: Any, path: str) -> Any:
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, Mapping) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _set_path(obj: dict[str, Any], path: str, value: Any) -> None:
    if path == KEY_PATH:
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


def _list_all_namespaces(store: Any, *, prefix: tuple[str, ...], page_size: int) -> list[tuple[str, ...]]:
    out: list[tuple[str, ...]] = []
    offset = 0
    while True:
        batch = store.list_namespaces(prefix=prefix, limit=page_size, offset=offset)
        if not batch:
            break
        out.extend(batch)
        if len(batch) < page_size:
            break
        offset += page_size
    return out


async def _alist_all_namespaces(store: Any, *, prefix: tuple[str, ...], page_size: int) -> list[tuple[str, ...]]:
    out: list[tuple[str, ...]] = []
    offset = 0
    while True:
        batch = await store.alist_namespaces(prefix=prefix, limit=page_size, offset=offset)
        if not batch:
            break
        out.extend(batch)
        if len(batch) < page_size:
            break
        offset += page_size
    return out


def _delete_prefix(store: Any, prefix: tuple[str, ...], *, page_size: int) -> int:
    deleted = 0
    while True:
        items = store.search(prefix, limit=page_size, offset=0)
        if not items:
            break
        for item in items:
            store.delete(item.namespace, item.key)
            deleted += 1
        if len(items) < page_size:
            break
    return deleted


async def _adelete_prefix(store: Any, prefix: tuple[str, ...], *, page_size: int) -> int:
    deleted = 0
    while True:
        items = await store.asearch(prefix, limit=page_size, offset=0)
        if not items:
            break
        for item in items:
            await store.adelete(item.namespace, item.key)
            deleted += 1
        if len(items) < page_size:
            break
    return deleted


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
    """langgraph.json store.path for Deployment: wrap AsyncPostgresStore.

    DATABASE_URL is the inner store (TTL sweep stays there). RAKHO_SIDECAR is
    the receipts SQLite until receipts move into a Postgres table.
    """
    from langgraph.store.postgres.aio import AsyncPostgresStore

    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        raise RuntimeError("DATABASE_URL is required for generate_postgres_store")
    sidecar = os.environ.get("RAKHO_SIDECAR", "rakho-gate.db")
    async with AsyncPostgresStore.from_conn_string(db_url) as inner:
        setup = getattr(inner, "setup", None)
        if callable(setup):
            await setup()
        store = GatedStore(inner, sidecar=sidecar)
        try:
            yield store
        finally:
            store.sidecar.close()
