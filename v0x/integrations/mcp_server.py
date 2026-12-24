"""MCP v1/v2 dual-compatible stdio Server exposing the 7 canonical V0x protocol tools."""

from __future__ import annotations

import contextlib
from pathlib import Path
import sys
from typing import Any, Optional, Protocol

from v0x.core.schemas import (
    ArtifactSubmissionResult,
    SandboxExecutionReceipt,
    SessionState,
    SessionStatusSummary,
    SubAgentDispatchPacket,
)
from v0x.infra.cache_ledger import CacheLedger
from v0x.infra.git_publisher import publish_milestone

try:
    from mcp.server.mcpserver import MCPServer as _MCPServerClass
except ImportError:
    from mcp.server.fastmcp import FastMCP as _MCPServerClass  # type: ignore[assignment]


class V0xMCPBackend(Protocol):
    """Protocol implemented by V0xStateMachine (M6) or injected test backends."""

    def init_session(
        self,
        project_root: Path,
        *,
        mode: str = "auto",
        raw_goal_or_change_request: str | None = None,
        target_languages: list[str] | None = None,
        alignment_threshold: float | None = None,
        max_rounds: int | None = None,
        stagnation_limit: int | None = None,
        freeze_consecutive_rounds: int | None = None,
    ) -> ArtifactSubmissionResult: ...

    def session_status(
        self,
        project_root: Path,
        *,
        session_id: str | None = None,
    ) -> SessionStatusSummary: ...

    def next_dispatches(
        self,
        project_root: Path,
        *,
        session_id: str,
    ) -> list[SubAgentDispatchPacket]: ...

    def submit_artifact(
        self,
        project_root: Path,
        *,
        session_id: str,
        dispatch_id: str,
        artifact_json: str,
    ) -> ArtifactSubmissionResult: ...

    def run_sandbox_command(
        self,
        project_root: Path,
        *,
        session_id: str,
        dispatch_id: str,
        command: str,
        ephemeral_test_files: dict[str, str] | None = None,
        build_command: str | None = None,
        timeout_sec: int = 60,
    ) -> SandboxExecutionReceipt: ...

    def submit_human_decision(
        self,
        project_root: Path,
        *,
        session_id: str,
        decision_json: str,
    ) -> ArtifactSubmissionResult: ...


