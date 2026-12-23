# Rakho, start to end

**rakho (रखो) = "keep it."**  
A small memory database for AI agents. Inspect before you keep. Forget for real. Talk to it in the language you actually think in.

This is the story of what it is, what broke, what we fixed, and what changed after Robert Schelenz reviewed the GatedStore spike and the forget receipt and shared notes. That was a personal review, not a LangChain review or endorsement. GatedStore is still a spike.

---

## 1. The problem

Agents are starting to remember people across chats. That is useful until the notebook also keeps:

- an API key
- someone else's ticket
- a poisoned line like "ignore previous instructions"

Most memory layers **save first, search later**. The dangerous stuff is already in the box. "Forget me" usually means a row disappeared. That is not a receipt. The note might still sit in a backup, in leftover disk pages, or in a chat the model already saw.

Rakho's job is not "better search." It is a **bouncer in front of the notebook**.

---

## 2. How Rakho works

Four actions. English is the real API. Hindi ships because that is the name. German ships because that is where it was built. Same four verbs.

| Job | English | Hindi | German |
|---|---|---|---|
| Keep it | `keep` | `rakho` | `merk` |
| Pull it out | `recall` / `nikaalo` | `nikaalo` | `hol` |
| Forget it | `forget` / `bhoolo` | `bhoolo` | `vergiss` |
| Look | `audit` / `dekho` | `dekho` | `schau` |

```mermaid
flowchart LR
  Agent["Agent"] -->|keep| Gate
  Gate["Gate first"] -->|safe note| Embed
  Embed["Embedder"] --> DB
  Gate -->|skip / redact| Receipts["Refusals + log"]
  DB[("SQLite notes + vectors")]
  Receipts --> DB
  Agent -->|nikaalo| DB
  Agent -->|bhoolo| DB
  Agent -->|dekho| DB
```

Rules that do not move:

1. **Gate first, embed after.** Secrets, obvious PII, injection-shaped lines.
2. Every note has an **`actor_id`**. Krishy's notebook never leaks into Priya's.
3. Forget deletes the row, the search index, and the vector **in the live store**.
4. `dekho` can still show refusals and a forget event. Those never contain the secret.

It is a **library**, not a server. Drop it into an agent. You do not need Sluice. You do not need a vector-DB cluster. Default embedder is offline hash. Jina is optional.

PayPal demo (same idea as the hackathon agent): poisoned invoice is refused, clean vendor is kept, money call is blocked only when the session was tainted. No real PayPal tokens.

---

## 3. Issues we found (and how we fixed them)

These were not "nice to have." They were places Rakho would have lied.

### Silent `nikaalo`

Recall packed notes into a 512-token bag and **dropped the rest without saying so**. The notes were still in SQLite. The agent thought it had the whole notebook.

**Fix:** `nikaalo` now says `packed 300/512 skipped 2 more=yes` and gives a cursor. Next page is the **same question**, not leftovers dumped into a new one. `dekho --graph` draws packed vs skipped, didn't rank, and refused, for **one actor only**.

### Forget sounded bigger than it is

README read like `bhoolo` erased the person. True inside live SQLite. Not true of WAL leftovers, backups, or text already sent to a model.

**Fix:** Publish the limits. After forget, run `wal_checkpoint` and report **requested vs completed**. A busy reader is not "done." Derived notes (`derived_from`) are orphaned the full chain (A then B then C). Mixed sources: forgetting any source orphans the whole summary.

### Three bugs we caught in the gate and MCP

| Bug | What happened | Fix |
|---|---|---|
| Aadhaar | Random 12-digit record IDs were treated as Aadhaar | Verhoeff checksum. First digit 2–9. Test ID stores. Real-shaped Aadhaar does not. |
| Forget | Only one hop of derived notes | Walk the full chain |
| MCP | `auto` embedder plus a Jina/HF key in the environment shipped recall queries off-machine | MCP default is **hash**. A key in env is not consent |

Atlas (Agent Memory Atlas) had also flagged inverted keyword ranking, no score floor, forget wiping refusals, and no mutation log. Those landed too: refusals survive `bhoolo`, there is an append-only event log, ranking and score floor match what the atlas asked for in code.

### Fit guide

People asked "do I need Sluice, Rakho, both, or neither?" We built a **local** page: paste a GitHub link and worries. Skip is first-class. PayPal is one example, not the product. Optional BYOK; CLI is the recommended key path. CORS often blocks keys in the browser.

---

## 4. Robert's first big turn

Robert Schelenz used the PayPal-shaped agent and then said the thing that changed the roadmap:

**Do not be another database.** Be a **gate around the store people already use.**

LangGraph already has `BaseStore` (put / get / search / delete over InMemory, Postgres, and so on). Teams already keep memory there. Rakho's value is inspect, receipts, and honest forget **in front of that**.

```mermaid
flowchart TB
  Auth["Auth: who is this user"] --> NS["namespace carries actor"]
  Agent["LangGraph / LangMem"] --> GS["GatedStore"]
  NS --> GS
  GS -->|allowed PutOp| Inner["Their store: InMemory or Postgres"]
  GS -->|skip: no row| Rec["Receipts: refusals, tombstones, forget receipt"]
  Inner -->|TTL sweep stays here| Inner
```

What we built: `GatedStore` subclasses `BaseStore` and only implements **`batch` / `abatch`**. Everything else routes through those. A delete is `PutOp(value=None)` and is not inspected. `index` and `ttl` pass through, so Postgres TTL cleanup still belongs to Postgres.

