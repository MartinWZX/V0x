"""Full-repo reachable private helpers, cycle-safe call collapsing, 4D freeze closure, and Dual-Diff."""

from __future__ import annotations

from collections import deque
from pathlib import Path
from typing import Iterable, Sequence

from v0x.core.schemas import (
    DiffItem,
    PRDSpec,
    PatchWorkOrder,
    SemanticVerdict,
    TierTestReport,
    extract_base_symbol_name,
)
from v0x.infra.ast_indexer import ASTIndex
from v0x.infra.code_stripper import INFRA_MANIFEST_GLOBS, RUNTIME_STATIC_ASSET_GLOBS, matches_any_glob

_MAX_COMPRESSED_VN_CHARS = 24_000


def _collect_prd_entity_maps(
    prd: PRDSpec,
) -> tuple[dict[str, str], dict[str, set[str]], dict[str, set[str]]]:
    """Return (entity_kind_map, module_deps_map, callable_calls_map) from a PRDSpec."""
    kinds: dict[str, str] = {}
    mod_deps: dict[str, set[str]] = {}
    calls: dict[str, set[str]] = {}

    for mod in prd.modules:
        kinds[mod.entity_id] = "module"
        mod_deps[mod.entity_id] = set(mod.dependencies)
        for fn in mod.functions:
            kinds[fn.entity_id] = "function"
            calls[fn.entity_id] = set(fn.calls)
        for tc in mod.types:
            kinds[tc.entity_id] = "type_container"
            for m in tc.methods:
                kinds[m.entity_id] = "function"
                calls[m.entity_id] = set(m.calls)
    return kinds, mod_deps, calls


def find_reachable_private_helpers(
    anchor_entity_ids: Iterable[str],
    ast_index: ASTIndex,
    *,
    redundant_entity_ids: set[str] | None = None,
) -> set[str]:
    """Full-repository BFS along direct_static_edges finding all reachable non-REDUNDANT private helpers."""
    redundant = redundant_entity_ids or set()
    seeds = [eid for eid in anchor_entity_ids if eid in ast_index.entities and eid not in redundant]
    visited: set[str] = set(seeds)
    reachable_private: set[str] = set()
    queue: deque[str] = deque(seeds)

    while queue:
        cur = queue.popleft()
        for callee in sorted(ast_index.direct_static_edges.get(cur, set())):
            if callee in visited or callee in redundant:
                continue
            ent = ast_index.entities.get(callee)
            if ent is None:
                continue
            if ent.visibility == "private":
                visited.add(callee)
                reachable_private.add(callee)
                queue.append(callee)
    return reachable_private


def collapse_private_helpers(
    source_entity_id: str,
    ast_index: ASTIndex,
    *,
    public_anchor_ids: set[str] | None = None,
) -> set[str]:
    """Cycle-safe call-graph collapsing through intermediate private helpers."""
    anchors = public_anchor_ids or set()
    collapsed_targets: set[str] = set()
    visited_private: set[str] = set()
    queue: deque[str] = deque(sorted(ast_index.direct_static_edges.get(source_entity_id, set())))

    while queue:
        callee = queue.popleft()
        if callee == source_entity_id:
            continue
        ent = ast_index.entities.get(callee)
        if ent is None:
            continue
        if ent.visibility == "private" and callee not in anchors:
            if callee in visited_private:
                continue
            visited_private.add(callee)
            for nxt in sorted(ast_index.direct_static_edges.get(callee, set())):
                if nxt not in visited_private:
                    queue.append(nxt)
        else:
            collapsed_targets.add(callee)
    return collapsed_targets


def _overload_group_key(entity_id: str, owner_type_id: str | None, file_path: str) -> tuple[str, str]:
    scope = owner_type_id if owner_type_id else file_path
    return (scope, extract_base_symbol_name(entity_id))


