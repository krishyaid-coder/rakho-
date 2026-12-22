"""Postgres table for GatedStore receipts. Same DATABASE_URL as AsyncPostgresStore.

Replicas share one table. A container restart does not drop the file.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime

from rakho.models import AuditReport, ForgetReceipt, ForgetResult, Mutation, Refusal, utcnow
from rakho.storage import _receipt_from_payload

SCHEMA = """
CREATE TABLE IF NOT EXISTS rakho_refusals (
    id TEXT PRIMARY KEY,
    actor_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    reason TEXT NOT NULL,
    labels TEXT NOT NULL DEFAULT '[]',
    preview TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS rakho_refusals_actor ON rakho_refusals(actor_id);

CREATE TABLE IF NOT EXISTS rakho_tombstones (
    actor_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    reason TEXT NOT NULL,
    labels TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    PRIMARY KEY (actor_id, fingerprint)
);

CREATE TABLE IF NOT EXISTS rakho_mutations (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    op TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    scope TEXT,
    target_id TEXT,
    detail TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS rakho_mutations_actor ON rakho_mutations(actor_id, created_at);

CREATE TABLE IF NOT EXISTS rakho_forget_receipts (
    request_id TEXT PRIMARY KEY,
    actor_id TEXT NOT NULL,
    status TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS rakho_forget_receipts_actor ON rakho_forget_receipts(actor_id, created_at);
"""


class PostgresReceiptStore:
    """Duck-types the Rakho sidecar surface GatedStore needs."""

    def __init__(self, dsn: str) -> None:
        try:
            import psycopg
        except ImportError as exc:
            raise RuntimeError(
                "generate_postgres_store needs psycopg. pip install 'psycopg[binary]'"
            ) from exc
        self._psycopg = psycopg
        self.dsn = dsn
        self._local = threading.local()
        self._all: list = []
        self._lock = threading.Lock()
        self.storage = self
        _ = self._conn

    @property
    def _conn(self):
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            return conn
        conn = self._psycopg.connect(self.dsn, autocommit=True)
        for stmt in SCHEMA.split(";"):
            stmt = stmt.strip()
            if stmt:
                conn.execute(stmt)
        self._local.conn = conn
        with self._lock:
            self._all.append(conn)
        return conn

    def close(self) -> None:
        with self._lock:
            conns = list(self._all)
            self._all.clear()
        for conn in conns:
            try:
                conn.close()
            except Exception:
                pass
        self._local.conn = None

    def has_tombstone(self, *, actor_id: str, fingerprint: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM rakho_tombstones WHERE actor_id = %s AND fingerprint = %s",
            (actor_id, fingerprint),
        ).fetchone()
        return row is not None

    def put_tombstone(self, *, actor_id: str, fingerprint: str, reason: str, labels: list[str]) -> None:
        self._conn.execute(
            """
            INSERT INTO rakho_tombstones (actor_id, fingerprint, reason, labels, created_at)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (actor_id, fingerprint) DO NOTHING
            """,
            (actor_id, fingerprint, reason, json.dumps(labels), utcnow().isoformat()),
        )

    def clear_tombstones(self, *, actor_id: str) -> int:
        cur = self._conn.execute(
            "DELETE FROM rakho_tombstones WHERE actor_id = %s",
            (actor_id,),
        )
        return cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0

    def put_refusal(self, refusal: Refusal) -> None:
        self._conn.execute(
            """
            INSERT INTO rakho_refusals (id, actor_id, scope, reason, labels, preview, created_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (id) DO NOTHING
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

    def put_mutation(self, mutation: Mutation) -> None:
        self._conn.execute(
            """
            INSERT INTO rakho_mutations (id, created_at, op, actor_id, scope, target_id, detail)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (id) DO NOTHING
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

    def list_refusals(self, *, actor_id: str, scope: str | None = None) -> list[Refusal]:
        rows = self._conn.execute(
            "SELECT * FROM rakho_refusals WHERE actor_id = %s ORDER BY created_at DESC",
            (actor_id,),
        ).fetchall()
        out = []
        for r in rows:
            out.append(
                Refusal(
                    id=r[0],
                    actor_id=r[1],
                    scope=r[2],
                    reason=r[3],
                    labels=json.loads(r[4] or "[]"),
                    preview=r[5],
                    created_at=datetime.fromisoformat(r[6]),
                )
            )
        return out

    def list_mutations(self, *, actor_id: str, scope: str | None = None) -> list[Mutation]:
        rows = self._conn.execute(
            "SELECT * FROM rakho_mutations WHERE actor_id = %s ORDER BY created_at",
            (actor_id,),
        ).fetchall()
        out = []
        for r in rows:
            out.append(
                Mutation(
                    id=r[0],
                    created_at=datetime.fromisoformat(r[1]),
                    op=r[2],
                    actor_id=r[3],
                    scope=r[4],
                    target_id=r[5],
                    detail=json.loads(r[6] or "{}"),
                )
            )
        return out

    def put_forget_receipt(self, receipt: ForgetReceipt) -> None:
        payload = json.dumps(receipt.to_operator_dict(), ensure_ascii=False)
        self._conn.execute(
            """
            INSERT INTO rakho_forget_receipts (request_id, actor_id, status, payload, created_at)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (request_id) DO UPDATE SET
                status = EXCLUDED.status,
                payload = EXCLUDED.payload
            """,
            (
                receipt.request_id,
                receipt.actor_id,
                receipt.status,
                payload,
                receipt.created_at.isoformat(),
            ),
        )

    def get_forget_receipt(self, request_id: str) -> ForgetReceipt | None:
        row = self._conn.execute(
            "SELECT payload FROM rakho_forget_receipts WHERE request_id = %s",
            (request_id,),
        ).fetchone()
        if row is None:
            return None
        return _receipt_from_payload(row[0])

    def forget(self, *, actor_id: str, scope: str | None = None, **_: object) -> ForgetResult:
        return ForgetResult(memories_deleted=0)

    def dekho(self, *, actor_id: str, scope: str | None = None) -> AuditReport:
        return self.audit(actor_id=actor_id, scope=scope)

    def audit(self, *, actor_id: str, scope: str | None = None) -> AuditReport:
        return AuditReport(
            actor_id=actor_id,
            scope=scope,
            memories=[],
            refusals=self.list_refusals(actor_id=actor_id, scope=scope),
            mutations=self.list_mutations(actor_id=actor_id, scope=scope),
        )
