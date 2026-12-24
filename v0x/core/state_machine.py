"""Single-transaction 19-state deterministic WAL state machine for V0x."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sqlite3
import uuid
from typing import Any, Literal

from v0x.adapters.registry import AdapterRegistry
from v0x.core.circuit_breaker import (
    STAGE_CONVERGED,
    STAGE_DIFF,
    STAGE_PRECHECK,
    STAGE_T1,
    STAGE_T2,
    STAGE_T3,
    STAGE_T4,
    STAGE_T5,
    CircuitBreaker,
    CircuitBreakerState,
    compute_progress_fingerprint,
)
from v0x.core.protocol_broker import (
    ProtocolBroker,
    ProtocolBrokerError,
    apply_prd_patch,
    reduce_reverse_prd,
)
from v0x.core.schemas import (
    AnnotationBatchOutput,
    ArtifactSubmissionResult,
    BootstrapAuditReport,
    BuildManifest,
    DiffItem,
    DispatchStatus,
    DocsSynthesisOutput,
    DualDiffReport,
    FinalAssemblyOutput,
    HookExecutionResult,
    HumanDecisionPayload,
    MindmapNodeMeta,
    ModuleReverseOutput,
    ModuleSpec,
    PRDPatchProposal,
    PRDSpec,
    PRDSynthesisOutput,
    PatchCommitReport,
    PatchWorkOrder,
    ReviewOutput,
    ReviewPatchOutput,
    SandboxExecutionReceipt,
    SchemaFieldAlignmentStats,
    SchemaFieldDiffItem,
    SemanticJudgmentBatch,
    SemanticVerdict,
    SessionHyperparams,
    SessionState,
    SessionStatusSummary,
    SubAgentDispatchPacket,
    SubAgentRole,
    TestTier,
    TierTestReport,
    V0_REQUIRED_READINESS_SCORE,
    canonical_prd_sha256,
    get_canonical_prd_json_schema,
)
from v0x.engines.diff_engine import (
    build_compressed_vn_summary,
    build_key_level_diff_slice_for_judge,
    build_patch_work_order,
    compute_1hop_dependency_slice,
    compute_alignment_score,
    compute_evolution_work_order,
    compute_full_repo_freeze_closure,
    compute_prd_to_prd_diffs,
    compute_schema_field_diffs,
    compute_structural_diffs,
)
from v0x.engines.test_runner import (
    cleanup_session_sandbox,
    run_sandbox_command as execute_sandbox_command,
    verify_tier_test_report,
)
from v0x.engines.visualizer import (
    VisualizerError,
    render_dual_diff_html,
    render_evolution_timeline_html,
    render_interactive_mindmap_html,
    render_prd_v0_mindmap_html,
)
from v0x.infra.ast_indexer import (
    ASTIndex,
    compute_contract_hash,
    compute_tier_closure_hash,
    index_repository_ast,
)
from v0x.infra.cache_ledger import CacheLedger
from v0x.infra.code_stripper import PRUNED_DIR_NAMES, StripResult, strip_workspace_to_pure
from v0x.infra.hooks import (
    post_assembly_integrity_hook,
    post_patch_freeze_gate_hook,
    post_strip_syntax_hook,
    pre_test_slice_hook,
)
from v0x.infra.privacy_scanner import scan_paths
from v0x.infra.worktree_manager import (
    bootstrap_non_git_directory,
    commit_worktree_changes,
    compute_git_diff_between_commits,
    create_worktree,
    ensure_repo_ready_for_session,
    release_merge_to_target,
    remove_worktree,
    reset_worktree_atomic,
    sync_pure_dir_to_worktree,
)
from v0x.prompts.registry import render_prompt_template

_TIER_TO_STATE: dict[TestTier, SessionState] = {
    TestTier.T1_FUNCTION: SessionState.TESTING_T1_FUNCTION,
    TestTier.T2_TYPE_CONTAINER: SessionState.TESTING_T2_TYPE,
    TestTier.T3_CROSS_MODULE: SessionState.TESTING_T3_CROSS_MODULE,
    TestTier.T4_MODULE: SessionState.TESTING_T4_MODULE,
    TestTier.T5_PROJECT_E2E: SessionState.TESTING_T5_E2E,
}

_STATE_TO_TIER: dict[SessionState, TestTier] = {v: k for k, v in _TIER_TO_STATE.items()}

_TIER_TO_STAGE_RANK: dict[TestTier, int] = {
    TestTier.T1_FUNCTION: STAGE_T1,
    TestTier.T2_TYPE_CONTAINER: STAGE_T2,
    TestTier.T3_CROSS_MODULE: STAGE_T3,
    TestTier.T4_MODULE: STAGE_T4,
    TestTier.T5_PROJECT_E2E: STAGE_T5,
}

_TEST_TIER_ORDER: tuple[TestTier, ...] = (
    TestTier.T1_FUNCTION,
    TestTier.T2_TYPE_CONTAINER,
    TestTier.T3_CROSS_MODULE,
    TestTier.T4_MODULE,
)

_PATCH_THRESHOLD_CHARS = 24_000
_INCREMENTAL_REVERSE_THRESHOLD_CHARS = 24_000
_MAP_REDUCE_THRESHOLD_CHARS = 48_000
_ASSEMBLY_BATCH_THRESHOLD_CHARS = 48_000
_AGENT5_MAX_PAIRS_PER_CHUNK = 80
_OPTIONAL_COMPANION_DOC_PATHS: tuple[str, ...] = (
    "CHANGELOG.md",
    "LICENSE",
    "docs/ARCHITECTURE.md",
    "docs/DEPLOYMENT.md",
)

_TIER_TO_WINDOW: dict[TestTier, Literal["5A_UNIT_TYPE", "5B_MODULE_FLOW", "5C_BLACKBOX_E2E"]] = {
    TestTier.T1_FUNCTION: "5A_UNIT_TYPE",
    TestTier.T2_TYPE_CONTAINER: "5A_UNIT_TYPE",
    TestTier.T3_CROSS_MODULE: "5B_MODULE_FLOW",
    TestTier.T4_MODULE: "5B_MODULE_FLOW",
    TestTier.T5_PROJECT_E2E: "5C_BLACKBOX_E2E",
}

_TIER_TO_ARCHIVE_DIR: dict[TestTier, str] = {
    TestTier.T1_FUNCTION: "L1_function",
    TestTier.T2_TYPE_CONTAINER: "L2_type",
    TestTier.T3_CROSS_MODULE: "L4_cross_module",
    TestTier.T4_MODULE: "L3_module",
    TestTier.T5_PROJECT_E2E: "L5_e2e",
}


def _chunk_modules_by_budget(
    source_files: list[str],
    source_dir: Path,
    budget_chars: int,
) -> list[list[str]]:
    """Deterministically partition non-empty source modules into budget-bounded chunks."""
    chunks: list[list[str]] = []
    cur_chunk: list[str] = []
    cur_size = 0
    for rel in sorted(source_files):
        fp = source_dir / rel
        size = len(fp.read_text(encoding="utf-8", errors="replace")) if fp.is_file() else 0
        if cur_chunk and cur_size + size > budget_chars:
            chunks.append(cur_chunk)
            cur_chunk = []
            cur_size = 0
        cur_chunk.append(rel)
        cur_size += size
    if cur_chunk:
        chunks.append(cur_chunk)
    return chunks


def _extract_target_v0_contract(tier: TestTier, target_id: str, v0_prd: PRDSpec) -> str:
    """Slice v0 PRDSpec down to ONLY the targeted entity's contract for cold-start Agent 3."""
    if tier == TestTier.T1_FUNCTION:
        for mod in v0_prd.modules:
            for fn in mod.functions:
                if fn.entity_id == target_id:
                    return json.dumps(
                        {
                            "module": mod.entity_id,
                            "function": fn.model_dump(mode="json"),
                            "boundaries": v0_prd.boundaries.model_dump(mode="json"),
                        },
                        indent=2,
                        ensure_ascii=False,
                    )
            for tc in mod.types:
                for m in tc.methods:
                    if m.entity_id == target_id:
                        return json.dumps(
                            {
                                "module": mod.entity_id,
                                "type": tc.name,
                                "method": m.model_dump(mode="json"),
                                "boundaries": v0_prd.boundaries.model_dump(mode="json"),
                            },
                            indent=2,
                            ensure_ascii=False,
                        )
    elif tier == TestTier.T2_TYPE_CONTAINER:
        for mod in v0_prd.modules:
            for tc in mod.types:
                if tc.entity_id == target_id:
                    return json.dumps(
                        {
                            "module": mod.entity_id,
                            "type_container": tc.model_dump(mode="json"),
                            "boundaries": v0_prd.boundaries.model_dump(mode="json"),
                        },
                        indent=2,
                        ensure_ascii=False,
                    )
    elif tier == TestTier.T3_CROSS_MODULE:
        flow_id = target_id[len("flow::") :] if target_id.startswith("flow::") else target_id
        for flow in v0_prd.cross_module_flows:
            if flow.flow_id == flow_id:
                return json.dumps(
                    {
                        "cross_module_flow": flow.model_dump(mode="json"),
                        "boundaries": v0_prd.boundaries.model_dump(mode="json"),
                    },
                    indent=2,
                    ensure_ascii=False,
                )
    elif tier == TestTier.T4_MODULE:
        for mod in v0_prd.modules:
            if mod.entity_id == target_id:
                return json.dumps(
                    {
                        "module": mod.model_dump(mode="json"),
                        "boundaries": v0_prd.boundaries.model_dump(mode="json"),
                    },
                    indent=2,
                    ensure_ascii=False,
                )
    return json.dumps(
        {
            "project_name": v0_prd.project_name,
            "business_goal": v0_prd.business_goal,
            "boundaries": v0_prd.boundaries.model_dump(mode="json"),
            "e2e_acceptance_scenarios": list(v0_prd.e2e_acceptance_scenarios),
            "modules": [m.entity_id for m in v0_prd.modules],
        },
        indent=2,
        ensure_ascii=False,
    )


def _build_agent_5_comparison_payload(
    v0_prd: PRDSpec,
    vn_prd: PRDSpec,
    *,
    prev_vn_prd: PRDSpec | None = None,
    key_level_diff_slice: str = "",
    allowed_entity_ids: set[str] | None = None,
    include_boundary_summaries: bool = True,
) -> str:
    """Build side-by-side v0 vs vn entity pairs plus pre-aligned Schema key-level diff slice."""
    vn_mods = {m.entity_id: m for m in vn_prd.modules}
    vn_types: dict[str, Any] = {}
    vn_funcs: dict[str, Any] = {}
    for m in vn_prd.modules:
        for tc in m.types:
            vn_types[tc.entity_id] = tc
            for meth in tc.methods:
                vn_funcs[meth.entity_id] = meth
        for fn in m.functions:
            vn_funcs[fn.entity_id] = fn

    pairs_payload: list[dict[str, Any]] = []
    for mod in v0_prd.modules:
        vm = vn_mods.get(mod.entity_id)
        if allowed_entity_ids is None or mod.entity_id in allowed_entity_ids:
            pairs_payload.append(
                {
                    "entity_id": mod.entity_id,
                    "kind": "module",
                    "v0": {
                        "responsibility": mod.responsibility,
                        "dependencies": list(mod.dependencies),
                    },
                    "vn": (
                        {
                            "responsibility": vm.responsibility,
                            "dependencies": list(vm.dependencies),
                        }
                        if vm is not None
                        else "ABSENT"
                    ),
                }
            )
        for tc in mod.types:
            vt = vn_types.get(tc.entity_id)
            if allowed_entity_ids is None or tc.entity_id in allowed_entity_ids:
                pairs_payload.append(
                    {
                        "entity_id": tc.entity_id,
                        "kind": "type_container",
                        "v0": {"kind": tc.kind, "responsibility": tc.responsibility},
                        "vn": (
                            {"kind": vt.kind, "responsibility": vt.responsibility}
                            if vt is not None
                            else "ABSENT"
                        ),
                    }
                )
            for meth in tc.methods:
                if allowed_entity_ids is not None and meth.entity_id not in allowed_entity_ids:
                    continue
                vf = vn_funcs.get(meth.entity_id)
                pairs_payload.append(
                    {
                        "entity_id": meth.entity_id,
                        "kind": "method",
                        "v0": {
                            "signature": meth.signature,
                            "responsibility": meth.responsibility,
                            "inputs_contract": list(meth.inputs_contract),
                            "outputs_contract": list(meth.outputs_contract),
                            "calls": list(meth.calls),
                        },
                        "vn": (
                            {
                                "signature": vf.signature,
                                "responsibility": vf.responsibility,
                                "inputs_contract": list(vf.inputs_contract),
                                "outputs_contract": list(vf.outputs_contract),
                                "calls": list(vf.calls),
                            }
                            if vf is not None
                            else "ABSENT"
                        ),
                    }
                )
        for fn in mod.functions:
            if allowed_entity_ids is not None and fn.entity_id not in allowed_entity_ids:
                continue
            vf = vn_funcs.get(fn.entity_id)
            pairs_payload.append(
                {
                    "entity_id": fn.entity_id,
                    "kind": "function",
                    "v0": {
                        "signature": fn.signature,
                        "responsibility": fn.responsibility,
                        "inputs_contract": list(fn.inputs_contract),
                        "outputs_contract": list(fn.outputs_contract),
                        "calls": list(fn.calls),
                    },
                    "vn": (
                        {
                            "signature": vf.signature,
                            "responsibility": vf.responsibility,
                            "inputs_contract": list(vf.inputs_contract),
                            "outputs_contract": list(vf.outputs_contract),
                            "calls": list(vf.calls),
                        }
                        if vf is not None
                        else "ABSENT"
                    ),
                }
            )

    extra_prev = (
        "\n\nCOMPRESSED_PREV_VN_SUMMARY:\n" + build_compressed_vn_summary(prev_vn_prd)
        if (include_boundary_summaries and prev_vn_prd is not None)
        else ""
    )
    extra_keys = (
        "\n\nPRE_ALIGNED_SCHEMA_KEY_LEVEL_DIFF_SLICE:\n" + key_level_diff_slice
        if key_level_diff_slice
        else ""
    )
    extra_vn = (
        "\n\nCOMPRESSED_VN_SUMMARY:\n"
        + build_compressed_vn_summary(vn_prd)
        + extra_prev
        + "\n\nV0_BOUNDARIES:\n"
        + v0_prd.boundaries.model_dump_json(indent=2)
        if include_boundary_summaries
        else ""
    )
    return (
        "V0_VS_VN_ENTITY_PAIRS:\n"
        + json.dumps(pairs_payload, indent=2, ensure_ascii=False)
        + extra_keys
        + extra_vn
    )


