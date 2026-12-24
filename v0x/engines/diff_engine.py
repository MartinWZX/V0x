"""Full-repo reachable private helpers, cycle-safe call collapsing, key-level Dual-Diff, and PRD merging."""

from __future__ import annotations

from collections import deque
import json
import re
from typing import Any, Iterable, Literal, Optional, Sequence

from v0x.core.schemas import (
    DiffItem,
    PRDSpec,
    SchemaFieldAlignmentStats,
    SchemaFieldDiffItem,
    SemanticJudgmentBatch,
    SemanticVerdict,
    extract_base_symbol_name,
)
from v0x.infra.ast_indexer import ASTIndex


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


def _find_live_private_entities(prd_ids: set[str], ast_idx: ASTIndex) -> set[str]:
    """Fixed-point closure of live private entities omitted from public-only PRDs.

    Exempts:
      - private helpers reachable via static call edges from live entities;
      - private methods of live classes and all methods of live private classes
        (covers inherited base classes, framework hook overrides, HTTP/MCP handlers);
      - decorated private callables (callbacks/CLI hooks);
      - private entities whose base name appears as a whole-word identifier outside
        their own definition span (module-level calls, callbacks, base classes, cross-file refs).
    Genuinely unreachable dead private entities are NOT added and remain flagged REDUNDANT.
    """
    live: set[str] = set(prd_ids) | find_reachable_private_helpers(prd_ids, ast_idx)

    # Cache stripped bytes & decoded text matching ast_idx.stripped_byte_spans offsets
    raw_bytes_cache: dict[str, bytes] = {}
    text_cache: dict[str, str] = {}
    root = ast_idx.root_dir
    if root is not None:
        from v0x.adapters.registry import AdapterRegistry

        reg = AdapterRegistry(root)
        for srel in ast_idx.source_files:
            sfp = root / srel
            if sfp.is_file():
                rb = sfp.read_bytes()
                adp = reg.resolve_for_file(srel, rb)
                if adp is not None:
                    try:
                        rb = adp.strip_comments_and_docs(rb, srel)
                    except Exception:
                        pass
                raw_bytes_cache[srel] = rb
                text_cache[srel] = rb.decode("utf-8", errors="replace")

    changed = True
    while changed:
        changed = False
        new_additions: set[str] = set()
        for eid, ent in ast_idx.entities.items():
            if eid in live:
                continue
            # Methods belonging to a live class (private overrides of public classes OR any method of live private class)
            if ent.owner_type_id and ent.owner_type_id in live:
                owner_ent = ast_idx.entities.get(ent.owner_type_id)
                if ent.visibility == "private" or (owner_ent is not None and owner_ent.visibility == "private"):
                    new_additions.add(eid)
                    continue
            if ent.visibility != "private":
                continue
            # Skip non-empty module files? No, only exempt private functions/types/methods
            if ent.entity_type == "module":
                continue
            span = ast_idx.stripped_byte_spans.get(eid)
            rb = raw_bytes_cache.get(ent.file_path)
            if span is not None and rb is not None:
                s, e = span
                if rb[s:e].lstrip().startswith(b"@"):
                    new_additions.add(eid)
                    continue
                base_sym = extract_base_symbol_name(eid)
                if base_sym and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", base_sym):
                    word_re = re.compile(rf"\b{re.escape(base_sym)}\b")
                    outside = (rb[:s] + b"\n" + rb[e:]).decode("utf-8", errors="replace")
                    if word_re.search(outside) or any(
                        srel != ent.file_path and word_re.search(txt)
                        for srel, txt in text_cache.items()
                    ):
                        new_additions.add(eid)
                        continue
        if new_additions:
            live |= new_additions
            expanded = find_reachable_private_helpers(live, ast_idx)
            if not expanded.issubset(live):
                live |= expanded
            changed = True
    return live - prd_ids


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
    # Exempt undeclared empty __init__.py package markers AND live private implementation entities!
    live_private = _find_live_private_entities(prd_ids, ast_idx)
    for eid in sorted(ast_idx.entities.keys()):
        if eid in prd_ids:
            continue
        ent = ast_idx.entities[eid]
        if ent.is_empty_package_marker and eid not in prd_mod_ids:
            continue
        if eid in live_private:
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

    skip_neg_bound = (
        current_prd.source_mode == "reverse_engineered"
        and len(current_prd.boundaries.negative_boundaries) == 0
    )
    base_neg = set(base_prd.boundaries.negative_boundaries) if base_prd is not None else set()
    cur_neg = set(current_prd.boundaries.negative_boundaries)
    if not skip_neg_bound:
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


