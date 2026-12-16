"""LangGraph BaseStore wrapper: gate every PutOp, receipts in a Rakho sidecar.

Hook batch/abatch only. put/get/search/delete route through those. A delete is
PutOp(value=None) and is not inspected. index and ttl pass through untouched.

Actor is namespace[0]. That value must come from auth (@auth.on.store), not
from whatever the agent writes. This wrapper does not invent identity.

Spike sidecar is SQLite. Production can swap a reserved namespace or a table
in their Postgres later. NER is not in this cut: the gate is pluggable.
"""

from __future__ import annotations

import contextlib
import copy
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from langgraph.store.base import BaseStore, PutOp
from langgraph.store.memory import InMemoryStore

from rakho.gate import PolicyGate, mask_preview
from rakho.models import Decision, Mutation, Refusal
from rakho.storage import value_fingerprint
from rakho.store import Rakho, coerce_gate

OnSkip = Literal["drop", "raise"]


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
        forwarded, results, index_map = self._prepare(list(ops))
        if forwarded:
            inner_results = self.inner.batch(forwarded)
            for dest, value in zip(index_map, inner_results):
                results[dest] = value
        return results

    async def abatch(self, ops: Iterable[Any]) -> list[Any]:
        forwarded, results, index_map = self._prepare(list(ops))
        if forwarded:
            inner_results = await self.inner.abatch(forwarded)
            for dest, value in zip(index_map, inner_results):
                results[dest] = value
        return results

    def forget_user(self, actor_id: str, *, page_size: int = 100) -> ForgetUserResult:
        """GDPR-style erasure. Per-key delete is store.delete. This is the prefix wipe.

        BaseStore has no prefix delete, so: list_namespaces(prefix=(actor,)) then
        paginated search+delete. Tombstone hashes for that actor are dropped;
        they can count as personal data after erasure. Masked refusals stay.
        """
        actor_id = (actor_id or "").strip()
        if not actor_id:
            raise ValueError("forget_user needs actor_id")
        namespaces = _list_all_namespaces(self.inner, prefix=(actor_id,), page_size=page_size)
        deleted = 0
        for ns in namespaces:
            deleted += _delete_namespace(self.inner, ns, page_size=page_size)
        deleted += _delete_prefix(self.inner, (actor_id,), page_size=page_size)
        sidecar_result = self.sidecar.forget(actor_id=actor_id)
        tombstones = self.sidecar.storage.clear_tombstones(actor_id=actor_id)
        self.sidecar.storage.put_mutation(
            Mutation(
                op="forget",
                actor_id=actor_id,
                detail={"kind": "forget_user", "items_deleted": deleted, "namespaces": len(namespaces)},
            )
        )
        return ForgetUserResult(
            namespaces=len(namespaces),
            items_deleted=deleted,
            tombstones_cleared=tombstones,
            sidecar=sidecar_result,
        )

    def close(self) -> None:
        self.sidecar.close()
        closer = getattr(self.inner, "close", None)
        if callable(closer):
            closer()

    def _prepare(self, ops: list[Any]) -> tuple[list[Any], list[Any], list[int]]:
        forwarded: list[Any] = []
        results: list[Any] = [None] * len(ops)
        index_map: list[int] = []
        for i, op in enumerate(ops):
            if isinstance(op, PutOp) and op.value is not None:
                gated = self._gate_put(op)
                if gated is None:
                    continue
                forwarded.append(gated)
                index_map.append(i)
            else:
                forwarded.append(op)
                index_map.append(i)
        return forwarded, results, index_map

    def _gate_put(self, op: PutOp) -> PutOp | None:
        actor_id = _actor_from_namespace(op.namespace, require=self.require_actor)
        scanned = list(_strings_to_scan(op.value, self.fields))
        blob = "\n".join(text for _, text in scanned)
        if not blob.strip():
            return op

        fp = value_fingerprint(blob)
        if self.sidecar.storage.has_tombstone(actor_id=actor_id, fingerprint=fp):
            decision = Decision(action="skip", content="", reason="tombstone", labels=["tombstone"])
            self._refuse(actor_id, op, decision, blob)
            return None

        rewritten = copy.deepcopy(dict(op.value))
        labels: list[str] = []
        reasons: list[str] = []
        any_redact = False
        for path, text in scanned:
            decision = self.gate.inspect(text, {"actor_id": actor_id, "key": op.key})
            if decision.action == "skip":
                self._refuse(actor_id, op, decision, blob)
                return None
            if decision.action == "redact":
                _set_path(rewritten, path, decision.content)
                any_redact = True
                labels.extend(decision.labels)
                if decision.reason:
                    reasons.append(decision.reason)

        if any_redact:
            self.sidecar.storage.put_mutation(
                Mutation(
                    op="redact",
                    actor_id=actor_id,
                    target_id=op.key,
                    detail={"labels": list(dict.fromkeys(labels)), "reasons": reasons},
                )
            )
            return op._replace(value=rewritten)
        return op

    def _refuse(self, actor_id: str, op: PutOp, decision: Decision, blob: str) -> None:
        refusal = Refusal(
            actor_id=actor_id,
            reason=decision.reason,
            labels=list(decision.labels),
            preview=mask_preview(blob, decision),
        )
        self.sidecar.storage.put_refusal(refusal)
        self.sidecar.storage.put_tombstone(
            actor_id=actor_id,
            fingerprint=value_fingerprint(blob),
            reason=decision.reason,
            labels=list(decision.labels),
        )
        self.sidecar.storage.put_mutation(
            Mutation(
                op="skip",
                actor_id=actor_id,
                target_id=op.key,
                detail={"reason": decision.reason, "labels": list(decision.labels)},
            )
        )
        _attach_skip_to_trace(refusal)
        if self.on_skip == "raise":
            raise GatedSkip(
                actor_id=actor_id,
                key=op.key,
                reason=decision.reason,
                labels=list(decision.labels),
            )