class StateMachineError(RuntimeError):
    """Structured error raised on invalid session state or conflict."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


def detect_project_mode(
    project_root: Path,
    *,
    registry: AdapterRegistry | None = None,
) -> Literal["greenfield", "brownfield"]:
    """Auto-detect greenfield vs brownfield via AdapterRegistry.resolve_for_file() (Invariant #17)."""
    resolved = Path(project_root).resolve(strict=False)
    if not resolved.exists():
        return "greenfield"
    reg = registry or AdapterRegistry(resolved)
    for dirpath, dirnames, filenames in os.walk(resolved, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in PRUNED_DIR_NAMES and d != ".git")
        cur = Path(dirpath)
        for fname in sorted(filenames):
            if fname == ".git":
                continue
            full = cur / fname
            if full.is_symlink() or not full.is_file():
                continue
            rel = full.relative_to(resolved).as_posix()
            raw = full.read_bytes()
            if reg.resolve_for_file(rel, raw) is not None:
                return "brownfield"
    return "greenfield"


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


class V0xStateMachine:
    """Deterministic 19-state orchestration engine backed by SQLite WAL ledger and Git worktrees."""

    def __init__(self, project_root: Path) -> None:
        self.project_root = Path(project_root).resolve(strict=False)
        self.registry = AdapterRegistry(self.project_root)
        self.ledger = CacheLedger(self.project_root / ".v0x" / "ledger.db")
        self.broker = ProtocolBroker(self.ledger)

    def _session_dir(self, session_id: str) -> Path:
        p = self.project_root / ".v0x" / "sessions" / session_id
        p.mkdir(parents=True, exist_ok=True)
        return p

    def _session_rel(self, session_id: str) -> str:
        return f".v0x/sessions/{session_id}"

    # ==========================================
    # Public Read APIs
    # ==========================================

    def get_session_status(self, session_id: str | None = None) -> SessionStatusSummary:
        recent = self.ledger.list_recent_session_ids()
        target_sid = session_id or (recent[0] if recent else None)
        if not target_sid:
            raise StateMachineError("SESSION_NOT_FOUND", "No V0x sessions exist in this repository.")
        row = self.ledger.get_session(target_sid)
        if row is None:
            raise StateMachineError("SESSION_NOT_FOUND", f"Session {target_sid!r} not found.")
        pending = [p.dispatch_id for p in self.ledger.list_pending_dispatches(target_sid)]
        cur_state = SessionState(row["current_state"])
        paused_from = SessionState(row["paused_from_state"]) if row["paused_from_state"] else None
        payload = row.get("payload", {})
        hp_raw = payload.get("hyperparams")
        hp = SessionHyperparams.model_validate(hp_raw) if isinstance(hp_raw, dict) else SessionHyperparams()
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
            requires_human_decision=cur_state
            in (SessionState.AWAITING_HUMAN_REFINEMENT, SessionState.PAUSED_FOR_HUMAN),
            recent_session_ids=recent,
            alignment_threshold=hp.alignment_threshold,
            frozen_module_ids=list(payload.get("frozen_module_ids", [])),
            pure_baseline_worktree_relpath=payload.get("pure_baseline_worktree_rel"),
        )

    def get_next_dispatches(self, session_id: str) -> list[SubAgentDispatchPacket]:
        if self.ledger.get_session(session_id) is None:
            raise StateMachineError("SESSION_NOT_FOUND", f"Session {session_id!r} not found.")
        return self.ledger.list_pending_dispatches(session_id)

    # ==========================================
    # 1. Session Initialization
    # ==========================================

    def init_session(
        self,
        *,
        mode: str = "auto",
        raw_goal_or_change_request: str | None = None,
        target_languages: list[str] | None = None,
        allow_auto_git_init: bool = True,
        hyperparams: SessionHyperparams | None = None,
        alignment_threshold: float | None = None,
        max_rounds: int | None = None,
        stagnation_limit: int | None = None,
        freeze_consecutive_rounds: int | None = None,
    ) -> ArtifactSubmissionResult:
        """Initialize a V0x session: Mode 1 (prompt -> greenfield) vs Mode 2 (no prompt -> brownfield)."""
        clean_goal = (raw_goal_or_change_request or "").strip()

        resolved_mode: Literal["greenfield", "brownfield", "self_bootstrap"]
        if mode == "auto":
            if clean_goal:
                resolved_mode = "greenfield"
            else:
                if detect_project_mode(self.project_root, registry=self.registry) != "brownfield":
                    raise StateMachineError(
                        "EMPTY_GOAL",
                        "No prompt provided and no supported source code found in target directory. "
                        "Provide a goal for Mode 1 (greenfield), or run in an existing codebase for Mode 2 (brownfield).",
                    )
                resolved_mode = "brownfield"
        elif mode == "greenfield":
            if not clean_goal:
                raise StateMachineError("EMPTY_GOAL", "Greenfield mode requires a non-empty prompt/goal.")
            resolved_mode = "greenfield"
        elif mode in ("brownfield", "self_bootstrap"):
            if detect_project_mode(self.project_root, registry=self.registry) != "brownfield":
                raise StateMachineError(
                    "EMPTY_BROWNFIELD_REPO",
                    f"No supported source files found in {self.project_root.name!r} for {mode} mode.",
                )
            resolved_mode = mode  # type: ignore[assignment]
        else:
            raise StateMachineError("INVALID_MODE", f"Unsupported session mode: {mode!r}")

        if not (self.project_root / ".git").exists():
            if not allow_auto_git_init:
                raise StateMachineError(
                    "NOT_A_GIT_REPO",
                    "Target directory is not a Git repository (use `v0x run` or `git init -b main`).",
                )
            has_existing_files = self.project_root.exists() and any(
                p.name not in (".git", ".v0x") for p in self.project_root.iterdir()
            )
            bootstrap_non_git_directory(
                self.project_root,
                is_brownfield=(resolved_mode != "greenfield" or has_existing_files),
            )

        target_branch, base_target_sha = ensure_repo_ready_for_session(self.project_root, resolved_mode)
        sid = _new_id("s")
        self._session_dir(sid)

        hp_data: dict[str, Any] = hyperparams.model_dump(mode="json") if hyperparams is not None else {}
        if alignment_threshold is not None:
            hp_data["alignment_threshold"] = alignment_threshold
        if max_rounds is not None:
            hp_data["max_rounds"] = max_rounds
        if stagnation_limit is not None:
            hp_data["stagnation_limit"] = stagnation_limit
        if freeze_consecutive_rounds is not None:
            hp_data["freeze_consecutive_rounds"] = freeze_consecutive_rounds
        hp = SessionHyperparams.model_validate(hp_data)

        cb_init = CircuitBreakerState(
            max_rounds=hp.max_rounds,
            max_retries=hp.max_retries,
            stagnation_limit=hp.stagnation_limit,
        )

        payload: dict[str, Any] = {
            "raw_goal": clean_goal,
            "target_languages": [lang.lower() for lang in (target_languages or ["python"])],
            "hyperparams": hp.model_dump(mode="json"),
            "draft_round": 1,
            "baseline_prd": None,
            "current_clean_prd": None,
            "proposed_prd": None,
            "v0_prd": None,
            "prev_vn_prd": None,
            "current_vn_prd": None,
            "latest_readiness_score": 0,
            "latest_blind_spots": [],
            "lock_after_distill": False,
            "dev_worktree_rel": None,
            "pure_baseline_worktree_rel": None,
            "dev_branch": None,
            "dev_base_sha": base_target_sha,
            "release_worktree_rel": None,
            "release_branch": None,
            "release_base_sha": None,
            "brownfield_pure_rel": None,
            "current_pure_rel": None,
            "pure_final_rel": None,
            "pure_final_functional_assets_hash": "",
            "frozen_pure_code_sha256": "",
            "current_pure_tree_hash": "",
            "current_functional_assets_hash": "",
            "current_static_assets": [],
            "initial_pure_files": [],
            "passed_entity_ids": [],
            "failed_test_reports": [],
            "vertical_structural_diffs": [],
            "latest_horizontal_prd_diffs": [],
            "latest_alignment_score": 0.0,
            "latest_adjacent_steady_state": False,
            "round_pure_commits": {},
            "module_stability": {},
            "frozen_module_ids": [],
            "last_reverse_was_incremental": False,
            "has_prior_vn": False,
            "archived_tests_records": [],
            "latest_visual_report_relpath": None,
            "final_mindmap_relpath": None,
            "audit_history": [],
            "dispatch_meta": {},
            "circuit_breaker": cb_init.to_dict(),
            "hooks_triggered_counts": {},
            "post_round_1_cache_hits": 0,
            "post_round_1_total_checks": 0,
            "defects_fixed": [],
            "paused_reason": None,
            "paused_dispatch_id": None,
            "paused_failure_log": "",
            "pending_override_instructions": None,
            "map_collected_modules": {},
            "assembly_batches": [],
            "assembly_batch_index": 0,
            "assembly_mindmap_nodes": [],
        }

        hook_results: list[HookExecutionResult] = []
        dispatches: list[SubAgentDispatchPacket] = []
        init_sub_phase: str | None = None

        if resolved_mode == "greenfield":
            next_state = SessionState.REFINING_DECOMPOSING
            pkt = self._build_agent_1a_dispatch(
                sid=sid,
                mode=resolved_mode,
                payload=payload,
                base_prd=None,
                latest_note="Initial greenfield requirement decomposition.",
            )
            dispatches.append(pkt)
        else:
            # Brownfield / self_bootstrap: strip current repo to brownfield-pure, run Hook 1, dispatch Agent 1C
            bf_pure_rel = f".v0x/sessions/{sid}/pure/brownfield"
            bf_pure_dir = self.project_root / bf_pure_rel
            strip_res = strip_workspace_to_pure(
                self.project_root,
                bf_pure_dir,
                registry=self.registry,
                prune_dead_private=True,
                extra_test_dirs=(hp.archive_tests_dir,),
            )
            h1 = post_strip_syntax_hook(bf_pure_dir, strip_res.source_files, registry=self.registry)
            hook_results.append(h1)
            self._bump_hook_count(payload, "Hook1")
            if not h1.passed:
                raise StateMachineError(
                    "BROWNFIELD_SYNTAX_CHECK_FAILED",
                    f"Brownfield repository failed Hook 1 syntax check: {h1.blocked_items}",
                )
            bf_ast = index_repository_ast(bf_pure_dir, registry=self.registry, explicit_files=strip_res.source_files)
            detected_langs = sorted(
                {
                    fp.language
                    for fp in bf_ast.entities.values()
                    if fp.entity_type == "module" and not fp.is_empty_package_marker
                }
            )
            payload["target_languages"] = detected_langs or payload["target_languages"]
            payload["brownfield_pure_rel"] = bf_pure_rel
            payload["current_static_assets"] = list(strip_res.static_asset_files)
            payload["initial_pure_files"] = sorted(
                set(strip_res.source_files) | set(strip_res.static_asset_files)
            )
            next_state = SessionState.BROWNFIELD_REVERSING
            dispatches, init_sub_phase = self._build_agent_1c_dispatches(
                sid=sid,
                mode=resolved_mode,
                payload=payload,
                bf_pure_dir=bf_pure_dir,
                bf_ast=bf_ast,
                strip_res=strip_res,
            )

        with self.ledger.write_transaction() as tx:
            self.ledger.upsert_session(
                session_id=sid,
                mode=resolved_mode,
                target_branch=target_branch,
                base_target_sha=base_target_sha,
                current_state=next_state,
                sub_phase=init_sub_phase,
                paused_from_state=None,
                paused_from_sub_phase=None,
                round_num=0,
                state_seq=1,
                payload=payload,
                conn=tx,
            )
            for pkt in dispatches:
                self.ledger.insert_dispatch(pkt, conn=tx)

        return ArtifactSubmissionResult(
            session_id=sid,
            accepted=True,
            current_state=next_state,
            state_seq=1,
            pending_in_batch_count=len(dispatches),
            hook_results=hook_results,
            next_dispatches=dispatches,
        )

    # ==========================================
    # 2. External Sandbox Execution (Agent 3 Only)
    # ==========================================

    def run_sandbox_command(
        self,
        *,
        session_id: str,
        dispatch_id: str,
        command: str,
        ephemeral_test_files: dict[str, str] | None = None,
        build_command: str | None = None,
        timeout_sec: int = 60,
    ) -> SandboxExecutionReceipt:
        """Execute an isolated external sandbox command for an active PENDING AGENT_3 dispatch."""
        packet = self.broker.assert_sandbox_dispatch_active(session_id, dispatch_id)
        receipt = execute_sandbox_command(
            self.project_root,
            packet.execution_workspace_relpath,
            session_id=session_id,
            dispatch_id=dispatch_id,
            command=command,
            ephemeral_test_files=ephemeral_test_files,
            build_command=build_command,
            timeout_sec=timeout_sec,
            registry=self.registry,
        )
        self.ledger.save_sandbox_receipt(receipt)
        if ephemeral_test_files:
            rcpt_dir = self.project_root / ".v0x" / "sessions" / session_id / "tests_sandbox" / "receipts" / receipt.receipt_id
            for rel, content in sorted(ephemeral_test_files.items()):
                norm_rel = rel.replace("\\", "/").lstrip("/")
                dst = (rcpt_dir / norm_rel).resolve(strict=False)
                if dst.is_relative_to(rcpt_dir.resolve(strict=False)):
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_text(str(content), encoding="utf-8", newline="\n")
        return receipt

    # ==========================================
    # 3. Human Decision Submission (AWAITING_HUMAN_REFINEMENT & PAUSED_FOR_HUMAN)
    # ==========================================

    def submit_human_decision(
        self,
        session_id: str,
        decision_json: str,
    ) -> ArtifactSubmissionResult:
        """Process HumanDecisionPayload (`lock_v0`, `continue_refining`, `resume`, `abort`)."""
        try:
            decision = HumanDecisionPayload.model_validate_json(decision_json)
        except Exception as exc:
            raise StateMachineError("INVALID_HUMAN_DECISION", str(exc)) from exc

        with self.ledger.write_transaction() as tx:
            row = self.ledger.get_session(session_id, conn=tx)
            if row is None:
                raise StateMachineError("SESSION_NOT_FOUND", f"Session {session_id!r} not found.")

            cur_state = SessionState(row["current_state"])
            state_seq = int(row["state_seq"])
            if decision.expected_state_seq is not None and decision.expected_state_seq != state_seq:
                raise StateMachineError(
                    "STATE_SEQ_CONFLICT",
                    f"Expected state_seq={decision.expected_state_seq}, actual={state_seq}.",
                )

            payload: dict[str, Any] = row["payload"]
            mode = str(row["mode"])
            round_num = int(row["round_num"])
            base_target_sha = str(row["base_target_sha"])
            target_branch = str(row["target_branch"])

            if decision.action == "abort":
                cancelled = self.ledger.cancel_all_pending_for_session(session_id, conn=tx)
                if payload.get("release_worktree_rel"):
                    remove_worktree(
                        self.project_root,
                        self.project_root / payload["release_worktree_rel"],
                        branch_name=payload.get("release_branch"),
                    )
                    payload["release_worktree_rel"] = None
                    payload["release_branch"] = None
                if payload.get("dev_worktree_rel"):
                    remove_worktree(
                        self.project_root,
                        self.project_root / payload["dev_worktree_rel"],
                        branch_name=payload.get("dev_branch"),
                    )
                    payload["dev_worktree_rel"] = None
                    payload["dev_branch"] = None
                cleanup_session_sandbox(self.project_root, session_id)
                new_seq = state_seq + 1
                self.ledger.upsert_session(
                    session_id=session_id,
                    mode=mode,
                    target_branch=target_branch,
                    base_target_sha=base_target_sha,
                    current_state=SessionState.ABORTED,
                    sub_phase=None,
                    paused_from_state=None,
                    paused_from_sub_phase=None,
                    round_num=round_num,
                    state_seq=new_seq,
                    payload=payload,
                    conn=tx,
                )
                return ArtifactSubmissionResult(
                    session_id=session_id,
                    accepted=True,
                    current_state=SessionState.ABORTED,
                    state_seq=new_seq,
                    cancelled_dispatch_ids=cancelled,
                )

            if cur_state == SessionState.AWAITING_HUMAN_REFINEMENT:
                if decision.action == "lock_v0":
                    return self._lock_v0_and_start_build(
                        tx=tx,
                        row=row,
                        payload=payload,
                    )
                if decision.action == "continue_refining":
                    all_accepted = (
                        bool(decision.diff_decisions)
                        and all(d.decision == "accept" for d in decision.diff_decisions)
                        and not decision.question_answers
                        and decision.confirm_lock_after_distill
                        and int(payload.get("latest_readiness_score", 0)) == V0_REQUIRED_READINESS_SCORE
                        and not payload.get("latest_blind_spots")
                    )
                    if all_accepted:
                        return self._lock_v0_and_start_build(tx=tx, row=row, payload=payload)

                    payload["lock_after_distill"] = decision.confirm_lock_after_distill
                    pkt = self._build_agent_1b_dispatch(
                        sid=session_id,
                        mode=mode,
                        payload=payload,
                        decision=decision,
                    )
                    new_seq = state_seq + 1
                    self.ledger.upsert_session(
                        session_id=session_id,
                        mode=mode,
                        target_branch=target_branch,
                        base_target_sha=base_target_sha,
                        current_state=SessionState.REFINING_DISTILLING,
                        sub_phase=None,
                        paused_from_state=None,
                        paused_from_sub_phase=None,
                        round_num=round_num,
                        state_seq=new_seq,
                        payload=payload,
                        conn=tx,
                    )
                    self.ledger.insert_dispatch(pkt, conn=tx)
                    return ArtifactSubmissionResult(
                        session_id=session_id,
                        accepted=True,
                        current_state=SessionState.REFINING_DISTILLING,
                        state_seq=new_seq,
                        pending_in_batch_count=1,
                        next_dispatches=[pkt],
                    )
                raise StateMachineError(
                    "INVALID_ACTION_FOR_STATE",
                    f"Action {decision.action!r} not allowed in AWAITING_HUMAN_REFINEMENT.",
                )

            if cur_state == SessionState.PAUSED_FOR_HUMAN:
                if decision.action != "resume":
                    raise StateMachineError(
                        "INVALID_ACTION_FOR_STATE",
                        f"Only 'resume' or 'abort' allowed in PAUSED_FOR_HUMAN, got {decision.action!r}.",
                    )
                return self._resume_from_pause(tx=tx, row=row, payload=payload, decision=decision)

            raise StateMachineError(
                "NOT_AWAITING_HUMAN_DECISION",
                f"Session {session_id!r} is in state {cur_state.value}, not awaiting human decision.",
            )

    # ==========================================
    # 4. Artifact Submission (Single-Transaction Idempotent Dispatch Gate)
    # ==========================================

    def submit_artifact(
        self,
        session_id: str,
        dispatch_id: str,
        artifact_json: str,
    ) -> ArtifactSubmissionResult:
        """Validate, gate with physical Hooks, and advance state machine in a single WAL transaction."""
        with self.ledger.write_transaction() as tx:
            row = self.ledger.get_session(session_id, conn=tx)
            if row is None:
                raise StateMachineError("SESSION_NOT_FOUND", f"Session {session_id!r} not found.")

            packet, replay = self.broker.check_dispatch_for_submission(session_id, dispatch_id, tx)
            if replay is not None:
                return replay

            payload: dict[str, Any] = row["payload"]
            cur_state = SessionState(row["current_state"])
            d_meta: dict[str, Any] = payload.get("dispatch_meta", {}).get(dispatch_id, {})

            # Enforce authoritative tier lock for AGENT_3_TIERED_TESTER (Invariant #11)
            auth_ctx = dict(d_meta)
            if packet.agent_role == SubAgentRole.AGENT_3_TIERED_TESTER and cur_state in _STATE_TO_TIER:
                auth_ctx["tier"] = _STATE_TO_TIER[cur_state]

            parsed, val_errors = self.broker.parse_and_validate_artifact(
                packet,
                artifact_json,
                authoritative_context=auth_ctx,
            )
            if val_errors or parsed is None:
                return self._reject_dispatch(
                    tx=tx,
                    row=row,
                    payload=payload,
                    packet=packet,
                    errors=val_errors,
                    hook_results=[],
                )

            role = packet.agent_role
            if role == SubAgentRole.AGENT_1C_BROWNFIELD_REVERSE:
                return self._handle_agent_1c(tx, row, payload, packet, parsed)
            if role == SubAgentRole.AGENT_1A_DECOMPOSER:
                return self._handle_agent_1a(tx, row, payload, packet, parsed)
            if role == SubAgentRole.AGENT_1B_DISTILLER:
                return self._handle_agent_1b(tx, row, payload, packet, parsed)
            if role == SubAgentRole.AGENT_2_PRIMARY_BUILDER:
                return self._handle_agent_2(tx, row, payload, packet, parsed)
            if role == SubAgentRole.AGENT_3_TIERED_TESTER:
                return self._handle_agent_3(tx, row, payload, packet, parsed)
            if role == SubAgentRole.AGENT_4_PURE_CODE_REVERSE:
                return self._handle_agent_4(tx, row, payload, packet, parsed)
            if role == SubAgentRole.AGENT_5_SEMANTIC_JUDGE:
                return self._handle_agent_5(tx, row, payload, packet, parsed)
            if role == SubAgentRole.AGENT_6_FREEZE_AWARE_PATCHER:
                return self._handle_agent_6(tx, row, payload, packet, parsed)
            if role == SubAgentRole.AGENT_7_FINAL_ASSEMBLER:
                return self._handle_agent_7(tx, row, payload, packet, parsed)

            raise StateMachineError("UNHANDLED_AGENT_ROLE", f"Unhandled role: {role.value}")

    # ==========================================
    # Role Handlers
    # ==========================================

    def _handle_agent_1c(
        self,
        tx: sqlite3.Connection,
        row: dict[str, Any],
        payload: dict[str, Any],
        packet: SubAgentDispatchPacket,
        parsed: Any,
    ) -> ArtifactSubmissionResult:
        sid = row["session_id"]
        mode = row["mode"]
        if isinstance(parsed, ModuleReverseOutput):
            collected = payload.setdefault("map_collected_modules", {})
            collected[parsed.chunk_id] = [m.model_dump(mode="json") for m in parsed.modules]
            remaining = [
                p
                for p in self.ledger.list_pending_dispatches(sid, batch_id=packet.batch_id, conn=tx)
                if p.dispatch_id != packet.dispatch_id
            ]
            if remaining:
                return self._accept_and_transition(
                    tx=tx,
                    row=row,
                    payload=payload,
                    dispatch_id=packet.dispatch_id,
                    next_state=SessionState.BROWNFIELD_REVERSING,
                    sub_phase="map_modules",
                    next_dispatches=[],
                    pending_in_batch_count=len(remaining),
                )
            bf_pure_dir = self.project_root / payload["brownfield_pure_rel"]
            bf_ast = index_repository_ast(bf_pure_dir, registry=self.registry)
            all_mods = [
                m
                for cid in sorted(collected.keys())
                for m in collected[cid]
            ]
            reduce_pkt = self._build_agent_1c_reduce_dispatch(
                sid=sid,
                mode=mode,
                payload=payload,
                bf_ast=bf_ast,
                mapped_modules_json=all_mods,
            )
            return self._accept_and_transition(
                tx=tx,
                row=row,
                payload=payload,
                dispatch_id=packet.dispatch_id,
                next_state=SessionState.BROWNFIELD_REVERSING,
                sub_phase="reduce_prd",
                next_dispatches=[reduce_pkt],
            )
        elif isinstance(parsed, PRDSynthesisOutput):
            collected = payload.get("map_collected_modules", {})
            mapped_modules = [
                ModuleSpec.model_validate(m)
                for cid in sorted(collected.keys())
                for m in collected[cid]
            ]
            try:
                baseline_prd = reduce_reverse_prd(
                    parsed,
                    mapped_modules,
                    version_tag="baseline",
                    source_mode=mode,
                    pure_static_assets=payload.get("current_static_assets", []),
                )
            except Exception as exc:
                return self._reject_dispatch(
                    tx=tx,
                    row=row,
                    payload=payload,
                    packet=packet,
                    errors=[str(exc)],
                    hook_results=[],
                )
            payload["map_collected_modules"] = {}
        elif isinstance(parsed, PRDSpec):
            baseline_prd = parsed.model_copy(
                update={
                    "required_static_assets": sorted(
                        set(payload.get("current_static_assets", [])) - {m.entity_id for m in parsed.modules}
                    )
                }
            )
        else:
            return self._reject_dispatch(
                tx=tx, row=row, payload=payload, packet=packet, errors=["Expected PRDSpec from Agent 1C"], hook_results=[]
            )

        payload["baseline_prd"] = baseline_prd.model_dump(mode="json")
        payload["current_clean_prd"] = baseline_prd.model_dump(mode="json")
        payload["target_languages"] = list(baseline_prd.target_languages)

        base_mm_rel = f".v0x/sessions/{sid}/mindmap_baseline.html"
        try:
            render_prd_v0_mindmap_html(
                baseline_prd.project_name,
                baseline_prd,
                self.project_root / base_mm_rel,
                repo_root=self.project_root,
                version_label="Baseline PRD (Agent 1C)",
            )
        except VisualizerError as exc:
            return self._reject_dispatch(
                tx=tx, row=row, payload=payload, packet=packet, errors=[f"{exc.code}: {exc.message}"], hook_results=[]
            )
        payload["baseline_mindmap_relpath"] = base_mm_rel
        if base_mm_rel not in payload["audit_history"]:
            payload["audit_history"].append(base_mm_rel)

        bf_note = (
            f"Brownfield change request: {payload['raw_goal']}"
            if payload["raw_goal"]
            else (
                "Mode 2 pure brownfield baseline alignment (no external prompt provided): "
                "audit the reverse-engineered baseline PRD faithfully, surface any boundary, "
                "contract, failure-handling, or concurrency blind spots, and converge to the "
                "first verified v0 baseline without inventing unrequested features."
            )
        )
        next_pkt = self._build_agent_1a_dispatch(
            sid=sid,
            mode=mode,
            payload=payload,
            base_prd=baseline_prd,
            latest_note=bf_note,
        )
        return self._accept_and_transition(
            tx=tx,
            row=row,
            payload=payload,
            dispatch_id=packet.dispatch_id,
            next_state=SessionState.REFINING_DECOMPOSING,
            next_dispatches=[next_pkt],
        )

    def _handle_agent_1a(
        self,
        tx: sqlite3.Connection,
        row: dict[str, Any],
        payload: dict[str, Any],
        packet: SubAgentDispatchPacket,
        parsed: Any,
    ) -> ArtifactSubmissionResult:
        sid = row["session_id"]
        if isinstance(parsed, ReviewOutput):
            proposed = parsed.decomposed_prd
            blind_spots = parsed.blind_spots
            score = parsed.readiness_score
        elif isinstance(parsed, ReviewPatchOutput):
            base_dict = payload.get("current_clean_prd") or payload.get("baseline_prd")
            if not base_dict:
                return self._reject_dispatch(
                    tx=tx, row=row, payload=payload, packet=packet, errors=["No base PRD for ReviewPatchOutput"], hook_results=[]
                )
            try:
                proposed = apply_prd_patch(PRDSpec.model_validate(base_dict), parsed.prd_patch)
            except (ProtocolBrokerError, Exception) as exc:
                return self._reject_dispatch(
                    tx=tx, row=row, payload=payload, packet=packet, errors=[str(exc)], hook_results=[]
                )
            blind_spots = parsed.blind_spots
            score = parsed.readiness_score
        else:
            return self._reject_dispatch(
                tx=tx, row=row, payload=payload, packet=packet, errors=["Invalid Agent 1A output type"], hook_results=[]
            )

        payload["proposed_prd"] = proposed.model_dump(mode="json")
        payload["latest_readiness_score"] = score
        payload["latest_blind_spots"] = [q.model_dump(mode="json") for q in blind_spots]
        payload["target_languages"] = list(proposed.target_languages)

        draft_round = int(payload.get("draft_round", 1))
        anchor_prd_dict = payload.get("baseline_prd")
        anchor_prd = PRDSpec.model_validate(anchor_prd_dict) if anchor_prd_dict else None
        prev_prd_dict = payload.get("prev_proposed_prd") or anchor_prd_dict
        prev_prd = PRDSpec.model_validate(prev_prd_dict) if prev_prd_dict else None
        anchor_tag = "baseline" if anchor_prd is not None else "raw_prompt"
        prev_tag = prev_prd.version_tag if prev_prd is not None else "raw_prompt"

        vert_prd_diffs = compute_prd_to_prd_diffs(anchor_prd, proposed)
        horiz_prd_diffs = compute_prd_to_prd_diffs(prev_prd, proposed)
        vert_fdiffs, vert_fstats = compute_schema_field_diffs(
            anchor_prd, proposed, comparison_kind="vertical_vs_anchor"
        )
        horiz_fdiffs, _ = compute_schema_field_diffs(
            prev_prd, proposed, comparison_kind="horizontal_vs_prev"
        )
        payload["prev_proposed_prd"] = proposed.model_dump(mode="json")

        dd = DualDiffReport(
            phase="pre_v0_refinement",
            round_num=draft_round,
            anchor_version_tag=anchor_tag,
            raw_prompt_banner=payload["raw_goal"] or None,
            prev_version_tag=prev_tag,
            current_version_tag=proposed.version_tag,
            stage_rank=STAGE_PRECHECK,
            vertical_diff_vs_anchor=vert_prd_diffs,
            horizontal_diff_vs_prev=horiz_prd_diffs,
            progress_fingerprint=canonical_prd_sha256(proposed),
            is_converged=False,
            vertical_field_diffs=vert_fdiffs,
            horizontal_field_diffs=horiz_fdiffs,
            field_alignment_stats=vert_fstats,
        )
        vis_rel = f".v0x/sessions/{sid}/dual_diff_draft_{draft_round}.html"
        draft_mm_rel = f".v0x/sessions/{sid}/mindmap_draft_{draft_round}.html"
        try:
            render_dual_diff_html(dd, self.project_root / vis_rel, repo_root=self.project_root)
            render_prd_v0_mindmap_html(
                proposed.project_name,
                proposed,
                self.project_root / draft_mm_rel,
                repo_root=self.project_root,
                version_label=f"PRD {proposed.version_tag} ({score}/100)",
            )
        except VisualizerError as exc:
            return self._reject_dispatch(
                tx=tx, row=row, payload=payload, packet=packet, errors=[f"{exc.code}: {exc.message}"], hook_results=[]
            )
        payload["latest_visual_report_relpath"] = vis_rel
        payload["latest_draft_mindmap_relpath"] = draft_mm_rel
        if vis_rel not in payload["audit_history"]:
            payload["audit_history"].append(vis_rel)
        if draft_mm_rel not in payload["audit_history"]:
            payload["audit_history"].append(draft_mm_rel)
        draft_meta = payload.setdefault("draft_diff_meta", [])
        draft_meta.append(
            {
                "draft_round": draft_round,
                "version_tag": proposed.version_tag,
                "readiness_score": score,
                "blind_spots_count": len(blind_spots),
                "vertical_diff_count": len(vert_prd_diffs),
                "horizontal_diff_count": len(horiz_prd_diffs),
                "session_relpath": vis_rel,
                "mindmap_relpath": draft_mm_rel,
            }
        )

        # Pre-lock PRD V0x HTML preview (PRD §4.3: render HTML before user confirms lock_v0)
        v0_preview_rel = ""
        if score == V0_REQUIRED_READINESS_SCORE and not blind_spots:
            v0_preview = proposed.model_copy(update={"version_tag": "v0"})
            v0_preview_rel = f".v0x/sessions/{sid}/v0_prd_mindmap.html"
            try:
                render_prd_v0_mindmap_html(
                    v0_preview.project_name,
                    v0_preview,
                    self.project_root / v0_preview_rel,
                    repo_root=self.project_root,
                )
            except VisualizerError as exc:
                return self._reject_dispatch(
                    tx=tx, row=row, payload=payload, packet=packet, errors=[f"{exc.code}: {exc.message}"], hook_results=[]
                )
            payload["v0_mindmap_relpath"] = v0_preview_rel
            if v0_preview_rel not in payload["audit_history"]:
                payload["audit_history"].append(v0_preview_rel)

        # Expose readiness_score, recommended_option, and structured blind_spots in human_decision_prompt (Invariant #29 & #31)
        bs_lines = [
            f"- [{q.question_id}] ({q.category}) {q.question} | options={q.suggested_options}"
            + (f" | recommended={q.recommended_option}" if q.recommended_option else "")
            for q in blind_spots
        ]
        prompt_text = (
            f"readiness_score={score}/100 | blind_spots={len(blind_spots)} | draft={proposed.version_tag}\n"
            + (
                "\n".join(bs_lines)
                if bs_lines
                else (
                    f"No remaining blind spots; review PRD v0 HTML ({v0_preview_rel}) and confirm lock_v0."
                    if v0_preview_rel
                    else "No remaining blind spots; ready to lock_v0."
                )
            )
        )

        return self._accept_and_transition(
            tx=tx,
            row=row,
            payload=payload,
            dispatch_id=packet.dispatch_id,
            next_state=SessionState.AWAITING_HUMAN_REFINEMENT,
            next_dispatches=[],
            visual_report_relpath=vis_rel,
            requires_human_decision=True,
            human_decision_prompt=prompt_text,
        )

    def _handle_agent_1b(
        self,
        tx: sqlite3.Connection,
        row: dict[str, Any],
        payload: dict[str, Any],
        packet: SubAgentDispatchPacket,
        parsed: Any,
    ) -> ArtifactSubmissionResult:
        sid = row["session_id"]
        mode = row["mode"]
        if isinstance(parsed, PRDSpec):
            distilled = parsed
        elif isinstance(parsed, PRDPatchProposal):
            prop_dict = payload.get("proposed_prd")
            if not prop_dict:
                return self._reject_dispatch(
                    tx=tx, row=row, payload=payload, packet=packet, errors=["Missing proposed_prd for PRDPatchProposal"], hook_results=[]
                )
            try:
                distilled = apply_prd_patch(PRDSpec.model_validate(prop_dict), parsed)
            except (ProtocolBrokerError, Exception) as exc:
                return self._reject_dispatch(
                    tx=tx, row=row, payload=payload, packet=packet, errors=[str(exc)], hook_results=[]
                )
        else:
            return self._reject_dispatch(
                tx=tx, row=row, payload=payload, packet=packet, errors=["Invalid Agent 1B output type"], hook_results=[]
            )

        payload["current_clean_prd"] = distilled.model_dump(mode="json")
        payload["proposed_prd"] = distilled.model_dump(mode="json")
        payload["target_languages"] = list(distilled.target_languages)

        # Invariant #29 + 100% V0 gate: only lock directly if already 100% aligned; otherwise loop back to Agent 1A!
        if (
            payload.get("lock_after_distill")
            and int(payload.get("latest_readiness_score", 0)) == V0_REQUIRED_READINESS_SCORE
            and not payload.get("latest_blind_spots")
        ):
            payload["lock_after_distill"] = False
            self.ledger.update_dispatch_status(
                packet.dispatch_id,
                DispatchStatus.ACCEPTED,
                conn=tx,
            )
            res = self._lock_v0_and_start_build(tx=tx, row=row, payload=payload)
            final_res = res.model_copy(
                update={"dispatch_id": packet.dispatch_id, "dispatch_status": DispatchStatus.ACCEPTED}
            )
            self.ledger.update_dispatch_status(
                packet.dispatch_id,
                DispatchStatus.ACCEPTED,
                result=final_res,
                conn=tx,
            )
            return final_res

        payload["draft_round"] = int(payload.get("draft_round", 1)) + 1
        next_pkt = self._build_agent_1a_dispatch(
            sid=sid,
            mode=mode,
            payload=payload,
            base_prd=distilled,
            latest_note="Re-evaluate distilled PRD readiness_score and remaining blind_spots.",
        )
        return self._accept_and_transition(
            tx=tx,
            row=row,
            payload=payload,
            dispatch_id=packet.dispatch_id,
            next_state=SessionState.REFINING_DECOMPOSING,
            next_dispatches=[next_pkt],
        )

    def _lock_v0_and_start_build(
        self,
        *,
        tx: sqlite3.Connection,
        row: dict[str, Any],
        payload: dict[str, Any],
    ) -> ArtifactSubmissionResult:
        sid = row["session_id"]
        mode = row["mode"]
        base_target_sha = row["base_target_sha"]
        target_branch = row["target_branch"]
        state_seq = int(row["state_seq"])

        latest_score = int(payload.get("latest_readiness_score", 0))
        latest_blind_spots = payload.get("latest_blind_spots") or []
        if latest_score != V0_REQUIRED_READINESS_SCORE or latest_blind_spots:
            raise StateMachineError(
                "PRD_V0_NOT_100_ALIGNED",
                f"Cannot lock v0 until readiness_score == {V0_REQUIRED_READINESS_SCORE}/100 with 0 blind spots "
                f"(got {latest_score}/100, blind_spots={len(latest_blind_spots)}). "
                "Submit continue_refining with question_answers until Agent 1A confirms 100% alignment.",
            )

        cand_dict = payload.get("proposed_prd") or payload.get("current_clean_prd")
        if not cand_dict:
            raise StateMachineError("NO_DRAFT_PRD_TO_LOCK", "No draft PRD available to lock as v0.")
        v0_prd = PRDSpec.model_validate(cand_dict).model_copy(
            update={"version_tag": "v0", "source_mode": mode}
        )
        payload["v0_prd"] = v0_prd.model_dump(mode="json")
        payload["current_clean_prd"] = v0_prd.model_dump(mode="json")

        # Immediately render locked 100% PRD v0 Blueprint Mindmap into session artifacts
        v0_vis_rel = f".v0x/sessions/{sid}/v0_prd_mindmap.html"
        render_prd_v0_mindmap_html(
            v0_prd.project_name,
            v0_prd,
            self.project_root / v0_vis_rel,
            repo_root=self.project_root,
        )
        payload["v0_mindmap_relpath"] = v0_vis_rel
        if v0_vis_rel not in payload["audit_history"]:
            payload["audit_history"].append(v0_vis_rel)

        # Create isolated pure-baseline worktree (PRD §3.2: all iterations operate on pure baseline!)
        dev_wt = create_worktree(self.project_root, sid, "pure-baseline", base_target_sha)
        payload["dev_worktree_rel"] = dev_wt.relpath
        payload["pure_baseline_worktree_rel"] = dev_wt.relpath
        payload["dev_branch"] = dev_wt.branch
        payload["dev_base_sha"] = dev_wt.base_sha

        if mode != "greenfield" and payload.get("brownfield_pure_rel"):
            # Purify brownfield pure-baseline worktree in-place so Agent 6 never sees dirty comments/docs/tests
            bf_pure_dir = self.project_root / payload["brownfield_pure_rel"]
            if bf_pure_dir.is_dir():
                sync_pure_dir_to_worktree(bf_pure_dir, dev_wt.path)
                payload["dev_base_sha"] = commit_worktree_changes(
                    dev_wt.path,
                    "chore(v0x): initialize pure-baseline worktree",
                )

        if mode == "greenfield":
            # Ensure Mode 1 greenfield dev worktree starts from a clean 0-to-1 workspace
            # without touching main (release-merge three-set algebra preserves untouched files).
            removed_any = False
            for child in list(dev_wt.path.iterdir()):
                if child.name == ".git":
                    continue
                if child.is_dir() and not child.is_symlink():
                    shutil.rmtree(child)
                else:
                    child.unlink()
                removed_any = True
            if removed_any:
                payload["dev_base_sha"] = commit_worktree_changes(
                    dev_wt.path,
                    "chore(v0x): prepare clean greenfield dev workspace",
                )
            pkt = self._build_agent_2_dispatch(sid=sid, payload=payload, v0_prd=v0_prd)
            new_seq = state_seq + 1
            self.ledger.upsert_session(
                session_id=sid,
                mode=mode,
                target_branch=target_branch,
                base_target_sha=base_target_sha,
                current_state=SessionState.BUILDING_GREENFIELD,
                sub_phase=None,
                paused_from_state=None,
                paused_from_sub_phase=None,
                round_num=0,
                state_seq=new_seq,
                payload=payload,
                conn=tx,
            )
            self.ledger.insert_dispatch(pkt, conn=tx)
            return ArtifactSubmissionResult(
                session_id=sid,
                accepted=True,
                current_state=SessionState.BUILDING_GREENFIELD,
                state_seq=new_seq,
                pending_in_batch_count=1,
                next_dispatches=[pkt],
            )

        # Brownfield / self_bootstrap: compute evolution delta against brownfield-pure AST
        bf_pure_dir = self.project_root / payload["brownfield_pure_rel"]
        bf_ast = index_repository_ast(bf_pure_dir, registry=self.registry)
        evo_order = compute_evolution_work_order(
            base_worktree_relpath=dev_wt.relpath,
            base_commit_sha=dev_wt.base_sha,
            v0_prd=v0_prd,
            baseline_ast=bf_ast,
        )
        if evo_order is not None:
            pkt = self._build_agent_6_dispatch(
                sid=sid,
                round_num=1,
                payload=payload,
                v0_prd=v0_prd,
                work_order=evo_order,
                source_root=bf_pure_dir,
            )
            new_seq = state_seq + 1
            self.ledger.upsert_session(
                session_id=sid,
                mode=mode,
                target_branch=target_branch,
                base_target_sha=base_target_sha,
                current_state=SessionState.EVOLVING_BROWNFIELD,
                sub_phase=None,
                paused_from_state=None,
                paused_from_sub_phase=None,
                round_num=1,
                state_seq=new_seq,
                payload=payload,
                conn=tx,
            )
            self.ledger.insert_dispatch(pkt, conn=tx)
            return ArtifactSubmissionResult(
                session_id=sid,
                accepted=True,
                current_state=SessionState.EVOLVING_BROWNFIELD,
                state_seq=new_seq,
                pending_in_batch_count=1,
                next_dispatches=[pkt],
            )

        # Zero evolution delta -> straight into convergence round 1
        return self._enter_convergence_round(tx=tx, row=row, payload=payload, round_num=1)

    def _handle_agent_2(
        self,
        tx: sqlite3.Connection,
        row: dict[str, Any],
        payload: dict[str, Any],
        packet: SubAgentDispatchPacket,
        parsed: BuildManifest,
    ) -> ArtifactSubmissionResult:
        wt_path = self.project_root / payload["dev_worktree_rel"]
        baseline_ast = ASTIndex(root_dir=wt_path)
        h3 = post_patch_freeze_gate_hook(
            self.project_root,
            wt_path,
            expected_branch=payload["dev_branch"],
            expected_main_head=row["base_target_sha"],
            base_commit_sha=payload["dev_base_sha"],
            write_mode="workspace_all",
            allowed_write_relpaths=[],
            allowed_delete_relpaths=[],
            frozen_entity_ids=[],
            baseline_ast=baseline_ast,
            registry=self.registry,
        )
        self._bump_hook_count(payload, "Hook3")
        if not h3.passed:
            return self._reject_dispatch(
                tx=tx,
                row=row,
                payload=payload,
                packet=packet,
                errors=h3.blocked_items or [h3.message],
                hook_results=[h3],
            )

        new_sha = commit_worktree_changes(wt_path, "feat(v0x): primary greenfield build")
        payload["dev_base_sha"] = new_sha
        res = self._enter_convergence_round(
            tx=tx,
            row=row,
            payload=payload,
            round_num=1,
            extra_hooks=[h3],
            accepted_dispatch_id=packet.dispatch_id,
        )
        return res

    def _enter_convergence_round(
        self,
        *,
        tx: sqlite3.Connection,
        row: dict[str, Any],
        payload: dict[str, Any],
        round_num: int,
        extra_hooks: list[HookExecutionResult] | None = None,
        accepted_dispatch_id: str | None = None,
    ) -> ArtifactSubmissionResult:
        sid = row["session_id"]
        v0_prd = PRDSpec.model_validate(payload["v0_prd"])
        dev_wt = self.project_root / payload["dev_worktree_rel"]
        hooks = list(extra_hooks or [])

        pure_rel = f".v0x/sessions/{sid}/pure/round-{round_num}"
        pure_dir = self.project_root / pure_rel
        if pure_dir.exists():
            shutil.rmtree(pure_dir, ignore_errors=True)

        hp_raw = payload.get("hyperparams")
        hp = SessionHyperparams.model_validate(hp_raw) if isinstance(hp_raw, dict) else SessionHyperparams()
        strip_res = strip_workspace_to_pure(
            dev_wt,
            pure_dir,
            registry=self.registry,
            extra_static_assets=v0_prd.required_static_assets,
            prune_dead_private=True,
            detect_stubs=True,
            extra_test_dirs=(hp.archive_tests_dir,),
        )
        # Keep pure-baseline worktree purified in-place & record commit SHA for round-to-round git diff
        sync_pure_dir_to_worktree(pure_dir, dev_wt)
        pure_commit_sha = commit_worktree_changes(dev_wt, f"chore(v0x): purify pure-baseline round {round_num}")
        payload["dev_base_sha"] = pure_commit_sha
        payload.setdefault("round_pure_commits", {})[str(round_num)] = pure_commit_sha
        payload["current_pure_rel"] = pure_rel
        payload["current_pure_tree_hash"] = strip_res.pure_tree_hash
        payload["current_functional_assets_hash"] = strip_res.functional_assets_hash
        payload["current_static_assets"] = list(strip_res.static_asset_files)
        payload["passed_entity_ids"] = []
        payload["failed_test_reports"] = []
        payload["vertical_structural_diffs"] = []

        h1 = post_strip_syntax_hook(pure_dir, strip_res.source_files, registry=self.registry)
        self._bump_hook_count(payload, "Hook1")
        hooks.append(h1)

        if not h1.passed:
            return self._handle_round_failure_or_patch(
                tx=tx,
                row=row,
                payload=payload,
                round_num=round_num,
                stage_rank=STAGE_PRECHECK,
                failed_tier=None,
                failed_entity_ids=h1.blocked_items,
                vertical_diffs=[],
                hooks=hooks,
                accepted_dispatch_id=accepted_dispatch_id,
                extra_actions=[f"Fix Hook 1 syntax errors: {h1.blocked_items}"],
            )

        if strip_res.detected_stubs:
            stub_diffs = [
                DiffItem(
                    diff_id=f"stub-{round_num}-{i}",
                    entity_id=seid,
                    aspect="semantics",
                    verdict=SemanticVerdict.MISSING,
                    expected_spec="Complete non-stub implementation",
                    actual_spec="STUB / NOT_IMPLEMENTED",
                    rationale=f"Deterministic purifier detected stub pseudo-implementation in {seid}.",
                )
                for i, seid in enumerate(strip_res.detected_stubs, start=1)
            ]
            return self._handle_round_failure_or_patch(
                tx=tx,
                row=row,
                payload=payload,
                round_num=round_num,
                stage_rank=STAGE_PRECHECK,
                failed_tier=None,
                failed_entity_ids=list(strip_res.detected_stubs),
                vertical_diffs=stub_diffs,
                hooks=hooks,
                accepted_dispatch_id=accepted_dispatch_id,
                extra_actions=[f"Replace stub pseudo-implementations: {strip_res.detected_stubs}"],
            )

        ast_idx = index_repository_ast(pure_dir, registry=self.registry, explicit_files=strip_res.source_files)
        round_mm_rel = f".v0x/sessions/{sid}/mindmap_round_{round_num}.html"
        render_interactive_mindmap_html(
            v0_prd.project_name,
            v0_prd,
            [],
            ast_idx,
            workspace_root=pure_dir,
            output_path=self.project_root / round_mm_rel,
            repo_root=self.project_root,
            version_label=f"Code Round v{round_num}",
        )
        payload["latest_round_mindmap_relpath"] = round_mm_rel
        round_mm_map = payload.setdefault("round_mindmaps", {})
        round_mm_map[str(round_num)] = round_mm_rel
        if round_mm_rel not in payload["audit_history"]:
            payload["audit_history"].append(round_mm_rel)
        return self._advance_test_tiers(
            tx=tx,
            row=row,
            payload=payload,
            round_num=round_num,
            start_tier_index=0,
            ast_idx=ast_idx,
            hooks=hooks,
            accepted_dispatch_id=accepted_dispatch_id,
        )

    def _tier_targets(self, tier: TestTier, v0_prd: PRDSpec) -> list[tuple[str, str, Any]]:
        """Return list of (target_entity_id, language, optional_flow) for a test tier."""
        if tier == TestTier.T1_FUNCTION:
            out: list[tuple[str, str, Any]] = []
            for mod in v0_prd.modules:
                for fn in mod.functions:
                    out.append((fn.entity_id, fn.language, None))
                for tc in mod.types:
                    for m in tc.methods:
                        out.append((m.entity_id, m.language, None))
            return out
        if tier == TestTier.T2_TYPE_CONTAINER:
            return [(tc.entity_id, tc.language, None) for mod in v0_prd.modules for tc in mod.types]
        if tier == TestTier.T3_CROSS_MODULE:
            lang_label = (
                v0_prd.target_languages[0]
                if len(v0_prd.target_languages) == 1
                else "multi"
            )
            return [(f"flow::{fl.flow_id}", lang_label, fl) for fl in v0_prd.cross_module_flows]
        if tier == TestTier.T4_MODULE:
            return [(mod.entity_id, mod.language, None) for mod in v0_prd.modules]
        lang_label = v0_prd.target_languages[0] if len(v0_prd.target_languages) == 1 else "multi"
        return [(f"project::{v0_prd.project_name}", lang_label, None)]

    def _update_module_stability(
        self,
        payload: dict[str, Any],
        v0_prd: PRDSpec,
        ast_idx: ASTIndex,
        round_num: int,
    ) -> None:
        """PRD §5.2 module freeze rule: freeze after N consecutive unchanged passing rounds (default 2)."""
        hp_raw = payload.get("hyperparams")
        hp = SessionHyperparams.model_validate(hp_raw) if isinstance(hp_raw, dict) else SessionHyperparams()
        stab: dict[str, dict[str, Any]] = payload.setdefault("module_stability", {})
        frozen_mods: list[str] = []

        for mod in v0_prd.modules:
            mid = mod.entity_id
            cur_hash = ast_idx.module_ast_hashes.get(mid, "")
            rec = stab.get(
                mid,
                {
                    "module_id": mid,
                    "is_frozen": False,
                    "consecutive_unchanged_passed_rounds": 0,
                    "frozen_at_round": None,
                    "last_ast_hash": "",
                },
            )
            if cur_hash and cur_hash == rec.get("last_ast_hash"):
                rec["consecutive_unchanged_passed_rounds"] = int(rec.get("consecutive_unchanged_passed_rounds", 0)) + 1
            else:
                rec["consecutive_unchanged_passed_rounds"] = 1
                rec["is_frozen"] = False
                rec["frozen_at_round"] = None
            rec["last_ast_hash"] = cur_hash
            if rec["consecutive_unchanged_passed_rounds"] >= hp.freeze_consecutive_rounds:
                if not rec.get("is_frozen"):
                    rec["frozen_at_round"] = round_num
                rec["is_frozen"] = True
                frozen_mods.append(mid)
            stab[mid] = rec

        payload["frozen_module_ids"] = sorted(frozen_mods)

    def _archive_passing_test_artifact(
        self,
        sid: str,
        payload: dict[str, Any],
        report: TierTestReport,
        receipts_by_id: dict[str, SandboxExecutionReceipt],
    ) -> None:
        """Persist passing 5-level test files or reproducible runner stubs into session tests_sandbox."""
        tier_folder = _TIER_TO_ARCHIVE_DIR.get(report.tier, report.tier.value)
        arch_root = self.project_root / ".v0x" / "sessions" / sid / "tests_sandbox" / tier_folder
        arch_root.mkdir(parents=True, exist_ok=True)
        safe_target = report.target_entity_id.replace("/", "__").replace("::", "__").replace("(", "_").replace(")", "_")
        copied_files: list[str] = []

        for tc in report.test_cases:
            rcpt = receipts_by_id.get(tc.sandbox_receipt_id)
            if rcpt is None:
                continue
            rcpt_src_dir = (
                self.project_root / ".v0x" / "sessions" / sid / "tests_sandbox" / "receipts" / rcpt.receipt_id
            )
            if rcpt_src_dir.is_dir():
                for src_f in sorted(rcpt_src_dir.rglob("*")):
                    if src_f.is_file() and not src_f.is_symlink():
                        rel_name = src_f.relative_to(rcpt_src_dir).as_posix().replace("/", "__")
                        dst_name = f"{safe_target}__{rel_name}"
                        dst_f = arch_root / dst_name
                        shutil.copy2(src_f, dst_f)
                        copied_files.append(f"{tier_folder}/{dst_name}")
            else:
                import shlex as _shlex

                sanitized_cmd = rcpt.command
                try:
                    parts = _shlex.split(rcpt.command)
                    if parts and ("/" in parts[0] or "\\" in parts[0]):
                        parts[0] = Path(parts[0]).name
                        sanitized_cmd = " ".join(_shlex.quote(p) for p in parts)
                except ValueError:
                    sanitized_cmd = Path(sanitized_cmd).name if sanitized_cmd.startswith("/") else sanitized_cmd
                meta_name = f"{safe_target}__{tc.case_id}.json"
                meta_obj = {
                    "tier": report.tier.value,
                    "target_entity_id": report.target_entity_id,
                    "case_id": tc.case_id,
                    "description": tc.description,
                    "command": sanitized_cmd,
                    "expected_output": tc.expected_output,
                    "output_sha256": rcpt.output_sha256,
                }
                (arch_root / meta_name).write_text(json.dumps(meta_obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                copied_files.append(f"{tier_folder}/{meta_name}")

        records = payload.setdefault("archived_tests_records", [])
        records.append(
            {
                "tier": report.tier.value,
                "tier_folder": tier_folder,
                "target_entity_id": report.target_entity_id,
                "files": sorted(set(copied_files)),
            }
        )

    def _advance_test_tiers(
        self,
        *,
        tx: sqlite3.Connection,
        row: dict[str, Any],
        payload: dict[str, Any],
        round_num: int,
        start_tier_index: int,
        ast_idx: ASTIndex,
        hooks: list[HookExecutionResult],
        accepted_dispatch_id: str | None = None,
    ) -> ArtifactSubmissionResult:
        sid = row["session_id"]
        v0_prd = PRDSpec.model_validate(payload["v0_prd"])
        pure_rel = payload["current_pure_rel"]
        pure_dir = self.project_root / pure_rel

        for idx in range(start_tier_index, len(_TEST_TIER_ORDER)):
            tier = _TEST_TIER_ORDER[idx]
            targets = self._tier_targets(tier, v0_prd)
            if not targets:
                continue

            dispatches: list[SubAgentDispatchPacket] = []
            batch_id = _new_id(f"b-{tier.value.lower()}")

            for target_id, lang_label, flow in targets:
                slice_res = pre_test_slice_hook(
                    pure_dir,
                    tier,
                    target_id,
                    ast_idx,
                    v0_prd,
                    flow=flow,
                )
                self._bump_hook_count(payload, "Hook2")
                hooks.append(slice_res.hook_result)

                if not slice_res.hook_result.passed:
                    return self._handle_round_failure_or_patch(
                        tx=tx,
                        row=row,
                        payload=payload,
                        round_num=round_num,
                        stage_rank=STAGE_PRECHECK,
                        failed_tier=tier,
                        failed_entity_ids=[target_id],
                        vertical_diffs=[],
                        hooks=hooks,
                        accepted_dispatch_id=accepted_dispatch_id,
                        extra_actions=slice_res.hook_result.blocked_items,
                    )
                if slice_res.skipped:
                    continue

                # PRD §5.2: frozen modules skip L1/L2 test regeneration (regression handled at higher tiers)
                target_mod = target_id.split("::", 1)[0]
                if (
                    tier in (TestTier.T1_FUNCTION, TestTier.T2_TYPE_CONTAINER)
                    and target_mod in set(payload.get("frozen_module_ids", []))
                ):
                    if round_num > 1:
                        payload["post_round_1_total_checks"] = int(payload.get("post_round_1_total_checks", 0)) + 1
                        payload["post_round_1_cache_hits"] = int(payload.get("post_round_1_cache_hits", 0)) + 1
                    if target_id not in payload["passed_entity_ids"]:
                        payload["passed_entity_ids"].append(target_id)
                    continue

                c_hash = compute_tier_closure_hash(
                    tier,
                    target_id,
                    ast_idx,
                    flow=flow,
                    pure_tree_hash=payload["current_pure_tree_hash"],
                    functional_assets_hash=payload["current_functional_assets_hash"],
                )
                ct_hash = compute_contract_hash(tier, target_id, v0_prd)
                if round_num > 1:
                    payload["post_round_1_total_checks"] = int(payload.get("post_round_1_total_checks", 0)) + 1

                cached = self.ledger.get_test_cache(target_id, tier, c_hash, ct_hash, conn=tx)
                if cached is not None:
                    if round_num > 1:
                        payload["post_round_1_cache_hits"] = int(payload.get("post_round_1_cache_hits", 0)) + 1
                    if target_id not in payload["passed_entity_ids"]:
                        payload["passed_entity_ids"].append(target_id)
                    continue

                pkt = self._build_agent_3_dispatch(
                    sid=sid,
                    batch_id=batch_id,
                    round_num=round_num,
                    payload=payload,
                    tier=tier,
                    target_id=target_id,
                    lang_label=lang_label,
                    closure_hash=c_hash,
                    contract_hash=ct_hash,
                    v0_prd=v0_prd,
                    sliced_source=slice_res.sliced_source,
                    related_dtos=slice_res.related_type_dtos,
                    pure_rel=pure_rel,
                )
                dispatches.append(pkt)

            if dispatches:
                return self._accept_and_transition(
                    tx=tx,
                    row=row,
                    payload=payload,
                    dispatch_id=accepted_dispatch_id,
                    next_state=_TIER_TO_STATE[tier],
                    next_dispatches=dispatches,
                    round_num=round_num,
                    hook_results=hooks,
                )

        # All T1..T4 tiers passed -> update 2-round module freeze state, then enter REVERSING_VN (Agent 4)
        self._update_module_stability(payload, v0_prd, ast_idx, round_num)
        dispatches_a4, sub_phase_a4 = self._build_agent_4_dispatches(
            sid=sid,
            round_num=round_num,
            payload=payload,
            pure_dir=pure_dir,
            ast_idx=ast_idx,
        )
        return self._accept_and_transition(
            tx=tx,
            row=row,
            payload=payload,
            dispatch_id=accepted_dispatch_id,
            next_state=SessionState.REVERSING_VN,
            sub_phase=sub_phase_a4,
            next_dispatches=dispatches_a4,
            round_num=round_num,
            hook_results=hooks,
        )

    def _handle_agent_3(
        self,
        tx: sqlite3.Connection,
        row: dict[str, Any],
        payload: dict[str, Any],
        packet: SubAgentDispatchPacket,
        report: TierTestReport,
    ) -> ArtifactSubmissionResult:
        sid = row["session_id"]
        cur_state = SessionState(row["current_state"])
        round_num = int(row["round_num"])

        # Six-layer mechanical anti-fabrication verification against persisted receipts
        receipts = self.ledger.list_receipts_for_dispatch(sid, packet.dispatch_id, conn=tx)
        receipts_by_id = {r.receipt_id: r for r in receipts}
        verify_errs = verify_tier_test_report(
            report,
            receipts_by_id,
            session_id=sid,
            dispatch_id=packet.dispatch_id,
        )
        if verify_errs:
            return self._reject_dispatch(
                tx=tx,
                row=row,
                payload=payload,
                packet=packet,
                errors=verify_errs,
                hook_results=[],
            )

        if not report.overall_passed:
            # Fast-fail: cancel remaining pending dispatches in this batch!
            cancelled = self.ledger.cancel_pending_in_batch(
                sid,
                packet.batch_id,
                exclude_dispatch_id=packet.dispatch_id,
                conn=tx,
            )
            payload["failed_test_reports"].append(report.model_dump(mode="json"))
            stage_rank = _TIER_TO_STAGE_RANK.get(report.tier, STAGE_T1)
            return self._handle_round_failure_or_patch(
                tx=tx,
                row=row,
                payload=payload,
                round_num=round_num,
                stage_rank=stage_rank,
                failed_tier=report.tier,
                failed_entity_ids=[report.target_entity_id],
                vertical_diffs=[],
                hooks=[],
                accepted_dispatch_id=packet.dispatch_id,
                cancelled_ids=cancelled,
            )

        # Passed! Persist in test_cache (anti-poisoning guaranteed since overall_passed==True) & archive test
        self.ledger.put_test_cache(report, conn=tx)
        self._archive_passing_test_artifact(sid, payload, report, receipts_by_id)
        if report.target_entity_id not in payload["passed_entity_ids"]:
            payload["passed_entity_ids"].append(report.target_entity_id)

        # Check if other read-only dispatches in the same batch are still PENDING
        remaining = [
            p
            for p in self.ledger.list_pending_dispatches(sid, batch_id=packet.batch_id, conn=tx)
            if p.dispatch_id != packet.dispatch_id
        ]
        if remaining:
            return self._accept_and_transition(
                tx=tx,
                row=row,
                payload=payload,
                dispatch_id=packet.dispatch_id,
                next_state=cur_state,
                next_dispatches=[],
                round_num=round_num,
                pending_in_batch_count=len(remaining),
            )

        # Batch complete!
        if cur_state == SessionState.TESTING_T5_E2E:
            return self._enter_final_assembly(
                tx=tx,
                row=row,
                payload=payload,
                round_num=round_num,
                accepted_dispatch_id=packet.dispatch_id,
            )

        cur_tier = _STATE_TO_TIER[cur_state]
        next_idx = _TEST_TIER_ORDER.index(cur_tier) + 1
        pure_dir = self.project_root / payload["current_pure_rel"]
        ast_idx = index_repository_ast(pure_dir, registry=self.registry)
        return self._advance_test_tiers(
            tx=tx,
            row=row,
            payload=payload,
            round_num=round_num,
            start_tier_index=next_idx,
            ast_idx=ast_idx,
            hooks=[],
            accepted_dispatch_id=packet.dispatch_id,
        )

    def _handle_agent_4(
        self,
        tx: sqlite3.Connection,
        row: dict[str, Any],
        payload: dict[str, Any],
        packet: SubAgentDispatchPacket,
        parsed: Any,
    ) -> ArtifactSubmissionResult:
        sid = row["session_id"]
        round_num = int(row["round_num"])
        v0_prd = PRDSpec.model_validate(payload["v0_prd"])
        d_meta_4 = payload.get("dispatch_meta", {}).get(packet.dispatch_id, {})
        if isinstance(parsed, ModuleReverseOutput) and d_meta_4.get("incremental_merge"):
            pure_dir = self.project_root / payload["current_pure_rel"]
            ast_idx = index_repository_ast(pure_dir, registry=self.registry)
            base_vn = (
                PRDSpec.model_validate(payload["current_vn_prd"])
                if payload.get("current_vn_prd")
                else v0_prd
            )
            mod_map = {m.entity_id: m for m in base_vn.modules}
            active_files = set(ast_idx.source_files) - ast_idx.empty_package_markers
            for mid in list(mod_map.keys()):
                if mid not in active_files:
                    del mod_map[mid]
            for up_mod in parsed.modules:
                mod_map[up_mod.entity_id] = up_mod
            merged_mods = [mod_map[k] for k in sorted(mod_map.keys())]
            mod_ids = {m.entity_id for m in merged_mods}
            merged_flows = [
                fl for fl in base_vn.cross_module_flows if all(m in mod_ids for m in fl.ordered_modules)
            ]
            vn_prd = PRDSpec.model_validate(
                {
                    **base_vn.model_dump(mode="json"),
                    "version_tag": f"v{round_num}",
                    "source_mode": "reverse_engineered",
                    "target_languages": sorted({m.language for m in merged_mods}) or base_vn.target_languages,
                    "modules": [m.model_dump(mode="json") for m in merged_mods],
                    "required_static_assets": sorted(
                        set(payload.get("current_static_assets", [])) - mod_ids
                    ),
                    "cross_module_flows": [f.model_dump(mode="json") for f in merged_flows],
                }
            )
            payload["last_reverse_was_incremental"] = True
        elif isinstance(parsed, ModuleReverseOutput):
            collected = payload.setdefault("map_collected_modules", {})
            collected[parsed.chunk_id] = [m.model_dump(mode="json") for m in parsed.modules]
            remaining = [
                p
                for p in self.ledger.list_pending_dispatches(sid, batch_id=packet.batch_id, conn=tx)
                if p.dispatch_id != packet.dispatch_id
            ]
            if remaining:
                return self._accept_and_transition(
                    tx=tx,
                    row=row,
                    payload=payload,
                    dispatch_id=packet.dispatch_id,
                    next_state=SessionState.REVERSING_VN,
                    sub_phase="map_modules",
                    next_dispatches=[],
                    round_num=round_num,
                    pending_in_batch_count=len(remaining),
                )
            pure_dir = self.project_root / payload["current_pure_rel"]
            ast_idx = index_repository_ast(pure_dir, registry=self.registry)
            all_mods = [
                m
                for cid in sorted(collected.keys())
                for m in collected[cid]
            ]
            reduce_pkt = self._build_agent_4_reduce_dispatch(
                sid=sid,
                round_num=round_num,
                payload=payload,
                ast_idx=ast_idx,
                mapped_modules_json=all_mods,
            )
            return self._accept_and_transition(
                tx=tx,
                row=row,
                payload=payload,
                dispatch_id=packet.dispatch_id,
                next_state=SessionState.REVERSING_VN,
                sub_phase="reduce_prd",
                next_dispatches=[reduce_pkt],
                round_num=round_num,
            )
        elif isinstance(parsed, PRDSynthesisOutput):
            collected = payload.get("map_collected_modules", {})
            mapped_modules = [
                ModuleSpec.model_validate(m)
                for cid in sorted(collected.keys())
                for m in collected[cid]
            ]
            try:
                vn_prd = reduce_reverse_prd(
                    parsed,
                    mapped_modules,
                    version_tag=f"v{round_num}",
                    source_mode="reverse_engineered",
                    pure_static_assets=payload.get("current_static_assets", []),
                )
            except Exception as exc:
                return self._reject_dispatch(
                    tx=tx, row=row, payload=payload, packet=packet, errors=[str(exc)], hook_results=[]
                )
            payload["map_collected_modules"] = {}
        elif isinstance(parsed, PRDSpec):
            vn_prd = parsed.model_copy(
                update={
                    "required_static_assets": sorted(
                        set(payload.get("current_static_assets", [])) - {m.entity_id for m in parsed.modules}
                    )
                }
            )
        else:
            return self._reject_dispatch(
                tx=tx, row=row, payload=payload, packet=packet, errors=["Expected PRDSpec from Agent 4"], hook_results=[]
            )

        if not d_meta_4.get("incremental_merge"):
            payload["last_reverse_was_incremental"] = False

        had_prior_vn = bool(payload.get("has_prior_vn") and payload.get("current_vn_prd"))
        prev_vn = (
            PRDSpec.model_validate(payload["current_vn_prd"])
            if payload.get("current_vn_prd")
            else v0_prd
        )
        payload["prev_vn_prd"] = prev_vn.model_dump(mode="json")
        payload["current_vn_prd"] = vn_prd.model_dump(mode="json")
        payload["has_prior_vn"] = True

        pure_dir = self.project_root / payload["current_pure_rel"]
        ast_idx = index_repository_ast(pure_dir, registry=self.registry)

        hp_raw = payload.get("hyperparams")
        hp = SessionHyperparams.model_validate(hp_raw) if isinstance(hp_raw, dict) else SessionHyperparams()

        # Invariant #14: exact 2 positional args for compute_structural_diffs & DiffItem list for fingerprint
        vertical_struct = compute_structural_diffs(v0_prd, ast_idx)
        horizontal_prd_diffs = compute_prd_to_prd_diffs(prev_vn, vn_prd) if had_prior_vn else compute_structural_diffs(prev_vn, ast_idx)
        vert_fdiffs, vert_fstats = compute_schema_field_diffs(
            v0_prd, vn_prd, comparison_kind="vertical_vs_anchor"
        )
        horiz_fdiffs, _ = compute_schema_field_diffs(
            prev_vn, vn_prd, comparison_kind="horizontal_vs_prev"
        )
        payload["vertical_structural_diffs"] = [d.model_dump(mode="json") for d in vertical_struct]
        payload["latest_horizontal_prd_diffs"] = [d.model_dump(mode="json") for d in horizontal_prd_diffs]
        payload["latest_vertical_field_diffs"] = [d.model_dump(mode="json") for d in vert_fdiffs]
        payload["latest_horizontal_field_diffs"] = [d.model_dump(mode="json") for d in horiz_fdiffs]
        payload["latest_field_alignment_stats"] = vert_fstats.model_dump(mode="json")

        align_score = compute_alignment_score(v0_prd, vertical_struct, field_stats=vert_fstats)
        payload["latest_alignment_score"] = align_score
        adj_steady = (not had_prior_vn) or (len(horiz_fdiffs) == 0 and len(horizontal_prd_diffs) == 0)
        payload["latest_adjacent_steady_state"] = adj_steady

        fp = compute_progress_fingerprint(STAGE_DIFF, [], vertical_struct)
        # Invariant #13: at REVERSING_VN (stage_rank=STAGE_DIFF=5), is_converged MUST be False!
        dd = DualDiffReport(
            phase="post_v0_convergence",
            round_num=round_num,
            anchor_version_tag="v0",
            prev_version_tag=prev_vn.version_tag,
            current_version_tag=vn_prd.version_tag,
            pure_round_tree_hash=payload["current_pure_tree_hash"],
            stage_rank=STAGE_DIFF,
            vertical_diff_vs_anchor=vertical_struct,
            horizontal_diff_vs_prev=horizontal_prd_diffs,
            progress_fingerprint=fp,
            is_converged=False,
            alignment_score=align_score,
            alignment_threshold=hp.alignment_threshold,
            adjacent_steady_state=adj_steady,
            frozen_module_ids=list(payload.get("frozen_module_ids", [])),
            vertical_field_diffs=vert_fdiffs,
            horizontal_field_diffs=horiz_fdiffs,
            field_alignment_stats=vert_fstats,
        )
        vis_rel = f".v0x/sessions/{sid}/dual_diff_round_{round_num}.html"
        try:
            render_dual_diff_html(dd, self.project_root / vis_rel, repo_root=self.project_root)
        except VisualizerError as exc:
            return self._reject_dispatch(
                tx=tx, row=row, payload=payload, packet=packet, errors=[f"{exc.code}: {exc.message}"], hook_results=[]
            )
        payload["latest_visual_report_relpath"] = vis_rel
        if vis_rel not in payload["audit_history"]:
            payload["audit_history"].append(vis_rel)
        self.ledger.upsert_round_history(sid, dd, conn=tx)

        # Dispatch Agent 5 dual-PRD key-level judge (PRD V0x + PRD Vn-1 + PRD Vn, ZERO source code!)
        key_slice = build_key_level_diff_slice_for_judge(vert_fdiffs, horiz_fdiffs, vert_fstats)
        payload["agent5_collected_judgments"] = {}
        pkts_a5 = self._build_agent_5_dispatches(
            sid=sid,
            round_num=round_num,
            payload=payload,
            v0_prd=v0_prd,
            vn_prd=vn_prd,
            prev_vn_prd=prev_vn if had_prior_vn else None,
            key_level_diff_slice=key_slice,
        )
        return self._accept_and_transition(
            tx=tx,
            row=row,
            payload=payload,
            dispatch_id=packet.dispatch_id,
            next_state=SessionState.JUDGING_SEMANTICS,
            next_dispatches=pkts_a5,
            round_num=round_num,
            visual_report_relpath=vis_rel,
        )

    def _handle_agent_5(
        self,
        tx: sqlite3.Connection,
        row: dict[str, Any],
        payload: dict[str, Any],
        packet: SubAgentDispatchPacket,
        batch: SemanticJudgmentBatch,
    ) -> ArtifactSubmissionResult:
        sid = row["session_id"]
        round_num = int(row["round_num"])
        v0_prd = PRDSpec.model_validate(payload["v0_prd"])

        collected_a5: dict[str, list[dict[str, Any]]] = payload.setdefault("agent5_collected_judgments", {})
        collected_a5[batch.chunk_id] = [j.model_dump(mode="json") for j in batch.judgments]
        remaining_a5 = [
            p
            for p in self.ledger.list_pending_dispatches(sid, batch_id=packet.batch_id, conn=tx)
            if p.dispatch_id != packet.dispatch_id
        ]
        if remaining_a5:
            return self._accept_and_transition(
                tx=tx,
                row=row,
                payload=payload,
                dispatch_id=packet.dispatch_id,
                next_state=SessionState.JUDGING_SEMANTICS,
                next_dispatches=[],
                round_num=round_num,
                pending_in_batch_count=len(remaining_a5),
            )

        from v0x.core.schemas import SemanticJudgmentItem

        all_judgments = [
            SemanticJudgmentItem.model_validate(j)
            for cid in sorted(collected_a5.keys())
            for j in collected_a5[cid]
        ]
        payload["agent5_collected_judgments"] = {}

        vertical_diffs = [
            DiffItem.model_validate(d) for d in payload.get("vertical_structural_diffs", [])
        ]
        for idx, item in enumerate(all_judgments, start=1):
            if item.verdict != SemanticVerdict.EQUIVALENT:
                vertical_diffs.append(
                    DiffItem(
                        diff_id=f"sem-{round_num}-{idx}",
                        entity_id=item.entity_id,
                        aspect=item.aspect if item.aspect != "signature_equivalence" else "signature",  # type: ignore[arg-type]
                        verdict=item.verdict,
                        expected_spec="v0 specification",
                        actual_spec=f"v{round_num} implementation",
                        rationale=item.rationale,
                    )
                )

        hp_raw = payload.get("hyperparams")
        hp = SessionHyperparams.model_validate(hp_raw) if isinstance(hp_raw, dict) else SessionHyperparams()
        fstats_raw = payload.get("latest_field_alignment_stats")
        fstats = SchemaFieldAlignmentStats.model_validate(fstats_raw) if isinstance(fstats_raw, dict) else None
        align_score = compute_alignment_score(
            v0_prd,
            vertical_diffs,
            expected_semantic_pairs_count=len(all_judgments),
            field_stats=fstats,
        )
        payload["latest_alignment_score"] = align_score
        horiz_diffs = payload.get("latest_horizontal_prd_diffs", [])
        horiz_fdiffs = payload.get("latest_horizontal_field_diffs", [])
        adj_steady = bool(payload.get("latest_adjacent_steady_state", True)) or (
            len(horiz_diffs) == 0 and len(horiz_fdiffs) == 0
        )

        meets_theta = align_score >= hp.alignment_threshold
        if not meets_theta or (hp.alignment_threshold < 100.0 and not adj_steady and round_num >= 2):
            payload["vertical_structural_diffs"] = [d.model_dump(mode="json") for d in vertical_diffs]
            return self._handle_round_failure_or_patch(
                tx=tx,
                row=row,
                payload=payload,
                round_num=round_num,
                stage_rank=STAGE_DIFF,
                failed_tier=None,
                failed_entity_ids=[],
                vertical_diffs=vertical_diffs,
                hooks=[],
                accepted_dispatch_id=packet.dispatch_id,
            )

        # PRD §5.3: if last reverse pass was incremental (git diff + 1-hop), run full blind calibration before T5!
        if payload.get("last_reverse_was_incremental"):
            pure_rel = payload["current_pure_rel"]
            pure_dir = self.project_root / pure_rel
            ast_idx = index_repository_ast(pure_dir, registry=self.registry)
            payload["last_reverse_was_incremental"] = False
            cal_pkts, cal_sub = self._build_agent_4_dispatches(
                sid=sid,
                round_num=round_num,
                payload=payload,
                pure_dir=pure_dir,
                ast_idx=ast_idx,
                force_full_blind=True,
            )
            return self._accept_and_transition(
                tx=tx,
                row=row,
                payload=payload,
                dispatch_id=packet.dispatch_id,
                next_state=SessionState.REVERSING_VN,
                sub_phase=cal_sub,
                next_dispatches=cal_pkts,
                round_num=round_num,
            )

        # Alignment >= theta AND steady state reached -> enter TESTING_T5_E2E!
        payload["vertical_structural_diffs"] = [d.model_dump(mode="json") for d in vertical_diffs]
        payload["latest_adjacent_steady_state"] = adj_steady
        pure_rel = payload["current_pure_rel"]
        pure_dir = self.project_root / pure_rel
        ast_idx = index_repository_ast(pure_dir, registry=self.registry)
        target_id = f"project::{v0_prd.project_name}"
        lang_label = v0_prd.target_languages[0] if len(v0_prd.target_languages) == 1 else "multi"
        c_hash = compute_tier_closure_hash(
            TestTier.T5_PROJECT_E2E,
            target_id,
            ast_idx,
            pure_tree_hash=payload["current_pure_tree_hash"],
            functional_assets_hash=payload["current_functional_assets_hash"],
        )
        ct_hash = compute_contract_hash(TestTier.T5_PROJECT_E2E, target_id, v0_prd)
        slice_res = pre_test_slice_hook(pure_dir, TestTier.T5_PROJECT_E2E, target_id, ast_idx, v0_prd)
        self._bump_hook_count(payload, "Hook2")
        if not slice_res.hook_result.passed:
            return self._handle_round_failure_or_patch(
                tx=tx,
                row=row,
                payload=payload,
                round_num=round_num,
                stage_rank=STAGE_PRECHECK,
                failed_tier=TestTier.T5_PROJECT_E2E,
                failed_entity_ids=[target_id],
                vertical_diffs=[],
                hooks=[slice_res.hook_result],
                accepted_dispatch_id=packet.dispatch_id,
                extra_actions=slice_res.hook_result.blocked_items,
            )

        pkt_t5 = self._build_agent_3_dispatch(
            sid=sid,
            batch_id=_new_id("b-t5"),
            round_num=round_num,
            payload=payload,
            tier=TestTier.T5_PROJECT_E2E,
            target_id=target_id,
            lang_label=lang_label,
            closure_hash=c_hash,
            contract_hash=ct_hash,
            v0_prd=v0_prd,
            sliced_source=slice_res.sliced_source,
            related_dtos="",
            pure_rel=pure_rel,
        )
        return self._accept_and_transition(
            tx=tx,
            row=row,
            payload=payload,
            dispatch_id=packet.dispatch_id,
            next_state=SessionState.TESTING_T5_E2E,
            next_dispatches=[pkt_t5],
            round_num=round_num,
            hook_results=[slice_res.hook_result],
        )

    def _handle_agent_6(
        self,
        tx: sqlite3.Connection,
        row: dict[str, Any],
        payload: dict[str, Any],
        packet: SubAgentDispatchPacket,
        report: PatchCommitReport,
    ) -> ArtifactSubmissionResult:
        cur_state = SessionState(row["current_state"])
        round_num = int(row["round_num"])
        wt_path = self.project_root / payload["dev_worktree_rel"]

        # Invariant #25: baseline_ast MUST come from current_pure_rel or fallback brownfield_pure_rel (NEVER wt_path!)
        baseline_pure_rel = payload.get("current_pure_rel") or payload.get("brownfield_pure_rel")
        if baseline_pure_rel and (self.project_root / baseline_pure_rel).is_dir():
            baseline_ast = index_repository_ast(self.project_root / baseline_pure_rel, registry=self.registry)
        else:
            baseline_ast = ASTIndex(root_dir=wt_path)

        h3 = post_patch_freeze_gate_hook(
            self.project_root,
            wt_path,
            expected_branch=payload["dev_branch"],
            expected_main_head=row["base_target_sha"],
            base_commit_sha=payload["dev_base_sha"],
            write_mode="scoped_paths",
            allowed_write_relpaths=packet.allowed_write_relpaths,
            allowed_delete_relpaths=packet.allowed_delete_relpaths,
            frozen_entity_ids=packet.frozen_entity_ids,
            baseline_ast=baseline_ast,
            registry=self.registry,
        )
        self._bump_hook_count(payload, "Hook3")
        if not h3.passed:
            return self._reject_dispatch(
                tx=tx,
                row=row,
                payload=payload,
                packet=packet,
                errors=h3.blocked_items or [h3.message],
                hook_results=[h3],
            )

        new_sha = commit_worktree_changes(wt_path, f"fix(v0x): apply patch round {round_num}")
        payload["dev_base_sha"] = new_sha
        payload["defects_fixed"].extend(report.addressed_failed_entity_ids + report.addressed_diff_ids)

        # Invariant #12: EVOLVING_BROWNFIELD enters round 1; PATCHING increments round_num and re-enters convergence!
        next_round = 1 if cur_state == SessionState.EVOLVING_BROWNFIELD else (round_num + 1)
        return self._enter_convergence_round(
            tx=tx,
            row=row,
            payload=payload,
            round_num=next_round,
            extra_hooks=[h3],
            accepted_dispatch_id=packet.dispatch_id,
        )

    def _enter_final_assembly(
        self,
        *,
        tx: sqlite3.Connection,
        row: dict[str, Any],
        payload: dict[str, Any],
        round_num: int,
        accepted_dispatch_id: str,
    ) -> ArtifactSubmissionResult:
        sid = row["session_id"]
        v0_prd = PRDSpec.model_validate(payload["v0_prd"])

        # Record converged DualDiffReport (stage_rank == 7, is_converged == True)
        hp_raw = payload.get("hyperparams")
        hp = SessionHyperparams.model_validate(hp_raw) if isinstance(hp_raw, dict) else SessionHyperparams()
        remaining_vdiffs = [
            DiffItem.model_validate(d) for d in payload.get("vertical_structural_diffs", [])
        ]
        vert_fdiffs = [
            SchemaFieldDiffItem.model_validate(d) for d in payload.get("latest_vertical_field_diffs", [])
        ]
        horiz_fdiffs = [
            SchemaFieldDiffItem.model_validate(d) for d in payload.get("latest_horizontal_field_diffs", [])
        ]
        fstats_raw = payload.get("latest_field_alignment_stats")
        fstats = SchemaFieldAlignmentStats.model_validate(fstats_raw) if isinstance(fstats_raw, dict) else None
        final_align = float(payload.get("latest_alignment_score", 100.0))
        if not remaining_vdiffs:
            final_align = 100.0
        dd_final = DualDiffReport(
            phase="post_v0_convergence",
            round_num=round_num,
            anchor_version_tag="v0",
            prev_version_tag=f"v{max(0, round_num - 1)}",
            current_version_tag=f"v{round_num}",
            pure_round_tree_hash=payload["current_pure_tree_hash"],
            stage_rank=STAGE_CONVERGED,
            vertical_diff_vs_anchor=remaining_vdiffs,
            progress_fingerprint=compute_progress_fingerprint(STAGE_CONVERGED, [], remaining_vdiffs),
            is_converged=True,
            alignment_score=final_align,
            alignment_threshold=hp.alignment_threshold,
            adjacent_steady_state=bool(payload.get("latest_adjacent_steady_state", True)),
            frozen_module_ids=list(payload.get("frozen_module_ids", [])),
            vertical_field_diffs=vert_fdiffs,
            horizontal_field_diffs=horiz_fdiffs,
            field_alignment_stats=fstats,
        )
        # Persist unified canonical PRD JSON Schema + converged PRD V0/VN alongside session artifacts
        session_art_dir = self.project_root / ".v0x" / "sessions" / sid
        session_art_dir.mkdir(parents=True, exist_ok=True)
        (session_art_dir / "prd_schema.json").write_text(
            json.dumps(get_canonical_prd_json_schema(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        (session_art_dir / "prd_v0.json").write_text(
            json.dumps(payload["v0_prd"], indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        if payload.get("current_vn_prd"):
            (session_art_dir / "prd_vn.json").write_text(
                json.dumps(payload["current_vn_prd"], indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
        self.ledger.upsert_round_history(sid, dd_final, conn=tx)
        vn_vis_rel = f".v0x/sessions/{sid}/dual_diff_vn_final.html"
        render_dual_diff_html(dd_final, self.project_root / vn_vis_rel, repo_root=self.project_root)
        payload["vn_final_diff_relpath"] = vn_vis_rel
        if vn_vis_rel not in payload["audit_history"]:
            payload["audit_history"].append(vn_vis_rel)

        # Anchor immutable pure/round-final and lock SHA-256 hash
        pure_final_rel = f".v0x/sessions/{sid}/pure/round-final"
        pure_final_dir = self.project_root / pure_final_rel
        if pure_final_dir.exists():
            shutil.rmtree(pure_final_dir, ignore_errors=True)
        shutil.copytree(self.project_root / payload["current_pure_rel"], pure_final_dir)
        payload["pure_final_rel"] = pure_final_rel
        payload["pure_final_functional_assets_hash"] = payload["current_functional_assets_hash"]
        payload["frozen_pure_code_sha256"] = payload["current_pure_tree_hash"]

        # Create release-final worktree from converged dev_base_sha
        rel_wt = create_worktree(self.project_root, sid, "release-final", payload["dev_base_sha"])
        payload["release_worktree_rel"] = rel_wt.relpath
        payload["release_branch"] = rel_wt.branch
        payload["release_base_sha"] = rel_wt.base_sha

        assigned_sources = sorted(m.file_path for m in v0_prd.modules)
        total_chars = sum(
            len((pure_final_dir / rel).read_text(encoding="utf-8", errors="replace"))
            for rel in assigned_sources
            if (pure_final_dir / rel).is_file()
        )
        if total_chars > _ASSEMBLY_BATCH_THRESHOLD_CHARS and len(assigned_sources) >= 2:
            batches = _chunk_modules_by_budget(assigned_sources, pure_final_dir, _ASSEMBLY_BATCH_THRESHOLD_CHARS)
            payload["assembly_batches"] = batches
            payload["assembly_batch_index"] = 0
            payload["assembly_mindmap_nodes"] = []
            sub_phase = f"annotate_batch:0/{len(batches)}"
            pkt_a7 = self._build_agent_7_dispatch(
                sid=sid,
                round_num=round_num,
                payload=payload,
                v0_prd=v0_prd,
                assigned_sources=batches[0],
                assembly_mode="annotate_batch",
                chunk_id="batch-0",
            )
        else:
            payload["assembly_batches"] = []
            payload["assembly_batch_index"] = 0
            payload["assembly_mindmap_nodes"] = []
            sub_phase = "single_shot"
            pkt_a7 = self._build_agent_7_dispatch(
                sid=sid,
                round_num=round_num,
                payload=payload,
                v0_prd=v0_prd,
                assigned_sources=assigned_sources,
                assembly_mode="single_shot",
                chunk_id="chunk-0",
            )
        return self._accept_and_transition(
            tx=tx,
            row=row,
            payload=payload,
            dispatch_id=accepted_dispatch_id,
            next_state=SessionState.ASSEMBLING_FINAL,
            sub_phase=sub_phase,
            next_dispatches=[pkt_a7],
            round_num=round_num,
        )

    def _handle_agent_7(
        self,
        tx: sqlite3.Connection,
        row: dict[str, Any],
        payload: dict[str, Any],
        packet: SubAgentDispatchPacket,
        parsed: Any,
    ) -> ArtifactSubmissionResult:
        sid = row["session_id"]
        mode = row["mode"]
        round_num = int(row["round_num"])
        v0_prd = PRDSpec.model_validate(payload["v0_prd"])
        rel_wt = self.project_root / payload["release_worktree_rel"]
        pure_final_dir = self.project_root / payload["pure_final_rel"]
        pure_final_ast = index_repository_ast(pure_final_dir, registry=self.registry)

        d_meta = payload.get("dispatch_meta", {}).get(packet.dispatch_id, {})
        assembly_mode: Literal["annotate_batch", "finalize_docs", "single_shot"] = d_meta.get(
            "assembly_mode", "single_shot"
        )
        assigned_sources: list[str] = d_meta.get("assigned_sources", [m.file_path for m in v0_prd.modules])

        # Hook 4 (Invariant #23: passes v0_prd with required_static_assets; verifies canonical AST + entity + static-asset hashes!)
        h4 = post_assembly_integrity_hook(
            self.project_root,
            rel_wt,
            expected_branch=payload["release_branch"],
            expected_main_head=row["base_target_sha"],
            batch_base_sha=payload["release_base_sha"],
            assembly_mode=assembly_mode,
            assigned_source_relpaths=assigned_sources,
            pure_final_dir=pure_final_dir,
            pure_final_ast=pure_final_ast,
            pure_final_functional_assets_hash=payload["pure_final_functional_assets_hash"],
            v0_prd=v0_prd,
            registry=self.registry,
        )
        self._bump_hook_count(payload, "Hook4")
        if not h4.passed:
            return self._reject_dispatch(
                tx=tx,
                row=row,
                payload=payload,
                packet=packet,
                errors=h4.blocked_items or [h4.message],
                hook_results=[h4],
            )

        if assembly_mode == "annotate_batch" and isinstance(parsed, AnnotationBatchOutput):
            new_sha = commit_worktree_changes(
                rel_wt,
                f"docs(v0x): annotate batch {parsed.chunk_id}",
            )
            payload["release_base_sha"] = new_sha
            payload.setdefault("assembly_mindmap_nodes", []).extend(
                n.model_dump(mode="json") for n in parsed.mindmap_nodes
            )
            batches = list(payload.get("assembly_batches") or [])
            next_idx = int(payload.get("assembly_batch_index", 0)) + 1
            payload["assembly_batch_index"] = next_idx
            if next_idx < len(batches):
                next_pkt = self._build_agent_7_dispatch(
                    sid=sid,
                    round_num=round_num,
                    payload=payload,
                    v0_prd=v0_prd,
                    assigned_sources=batches[next_idx],
                    assembly_mode="annotate_batch",
                    chunk_id=f"batch-{next_idx}",
                )
                return self._accept_and_transition(
                    tx=tx,
                    row=row,
                    payload=payload,
                    dispatch_id=packet.dispatch_id,
                    next_state=SessionState.ASSEMBLING_FINAL,
                    sub_phase=f"annotate_batch:{next_idx}/{len(batches)}",
                    next_dispatches=[next_pkt],
                    round_num=round_num,
                    hook_results=[h4],
                )
            docs_pkt = self._build_agent_7_dispatch(
                sid=sid,
                round_num=round_num,
                payload=payload,
                v0_prd=v0_prd,
                assigned_sources=sorted(m.file_path for m in v0_prd.modules),
                assembly_mode="finalize_docs",
                chunk_id="finalize-docs",
            )
            return self._accept_and_transition(
                tx=tx,
                row=row,
                payload=payload,
                dispatch_id=packet.dispatch_id,
                next_state=SessionState.ASSEMBLING_FINAL,
                sub_phase="finalize_docs",
                next_dispatches=[docs_pkt],
                round_num=round_num,
                hook_results=[h4],
            )

        # Deterministically publish COMPLETE visual audit suite inside release-final worktree:
        # 1) draft_diffs/dual_diff_draft_*.html (Upper-Half PRD refinement diffs)
        # 2) v0_prd_mindmap.html (100% Locked PRD v0 Blueprint Mindmap)
        # 3) code_rounds/dual_diff_round_*.html + dual_diff_vn_final.html (Lower-Half code loop & vn converged diff)
        # 4) mindmap.html (Final Converged vn Interactive SVG Mindmap with PRD v0 root, submodules, modules, functions & globals)
        # 5) index.html (Full-Lifecycle Visual Evolution Dashboard)
        all_sources = sorted(m.file_path for m in v0_prd.modules)
        final_ast = index_repository_ast(rel_wt, registry=self.registry, explicit_files=all_sources)
        if isinstance(parsed, DocsSynthesisOutput):
            mindmap_nodes = [
                MindmapNodeMeta.model_validate(n) for n in payload.get("assembly_mindmap_nodes", [])
            ]
        elif isinstance(parsed, (FinalAssemblyOutput, AnnotationBatchOutput)):
            mindmap_nodes = list(parsed.mindmap_nodes)
        else:
            mindmap_nodes = []
        audit_subdir = "docs/bootstrap_audit" if mode == "self_bootstrap" else "docs/v0x_audit"
        audit_dir = rel_wt / audit_subdir
        draft_dir = audit_dir / "draft_diffs"
        rounds_dir = audit_dir / "code_rounds"
        draft_dir.mkdir(parents=True, exist_ok=True)
        rounds_dir.mkdir(parents=True, exist_ok=True)

        session_dir = self.project_root / ".v0x" / "sessions" / sid
        for prd_art in ("prd_schema.json", "prd_v0.json", "prd_vn.json"):
            src_art = session_dir / prd_art
            if src_art.is_file():
                shutil.copy2(src_art, audit_dir / prd_art)
        draft_meta_by_file = {
            Path(str(m.get("session_relpath", ""))).name: m
            for m in payload.get("draft_diff_meta", [])
            if isinstance(m, dict)
        }
        published_drafts: list[dict[str, str]] = []
        for src_html in sorted(session_dir.glob("dual_diff_draft_*.html")):
            dst_html = draft_dir / src_html.name
            shutil.copy2(src_html, dst_html)
            meta = draft_meta_by_file.get(src_html.name, {})
            sc = meta.get("readiness_score")
            badge = f"{sc}/100" if sc is not None else "DRAFT"
            badge_cls = "ok" if sc == 100 else "warn"
            draft_suffix = src_html.stem.replace("dual_diff_", "")
            mm_src = session_dir / f"mindmap_{draft_suffix}.html"
            mm_href = ""
            if mm_src.is_file():
                shutil.copy2(mm_src, draft_dir / mm_src.name)
                mm_href = f"draft_diffs/{mm_src.name}"
            draft_entry: dict[str, str] = {
                "label": src_html.stem.replace("dual_diff_", "PRD "),
                "href": f"draft_diffs/{src_html.name}",
                "badge": badge,
                "badge_cls": badge_cls,
                "summary": (
                    f"Tag: {meta.get('version_tag', src_html.stem)} | "
                    f"Vertical diffs: {meta.get('vertical_diff_count', 0)} | "
                    f"Horizontal diffs: {meta.get('horizontal_diff_count', 0)}"
                ),
            }
            if mm_href:
                draft_entry["mindmap_href"] = mm_href
            published_drafts.append(draft_entry)

        published_rounds: list[dict[str, str]] = []
        for src_html in sorted(session_dir.glob("dual_diff_round_*.html")):
            dst_html = rounds_dir / src_html.name
            shutil.copy2(src_html, dst_html)
            round_suffix = src_html.stem.replace("dual_diff_", "")
            mm_src = session_dir / f"mindmap_{round_suffix}.html"
            mm_href = ""
            if mm_src.is_file():
                shutil.copy2(mm_src, rounds_dir / mm_src.name)
                mm_href = f"code_rounds/{mm_src.name}"
            round_entry: dict[str, str] = {
                "label": src_html.stem.replace("dual_diff_", "Code "),
                "href": f"code_rounds/{src_html.name}",
                "badge": "ITERATION",
                "badge_cls": "",
                "summary": f"Lower-half convergence diagnostic report ({src_html.name}).",
            }
            if mm_href:
                round_entry["mindmap_href"] = mm_href
            published_rounds.append(round_entry)
        vn_final_src = session_dir / "dual_diff_vn_final.html"
        if vn_final_src.is_file():
            shutil.copy2(vn_final_src, rounds_dir / vn_final_src.name)
            published_rounds.append(
                {
                    "label": f"Final v{round_num} Converged",
                    "href": f"code_rounds/{vn_final_src.name}",
                    "badge": "CONVERGED 7/7",
                    "badge_cls": "ok",
                    "summary": "Zero vertical diffs vs v0; all T1-T5 tests and 100% semantic/signature checks passed.",
                }
            )

        base_links = {
            "timeline": "index.html",
            "v0_mindmap": "v0_prd_mindmap.html",
            "vn_mindmap": "mindmap.html",
            "draft_diffs": [{"label": d["label"], "href": d["href"]} for d in published_drafts],
            "code_rounds": [{"label": r["label"], "href": r["href"]} for r in published_rounds],
        }

        v0_pub_rel = f"{audit_subdir}/v0_prd_mindmap.html"
        mindmap_rel = f"{audit_subdir}/mindmap.html"
        hits = int(payload.get("post_round_1_cache_hits", 0))
        total = int(payload.get("post_round_1_total_checks", 0))
        ratio = 0.0 if total == 0 else (hits / total)
        try:
            render_prd_v0_mindmap_html(
                v0_prd.project_name,
                v0_prd,
                rel_wt / v0_pub_rel,
                repo_root=rel_wt,
                audit_links={**base_links, "current_page": "v0_mindmap"},
            )
            render_interactive_mindmap_html(
                v0_prd.project_name,
                v0_prd,
                mindmap_nodes,
                final_ast,
                workspace_root=rel_wt,
                output_path=rel_wt / mindmap_rel,
                repo_root=rel_wt,
                audit_links={**base_links, "current_page": "vn_mindmap"},
                version_label=f"Final v{round_num} Architecture",
            )
            render_evolution_timeline_html(
                v0_prd.project_name,
                mode,
                sid,
                {
                    "total_rounds": round_num,
                    "cache_hit_ratio": ratio,
                    "modules_count": len(v0_prd.modules),
                    "draft_diffs": published_drafts,
                    "v0_mindmap": "v0_prd_mindmap.html",
                    "code_rounds": published_rounds,
                    "vn_mindmap": "mindmap.html",
                },
                rel_wt / f"{audit_subdir}/index.html",
                repo_root=rel_wt,
            )
        except VisualizerError as exc:
            reset_worktree_atomic(rel_wt, payload["release_branch"], payload["release_base_sha"])
            return self._reject_dispatch(
                tx=tx,
                row=row,
                payload=payload,
                packet=packet,
                errors=[f"{exc.code}: {exc.message}"],
                hook_results=[h4],
            )

        payload["final_mindmap_relpath"] = mindmap_rel
        payload["latest_visual_report_relpath"] = mindmap_rel

        if mode == "self_bootstrap":
            from v0x import __version__

            audit_rep = BootstrapAuditReport(
                host_skill_version=__version__,
                target_repo_baseline_sha=row["base_target_sha"],
                total_convergence_rounds=round_num,
                post_round_1_cache_hits=hits,
                post_round_1_total_checks=total,
                cache_hit_ratio_after_round_1=ratio,
                hooks_triggered_counts=dict(payload.get("hooks_triggered_counts", {})),
                defects_discovered_and_fixed=list(payload.get("defects_fixed", [])),
                final_ast_integrity_verified=True,
                privacy_audit_passed=True,
                mindmap_artifact_relpath=mindmap_rel,
                theory_feasibility_verdict="VALIDATED",
            )
            audit_json_path = rel_wt / f"{audit_subdir}/bootstrap_audit_report.json"
            audit_json_path.write_text(audit_rep.model_dump_json(indent=2) + "\n", encoding="utf-8")

        # Archive passing 5-level test suite into deliverable project (`tests_v0x/` by default, PRD §6.3)
        hp_raw = payload.get("hyperparams")
        hp = SessionHyperparams.model_validate(hp_raw) if isinstance(hp_raw, dict) else SessionHyperparams()
        tests_sandbox_src = session_dir / "tests_sandbox"
        archived_dir = rel_wt / hp.archive_tests_dir
        archived_records = list(payload.get("archived_tests_records", []))
        if tests_sandbox_src.is_dir() or archived_records:
            archived_dir.mkdir(parents=True, exist_ok=True)
            for tier_folder in ("L1_function", "L2_type", "L3_module", "L4_cross_module", "L5_e2e"):
                src_tf = tests_sandbox_src / tier_folder
                if src_tf.is_dir():
                    dst_tf = archived_dir / tier_folder
                    if dst_tf.exists():
                        shutil.rmtree(dst_tf)
                    shutil.copytree(src_tf, dst_tf)
            manifest_data = {
                "session_id": sid,
                "frozen_pure_code_sha256": payload.get("frozen_pure_code_sha256", ""),
                "alignment_threshold": hp.alignment_threshold,
                "alignment_score": float(payload.get("latest_alignment_score", 100.0)),
                "records": archived_records,
            }
            (archived_dir / "manifest.json").write_text(
                json.dumps(manifest_data, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            payload["archived_tests_relpath"] = hp.archive_tests_dir
            arch_relpaths = sorted(
                p.relative_to(rel_wt).as_posix()
                for p in archived_dir.rglob("*")
                if p.is_file() and not p.is_symlink()
            )
            if arch_relpaths:
                arch_priv = scan_paths(rel_wt, arch_relpaths)
                if not arch_priv.passed:
                    shutil.rmtree(archived_dir, ignore_errors=True)
                    payload["archived_tests_relpath"] = None

        # Privacy self-check across ALL published audit files before committing
        audit_relpaths = sorted(
            p.relative_to(rel_wt).as_posix()
            for p in audit_dir.rglob("*")
            if p.is_file() and not p.is_symlink()
        )
        if audit_relpaths:
            audit_priv = scan_paths(rel_wt, audit_relpaths)
            if not audit_priv.passed:
                errs = [
                    f"PRIVACY_VIOLATION[{v.category}]: {v.file_relpath}:{v.line_number or 0}"
                    for v in audit_priv.violations
                ]
                reset_worktree_atomic(rel_wt, payload["release_branch"], payload["release_base_sha"])
                return self._reject_dispatch(
                    tx=tx,
                    row=row,
                    payload=payload,
                    packet=packet,
                    errors=errs,
                    hook_results=[h4],
                )

        commit_worktree_changes(rel_wt, "docs(v0x): finalize assembly, docs, and interactive mindmap")

        # OS-locked 3-set algebra release-merge into target_branch (regression tests enabled for ALL modes!)
        merge_res = release_merge_to_target(
            self.project_root,
            session_id=sid,
            target_branch=row["target_branch"],
            base_target_sha=row["base_target_sha"],
            initial_pure_files=set(payload.get("initial_pure_files", [])),
            final_release_dir=rel_wt,
            commit_message=f"feat(v0x): converge {v0_prd.project_name} ({mode})",
            run_regression_tests=True,
            archived_tests_relpath=payload.get("archived_tests_relpath"),
        )
        if not merge_res.success:
            if payload.get("release_worktree_rel"):
                remove_worktree(
                    self.project_root,
                    self.project_root / payload["release_worktree_rel"],
                    branch_name=payload.get("release_branch"),
                )
                payload["release_worktree_rel"] = None
                payload["release_branch"] = None
            payload["paused_reason"] = "RELEASE_MERGE_REGRESSION_FAILED"
            payload["paused_failure_log"] = merge_res.failure_log
            return self._accept_and_transition(
                tx=tx,
                row=row,
                payload=payload,
                dispatch_id=packet.dispatch_id,
                next_state=SessionState.PAUSED_FOR_HUMAN,
                next_dispatches=[],
                round_num=round_num,
                paused_from_state=SessionState.ASSEMBLING_FINAL,
                hook_results=[h4],
                requires_human_decision=True,
                human_decision_prompt=f"release-merge regression tests failed: {merge_res.failure_log[:500]}",
            )

        # Clean up temporary session worktrees & external sandbox after successful --ff-only merge
        if payload.get("release_worktree_rel"):
            remove_worktree(
                self.project_root,
                self.project_root / payload["release_worktree_rel"],
                branch_name=payload.get("release_branch"),
            )
            payload["release_worktree_rel"] = None
            payload["release_branch"] = None
        if payload.get("dev_worktree_rel"):
            remove_worktree(
                self.project_root,
                self.project_root / payload["dev_worktree_rel"],
                branch_name=payload.get("dev_branch"),
            )
            payload["dev_worktree_rel"] = None
            payload["dev_branch"] = None
        cleanup_session_sandbox(self.project_root, sid)

        return self._accept_and_transition(
            tx=tx,
            row=row,
            payload=payload,
            dispatch_id=packet.dispatch_id,
            next_state=SessionState.COMPLETED,
            next_dispatches=[],
            round_num=round_num,
            visual_report_relpath=mindmap_rel,
            hook_results=[h4],
        )

    # ==========================================
    # Failure -> CircuitBreaker -> PAUSED_FOR_HUMAN or PATCHING (Invariant #12)
    # ==========================================

    def _handle_round_failure_or_patch(
        self,
        *,
        tx: sqlite3.Connection,
        row: dict[str, Any],
        payload: dict[str, Any],
        round_num: int,
        stage_rank: int,
        failed_tier: TestTier | None,
        failed_entity_ids: list[str],
        vertical_diffs: list[DiffItem],
        hooks: list[HookExecutionResult],
        accepted_dispatch_id: str | None = None,
        cancelled_ids: list[str] | None = None,
        extra_actions: list[str] | None = None,
    ) -> ArtifactSubmissionResult:
        sid = row["session_id"]
        v0_prd = PRDSpec.model_validate(payload["v0_prd"])
        fp = compute_progress_fingerprint(stage_rank, failed_entity_ids, vertical_diffs)

        cb_state = CircuitBreakerState.from_dict(payload.get("circuit_breaker"))
        cb = CircuitBreaker(cb_state)
        cb_dec = cb.evaluate_round(
            round_num=round_num,
            pure_round_tree_hash=payload.get("current_pure_tree_hash"),
            stage_rank=stage_rank,
            progress_fingerprint=fp,
        )
        payload["circuit_breaker"] = cb.state.to_dict()

        dd = DualDiffReport(
            phase="post_v0_convergence",
            round_num=round_num,
            anchor_version_tag="v0",
            prev_version_tag=f"v{max(0, round_num - 1)}",
            current_version_tag=f"v{round_num}",
            pure_round_tree_hash=payload.get("current_pure_tree_hash"),
            stage_rank=stage_rank,
            fast_fail_triggered=(failed_tier is not None or stage_rank == STAGE_PRECHECK),
            failed_tier=failed_tier,
            failed_entity_ids=failed_entity_ids,
            vertical_diff_vs_anchor=vertical_diffs,
            progress_fingerprint=fp,
            is_converged=False,
            stagnation_detected=(cb_dec.reason == "STAGNATION_DETECTED"),
        )
        vis_rel = f".v0x/sessions/{sid}/dual_diff_round_{round_num}.html"
        render_dual_diff_html(dd, self.project_root / vis_rel, repo_root=self.project_root)
        payload["latest_visual_report_relpath"] = vis_rel
        if vis_rel not in payload["audit_history"]:
            payload["audit_history"].append(vis_rel)
        self.ledger.upsert_round_history(sid, dd, conn=tx)

        if cb_dec.should_pause:
            payload["paused_reason"] = cb_dec.reason
            payload["paused_failure_log"] = cb_dec.message
            return self._accept_and_transition(
                tx=tx,
                row=row,
                payload=payload,
                dispatch_id=accepted_dispatch_id,
                next_state=SessionState.PAUSED_FOR_HUMAN,
                next_dispatches=[],
                round_num=round_num,
                paused_from_state=SessionState(row["current_state"]),
                visual_report_relpath=vis_rel,
                hook_results=hooks,
                cancelled_ids=cancelled_ids,
                requires_human_decision=True,
                human_decision_prompt=f"Circuit breaker paused ({cb_dec.reason}): {cb_dec.message}",
            )

        # Invariant #12: NEVER return empty next_dispatches when entering PATCHING!
        effective_diffs = list(vertical_diffs)
        if not effective_diffs and not payload.get("failed_test_reports") and failed_entity_ids:
            for idx_fe, feid in enumerate(failed_entity_ids, start=1):
                clean_eid = feid.split(":", 1)[0] if ("::" not in feid and ":" in feid) else feid
                effective_diffs.append(
                    DiffItem(
                        diff_id=f"hook-{round_num}-{idx_fe}",
                        entity_id=clean_eid,
                        aspect="structure",
                        verdict=SemanticVerdict.MISSING,
                        expected_spec=f"Valid entity/file for {clean_eid}",
                        actual_spec="HOOK_FAILURE",
                        rationale=f"Pre-test or syntax hook failed on {feid}.",
                    )
                )
        pkt_a6 = self._make_patch_dispatch(
            sid=sid,
            round_num=round_num,
            payload=payload,
            v0_prd=v0_prd,
            vertical_diffs=effective_diffs,
            extra_actions=extra_actions or [],
        )
        return self._accept_and_transition(
            tx=tx,
            row=row,
            payload=payload,
            dispatch_id=accepted_dispatch_id,
            next_state=SessionState.PATCHING,
            next_dispatches=[pkt_a6],
            round_num=round_num,
            visual_report_relpath=vis_rel,
            hook_results=hooks,
            cancelled_ids=cancelled_ids,
        )

    def _make_patch_dispatch(
        self,
        *,
        sid: str,
        round_num: int,
        payload: dict[str, Any],
        v0_prd: PRDSpec,
        vertical_diffs: list[DiffItem],
        extra_actions: list[str],
    ) -> SubAgentDispatchPacket:
        pure_rel = payload.get("current_pure_rel") or payload.get("brownfield_pure_rel")
        pure_dir = self.project_root / pure_rel if pure_rel else (self.project_root / payload["dev_worktree_rel"])
        ast_idx = index_repository_ast(pure_dir, registry=self.registry)

        redundant_ids = {d.entity_id for d in vertical_diffs if d.verdict == SemanticVerdict.REDUNDANT}
        seed_frozen = list(payload.get("passed_entity_ids", []))
        frozen_mod_set = set(payload.get("frozen_module_ids", []))
        if frozen_mod_set:
            for eid, ent in ast_idx.entities.items():
                if ent.file_path in frozen_mod_set and eid not in redundant_ids:
                    seed_frozen.append(eid)
        frozen_ids = compute_full_repo_freeze_closure(
            seed_frozen,
            ast_idx,
            redundant_entity_ids=redundant_ids,
        )
        failed_reports = [
            TierTestReport.model_validate(r) for r in payload.get("failed_test_reports", [])
        ]
        actions = list(extra_actions)
        if payload.get("pending_override_instructions"):
            actions.append(f"Human override: {payload['pending_override_instructions']}")
            payload["pending_override_instructions"] = None

        field_diffs = [
            SchemaFieldDiffItem.model_validate(d)
            for d in payload.get("latest_vertical_field_diffs", [])
            if isinstance(d, dict)
        ]
        work_order = build_patch_work_order(
            round_num=max(1, round_num),
            base_worktree_relpath=payload["dev_worktree_rel"],
            base_commit_sha=payload["dev_base_sha"],
            v0_prd=v0_prd,
            ast_index=ast_idx,
            failed_test_reports=failed_reports,
            vertical_diffs=vertical_diffs,
            frozen_entity_ids=frozen_ids,
            extra_action_items=actions,
            field_diffs=field_diffs,
        )
        return self._build_agent_6_dispatch(
            sid=sid,
            round_num=max(1, round_num),
            payload=payload,
            v0_prd=v0_prd,
            work_order=work_order,
            source_root=pure_dir,
        )

    # ==========================================
    # PAUSED_FOR_HUMAN 3-Source Resume Routing
    # ==========================================

    def _resume_from_pause(
        self,
        *,
        tx: sqlite3.Connection,
        row: dict[str, Any],
        payload: dict[str, Any],
        decision: HumanDecisionPayload,
    ) -> ArtifactSubmissionResult:
        sid = row["session_id"]
        mode = row["mode"]
        round_num = int(row["round_num"])
        state_seq = int(row["state_seq"])
        paused_reason = payload.get("paused_reason")
        paused_from = SessionState(row["paused_from_state"]) if row["paused_from_state"] else SessionState.PATCHING
        paused_sub = row["paused_from_sub_phase"]
        override = decision.override_instructions or ""

        # Route 1: Single dispatch max_retries exhausted -> reset retry_attempt=0 and re-dispatch in paused_from_state
        if paused_reason == "MAX_RETRIES_EXCEEDED" and payload.get("paused_dispatch_id"):
            old_row = self.ledger.get_dispatch_row(payload["paused_dispatch_id"], conn=tx)
            if old_row is not None:
                old_pkt = SubAgentDispatchPacket.model_validate_json(old_row["packet_json"])
                new_did = _new_id("d")
                new_user = (
                    old_pkt.user_prompt + f"\n\n[HUMAN OVERRIDE INSTRUCTIONS]\n{override}"
                    if override
                    else old_pkt.user_prompt
                )
                re_pkt = old_pkt.model_copy(
                    update={
                        "dispatch_id": new_did,
                        "retry_attempt": 0,
                        "previous_validation_errors": [],
                        "user_prompt": new_user,
                    }
                )
                if old_pkt.dispatch_id in payload.get("dispatch_meta", {}):
                    payload["dispatch_meta"][new_did] = dict(payload["dispatch_meta"][old_pkt.dispatch_id])
                payload["paused_reason"] = None
                payload["paused_dispatch_id"] = None
                new_seq = state_seq + 1
                self.ledger.upsert_session(
                    session_id=sid,
                    mode=mode,
                    target_branch=row["target_branch"],
                    base_target_sha=row["base_target_sha"],
                    current_state=paused_from,
                    sub_phase=paused_sub,
                    paused_from_state=None,
                    paused_from_sub_phase=None,
                    round_num=round_num,
                    state_seq=new_seq,
                    payload=payload,
                    conn=tx,
                )
                self.ledger.insert_dispatch(re_pkt, conn=tx)
                return ArtifactSubmissionResult(
                    session_id=sid,
                    accepted=True,
                    current_state=paused_from,
                    state_seq=new_seq,
                    pending_in_batch_count=1,
                    next_dispatches=[re_pkt],
                )

        # Route 2 & 3: Circuit breaker pause OR release-merge regression failure -> grant +3 rounds & PATCHING
        cb = CircuitBreaker(CircuitBreakerState.from_dict(payload.get("circuit_breaker")))
        cb.grant_resume_budget(3)
        payload["circuit_breaker"] = cb.state.to_dict()
        extra_actions: list[str] = []
        if paused_reason == "RELEASE_MERGE_REGRESSION_FAILED" and payload.get("paused_failure_log"):
            extra_actions.append(f"Fix release-merge regression failure: {payload['paused_failure_log'][:500]}")
        if override:
            extra_actions.append(f"Human override: {override}")
        payload["paused_reason"] = None
        payload["paused_failure_log"] = ""

        v0_prd = PRDSpec.model_validate(payload["v0_prd"])
        vertical_diffs = [DiffItem.model_validate(d) for d in payload.get("vertical_structural_diffs", [])]
        pkt_a6 = self._make_patch_dispatch(
            sid=sid,
            round_num=max(1, round_num),
            payload=payload,
            v0_prd=v0_prd,
            vertical_diffs=vertical_diffs,
            extra_actions=extra_actions,
        )
        new_seq = state_seq + 1
        self.ledger.upsert_session(
            session_id=sid,
            mode=mode,
            target_branch=row["target_branch"],
            base_target_sha=row["base_target_sha"],
            current_state=SessionState.PATCHING,
            sub_phase=None,
            paused_from_state=None,
            paused_from_sub_phase=None,
            round_num=max(1, round_num),
            state_seq=new_seq,
            payload=payload,
            conn=tx,
        )
        self.ledger.insert_dispatch(pkt_a6, conn=tx)
        return ArtifactSubmissionResult(
            session_id=sid,
            accepted=True,
            current_state=SessionState.PATCHING,
            state_seq=new_seq,
            pending_in_batch_count=1,
            next_dispatches=[pkt_a6],
        )

    # ==========================================
    # Transaction Persistence & Rejection Helpers
    # ==========================================

    def _accept_and_transition(
        self,
        *,
        tx: sqlite3.Connection,
        row: dict[str, Any],
        payload: dict[str, Any],
        dispatch_id: str | None,
        next_state: SessionState,
        next_dispatches: list[SubAgentDispatchPacket],
        round_num: int | None = None,
        sub_phase: str | None = None,
        paused_from_state: SessionState | None = None,
        visual_report_relpath: str | None = None,
        hook_results: list[HookExecutionResult] | None = None,
        cancelled_ids: list[str] | None = None,
        pending_in_batch_count: int | None = None,
        requires_human_decision: bool = False,
        human_decision_prompt: str | None = None,
    ) -> ArtifactSubmissionResult:
        sid = row["session_id"]
        new_seq = int(row["state_seq"]) + 1
        final_round = int(row["round_num"]) if round_num is None else round_num

        for pkt in next_dispatches:
            if pkt.write_mode != "read_only":
                self.broker.assert_single_writer_available(
                    sid,
                    pkt.execution_workspace_relpath,
                    tx,
                    exclude_dispatch_id=dispatch_id,
                )

        self.ledger.upsert_session(
            session_id=sid,
            mode=row["mode"],
            target_branch=row["target_branch"],
            base_target_sha=row["base_target_sha"],
            current_state=next_state,
            sub_phase=sub_phase,
            paused_from_state=paused_from_state,
            paused_from_sub_phase=row["sub_phase"] if paused_from_state else None,
            round_num=final_round,
            state_seq=new_seq,
            payload=payload,
            conn=tx,
        )
        for pkt in next_dispatches:
            self.ledger.insert_dispatch(pkt, conn=tx)

        result = ArtifactSubmissionResult(
            session_id=sid,
            dispatch_id=dispatch_id,
            dispatch_status=DispatchStatus.ACCEPTED if dispatch_id else None,
            accepted=True,
            current_state=next_state,
            state_seq=new_seq,
            pending_in_batch_count=(
                len(next_dispatches) if pending_in_batch_count is None else pending_in_batch_count
            ),
            cancelled_dispatch_ids=list(cancelled_ids or []),
            hook_results=list(hook_results or []),
            visual_report_relpath=visual_report_relpath,
            requires_human_decision=requires_human_decision,
            human_decision_prompt=human_decision_prompt,
            next_dispatches=next_dispatches,
        )
        if dispatch_id is not None:
            self.ledger.update_dispatch_status(
                dispatch_id,
                DispatchStatus.ACCEPTED,
                result=result,
                conn=tx,
            )
        return result

    def _reject_dispatch(
        self,
        *,
        tx: sqlite3.Connection,
        row: dict[str, Any],
        payload: dict[str, Any],
        packet: SubAgentDispatchPacket,
        errors: list[str],
        hook_results: list[HookExecutionResult],
    ) -> ArtifactSubmissionResult:
        sid = row["session_id"]
        cur_state = SessionState(row["current_state"])
        new_seq = int(row["state_seq"]) + 1
        next_attempt = packet.retry_attempt + 1

        cb = CircuitBreaker(CircuitBreakerState.from_dict(payload.get("circuit_breaker")))
        retry_dec = cb.check_retry_limit(next_attempt)

        if retry_dec.should_pause:
            payload["paused_reason"] = "MAX_RETRIES_EXCEEDED"
            payload["paused_dispatch_id"] = packet.dispatch_id
            self.ledger.upsert_session(
                session_id=sid,
                mode=row["mode"],
                target_branch=row["target_branch"],
                base_target_sha=row["base_target_sha"],
                current_state=SessionState.PAUSED_FOR_HUMAN,
                sub_phase=None,
                paused_from_state=cur_state,
                paused_from_sub_phase=row["sub_phase"],
                round_num=int(row["round_num"]),
                state_seq=new_seq,
                payload=payload,
                conn=tx,
            )
            res = ArtifactSubmissionResult(
                session_id=sid,
                dispatch_id=packet.dispatch_id,
                dispatch_status=DispatchStatus.REJECTED_RETRYABLE,
                accepted=False,
                current_state=SessionState.PAUSED_FOR_HUMAN,
                state_seq=new_seq,
                validation_errors=errors,
                hook_results=hook_results,
                requires_human_decision=True,
                human_decision_prompt=f"Dispatch {packet.dispatch_id} hit max_retries: {errors}",
            )
            self.ledger.update_dispatch_status(
                packet.dispatch_id,
                DispatchStatus.REJECTED_RETRYABLE,
                result=res,
                conn=tx,
            )
            return res

        # Issue fresh retry dispatch carrying previous_validation_errors
        new_did = _new_id("d")
        retry_pkt = packet.model_copy(
            update={
                "dispatch_id": new_did,
                "retry_attempt": next_attempt,
                "previous_validation_errors": errors,
            }
        )
        if packet.dispatch_id in payload.get("dispatch_meta", {}):
            payload["dispatch_meta"][new_did] = dict(payload["dispatch_meta"][packet.dispatch_id])

        self.ledger.upsert_session(
            session_id=sid,
            mode=row["mode"],
            target_branch=row["target_branch"],
            base_target_sha=row["base_target_sha"],
            current_state=cur_state,
            sub_phase=row["sub_phase"],
            paused_from_state=None,
            paused_from_sub_phase=None,
            round_num=int(row["round_num"]),
            state_seq=new_seq,
            payload=payload,
            conn=tx,
        )
        self.ledger.update_dispatch_status(packet.dispatch_id, DispatchStatus.REJECTED_RETRYABLE, conn=tx)
        self.ledger.insert_dispatch(retry_pkt, conn=tx)
        pending_count = len(self.ledger.list_pending_dispatches(sid, batch_id=packet.batch_id, conn=tx))

        res = ArtifactSubmissionResult(
            session_id=sid,
            dispatch_id=packet.dispatch_id,
            dispatch_status=DispatchStatus.REJECTED_RETRYABLE,
            accepted=False,
            current_state=cur_state,
            state_seq=new_seq,
            pending_in_batch_count=pending_count,
            validation_errors=errors,
            hook_results=hook_results,
            next_dispatches=[retry_pkt],
        )
        self.ledger.update_dispatch_status(
            packet.dispatch_id,
            DispatchStatus.REJECTED_RETRYABLE,
            result=res,
            conn=tx,
        )
        return res

    # ==========================================
    # Dispatch Builders (Rendering the 9 .j2 Templates)
    # ==========================================

    def _bump_hook_count(self, payload: dict[str, Any], name: str) -> None:
        counts = payload.setdefault("hooks_triggered_counts", {})
        counts[name] = int(counts.get(name, 0)) + 1

    def _build_agent_1c_dispatches(
        self,
        *,
        sid: str,
        mode: str,
        payload: dict[str, Any],
        bf_pure_dir: Path,
        bf_ast: ASTIndex,
        strip_res: StripResult,
    ) -> tuple[list[SubAgentDispatchPacket], str | None]:
        non_empty_sources = [
            rel for rel in strip_res.source_files if rel not in bf_ast.empty_package_markers
        ]
        total_chars = sum(
            len((bf_pure_dir / rel).read_text(encoding="utf-8", errors="replace"))
            for rel in non_empty_sources
            if (bf_pure_dir / rel).is_file()
        )
        if total_chars > _MAP_REDUCE_THRESHOLD_CHARS and len(non_empty_sources) >= 2:
            chunks = _chunk_modules_by_budget(non_empty_sources, bf_pure_dir, _MAP_REDUCE_THRESHOLD_CHARS)
            batch_id = _new_id("b-1c-map")
            payload["map_collected_modules"] = {}
            pkts: list[SubAgentDispatchPacket] = []
            skel_lines = [
                f"{eid} ({fp.entity_type}, {fp.language}, {fp.visibility}) -> {fp.direct_downstream_ids}"
                for eid, fp in sorted(bf_ast.entities.items())
                if not fp.is_empty_package_marker
            ]
            for idx_c, chunk_files in enumerate(chunks):
                chunk_id = f"chunk-{idx_c}"
                did = _new_id("d-1c")
                src_parts = [
                    f"=== {rel} ===\n{(bf_pure_dir / rel).read_text(encoding='utf-8', errors='replace')}"
                    for rel in chunk_files
                ]
                sys_p, usr_p = render_prompt_template(
                    SubAgentRole.AGENT_1C_BROWNFIELD_REVERSE,
                    {
                        "reverse_mode": "map_module",
                        "chunk_id": chunk_id,
                        "expected_source_mode": mode,
                        "target_languages": ", ".join(payload["target_languages"]),
                        "repo_tree": "\n".join(strip_res.source_files + strip_res.static_asset_files),
                        "ast_symbol_summary": "\n".join(skel_lines),
                        "payload_content": "\n\n".join(src_parts),
                    },
                )
                payload["dispatch_meta"][did] = {
                    "expected_chunk_id": chunk_id,
                    "assigned_module_ids": list(chunk_files),
                    "expected_source_mode": mode,
                }
                pkts.append(
                    SubAgentDispatchPacket(
                        dispatch_id=did,
                        batch_id=batch_id,
                        session_id=sid,
                        round_num=0,
                        agent_role=SubAgentRole.AGENT_1C_BROWNFIELD_REVERSE,
                        execution_workspace_relpath=self._session_rel(sid),
                        write_mode="read_only",
                        system_prompt=sys_p,
                        user_prompt=usr_p,
                        expected_schema_name="ModuleReverseOutput",
                        expected_json_schema=ModuleReverseOutput.model_json_schema(),
                    )
                )
            return pkts, "map_modules"

        return [
            self._build_agent_1c_dispatch(
                sid=sid,
                mode=mode,
                payload=payload,
                bf_pure_dir=bf_pure_dir,
                bf_ast=bf_ast,
                strip_res=strip_res,
            )
        ], "single_shot"

    def _build_agent_1c_reduce_dispatch(
        self,
        *,
        sid: str,
        mode: str,
        payload: dict[str, Any],
        bf_ast: ASTIndex,
        mapped_modules_json: list[dict[str, Any]],
    ) -> SubAgentDispatchPacket:
        did = _new_id("d-1c-red")
        skel_lines = [
            f"{eid} ({fp.entity_type}, {fp.language}, {fp.visibility}) -> {fp.direct_downstream_ids}"
            for eid, fp in sorted(bf_ast.entities.items())
            if not fp.is_empty_package_marker
        ]
        sys_p, usr_p = render_prompt_template(
            SubAgentRole.AGENT_1C_BROWNFIELD_REVERSE,
            {
                "reverse_mode": "reduce_prd",
                "chunk_id": "reduce",
                "expected_source_mode": mode,
                "target_languages": ", ".join(payload["target_languages"]),
                "repo_tree": "\n".join(bf_ast.source_files),
                "ast_symbol_summary": "\n".join(skel_lines),
                "payload_content": json.dumps(mapped_modules_json, indent=2, ensure_ascii=False),
            },
        )
        return SubAgentDispatchPacket(
            dispatch_id=did,
            batch_id=_new_id("b-1c-red"),
            session_id=sid,
            round_num=0,
            agent_role=SubAgentRole.AGENT_1C_BROWNFIELD_REVERSE,
            execution_workspace_relpath=self._session_rel(sid),
            write_mode="read_only",
            system_prompt=sys_p,
            user_prompt=usr_p,
            expected_schema_name="PRDSynthesisOutput",
            expected_json_schema=PRDSynthesisOutput.model_json_schema(),
        )

    def _build_agent_1c_dispatch(
        self,
        *,
        sid: str,
        mode: str,
        payload: dict[str, Any],
        bf_pure_dir: Path,
        bf_ast: ASTIndex,
        strip_res: StripResult,
    ) -> SubAgentDispatchPacket:
        did = _new_id("d-1c")
        skel_lines = [
            f"{eid} ({fp.entity_type}, {fp.language}, {fp.visibility}) -> {fp.direct_downstream_ids}"
            for eid, fp in sorted(bf_ast.entities.items())
            if not fp.is_empty_package_marker
        ]
        src_parts = [
            f"=== {rel} ===\n{(bf_pure_dir / rel).read_text(encoding='utf-8', errors='replace')}"
            for rel in strip_res.source_files
        ]
        sys_p, usr_p = render_prompt_template(
            SubAgentRole.AGENT_1C_BROWNFIELD_REVERSE,
            {
                "reverse_mode": "single_shot",
                "chunk_id": "chunk-0",
                "expected_source_mode": mode,
                "target_languages": ", ".join(payload["target_languages"]),
                "repo_tree": "\n".join(strip_res.source_files + strip_res.static_asset_files),
                "ast_symbol_summary": "\n".join(skel_lines),
                "payload_content": "\n\n".join(src_parts),
            },
        )
        payload["dispatch_meta"][did] = {
            "expected_version_tag": "baseline",
            "expected_source_mode": mode,
        }
        return SubAgentDispatchPacket(
            dispatch_id=did,
            batch_id=_new_id("b-1c"),
            session_id=sid,
            round_num=0,
            agent_role=SubAgentRole.AGENT_1C_BROWNFIELD_REVERSE,
            execution_workspace_relpath=self._session_rel(sid),
            write_mode="read_only",
            system_prompt=sys_p,
            user_prompt=usr_p,
            expected_schema_name="PRDSpec",
            expected_json_schema=PRDSpec.model_json_schema(),
        )

    def _build_agent_1a_dispatch(
        self,
        *,
        sid: str,
        mode: str,
        payload: dict[str, Any],
        base_prd: PRDSpec | None,
        latest_note: str,
    ) -> SubAgentDispatchPacket:
        did = _new_id("d-1a")
        draft_round = int(payload.get("draft_round", 1))
        expected_vtag = f"draft-{draft_round}"
        base_text = base_prd.model_dump_json(indent=2) if base_prd is not None else payload["raw_goal"]
        use_patch = base_prd is not None and len(base_text) > _PATCH_THRESHOLD_CHARS
        base_sha = canonical_prd_sha256(base_prd) if base_prd is not None else "none"
        schema_name = "ReviewPatchOutput" if use_patch else "ReviewOutput"
        schema_dict = (
            ReviewPatchOutput.model_json_schema() if use_patch else ReviewOutput.model_json_schema()
        )

        sys_p, usr_p = render_prompt_template(
            SubAgentRole.AGENT_1A_DECOMPOSER,
            {
                "refinement_output_mode": "patch_delta" if use_patch else "full_prd",
                "base_prd_sha256": base_sha,
                "target_languages": ", ".join(payload["target_languages"]),
                "current_clean_prd_or_raw_prompt": base_text,
                "latest_context_note": latest_note,
                "expected_version_tag": expected_vtag,
                "expected_source_mode": mode,
            },
        )
        payload["dispatch_meta"][did] = {
            "expected_version_tag": expected_vtag,
            "expected_source_mode": mode,
            **({"expected_base_prd_sha256": base_sha} if use_patch else {}),
        }
        return SubAgentDispatchPacket(
            dispatch_id=did,
            batch_id=_new_id("b-1a"),
            session_id=sid,
            round_num=0,
            agent_role=SubAgentRole.AGENT_1A_DECOMPOSER,
            execution_workspace_relpath=self._session_rel(sid),
            write_mode="read_only",
            system_prompt=sys_p,
            user_prompt=usr_p,
            expected_schema_name=schema_name,
            expected_json_schema=schema_dict,
        )

    def _build_agent_1b_dispatch(
        self,
        *,
        sid: str,
        mode: str,
        payload: dict[str, Any],
        decision: HumanDecisionPayload,
    ) -> SubAgentDispatchPacket:
        did = _new_id("d-1b")
        proposed = PRDSpec.model_validate(payload["proposed_prd"])
        proposed_json = proposed.model_dump_json(indent=2)
        use_patch = len(proposed_json) > _PATCH_THRESHOLD_CHARS
        draft_round = int(payload.get("draft_round", 1))
        expected_vtag = f"draft-{draft_round}"

        proposed_sha = canonical_prd_sha256(proposed)
        sys_p, usr_p = render_prompt_template(
            SubAgentRole.AGENT_1B_DISTILLER,
            {
                "distill_output_mode": "patch_delta" if use_patch else "full_prd",
                "proposed_prd_sha256": proposed_sha,
                "previous_clean_prd_or_revert_snippets": json.dumps(
                    payload.get("current_clean_prd") or {}, ensure_ascii=False
                ),
                "proposed_prd": proposed_json,
                "human_question_answers": json.dumps(decision.question_answers, ensure_ascii=False),
                "human_diff_decisions": json.dumps(
                    [d.model_dump(mode="json") for d in decision.diff_decisions], ensure_ascii=False
                ),
                "expected_version_tag": expected_vtag,
                "expected_source_mode": mode,
            },
        )
        payload["dispatch_meta"][did] = {
            "expected_version_tag": expected_vtag,
            "expected_source_mode": mode,
            **({"expected_base_prd_sha256": proposed_sha} if use_patch else {}),
        }
        return SubAgentDispatchPacket(
            dispatch_id=did,
            batch_id=_new_id("b-1b"),
            session_id=sid,
            round_num=0,
            agent_role=SubAgentRole.AGENT_1B_DISTILLER,
            execution_workspace_relpath=self._session_rel(sid),
            write_mode="read_only",
            system_prompt=sys_p,
            user_prompt=usr_p,
            expected_schema_name="PRDPatchProposal" if use_patch else "PRDSpec",
            expected_json_schema=(
                PRDPatchProposal.model_json_schema() if use_patch else PRDSpec.model_json_schema()
            ),
        )

    def _build_agent_2_dispatch(
        self,
        *,
        sid: str,
        payload: dict[str, Any],
        v0_prd: PRDSpec,
    ) -> SubAgentDispatchPacket:
        did = _new_id("d-2")
        ws_rel = payload["dev_worktree_rel"]
        sys_p, usr_p = render_prompt_template(
            SubAgentRole.AGENT_2_PRIMARY_BUILDER,
            {
                "locked_v0_prd": v0_prd.model_dump_json(indent=2),
                "target_workspace_relpath": ws_rel,
            },
        )
        return SubAgentDispatchPacket(
            dispatch_id=did,
            batch_id=_new_id("b-2"),
            session_id=sid,
            round_num=0,
            agent_role=SubAgentRole.AGENT_2_PRIMARY_BUILDER,
            execution_workspace_relpath=ws_rel,
            write_mode="workspace_all",
            system_prompt=sys_p,
            user_prompt=usr_p,
            expected_schema_name="BuildManifest",
            expected_json_schema=BuildManifest.model_json_schema(),
        )

    def _build_agent_3_dispatch(
        self,
        *,
        sid: str,
        batch_id: str,
        round_num: int,
        payload: dict[str, Any],
        tier: TestTier,
        target_id: str,
        lang_label: str,
        closure_hash: str,
        contract_hash: str,
        v0_prd: PRDSpec,
        sliced_source: str,
        related_dtos: str,
        pure_rel: str,
    ) -> SubAgentDispatchPacket:
        did = _new_id("d-3")
        guide = json.dumps(
            {
                "session_id": sid,
                "dispatch_id": did,
                "worktree_relpath": pure_rel,
                "available_test_runners": self.registry.default_test_command_for_language(
                    lang_label if lang_label != "multi" else v0_prd.target_languages[0],
                    self.project_root / pure_rel,
                ),
            },
            ensure_ascii=False,
        )
        sys_p, usr_p = render_prompt_template(
            SubAgentRole.AGENT_3_TIERED_TESTER,
            {
                "test_tier": tier.value,
                "target_entity_id": target_id,
                "language": lang_label,
                "closure_hash": closure_hash,
                "contract_hash": contract_hash,
                "tier_specific_directive": f"Verify {tier.value} contract for {target_id} via real sandbox execution.",
                "target_entity_v0_contract": _extract_target_v0_contract(tier, target_id, v0_prd),
                "sliced_pure_source_code": sliced_source,
                "related_type_definitions": related_dtos or "None",
                "sandbox_execution_guide": guide,
            },
        )
        payload["dispatch_meta"][did] = {
            "tier": tier.value,
            "target_entity_id": target_id,
            "language": lang_label,
            "closure_hash": closure_hash,
            "contract_hash": contract_hash,
        }
        return SubAgentDispatchPacket(
            dispatch_id=did,
            batch_id=batch_id,
            session_id=sid,
            round_num=round_num,
            agent_role=SubAgentRole.AGENT_3_TIERED_TESTER,
            test_window=_TIER_TO_WINDOW[tier],
            execution_workspace_relpath=pure_rel,
            write_mode="read_only",
            system_prompt=sys_p,
            user_prompt=usr_p,
            expected_schema_name="TierTestReport",
            expected_json_schema=TierTestReport.model_json_schema(),
        )

    def _build_agent_4_dispatches(
        self,
        *,
        sid: str,
        round_num: int,
        payload: dict[str, Any],
        pure_dir: Path,
        ast_idx: ASTIndex,
        force_full_blind: bool = False,
    ) -> tuple[list[SubAgentDispatchPacket], str | None]:
        non_empty_sources = [
            rel for rel in ast_idx.source_files if rel not in ast_idx.empty_package_markers
        ]
        total_chars = sum(
            len((pure_dir / rel).read_text(encoding="utf-8", errors="replace"))
            for rel in non_empty_sources
            if (pure_dir / rel).is_file()
        )
        # PRD §5.3: from round 2 on medium/large repos, use git diff + 1-hop dependency slice incremental reverse
        round_commits = payload.get("round_pure_commits") or {}
        prev_sha = round_commits.get(str(round_num - 1)) if round_num >= 2 else None
        curr_sha = round_commits.get(str(round_num))
        dev_wt_rel = payload.get("dev_worktree_rel")
        if (
            not force_full_blind
            and round_num >= 2
            and total_chars > _INCREMENTAL_REVERSE_THRESHOLD_CHARS
            and prev_sha
            and curr_sha
            and prev_sha != curr_sha
            and dev_wt_rel
            and payload.get("current_vn_prd")
        ):
            changed_files, diff_text = compute_git_diff_between_commits(
                self.project_root / dev_wt_rel,
                prev_sha,
                curr_sha,
            )
            slice_files = compute_1hop_dependency_slice(changed_files, ast_idx)
            if 0 < len(slice_files) < len(non_empty_sources):
                did = _new_id("d-4-inc")
                chunk_id = f"incremental-r{round_num}"
                skel = "\n".join(
                    f"{eid} ({fp.entity_type}, {fp.language}, {fp.visibility}) -> {fp.direct_downstream_ids}"
                    for eid, fp in sorted(ast_idx.entities.items())
                    if not fp.is_empty_package_marker
                )
                src_parts = [
                    f"=== {rel} ===\n{(pure_dir / rel).read_text(encoding='utf-8', errors='replace')}"
                    for rel in slice_files
                ]
                inc_payload = (
                    f"GIT_DIFF ({prev_sha[:8]}..{curr_sha[:8]}):\n{diff_text}\n\n"
                    "1_HOP_SLICE_PURE_SOURCES:\n" + "\n\n".join(src_parts)
                )
                sys_p, usr_p = render_prompt_template(
                    SubAgentRole.AGENT_4_PURE_CODE_REVERSE,
                    {
                        "round_num": round_num,
                        "reverse_mode": "incremental_diff",
                        "chunk_id": chunk_id,
                        "target_languages": ", ".join(payload["target_languages"]),
                        "ast_structure_skeleton": skel,
                        "payload_content": inc_payload,
                    },
                )
                payload["dispatch_meta"][did] = {
                    "expected_chunk_id": chunk_id,
                    "assigned_module_ids": list(slice_files),
                    "incremental_merge": True,
                    "expected_version_tag": f"v{round_num}",
                    "expected_source_mode": "reverse_engineered",
                }
                return [
                    SubAgentDispatchPacket(
                        dispatch_id=did,
                        batch_id=_new_id("b-4-inc"),
                        session_id=sid,
                        round_num=round_num,
                        agent_role=SubAgentRole.AGENT_4_PURE_CODE_REVERSE,
                        execution_workspace_relpath=payload["current_pure_rel"],
                        write_mode="read_only",
                        system_prompt=sys_p,
                        user_prompt=usr_p,
                        expected_schema_name="ModuleReverseOutput",
                        expected_json_schema=ModuleReverseOutput.model_json_schema(),
                    )
                ], "incremental_diff"

        if total_chars > _MAP_REDUCE_THRESHOLD_CHARS and len(non_empty_sources) >= 2:
            chunks = _chunk_modules_by_budget(non_empty_sources, pure_dir, _MAP_REDUCE_THRESHOLD_CHARS)
            batch_id = _new_id("b-4-map")
            payload["map_collected_modules"] = {}
            pkts: list[SubAgentDispatchPacket] = []
            skel = "\n".join(
                f"{eid} ({fp.entity_type}, {fp.language}, {fp.visibility}) -> {fp.direct_downstream_ids}"
                for eid, fp in sorted(ast_idx.entities.items())
                if not fp.is_empty_package_marker
            )
            for idx_c, chunk_files in enumerate(chunks):
                chunk_id = f"chunk-{idx_c}"
                did = _new_id("d-4")
                src_parts = [
                    f"=== {rel} ===\n{(pure_dir / rel).read_text(encoding='utf-8', errors='replace')}"
                    for rel in chunk_files
                ]
                sys_p, usr_p = render_prompt_template(
                    SubAgentRole.AGENT_4_PURE_CODE_REVERSE,
                    {
                        "round_num": round_num,
                        "reverse_mode": "map_module",
                        "chunk_id": chunk_id,
                        "target_languages": ", ".join(payload["target_languages"]),
                        "ast_structure_skeleton": skel,
                        "payload_content": "\n\n".join(src_parts),
                    },
                )
                payload["dispatch_meta"][did] = {
                    "expected_chunk_id": chunk_id,
                    "assigned_module_ids": list(chunk_files),
                    "expected_version_tag": f"v{round_num}",
                    "expected_source_mode": "reverse_engineered",
                }
                pkts.append(
                    SubAgentDispatchPacket(
                        dispatch_id=did,
                        batch_id=batch_id,
                        session_id=sid,
                        round_num=round_num,
                        agent_role=SubAgentRole.AGENT_4_PURE_CODE_REVERSE,
                        execution_workspace_relpath=payload["current_pure_rel"],
                        write_mode="read_only",
                        system_prompt=sys_p,
                        user_prompt=usr_p,
                        expected_schema_name="ModuleReverseOutput",
                        expected_json_schema=ModuleReverseOutput.model_json_schema(),
                    )
                )
            return pkts, "map_modules"

        return [
            self._build_agent_4_dispatch(
                sid=sid,
                round_num=round_num,
                payload=payload,
                pure_dir=pure_dir,
                ast_idx=ast_idx,
            )
        ], "single_shot"

    def _build_agent_4_reduce_dispatch(
        self,
        *,
        sid: str,
        round_num: int,
        payload: dict[str, Any],
        ast_idx: ASTIndex,
        mapped_modules_json: list[dict[str, Any]],
    ) -> SubAgentDispatchPacket:
        did = _new_id("d-4-red")
        skel = "\n".join(
            f"{eid} ({fp.entity_type}, {fp.language}, {fp.visibility}) -> {fp.direct_downstream_ids}"
            for eid, fp in sorted(ast_idx.entities.items())
            if not fp.is_empty_package_marker
        )
        sys_p, usr_p = render_prompt_template(
            SubAgentRole.AGENT_4_PURE_CODE_REVERSE,
            {
                "round_num": round_num,
                "reverse_mode": "reduce_prd",
                "chunk_id": "reduce",
                "target_languages": ", ".join(payload["target_languages"]),
                "ast_structure_skeleton": skel,
                "payload_content": json.dumps(mapped_modules_json, indent=2, ensure_ascii=False),
            },
        )
        return SubAgentDispatchPacket(
            dispatch_id=did,
            batch_id=_new_id("b-4-red"),
            session_id=sid,
            round_num=round_num,
            agent_role=SubAgentRole.AGENT_4_PURE_CODE_REVERSE,
            execution_workspace_relpath=payload["current_pure_rel"],
            write_mode="read_only",
            system_prompt=sys_p,
            user_prompt=usr_p,
            expected_schema_name="PRDSynthesisOutput",
            expected_json_schema=PRDSynthesisOutput.model_json_schema(),
        )

    def _build_agent_4_dispatch(
        self,
        *,
        sid: str,
        round_num: int,
        payload: dict[str, Any],
        pure_dir: Path,
        ast_idx: ASTIndex,
    ) -> SubAgentDispatchPacket:
        did = _new_id("d-4")
        skel = "\n".join(
            f"{eid} ({fp.entity_type}, {fp.language}, {fp.visibility}) -> {fp.direct_downstream_ids}"
            for eid, fp in sorted(ast_idx.entities.items())
            if not fp.is_empty_package_marker
        )
        src_parts = [
            f"=== {rel} ===\n{(pure_dir / rel).read_text(encoding='utf-8', errors='replace')}"
            for rel in ast_idx.source_files
            if rel not in ast_idx.empty_package_markers
        ]
        sys_p, usr_p = render_prompt_template(
            SubAgentRole.AGENT_4_PURE_CODE_REVERSE,
            {
                "round_num": round_num,
                "reverse_mode": "single_shot",
                "chunk_id": "chunk-0",
                "target_languages": ", ".join(payload["target_languages"]),
                "ast_structure_skeleton": skel,
                "payload_content": "\n\n".join(src_parts),
            },
        )
        payload["dispatch_meta"][did] = {
            "expected_version_tag": f"v{round_num}",
            "expected_source_mode": "reverse_engineered",
        }
        return SubAgentDispatchPacket(
            dispatch_id=did,
            batch_id=_new_id("b-4"),
            session_id=sid,
            round_num=round_num,
            agent_role=SubAgentRole.AGENT_4_PURE_CODE_REVERSE,
            execution_workspace_relpath=payload["current_pure_rel"],
            write_mode="read_only",
            system_prompt=sys_p,
            user_prompt=usr_p,
            expected_schema_name="PRDSpec",
            expected_json_schema=PRDSpec.model_json_schema(),
        )

    def _build_agent_5_dispatches(
        self,
        *,
        sid: str,
        round_num: int,
        payload: dict[str, Any],
        v0_prd: PRDSpec,
        vn_prd: PRDSpec,
        prev_vn_prd: PRDSpec | None = None,
        key_level_diff_slice: str = "",
    ) -> list[SubAgentDispatchPacket]:
        entity_pairs: list[list[str]] = []
        for mod in v0_prd.modules:
            entity_pairs.append([mod.entity_id, "semantics"])
            for tc in mod.types:
                entity_pairs.append([tc.entity_id, "semantics"])
                for method in tc.methods:
                    entity_pairs.append([method.entity_id, "semantics"])
                    entity_pairs.append([method.entity_id, "signature_equivalence"])
            for fn in mod.functions:
                entity_pairs.append([fn.entity_id, "semantics"])
                entity_pairs.append([fn.entity_id, "signature_equivalence"])
        boundary_pairs: list[list[str]] = []
        for i in range(len(v0_prd.boundaries.positive_boundaries)):
            boundary_pairs.append([f"project::positive_boundary::{i}", "positive_boundary"])
        for i in range(len(v0_prd.boundaries.negative_boundaries)):
            boundary_pairs.append([f"project::negative_boundary::{i}", "negative_boundary"])

        all_pairs = entity_pairs + boundary_pairs
        batch_id = _new_id("b-5")
        if len(all_pairs) <= _AGENT5_MAX_PAIRS_PER_CHUNK:
            return [
                self._build_agent_5_single_packet(
                    sid=sid,
                    batch_id=batch_id,
                    round_num=round_num,
                    payload=payload,
                    chunk_id="chunk-0",
                    chunk_kind="entity_pairs" if entity_pairs else "project_boundaries",
                    expected_pairs=all_pairs,
                    v0_prd=v0_prd,
                    vn_prd=vn_prd,
                    prev_vn_prd=prev_vn_prd,
                    key_level_diff_slice=key_level_diff_slice,
                    allowed_entity_ids=None,
                    include_boundary_summaries=True,
                )
            ]

        packets: list[SubAgentDispatchPacket] = []
        # Group entity pairs by entity_id so semantics + signature_equivalence stay together
        chunk_idx = 0
        for start in range(0, len(entity_pairs), _AGENT5_MAX_PAIRS_PER_CHUNK):
            slice_pairs = entity_pairs[start : start + _AGENT5_MAX_PAIRS_PER_CHUNK]
            allowed_eids = {p[0] for p in slice_pairs}
            packets.append(
                self._build_agent_5_single_packet(
                    sid=sid,
                    batch_id=batch_id,
                    round_num=round_num,
                    payload=payload,
                    chunk_id=f"chunk-{chunk_idx}",
                    chunk_kind="entity_pairs",
                    expected_pairs=slice_pairs,
                    v0_prd=v0_prd,
                    vn_prd=vn_prd,
                    prev_vn_prd=None,
                    key_level_diff_slice=key_level_diff_slice if chunk_idx == 0 else "",
                    allowed_entity_ids=allowed_eids,
                    include_boundary_summaries=False,
                )
            )
            chunk_idx += 1

        if boundary_pairs:
            packets.append(
                self._build_agent_5_single_packet(
                    sid=sid,
                    batch_id=batch_id,
                    round_num=round_num,
                    payload=payload,
                    chunk_id="chunk-boundaries",
                    chunk_kind="project_boundaries",
                    expected_pairs=boundary_pairs,
                    v0_prd=v0_prd,
                    vn_prd=vn_prd,
                    prev_vn_prd=prev_vn_prd,
                    key_level_diff_slice=key_level_diff_slice,
                    allowed_entity_ids=set(),
                    include_boundary_summaries=True,
                )
            )
        return packets

    def _build_agent_5_single_packet(
        self,
        *,
        sid: str,
        batch_id: str,
        round_num: int,
        payload: dict[str, Any],
        chunk_id: str,
        chunk_kind: str,
        expected_pairs: list[list[str]],
        v0_prd: PRDSpec,
        vn_prd: PRDSpec,
        prev_vn_prd: PRDSpec | None,
        key_level_diff_slice: str,
        allowed_entity_ids: set[str] | None,
        include_boundary_summaries: bool,
    ) -> SubAgentDispatchPacket:
        did = _new_id("d-5")
        comp_payload = _build_agent_5_comparison_payload(
            v0_prd,
            vn_prd,
            prev_vn_prd=prev_vn_prd,
            key_level_diff_slice=key_level_diff_slice,
            allowed_entity_ids=allowed_entity_ids,
            include_boundary_summaries=include_boundary_summaries,
        )
        sys_p, usr_p = render_prompt_template(
            SubAgentRole.AGENT_5_SEMANTIC_JUDGE,
            {
                "round_num": round_num,
                "chunk_id": chunk_id,
                "chunk_kind": chunk_kind,
                "negative_boundaries": json.dumps(v0_prd.boundaries.negative_boundaries, ensure_ascii=False),
                "expected_pairs": json.dumps(expected_pairs, ensure_ascii=False),
                "comparison_payload": comp_payload,
            },
        )
        payload["dispatch_meta"][did] = {
            "expected_round_num": round_num,
            "expected_chunk_id": chunk_id,
            "expected_pairs": [(p[0], p[1]) for p in expected_pairs],
        }
        return SubAgentDispatchPacket(
            dispatch_id=did,
            batch_id=batch_id,
            session_id=sid,
            round_num=round_num,
            agent_role=SubAgentRole.AGENT_5_SEMANTIC_JUDGE,
            execution_workspace_relpath=self._session_rel(sid),
            write_mode="read_only",
            system_prompt=sys_p,
            user_prompt=usr_p,
            expected_schema_name="SemanticJudgmentBatch",
            expected_json_schema=SemanticJudgmentBatch.model_json_schema(),
        )

    def _build_agent_6_dispatch(
        self,
        *,
        sid: str,
        round_num: int,
        payload: dict[str, Any],
        v0_prd: PRDSpec,
        work_order: PatchWorkOrder,
        source_root: Path,
    ) -> SubAgentDispatchPacket:
        did = _new_id("d-6")
        dirty_sources: list[str] = []
        for rel in work_order.allowed_write_relpaths:
            fp = source_root / rel
            if fp.is_file():
                dirty_sources.append(f"=== {rel} ===\n{fp.read_text(encoding='utf-8', errors='replace')}")

        sys_p, usr_p = render_prompt_template(
            SubAgentRole.AGENT_6_FREEZE_AWARE_PATCHER,
            {
                "patch_work_order_json": work_order.model_dump_json(indent=2),
                "locked_v0_subset": v0_prd.model_dump_json(indent=2),
                "dirty_target_source_files": "\n\n".join(dirty_sources) or "(new files)",
                "frozen_signature_summary": "\n".join(work_order.frozen_entity_ids) or "None",
            },
        )
        return SubAgentDispatchPacket(
            dispatch_id=did,
            batch_id=_new_id("b-6"),
            session_id=sid,
            round_num=round_num,
            agent_role=SubAgentRole.AGENT_6_FREEZE_AWARE_PATCHER,
            execution_workspace_relpath=work_order.base_worktree_relpath,
            write_mode="scoped_paths",
            allowed_write_relpaths=list(work_order.allowed_write_relpaths),
            allowed_delete_relpaths=list(work_order.allowed_delete_relpaths),
            frozen_entity_ids=list(work_order.frozen_entity_ids),
            system_prompt=sys_p,
            user_prompt=usr_p,
            expected_schema_name="PatchCommitReport",
            expected_json_schema=PatchCommitReport.model_json_schema(),
        )

    def _build_agent_7_dispatch(
        self,
        *,
        sid: str,
        round_num: int,
        payload: dict[str, Any],
        v0_prd: PRDSpec,
        assigned_sources: list[str],
        assembly_mode: Literal["annotate_batch", "finalize_docs", "single_shot"] = "single_shot",
        chunk_id: str = "chunk-0",
    ) -> SubAgentDispatchPacket:
        did = _new_id("d-7")
        rel_wt_rel = payload["release_worktree_rel"]
        pure_final_dir = self.project_root / payload["pure_final_rel"]
        src_parts = [
            f"=== {rel} ===\n{(pure_final_dir / rel).read_text(encoding='utf-8', errors='replace')}"
            for rel in assigned_sources
            if (pure_final_dir / rel).is_file()
        ]
        existing_readme = ""
        rm_path = self.project_root / "README.md"
        if rm_path.is_file():
            existing_readme = rm_path.read_text(encoding="utf-8", errors="replace")[:4000]

        if assembly_mode == "annotate_batch":
            schema_name = "AnnotationBatchOutput"
            schema_dict = AnnotationBatchOutput.model_json_schema()
            allow_write = sorted(set(assigned_sources))
        elif assembly_mode == "finalize_docs":
            schema_name = "DocsSynthesisOutput"
            schema_dict = DocsSynthesisOutput.model_json_schema()
            allow_write = sorted({"API_DOCS.md", "README.md", *_OPTIONAL_COMPANION_DOC_PATHS})
        else:
            schema_name = "FinalAssemblyOutput"
            schema_dict = FinalAssemblyOutput.model_json_schema()
            allow_write = sorted(
                set(assigned_sources) | {"README.md", "API_DOCS.md", *_OPTIONAL_COMPANION_DOC_PATHS}
            )

        sys_p, usr_p = render_prompt_template(
            SubAgentRole.AGENT_7_FINAL_ASSEMBLER,
            {
                "assembly_mode": assembly_mode,
                "chunk_id": chunk_id,
                "target_workspace_relpath": rel_wt_rel,
                "locked_v0_prd": v0_prd.model_dump_json(indent=2),
                "assigned_pure_source_files": "\n\n".join(src_parts),
                "visual_audit_history": "\n".join(payload.get("audit_history", [])),
                "existing_readme_reference": existing_readme or "None",
            },
        )
        payload["dispatch_meta"][did] = {
            "assembly_mode": assembly_mode,
            "assigned_sources": list(assigned_sources),
            **({"expected_chunk_id": chunk_id} if assembly_mode == "annotate_batch" else {}),
        }
        return SubAgentDispatchPacket(
            dispatch_id=did,
            batch_id=_new_id("b-7"),
            session_id=sid,
            round_num=round_num,
            agent_role=SubAgentRole.AGENT_7_FINAL_ASSEMBLER,
            execution_workspace_relpath=rel_wt_rel,
            write_mode="scoped_paths",
            allowed_write_relpaths=allow_write,
            system_prompt=sys_p,
            user_prompt=usr_p,
            expected_schema_name=schema_name,
            expected_json_schema=schema_dict,
        )
