"""Zero-LLM-SDK deterministic protocol broker with single-tx idempotency and authoritative metadata locking."""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Sequence

from pydantic import BaseModel, ValidationError

from v0x.core.schemas import (
    AnnotationBatchOutput,
    ArtifactSubmissionResult,
    BuildManifest,
    CANONICAL_PRD_TOP_KEYS,
    DispatchStatus,
    DocsSynthesisOutput,
    FinalAssemblyOutput,
    ModuleReverseOutput,
    ModuleSpec,
    PRD_SCHEMA_VERSION,
    PRDPatchProposal,
    PRDSpec,
    PRDSynthesisOutput,
    PatchCommitReport,
    ReviewOutput,
    ReviewPatchOutput,
    SemanticJudgmentBatch,
    SubAgentDispatchPacket,
    SubAgentRole,
    TierTestReport,
    canonical_prd_sha256,
)
from v0x.infra.cache_ledger import CacheLedger

SCHEMA_REGISTRY: dict[str, type[BaseModel]] = {
    "ReviewOutput": ReviewOutput,
    "ReviewPatchOutput": ReviewPatchOutput,
    "PRDSpec": PRDSpec,
    "PRDPatchProposal": PRDPatchProposal,
    "ModuleReverseOutput": ModuleReverseOutput,
    "PRDSynthesisOutput": PRDSynthesisOutput,
    "BuildManifest": BuildManifest,
    "TierTestReport": TierTestReport,
    "SemanticJudgmentBatch": SemanticJudgmentBatch,
    "PatchCommitReport": PatchCommitReport,
    "AnnotationBatchOutput": AnnotationBatchOutput,
    "DocsSynthesisOutput": DocsSynthesisOutput,
    "FinalAssemblyOutput": FinalAssemblyOutput,
}


