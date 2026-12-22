# GatedStore (LangGraph spike)

Rakho as a gate in front of a store people already use. Not a second memory database.

This spike is `GatedStore(InMemoryStore())`. `generate_postgres_store` wraps `AsyncPostgresStore` and keeps receipts in a **Postgres table** on the same `DATABASE_URL` so replicas share them and a container restart does not drop a local SQLite file. TTL sweep stays on Postgres.

## What it does

- Subclasses LangGraph `BaseStore` and implements **only** `batch` / `abatch`. A delete is `PutOp(value=None)` and is not inspected. `index` and `ttl` pass through.
- **Actor** is `namespace[0]`, or `namespace[1]` for LangMem `("memories", user_id)`. It must come from `@auth.on.store`.
- Scan: all strings and numbers, the item key, and whatever the index embeds, including LangGraph paths like `sections[*].text` via `get_text_at_path`. Tombstones fingerprint **content only**, so the same secret under a new key is still blocked.
- On skip: no write. `on_skip="raise"` still writes the refusal and tombstone, then raises. Redact receipts for other puts in that aborted batch are not written.
- GDPR: `forget_user` / `aforget_user` write a **pending receipt first**, then delete **a page at a time**, then update the receipt. Prefixes include `(actor,)` and LangMem `("memories", actor)`. If nothing matched, the receipt says so.
- The object is a **receipt**, not a proof. It shows what Rakho did in its live store. Checkpointer threads, LangSmith traces, and Postgres backups are listed as `out_of_scope`.
- Gate is pluggable. **No NER in this cut.**

## Install

```bash
pip install "rakho[langgraph]"
pip install "rakho[postgres]"   # Deployment receipts table
```

```python
from langgraph.store.memory import InMemoryStore
from rakho.gated_store import GatedStore

store = GatedStore(InMemoryStore(), sidecar="rakho-gate.db")
store.put(("krishy", "notes"), "order", {"content": "order is late"})
result = store.forget_user("krishy")
print(result.receipt.to_public_dict())
```

LangSmith Deployment (`langgraph.json`, alpha):

```json
{
  "store": { "path": "rakho.gated_store:generate_postgres_store" }
}
```

Set `DATABASE_URL`. Receipts go to tables `rakho_refusals`, `rakho_tombstones`, `rakho_mutations`, `rakho_forget_receipts`.

InMemory path remains `rakho.gated_store:generate_store`.

Inspeximus and Omega Memory already ship deletion receipts. The edge here is doing it **on top of the store people already use**.

## Out of this spike

- Fast prefix-delete on Postgres
- NER
- Teaching `@auth.on.store` (platform code, not this wrapper)
- Clearing LangSmith traces or Postgres backups (named on the receipt as out of scope)
