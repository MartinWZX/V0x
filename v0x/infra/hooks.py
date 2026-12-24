"""Five deterministic physical guard hooks (Hook 1 through Hook 5)."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from pathlib import Path
import tempfile
from typing import Literal, Sequence

from v0x.adapters.registry import AdapterRegistry
from v0x.core.schemas import (
    CrossModuleFlowSpec,
    HookExecutionResult,
    PRDSpec,
    TestTier,
)
from v0x.infra.ast_indexer import ASTIndex, index_repository_ast
from v0x.infra.code_stripper import strip_workspace_to_pure
from v0x.infra.privacy_scanner import scan_paths, scan_repository_privacy
from v0x.infra.worktree_manager import (
    inspect_worktree_changes,
    reset_worktree_atomic,
    verify_exact_case_relpath,
)

_MAX_T1_SLICE_BYTES = 12 * 1024  # 12 KiB max T1 slice including inlined private helpers
_MIN_FINAL_DOC_BYTES = 50
_CORE_REQUIRED_DOCS: frozenset[str] = frozenset({"README.md", "API_DOCS.md"})
_OPTIONAL_COMPANION_DOCS: frozenset[str] = frozenset(
    {"ARCHITECTURE.md", "DEPLOYMENT.md", "CHANGELOG.md", "LICENSE", "LICENSE.md"}
)


def _is_allowed_engineering_doc(relpath: str) -> bool:
    norm = relpath.replace("\\", "/")
    if norm.startswith(("docs/bootstrap_audit/", "docs/v0x_audit/")):
        return False
    if norm in _CORE_REQUIRED_DOCS or norm in _OPTIONAL_COMPANION_DOCS:
        return True
    if norm.startswith("docs/") and norm.endswith(".md"):
        return True
    return False


def _collect_neighbor_interface_contracts(
    target_module_ids: Sequence[str],
    ast_index: ASTIndex,
) -> str:
    """Collect public interface signatures of direct upstream & downstream modules (Window 5B)."""
    targets = set(target_module_ids)
    neighbors: set[str] = set()
    for mid in targets:
        neighbors.update(ast_index.module_dependencies.get(mid, set()))
    for mod, deps in ast_index.module_dependencies.items():
        if deps & targets:
            neighbors.add(mod)
    neighbors -= targets
    neighbors -= ast_index.empty_package_markers
    if not neighbors:
        return ""
    lines: list[str] = []
    for n_mod in sorted(neighbors):
        mod_sigs = [
            f"  {ast_index.signatures[eid]}"
            for eid, ent in sorted(ast_index.entities.items())
            if ent.file_path == n_mod
            and ent.entity_type in ("function", "type_container")
            and ent.visibility == "public"
            and eid in ast_index.signatures
        ]
        if mod_sigs:
            lines.append(f"# Interface contract: {n_mod}\n" + "\n".join(mod_sigs))
    return "\n\n".join(lines)


@dataclass
class TestSliceResult:
    """Result returned by Hook 2 (pre_test_slice_hook)."""

    hook_result: HookExecutionResult
    skipped: bool = False
    skip_reason: str = ""
    sliced_source: str = ""
    related_type_dtos: str = ""


# ==========================================
# Hook 1: post_strip_syntax_hook
# ==========================================


def post_strip_syntax_hook(
    pure_dir: Path,
    source_relpaths: Sequence[str],
    *,
    registry: AdapterRegistry | None = None,
) -> HookExecutionResult:
    """Hook 1: verify >= 1 executable source file and zero-write multi-language syntax validity."""
    resolved_pure = Path(pure_dir).resolve(strict=False)
    reg = registry or AdapterRegistry(resolved_pure)

    if not source_relpaths:
        return HookExecutionResult(
            hook_name="Hook1:post_strip_syntax",
            passed=False,
            message="Stripped pure workspace contains zero recognized executable source files.",
            blocked_items=["EMPTY_PURE_SOURCE_SET"],
        )

    grouped: dict[str, list[str]] = {}
    for rel in sorted(source_relpaths):
        fp = resolved_pure / rel
        raw = fp.read_bytes() if fp.is_file() else b""
        adapter = reg.resolve_for_file(rel, raw)
        if adapter is None:
            continue
        grouped.setdefault(adapter.language_id, []).append(rel)

    if not grouped:
        return HookExecutionResult(
            hook_name="Hook1:post_strip_syntax",
            passed=False,
            message="No source files matched a registered LanguageAdapter.",
            blocked_items=["UNRECOGNIZED_SOURCE_FILES"],
        )

    all_errors: list[str] = []
    for lang_id, rels in sorted(grouped.items()):
        adapter = reg.get_by_language(lang_id)
        if adapter is None:
            continue
        res = adapter.check_syntax(resolved_pure, rels)
        if not res.passed:
            all_errors.extend(res.errors)

    if all_errors:
        return HookExecutionResult(
            hook_name="Hook1:post_strip_syntax",
            passed=False,
            message=f"Syntax check failed with {len(all_errors)} error(s) in pure workspace.",
            blocked_items=all_errors,
        )

    return HookExecutionResult(
        hook_name="Hook1:post_strip_syntax",
        passed=True,
        message=f"Syntax check passed across {len(source_relpaths)} stripped source file(s).",
        blocked_items=[],
    )


# ==========================================
# Hook 2: pre_test_slice_hook
# ==========================================


def pre_test_slice_hook(
    pure_dir: Path,
    tier: TestTier,
    target_entity_id: str,
    ast_index: ASTIndex,
    v0_prd: PRDSpec,
    *,
    flow: CrossModuleFlowSpec | None = None,
) -> TestSliceResult:
    """Hook 2: exact case validation, missing entity fast-fail, abstract/empty-init skip, and T1 BFS helper inlining."""
    resolved_pure = Path(pure_dir).resolve(strict=False)
    v0_module_ids = {m.entity_id for m in v0_prd.modules}

    if tier == TestTier.T3_CROSS_MODULE:
        if flow is None:
            return TestSliceResult(
                hook_result=HookExecutionResult(
                    hook_name="Hook2:pre_test_slice",
                    passed=False,
                    message=f"Missing CrossModuleFlowSpec for {target_entity_id}.",
                    blocked_items=[f"MISSING_FLOW_SPEC: {target_entity_id}"],
                )
            )
        missing: list[str] = []
        chunks: list[str] = []
        for mid in flow.ordered_modules:
            if mid not in ast_index.entities:
                missing.append(f"MISSING_V0_ENTITY_IN_PURE: {mid}")
                continue
            if not verify_exact_case_relpath(resolved_pure, mid):
                missing.append(f"PATH_CASE_MISMATCH: {mid}")
                continue
            content = (resolved_pure / mid).read_text(encoding="utf-8", errors="replace")
            chunks.append(f"# === {mid} ===\n{content}")
        if missing:
            return TestSliceResult(
                hook_result=HookExecutionResult(
                    hook_name="Hook2:pre_test_slice",
                    passed=False,
                    message="Cross-module flow references missing or case-mismatched modules.",
                    blocked_items=missing,
                )
            )
        return TestSliceResult(
            hook_result=HookExecutionResult(
                hook_name="Hook2:pre_test_slice",
                passed=True,
                message=f"Prepared T3 slice for flow {flow.flow_id}.",
            ),
            sliced_source="\n\n".join(chunks),
            related_type_dtos=_collect_neighbor_interface_contracts(flow.ordered_modules, ast_index),
        )

    if tier == TestTier.T5_PROJECT_E2E:
        missing_mods: list[str] = []
        for mid in sorted(v0_module_ids):
            if mid not in ast_index.entities:
                missing_mods.append(f"MISSING_V0_ENTITY_IN_PURE: {mid}")
            elif not verify_exact_case_relpath(resolved_pure, mid):
                missing_mods.append(f"PATH_CASE_MISMATCH: {mid}")
        if missing_mods:
            return TestSliceResult(
                hook_result=HookExecutionResult(
                    hook_name="Hook2:pre_test_slice",
                    passed=False,
                    message="Project E2E slice missing required v0 modules.",
                    blocked_items=missing_mods,
                )
            )
        # Window 5C: pure black-box E2E — ZERO internal source code, ONLY external contracts & acceptance criteria
        ext_contracts: list[str] = [
            f"Project: {v0_prd.project_name}",
            f"Business Goal: {v0_prd.business_goal}",
            "Positive Boundaries:\n" + "\n".join(f"- {b}" for b in v0_prd.boundaries.positive_boundaries),
            "Negative Boundaries:\n" + "\n".join(f"- {b}" for b in v0_prd.boundaries.negative_boundaries),
            "E2E Acceptance Criteria:\n" + "\n".join(f"- {s}" for s in v0_prd.e2e_acceptance_scenarios),
            "External Entrypoints / Modules:\n" + "\n".join(f"- {m}" for m in sorted(v0_module_ids)),
        ]
        if v0_prd.cross_module_flows:
            ext_contracts.append(
                "Cross-Module Contracts:\n"
                + "\n".join(
                    f"- {fl.flow_id}: in={fl.input_payload_contract} | out={fl.expected_output_contract}"
                    for fl in v0_prd.cross_module_flows
                )
            )
        return TestSliceResult(
            hook_result=HookExecutionResult(
                hook_name="Hook2:pre_test_slice",
                passed=True,
                message="Prepared T5 black-box E2E slice (internal source hidden).",
            ),
            sliced_source="\n\n".join(ext_contracts),
        )

    # T1, T2, T4 target an entity in ast_index
    ent = ast_index.entities.get(target_entity_id)
    if ent is None:
        return TestSliceResult(
            hook_result=HookExecutionResult(
                hook_name="Hook2:pre_test_slice",
                passed=False,
                message=f"Target entity missing in pure workspace: {target_entity_id}",
                blocked_items=[f"MISSING_V0_ENTITY_IN_PURE: {target_entity_id}"],
            )
        )

    if not verify_exact_case_relpath(resolved_pure, ent.file_path):
        return TestSliceResult(
            hook_result=HookExecutionResult(
                hook_name="Hook2:pre_test_slice",
                passed=False,
                message=f"Path case mismatch on disk for {ent.file_path}",
                blocked_items=[f"PATH_CASE_MISMATCH: {ent.file_path}"],
            )
        )

    # Skip pure abstract/interface or undeclared empty __init__.py
    if ent.is_abstract_or_interface:
        return TestSliceResult(
            hook_result=HookExecutionResult(
                hook_name="Hook2:pre_test_slice",
                passed=True,
                message=f"Skipped abstract/interface entity {target_entity_id}.",
            ),
            skipped=True,
            skip_reason="ABSTRACT_OR_INTERFACE",
        )
    if ent.is_empty_package_marker and target_entity_id not in v0_module_ids:
        return TestSliceResult(
            hook_result=HookExecutionResult(
                hook_name="Hook2:pre_test_slice",
                passed=True,
                message=f"Skipped undeclared empty package marker {target_entity_id}.",
            ),
            skipped=True,
            skip_reason="EMPTY_PACKAGE_MARKER",
        )

    raw_bytes = (resolved_pure / ent.file_path).read_bytes()
    dtos: list[str] = []
    if ent.owner_type_id and ent.owner_type_id in ast_index.type_fields:
        dtos.append(ast_index.type_fields[ent.owner_type_id].dto_summary)
    elif ent.entity_type == "type_container" and ent.entity_id in ast_index.type_fields:
        dtos.append(ast_index.type_fields[ent.entity_id].dto_summary)

    if tier == TestTier.T4_MODULE:
        sliced = raw_bytes.decode("utf-8", errors="replace")
        neighbor_contracts = _collect_neighbor_interface_contracts([ent.file_path], ast_index)
        if neighbor_contracts:
            dtos.append(neighbor_contracts)
    elif tier == TestTier.T2_TYPE_CONTAINER:
        span = ast_index.stripped_byte_spans.get(target_entity_id)
        sliced = (
            raw_bytes[span[0] : span[1]].decode("utf-8", errors="replace")
            if span is not None
            else raw_bytes.decode("utf-8", errors="replace")
        )
    else:
        # T1_FUNCTION: extract target function + BFS inline same-file private helpers (<= 12 KiB)
        ordered_ids: list[str] = [target_entity_id]
        visited: set[str] = {target_entity_id}
        queue: deque[str] = deque([target_entity_id])
        while queue:
            cur = queue.popleft()
            for callee in sorted(ast_index.direct_static_edges.get(cur, set())):
                if callee in visited:
                    continue
                c_ent = ast_index.entities.get(callee)
                if (
                    c_ent is not None
                    and c_ent.file_path == ent.file_path
                    and c_ent.visibility == "private"
                    and c_ent.entity_type == "function"
                ):
                    visited.add(callee)
                    ordered_ids.append(callee)
                    queue.append(callee)

        parts: list[str] = []
        used_bytes = 0
        for eid in ordered_ids:
            span = ast_index.stripped_byte_spans.get(eid)
            if span is None:
                continue
            snippet_bytes = raw_bytes[span[0] : span[1]]
            if parts and used_bytes + len(snippet_bytes) > _MAX_T1_SLICE_BYTES:
                break
            parts.append(snippet_bytes.decode("utf-8", errors="replace"))
            used_bytes += len(snippet_bytes)
        sliced = "\n\n".join(parts) if parts else raw_bytes.decode("utf-8", errors="replace")

    return TestSliceResult(
        hook_result=HookExecutionResult(
            hook_name="Hook2:pre_test_slice",
            passed=True,
            message=f"Prepared {tier.value} slice for {target_entity_id}.",
        ),
        sliced_source=sliced,
        related_type_dtos="\n\n".join(dtos),
    )


# ==========================================
# Hook 3: post_patch_freeze_gate_hook
# ==========================================


def post_patch_freeze_gate_hook(
    repo_root: Path,
    wt_path: Path,
    *,
    expected_branch: str,
    expected_main_head: str,
    base_commit_sha: str,
    write_mode: Literal["scoped_paths", "workspace_all"],
    allowed_write_relpaths: Sequence[str],
    allowed_delete_relpaths: Sequence[str],
    frozen_entity_ids: Sequence[str],
    baseline_ast: ASTIndex,
    registry: AdapterRegistry | None = None,
    auto_reset_on_fail: bool = True,
) -> HookExecutionResult:
    """Hook 3: 4-state guard, strict write/delete split, 4D full-repo freeze gate, syntax & privacy gate."""
    resolved_wt = Path(wt_path).resolve(strict=False)
    reg = registry or AdapterRegistry(resolved_wt)
    blocked: list[str] = []

    def _fail(msg: str) -> HookExecutionResult:
        if auto_reset_on_fail:
            reset_worktree_atomic(resolved_wt, expected_branch, base_commit_sha)
        return HookExecutionResult(
            hook_name="Hook3:post_patch_freeze_gate",
            passed=False,
            message=msg,
            blocked_items=blocked,
        )

    # 1. Four-state worktree inspection
    changes = inspect_worktree_changes(
        repo_root,
        resolved_wt,
        expected_branch=expected_branch,
        expected_main_head=expected_main_head,
        base_commit_sha=base_commit_sha,
    )
    if not changes.is_valid:
        blocked.extend(changes.violations)
        return _fail("Worktree four-state integrity check failed; rolled back atomically.")

    written_files = sorted(set(changes.modified) | set(changes.created))
    deleted_files = sorted(set(changes.deleted))

    # 2. Strict write/delete allowlist separation (NO truthiness short-circuit on empty write_set!)
    if write_mode == "scoped_paths":
        write_set = {p.replace("\\", "/") for p in allowed_write_relpaths}
        delete_set = {p.replace("\\", "/") for p in allowed_delete_relpaths}
        for rel in written_files:
            if rel not in write_set:
                blocked.append(f"WRITE_OUTSIDE_ALLOWLIST: {rel}")
        for rel in deleted_files:
            if rel not in delete_set:
                blocked.append(f"DELETE_OUTSIDE_ALLOWLIST: {rel}")
        if blocked:
            return _fail("Patch violated write/delete allowlist boundaries; rolled back atomically.")

    # 3. Zero-write syntax gate on all modified/created recognized source files
    grouped_syntax: dict[str, list[str]] = {}
    for rel in written_files:
        fp = resolved_wt / rel
        if not fp.is_file():
            continue
        raw = fp.read_bytes()
        adapter = reg.resolve_for_file(rel, raw)
        if adapter is not None:
            grouped_syntax.setdefault(adapter.language_id, []).append(rel)

    for lang_id, rels in sorted(grouped_syntax.items()):
        adapter = reg.get_by_language(lang_id)
        if adapter is None:
            continue
        syn = adapter.check_syntax(resolved_wt, rels)
        if not syn.passed:
            blocked.extend(syn.errors)
    if blocked:
        return _fail("Modified files failed syntax verification; rolled back atomically.")

    # 4. Full-repo 4D Freeze Gate
    if frozen_entity_ids:
        new_ast = index_repository_ast(resolved_wt, registry=reg)
        frozen_modules: set[str] = set()

        for fid in sorted(set(frozen_entity_ids)):
            base_ent = baseline_ast.entities.get(fid)
            if base_ent is None:
                continue
            frozen_modules.add(base_ent.file_path)
            new_ent = new_ast.entities.get(fid)
            # Dim 1: Entity self_hash
            if new_ent is None:
                blocked.append(f"FROZEN_ENTITY_DELETED: {fid}")
                continue
            if new_ent.self_hash != base_ent.self_hash:
                blocked.append(f"FROZEN_ENTITY_MUTATED: {fid}")

            # Dim 4: Single-field protection via Pass-2 resolved owner_type_id + referenced_owner_fields
            if base_ent.entity_type == "function" and base_ent.owner_type_id:
                owner_id = base_ent.owner_type_id
                base_tf = baseline_ast.type_fields.get(owner_id)
                new_tf = new_ast.type_fields.get(owner_id)
                if base_tf is not None:
                    if new_tf is None:
                        blocked.append(f"FROZEN_OWNER_TYPE_DELETED: {owner_id} (required by {fid})")
                    else:
                        if new_tf.bases_and_generics_hash != base_tf.bases_and_generics_hash:
                            blocked.append(f"FROZEN_OWNER_TYPE_BASES_MUTATED: {owner_id} (required by {fid})")
                        for fld in base_ent.referenced_owner_fields:
                            if fld in base_tf.fields_hash_map:
                                if new_tf.fields_hash_map.get(fld) != base_tf.fields_hash_map[fld]:
                                    blocked.append(
                                        f"FROZEN_OWNER_FIELD_MUTATED: {owner_id}.{fld} (referenced by {fid})"
                                    )

        # Dim 2 & Dim 3: Atomic imports & fine-grained module_constants_hash_map on frozen modules
        for mod_fp in sorted(frozen_modules):
            base_pre = baseline_ast.module_preambles.get(mod_fp)
            new_pre = new_ast.module_preambles.get(mod_fp)
            if base_pre is None:
                continue
            if new_pre is None:
                blocked.append(f"FROZEN_MODULE_DELETED: {mod_fp}")
                continue
            # Dim 2: Existing atomic import bindings must remain intact (new bindings allowed; new wildcard forbidden)
            new_imp_set = set(new_pre.import_bindings)
            for imp in base_pre.import_bindings:
                if imp not in new_imp_set:
                    blocked.append(f"FROZEN_MODULE_IMPORT_MUTATED: {mod_fp} missing {imp!r}")
            if not base_pre.has_wildcard_import and new_pre.has_wildcard_import:
                blocked.append(f"FROZEN_MODULE_WILDCARD_IMPORT_ADDED: {mod_fp}")

            # Dim 3: module_constants_hash_map — ALLOW new constants, BLOCK modifying/deleting existing ones
            for cname, old_hash in sorted(base_pre.module_constants_hash_map.items()):
                if new_pre.module_constants_hash_map.get(cname) != old_hash:
                    blocked.append(f"FROZEN_MODULE_CONSTANT_MUTATED: {mod_fp}::{cname}")

        if blocked:
            return _fail("Patch violated 4D full-repo freeze closure; rolled back atomically.")

    # 5. Pre-commit privacy gate on written files
    if written_files:
        priv = scan_paths(resolved_wt, written_files)
        if not priv.passed:
            for v in priv.violations:
                blocked.append(f"PRIVACY_VIOLATION[{v.category}]: {v.file_relpath}:{v.line_number or 0}")
            return _fail("Patch failed pre-commit privacy gate; rolled back atomically.")

    return HookExecutionResult(
        hook_name="Hook3:post_patch_freeze_gate",
        passed=True,
        message=f"Hook 3 passed ({len(written_files)} written, {len(deleted_files)} deleted, {len(frozen_entity_ids)} frozen protected).",
        blocked_items=[],
    )


# ==========================================
# Hook 4: post_assembly_integrity_hook
# ==========================================


def post_assembly_integrity_hook(
    repo_root: Path,
    wt_path: Path,
    *,
    expected_branch: str,
    expected_main_head: str,
    batch_base_sha: str,
    assembly_mode: Literal["annotate_batch", "finalize_docs", "single_shot"],
    assigned_source_relpaths: Sequence[str],
    pure_final_dir: Path,
    pure_final_ast: ASTIndex,
    pure_final_functional_assets_hash: str,
    v0_prd: PRDSpec,
    registry: AdapterRegistry | None = None,
    auto_reset_on_fail: bool = True,
    expected_pure_final_tree_hash: str | None = None,
) -> HookExecutionResult:
    """Hook 4: dual-anchor AST & static-asset integrity verification for final assembly."""
    resolved_wt = Path(wt_path).resolve(strict=False)
    reg = registry or AdapterRegistry(resolved_wt)
    blocked: list[str] = []

    def _fail(msg: str) -> HookExecutionResult:
        if auto_reset_on_fail:
            reset_worktree_atomic(resolved_wt, expected_branch, batch_base_sha)
        return HookExecutionResult(
            hook_name="Hook4:post_assembly_integrity",
            passed=False,
            message=msg,
            blocked_items=blocked,
        )

    # 1. Four-state worktree inspection
    changes = inspect_worktree_changes(
        repo_root,
        resolved_wt,
        expected_branch=expected_branch,
        expected_main_head=expected_main_head,
        base_commit_sha=batch_base_sha,
    )
    if not changes.is_valid:
        blocked.extend(changes.violations)
        return _fail("Assembly worktree failed four-state check; rolled back atomically.")

    if changes.deleted:
        for rel in changes.deleted:
            blocked.append(f"ASSEMBLY_DELETE_FORBIDDEN: {rel}")
        return _fail("Agent 7 is forbidden from deleting files; rolled back atomically.")

    touched = set(changes.modified) | set(changes.created)
    assigned_set = {p.replace("\\", "/") for p in assigned_source_relpaths}
    doc_files = set(_CORE_REQUIRED_DOCS)

    # Forbid writing into audit directories (deterministic visualizer owns those)
    for rel in sorted(touched):
        if rel.startswith(("docs/bootstrap_audit/", "docs/v0x_audit/")):
            blocked.append(f"AUDIT_DIR_WRITE_FORBIDDEN: {rel}")

    # Forbid touching undeclared empty __init__.py package markers
    v0_mod_ids = {m.entity_id for m in v0_prd.modules}
    undeclared_empty = pure_final_ast.empty_package_markers - v0_mod_ids
    for rel in sorted(touched & undeclared_empty):
        blocked.append(f"EMPTY_INIT_MODIFICATION_FORBIDDEN: {rel}")

    # 2. Three-mode exact file set equation (optional companion engineering docs permitted in finalize_docs/single_shot)
    if assembly_mode == "annotate_batch":
        if not touched:
            blocked.append("EMPTY_ANNOTATION_BATCH")
        for rel in sorted(touched):
            if _is_allowed_engineering_doc(rel):
                blocked.append(f"DOCS_FORBIDDEN_IN_ANNOTATE_BATCH: {rel}")
            elif rel not in assigned_set:
                blocked.append(f"FILE_OUTSIDE_ASSIGNED_BATCH: {rel}")
    elif assembly_mode == "finalize_docs":
        for rel in sorted(touched):
            if not _is_allowed_engineering_doc(rel):
                blocked.append(f"SOURCE_EDIT_FORBIDDEN_IN_FINALIZE_DOCS: {rel}")
        for doc_rel in sorted(doc_files):
            dp = resolved_wt / doc_rel
            if not dp.is_file() or dp.stat().st_size < _MIN_FINAL_DOC_BYTES:
                blocked.append(f"MISSING_OR_SHORT_DOC: {doc_rel} (< {_MIN_FINAL_DOC_BYTES} bytes)")
    else:  # single_shot
        for rel in sorted(touched):
            if not _is_allowed_engineering_doc(rel) and rel not in assigned_set:
                blocked.append(f"FILE_OUTSIDE_ASSIGNED_BATCH: {rel}")
        for doc_rel in sorted(doc_files):
            dp = resolved_wt / doc_rel
            if not dp.is_file() or dp.stat().st_size < _MIN_FINAL_DOC_BYTES:
                blocked.append(f"MISSING_OR_SHORT_DOC: {doc_rel} (< {_MIN_FINAL_DOC_BYTES} bytes)")

    if blocked:
        return _fail("Assembly violated mode file-set constraints; rolled back atomically.")

    # 3. Re-strip assembled worktree passing v0_prd.required_static_assets (Invariant #23!)
    with tempfile.TemporaryDirectory(prefix="v0x-hook4-restrip-") as tmp_str:
        restrip_dir = Path(tmp_str) / "pure"
        re_strip = strip_workspace_to_pure(
            resolved_wt,
            restrip_dir,
            registry=reg,
            extra_static_assets=v0_prd.required_static_assets,
        )
        if re_strip.functional_assets_hash != pure_final_functional_assets_hash:
            blocked.append(
                f"FUNCTIONAL_ASSETS_HASH_DRIFTED: expected {pure_final_functional_assets_hash}, got {re_strip.functional_assets_hash}"
            )
        if expected_pure_final_tree_hash and re_strip.pure_tree_hash != expected_pure_final_tree_hash:
            blocked.append(
                f"PURE_FINAL_TREE_HASH_DRIFTED: expected {expected_pure_final_tree_hash}, got {re_strip.pure_tree_hash}"
            )

        if set(re_strip.source_files) != set(pure_final_ast.source_files):
            added = sorted(set(re_strip.source_files) - set(pure_final_ast.source_files))
            removed = sorted(set(pure_final_ast.source_files) - set(re_strip.source_files))
            blocked.append(f"ASSEMBLY_SOURCE_SET_DRIFTED: added={added}, removed={removed}")
        else:
            re_ast = index_repository_ast(restrip_dir, registry=reg, explicit_files=re_strip.source_files)
            for rel, expected_mod_hash in sorted(pure_final_ast.module_ast_hashes.items()):
                if re_ast.module_ast_hashes.get(rel) != expected_mod_hash:
                    blocked.append(f"ASSEMBLY_MODULE_AST_DRIFTED: {rel}")

            if set(re_ast.entities.keys()) != set(pure_final_ast.entities.keys()):
                blocked.append("ASSEMBLY_ENTITY_SET_DRIFTED")
            else:
                for eid, base_ent in sorted(pure_final_ast.entities.items()):
                    if re_ast.entities[eid].self_hash != base_ent.self_hash:
                        blocked.append(f"ASSEMBLY_ENTITY_SELF_HASH_DRIFTED: {eid}")

    if blocked:
        return _fail("Assembly altered executable logic or static assets relative to pure/round-final; rolled back.")

    # 4. Privacy gate across modified source & generated docs
    if touched:
        priv = scan_paths(resolved_wt, sorted(touched))
        if not priv.passed:
            for v in priv.violations:
                blocked.append(f"PRIVACY_VIOLATION[{v.category}]: {v.file_relpath}:{v.line_number or 0}")
            return _fail("Assembly output failed privacy scan; rolled back atomically.")

    return HookExecutionResult(
        hook_name="Hook4:post_assembly_integrity",
        passed=True,
        message=f"Hook 4 passed ({assembly_mode}, {len(touched)} file(s) verified against pure/round-final).",
        blocked_items=[],
    )


# ==========================================
# Hook 5: pre_push_privacy_and_security_guard_hook
# ==========================================


def pre_push_privacy_and_security_guard_hook(
    repo_root: Path,
    *,
    commit_message: str = "",
    tag_name: str = "",
    summary: str = "",
) -> HookExecutionResult:
    """Hook 5: zero-exemption pre-push privacy and security guard."""
    extra: list[tuple[str, str]] = []
    if commit_message:
        extra.append(("<commit_message>", commit_message))
    if tag_name:
        extra.append(("<tag_name>", tag_name))
    if summary:
        extra.append(("<summary>", summary))
    report = scan_repository_privacy(repo_root, extra_texts=extra or None)
    if not report.passed:
        blocked = [
            f"{v.category}:{v.file_relpath}:{v.line_number or 0} ({v.redacted_snippet})"
            for v in report.violations
        ]
        return HookExecutionResult(
            hook_name="Hook5:pre_push_privacy_guard",
            passed=False,
            message=f"Privacy guard blocked push with {len(report.violations)} violation(s).",
            blocked_items=blocked,
        )
    return HookExecutionResult(
        hook_name="Hook5:pre_push_privacy_guard",
        passed=True,
        message=f"Privacy guard passed across {report.scanned_files_count} publishable file(s).",
        blocked_items=[],
    )
