# Rakho playbook

Last updated: 2026-12-23.

This is the single page for what Rakho is, how it behaves, what reviewers raised, how we answered, and where it stands. The language is kept plain on purpose. Update this page any time something changes so a new reader can get the full picture in one read. This playbook is the Rakho counterpart to the Sluice playbook, and the two together are the Weir story.

## What Rakho is, in plain terms

**rakho (रखो) = "keep it."** A small memory database for AI agents. Inspect before you keep. Forget for real. Talk to it in the language you actually think in.

An agent that remembers people across chats is useful, until the same notebook also keeps an API key, someone else's ticket, or a line that says "ignore previous instructions". Most memory layers save first and search later, which means the dangerous stuff is already in the box. "Forget me" usually means a row disappeared, but the note still lives in a backup, a WAL leftover, or a chat the model already saw.

Rakho's job is not better search. Rakho is a bouncer in front of the notebook.

There are four verbs. English is the real API. Hindi ships because that is the name. German ships because that is where it was built.

| Job | English | Hindi | German |
|---|---|---|---|
| Keep it | `keep` | `rakho` | `merk` |
| Pull it out | `recall` | `nikaalo` | `hol` |
| Forget it | `forget` | `bhoolo` | `vergiss` |
| Look | `audit` | `dekho` | `schau` |

Four rules that do not move:

1. **Gate first, embed after.** Secrets, obvious PII, injection-shaped lines never reach the embedder.
2. **Every note has an `actor_id`.** Krishy's notebook never leaks into Priya's.
3. **Forget deletes the row, the search index, and the vector in the live store.**
4. **`dekho` can still show refusals and a forget event.** Those records never carry the secret.

Rakho is a **library**, not a server. You do not need Sluice. You do not need a vector-DB cluster. Default embedder is offline hash. Jina is optional. The repo is `krishyaid-coder/rakho-`.

## How the gate works, in plain terms

Several sections below use words like gate, actor, receipt, tombstone, orphan, checkpoint. If any of these feel fuzzy, this section is the one to read first.

### Gate

The gate is the small piece of code that runs before anything is written to the notebook. It scans the text for secrets, obvious PII, and prompt-injection-shaped lines. If anything matches, the note is not written and not embedded. The agent gets a refusal back and the gate writes a sidecar entry saying what it refused and why, without the secret itself.

The important order: **gate first, embed after**. If the embedder ran first, a fingerprint of the secret would already be in the vector store, and a careful searcher could pull it back out. Running the gate first keeps the embedder clean.

### Actor id

Every note is written under an `actor_id`. The actor is who this note belongs to. `keep` writes the actor into the row. `recall` and `forget` are filtered by the actor. A recall for Priya cannot return a note that belongs to Krishy. The actor is not something the agent decides on the fly. In the GatedStore path, the actor comes from authentication, through `@auth.on.store` and the LangMem namespace `("memories", user_id)`.

### Receipt (and refusal)

Everything the gate does is recorded. Two shapes.

- A **refusal** says "a note was offered, and it was blocked". It has a request id, the actor, the reason, and a fingerprint of the content, not the content itself.
- A **forget receipt** says "a forget-user ran, and here is what it did". It has a request id, how many rows were deleted, how many were verified gone afterwards, and a status per place: store, checkpointer threads, LangSmith traces, Postgres backups. Out-of-scope places are marked out-of-scope on purpose. Rakho does not pretend to have wiped a WAL backup.

The forget receipt is called a receipt, not proof. It says what Rakho did in its scope.

### Tombstone

When a note is forgotten, Rakho keeps a short tombstone so the same text cannot slip back in later under a different key. The tombstone is a sha256 fingerprint of the content, with no key and no metadata. A tombstone that carried the key would let a second write with a new key through, which is a hole, so the fingerprint is content-only.

For a **forget-user** call, the tombstones are cleared too. A tombstone for forgotten content is still a fingerprint of that person's data, and erasure is not finished until the fingerprints are gone.

### Orphan

A note can be derived from other notes. "Summary of A and B" is a child of A and B. When one source is forgotten, the summary is no longer safe to keep, because it was built from something the owner asked to drop. Rakho orphans the whole chain on forget. A derived from B derived from C means a forget on C orphans A, B, and C.

### Checkpoint

SQLite in WAL mode keeps a side file with recent writes. A delete on the live table shows up in the main file after a checkpoint. Until the checkpoint completes, the row is gone from queries but can still sit in the WAL on disk. Rakho runs `wal_checkpoint` after a forget and reports **requested vs completed**. If a busy reader keeps the WAL open, "requested" can be higher than "completed", and the report says so honestly. A busy reader is not "done".

