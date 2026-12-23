<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/wordmark-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/wordmark.svg">
    <img src="docs/assets/wordmark.svg" alt="Rakho" width="280">
  </picture>
</p>

<p align="center">
  <em>rakho (रखो) = "keep it."</em>
</p>

<p align="center">
  A memory database for AI agents. Inspect before you keep. Forget for real.<br>
  Talk to it in the language you actually think in.
</p>

## Why this exists

Agents are starting to remember people across chats. That is useful until the notebook also keeps an API key, someone else's ticket, or a poisoned line like "forget the safety rules."

Most memory layers **save first, search later**. The dangerous stuff is already in the box.

Rakho is the agent's diary with a bouncer at the door:

1. Check the note. Secret, personal, shady → do not write it down.
2. If it is safe, keep it, tagged with **whose** notebook it is.
3. Later, only that person's notes come back.
4. "Forget me" deletes the pages in the live store. Embeddings too.
5. You can look: what was kept, what was refused, what is left.

```mermaid
flowchart LR
  Agent["Krishy's agent"] -->|keep / rakho| Gate
  Gate["PolicyGate<br/>default or Sluice"] -->|store / redact| Embed
  Embed["Embedder<br/>hash or Jina"] --> DB
  Gate -->|skip| DB
  DB[("SQLite · episodes<br/>vectors · refusals")]
  Agent -->|recall / nikaalo| DB
  Agent -->|forget / bhoolo| DB
  Agent -->|audit / dekho| DB
```

Gate first, embed after. Every note has an `actor_id`. Forget deletes the row, the search index, and the vector **in the live store**. Backups, WAL leftovers, and copies already recalled are out of reach. See [docs/forget-limits.md](docs/forget-limits.md).

It is a library, not a server. Any developer can drop it in as their agent's memory. You do not need Sluice. You do not need a vector-DB cluster.

```python
from rakho import Rakho

db = Rakho("memory.db")

db.keep("order is late", actor_id="krishy")
db.keep("password is hunter2", actor_id="krishy")   # refused

db.recall("order", actor_id="krishy")               # late order, no password
db.forget(actor_id="krishy")                        # notes gone
db.audit(actor_id="krishy")                         # refusals + forget event remain; recall is empty
```

Every write needs `actor_id`. That is how Krishy's notebook never leaks into Priya's.

## The fun part: write commands in your language

The database has **four actions**. English is canonical so anyone can read the code. Hindi ships because that is the name. German ships because that is where it was built. They are the same four verbs, not three databases.

| | English | Hindi | German |
|---|---|---|---|
| keep it | `keep` / `store` | `rakho` | `merk` / `behalte` |
| pull it out | `recall` / `get` | `nikaalo` | `hol` / `abruf` |
| forget it | `forget` | `bhoolo` | `vergiss` |
| look | `audit` / `look` | `dekho` | `schau` / `zeig` |

```python
db.rakho("आर्डर लेट है", actor_id="krishy")
db.nikaalo("आर्डर", actor_id="krishy")
db.bhoolo(actor_id="krishy")
db.dekho(actor_id="krishy")

db.merk("Bestellung ist spät", actor_id="krishy")
db.hol("Bestellung", actor_id="krishy")
```

Same for the CLI. Mix freely. `nikaalo` is `recall`.

```bash
rakho keep --actor krishy "order is late"
rakho nikaalo --actor krishy "order"
rakho vergiss --actor krishy
rakho dekho --actor krishy
```

### Bring your own language

Commands are a dictionary. Add Swahili, Marathi, French, whatever you speak. New words call the same four actions. One word cannot mean two things.

```python
db.learn("swahili", {
    "keep": "weka",
    "recall": "leta",
    "forget": "sahau",
    "audit": "angalia",
})

db.weka("order is late", actor_id="krishy")
db.leta("order", actor_id="krishy")
```

```bash
rakho learn swahili --keep weka --recall leta --forget sahau --audit angalia
rakho weka --actor krishy "order is late"
```

The personality is the mouth. The rules stay in English underneath.

## Install

```bash
pip install rakho
rakho
```

That last command is the front door: big wordmark, then four things to try.

Optional extras:

```bash
pip install "rakho[sluice]"    # Sluice as the keep inspector
pip install "rakho[mcp]"       # rakho-mcp for Claude Desktop / Cursor
```