def compute_full_repo_freeze_closure(
    passed_entity_ids: Iterable[str],
    ast_index: ASTIndex,
    *,
    redundant_entity_ids: set[str] | None = None,
) -> list[str]:
    """Compute leak-free full-repo 4D freeze closure via fixed-point recomputation from core_frozen.

    Each fixed-point iteration recomputes `derived_helpers` fresh from `core_frozen` to eliminate
    stale helper leakage when an upper-level container/module is demoted.
    """
    redundant = redundant_entity_ids or set()
    core_frozen: set[str] = {
        eid
        for eid in passed_entity_ids
        if eid in ast_index.entities and eid not in redundant
    }

    # Pre-index overload groups and container/module children
    overload_groups: dict[tuple[str, str], list[str]] = {}
    type_members: dict[str, list[str]] = {}
    module_children: dict[str, list[str]] = {}

    for eid, ent in ast_index.entities.items():
        if eid in redundant:
            continue
        if ent.entity_type == "function":
            gk = _overload_group_key(eid, ent.owner_type_id, ent.file_path)
            overload_groups.setdefault(gk, []).append(eid)
            if ent.owner_type_id:
                type_members.setdefault(ent.owner_type_id, []).append(eid)
            module_children.setdefault(ent.file_path, []).append(eid)
        elif ent.entity_type == "type_container":
            module_children.setdefault(ent.file_path, []).append(eid)

    while True:
        # Step 1: Recompute derived private helpers fresh from core_frozen (leak-free!)
        derived_helpers = find_reachable_private_helpers(
            core_frozen,
            ast_index,
            redundant_entity_ids=redundant,
        )
        working = set(core_frozen) | derived_helpers

        # Step 2: Joint overload-group protection (if concrete member is frozen, protect all @overload stubs too)
        changed_core = False
        overload_additions: set[str] = set()
        for _gk, members in overload_groups.items():
            if len(members) <= 1:
                continue
            stubs = [m for m in members if "[overload#" in m]
            concretes = [m for m in members if "[overload#" not in m]
            if concretes and all(c in working for c in concretes):
                overload_additions.update(stubs)
            elif any(m in core_frozen for m in stubs) and not all(c in working for c in concretes):
                # Do not freeze isolated stubs if their concrete implementation failed/not frozen
                for st in stubs:
                    if st in core_frozen:
                        core_frozen.discard(st)
                        changed_core = True
        working |= overload_additions

        # Step 3: Parent container & module hierarchical closure check
        # If a type_container is in core_frozen but has an unfrozen concrete member, demote the container
        for eid in list(core_frozen):
            ent = ast_index.entities[eid]
            if ent.entity_type == "type_container":
                members = [
                    m
                    for m in type_members.get(eid, [])
                    if not ast_index.entities[m].is_abstract_or_interface
                ]
                if any(m not in working for m in members):
                    core_frozen.discard(eid)
                    changed_core = True
            elif ent.entity_type == "module":
                children = [
                    c
                    for c in module_children.get(eid, [])
                    if not ast_index.entities[c].is_abstract_or_interface
                ]
                if any(c not in working for c in children):
                    core_frozen.discard(eid)
                    changed_core = True

        if not changed_core:
            return sorted(working)