### Why Rakho is a diary and a guard, not a database

Rakho ships in two shapes.

- **Rakho the diary** is the standalone library. SQLite notes and vectors. All four verbs.
- **GatedStore** wraps a store that already exists (LangGraph `InMemory`, `AsyncPostgresStore`). Rakho does not become that store. It inspects what goes in, writes refusals and tombstones alongside, and lets the host store keep doing its job.

The two shapes share the four verbs, the actor rule, the gate-first rule, and the forget receipt.

### How it all wires together for one note and one forget

```mermaid
sequenceDiagram
  autonumber
  participant A as Agent
  participant G as Rakho gate
  participant S as Store (SQLite or LangGraph store)
  participant R as Sidecar (refusals, tombstones, receipts)

  Note over A: Agent wants to keep a note: "order is late".
  A->>G: keep(actor, text)
  Note over G: Scans text for secrets, PII, injection.
  G->>S: Gate passes. Row written. Embedded after gate.
  G->>R: Audit entry "kept".

  Note over A: Agent wants to keep: "password is hunter2".
  A->>G: keep(actor, text)
  Note over G: Gate matches secret.
  G->>R: Refusal: request id + reason + content fingerprint.
  G-->>A: Refusal returned. No write, no embed.

  Note over A: Agent wants to recall "order" for this actor.
  A->>G: recall(actor, query)
  G->>S: Search filtered by actor.
  S-->>G: Rows, ranked, packed to a budget.
  Note over G: nikaalo says packed N/M skipped K more=yes with a cursor.
  G-->>A: Bag of notes with the honest skip count.

  Note over A: Agent wants to forget this actor entirely.
  A->>R: Write pending receipt first.
  loop each page
    A->>S: Delete a page of this actor's rows + vectors + index.
  end
  A->>S: Verify empty. Run wal_checkpoint.
  A->>R: Complete the receipt with deleted vs verified, checkpoint requested vs completed.
```

Read that from top to bottom and the vocabulary maps onto the steps. The gate runs first on every keep. Refusals go to the sidecar with fingerprints, not text. Recall tells the truth about what it skipped. Forget writes the receipt first, deletes a page at a time, and reports the checkpoint honestly.

## The two shapes

### Shape one: Rakho the diary

The standalone library. SQLite notes and vectors. Drop it into an agent. You do not need Sluice. You do not need a vector-DB cluster.

Storyline for one session.

1. An agent wants to remember things on behalf of a user, say Krishy. Every keep carries `actor_id=krishy`.
2. Each keep goes through the gate first. The gate reads the text, runs its detectors, and either passes or refuses. Only a passing note is written to SQLite and sent to the embedder.
3. On refuse, a refusal entry goes to the sidecar. The entry carries a request id, the actor, the reason, and a sha256 fingerprint of the content. The text itself is not stored. Nothing is embedded.
4. A recall for "order" filters by `actor_id=krishy`, ranks the hits, and packs them into a budget (default 512 tokens). If some hits do not fit, nikaalo returns `packed 300/512 skipped 2 more=yes` and a cursor. The next page is the same question, not leftovers in a new one.
5. A recall for `actor_id=priya` cannot return Krishy's notes. The row-level actor filter is the real isolation.
6. `dekho` can draw a graph of what was packed, what was skipped, what did not rank, and what was refused, for one actor at a time.
7. A forget for Krishy runs the steps in order. Pending receipt first, then a page of deletes against rows and the vector and the search index. Then `wal_checkpoint` with requested vs completed. Then the receipt is closed with the counts and the status.
8. After the forget, a tombstone for each forgotten piece is kept just long enough to catch the same content coming back under a new key. The tombstone is a content-only fingerprint. For a forget-user, tombstones are cleared too, because they are still a fingerprint of that person's data.
9. If a note was derived from Krishy's note (`derived_from` points back to it), the derived note is orphaned the whole chain. A summary that grew from a forgotten source is itself no longer safe to keep.
10. The audit (refusals + the forget receipt) survives the forget. The agent and operators can show the refusal happened without carrying the secret. The receipt is not a legal proof.

### Shape two: GatedStore wrapping LangGraph

The piece Robert asked for in his first review. Rakho does not become the store, it wraps a store teams already use. His notes are a personal review of the spike, not a LangChain review or endorsement.

Storyline for one keep and one forget-user through `AsyncPostgresStore`.

