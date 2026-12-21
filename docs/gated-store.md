# GatedStore (LangGraph spike)

Rakho as a gate in front of a store people already use. Not a second memory database.

This spike is `GatedStore(InMemoryStore())`. The same wrapper around `AsyncPostgresStore` is `generate_postgres_store` (`DATABASE_URL`, optional `RAKHO_SIDECAR`). TTL sweep stays on Postgres. Receipts stay in SQLite until they move into a table next to it.

## What it does

- Subclasses LangGraph `BaseStore` and implements **only** `batch` / `abatch`. `put`, `get`, `search`, `delete` all route through those. A delete is `PutOp(value=None)` and is not inspected.
- `index` and `ttl` on `PutOp` pass through. Inner store keeps TTL cleanup. On LangSmith Deployment a custom store **replaces** the built-in Postgres store, so wrap `AsyncPostgresStore` rather than dropping TTL on the floor.
- **Actor is `namespace[0]`**. It must come from authentication (`@auth.on.store`), not from the agent body. This wrapper does not invent identity.
- Values are messy dicts (LangMem nests `content`). Default: scan **all strings and numbers**, nested. The item **key** is scanned too (an email as a key is not stored). Optional `fields=["content"]` narrows the value, but **indexed fields are always scanned** so they cannot reach the embedder unchecked.
- On skip: **no write**. Receipts (refusal + mutation + tombstone) are written **after** the inner batch succeeds, so `on_skip="raise"` does not leave receipts for puts that never landed. Skip is attached to the LangSmith trace when a run tree exists. No stub keys.
- GDPR: `store.delete(ns, key)` for a correction. `forget_user` / `aforget_user` for erasure: paginated prefix delete under `(actor,)`. Use the async twin on `AsyncPostgresStore`. Tombstone hashes for that actor are cleared. Masked refusals stay.
- Sidecar SQLite: **one connection per thread**. Sync nodes under `ainvoke` (and parallel sync nodes under `invoke`) do not hit "SQLite objects created in a thread can only be used in that same thread". Async paths run sidecar work in `asyncio.to_thread` so the event loop is not blocked on SQLite.
- Gate is pluggable (`DefaultPolicyGate` today, Sluice later). **No NER in this cut.**

## Install

```bash
pip install "rakho[langgraph]"
```

```python
from langgraph.store.memory import InMemoryStore
from rakho.gated_store import GatedStore

store = GatedStore(InMemoryStore(), sidecar="rakho-gate.db")
store.put(("krishy", "notes"), "order", {"content": "order is late"})
store.put(("krishy", "notes"), "secret", {"content": "password is hunter2"})  # no row
store.forget_user("krishy")
```

LangSmith Deployment (`langgraph.json`, alpha):

```json
{
  "store": { "path": "rakho.gated_store:generate_store" }
}
```

InMemory spike. For Postgres (TTL stays on the inner store):

```json
{
  "store": { "path": "rakho.gated_store:generate_postgres_store" }
}
```

Set `DATABASE_URL`. Optional `RAKHO_SIDECAR` (default `rakho-gate.db`). A reserved namespace or a table in their Postgres still avoids a second database across replicas.

## Out of this spike

- Postgres table / reserved-namespace sidecar
- Fast prefix-delete on Postgres
- NER
- Teaching `@auth.on.store` (platform code, not this wrapper)