def compute_structural_diffs(
    target_prd: PRDSpec,
    ast_idx: ASTIndex,
    *,
    is_evolution: bool = False,
) -> list[DiffItem]:
    """Deterministic structural & cycle-safe collapsed call-graph diff (2 positional args, Invariant #14)."""
    prd_kinds, prd_mod_deps, prd_calls = _collect_prd_entity_maps(target_prd)
    prd_ids = set(prd_kinds.keys())
    prd_mod_ids = {m.entity_id for m in target_prd.modules}
    aspect_label = "evolution_delta" if is_evolution else "structure"

    diffs: list[DiffItem] = []
    seq = 0

    def _next_id(prefix: str) -> str:
        nonlocal seq
        seq += 1
        return f"{prefix}-{seq}"

    # 1. MISSING entities declared in target_prd but absent in ast_idx
    for eid in sorted(prd_ids):
        if eid not in ast_idx.entities:
            diffs.append(
                DiffItem(
                    diff_id=_next_id("diff"),
                    entity_id=eid,
                    aspect=aspect_label,  # type: ignore[arg-type]
                    verdict=SemanticVerdict.MISSING,
                    expected_spec=f"{prd_kinds[eid]} {eid} declared in {target_prd.version_tag}",
                    actual_spec="ABSENT",
                    rationale=f"Target entity {eid} is missing in current codebase.",
                )
            )

    # 2. REDUNDANT entities present in ast_idx but absent in target_prd
    # Exempt undeclared empty __init__.py package markers AND full-repo reachable private helpers!
    reachable_private = find_reachable_private_helpers(prd_ids, ast_idx)
    for eid in sorted(ast_idx.entities.keys()):
        if eid in prd_ids:
            continue
        ent = ast_idx.entities[eid]
        if ent.is_empty_package_marker and eid not in prd_mod_ids:
            continue
        if ent.visibility == "private" and eid in reachable_private:
            continue
        # Also exempt private members of an expected type if reachable or private helper
        diffs.append(
            DiffItem(
                diff_id=_next_id("diff"),
                entity_id=eid,
                aspect=aspect_label,  # type: ignore[arg-type]
                verdict=SemanticVerdict.REDUNDANT,
                expected_spec="NOT_DECLARED",
                actual_spec=f"{ent.entity_type} {eid} ({ent.visibility})",
                rationale=f"Undeclared {'private unreachable' if ent.visibility == 'private' else 'public'} entity {eid} not in {target_prd.version_tag}.",
            )
        )

    # 3. Module dependencies & cycle-safe collapsed call edges
    if not is_evolution:
        for mod_id, expected_deps in sorted(prd_mod_deps.items()):
            if mod_id not in ast_idx.entities:
                continue
            actual_deps = ast_idx.module_dependencies.get(mod_id, set()) & prd_mod_ids
            for dep in sorted(expected_deps - actual_deps):
                diffs.append(
                    DiffItem(
                        diff_id=_next_id("diff"),
                        entity_id=mod_id,
                        aspect="dependency",
                        verdict=SemanticVerdict.MISSING,
                        expected_spec=f"{mod_id} -> {dep}",
                        actual_spec=f"{mod_id} -> {sorted(actual_deps)}",
                        rationale=f"Module {mod_id} is missing expected dependency on {dep}.",
                    )
                )

        for fn_id, expected_calls in sorted(prd_calls.items()):
            if fn_id not in ast_idx.entities:
                continue
            collapsed_actual = collapse_private_helpers(fn_id, ast_idx, public_anchor_ids=prd_ids)
            for exp_callee in sorted(expected_calls - collapsed_actual):
                diffs.append(
                    DiffItem(
                        diff_id=_next_id("diff"),
                        entity_id=fn_id,
                        aspect="dependency",
                        verdict=SemanticVerdict.MISSING,
                        expected_spec=f"{fn_id} calls {exp_callee}",
                        actual_spec=f"{fn_id} calls {sorted(collapsed_actual)}",
                        rationale=f"Callable {fn_id} does not reach expected internal callee {exp_callee} (even through private helpers).",
                    )
                )

    return diffs