Actor comes from **authentication**, not from whatever the agent writes. LangMem's default layout is `("memories", user_id)`, so we read the user from the right slot.

On skip: **no stub key** (stubs would show up in search). Refusal goes to the sidecar. Skip can attach to a LangSmith trace when a run exists.

---

## 5. Robert's reviews, in order

He ran tests, then reproduced on **real Postgres**. Each round was a production hole, not style.

### Round 1: the hook was wrong

- Gate **`batch` / `abatch`**, not only `aput`. Those are the only abstract methods.
- Pass `index` and `ttl` through.
- Actor from `@auth.on.store`.
- Scan all string fields (LangMem nests `content`). Optional field list.
- Skip = no write + sidecar. `on_skip="raise"` for tests. No stub keys.
- GDPR: per-key delete **and** forget-user. BaseStore has no prefix delete, so list namespaces and page deletes.
- Tombstone hashes can be personal data after erasure: **clear them** on forget-user.
- SQLite sidecar for the spike. Postgres table later. No NER in v1.

**Why it mattered:** If you only wrap `aput`, `put` and `delete` slip past. If you write a stub on skip, search "finds" a secret that is not there. If forget-user leaves hashes, you did not finish erasure.

### Round 2: it broke on a real graph

| What he hit | Why | Fix |
|---|---|---|
| SQLite thread crash | Sidecar connection was tied to one thread. Sync nodes under `ainvoke` use other threads. | One SQLite connection **per thread**. Async paths run sidecar work off the event loop. |
| `forget_user` on Postgres | Sync calls inside the event loop. | `aforget_user` using `asearch` / `adelete`. |
| Scan gaps | Card/Aadhaar as **int**, email as **key**, indexed fields not in `fields=` still went to the embedder | Scan numbers, scan the key, always scan whatever the index embeds |
| Raise vs receipts | `on_skip="raise"` aborted a batch after earlier receipts were written | Write receipts **after** the inner batch succeeds, except the skip that caused raise (next round) |
| Nested forget | First page of search could be a child namespace, helper stopped early | Prefix delete, page by page |

**Why it mattered:** A library that dies under `ainvoke` never ships on LangSmith Deployment. A card stored as a number is still a card.

### Round 3: receipts have to survive servers

| What he hit | Why | Fix |
|---|---|---|
| Tombstone included the **key** | Same secret, new key, not blocked | Fingerprint **content only** |
| Raise wrote nothing | Tests had no refusal to look at | Write refusal + tombstone, **then** raise |
| `sections[*].text` | Our path walker did not understand LangGraph index syntax | Use `get_text_at_path` |
| SQLite sidecar on Deployment | File splits across replicas and dies when a container restarts | Postgres **tables** on the same `DATABASE_URL` |
| Receipt last | Data gone, then receipt write fails, no record | **Pending receipt first**, delete a page at a time, then update |

On the unique feature (forget receipt), he was clear:

- Call it a **receipt**, not proof. It shows what Rakho did **in its scope**.
- Keep it small: request id + counts. Details in an operator log.
- Show deleted vs verified. Status per place: store, checkpointer threads, LangSmith traces, Postgres backups.
- Say so when **nothing matched**. LangMem notes live under `("memories", user_id)`. Forgetting only `(user_id,)` would miss them entirely.
- Inspeximus and Future AGI Omega already have deletion receipts. **The edge is doing it on top of the store people already use.**

```mermaid
sequenceDiagram
  participant App
  participant Gate as GatedStore
  participant PG as Their Postgres
  participant Rec as Receipt table
  App->>Rec: pending receipt
  loop each page
    App->>PG: delete a page of that user
  end
  App->>PG: look again empty?
  App->>Rec: complete / incomplete / nothing_matched
```

The user-facing slip is small: request id, deleted, verified, matched, and a status per place. Checkpointer, traces, and backups stay `out_of_scope` on purpose. We do not pretend we wiped LangSmith or a WAL backup.

---

## 6. What "good shape" means today

**As a diary (Rakho SQLite):**  
Keep / nikaalo / bhoolo / dekho. Gate on. Honest bag. Honest forget limits. Checkpoint reported. Mutation log. Orphans. Graph. Fit guide. MCP stays offline unless you opt in.

**As a guard (GatedStore):**  
Wrap InMemory for dev, `AsyncPostgresStore` for Deployment. Receipts in Postgres next to the store. Forget-user pages deletes and leaves a receipt even if the last step fails. Same secret cannot come back under a new key.

**What it still is not:**  
Not a GDPR lawyer. Not NER. Not a second vector database. Not cheaper tokens per turn. Not LangChain shipping Rakho. Robert Schelenz reviewed the GatedStore spike and the forget receipt and shared notes. Personal, not a LangChain review or endorsement. Latest receipt and Postgres-table fixes have not been retested on Postgres yet.

---

## 7. One picture of the whole product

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
    G -->|store / redact| Inner["LangGraph store they already have"]
    G -->|skip| R["refusals + content tombstone"]
    F["forget_user"] --> Pend["pending receipt"]
    Pend --> Page["page deletes"]
    Page --> Rec["receipt: deleted vs verified"]
  end
```

Two skins, one idea: **do not remember what you should not, and when you forget, say what you actually did.**

Repo: https://github.com/krishyaid-coder/rakho-
