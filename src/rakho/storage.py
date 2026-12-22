from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import struct
import threading
from abc import ABC, abstractmethod
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from rakho.embeddings import cosine
from rakho.models import ForgetReceipt, Memory, Mutation, Refusal, utcnow

SCORE_FLOOR = 0.05


SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    id TEXT PRIMARY KEY,
    content TEXT NOT NULL,
    embedding BLOB,
    kind TEXT NOT NULL DEFAULT 'episode',
    source TEXT,
    session_id TEXT,
    actor_id TEXT NOT NULL,
    origin_tool TEXT,
    created_at TEXT NOT NULL,
    last_used_at TEXT NOT NULL,
    sensitivity TEXT NOT NULL,
    scope TEXT NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}',
    embedder TEXT,
    embedding_dim INTEGER,
    trust TEXT NOT NULL DEFAULT 'trusted'
);

CREATE INDEX IF NOT EXISTS idx_memories_actor_scope ON memories(actor_id, scope);
CREATE INDEX IF NOT EXISTS idx_memories_session ON memories(session_id);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    content,
    memory_id UNINDEXED,
    tokenize = 'unicode61'
);

CREATE TABLE IF NOT EXISTS refusals (
    id TEXT PRIMARY KEY,
    actor_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    reason TEXT NOT NULL,
    labels TEXT NOT NULL DEFAULT '[]',
    preview TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_refusals_actor_scope ON refusals(actor_id, scope);

CREATE TABLE IF NOT EXISTS verb_packs (
    language TEXT NOT NULL,
    action TEXT NOT NULL,
    verb TEXT NOT NULL,
    PRIMARY KEY (language, action, verb)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_verb_unique ON verb_packs(verb);

CREATE TABLE IF NOT EXISTS mutations (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    op TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    scope TEXT,
    target_id TEXT,
    detail TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_mutations_actor ON mutations(actor_id, created_at);

CREATE TABLE IF NOT EXISTS tombstones (
    actor_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    reason TEXT NOT NULL,
    labels TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    PRIMARY KEY (actor_id, fingerprint)
);

CREATE TABLE IF NOT EXISTS forget_receipts (
    request_id TEXT PRIMARY KEY,
    actor_id TEXT NOT NULL,
    status TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_forget_receipts_actor ON forget_receipts(actor_id, created_at);
"""


def value_fingerprint(text: str) -> str:
    norm = " ".join(text.split()).casefold().encode("utf-8")
    return hashlib.blake2b(norm, digest_size=16).hexdigest()


def _parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _receipt_from_payload(payload: str) -> ForgetReceipt:
    data = json.loads(payload or "{}")
    created = data.get("created_at")
    return ForgetReceipt(
        request_id=data.get("request_id") or "",
        actor_id=data.get("actor_id") or "",
        status=data.get("status") or "pending",
        deleted=int(data.get("deleted") or 0),
        verified=int(data.get("verified") or 0),
        matched=bool(data.get("matched")),
        places=dict(data.get("places") or {}),
        namespaces=list(data.get("namespaces") or []),
        note=data.get("note") or "",
        created_at=_parse_ts(created) if created else utcnow(),
    )


class StorageEngine(ABC):
    @abstractmethod
    def put(self, memory: Memory) -> None:
        raise NotImplementedError

    @abstractmethod
    def put_refusal(self, refusal: Refusal) -> None:
        raise NotImplementedError

    @abstractmethod
    def search(
        self,
        query: str,
        query_vec: list[float] | None,
        *,
        actor_id: str,
        scope: str,
        k: int,
        query_embedder: str | None = None,
        query_dim: int | None = None,
    ) -> list[Memory]:
        raise NotImplementedError

    @abstractmethod
    def list_memories(self, *, actor_id: str, scope: str | None = None) -> list[Memory]:
        raise NotImplementedError

    @abstractmethod
    def list_refusals(self, *, actor_id: str, scope: str | None = None) -> list[Refusal]:
        raise NotImplementedError

    @abstractmethod
    def delete(
        self,
        *,
        actor_id: str | None = None,
        scope: str | None = None,
        session_id: str | None = None,
        id: str | None = None,
    ) -> tuple[int, int, list[str], list[str]]:
        raise NotImplementedError

    def put_mutation(self, mutation: Mutation) -> None:
        raise NotImplementedError

    def list_mutations(self, *, actor_id: str, scope: str | None = None) -> list[Mutation]:
        raise NotImplementedError

    def put_tombstone(
        self, *, actor_id: str, fingerprint: str, reason: str, labels: list[str]
    ) -> None:
        raise NotImplementedError

    def has_tombstone(self, *, actor_id: str, fingerprint: str) -> bool:
        raise NotImplementedError

    def clear_tombstones(self, *, actor_id: str) -> int:
        """Drop tombstone hashes for an actor. Needed for GDPR forget-user."""
        return 0

    def put_forget_receipt(self, receipt: ForgetReceipt) -> None:
        return None

    def get_forget_receipt(self, request_id: str) -> ForgetReceipt | None:
        return None

    @abstractmethod
    def touch(self, ids: Iterable[str]) -> None:
        raise NotImplementedError

    @abstractmethod
    def add_verbs(self, language: str, verbs: dict[str, list[str]]) -> None:
        raise NotImplementedError

    @abstractmethod
    def all_verbs(self) -> dict[str, str]:
        """verb -> action"""
        raise NotImplementedError

    def wal_checkpoint(self) -> tuple[int, int, int]:
        """Ask the engine to fold the WAL. Returns (busy, log_frames, checkpointed).

        busy=1 means a reader still holds old frames (requested, not completed).
        Engines without a WAL return (0, 0, 0).
        """
        return (0, 0, 0)


class SQLiteEngine(StorageEngine):
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        self._local = threading.local()
        self._all_conns: list[sqlite3.Connection] = []
        self._all_lock = threading.Lock()
        # Open the first connection so schema exists before other threads arrive.
        _ = self._conn

    @property
    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            return conn
        conn = sqlite3.connect(self.path, check_same_thread=True)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        self._local.conn = conn
        self._migrate()
        conn.commit()
        with self._all_lock:
            self._all_conns.append(conn)
        return conn

    def _migrate(self) -> None:
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(memories)")}
        if "embedder" not in cols:
            self._conn.execute("ALTER TABLE memories ADD COLUMN embedder TEXT")
        if "embedding_dim" not in cols:
            self._conn.execute("ALTER TABLE memories ADD COLUMN embedding_dim INTEGER")
        if "trust" not in cols:
            self._conn.execute(
                "ALTER TABLE memories ADD COLUMN trust TEXT NOT NULL DEFAULT 'trusted'"
            )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS forget_receipts (
                request_id TEXT PRIMARY KEY,
                actor_id TEXT NOT NULL,
                status TEXT NOT NULL,
                payload TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            )
            """
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_forget_receipts_actor ON forget_receipts(actor_id, created_at)"
        )

    def close(self) -> None:
        with self._all_lock:
            conns = list(self._all_conns)
            self._all_conns.clear()
        for conn in conns:
            try:
                conn.close()
            except sqlite3.Error:
                pass
        self._local.conn = None

    def put(self, memory: Memory) -> None:
        blob = None
        if memory.embedding is not None:
            blob = struct.pack(f"<{len(memory.embedding)}f", *memory.embedding)
        self._conn.execute(
            """
            INSERT INTO memories (
                id, content, embedding, kind, source, session_id, actor_id,
                origin_tool, created_at, last_used_at, sensitivity, scope, metadata,
                embedder, embedding_dim, trust
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                memory.id,
                memory.content,
                blob,
                memory.kind,
                memory.source,
                memory.session_id,
                memory.actor_id,
                memory.origin_tool,
                memory.created_at.isoformat(),
                memory.last_used_at.isoformat(),
                memory.sensitivity,
                memory.scope,
                json.dumps(memory.metadata),
                memory.embedder,
                len(memory.embedding) if memory.embedding is not None else None,
                memory.trust,
            ),
        )
        self._conn.execute(
            "INSERT INTO memories_fts (content, memory_id) VALUES (?, ?)",
            (memory.content, memory.id),
        )
        self._conn.commit()

    def put_refusal(self, refusal: Refusal) -> None:
        self._conn.execute(
            """
            INSERT INTO refusals (id, actor_id, scope, reason, labels, preview, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                refusal.id,
                refusal.actor_id,
                refusal.scope,
                refusal.reason,
                json.dumps(refusal.labels),
                refusal.preview,
                refusal.created_at.isoformat(),
            ),
        )
        self._conn.commit()

    def _row_to_memory(self, row: sqlite3.Row, embedding: list[float] | None = None) -> Memory:
        blob = row["embedding"]
        vec = embedding
        if vec is None and blob is not None:
            n = len(blob) // 4
            vec = list(struct.unpack(f"<{n}f", blob))
        return Memory(
            id=row["id"],
            content=row["content"],
            embedding=vec,
            kind=row["kind"],
            source=row["source"],
            session_id=row["session_id"],
            actor_id=row["actor_id"],
            origin_tool=row["origin_tool"],
            created_at=_parse_ts(row["created_at"]),
            last_used_at=_parse_ts(row["last_used_at"]),
            sensitivity=row["sensitivity"],
            scope=row["scope"],
            metadata=json.loads(row["metadata"] or "{}"),
            embedder=row["embedder"] if "embedder" in row.keys() else None,
            trust=row["trust"] if "trust" in row.keys() and row["trust"] else "trusted",
        )

    def search(
        self,
        query: str,
        query_vec: list[float] | None,
        *,
        actor_id: str,
        scope: str,
        k: int,
        query_embedder: str | None = None,
        query_dim: int | None = None,
    ) -> list[Memory]:
        rows = self._conn.execute(
            """
            SELECT * FROM memories
            WHERE actor_id = ? AND scope = ?
              AND IFNULL(trust, 'trusted') != 'orphaned'
            """,
            (actor_id, scope),
        ).fetchall()
        if not rows:
            return []

        fts_scores: dict[str, float] = {}
        match_query = _fts_match_query(query)
        if match_query:
            try:
                fts_rows = self._conn.execute(
                    """
                    SELECT memories_fts.memory_id AS id,
                           bm25(memories_fts) AS rank
                    FROM memories_fts
                    JOIN memories ON memories.id = memories_fts.memory_id
                    WHERE memories_fts MATCH ?
                      AND memories.actor_id = ?
                      AND memories.scope = ?
                    """,
                    (match_query, actor_id, scope),
                ).fetchall()
                if fts_rows:
                    best = max(abs(r["rank"]) for r in fts_rows) or 1.0
                    for r in fts_rows:
                        # bm25: more negative is better in sqlite fts5
                        fts_scores[r["id"]] = abs(r["rank"]) / (best + 1e-9)
            except sqlite3.OperationalError:
                like = f"%{query}%"
                for r in self._conn.execute(
                    """
                    SELECT id FROM memories
                    WHERE actor_id = ? AND scope = ? AND content LIKE ?
                    """,
                    (actor_id, scope, like),
                ):
                    fts_scores[r["id"]] = 1.0

        now = utcnow()
        scored: list[Memory] = []
        for row in rows:
            mem = self._row_to_memory(row)
            vec_score = 0.0
            if query_vec is not None and mem.embedding is not None:
                dim_ok = query_dim is None or len(mem.embedding) == query_dim
                embedder_ok = (
                    not query_embedder
                    or not mem.embedder
                    or mem.embedder == query_embedder
                )
                if dim_ok and embedder_ok:
                    vec_score = max(0.0, cosine(query_vec, mem.embedding))
            fts_score = fts_scores.get(mem.id, 0.0)
            if vec_score < SCORE_FLOOR and fts_score < SCORE_FLOOR:
                continue
            age_hours = max(0.0, (now - mem.created_at).total_seconds() / 3600.0)
            recency = 1.0 / (1.0 + age_hours / 24.0)
            mem.vec_score = vec_score
            mem.fts_score = fts_score
            mem.recency_score = recency
            mem.score = 0.5 * vec_score + 0.3 * fts_score + 0.2 * recency
            scored.append(mem)

        scored.sort(key=lambda m: m.score, reverse=True)
        return scored[:k]

    def list_memories(self, *, actor_id: str, scope: str | None = None) -> list[Memory]:
        if scope is None:
            rows = self._conn.execute(
                "SELECT * FROM memories WHERE actor_id = ? ORDER BY created_at DESC",
                (actor_id,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM memories WHERE actor_id = ? AND scope = ? ORDER BY created_at DESC",
                (actor_id, scope),
            ).fetchall()
        return [self._row_to_memory(r) for r in rows]

    def list_refusals(self, *, actor_id: str, scope: str | None = None) -> list[Refusal]:
        if scope is None:
            rows = self._conn.execute(
                "SELECT * FROM refusals WHERE actor_id = ? ORDER BY created_at DESC",
                (actor_id,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM refusals WHERE actor_id = ? AND scope = ? ORDER BY created_at DESC",
                (actor_id, scope),
            ).fetchall()
        return [
            Refusal(
                id=r["id"],
                actor_id=r["actor_id"],
                scope=r["scope"],
                reason=r["reason"],
                labels=json.loads(r["labels"] or "[]"),
                preview=r["preview"],
                created_at=_parse_ts(r["created_at"]),
            )
            for r in rows
        ]

    def delete(
        self,
        *,
        actor_id: str | None = None,
        scope: str | None = None,
        session_id: str | None = None,
        id: str | None = None,
    ) -> tuple[int, int, list[str], list[str]]:
        where: list[str] = []
        params: list[Any] = []
        if id:
            where.append("id = ?")
            params.append(id)
        if actor_id:
            where.append("actor_id = ?")
            params.append(actor_id)
        if scope:
            where.append("scope = ?")
            params.append(scope)
        if session_id:
            where.append("session_id = ?")
            params.append(session_id)
        if not where:
            raise ValueError("delete refused: no filter")

        clause = " AND ".join(where)
        ids = [
            r["id"]
            for r in self._conn.execute(
                f"SELECT id FROM memories WHERE {clause}", params
            ).fetchall()
        ]
        for memory_id in ids:
            self._conn.execute(
                "DELETE FROM memories_fts WHERE rowid IN "
                "(SELECT rowid FROM memories_fts WHERE memory_id = ?)",
                (memory_id,),
            )
        cur = self._conn.execute(f"DELETE FROM memories WHERE {clause}", params)
        memories_deleted = cur.rowcount if cur.rowcount != -1 else len(ids)

        # Refusals stay: they are the proof that something was skipped, never the secret.
        refusals_deleted = 0
        orphaned = self._orphan_derived(ids)
        self._conn.commit()
        return memories_deleted, refusals_deleted, orphaned, ids

    def wal_checkpoint(self) -> tuple[int, int, int]:
        """Ask SQLite to fold the WAL. Returns (busy, log_frames, checkpointed).

        busy=1 means a reader still holds the old frames (requested, not completed).
        """
        row = self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if row is None:
            return (1, 0, 0)
        return (int(row[0]), int(row[1]), int(row[2]))

    def _orphan_derived(self, deleted_ids: list[str]) -> list[str]:
        """Mark every note that depends on a forgotten id, however many hops down."""
        if not deleted_ids:
            return []
        rows = self._conn.execute("SELECT id, metadata FROM memories").fetchall()
        sources: dict[str, list[str]] = {}
        for row in rows:
            meta = json.loads(row["metadata"] or "{}")
            derived = meta.get("derived_from") or meta.get("source_ids") or []
            if isinstance(derived, str):
                derived = [derived]
            if not isinstance(derived, list):
                derived = []
            sources[row["id"]] = derived
        tainted = set(deleted_ids)
        orphaned: list[str] = []
        changed = True
        while changed:
            changed = False
            for memory_id, derived in sources.items():
                if memory_id in tainted:
                    continue
                if any(item in tainted for item in derived):
                    tainted.add(memory_id)
                    orphaned.append(memory_id)
                    changed = True
        for memory_id in orphaned:
            self._conn.execute(
                "UPDATE memories SET trust = 'orphaned' WHERE id = ?",
                (memory_id,),
            )
        return orphaned

    def put_mutation(self, mutation: Mutation) -> None:
        self._conn.execute(
            """
            INSERT INTO mutations (id, created_at, op, actor_id, scope, target_id, detail)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                mutation.id,
                mutation.created_at.isoformat(),
                mutation.op,
                mutation.actor_id,
                mutation.scope,
                mutation.target_id,
                json.dumps(mutation.detail),
            ),
        )
        self._conn.commit()

    def list_mutations(self, *, actor_id: str, scope: str | None = None) -> list[Mutation]:
        if scope is None:
            rows = self._conn.execute(
                "SELECT * FROM mutations WHERE actor_id = ? ORDER BY created_at DESC",
                (actor_id,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM mutations WHERE actor_id = ? AND IFNULL(scope, ?) = ? "
                "ORDER BY created_at DESC",
                (actor_id, scope, scope),
            ).fetchall()
        return [
            Mutation(
                id=r["id"],
                op=r["op"],
                actor_id=r["actor_id"],
                scope=r["scope"],
                target_id=r["target_id"],
                detail=json.loads(r["detail"] or "{}"),
                created_at=_parse_ts(r["created_at"]),
            )
            for r in rows
        ]

    def put_tombstone(
        self, *, actor_id: str, fingerprint: str, reason: str, labels: list[str]
    ) -> None:
        self._conn.execute(
            """
            INSERT OR IGNORE INTO tombstones (actor_id, fingerprint, reason, labels, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (actor_id, fingerprint, reason, json.dumps(labels), utcnow().isoformat()),
        )
        self._conn.commit()

    def has_tombstone(self, *, actor_id: str, fingerprint: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM tombstones WHERE actor_id = ? AND fingerprint = ?",
            (actor_id, fingerprint),
        ).fetchone()
        return row is not None

    def clear_tombstones(self, *, actor_id: str) -> int:
        cur = self._conn.execute(
            "DELETE FROM tombstones WHERE actor_id = ?",
            (actor_id,),
        )
        self._conn.commit()
        return cur.rowcount if cur.rowcount != -1 else 0

    def put_forget_receipt(self, receipt: ForgetReceipt) -> None:
        payload = json.dumps(receipt.to_operator_dict(), ensure_ascii=False)
        self._conn.execute(
            """
            INSERT INTO forget_receipts (request_id, actor_id, status, payload, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(request_id) DO UPDATE SET
                status = excluded.status,
                payload = excluded.payload
            """,
            (
                receipt.request_id,
                receipt.actor_id,
                receipt.status,
                payload,
                receipt.created_at.isoformat(),
            ),
        )
        self._conn.commit()

    def get_forget_receipt(self, request_id: str) -> ForgetReceipt | None:
        row = self._conn.execute(
            "SELECT payload FROM forget_receipts WHERE request_id = ?",
            (request_id,),
        ).fetchone()
        if row is None:
            return None
        return _receipt_from_payload(row["payload"])

    def touch(self, ids: Iterable[str]) -> None:
        now = utcnow().isoformat()
        for memory_id in ids:
            self._conn.execute(
                "UPDATE memories SET last_used_at = ? WHERE id = ?",
                (now, memory_id),
            )
        self._conn.commit()

    def add_verbs(self, language: str, verbs: dict[str, list[str]]) -> None:
        for action, words in verbs.items():
            for word in words:
                verb = word.strip().casefold()
                if not verb:
                    continue
                existing = self._conn.execute(
                    "SELECT action, language FROM verb_packs WHERE verb = ?",
                    (verb,),
                ).fetchone()
                if existing and existing["action"] != action:
                    raise ValueError(
                        f"verb '{word}' already means '{existing['action']}' "
                        f"(language={existing['language']})"
                    )
                if existing:
                    continue
                self._conn.execute(
                    "INSERT INTO verb_packs (language, action, verb) VALUES (?, ?, ?)",
                    (language, action, verb),
                )
        self._conn.commit()

    def all_verbs(self) -> dict[str, str]:
        rows = self._conn.execute("SELECT verb, action FROM verb_packs").fetchall()
        return {r["verb"]: r["action"] for r in rows}


def _fts_match_query(query: str) -> str | None:
    tokens = re.findall(r"\w+", query, flags=re.UNICODE)
    if not tokens:
        return None
    return " OR ".join(tokens)