def compute_prd_to_prd_diffs(
    base_prd: PRDSpec | None,
    current_prd: PRDSpec,
) -> list[DiffItem]:
    """Deterministically compute structured PRD-to-PRD diffs for upper-half iterative refinement."""
    diffs: list[DiffItem] = []
    seq = 0

    def _next_id() -> str:
        nonlocal seq
        seq += 1
        return f"prd-diff-{seq}"

    def _flatten_entities(prd: PRDSpec | None) -> dict[str, tuple[str, str]]:
        out: dict[str, tuple[str, str]] = {}
        if prd is None:
            return out
        for mod in prd.modules:
            out[mod.entity_id] = ("module", mod.responsibility)
            for tc in mod.types:
                out[tc.entity_id] = ("type_container", tc.responsibility)
                for m in tc.methods:
                    out[m.entity_id] = ("method", f"{m.signature} | {m.responsibility}")
            for fn in mod.functions:
                out[fn.entity_id] = ("function", f"{fn.signature} | {fn.responsibility}")
        return out

    base_map = _flatten_entities(base_prd)
    cur_map = _flatten_entities(current_prd)
    base_tag = base_prd.version_tag if base_prd is not None else "raw_prompt"

    # 1. Business goal change
    if base_prd is not None and base_prd.business_goal.strip() != current_prd.business_goal.strip():
        diffs.append(
            DiffItem(
                diff_id=_next_id(),
                entity_id=f"project::{current_prd.project_name}",
                aspect="semantics",
                verdict=SemanticVerdict.CONFLICT,
                expected_spec=base_prd.business_goal,
                actual_spec=current_prd.business_goal,
                rationale=f"Business goal refined from {base_tag} to {current_prd.version_tag}.",
            )
        )

    # 2. Added / updated entities in current_prd
    for eid in sorted(cur_map.keys()):
        cur_kind, cur_desc = cur_map[eid]
        if eid not in base_map:
            diffs.append(
                DiffItem(
                    diff_id=_next_id(),
                    entity_id=eid,
                    aspect="structure",
                    verdict=SemanticVerdict.REDUNDANT if base_prd is not None else SemanticVerdict.EQUIVALENT,
                    expected_spec=f"ABSENT in {base_tag}",
                    actual_spec=f"{cur_kind}: {cur_desc}",
                    rationale=f"Added {cur_kind} {eid} in {current_prd.version_tag}.",
                )
            )
        elif base_map[eid][1] != cur_desc:
            diffs.append(
                DiffItem(
                    diff_id=_next_id(),
                    entity_id=eid,
                    aspect="signature" if cur_kind in ("function", "method") else "semantics",
                    verdict=SemanticVerdict.CONFLICT,
                    expected_spec=base_map[eid][1],
                    actual_spec=cur_desc,
                    rationale=f"Updated {cur_kind} specification for {eid} in {current_prd.version_tag}.",
                )
            )

    # 3. Removed entities present in base_prd but absent in current_prd
    for eid in sorted(set(base_map.keys()) - set(cur_map.keys())):
        b_kind, b_desc = base_map[eid]
        diffs.append(
            DiffItem(
                diff_id=_next_id(),
                entity_id=eid,
                aspect="structure",
                verdict=SemanticVerdict.MISSING,
                expected_spec=f"{b_kind}: {b_desc}",
                actual_spec=f"REMOVED in {current_prd.version_tag}",
                rationale=f"Removed {b_kind} {eid} compared to {base_tag}.",
            )
        )

    # 4. Positive & negative boundaries diff
    base_pos = set(base_prd.boundaries.positive_boundaries) if base_prd is not None else set()
    cur_pos = set(current_prd.boundaries.positive_boundaries)
    for item in sorted(cur_pos - base_pos):
        diffs.append(
            DiffItem(
                diff_id=_next_id(),
                entity_id="project::positive_boundary",
                aspect="positive_boundary",
                verdict=SemanticVerdict.EQUIVALENT,
                expected_spec=f"ABSENT in {base_tag}",
                actual_spec=item,
                rationale=f"Added positive boundary in {current_prd.version_tag}.",
            )
        )
    for item in sorted(base_pos - cur_pos):
        diffs.append(
            DiffItem(
                diff_id=_next_id(),
                entity_id="project::positive_boundary",
                aspect="positive_boundary",
                verdict=SemanticVerdict.MISSING,
                expected_spec=item,
                actual_spec=f"REMOVED in {current_prd.version_tag}",
                rationale=f"Removed positive boundary compared to {base_tag}.",
            )
        )

    base_neg = set(base_prd.boundaries.negative_boundaries) if base_prd is not None else set()
    cur_neg = set(current_prd.boundaries.negative_boundaries)
    for item in sorted(cur_neg - base_neg):
        diffs.append(
            DiffItem(
                diff_id=_next_id(),
                entity_id="project::negative_boundary",
                aspect="negative_boundary",
                verdict=SemanticVerdict.EQUIVALENT,
                expected_spec=f"ABSENT in {base_tag}",
                actual_spec=item,
                rationale=f"Added negative boundary in {current_prd.version_tag}.",
            )
        )
    for item in sorted(base_neg - cur_neg):
        diffs.append(
            DiffItem(
                diff_id=_next_id(),
                entity_id="project::negative_boundary",
                aspect="negative_boundary",
                verdict=SemanticVerdict.MISSING,
                expected_spec=item,
                actual_spec=f"REMOVED in {current_prd.version_tag}",
                rationale=f"Removed negative boundary compared to {base_tag}.",
            )
        )

    # 5. Cross-module flows diff
    base_flows = {f.flow_id: f for f in base_prd.cross_module_flows} if base_prd is not None else {}
    cur_flows = {f.flow_id: f for f in current_prd.cross_module_flows}
    for fid in sorted(set(cur_flows.keys()) - set(base_flows.keys())):
        fl = cur_flows[fid]
        diffs.append(
            DiffItem(
                diff_id=_next_id(),
                entity_id=f"flow::{fid}",
                aspect="dependency",
                verdict=SemanticVerdict.EQUIVALENT,
                expected_spec=f"ABSENT in {base_tag}",
                actual_spec=" -> ".join(fl.ordered_modules),
                rationale=f"Added cross-module flow {fid} in {current_prd.version_tag}.",
            )
        )
    for fid in sorted(set(base_flows.keys()) - set(cur_flows.keys())):
        fl = base_flows[fid]
        diffs.append(
            DiffItem(
                diff_id=_next_id(),
                entity_id=f"flow::{fid}",
                aspect="dependency",
                verdict=SemanticVerdict.MISSING,
                expected_spec=" -> ".join(fl.ordered_modules),
                actual_spec=f"REMOVED in {current_prd.version_tag}",
                rationale=f"Removed cross-module flow {fid} compared to {base_tag}.",
            )
        )

    return diffs