class _DefaultLedgerBackend:
    """Default backend resolving V0xStateMachine when available, or ledger-backed status/dispatches."""

    def _get_state_machine(self, project_root: Path) -> Any | None:
        try:
            from v0x.core.state_machine import V0xStateMachine

            return V0xStateMachine(project_root)
        except ImportError:
            return None

    def _ledger(self, project_root: Path) -> CacheLedger:
        return CacheLedger(Path(project_root).resolve(strict=False) / ".v0x" / "ledger.db")

    def init_session(
        self,
        project_root: Path,
        *,
        mode: str = "auto",
        raw_goal_or_change_request: str | None = None,
        target_languages: list[str] | None = None,
        alignment_threshold: float | None = None,
        max_rounds: int | None = None,
        stagnation_limit: int | None = None,
        freeze_consecutive_rounds: int | None = None,
    ) -> ArtifactSubmissionResult:
        sm = self._get_state_machine(project_root)
        if sm is None:
            raise RuntimeError("STATE_MACHINE_NOT_INITIALIZED")
        return sm.init_session(
            mode=mode,
            raw_goal_or_change_request=raw_goal_or_change_request,
            target_languages=target_languages,
            alignment_threshold=alignment_threshold,
            max_rounds=max_rounds,
            stagnation_limit=stagnation_limit,
            freeze_consecutive_rounds=freeze_consecutive_rounds,
        )

    def session_status(
        self,
        project_root: Path,
        *,
        session_id: str | None = None,
    ) -> SessionStatusSummary:
        sm = self._get_state_machine(project_root)
        if sm is not None:
            return sm.get_session_status(session_id=session_id)
        ledger = self._ledger(project_root)
        recent = ledger.list_recent_session_ids()
        target_sid = session_id or (recent[0] if recent else None)
        if not target_sid:
            raise ValueError("SESSION_NOT_FOUND: No active or historical V0x sessions exist.")
        row = ledger.get_session(target_sid)
        if row is None:
            raise ValueError(f"SESSION_NOT_FOUND: {target_sid!r}")
        pending = [p.dispatch_id for p in ledger.list_pending_dispatches(target_sid)]
        cur_state = SessionState(row["current_state"])
        paused_from = SessionState(row["paused_from_state"]) if row["paused_from_state"] else None
        payload = row.get("payload", {})
        return SessionStatusSummary(
            session_id=target_sid,
            mode=row["mode"],
            state_seq=int(row["state_seq"]),
            current_state=cur_state,
            sub_phase=row["sub_phase"],
            paused_from_state=paused_from,
            paused_from_sub_phase=row["paused_from_sub_phase"],
            round_num=int(row["round_num"]),
            pending_dispatch_ids=pending,
            latest_visual_report_relpath=payload.get("latest_visual_report_relpath"),
            requires_human_decision=cur_state in (SessionState.AWAITING_HUMAN_REFINEMENT, SessionState.PAUSED_FOR_HUMAN),
            recent_session_ids=recent,
        )

    def next_dispatches(
        self,
        project_root: Path,
        *,
        session_id: str,
    ) -> list[SubAgentDispatchPacket]:
        sm = self._get_state_machine(project_root)
        if sm is not None:
            return sm.get_next_dispatches(session_id)
        return self._ledger(project_root).list_pending_dispatches(session_id)

    def submit_artifact(
        self,
        project_root: Path,
        *,
        session_id: str,
        dispatch_id: str,
        artifact_json: str,
    ) -> ArtifactSubmissionResult:
        sm = self._get_state_machine(project_root)
        if sm is None:
            raise RuntimeError("STATE_MACHINE_NOT_INITIALIZED")
        return sm.submit_artifact(session_id, dispatch_id, artifact_json)

    def run_sandbox_command(
        self,
        project_root: Path,
        *,
        session_id: str,
        dispatch_id: str,
        command: str,
        ephemeral_test_files: dict[str, str] | None = None,
        build_command: str | None = None,
        timeout_sec: int = 60,
    ) -> SandboxExecutionReceipt:
        sm = self._get_state_machine(project_root)
        if sm is None:
            raise RuntimeError("STATE_MACHINE_NOT_INITIALIZED")
        return sm.run_sandbox_command(
            session_id=session_id,
            dispatch_id=dispatch_id,
            command=command,
            ephemeral_test_files=ephemeral_test_files,
            build_command=build_command,
            timeout_sec=timeout_sec,
        )

    def submit_human_decision(
        self,
        project_root: Path,
        *,
        session_id: str,
        decision_json: str,
    ) -> ArtifactSubmissionResult:
        sm = self._get_state_machine(project_root)
        if sm is None:
            raise RuntimeError("STATE_MACHINE_NOT_INITIALIZED")
        return sm.submit_human_decision(session_id, decision_json)