def _actor_from_namespace(namespace: tuple[str, ...], *, require: bool) -> str:
    actor = namespace[0] if namespace else ""
    if require and not actor:
        raise ValueError(
            "namespace[0] must be the authenticated actor_id. "
            "Set it in @auth.on.store, not from the agent body."
        )
    return actor or "unknown"


def _walk_strings(obj: Any, prefix: str = "") -> Iterable[tuple[str, str]]:
    if isinstance(obj, str):
        if prefix:
            yield prefix, obj
        return
    if isinstance(obj, Mapping):
        for key, value in obj.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            yield from _walk_strings(value, path)
        return
    if isinstance(obj, list):
        for i, value in enumerate(obj):
            path = f"{prefix}[{i}]" if prefix else f"[{i}]"
            yield from _walk_strings(value, path)


def _get_path(obj: Any, path: str) -> Any:
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, Mapping) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _set_path(obj: dict[str, Any], path: str, value: Any) -> None:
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


def _strings_to_scan(value: Mapping[str, Any], fields: list[str] | None) -> Iterable[tuple[str, str]]:
    if not fields:
        yield from _walk_strings(dict(value))
        return
    for field in fields:
        found = _get_path(value, field)
        if found is None:
            continue
        if isinstance(found, str):
            if found.strip():
                yield field, found
        else:
            yield from _walk_strings(found, prefix=field)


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


def _delete_namespace(store: Any, namespace: tuple[str, ...], *, page_size: int) -> int:
    deleted = 0
    while True:
        items = store.search(namespace, limit=page_size, offset=0)
        if not items:
            break
        progressed = False
        for item in items:
            if item.namespace != namespace:
                continue
            store.delete(item.namespace, item.key)
            deleted += 1
            progressed = True
        if not progressed or len(items) < page_size:
            break
    return deleted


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