def build_compressed_vn_summary(vn_prd: PRDSpec, *, max_chars: int = _MAX_COMPRESSED_VN_CHARS) -> str:
    """Build a compact <= 24,000 char architectural summary of vn for Agent 5 boundary checking."""
    lines: list[str] = [
        f"Project: {vn_prd.project_name} ({vn_prd.version_tag})",
        f"Goal: {vn_prd.business_goal}",
        f"Languages: {', '.join(vn_prd.target_languages)}",
        f"Static Assets: {', '.join(vn_prd.required_static_assets) or 'none'}",
        "Modules:",
    ]
    for mod in vn_prd.modules:
        lines.append(f"- {mod.entity_id} [{mod.language}]: {mod.responsibility}")
        if mod.dependencies:
            lines.append(f"  deps: {', '.join(mod.dependencies)}")
        for tc in mod.types:
            mnames = [m.name for m in tc.methods]
            lines.append(f"  type {tc.name} ({tc.kind}): {tc.responsibility} | methods={mnames}")
        for fn in mod.functions:
            lines.append(f"  fn {fn.name}: {fn.signature} — {fn.responsibility}")
    if vn_prd.cross_module_flows:
        lines.append("Flows:")
        for fl in vn_prd.cross_module_flows:
            lines.append(f"- {fl.flow_id}: {' -> '.join(fl.ordered_modules)}")
    rendered = "\n".join(lines)
    if len(rendered) > max_chars:
        return rendered[: max_chars - 32] + "\n... [TRUNCATED_FOR_BUDGET]"
    return rendered


def _is_protected_asset_or_infra(relpath: str, v0_prd: PRDSpec) -> bool:
    norm = relpath.replace("\\", "/")
    if norm in set(v0_prd.required_static_assets):
        return True
    if matches_any_glob(norm, INFRA_MANIFEST_GLOBS):
        return True
    if matches_any_glob(norm, RUNTIME_STATIC_ASSET_GLOBS):
        return True
    return False