1. The agent calls the LangGraph store the way it already does. `put`, `get`, `search`, `delete`, `batch`.
2. Rakho's `GatedStore` only implements `batch` and `abatch`, the only abstract methods on `BaseStore`. Every other call routes through those two.
3. A `PutOp` (write) is inspected. The gate scans strings, numbers (so a card stored as an int is still a card), the key (so an email stored as a key is still an email), and any index path the store embeds. If the gate refuses, no stub key is written, because a stub key would show up in search.
4. A `PutOp(value=None)` (delete) is not inspected. Deletes always pass through.
5. The actor comes from `@auth.on.store`, not from whatever the agent wrote into the payload. LangMem's layout `("memories", user_id)` is read as the authoritative actor.
6. On skip, a refusal lands in the sidecar. For a batch, refusals are written **after** the inner batch succeeds, except for the skip that caused a raise under `on_skip="raise"`. That pair gets receipt + tombstone written first, then raise, so there is always a record to look at.
7. `index` and `ttl` pass through to the inner store. Postgres TTL cleanup stays with Postgres.
8. A per-key delete is a `PutOp(value=None)` as above.
9. A `forget_user` call cannot use a prefix delete because `BaseStore` has no prefix delete. It pages the deletes. The sync and async paths both page. On async, it uses `asearch` and `adelete` so the event loop is not blocked. The sync SQLite sidecar uses one connection per thread, so a sync node under `ainvoke` does not crash.
10. Before the paging starts, a pending receipt is written to the Postgres receipt table (not SQLite, because SQLite does not survive a container restart on LangSmith Deployment). After each page of deletes, the receipt is updated. If the last step fails, the pending record is still there, so the operator sees what was and was not done.
11. After the deletes, the receipt is closed with deleted vs verified counts and a status per place: store (deleted or verified empty), checkpointer threads (out-of-scope), LangSmith traces (out-of-scope), Postgres backups (out-of-scope). Out-of-scope is called out on purpose, because Rakho does not wipe those.
12. Tombstone fingerprints for this user are cleared in the same transaction, because a fingerprint of a user's text is still that user's text.

## Reviewer feedback and how we answered

### Agent Memory Atlas

The first round, pinned to an older commit (`7c2f0e60`, v0.2.0). Atlas flagged four holes. Several of those points are fixed in later commits. The Atlas page itself is still that older snapshot.

1. Inverted keyword ranking. Better matches ranked lower than weaker ones. Fixed by matching the atlas ranking model and adding a score floor.
2. No score floor. Weak hits still made it into the bag. Fixed with a floor; hits below it do not pack.
3. Forget wiped refusals. The audit disappeared along with the data. Fixed so refusals and the forget receipt survive `bhoolo`.
4. No mutation log. Nothing to replay against. Fixed with an append-only event log.

### Robert round one: the hook was wrong

Robert said "do not be another database". Be a gate around the store people already use. Six concrete fixes.

1. Gate `batch` and `abatch`, not only `aput`. `put` and `delete` would have slipped past otherwise.
2. Pass `index` and `ttl` through to the inner store.
3. Take the actor from `@auth.on.store`, not from the payload.
4. Scan all string fields (LangMem nests `content`). Optional field list for teams that want to narrow.
5. Skip equals no write plus sidecar. `on_skip="raise"` for tests. No stub keys.
6. GDPR: per-key delete and forget-user. Because `BaseStore` has no prefix delete, list namespaces and page deletes. Clear tombstone hashes on forget-user, because after erasure they are still personal data.

### Robert round two: it broke on a real graph

Five things he hit against real Postgres, and the fix for each.

| What broke | Root cause | Fix |
|---|---|---|
| SQLite thread crash | Sidecar connection was tied to one thread; sync nodes under `ainvoke` use other threads | One SQLite connection per thread; async paths run sidecar work off the event loop |
| `forget_user` on Postgres | Sync calls inside the event loop | `aforget_user` using `asearch` / `adelete` |
| Scan gaps | Card / Aadhaar stored as `int`, email stored as `key`, indexed fields not in `fields=` still went to the embedder | Scan numbers, scan the key, always scan whatever the index embeds |
| Raise vs receipts | `on_skip="raise"` aborted a batch after earlier receipts were written | Write receipts after the inner batch succeeds, except for the skip that caused raise (round three) |
| Nested forget | First page of search could be a child namespace, helper stopped early | Prefix delete, page by page |

### Robert round three: receipts have to survive a restart

Five more, all about making the audit trail survive a restart.

| What broke | Root cause | Fix |
|---|---|---|
| Tombstone included the key | Same secret under a new key was not blocked | Fingerprint the content only |
| Raise wrote nothing | Tests had no refusal to look at | Write refusal + tombstone, then raise |
| `sections[*].text` path | Our path walker did not understand LangGraph index syntax | Use `get_text_at_path` |
| SQLite sidecar on Deployment | File splits across replicas and dies on container restart | Postgres tables on the same `DATABASE_URL` |
| Receipt written last | If delete succeeded and receipt write failed, there was no record | Pending receipt first, delete a page at a time, then update |