class ProtocolBrokerError(RuntimeError):
    """Structured error raised on protocol, idempotency, or authoritative contract violations."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


def apply_prd_patch(base_prd: PRDSpec, patch: PRDPatchProposal) -> PRDSpec:
    """Apply an incremental PRDPatchProposal onto base_prd with SHA-256 and delete-target verification."""
    actual_sha = canonical_prd_sha256(base_prd)
    if patch.base_prd_sha256 != actual_sha:
        raise ProtocolBrokerError(
            "BASE_PRD_SHA256_MISMATCH",
            f"Patch base_prd_sha256 ({patch.base_prd_sha256}) does not match base PRD SHA-256 ({actual_sha}).",
        )

    mod_map: dict[str, ModuleSpec] = {m.entity_id: m for m in base_prd.modules}
    for del_mid in patch.delete_module_ids:
        if del_mid not in mod_map:
            raise ProtocolBrokerError(
                "UNKNOWN_DELETE_TARGET",
                f"Patch delete_module_ids references unknown module: {del_mid!r}",
            )
        del mod_map[del_mid]
    for up_mod in patch.upsert_modules:
        mod_map[up_mod.entity_id] = up_mod

    flow_map = {f.flow_id: f for f in base_prd.cross_module_flows}
    for del_fid in patch.delete_flow_ids:
        if del_fid not in flow_map:
            raise ProtocolBrokerError(
                "UNKNOWN_DELETE_TARGET",
                f"Patch delete_flow_ids references unknown flow: {del_fid!r}",
            )
        del flow_map[del_fid]
    for up_flow in patch.upsert_cross_module_flows:
        flow_map[up_flow.flow_id] = up_flow

    merged_modules = [mod_map[k] for k in sorted(mod_map.keys())]
    merged_flows = [flow_map[k] for k in sorted(flow_map.keys())]

    if patch.updated_target_languages is not None:
        target_langs = list(patch.updated_target_languages)
    else:
        target_langs = sorted({m.language for m in merged_modules})

    merged_payload = {
        "schema_version": base_prd.schema_version,
        "version_tag": patch.target_version_tag,
        "source_mode": patch.target_source_mode,
        "project_name": base_prd.project_name,
        "target_languages": target_langs,
        "business_goal": (
            patch.updated_business_goal if patch.updated_business_goal is not None else base_prd.business_goal
        ),
        "boundaries": (
            patch.updated_boundaries.model_dump(mode="json")
            if patch.updated_boundaries is not None
            else base_prd.boundaries.model_dump(mode="json")
        ),
        "modules": [m.model_dump(mode="json") for m in merged_modules],
        "required_static_assets": (
            list(patch.updated_required_static_assets)
            if patch.updated_required_static_assets is not None
            else list(base_prd.required_static_assets)
        ),
        "cross_module_flows": [f.model_dump(mode="json") for f in merged_flows],
        "e2e_acceptance_scenarios": (
            list(patch.updated_e2e_acceptance_scenarios)
            if patch.updated_e2e_acceptance_scenarios is not None
            else list(base_prd.e2e_acceptance_scenarios)
        ),
    }
    return PRDSpec.model_validate(merged_payload)


def validate_map_module_chunk(
    output: ModuleReverseOutput,
    *,
    expected_chunk_id: str,
    assigned_module_ids: Sequence[str],
) -> list[str]:
    """Validate that a Map-phase ModuleReverseOutput covers the exact assigned module set."""
    errors: list[str] = []
    if output.chunk_id != expected_chunk_id:
        errors.append(
            f"CHUNK_ID_MISMATCH: expected {expected_chunk_id!r}, got {output.chunk_id!r}"
        )
    actual_set = {m.entity_id for m in output.modules}
    expected_set = set(assigned_module_ids)
    missing = sorted(expected_set - actual_set)
    extra = sorted(actual_set - expected_set)
    if missing:
        errors.append(f"MAP_CHUNK_MISSING_MODULES: {missing}")
    if extra:
        errors.append(f"MAP_CHUNK_EXTRA_MODULES: {extra}")
    return errors


def reduce_reverse_prd(
    synthesis: PRDSynthesisOutput,
    mapped_modules: Sequence[ModuleSpec],
    *,
    version_tag: str,
    source_mode: str,
    pure_static_assets: Sequence[str],
) -> PRDSpec:
    """Deterministically assemble PRDSpec from Map modules + Reduce synthesis + authoritative static assets."""
    sorted_mods = sorted(mapped_modules, key=lambda m: m.entity_id)
    mod_ids = {m.entity_id for m in sorted_mods}
    derived_langs = sorted({m.language for m in sorted_mods})
    authoritative_assets = sorted({a.replace("\\", "/") for a in pure_static_assets} - mod_ids)

    return PRDSpec.model_validate(
        {
            "version_tag": version_tag,
            "source_mode": source_mode,
            "project_name": synthesis.project_name,
            "target_languages": derived_langs,
            "business_goal": synthesis.business_goal,
            "boundaries": synthesis.boundaries.model_dump(mode="json"),
            "modules": [m.model_dump(mode="json") for m in sorted_mods],
            "required_static_assets": authoritative_assets,
            "cross_module_flows": [f.model_dump(mode="json") for f in synthesis.cross_module_flows],
            "e2e_acceptance_scenarios": list(synthesis.e2e_acceptance_scenarios),
        }
    )


def validate_semantic_judgment_batch(
    batch: SemanticJudgmentBatch,
    *,
    expected_round_num: int,
    expected_chunk_id: str,
    expected_pairs: Sequence[tuple[str, str]],
) -> list[str]:
    """Verify exact 1:1 coverage of expected (entity_id, aspect) pairs."""
    errors: list[str] = []
    if batch.round_num != expected_round_num:
        errors.append(f"ROUND_NUM_MISMATCH: expected {expected_round_num}, got {batch.round_num}")
    if batch.chunk_id != expected_chunk_id:
        errors.append(f"CHUNK_ID_MISMATCH: expected {expected_chunk_id!r}, got {batch.chunk_id!r}")
    actual_pairs = {(j.entity_id, j.aspect) for j in batch.judgments}
    expected_set = {(str(p[0]), str(p[1])) for p in expected_pairs}
    missing = sorted(expected_set - actual_pairs)
    extra = sorted(actual_pairs - expected_set)
    if missing:
        errors.append(f"SEMANTIC_JUDGE_MISSING_PAIRS: {missing}")
    if extra:
        errors.append(f"SEMANTIC_JUDGE_EXTRA_PAIRS: {extra}")
    return errors


def validate_prd_against_canonical_schema(prd: PRDSpec) -> list[str]:
    """Deterministically verify a PRDSpec matches the unified fixed PRD Schema contract."""
    errors: list[str] = []
    if prd.schema_version != PRD_SCHEMA_VERSION:
        errors.append(
            f"PRD_SCHEMA_VERSION_MISMATCH: expected {PRD_SCHEMA_VERSION!r}, got {prd.schema_version!r}"
        )
    dumped = prd.model_dump(mode="json")
    missing_keys = [k for k in CANONICAL_PRD_TOP_KEYS if k not in dumped]
    if missing_keys:
        errors.append(f"PRD_SCHEMA_MISSING_TOP_KEYS: {missing_keys}")
    extra_keys = sorted(set(dumped.keys()) - set(CANONICAL_PRD_TOP_KEYS))
    if extra_keys:
        errors.append(f"PRD_SCHEMA_UNEXPECTED_TOP_KEYS: {extra_keys}")
    return errors


class ProtocolBroker:
    """Single-transaction idempotent dispatch broker, single-writer guard, and schema validator."""

    def __init__(self, ledger: CacheLedger) -> None:
        self.ledger = ledger

    def check_dispatch_for_submission(
        self,
        session_id: str,
        dispatch_id: str,
        conn: sqlite3.Connection,
    ) -> tuple[SubAgentDispatchPacket, ArtifactSubmissionResult | None]:
        """Inspect dispatch inside active BEGIN IMMEDIATE transaction; replay ACCEPTED idempotently."""
        row = self.ledger.get_dispatch_row(dispatch_id, conn=conn)
        if row is None or row["session_id"] != session_id:
            raise ProtocolBrokerError(
                "DISPATCH_NOT_FOUND",
                f"Dispatch {dispatch_id!r} not found in session {session_id!r}.",
            )
        packet = SubAgentDispatchPacket.model_validate_json(row["packet_json"])
        status = DispatchStatus(row["status"])
        if status == DispatchStatus.ACCEPTED:
            if not row["result_json"]:
                raise ProtocolBrokerError(
                    "MISSING_ACCEPTED_RESULT",
                    f"Accepted dispatch {dispatch_id!r} is missing persisted result.",
                )
            persisted = ArtifactSubmissionResult.model_validate_json(row["result_json"])
            replay = persisted.model_copy(
                update={
                    "dispatch_id": dispatch_id,
                    "dispatch_status": DispatchStatus.ACCEPTED,
                    "idempotent_replay": True,
                }
            )
            return packet, replay

        if status != DispatchStatus.PENDING:
            raise ProtocolBrokerError(
                "DISPATCH_NO_LONGER_ACTIVE",
                f"Dispatch {dispatch_id!r} has status {status.value}, not PENDING.",
            )
        return packet, None

    def assert_sandbox_dispatch_active(self, session_id: str, dispatch_id: str) -> SubAgentDispatchPacket:
        """Allow sandbox command execution ONLY for a PENDING AGENT_3_TIERED_TESTER dispatch."""
        row = self.ledger.get_dispatch_row(dispatch_id)
        if row is None or row["session_id"] != session_id:
            raise ProtocolBrokerError(
                "DISPATCH_NOT_FOUND",
                f"Dispatch {dispatch_id!r} not found in session {session_id!r}.",
            )
        status = DispatchStatus(row["status"])
        if status != DispatchStatus.PENDING:
            raise ProtocolBrokerError(
                "DISPATCH_NO_LONGER_ACTIVE",
                f"Sandbox execution denied: dispatch {dispatch_id!r} status is {status.value}.",
            )
        packet = SubAgentDispatchPacket.model_validate_json(row["packet_json"])
        if packet.agent_role != SubAgentRole.AGENT_3_TIERED_TESTER:
            raise ProtocolBrokerError(
                "SANDBOX_ROLE_FORBIDDEN",
                f"Sandbox execution only allowed for AGENT_3_TIERED_TESTER, not {packet.agent_role.value}.",
            )
        return packet

    def assert_single_writer_available(
        self,
        session_id: str,
        worktree_relpath: str,
        conn: sqlite3.Connection,
        *,
        exclude_dispatch_id: str | None = None,
    ) -> None:
        """Enforce single-writer serialization per worktree_relpath."""
        pending = self.ledger.list_pending_dispatches(session_id, conn=conn)
        for pkt in pending:
            if exclude_dispatch_id is not None and pkt.dispatch_id == exclude_dispatch_id:
                continue
            if pkt.write_mode != "read_only" and pkt.execution_workspace_relpath == worktree_relpath:
                raise ProtocolBrokerError(
                    "CONCURRENT_WRITER_BLOCKED",
                    f"Worktree {worktree_relpath!r} already has active writer dispatch {pkt.dispatch_id!r}.",
                )

    def parse_and_validate_artifact(
        self,
        packet: SubAgentDispatchPacket,
        artifact_json: str,
        *,
        authoritative_context: dict[str, Any] | None = None,
    ) -> tuple[BaseModel | None, list[str]]:
        """Parse artifact JSON, validate schema, and enforce authoritative context field locks."""
        schema_cls = SCHEMA_REGISTRY.get(packet.expected_schema_name)
        if schema_cls is None:
            return None, [f"UNKNOWN_SCHEMA: {packet.expected_schema_name!r}"]

        try:
            raw_obj = json.loads(artifact_json)
        except json.JSONDecodeError as exc:
            return None, [f"INVALID_JSON: {exc}"]

        try:
            parsed = schema_cls.model_validate(raw_obj)
        except ValidationError as exc:
            errs = [f"SCHEMA_VALIDATION_ERROR: {e['loc']}: {e['msg']}" for e in exc.errors()]
            return None, errs

        ctx = authoritative_context or {}
        lock_errors = self._check_authoritative_locks(packet, parsed, ctx)
        if lock_errors:
            return None, lock_errors
        return parsed, []

    def _check_authoritative_locks(
        self,
        packet: SubAgentDispatchPacket,
        parsed: BaseModel,
        ctx: dict[str, Any],
    ) -> list[str]:
        errors: list[str] = []

        if isinstance(parsed, TierTestReport):
            for field_name in ("tier", "target_entity_id", "language", "closure_hash", "contract_hash"):
                if field_name in ctx and ctx[field_name] is not None:
                    actual = getattr(parsed, field_name)
                    expected = ctx[field_name]
                    actual_val = actual.value if hasattr(actual, "value") else actual
                    expected_val = expected.value if hasattr(expected, "value") else expected
                    if actual_val != expected_val:
                        code = "TIER_MISMATCH" if field_name == "tier" else f"AUTHORITATIVE_{field_name.upper()}_MISMATCH"
                        errors.append(f"{code}: expected {expected_val!r}, got {actual_val!r}")

        elif isinstance(parsed, PRDSpec):
            errors.extend(validate_prd_against_canonical_schema(parsed))
            if "expected_version_tag" in ctx and parsed.version_tag != ctx["expected_version_tag"]:
                errors.append(
                    f"VERSION_TAG_MISMATCH: expected {ctx['expected_version_tag']!r}, got {parsed.version_tag!r}"
                )
            if "expected_source_mode" in ctx and parsed.source_mode != ctx["expected_source_mode"]:
                errors.append(
                    f"SOURCE_MODE_MISMATCH: expected {ctx['expected_source_mode']!r}, got {parsed.source_mode!r}"
                )

        elif isinstance(parsed, ReviewOutput):
            errors.extend(validate_prd_against_canonical_schema(parsed.decomposed_prd))
            if "expected_version_tag" in ctx and parsed.decomposed_prd.version_tag != ctx["expected_version_tag"]:
                errors.append(
                    f"VERSION_TAG_MISMATCH: expected {ctx['expected_version_tag']!r}, got {parsed.decomposed_prd.version_tag!r}"
                )
            if "expected_source_mode" in ctx and parsed.decomposed_prd.source_mode != ctx["expected_source_mode"]:
                errors.append(
                    f"SOURCE_MODE_MISMATCH: expected {ctx['expected_source_mode']!r}, got {parsed.decomposed_prd.source_mode!r}"
                )

        elif isinstance(parsed, ReviewPatchOutput):
            if "expected_version_tag" in ctx and parsed.prd_patch.target_version_tag != ctx["expected_version_tag"]:
                errors.append(
                    f"VERSION_TAG_MISMATCH: expected {ctx['expected_version_tag']!r}, got {parsed.prd_patch.target_version_tag!r}"
                )
            if "expected_source_mode" in ctx and parsed.prd_patch.target_source_mode != ctx["expected_source_mode"]:
                errors.append(
                    f"SOURCE_MODE_MISMATCH: expected {ctx['expected_source_mode']!r}, got {parsed.prd_patch.target_source_mode!r}"
                )
            if "expected_base_prd_sha256" in ctx and parsed.prd_patch.base_prd_sha256 != ctx["expected_base_prd_sha256"]:
                errors.append(
                    f"BASE_PRD_SHA256_MISMATCH: expected {ctx['expected_base_prd_sha256']!r}, got {parsed.prd_patch.base_prd_sha256!r}"
                )

        elif isinstance(parsed, PRDPatchProposal):
            if "expected_version_tag" in ctx and parsed.target_version_tag != ctx["expected_version_tag"]:
                errors.append(
                    f"VERSION_TAG_MISMATCH: expected {ctx['expected_version_tag']!r}, got {parsed.target_version_tag!r}"
                )
            if "expected_source_mode" in ctx and parsed.target_source_mode != ctx["expected_source_mode"]:
                errors.append(
                    f"SOURCE_MODE_MISMATCH: expected {ctx['expected_source_mode']!r}, got {parsed.target_source_mode!r}"
                )
            if "expected_base_prd_sha256" in ctx and parsed.base_prd_sha256 != ctx["expected_base_prd_sha256"]:
                errors.append(
                    f"BASE_PRD_SHA256_MISMATCH: expected {ctx['expected_base_prd_sha256']!r}, got {parsed.base_prd_sha256!r}"
                )

        elif isinstance(parsed, (BuildManifest, PatchCommitReport, AnnotationBatchOutput, DocsSynthesisOutput, FinalAssemblyOutput)):
            if parsed.workspace_relpath != packet.execution_workspace_relpath:
                errors.append(
                    f"WORKSPACE_RELPATH_MISMATCH: expected {packet.execution_workspace_relpath!r}, got {parsed.workspace_relpath!r}"
                )
            if isinstance(parsed, AnnotationBatchOutput) and "expected_chunk_id" in ctx:
                if parsed.chunk_id != ctx["expected_chunk_id"]:
                    errors.append(
                        f"CHUNK_ID_MISMATCH: expected {ctx['expected_chunk_id']!r}, got {parsed.chunk_id!r}"
                    )

        elif isinstance(parsed, ModuleReverseOutput):
            if "expected_chunk_id" in ctx and "assigned_module_ids" in ctx:
                errors.extend(
                    validate_map_module_chunk(
                        parsed,
                        expected_chunk_id=ctx["expected_chunk_id"],
                        assigned_module_ids=ctx["assigned_module_ids"],
                    )
                )

        elif isinstance(parsed, SemanticJudgmentBatch):
            if "expected_pairs" in ctx:
                errors.extend(
                    validate_semantic_judgment_batch(
                        parsed,
                        expected_round_num=ctx.get("expected_round_num", packet.round_num),
                        expected_chunk_id=ctx.get("expected_chunk_id", parsed.chunk_id),
                        expected_pairs=ctx["expected_pairs"],
                    )
                )

        return errors