def build_patch_work_order(
    *,
    round_num: int,
    base_worktree_relpath: str,
    base_commit_sha: str,
    v0_prd: PRDSpec,
    ast_index: ASTIndex,
    failed_test_reports: Sequence[TierTestReport],
    vertical_diffs: Sequence[DiffItem],
    frozen_entity_ids: Sequence[str],
    extra_action_items: Sequence[str] = (),
) -> PatchWorkOrder:
    """Build PatchWorkOrder with strictly disjoint write/delete allowlists and full 4D freeze list."""
    frozen_set = set(frozen_entity_ids)
    frozen_files = {
        ast_index.entities[fid].file_path
        for fid in frozen_set
        if fid in ast_index.entities
    }
    v0_mod_files = {m.entity_id for m in v0_prd.modules}

    write_files: set[str] = set()
    delete_files: set[str] = set()
    actions: list[str] = list(extra_action_items)

    def _entity_to_file(eid: str) -> str | None:
        if eid in ast_index.entities:
            return ast_index.entities[eid].file_path
        if "::" in eid:
            head = eid.split("::", 1)[0]
            if head not in ("flow", "project"):
                return head
        if eid in v0_mod_files:
            return eid
        return None

    for rep in failed_test_reports:
        fp = _entity_to_file(rep.target_entity_id)
        if fp:
            write_files.add(fp)
        elif rep.tier.value in ("T3_CROSS_MODULE", "T5_PROJECT_E2E"):
            write_files.update(v0_mod_files)
        actions.append(
            f"Fix failed {rep.tier.value} on {rep.target_entity_id}: {rep.failure_root_cause or 'test failure'}"
        )

    for diff in vertical_diffs:
        fp = _entity_to_file(diff.entity_id)
        if (
            diff.verdict == SemanticVerdict.REDUNDANT
            and fp is not None
            and diff.entity_id == fp
            and fp not in v0_mod_files
            and fp not in frozen_files
            and not _is_protected_asset_or_infra(fp, v0_prd)
        ):
            delete_files.add(fp)
            actions.append(f"Delete redundant module file {fp} ({diff.rationale})")
        elif fp is not None:
            write_files.add(fp)
            actions.append(f"Resolve {diff.verdict.value} ({diff.aspect}) on {diff.entity_id}: {diff.rationale}")
        else:
            # Project-level boundary diff may require updating v0 modules
            write_files.update(v0_mod_files)
            actions.append(f"Resolve project {diff.aspect} ({diff.entity_id}): {diff.rationale}")

    # Enforce strict disjointness between write_files and delete_files (write wins if overlap)
    delete_files -= write_files

    # Ensure at least one allowlist is non-empty (fallback to all v0 module files)
    if not write_files and not delete_files:
        write_files.update(v0_mod_files)
    if not actions:
        actions.append("Align implementation with locked v0 specification.")

    return PatchWorkOrder(
        round_num=round_num,
        base_worktree_relpath=base_worktree_relpath,
        base_commit_sha=base_commit_sha,
        allowed_write_relpaths=sorted(write_files),
        allowed_delete_relpaths=sorted(delete_files),
        frozen_entity_ids=sorted(frozen_set),
        failed_test_reports=list(failed_test_reports),
        vertical_diffs=list(vertical_diffs),
        action_items=actions,
    )


def compute_evolution_work_order(
    *,
    base_worktree_relpath: str,
    base_commit_sha: str,
    v0_prd: PRDSpec,
    baseline_ast: ASTIndex,
) -> PatchWorkOrder | None:
    """Compute initial brownfield/self_bootstrap evolution PatchWorkOrder (returns None if zero delta)."""
    evolution_diffs = compute_structural_diffs(v0_prd, baseline_ast, is_evolution=True)
    if not evolution_diffs:
        return None
    return build_patch_work_order(
        round_num=1,
        base_worktree_relpath=base_worktree_relpath,
        base_commit_sha=base_commit_sha,
        v0_prd=v0_prd,
        ast_index=baseline_ast,
        failed_test_reports=[],
        vertical_diffs=evolution_diffs,
        frozen_entity_ids=[],
        extra_action_items=["Apply initial evolution delta from brownfield baseline to locked v0."],
    )