def create_mcp_server(backend: V0xMCPBackend | None = None) -> Any:
    """Create MCPServer (or FastMCP fallback) registering all 7 canonical V0x tools."""
    server = _MCPServerClass("v0x")
    be: Any = backend if backend is not None else _DefaultLedgerBackend()

    def _resolve_root(project_root: Optional[str]) -> Path:
        return Path(project_root).resolve(strict=False) if project_root else Path.cwd().resolve(strict=False)

    @server.tool(name="v0x_init_session")
    def v0x_init_session(
        raw_goal_or_change_request: Optional[str] = None,
        mode: str = "auto",
        target_languages: Optional[list[str]] = None,
        alignment_threshold: Optional[float] = None,
        max_rounds: Optional[int] = None,
        stagnation_limit: Optional[int] = None,
        freeze_consecutive_rounds: Optional[int] = None,
        project_root: Optional[str] = None,
    ) -> dict[str, Any]:
        """Initialize a V0x convergence session (Mode 1: prompt -> greenfield 0->1; Mode 2: no prompt -> brownfield reverse-engineer to v0)."""
        with contextlib.redirect_stdout(sys.stderr):
            res = be.init_session(
                _resolve_root(project_root),
                mode=mode,
                raw_goal_or_change_request=raw_goal_or_change_request,
                target_languages=target_languages,
                alignment_threshold=alignment_threshold,
                max_rounds=max_rounds,
                stagnation_limit=stagnation_limit,
                freeze_consecutive_rounds=freeze_consecutive_rounds,
            )
            return res.model_dump(mode="json")

    @server.tool(name="v0x_session_status")
    def v0x_session_status(
        session_id: Optional[str] = None,
        project_root: Optional[str] = None,
    ) -> dict[str, Any]:
        """Read cross-session V0x state summary without mutating state."""
        with contextlib.redirect_stdout(sys.stderr):
            res = be.session_status(_resolve_root(project_root), session_id=session_id)
            return res.model_dump(mode="json")

    @server.tool(name="v0x_next_dispatches")
    def v0x_next_dispatches(
        session_id: str,
        project_root: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """List currently pending cold-start SubAgentDispatchPackets for a session."""
        with contextlib.redirect_stdout(sys.stderr):
            packets = be.next_dispatches(_resolve_root(project_root), session_id=session_id)
            return [p.model_dump(mode="json") for p in packets]

    @server.tool(name="v0x_submit_artifact")
    def v0x_submit_artifact(
        session_id: str,
        dispatch_id: str,
        artifact_json: str,
        project_root: Optional[str] = None,
    ) -> dict[str, Any]:
        """Submit sub-agent JSON artifact with idempotent replay, schema validation, and physical hooks."""
        with contextlib.redirect_stdout(sys.stderr):
            res = be.submit_artifact(
                _resolve_root(project_root),
                session_id=session_id,
                dispatch_id=dispatch_id,
                artifact_json=artifact_json,
            )
            return res.model_dump(mode="json")

    @server.tool(name="v0x_run_sandbox_command")
    def v0x_run_sandbox_command(
        session_id: str,
        dispatch_id: str,
        command: str,
        ephemeral_test_files: Optional[dict[str, str]] = None,
        build_command: Optional[str] = None,
        timeout_sec: int = 60,
        project_root: Optional[str] = None,
    ) -> dict[str, Any]:
        """Execute an isolated external shell=False verification command for an active Agent 3 dispatch."""
        with contextlib.redirect_stdout(sys.stderr):
            res = be.run_sandbox_command(
                _resolve_root(project_root),
                session_id=session_id,
                dispatch_id=dispatch_id,
                command=command,
                ephemeral_test_files=ephemeral_test_files,
                build_command=build_command,
                timeout_sec=timeout_sec,
            )
            return res.model_dump(mode="json")

    @server.tool(name="v0x_submit_human_decision")
    def v0x_submit_human_decision(
        session_id: str,
        decision_json: str,
        project_root: Optional[str] = None,
    ) -> dict[str, Any]:
        """Submit HumanDecisionPayload (`lock_v0`, `continue_refining`, `resume`, or `abort`)."""
        with contextlib.redirect_stdout(sys.stderr):
            res = be.submit_human_decision(
                _resolve_root(project_root),
                session_id=session_id,
                decision_json=decision_json,
            )
            return res.model_dump(mode="json")

    @server.tool(name="v0x_privacy_check_and_publish")
    def v0x_privacy_check_and_publish(
        milestone_id: str,
        tag_name: str,
        commit_message: str,
        summary: str,
        test_command: Optional[str] = None,
        dry_run: bool = False,
        project_root: Optional[str] = None,
    ) -> dict[str, Any]:
        """Run Hook 5 zero-exemption privacy scan and atomically publish milestone."""
        with contextlib.redirect_stdout(sys.stderr):
            res = publish_milestone(
                _resolve_root(project_root),
                milestone_id=milestone_id,
                tag_name=tag_name,
                commit_message=commit_message,
                summary=summary,
                test_command=test_command,
                dry_run=dry_run,
            )
            return res.model_dump(mode="json")

    return server


def run_mcp_stdio(backend: V0xMCPBackend | None = None) -> None:
    """Start the V0x MCP Server over stdio transport."""
    server = create_mcp_server(backend=backend)
    server.run(transport="stdio")