_SEMANTIC_FIELD_NAMES: frozenset[str] = frozenset(
    {
        "business_goal",
        "responsibility",
        "description",
        "signature",
        "inputs_contract",
        "outputs_contract",
        "error_handling",
        "positive_boundaries",
        "negative_boundaries",
        "e2e_acceptance_scenarios",
        "input_payload_contract",
        "expected_output_contract",
        "inter_module_contracts",
    }
)


def _canonicalize_field_value(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def flatten_prd_to_schema_keys(prd: PRDSpec) -> dict[str, tuple[Optional[str], str, str, Any]]:
    """Flatten every canonical PRDSpec field into deterministic (module_id, entity_id, field_name, value)."""
    proj_eid = f"project::{prd.project_name}"
    out: dict[str, tuple[Optional[str], str, str, Any]] = {
        "project_name": (None, proj_eid, "project_name", prd.project_name),
        "target_languages": (None, proj_eid, "target_languages", sorted(prd.target_languages)),
        "business_goal": (None, proj_eid, "business_goal", prd.business_goal),
        "boundaries.positive_boundaries": (
            None,
            "project::positive_boundary",
            "positive_boundaries",
            sorted(prd.boundaries.positive_boundaries),
        ),
        "boundaries.negative_boundaries": (
            None,
            "project::negative_boundary",
            "negative_boundaries",
            sorted(prd.boundaries.negative_boundaries),
        ),
        "required_static_assets": (None, proj_eid, "required_static_assets", sorted(prd.required_static_assets)),
        "e2e_acceptance_scenarios": (
            None,
            proj_eid,
            "e2e_acceptance_scenarios",
            sorted(prd.e2e_acceptance_scenarios),
        ),
    }

    for mod in sorted(prd.modules, key=lambda m: m.entity_id):
        mid = mod.entity_id
        mp = f"modules[{mid}]"
        out[f"{mp}.language"] = (mid, mid, "language", mod.language)
        out[f"{mp}.responsibility"] = (mid, mid, "responsibility", mod.responsibility)
        out[f"{mp}.dependencies"] = (mid, mid, "dependencies", sorted(mod.dependencies))

        for gvar in sorted(mod.global_variables, key=lambda v: v.name):
            vp = f"{mp}.global_variables[{gvar.name}]"
            veid = f"{mid}::{gvar.name}"
            out[f"{vp}.scope"] = (mid, veid, "scope", gvar.scope)
            out[f"{vp}.data_type"] = (mid, veid, "data_type", gvar.data_type)
            out[f"{vp}.description"] = (mid, veid, "description", gvar.description)
            out[f"{vp}.constraints"] = (mid, veid, "constraints", sorted(gvar.constraints))

        for tc in sorted(mod.types, key=lambda t: t.entity_id):
            tp = f"{mp}.types[{tc.entity_id}]"
            out[f"{tp}.kind"] = (mid, tc.entity_id, "kind", tc.kind)
            out[f"{tp}.responsibility"] = (mid, tc.entity_id, "responsibility", tc.responsibility)
            for fld in sorted(tc.fields, key=lambda v: v.name):
                fp = f"{tp}.fields[{fld.name}]"
                feid = f"{tc.entity_id}.{fld.name}"
                out[f"{fp}.data_type"] = (mid, feid, "data_type", fld.data_type)
                out[f"{fp}.description"] = (mid, feid, "description", fld.description)
                out[f"{fp}.constraints"] = (mid, feid, "constraints", sorted(fld.constraints))
            for meth in sorted(tc.methods, key=lambda fn: fn.entity_id):
                mep = f"{tp}.methods[{meth.entity_id}]"
                out[f"{mep}.signature"] = (mid, meth.entity_id, "signature", meth.signature)
                out[f"{mep}.responsibility"] = (mid, meth.entity_id, "responsibility", meth.responsibility)
                out[f"{mep}.inputs_contract"] = (mid, meth.entity_id, "inputs_contract", list(meth.inputs_contract))
                out[f"{mep}.outputs_contract"] = (mid, meth.entity_id, "outputs_contract", list(meth.outputs_contract))
                out[f"{mep}.error_handling"] = (mid, meth.entity_id, "error_handling", sorted(meth.error_handling))
                out[f"{mep}.calls"] = (mid, meth.entity_id, "calls", sorted(meth.calls))

        for fn in sorted(mod.functions, key=lambda f: f.entity_id):
            fnp = f"{mp}.functions[{fn.entity_id}]"
            out[f"{fnp}.signature"] = (mid, fn.entity_id, "signature", fn.signature)
            out[f"{fnp}.responsibility"] = (mid, fn.entity_id, "responsibility", fn.responsibility)
            out[f"{fnp}.inputs_contract"] = (mid, fn.entity_id, "inputs_contract", list(fn.inputs_contract))
            out[f"{fnp}.outputs_contract"] = (mid, fn.entity_id, "outputs_contract", list(fn.outputs_contract))
            out[f"{fnp}.error_handling"] = (mid, fn.entity_id, "error_handling", sorted(fn.error_handling))
            out[f"{fnp}.calls"] = (mid, fn.entity_id, "calls", sorted(fn.calls))

    for fl in sorted(prd.cross_module_flows, key=lambda f: f.flow_id):
        flp = f"cross_module_flows[{fl.flow_id}]"
        feid = f"flow::{fl.flow_id}"
        out[f"{flp}.name"] = (None, feid, "name", fl.name)
        out[f"{flp}.ordered_modules"] = (None, feid, "ordered_modules", list(fl.ordered_modules))
        out[f"{flp}.input_payload_contract"] = (None, feid, "input_payload_contract", fl.input_payload_contract)
        out[f"{flp}.expected_output_contract"] = (None, feid, "expected_output_contract", fl.expected_output_contract)
        out[f"{flp}.inter_module_contracts"] = (None, feid, "inter_module_contracts", list(fl.inter_module_contracts))

    return out


def compute_schema_field_diffs(
    base_prd: PRDSpec | None,
    current_prd: PRDSpec,
    *,
    comparison_kind: Literal["vertical_vs_anchor", "horizontal_vs_prev"] = "vertical_vs_anchor",
    ignore_empty_reverse_negative_boundaries: bool = True,
) -> tuple[list[SchemaFieldDiffItem], SchemaFieldAlignmentStats]:
    """Compute exact canonical Schema key-level diffs and deterministic alignment statistics."""
    _ = comparison_kind
    base_map = flatten_prd_to_schema_keys(base_prd) if base_prd is not None else {}
    cur_map = flatten_prd_to_schema_keys(current_prd)

    skip_neg_bound = (
        ignore_empty_reverse_negative_boundaries
        and current_prd.source_mode == "reverse_engineered"
        and len(current_prd.boundaries.negative_boundaries) == 0
    )

    diffs: list[SchemaFieldDiffItem] = []
    matched = 0
    added = 0
    removed = 0
    modified = 0

    for key in sorted(set(base_map.keys()) | set(cur_map.keys())):
        if skip_neg_bound and key == "boundaries.negative_boundaries":
            continue
        in_base = key in base_map
        in_cur = key in cur_map
        if in_base and in_cur:
            mod_id, eid, fname, bval = base_map[key]
            _, _, _, cval = cur_map[key]
            bs = _canonicalize_field_value(bval)
            cs = _canonicalize_field_value(cval)
            if bs == cs:
                matched += 1
            else:
                modified += 1
                diffs.append(
                    SchemaFieldDiffItem(
                        schema_key=key,
                        module_id=mod_id,
                        entity_id=eid,
                        field_name=fname,
                        change_kind="MODIFIED",
                        verdict=SemanticVerdict.CONFLICT,
                        base_value=bs,
                        current_value=cs,
                        requires_semantic_check=(fname in _SEMANTIC_FIELD_NAMES),
                    )
                )
        elif in_base:
            mod_id, eid, fname, bval = base_map[key]
            removed += 1
            diffs.append(
                SchemaFieldDiffItem(
                    schema_key=key,
                    module_id=mod_id,
                    entity_id=eid,
                    field_name=fname,
                    change_kind="REMOVED",
                    verdict=SemanticVerdict.MISSING,
                    base_value=_canonicalize_field_value(bval),
                    current_value="ABSENT",
                    requires_semantic_check=(fname in _SEMANTIC_FIELD_NAMES),
                )
            )
        else:
            mod_id, eid, fname, cval = cur_map[key]
            added += 1
            diffs.append(
                SchemaFieldDiffItem(
                    schema_key=key,
                    module_id=mod_id,
                    entity_id=eid,
                    field_name=fname,
                    change_kind="ADDED",
                    verdict=SemanticVerdict.REDUNDANT if base_prd is not None else SemanticVerdict.EQUIVALENT,
                    base_value="ABSENT",
                    current_value=_canonicalize_field_value(cval),
                    requires_semantic_check=(fname in _SEMANTIC_FIELD_NAMES),
                )
            )

    total = matched + added + removed + modified
    pct = 100.0 if total == 0 else round((matched / total) * 100.0, 2)
    stats = SchemaFieldAlignmentStats(
        total_keys=total,
        matched_keys=matched,
        added_keys=added,
        removed_keys=removed,
        modified_keys=modified,
        field_alignment_percent=pct,
    )
    return diffs, stats


def build_key_level_diff_slice_for_judge(
    vertical_field_diffs: Sequence[SchemaFieldDiffItem],
    horizontal_field_diffs: Sequence[SchemaFieldDiffItem],
    stats: SchemaFieldAlignmentStats,
    *,
    max_items: int = 80,
) -> dict[str, Any]:
    """Build a compact pre-aligned Schema key-level semantic diff slice for Agent 4 verification."""
    v_sem = [
        d.model_dump(mode="json")
        for d in vertical_field_diffs
        if d.requires_semantic_check and d.change_kind == "MODIFIED"
    ][:max_items]
    h_sem = [
        d.model_dump(mode="json")
        for d in horizontal_field_diffs
        if d.requires_semantic_check and d.change_kind == "MODIFIED"
    ][:max_items]
    return {
        "needs_semantic_judge": bool(v_sem or h_sem),
        "field_alignment_stats": stats.model_dump(mode="json"),
        "vertical_vs_anchor_changed_keys": v_sem,
        "horizontal_vs_prev_changed_keys": h_sem,
    }


def apply_semantic_judgments(
    batch: SemanticJudgmentBatch,
    *,
    vertical_field_diffs: Sequence[SchemaFieldDiffItem],
    vertical_stats: SchemaFieldAlignmentStats,
    vertical_diffs: Sequence[DiffItem],
    horizontal_field_diffs: Sequence[SchemaFieldDiffItem],
    horizontal_diffs: Sequence[DiffItem],
) -> tuple[
    list[SchemaFieldDiffItem],
    SchemaFieldAlignmentStats,
    list[DiffItem],
    list[SchemaFieldDiffItem],
    list[DiffItem],
]:
    """Apply Agent 4 EQUIVALENT rulings ONLY to free-text semantic fields (never overriding structural/stub diffs)."""
    equiv_keys_by_kind: dict[str, set[str]] = {"vertical": set(), "horizontal": set()}
    equiv_ent_aspect_by_kind: dict[str, set[tuple[str, str]]] = {"vertical": set(), "horizontal": set()}

    for item in batch.judgments:
        if item.verdict != SemanticVerdict.EQUIVALENT:
            continue
        kinds = ("vertical", "horizontal") if item.comparison_kind == "both" else (item.comparison_kind,)
        for k in kinds:
            if item.schema_key:
                equiv_keys_by_kind[k].add(item.schema_key)
            if item.entity_id:
                equiv_ent_aspect_by_kind[k].add((item.entity_id, item.aspect))

    def _field_aspect(fname: str) -> str:
        if fname == "signature":
            return "signature_equivalence"
        if fname == "positive_boundaries":
            return "positive_boundary"
        if fname == "negative_boundaries":
            return "negative_boundary"
        return "semantics"

    def _reconcile_fields(
        items: Sequence[SchemaFieldDiffItem],
        kind: str,
    ) -> tuple[list[SchemaFieldDiffItem], set[str], int]:
        remaining: list[SchemaFieldDiffItem] = []
        reconciled_entities: set[str] = set()
        reconciled_count = 0
        key_set = equiv_keys_by_kind[kind]
        ea_set = equiv_ent_aspect_by_kind[kind]
        for fd in items:
            eligible = fd.requires_semantic_check and fd.change_kind == "MODIFIED"
            matched = eligible and (
                fd.schema_key in key_set
                or (fd.entity_id, _field_aspect(fd.field_name)) in ea_set
            )
            if matched:
                reconciled_count += 1
                reconciled_entities.add(fd.entity_id)
            else:
                remaining.append(fd)
        return remaining, reconciled_entities, reconciled_count

    def _reconcile_diffs(
        diffs: Sequence[DiffItem],
        remaining_fields: Sequence[SchemaFieldDiffItem],
        reconciled_entities: set[str],
        kind: str,
    ) -> list[DiffItem]:
        unresolved_entities = {fd.entity_id for fd in remaining_fields}
        ea_set = equiv_ent_aspect_by_kind[kind]
        out: list[DiffItem] = []
        for d in diffs:
            # Structural, dependency, and stub violations can NEVER be overridden by semantic judgments!
            if d.aspect in ("structure", "dependency", "evolution_delta"):
                out.append(d)
                continue
            if d.actual_spec == "STUB_OR_UNIMPLEMENTED_BODY":
                out.append(d)
                continue
            is_boundary_aspect = d.aspect in ("positive_boundary", "negative_boundary")
            if not is_boundary_aspect and d.verdict not in (SemanticVerdict.CONFLICT, SemanticVerdict.EQUIVALENT):
                out.append(d)
                continue
            mapped_aspect = "signature_equivalence" if d.aspect == "signature" else d.aspect
            directly_judged = (d.entity_id, mapped_aspect) in ea_set
            fully_reconciled_by_fields = (
                d.entity_id in reconciled_entities and d.entity_id not in unresolved_entities
            )
            if directly_judged or fully_reconciled_by_fields:
                continue
            out.append(d)
        return out

    rem_v_fields, v_rec_ents, v_equiv_cnt = _reconcile_fields(vertical_field_diffs, "vertical")
    rem_h_fields, h_rec_ents, _h_equiv_cnt = _reconcile_fields(horizontal_field_diffs, "horizontal")

    rem_v_diffs = _reconcile_diffs(vertical_diffs, rem_v_fields, v_rec_ents, "vertical")
    rem_h_diffs = _reconcile_diffs(horizontal_diffs, rem_h_fields, h_rec_ents, "horizontal")

    new_matched = vertical_stats.matched_keys + v_equiv_cnt
    new_modified = max(0, vertical_stats.modified_keys - v_equiv_cnt)
    new_sem_equiv = vertical_stats.semantically_equivalent_keys + v_equiv_cnt
    total = vertical_stats.total_keys
    new_pct = 100.0 if total == 0 else round((new_matched / total) * 100.0, 2)
    new_v_stats = SchemaFieldAlignmentStats(
        total_keys=total,
        matched_keys=new_matched,
        semantically_equivalent_keys=new_sem_equiv,
        added_keys=vertical_stats.added_keys,
        removed_keys=vertical_stats.removed_keys,
        modified_keys=new_modified,
        field_alignment_percent=new_pct,
    )
    return rem_v_fields, new_v_stats, rem_v_diffs, rem_h_fields, rem_h_diffs


def merge_prd_specs(
    base_prd: PRDSpec,
    patch_prds: Sequence[PRDSpec],
    *,
    deleted_modules: Iterable[str] = (),
    version_tag: str,
    source_mode: Optional[str] = None,
) -> PRDSpec:
    """Deterministically splice module-level reverse PRD patches and prune deleted modules."""
    mod_map = {m.entity_id: m.model_copy(deep=True) for m in base_prd.modules}
    del_set = {d.strip().replace("\\", "/") for d in deleted_modules if d.strip()}
    for del_id in del_set:
        mod_map.pop(del_id, None)

    for patch in patch_prds:
        for mod in patch.modules:
            if mod.entity_id not in del_set:
                mod_map[mod.entity_id] = mod.model_copy(deep=True)

    if not mod_map:
        raise ValueError("Merged PRDSpec must contain at least one surviving module.")

    surviving_mod_ids = set(mod_map.keys())
    surviving_callables_or_types: set[str] = set()
    for mod in mod_map.values():
        for fn in mod.functions:
            surviving_callables_or_types.add(fn.entity_id)
        for tc in mod.types:
            surviving_callables_or_types.add(tc.entity_id)
            for meth in tc.methods:
                surviving_callables_or_types.add(meth.entity_id)

    cleaned_modules = []
    for mid in sorted(mod_map.keys()):
        mod = mod_map[mid]
        mod.dependencies = [d for d in mod.dependencies if d in surviving_mod_ids and d != mid]
        for fn in mod.functions:
            fn.calls = [c for c in fn.calls if c in surviving_callables_or_types]
        for tc in mod.types:
            for meth in tc.methods:
                meth.calls = [c for c in meth.calls if c in surviving_callables_or_types]
        cleaned_modules.append(mod)

    target_langs = sorted({m.language for m in cleaned_modules})

    assets: list[str] = []
    seen_assets: set[str] = set()
    for src_prd in (base_prd, *patch_prds):
        for a in src_prd.required_static_assets:
            if a not in surviving_mod_ids and a not in seen_assets:
                seen_assets.add(a)
                assets.append(a)

    flow_map = {fl.flow_id: fl.model_copy(deep=True) for fl in base_prd.cross_module_flows}
    for patch in patch_prds:
        for fl in patch.cross_module_flows:
            flow_map[fl.flow_id] = fl.model_copy(deep=True)
    cleaned_flows = [
        fl
        for _fid, fl in sorted(flow_map.items())
        if len(fl.ordered_modules) >= 2 and all(m in surviving_mod_ids for m in fl.ordered_modules)
    ]

    effective_mode = source_mode or (patch_prds[-1].source_mode if patch_prds else base_prd.source_mode)
    return PRDSpec(
        schema_version=base_prd.schema_version,
        version_tag=version_tag,
        source_mode=effective_mode,  # type: ignore[arg-type]
        project_name=base_prd.project_name,
        target_languages=target_langs,
        business_goal=base_prd.business_goal,
        boundaries=base_prd.boundaries.model_copy(deep=True),
        modules=cleaned_modules,
        required_static_assets=assets,
        cross_module_flows=cleaned_flows,
        e2e_acceptance_scenarios=list(base_prd.e2e_acceptance_scenarios),
    )


def compute_alignment_score(
    v0_prd: PRDSpec,
    vertical_diffs: Sequence[DiffItem],
    *,
    expected_semantic_pairs_count: int = 0,
    field_stats: SchemaFieldAlignmentStats | None = None,
) -> float:
    """Compute quantitative alignment percentage (0..100%) using Schema keys & unresolved vertical diffs."""
    if not vertical_diffs:
        return 100.0
    if field_stats is not None and field_stats.total_keys > 0:
        base_ratio = field_stats.matched_keys / field_stats.total_keys
        total_checks = max(field_stats.total_keys, field_stats.total_keys + max(0, expected_semantic_pairs_count))
        penalty_ratio = max(0.0, (total_checks - len(vertical_diffs)) / total_checks)
        score = min(base_ratio, penalty_ratio) * 100.0 if base_ratio < 1.0 else penalty_ratio * 100.0
        return round(min(99.99, max(0.0, score)), 2)
    prd_kinds, prd_mod_deps, prd_calls = _collect_prd_entity_maps(v0_prd)
    total_deps = sum(len(v) for v in prd_mod_deps.values())
    total_calls = sum(len(v) for v in prd_calls.values())
    total_checks = max(1, len(prd_kinds) + total_deps + total_calls + max(0, expected_semantic_pairs_count))
    penalties = len(vertical_diffs)
    score = max(0.0, (total_checks - penalties) / total_checks) * 100.0
    # Strictly < 100.0 whenever any vertical diff remains
    return round(min(99.99, score), 2)