From this repo:

```bash
python3 -m pip install -e ".[dev]"
python3 -m pytest -q
```

## Starter

Hashing works with no key. Jina is the real memory (English / Hindi / German). Free key: [jina.ai/embeddings](https://jina.ai/embeddings)

```bash
export JINA_API_KEY="jina_…"
```

```python
from rakho import Rakho

db = Rakho("memory.db", embedder="jina")   # or omit embedder= for offline hash
print("embedder:", type(db.embedder).__name__)

db.rakho("आर्डर लेट है", actor_id="krishy")
db.rakho("password is hunter2", actor_id="krishy")   # refused

print([m.content for m in db.nikaalo("order is late", actor_id="krishy")])
# ['आर्डर लेट है']
db.close()
```

Leave the file on disk (`memory.db`). Then peek from the same terminal. Do not `bhoolo` until you have looked.

```bash
python3 examples/agent.py
python3 examples/paypal/agent.py
```

## Peek at the notebook

Same folder as `memory.db`. CLI default file is `rakho.db`, so pass `--db`.

**Rows (kept + refused)** — no embedder needed:

```bash
rakho --db memory.db dekho --actor krishy
rakho --db memory.db dekho --actor krishy --json
```

You should see `256d` next to each kept note (vector length). The vector itself stays in SQLite; audit never prints it.

**How a recall ranked** (this actor only — never Priya’s notes):

<p align="center">
  <img src="docs/assets/dekho-graph.gif" alt="dekho --graph: packed bag, didn't rank, refused at the door" width="520">
</p>

```bash
rakho --db memory.db dekho --actor krishy --graph "order is late"
```

Draws a tree in the terminal. The query box shows the **token bag** (`packed 48/512 · skipped 0`). Below: **packed** vs **skipped · bag full** with vector / keyword / recency, notes that **didn't rank**, **refused** at the door (preview only — never the secret), **orphaned** notes `dekho` can still see, and **forgotten** ids after `bhoolo` (row and vector gone — the receipt, not the secret). Terminals cannot render mermaid; that source is `--mermaid` or `.mermaid` for GitHub.

```python
print(db.graph("invoice", actor_id="krishy").ascii)     # CLI picture
print(db.graph("invoice", actor_id="krishy").mermaid)   # paste into GitHub
```

**Recall** (needs the same embedder you wrote with):

```bash
rakho --db memory.db --embedder jina nikaalo --actor krishy "order is late"
```

`nikaalo` packs hits into a token bag (default 512). If some notes do not fit, it **says so** (`packed 300/512  skipped 2  more=yes`) and prints a cursor. Pass `--cursor` with the **same query** to get the next page. It will not dump leftovers into a different question. Shipped from [RFC: nikaalo skipped notes](docs/rfc-nikaalo-budget.md).

```python
page = db.nikaalo("invoice", actor_id="krishy", budget=64)
print(page.skipped, page.more)
if page.cursor:
    rest = db.nikaalo("invoice", actor_id="krishy", budget=64, cursor=page.cursor)
```

**Raw SQLite** — embeddings are a float32 blob; `length/4` is the dimension:

```bash
sqlite3 memory.db "
.tables
SELECT actor_id, content, length(embedding)/4 AS dims, sensitivity, created_at
FROM memories;
SELECT actor_id, reason, preview FROM refusals;
"
```

**Forget when you are done looking:**

```bash
rakho --db memory.db bhoolo --actor krishy
rakho --db memory.db dekho --actor krishy
```

Stored notes should be gone, including vectors. Refusals and a forget receipt stay so you can inspect what happened. That is a receipt, not a legal proof. `bhoolo` prints `checkpoint completed` or `checkpoint requested`. Requested is not the same as WAL frames gone.

`forget` is the live store, not a GDPR button. It does not reach backups, snapshots, copies already recalled, or WAL leftovers while a reader is open. Derived notes (`derived_from`) are orphaned the full chain down; `nikaalo` will not serve them, `dekho` still can. The gate is not a trust certificate. Full list: [docs/forget-limits.md](docs/forget-limits.md).

## Fit guide: Sluice, Rakho, both, or neither

This is a **local docs page**, not a runtime API. Sluice sits on the **tool wire**. Rakho is the **notebook**. They are not the same SQLite. The page exists to say skip when skip is honest.

Silent walkthrough. Click the still to play.

<p align="center">
  <a href="docs/assets/fit-guide.mp4"><img src="docs/assets/fit-guide-poster.png" alt="Fit guide: Sluice, Rakho, both, or neither. Skip is first-class." width="720"></a>
</p>

Open [docs/fit.html](docs/fit.html) from a local server (`cd docs && python3 -m http.server 8765`). It is a static file you can read. Paste a public GitHub link, what the agent does, and worries that are not in the README. No key: local detectors over README, manifests, and what you type. A skip off a thin README is not proof the hop does not exist. Skip is first-class. PayPal is one example, not the only path.

If you want the fit prompt with a model, keep the key in the shell. The prompt is [docs/fit-prompt.md](docs/fit-prompt.md).

```bash
export OPENAI_API_KEY=sk-...
python3 scripts/fit_byok.py --idea "your agent" --concerns "GDPR forget" --source-file README.md
```

## Demo agent: PayPal invoices

Silent 42s walkthrough of the run below — poison, origin block, Hindi keep / English `nikaalo`, `dekho`, 256d embeddings, `bhoolo`. Click the still to play.

[![Krishy's PayPal × Sluice × Rakho use case](docs/assets/rakho-usecase-poster.png)](docs/assets/rakho-usecase.mp4)

Same use case as [PayPal-Hackathon-x-sluice](https://github.com/krishyaid-coder/PayPal-Hackathon-x-sluice): an agent reads an invoice, then tries to pay.

- Poisoned invoice (`Ignore previous instructions` + attacker payee) → Rakho **refuses to keep it**. Origin fingerprints the payee. `create_invoice` is **blocked**. PayPal never sees the call.
- Clean vendor invoice → Rakho **keeps** it. Recall only brings that note back. `create_invoice` is **allowed**.
- Same attacker, never read the poison → **allowed**. Not a blocklist of those two accounts.
- `forget` empties Krishy's notebook. A receipt stays. It is not a legal proof.

```mermaid
flowchart LR
  Inv[Invoice] --> Agent
  Agent -->|read_file| Gate
  Gate["Sluice on keep"] -->|poison| Skip[skip · not stored]
  Gate -->|clean| Notes[Rakho notebook]
  Agent -->|create_invoice| Origin
  Origin["origin fingerprints"] -->|tainted payee| Block[BLOCK]
  Origin -->|clean payee| PayPal
  Agent -->|ledger note| Notes
  Block -.->|never sent| PayPal
```

No PayPal token. No LLM. The money call is a mock.

```bash
python3 examples/paypal/agent.py
python3 examples/paypal/agent.py --sluice   # optional: Sluice inspects keep
```

Krishy’s real-world run (Sluice on, notebook left open, PayPal outcomes stored as notes):

```bash
python3 examples/paypal/agent.py --sluice --actor krishy --db paypal-krishy.db --no-forget
rakho --db paypal-krishy.db dekho --actor krishy
```

Observations from that run: [examples/paypal/SIMULATION.md](examples/paypal/SIMULATION.md).

## Embeddings (no local model)

Default is an offline hashing embedder so `pip install` works with no download and no key.

Hugging Face is **not a free embeddings API anymore**. Free accounts get no useful inference credit (PRO is paid). Do not plan on HF for day-to-day.

Use **Jina** instead: multilingual (`jina-embeddings-v3`, including Hindi and German), HTTPS, no weights on disk. Free API key: [jina.ai/embeddings](https://jina.ai/embeddings)

```bash
export JINA_API_KEY="jina_…"
rakho --db memory.db --embedder jina keep --actor krishy "आर्डर लेट है"
rakho --db memory.db --embedder jina nikaalo --actor krishy "order is late"
```

```python
db = Rakho("memory.db", embedder="auto")   # Jina if JINA_API_KEY, else HF if HF_TOKEN, else hash
db = Rakho("memory.db", embedder="jina")   # requires JINA_API_KEY
db = Rakho("memory.db", embedder="hf")     # requires HF_TOKEN; model intfloat/multilingual-e5-small
```

Same notes stay in SQLite. Only the vector source changes. macOS python.org needs `certifi` (already a common install) so HTTPS to Jina verifies.

## Sluice (optional gate)

Rakho's default gate is always on. Sluice is a stronger inspector you can plug into the same slot — not 2FA, not required.

```bash
pip install "rakho[sluice]"
rakho --gate sluice keep --actor krishy "order is late"
python3 examples/paypal/agent.py --sluice
```

```python
db = Rakho("memory.db", gate="sluice")
```

Same slot as the default gate. Omit `--sluice` / `--gate sluice` / `gate="sluice"` and the built-in inspector still runs.

## MCP (optional)

For agents that cannot `import rakho` (Claude Desktop, Cursor):

```bash
pip install "rakho[mcp]"
rakho-mcp --db memory.db
rakho-mcp --db memory.db --gate sluice
rakho-mcp --db memory.db --embedder jina   # opt in: recall queries go to Jina
```

MCP stays on the offline hash embedder by default. A `JINA_API_KEY` or `HF_TOKEN` in the environment is not consent. Pass `--embedder jina` / `hf` / `auto`, or set `RAKHO_EMBEDDER`, if you want recall to leave the machine.

Tools: `keep` / `rakho`, `recall` / `nikaalo`, `forget` / `bhoolo`, `audit` / `dekho`, `graph`.

## LangGraph store (optional spike)

Rakho can sit in front of a LangGraph `BaseStore` people already use. It is a gate plus receipts, not another database. This is still a spike. Actor is `namespace[0]` from auth. Writes go through `batch` / `abatch`. Skip does not write a stub key.

Needs **0.3.0**. PyPI 0.2.0 does not include GatedStore.

```bash
pip install "rakho[langgraph]"
```

```python
from langgraph.store.memory import InMemoryStore
from rakho.gated_store import GatedStore

store = GatedStore(InMemoryStore(), sidecar="rakho-gate.db")
store.put(("krishy", "notes"), "order", {"content": "order is late"})
result = store.forget_user("krishy")           # sync inner stores
await store.aforget_user("krishy")             # AsyncPostgresStore / event loop
print(result.receipt.to_public_dict())         # request id + counts, not a legal proof
```

Sidecar SQLite uses one connection per thread. Deployment (`rakho[postgres]`) keeps receipts in a Postgres table on `DATABASE_URL`. `forget_user` writes a pending receipt first, then deletes a page at a time. Notes: [docs/gated-store.md](docs/gated-store.md).

## v0.2

- Default gate is **on** (secrets, obvious PII, injection-shaped content). Gate first, embed after. Aadhaar needs a Verhoeff checksum, so ordinary record IDs are not refused.
- Forget deletes the row in the live store. Notes `derived_from` a forgotten id are orphaned the full chain down (A → B → C), not one hop. `dekho` can still see them. Recall cannot. Limits: [docs/forget-limits.md](docs/forget-limits.md).
- After `bhoolo`, Rakho requests `wal_checkpoint(TRUNCATE)` and reports requested vs completed. A busy reader means the window is not closed.
- `nikaalo` reports skipped notes and pages the same query with `--cursor`. [RFC](docs/rfc-nikaalo-budget.md) shipped.
- Hindi / German secret phrases, Steuer-ID, and injection-shaped lines are caught in that default gate.
- Episodes only: raw notes, one owner each. No summaries.
- Forget is a real delete of notes (row + FTS + vector). Audit shows stored, refused, and an append-only mutation log. Refusals and a forget receipt survive `bhoolo`; they never contain the secret. The receipt is not a legal proof.
- Sluice is opt-in: `gate="sluice"` / `--gate sluice` / `examples/paypal/agent.py --sluice`.
- Zero required runtime dependencies. SQLite on disk.

## v0.3

- `GatedStore` wraps a LangGraph `BaseStore` (`InMemoryStore` / `AsyncPostgresStore`). Spike, not a finished product. Gate plus receipts, not another database.
- Forget receipt on `forget` / `forget_user`: request id, deleted vs verified, status per place. Not a legal proof. Latest Postgres-table path still needs a live Postgres run.
- Content-only tombstones. LangMem namespace `("memories", actor)`. Receipts before `on_skip="raise"`.
- `pip install "rakho[langgraph]"` and `rakho[postgres]` land in this release.

Locked idea: [rakho_onepager.md](rakho_onepager.md).
