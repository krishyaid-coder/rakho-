# GatedStore (LangGraph spike)

Rakho as a gate in front of a store people already use. Not a second memory database.

Robert's notes from 16 Dec 2026 are the contract. This spike is `GatedStore(InMemoryStore())`. Postgres is the same wrapper later.

## What it does

- Subclasses LangGraph `BaseStore` and implements **only** `batch` / `abatch`. `put`, `get`, `search`, `delete` all route through those. A delete is `PutOp(value=None)` and is not inspected.
- `index` and `ttl` on `PutOp` pass through. Inner store keeps TTL cleanup. On LangSmith Deployment a custom store **replaces** the built-in Postgres store, so wrap `AsyncPostgresStore` (or whatever you construct) rather than dropping TTL on the floor.
- **Actor is `namespace[0]`**. It must come from authentication (`@auth.on.store`), not from the agent body. This wrapper does not invent identity.
- Values are messy dicts (LangMem nests `content`). Default: scan **all string fields**, nested. Optional `fields=["content"]` to narrow.
- On skip: **no write**, refusal + mutation in the SQLite sidecar, skip attached to the LangSmith trace when a run tree exists. `on_skip="raise"` for tests. No stub keys (they would show up in search).
- GDPR: `store.delete(ns, key)` for a correction. `store.forget_user(actor_id)` for erasure: `list_namespaces(prefix=(actor,))` plus paginated deletes. Tombstone hashes for that actor are cleared (they can count as personal data after erasure). Masked refusals stay so you can prove the skip.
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

That path is the InMemory spike. Production should yield `GatedStore(AsyncPostgresStore(...))` so TTL sweep stays on Postgres. Sidecar SQLite is for the spike; a reserved namespace or a table in their Postgres avoids a second database across replicas.

## Out of this spike

- Postgres table / reserved-namespace sidecar
- Fast prefix-delete on Postgres
- NER
- Teaching `@auth.on.store` (platform code, not this wrapper)
