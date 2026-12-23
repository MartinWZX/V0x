"""Five-table SQLite WAL ledger with BEGIN IMMEDIATE backoff and anti-poisoning test cache."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import time
from typing import Any, Iterator

from v0x.core.schemas import (
    ArtifactSubmissionResult,
    DispatchStatus,
    DualDiffReport,
    SandboxExecutionReceipt,
    SessionState,
    SubAgentDispatchPacket,
    TestTier,
    TierTestReport,
)

_LOCK_BACKOFF_SECONDS: tuple[float, ...] = (0.05, 0.15, 0.30, 0.50)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class CacheLedger:
    """Deterministic SQLite WAL persistence ledger for sessions, dispatches, receipts, rounds, and test cache."""

    def __init__(self, db_path: Path, *, read_only: bool = False) -> None:
        self.db_path = Path(db_path).resolve(strict=False)
        self.read_only = read_only
        if not self.read_only:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        if self.read_only:
            conn = sqlite3.connect(
                f"{self.db_path.as_uri()}?mode=ro",
                uri=True,
                timeout=5.0,
                isolation_level=None,
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 5000")
            return conn
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            # Switch journal_mode=WAL ONLY ONCE outside any transaction, with lock backoff
            for attempt, delay in enumerate((*_LOCK_BACKOFF_SECONDS, 0.0)):
                try:
                    conn.execute("PRAGMA journal_mode = WAL")
                    break
                except sqlite3.OperationalError:
                    if attempt >= len(_LOCK_BACKOFF_SECONDS):
                        raise
                    time.sleep(delay)

            # Execute DDL statements individually inside BEGIN IMMEDIATE (NEVER executescript!)
            self._begin_immediate(conn)
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS sessions (
                        session_id TEXT PRIMARY KEY,
                        mode TEXT NOT NULL,
                        target_branch TEXT NOT NULL,
                        base_target_sha TEXT NOT NULL,
                        current_state TEXT NOT NULL,
                        sub_phase TEXT,
                        paused_from_state TEXT,
                        paused_from_sub_phase TEXT,
                        round_num INTEGER NOT NULL DEFAULT 0,
                        state_seq INTEGER NOT NULL DEFAULT 0,
                        payload_json TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS dispatches (
                        dispatch_id TEXT PRIMARY KEY,
                        batch_id TEXT NOT NULL,
                        session_id TEXT NOT NULL,
                        round_num INTEGER NOT NULL,
                        agent_role TEXT NOT NULL,
                        status TEXT NOT NULL,
                        packet_json TEXT NOT NULL,
                        result_json TEXT,
                        retry_attempt INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        FOREIGN KEY(session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_dispatches_session_status
                    ON dispatches(session_id, status)
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_dispatches_batch
                    ON dispatches(session_id, batch_id)
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS test_cache (
                        entity_id TEXT NOT NULL,
                        tier TEXT NOT NULL,
                        closure_hash TEXT NOT NULL,
                        contract_hash TEXT NOT NULL,
                        report_json TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        PRIMARY KEY(entity_id, tier, closure_hash, contract_hash)
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS sandbox_receipts (
                        receipt_id TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL,
                        dispatch_id TEXT NOT NULL,
                        receipt_json TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        FOREIGN KEY(session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_receipts_dispatch
                    ON sandbox_receipts(session_id, dispatch_id)
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS round_history (
                        session_id TEXT NOT NULL,
                        round_num INTEGER NOT NULL,
                        dual_diff_json TEXT NOT NULL,
                        pure_tree_hash TEXT,
                        stage_rank INTEGER NOT NULL,
                        progress_fingerprint TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY(session_id, round_num),
                        FOREIGN KEY(session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
                    )
                    """
                )
                conn.execute("PRAGMA user_version = 1")
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    def _begin_immediate(self, conn: sqlite3.Connection) -> None:
        for attempt, delay in enumerate((*_LOCK_BACKOFF_SECONDS, 0.0)):
            try:
                conn.execute("BEGIN IMMEDIATE")
                return
            except sqlite3.OperationalError:
                if attempt >= len(_LOCK_BACKOFF_SECONDS):
                    raise
                time.sleep(delay)

    @contextmanager
    def write_transaction(self) -> Iterator[sqlite3.Connection]:
        """Acquire a single BEGIN IMMEDIATE write transaction with automatic commit/rollback."""
        if self.read_only:
            raise RuntimeError("READ_ONLY_LEDGER")
        conn = self._connect()
        try:
            self._begin_immediate(conn)
            try:
                yield conn
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    @contextmanager
    def read_connection(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    # ==========================================
    # Table 1: sessions
    # ==========================================

    def upsert_session(
        self,
        *,
        session_id: str,
        mode: str,
        target_branch: str,
        base_target_sha: str,
        current_state: SessionState,
        sub_phase: str | None,
        paused_from_state: SessionState | None,
        paused_from_sub_phase: str | None,
        round_num: int,
        state_seq: int,
        payload: dict[str, Any],
        conn: sqlite3.Connection | None = None,
    ) -> None:
        now = _utc_now_iso()
        sql = """
            INSERT INTO sessions (
                session_id, mode, target_branch, base_target_sha,
                current_state, sub_phase, paused_from_state, paused_from_sub_phase,
                round_num, state_seq, payload_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                mode = excluded.mode,
                target_branch = excluded.target_branch,
                base_target_sha = excluded.base_target_sha,
                current_state = excluded.current_state,
                sub_phase = excluded.sub_phase,
                paused_from_state = excluded.paused_from_state,
                paused_from_sub_phase = excluded.paused_from_sub_phase,
                round_num = excluded.round_num,
                state_seq = excluded.state_seq,
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
        """
        params = (
            session_id,
            mode,
            target_branch,
            base_target_sha,
            current_state.value,
            sub_phase,
            paused_from_state.value if paused_from_state else None,
            paused_from_sub_phase,
            round_num,
            state_seq,
            json.dumps(payload, ensure_ascii=False),
            now,
        )
        if conn is not None:
            conn.execute(sql, params)
            return
        with self.write_transaction() as tx:
            tx.execute(sql, params)

    def get_session(self, session_id: str, *, conn: sqlite3.Connection | None = None) -> dict[str, Any] | None:
        sql = "SELECT * FROM sessions WHERE session_id = ?"
        if conn is not None:
            row = conn.execute(sql, (session_id,)).fetchone()
        else:
            with self.read_connection() as rc:
                row = rc.execute(sql, (session_id,)).fetchone()
        if row is None:
            return None
        out = dict(row)
        out["payload"] = json.loads(out["payload_json"])
        return out

    def list_recent_session_ids(self, limit: int = 10, *, conn: sqlite3.Connection | None = None) -> list[str]:
        sql = "SELECT session_id FROM sessions ORDER BY updated_at DESC LIMIT ?"
        if conn is not None:
            rows = conn.execute(sql, (limit,)).fetchall()
        else:
            with self.read_connection() as rc:
                rows = rc.execute(sql, (limit,)).fetchall()
        return [str(r["session_id"]) for r in rows]

    def list_sessions(self, limit: int = 50, *, conn: sqlite3.Connection | None = None) -> list[dict[str, Any]]:
        """List recent sessions with parsed payloads ordered by updated_at DESC."""
        sql = "SELECT * FROM sessions ORDER BY updated_at DESC LIMIT ?"
        if conn is not None:
            rows = conn.execute(sql, (limit,)).fetchall()
        else:
            with self.read_connection() as rc:
                rows = rc.execute(sql, (limit,)).fetchall()
        results: list[dict[str, Any]] = []
        for r in rows:
            out = dict(r)
            out["payload"] = json.loads(out["payload_json"])
            results.append(out)
        return results

    # ==========================================
    # Table 2: dispatches
    # ==========================================

    def insert_dispatch(
        self,
        packet: SubAgentDispatchPacket,
        *,
        status: DispatchStatus = DispatchStatus.PENDING,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        now = _utc_now_iso()
        sql = """
            INSERT INTO dispatches (
                dispatch_id, batch_id, session_id, round_num, agent_role,
                status, packet_json, result_json, retry_attempt, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)
        """
        params = (
            packet.dispatch_id,
            packet.batch_id,
            packet.session_id,
            packet.round_num,
            packet.agent_role.value,
            status.value,
            packet.model_dump_json(),
            packet.retry_attempt,
            now,
            now,
        )
        if conn is not None:
            conn.execute(sql, params)
            return
        with self.write_transaction() as tx:
            tx.execute(sql, params)

    def get_dispatch_row(
        self,
        dispatch_id: str,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> dict[str, Any] | None:
        sql = "SELECT * FROM dispatches WHERE dispatch_id = ?"
        if conn is not None:
            row = conn.execute(sql, (dispatch_id,)).fetchone()
        else:
            with self.read_connection() as rc:
                row = rc.execute(sql, (dispatch_id,)).fetchone()
        return dict(row) if row is not None else None

    def update_dispatch_status(
        self,
        dispatch_id: str,
        status: DispatchStatus,
        *,
        result: ArtifactSubmissionResult | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        now = _utc_now_iso()
        res_json = result.model_dump_json() if result is not None else None
        sql = """
            UPDATE dispatches
            SET status = ?, result_json = COALESCE(?, result_json), updated_at = ?
            WHERE dispatch_id = ?
        """
        params = (status.value, res_json, now, dispatch_id)
        if conn is not None:
            conn.execute(sql, params)
            return
        with self.write_transaction() as tx:
            tx.execute(sql, params)

    def list_pending_dispatches(
        self,
        session_id: str,
        *,
        batch_id: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> list[SubAgentDispatchPacket]:
        if batch_id is not None:
            sql = """
                SELECT packet_json FROM dispatches
                WHERE session_id = ? AND batch_id = ? AND status = ?
                ORDER BY created_at ASC, dispatch_id ASC
            """
            params: tuple[Any, ...] = (session_id, batch_id, DispatchStatus.PENDING.value)
        else:
            sql = """
                SELECT packet_json FROM dispatches
                WHERE session_id = ? AND status = ?
                ORDER BY created_at ASC, dispatch_id ASC
            """
            params = (session_id, DispatchStatus.PENDING.value)

        if conn is not None:
            rows = conn.execute(sql, params).fetchall()
        else:
            with self.read_connection() as rc:
                rows = rc.execute(sql, params).fetchall()
        return [SubAgentDispatchPacket.model_validate_json(r["packet_json"]) for r in rows]

    def cancel_pending_in_batch(
        self,
        session_id: str,
        batch_id: str,
        *,
        exclude_dispatch_id: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> list[str]:
        now = _utc_now_iso()
        if exclude_dispatch_id is not None:
            sel_sql = """
                SELECT dispatch_id FROM dispatches
                WHERE session_id = ? AND batch_id = ? AND status = ? AND dispatch_id != ?
            """
            sel_params: tuple[Any, ...] = (session_id, batch_id, DispatchStatus.PENDING.value, exclude_dispatch_id)
        else:
            sel_sql = """
                SELECT dispatch_id FROM dispatches
                WHERE session_id = ? AND batch_id = ? AND status = ?
            """
            sel_params = (session_id, batch_id, DispatchStatus.PENDING.value)

        def _do(c: sqlite3.Connection) -> list[str]:
            ids = [str(r["dispatch_id"]) for r in c.execute(sel_sql, sel_params).fetchall()]
            for did in ids:
                c.execute(
                    "UPDATE dispatches SET status = ?, updated_at = ? WHERE dispatch_id = ?",
                    (DispatchStatus.CANCELLED.value, now, did),
                )
            return ids

        if conn is not None:
            return _do(conn)
        with self.write_transaction() as tx:
            return _do(tx)

    def cancel_all_pending_for_session(
        self,
        session_id: str,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> list[str]:
        """Cancel all PENDING dispatches belonging to a session (used on abort)."""
        now = _utc_now_iso()
        sel_sql = "SELECT dispatch_id FROM dispatches WHERE session_id = ? AND status = ?"
        sel_params = (session_id, DispatchStatus.PENDING.value)

        def _do(c: sqlite3.Connection) -> list[str]:
            ids = [str(r["dispatch_id"]) for r in c.execute(sel_sql, sel_params).fetchall()]
            for did in ids:
                c.execute(
                    "UPDATE dispatches SET status = ?, updated_at = ? WHERE dispatch_id = ?",
                    (DispatchStatus.CANCELLED.value, now, did),
                )
            return ids

        if conn is not None:
            return _do(conn)
        with self.write_transaction() as tx:
            return _do(tx)

    # ==========================================
    # Table 3: test_cache (strictly overall_passed == True only!)
    # ==========================================

    def put_test_cache(self, report: TierTestReport, *, conn: sqlite3.Connection | None = None) -> None:
        if not report.overall_passed:
            raise ValueError(
                f"CACHE_POISON_BLOCKED: Refusing to cache failed TierTestReport for {report.target_entity_id}"
            )
        now = _utc_now_iso()
        sql = """
            INSERT INTO test_cache (entity_id, tier, closure_hash, contract_hash, report_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(entity_id, tier, closure_hash, contract_hash) DO UPDATE SET
                report_json = excluded.report_json,
                created_at = excluded.created_at
        """
        params = (
            report.target_entity_id,
            report.tier.value,
            report.closure_hash,
            report.contract_hash,
            report.model_dump_json(),
            now,
        )
        if conn is not None:
            conn.execute(sql, params)
            return
        with self.write_transaction() as tx:
            tx.execute(sql, params)

    def get_test_cache(
        self,
        entity_id: str,
        tier: TestTier,
        closure_hash: str,
        contract_hash: str,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> TierTestReport | None:
        sql = """
            SELECT report_json FROM test_cache
            WHERE entity_id = ? AND tier = ? AND closure_hash = ? AND contract_hash = ?
        """
        params = (entity_id, tier.value, closure_hash, contract_hash)
        if conn is not None:
            row = conn.execute(sql, params).fetchone()
        else:
            with self.read_connection() as rc:
                row = rc.execute(sql, params).fetchone()
        if row is None:
            return None
        cached = TierTestReport.model_validate_json(row["report_json"])
        if not cached.overall_passed:
            return None
        return cached.model_copy(update={"cache_hit": True})

    # ==========================================
    # Table 4: sandbox_receipts
    # ==========================================

    def save_sandbox_receipt(
        self,
        receipt: SandboxExecutionReceipt,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        now = _utc_now_iso()
        sql = """
            INSERT INTO sandbox_receipts (receipt_id, session_id, dispatch_id, receipt_json, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(receipt_id) DO UPDATE SET
                receipt_json = excluded.receipt_json
        """
        params = (
            receipt.receipt_id,
            receipt.session_id,
            receipt.dispatch_id,
            receipt.model_dump_json(),
            now,
        )
        if conn is not None:
            conn.execute(sql, params)
            return
        with self.write_transaction() as tx:
            tx.execute(sql, params)

    def get_sandbox_receipt(
        self,
        receipt_id: str,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> SandboxExecutionReceipt | None:
        sql = "SELECT receipt_json FROM sandbox_receipts WHERE receipt_id = ?"
        if conn is not None:
            row = conn.execute(sql, (receipt_id,)).fetchone()
        else:
            with self.read_connection() as rc:
                row = rc.execute(sql, (receipt_id,)).fetchone()
        if row is None:
            return None
        return SandboxExecutionReceipt.model_validate_json(row["receipt_json"])

    def list_receipts_for_dispatch(
        self,
        session_id: str,
        dispatch_id: str,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> list[SandboxExecutionReceipt]:
        sql = """
            SELECT receipt_json FROM sandbox_receipts
            WHERE session_id = ? AND dispatch_id = ?
            ORDER BY created_at ASC
        """
        if conn is not None:
            rows = conn.execute(sql, (session_id, dispatch_id)).fetchall()
        else:
            with self.read_connection() as rc:
                rows = rc.execute(sql, (session_id, dispatch_id)).fetchall()
        return [SandboxExecutionReceipt.model_validate_json(r["receipt_json"]) for r in rows]

    # ==========================================
    # Table 5: round_history
    # ==========================================

    def upsert_round_history(
        self,
        session_id: str,
        report: DualDiffReport,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        now = _utc_now_iso()
        sql = """
            INSERT INTO round_history (
                session_id, round_num, dual_diff_json, pure_tree_hash,
                stage_rank, progress_fingerprint, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_id, round_num) DO UPDATE SET
                dual_diff_json = excluded.dual_diff_json,
                pure_tree_hash = excluded.pure_tree_hash,
                stage_rank = excluded.stage_rank,
                progress_fingerprint = excluded.progress_fingerprint,
                updated_at = excluded.updated_at
        """
        params = (
            session_id,
            report.round_num,
            report.model_dump_json(),
            report.pure_round_tree_hash,
            report.stage_rank,
            report.progress_fingerprint,
            now,
        )
        if conn is not None:
            conn.execute(sql, params)
            return
        with self.write_transaction() as tx:
            tx.execute(sql, params)

    def list_round_history(
        self,
        session_id: str,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> list[DualDiffReport]:
        sql = """
            SELECT dual_diff_json FROM round_history
            WHERE session_id = ?
            ORDER BY round_num ASC
        """
        if conn is not None:
            rows = conn.execute(sql, (session_id,)).fetchall()
        else:
            with self.read_connection() as rc:
                rows = rc.execute(sql, (session_id,)).fetchall()
        return [DualDiffReport.model_validate_json(r["dual_diff_json"]) for r in rows]

    def list_dispatches_for_session(
        self,
        session_id: str,
        *,
        limit: int = 200,
        dispatch_meta: dict[str, Any] | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Return lightweight dispatch history rows for a session ordered newest-first."""
        sql = """
            SELECT dispatch_id, batch_id, session_id, round_num, agent_role,
                   status, packet_json, retry_attempt, created_at, updated_at
            FROM dispatches
            WHERE session_id = ?
            ORDER BY created_at DESC, dispatch_id DESC
            LIMIT ?
        """
        if conn is not None:
            rows = conn.execute(sql, (session_id, limit)).fetchall()
        else:
            with self.read_connection() as rc:
                rows = rc.execute(sql, (session_id, limit)).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            did = str(r["dispatch_id"])
            pkt = json.loads(r["packet_json"])
            meta = (dispatch_meta or {}).get(did, {})
            if not isinstance(meta, dict):
                meta = {}
            out.append(
                {
                    "dispatch_id": did,
                    "batch_id": str(r["batch_id"]),
                    "round_num": int(r["round_num"]),
                    "agent_role": str(r["agent_role"]),
                    "status": str(r["status"]),
                    "retry_attempt": int(r["retry_attempt"]),
                    "write_mode": pkt.get("write_mode", "read_only"),
                    "target_entity_id": meta.get("target_entity_id"),
                    "test_tier": meta.get("tier"),
                    "created_at": str(r["created_at"]),
                    "updated_at": str(r["updated_at"]),
                }
            )
        return out

    def list_receipts_for_session(
        self,
        session_id: str,
        *,
        limit: int = 200,
        conn: sqlite3.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Return recent sandbox execution receipt summaries for a session ordered newest-first."""
        sql = """
            SELECT receipt_id, dispatch_id, receipt_json, created_at
            FROM sandbox_receipts
            WHERE session_id = ?
            ORDER BY created_at DESC, receipt_id DESC
            LIMIT ?
        """
        if conn is not None:
            rows = conn.execute(sql, (session_id, limit)).fetchall()
        else:
            with self.read_connection() as rc:
                rows = rc.execute(sql, (session_id, limit)).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            rec = json.loads(r["receipt_json"])
            out.append(
                {
                    "receipt_id": str(r["receipt_id"]),
                    "dispatch_id": str(r["dispatch_id"]),
                    "command": str(rec.get("command", "")),
                    "exit_code": rec.get("exit_code"),
                    "timed_out": bool(rec.get("timed_out", False)),
                    "ephemeral_files_count": int(rec.get("ephemeral_files_count", 0)),
                    "output_sha256": str(rec.get("output_sha256", "")),
                    "created_at": str(r["created_at"]),
                }
            )
        return out

    def get_cache_stats(self) -> dict[str, int]:
        """Return read-only row counts across all 5 SQLite WAL ledger tables."""
        tables = ("sessions", "dispatches", "test_cache", "sandbox_receipts", "round_history")
        counts: dict[str, int] = {}
        with self.read_connection() as rc:
            for tbl in tables:
                row = rc.execute(f"SELECT COUNT(*) AS c FROM {tbl}").fetchone()
                counts[tbl] = int(row["c"]) if row is not None else 0
        return counts