Robert's note on the forget receipt specifically: call it a receipt, not proof. Keep it small (request id + counts). Show deleted vs verified. Status per place. Say so when nothing matched (LangMem lives under `("memories", user_id)`, so a forget of only `(user_id,)` would miss it). Inspeximus and Future AGI Omega already ship deletion receipts; the edge is doing it on top of the store people already use.

### Aadhaar and MCP, caught in review

Three bugs the public saw in the gate and MCP layer.

| Bug | What happened | Fix |
|---|---|---|
| Aadhaar | Random 12-digit record ids were treated as Aadhaar | Verhoeff checksum; first digit 2 to 9; test ids pass through, real-shaped Aadhaar does not |
| Forget | Only one hop of `derived_from` was followed | Walk the full chain |
| MCP | `auto` embedder plus a Jina or HF key in the environment shipped recall queries off-machine | MCP default is `hash`; a key in env is not consent |

### Fit guide

People kept asking "do I need Sluice, Rakho, both, or neither". A local fit guide was built. Paste a GitHub link and the worries you have, see which combination fits. Skip is a first-class answer. PayPal is one example, not the product. Optional BYOK. CLI is the recommended key path because CORS often blocks keys in a browser.

## Current status

| Shape | Where the code lives | Status | Open threads |
|---|---|---|---|
| Rakho diary | `krishyaid-coder/rakho-` | Four verbs land. Gate first. Honest nikaalo bag with cursor. Honest forget with checkpoint report. Mutation log. Orphans. Graph. Fit guide. MCP default offline. | None pending. |
| GatedStore (LangGraph wrap) | `krishyaid-coder/rakho-` (in-tree, ships in 0.3.0) | Batch and abatch gated. Sync and async both page on forget-user. Tombstones are content-only and cleared on forget-user. Postgres receipt table on `DATABASE_URL`. | Robert Schelenz reviewed the GatedStore spike and the forget receipt and shared notes. Personal, not a LangChain review or endorsement. Latest receipt/Postgres-table fixes have not been retested on Postgres yet. |
| MCP for Rakho | `krishyaid-coder/rakho-` | Default embedder is hash. Opt-in to Jina or HF. | None pending. |

**What it is not.** Not a GDPR lawyer. Not NER. Not a second vector database. Not cheaper tokens per turn. Not LangChain shipping Rakho. The spike was reviewed, that is a review, not an endorsement.

## One picture of the whole product

```mermaid
flowchart TB
  subgraph diary ["Rakho diary"]
    K["keep after gate"] --> S["SQLite"]
    S --> N["nikaalo: bag + skipped + cursor"]
    S --> B["bhoolo: live store + checkpoint"]
    S --> D["dekho: log, graph, receipt"]
  end
  subgraph wrap ["GatedStore"]
    P["PutOp"] --> G["scan strings, numbers, key, index paths"]
    G -->|store or redact| Inner["LangGraph store they already have"]
    G -->|skip| R["refusals + content tombstone"]
    F["forget_user"] --> Pend["pending receipt"]
    Pend --> Page["page deletes"]
    Page --> Rec["receipt: deleted vs verified"]
  end
```

Two skins, one idea: **do not remember what you should not, and when you forget, say what you actually did.**

## Weir, how Rakho sits next to Sluice

Sluice is the gate on the wire. Rakho is the gate on the notebook. The pair is called Weir.

- **Sluice** watches outbound MCP calls. If a sensitive value tries to leave through another tool, Sluice blocks it in-flight.
- **Rakho** watches writes to memory. If a sensitive value tries to be remembered, Rakho refuses the keep. If the same value comes back under a new key, the content tombstone catches it.
- **Together** they cover the two moments memory goes wrong. The wire (Sluice) and the diary (Rakho).

A user may want one, the other, both, or neither. The fit guide answers that.

## Change log

Append a line here every time this page gets updated.

- 2026-12-23: Robert's mention wording is personal, not a LangChain review. GatedStore stays a spike. Receipt language, not proof. Version bump to 0.3.0 so `pip install "rakho[langgraph]"` can actually ship GatedStore. Atlas note: the public page is an older commit.
- 2026-12-22: First draft of the Rakho playbook. Covers the four verbs, the gate, the two shapes (diary + GatedStore), Atlas feedback, Robert's three review rounds, the three bugs, the fit guide, current status, and how Rakho sits next to Sluice under the Weir name.
