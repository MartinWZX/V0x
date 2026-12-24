"""Dual-tree operator-preserving canonical CST indexer, Pass-2 cross-file resolver, and Tarjan SCC."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Sequence

from v0x.adapters.base import (
    ExtractedEntity,
    ModulePreambleInfo,
    TypeFieldsInfo,
    decode_and_normalize_source,
)
from v0x.adapters.registry import AdapterRegistry
from v0x.adapters.treesitter_adapter import (
    TreeSitterAdapter,
    canonical_node_hash,
    sha256_text,
)
from v0x.core.schemas import (
    CrossModuleFlowSpec,
    EntityFingerprint,
    PRDSpec,
    TestTier,
    extract_base_symbol_name,
)
from v0x.infra.code_stripper import PRUNED_DIR_NAMES


@dataclass
class ASTIndex:
    """Repository-wide deterministic AST index with dual-view call graph and closure hashes."""

    root_dir: Path
    source_files: list[str] = field(default_factory=list)
    entities: dict[str, EntityFingerprint] = field(default_factory=dict)
    module_ast_hashes: dict[str, str] = field(default_factory=dict)
    module_preambles: dict[str, ModulePreambleInfo] = field(default_factory=dict)
    type_fields: dict[str, TypeFieldsInfo] = field(default_factory=dict)
    direct_static_edges: dict[str, set[str]] = field(default_factory=dict)
    conservative_static_edges: dict[str, set[str]] = field(default_factory=dict)
    module_dependencies: dict[str, set[str]] = field(default_factory=dict)
    empty_package_markers: set[str] = field(default_factory=set)
    # Byte spans in the stripped buffer (for Hook 2 slicing of pure source)
    stripped_byte_spans: dict[str, tuple[int, int]] = field(default_factory=dict)
    # Original-tree line ranges by entity_id
    original_line_ranges: dict[str, tuple[int, int]] = field(default_factory=dict)
    # Raw extracted signatures by entity_id
    signatures: dict[str, str] = field(default_factory=dict)
    # Local variables (name, 1-based original line) per function/method entity_id
    local_variables: dict[str, list[tuple[str, int]]] = field(default_factory=dict)


def compute_tarjan_scc(nodes: Sequence[str], edges: dict[str, set[str]]) -> list[list[str]]:
    """Deterministic Tarjan strongly connected components algorithm (iterative-safe for medium graphs)."""
    index_counter = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    node_set = set(nodes)
    sorted_nodes = sorted(node_set)

    def _strongconnect(start: str) -> None:
        nonlocal index_counter
        # Explicit call stack: (node, iterator_of_neighbors)
        call_stack: list[tuple[str, list[str], int]] = []
        indices[start] = index_counter
        lowlink[start] = index_counter
        index_counter += 1
        stack.append(start)
        on_stack.add(start)
        nbrs = sorted(n for n in edges.get(start, set()) if n in node_set)
        call_stack.append((start, nbrs, 0))

        while call_stack:
            v, v_nbrs, pos = call_stack[-1]
            if pos < len(v_nbrs):
                call_stack[-1] = (v, v_nbrs, pos + 1)
                w = v_nbrs[pos]
                if w not in indices:
                    indices[w] = index_counter
                    lowlink[w] = index_counter
                    index_counter += 1
                    stack.append(w)
                    on_stack.add(w)
                    w_nbrs = sorted(n for n in edges.get(w, set()) if n in node_set)
                    call_stack.append((w, w_nbrs, 0))
                elif w in on_stack:
                    if indices[w] < lowlink[v]:
                        lowlink[v] = indices[w]
            else:
                call_stack.pop()
                if lowlink[v] == indices[v]:
                    comp: list[str] = []
                    while True:
                        w = stack.pop()
                        on_stack.remove(w)
                        comp.append(w)
                        if w == v:
                            break
                    sccs.append(sorted(comp))
                if call_stack:
                    parent = call_stack[-1][0]
                    if lowlink[v] < lowlink[parent]:
                        lowlink[parent] = lowlink[v]

    for node in sorted_nodes:
        if node not in indices:
            _strongconnect(node)

    return sccs


def _is_empty_python_init(file_relpath: str, stripped_bytes: bytes, adapter: TreeSitterAdapter) -> bool:
    if adapter.language_id != "python":
        return False
    if Path(file_relpath).name != "__init__.py":
        return False
    tree = adapter.parse_bytes(stripped_bytes, file_relpath)
    effective = [
        c
        for c in tree.root_node.children
        if c.is_named and c.type not in adapter.comment_node_types
    ]
    return len(effective) == 0


def _collect_source_files(root_dir: Path, registry: AdapterRegistry) -> list[str]:
    """Collect recognized source files with hard pruning of cache/deps dirs and bidirectional .git exclusion."""
    resolved = root_dir.resolve(strict=False)
    found: list[str] = []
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
            adapter = registry.resolve_for_file(rel, raw)
            if adapter is not None:
                found.append(rel)
    found.sort()
    return found


def _entity_node_hash_in_stripped(
    stripped_bytes: bytes,
    ent: ExtractedEntity,
    adapter: TreeSitterAdapter,
) -> str:
    """Compute operator-preserving position-independent canonical CST hash for an entity in stripped tree."""
    tree = adapter.parse_bytes(stripped_bytes, ent.file_path)
    target = tree.root_node.descendant_for_byte_range(ent.start_byte, ent.end_byte)
    if target is None:
        return sha256_text(
            stripped_bytes[ent.start_byte : ent.end_byte].decode("utf-8", errors="replace").strip()
        )
    # Walk up if descendant landed inside a child of the exact byte span
    while target.parent is not None and target.parent.start_byte == ent.start_byte and target.parent.end_byte == ent.end_byte:
        target = target.parent
    return canonical_node_hash(target, stripped_bytes, skip_comment_types=adapter.comment_node_types)


def _resolve_cross_file_owner_type(
    placeholder_owner: str,
    file_relpath: str,
    all_type_ids_by_simple_name: dict[str, list[str]],
) -> str | None:
    """Pass 2: resolve `*::<TypeName>` to `<type_file>::<TypeName>` across repository."""
    if not placeholder_owner.startswith("*::"):
        return placeholder_owner
    simple_name = placeholder_owner[3:]
    candidates = all_type_ids_by_simple_name.get(simple_name, [])
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]
    # Prefer same directory, then deterministic sorted first
    file_parent = Path(file_relpath).parent.as_posix()
    same_dir = [c for c in candidates if Path(c.split("::", 1)[0]).parent.as_posix() == file_parent]
    if len(same_dir) == 1:
        return same_dir[0]
    return sorted(same_dir or candidates)[0]


def _resolve_module_imports_to_files(
    file_relpath: str,
    preamble: ModulePreambleInfo,
    all_source_files: set[str],
) -> set[str]:
    """Heuristically resolve repository-internal module dependencies from import bindings."""
    deps: set[str] = set()
    stem_map: dict[str, list[str]] = {}
    dotted_map: dict[str, str] = {}
    for fp in all_source_files:
        p = Path(fp)
        stem_map.setdefault(p.stem, []).append(fp)
        no_ext = fp.rsplit(".", 1)[0]
        dotted_map[no_ext.replace("/", ".")] = fp
        if no_ext.endswith("/__init__"):
            dotted_map[no_ext[: -len("/__init__")].replace("/", ".")] = fp

    for binding in preamble.import_bindings:
        # Check exact dotted module paths (Python `from a.b import c` / `import a.b`)
        tokens = [
            tok.strip("\"'`;,()")
            for tok in binding.replace("/", ".").split()
            if tok not in ("import", "from", "as", "use", "require", "#include")
        ]
        for tok in tokens:
            if tok in dotted_map and dotted_map[tok] != file_relpath:
                deps.add(dotted_map[tok])
            # Relative ./foo or ../foo in JS/TS/C
            clean = tok.lstrip(".")
            if clean in dotted_map and dotted_map[clean] != file_relpath:
                deps.add(dotted_map[clean])
            parts = clean.split(".")
            if parts and parts[-1] in stem_map:
                cands = [c for c in stem_map[parts[-1]] if c != file_relpath]
                if len(cands) == 1:
                    deps.add(cands[0])
    return deps


def index_repository_ast(
    root_dir: Path,
    *,
    registry: AdapterRegistry | None = None,
    explicit_files: Sequence[str] | None = None,
) -> ASTIndex:
    """Build deterministic dual-tree ASTIndex across repository with Pass-2 cross-file resolution."""
    resolved = Path(root_dir).resolve(strict=False)
    reg = registry or AdapterRegistry(resolved)

    source_files = (
        sorted({f.replace("\\", "/") for f in explicit_files})
        if explicit_files is not None
        else _collect_source_files(resolved, reg)
    )
    source_file_set = set(source_files)
    index = ASTIndex(root_dir=resolved, source_files=source_files)

    # Pass 1: per-file dual-tree extraction (original tree -> line ranges; stripped tree -> CST hashes)
    extracted_all: dict[str, ExtractedEntity] = {}
    self_hashes: dict[str, str] = {}
    type_ids_by_simple_name: dict[str, list[str]] = {}
    module_entity_ids: dict[str, list[str]] = {}

    for rel in source_files:
        fp = resolved / rel
        if not fp.is_file():
            continue
        raw_bytes = fp.read_bytes()
        adapter = reg.resolve_for_file(rel, raw_bytes)
        if adapter is None or not isinstance(adapter, TreeSitterAdapter):
            continue

        norm_raw = decode_and_normalize_source(raw_bytes, rel)
        stripped = adapter.strip_comments_and_docs(norm_raw, rel)

        # Original tree: ONLY extract line numbers & local variables keyed by entity_id (NEVER reuse byte offsets across trees!)
        orig_entities = adapter.extract_entities_and_calls(rel, norm_raw)
        orig_lines = {e.entity_id: (e.start_line, e.end_line) for e in orig_entities}
        for orig_ent in orig_entities:
            if orig_ent.entity_type == "function":
                lvars = adapter.extract_local_variables_in_span(
                    norm_raw,
                    orig_ent.start_byte,
                    orig_ent.end_byte,
                    rel,
                )
                if lvars:
                    index.local_variables[orig_ent.entity_id] = lvars
        orig_total_lines = max(1, norm_raw.count(b"\n") + (0 if norm_raw.endswith(b"\n") else 1))
        index.original_line_ranges[rel] = (1, orig_total_lines)

        # Stripped tree: compute operator-preserving canonical CST hashes, preambles, type fields, and entities
        stripped_tree = adapter.parse_bytes(stripped, rel)
        mod_ast_hash = canonical_node_hash(
            stripped_tree.root_node,
            stripped,
            skip_comment_types=adapter.comment_node_types,
        )
        index.module_ast_hashes[rel] = mod_ast_hash

        is_empty_pkg = _is_empty_python_init(rel, stripped, adapter)
        if is_empty_pkg:
            index.empty_package_markers.add(rel)

        preamble = adapter.extract_module_preamble_ast(rel, stripped)
        index.module_preambles[rel] = preamble

        tfields_map = adapter.extract_type_fields_ast(rel, stripped)
        index.type_fields.update(tfields_map)

        stripped_entities = adapter.extract_entities_and_calls(rel, stripped)
        mod_ents: list[str] = []

        for ent in stripped_entities:
            extracted_all[ent.entity_id] = ent
            mod_ents.append(ent.entity_id)
            index.stripped_byte_spans[ent.entity_id] = (ent.start_byte, ent.end_byte)
            index.signatures[ent.entity_id] = ent.signature

            # Map line numbers from original tree by entity_id (fallback to stripped line range if needed)
            sl, el = orig_lines.get(ent.entity_id, (ent.start_line, ent.end_line))
            index.original_line_ranges[ent.entity_id] = (sl, max(sl, el))

            self_hashes[ent.entity_id] = _entity_node_hash_in_stripped(stripped, ent, adapter)

            if ent.entity_type == "type_container":
                simple = ent.name.split(".")[-1]
                type_ids_by_simple_name.setdefault(simple, []).append(ent.entity_id)

        module_entity_ids[rel] = mod_ents

        # Module-level self_hash is mod_ast_hash
        self_hashes[rel] = mod_ast_hash

    # Pass 2: cross-file owner_type_id resolution & owner_type_fields_hash backfill
    resolved_owners: dict[str, str | None] = {}
    resolved_owner_fields_hash: dict[str, str] = {}
    for eid, ent in extracted_all.items():
        if ent.owner_type_id is not None:
            is_cross_file_placeholder = ent.owner_type_id.startswith("*::")
            actual_owner = _resolve_cross_file_owner_type(
                ent.owner_type_id,
                ent.file_path,
                type_ids_by_simple_name,
            )
            resolved_owners[eid] = actual_owner
            if actual_owner and actual_owner in index.type_fields:
                tf = index.type_fields[actual_owner]
                resolved_owner_fields_hash[eid] = tf.owner_type_fields_hash
                if is_cross_file_placeholder and ent.language in ("c", "cpp"):
                    ent.referenced_owner_fields = sorted(
                        set(ent.referenced_owner_fields) & set(tf.fields_hash_map.keys())
                    )
            else:
                resolved_owner_fields_hash[eid] = ""
                if is_cross_file_placeholder and ent.language in ("c", "cpp"):
                    ent.referenced_owner_fields = []
        else:
            resolved_owners[eid] = None
            resolved_owner_fields_hash[eid] = ""

    # Pass 3: build dual-view call graph (direct_static_edges & conservative_static_edges)
    # Index entities by simple symbol name and (file, simple_name)
    by_file_and_sym: dict[tuple[str, str], list[str]] = {}
    by_global_sym: dict[str, list[str]] = {}
    for eid, ent in extracted_all.items():
        base_sym = extract_base_symbol_name(eid)
        by_file_and_sym.setdefault((ent.file_path, base_sym), []).append(eid)
        by_global_sym.setdefault(base_sym, []).append(eid)

    for rel in source_files:
        preamble = index.module_preambles.get(rel)
        deps = _resolve_module_imports_to_files(rel, preamble, source_file_set) if preamble else set()
        index.module_dependencies[rel] = deps

    all_callable_ids = sorted(extracted_all.keys())
    for eid in all_callable_ids:
        ent = extracted_all[eid]
        direct_targets: set[str] = set()
        conservative_targets: set[str] = set()
        owner_id = resolved_owners.get(eid)

        for raw_call in ent.called_symbols:
            simple = raw_call.split(".")[-1].split("::")[-1].split("->")[-1].strip()
            if not simple:
                continue

            # 1. Check same-class method call (self.foo / this.foo)
            if owner_id is not None:
                cand_member = f"{owner_id}::{simple}"
                if cand_member in extracted_all and cand_member != eid:
                    direct_targets.add(cand_member)
                    conservative_targets.add(cand_member)
                    continue

            # 2. Check same-file entity
            same_file_cands = [c for c in by_file_and_sym.get((ent.file_path, simple), []) if c != eid]
            if len(same_file_cands) == 1:
                direct_targets.add(same_file_cands[0])
                conservative_targets.add(same_file_cands[0])
                continue
            if len(same_file_cands) > 1:
                conservative_targets.update(same_file_cands)
                # Direct only for concrete non-overload if unique
                non_ov = [c for c in same_file_cands if "[overload#" not in c]
                if len(non_ov) == 1:
                    direct_targets.add(non_ov[0])
                continue

            # 3. Cross-file resolution (prefer imported modules, else unique global symbol)
            global_cands = [c for c in by_global_sym.get(simple, []) if c != eid]
            if not global_cands:
                continue
            mod_deps = index.module_dependencies.get(ent.file_path, set())
            dep_cands = [c for c in global_cands if extracted_all[c].file_path in mod_deps]
            if len(dep_cands) == 1:
                direct_targets.add(dep_cands[0])
                conservative_targets.add(dep_cands[0])
            elif len(dep_cands) > 1:
                conservative_targets.update(dep_cands)
            elif len(global_cands) == 1:
                direct_targets.add(global_cands[0])
                conservative_targets.add(global_cands[0])
            else:
                # Ambiguous cross-file call: conservative includes all candidates
                conservative_targets.update(global_cands)

        # Cross-file receiver/type reference also adds module dependency
        if owner_id and "::" in owner_id:
            owner_file = owner_id.split("::", 1)[0]
            if owner_file != ent.file_path and owner_file in source_file_set:
                index.module_dependencies.setdefault(ent.file_path, set()).add(owner_file)

        for target_id in direct_targets:
            t_file = extracted_all[target_id].file_path
            if t_file != ent.file_path and t_file not in index.empty_package_markers:
                index.module_dependencies.setdefault(ent.file_path, set()).add(t_file)

        index.direct_static_edges[eid] = direct_targets
        index.conservative_static_edges[eid] = conservative_targets

    # Prune empty package markers from module_dependencies to prevent dangling refs
    for rel in list(index.module_dependencies.keys()):
        index.module_dependencies[rel] -= index.empty_package_markers

    # Pass 4: Tarjan SCC condensation over conservative call graph -> deterministic closure_hash
    sccs = compute_tarjan_scc(all_callable_ids, index.conservative_static_edges)
    node_to_scc_idx: dict[str, int] = {}
    for idx_scc, comp in enumerate(sccs):
        for nid in comp:
            node_to_scc_idx[nid] = idx_scc

    # Build condensed DAG edges (SCC idx -> downstream SCC indices)
    scc_dag: dict[int, set[int]] = {i: set() for i in range(len(sccs))}
    for eid in all_callable_ids:
        u = node_to_scc_idx[eid]
        for dst in index.conservative_static_edges.get(eid, set()):
            if dst in node_to_scc_idx:
                v = node_to_scc_idx[dst]
                if u != v:
                    scc_dag[u].add(v)

    # Memoized SCC transitive closure hash (Tarjan outputs reverse topological order!)
    scc_closure_hashes: dict[int, str] = {}

    def _get_scc_hash(scc_idx: int) -> str:
        if scc_idx in scc_closure_hashes:
            return scc_closure_hashes[scc_idx]
        comp = sccs[scc_idx]
        member_parts: list[str] = []
        for nid in comp:
            ent = extracted_all[nid]
            pre_h = index.module_preambles[ent.file_path].preamble_hash
            own_h = resolved_owner_fields_hash.get(nid, "")
            member_parts.append(f"{nid}|{self_hashes[nid]}|{pre_h}|{own_h}")
        child_parts = sorted(_get_scc_hash(ch) for ch in scc_dag[scc_idx])
        digest = sha256_text("SCC:" + ";".join(member_parts) + "->" + ",".join(child_parts))
        scc_closure_hashes[scc_idx] = digest
        return digest

    func_closure_hashes: dict[str, str] = {}
    for eid in all_callable_ids:
        ent = extracted_all[eid]
        if ent.entity_type == "function":
            pre_h = index.module_preambles[ent.file_path].preamble_hash
            own_h = resolved_owner_fields_hash.get(eid, "")
            scc_h = _get_scc_hash(node_to_scc_idx[eid])
            func_closure_hashes[eid] = sha256_text(
                f"T1:{eid}|{self_hashes[eid]}|{pre_h}|{own_h}|{scc_h}"
            )

    # T2 closure hashes for type_containers (include type self_hash + fields_hash + member method closure hashes)
    type_closure_hashes: dict[str, str] = {}
    for eid in all_callable_ids:
        ent = extracted_all[eid]
        if ent.entity_type == "type_container":
            tinfo = index.type_fields.get(eid)
            tf_h = tinfo.owner_type_fields_hash if tinfo else ""
            member_closures = sorted(
                f"{mid}:{func_closure_hashes[mid]}"
                for mid, m_owner in resolved_owners.items()
                if m_owner == eid and mid in func_closure_hashes
            )
            type_closure_hashes[eid] = sha256_text(
                f"T2:{eid}|{self_hashes[eid]}|{tf_h}|" + ",".join(member_closures)
            )

    # Populate EntityFingerprint for functions and type_containers
    for eid in all_callable_ids:
        ent = extracted_all[eid]
        sl, el = index.original_line_ranges[eid]
        pre_h = index.module_preambles[ent.file_path].preamble_hash
        own_id = resolved_owners.get(eid)
        own_fh = resolved_owner_fields_hash.get(eid, "")
        c_hash = (
            func_closure_hashes[eid]
            if ent.entity_type == "function"
            else type_closure_hashes[eid]
        )
        index.entities[eid] = EntityFingerprint(
            entity_id=eid,
            entity_type=ent.entity_type,
            visibility=ent.visibility,
            language=ent.language,
            file_path=ent.file_path,
            is_empty_package_marker=False,
            is_abstract_or_interface=ent.is_abstract_or_interface,
            is_abstract_base_with_concrete_methods=ent.is_abstract_base_with_concrete_methods,
            start_line=sl,
            end_line=el,
            module_preamble_hash=pre_h,
            owner_type_id=own_id,
            owner_type_fields_hash=own_fh,
            referenced_owner_fields=list(ent.referenced_owner_fields),
            self_hash=self_hashes[eid],
            closure_hash=c_hash,
            direct_downstream_ids=sorted(index.direct_static_edges.get(eid, set())),
            conservative_downstream_ids=sorted(index.conservative_static_edges.get(eid, set())),
        )

    # Populate module-level EntityFingerprints (T4 closed-form closure_hash)
    for rel in source_files:
        if rel not in index.module_ast_hashes:
            continue
        fp = resolved / rel
        raw_bytes = fp.read_bytes()
        adapter = reg.resolve_for_file(rel, raw_bytes)
        lang_id = adapter.language_id if adapter else "python"
        sl, el = index.original_line_ranges.get(rel, (1, 1))
        pre_h = index.module_preambles[rel].preamble_hash
        mod_ents = sorted(module_entity_ids.get(rel, []))
        ent_closures = sorted(f"{e}:{index.entities[e].closure_hash}" for e in mod_ents if e in index.entities)
        mod_deps_sorted = sorted(index.module_dependencies.get(rel, set()))
        mod_closure = sha256_text(
            f"T4:{rel}|{index.module_ast_hashes[rel]}|{pre_h}|"
            + ",".join(ent_closures)
            + "|DEPS:"
            + ",".join(mod_deps_sorted)
        )
        index.entities[rel] = EntityFingerprint(
            entity_id=rel,
            entity_type="module",
            visibility="public",
            language=lang_id,
            file_path=rel,
            is_empty_package_marker=rel in index.empty_package_markers,
            start_line=sl,
            end_line=el,
            module_preamble_hash=pre_h,
            self_hash=index.module_ast_hashes[rel],
            closure_hash=mod_closure,
            direct_downstream_ids=mod_deps_sorted,
            conservative_downstream_ids=mod_deps_sorted,
        )

    return index


def compute_tier_closure_hash(
    tier: TestTier,
    target_id: str,
    ast_index: ASTIndex,
    *,
    flow: CrossModuleFlowSpec | None = None,
    pure_tree_hash: str = "",
    functional_assets_hash: str = "",
) -> str:
    """Compute closed-form closure_hash for any of the 5 test tiers (T1..T5)."""
    if tier in (TestTier.T1_FUNCTION, TestTier.T2_TYPE_CONTAINER, TestTier.T4_MODULE):
        ent = ast_index.entities.get(target_id)
        if ent is not None:
            return ent.closure_hash
        return sha256_text(f"{tier.value}:MISSING:{target_id}")
    if tier == TestTier.T3_CROSS_MODULE:
        if flow is None:
            return sha256_text(f"T3:NO_FLOW:{target_id}")
        parts = [
            f"{mid}:{ast_index.entities[mid].closure_hash if mid in ast_index.entities else 'MISSING'}"
            for mid in flow.ordered_modules
        ]
        return sha256_text(f"T3:{flow.flow_id}|" + "->".join(parts))
    # T5_PROJECT_E2E
    all_mod_closures = sorted(
        f"{eid}:{fp.closure_hash}"
        for eid, fp in ast_index.entities.items()
        if fp.entity_type == "module" and not fp.is_empty_package_marker
    )
    return sha256_text(
        f"T5:{target_id}|{pure_tree_hash}|{functional_assets_hash}|" + ",".join(all_mod_closures)
    )


def compute_contract_hash(tier: TestTier, target_id: str, v0_prd: PRDSpec) -> str:
    """Compute canonical contract_hash for a given tier & target from the locked v0 PRDSpec."""
    payload: Any = None
    if tier == TestTier.T1_FUNCTION:
        for mod in v0_prd.modules:
            for fn in mod.functions:
                if fn.entity_id == target_id:
                    payload = fn.model_dump(mode="json")
                    break
            if payload is not None:
                break
            for tc in mod.types:
                for m in tc.methods:
                    if m.entity_id == target_id:
                        payload = m.model_dump(mode="json")
                        break
                if payload is not None:
                    break
    elif tier == TestTier.T2_TYPE_CONTAINER:
        for mod in v0_prd.modules:
            for tc in mod.types:
                if tc.entity_id == target_id:
                    payload = tc.model_dump(mode="json")
                    break
            if payload is not None:
                break
    elif tier == TestTier.T3_CROSS_MODULE:
        flow_id = target_id[len("flow::") :] if target_id.startswith("flow::") else target_id
        for flow in v0_prd.cross_module_flows:
            if flow.flow_id == flow_id:
                payload = flow.model_dump(mode="json")
                break
    elif tier == TestTier.T4_MODULE:
        for mod in v0_prd.modules:
            if mod.entity_id == target_id:
                payload = mod.model_dump(mode="json")
                break
    else:  # T5_PROJECT_E2E
        payload = {
            "project_name": v0_prd.project_name,
            "business_goal": v0_prd.business_goal,
            "boundaries": v0_prd.boundaries.model_dump(mode="json"),
            "e2e_acceptance_scenarios": v0_prd.e2e_acceptance_scenarios,
            "required_static_assets": v0_prd.required_static_assets,
        }

    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(f"{tier.value}:{target_id}:{canonical}".encode("utf-8")).hexdigest()


def collect_1hop_neighbor_contracts(
    target_modules: Sequence[str],
    ast_index: ASTIndex,
) -> dict[str, Any]:
    """Collect compact public interface contracts of direct upstream & downstream modules (1-hop)."""
    targets = {m.replace("\\", "/") for m in target_modules}
    upstream: set[str] = set()
    downstream: set[str] = set()

    for mid in targets:
        for dep in ast_index.module_dependencies.get(mid, set()):
            if dep not in targets and dep not in ast_index.empty_package_markers:
                downstream.add(dep)
    for mod, deps in ast_index.module_dependencies.items():
        if mod not in targets and mod not in ast_index.empty_package_markers and (deps & targets):
            upstream.add(mod)

    neighbors = sorted(upstream | downstream)
    contracts: dict[str, dict[str, Any]] = {}
    rendered_lines: list[str] = []

    for n_mod in neighbors:
        direction = (
            "upstream+downstream"
            if (n_mod in upstream and n_mod in downstream)
            else ("upstream" if n_mod in upstream else "downstream")
        )
        type_dtos: list[str] = []
        pub_sigs: list[str] = []
        for eid, ent in sorted(ast_index.entities.items()):
            if ent.file_path != n_mod:
                continue
            if ent.entity_type == "type_container" and ent.visibility == "public":
                tinfo = ast_index.type_fields.get(eid)
                if tinfo and tinfo.dto_summary:
                    type_dtos.append(tinfo.dto_summary)
                elif eid in ast_index.signatures:
                    pub_sigs.append(ast_index.signatures[eid])
            elif ent.entity_type == "function" and ent.visibility == "public" and eid in ast_index.signatures:
                pub_sigs.append(ast_index.signatures[eid])

        contracts[n_mod] = {
            "direction": direction,
            "public_types": type_dtos,
            "public_signatures": pub_sigs,
        }
        block_lines = [f"# Interface contract ({direction}): {n_mod}"]
        for dto in type_dtos:
            block_lines.extend(f"  {ln}" for ln in dto.splitlines())
        for sig in pub_sigs:
            block_lines.append(f"  {sig}")
        if len(block_lines) > 1:
            rendered_lines.append("\n".join(block_lines))

    return {
        "upstream_modules": sorted(upstream),
        "downstream_modules": sorted(downstream),
        "contracts": contracts,
        "rendered_text": "\n\n".join(rendered_lines),
    }


def build_module_slice_bundle(
    pure_dir: Path,
    ast_index: ASTIndex,
    *,
    target_modules: Sequence[str] | None = None,
    with_1hop: bool = True,
) -> dict[str, Any]:
    """Build a compact module-level pure-code slice bundle with optional 1-hop interface contracts."""
    resolved_pure = Path(pure_dir).resolve(strict=False)
    all_non_empty = sorted(
        rel for rel in ast_index.source_files if rel not in ast_index.empty_package_markers
    )
    selected = (
        sorted({m.replace("\\", "/") for m in target_modules if m.strip()})
        if target_modules is not None
        else all_non_empty
    )
    missing = [m for m in selected if m not in ast_index.module_ast_hashes]
    valid = [m for m in selected if m in ast_index.module_ast_hashes]

    target_entries: list[dict[str, Any]] = []
    total_chars = 0
    for mid in valid:
        fp = resolved_pure / mid
        pure_src = fp.read_text(encoding="utf-8", errors="replace") if fp.is_file() else ""
        total_chars += len(pure_src)
        mod_fp = ast_index.entities.get(mid)
        direct_down = sorted(ast_index.module_dependencies.get(mid, set()))
        direct_up = sorted(
            other for other, deps in ast_index.module_dependencies.items() if mid in deps and other != mid
        )
        mod_entities = [
            {
                "entity_id": eid,
                "entity_type": ent.entity_type,
                "visibility": ent.visibility,
                "signature": ast_index.signatures.get(eid, ""),
                "start_line": ent.start_line,
                "end_line": ent.end_line,
                "self_hash": ent.self_hash,
            }
            for eid, ent in sorted(ast_index.entities.items())
            if ent.file_path == mid and ent.entity_type in ("function", "type_container")
        ]
        target_entries.append(
            {
                "file_path": mid,
                "language": mod_fp.language if mod_fp else "unknown",
                "module_ast_hash": ast_index.module_ast_hashes.get(mid, ""),
                "pure_source": pure_src,
                "entities": mod_entities,
                "direct_upstream": direct_up,
                "direct_downstream": direct_down,
            }
        )

    neighbor_info: dict[str, Any] = {
        "upstream_modules": [],
        "downstream_modules": [],
        "contracts": {},
        "rendered_text": "",
    }
    if with_1hop and valid:
        neighbor_info = collect_1hop_neighbor_contracts(valid, ast_index)
        total_chars += len(neighbor_info["rendered_text"])

    return {
        "target_modules": target_entries,
        "missing_modules": missing,
        "neighbor_contracts": neighbor_info["contracts"],
        "neighbor_contracts_text": neighbor_info["rendered_text"],
        "upstream_modules": neighbor_info["upstream_modules"],
        "downstream_modules": neighbor_info["downstream_modules"],
        "total_chars": total_chars,
    }


def compute_changed_modules_since(
    repo_root: Path,
    since_ref: str,
    ast_index: ASTIndex,
) -> dict[str, Any]:
    """Compute changed source modules since a git ref and their 1-hop impacted neighbors."""
    import subprocess

    resolved_root = Path(repo_root).resolve(strict=False)
    proc = subprocess.run(
        ["git", "-c", "core.quotepath=false", "diff", "--name-only", since_ref, "--"],
        cwd=str(resolved_root),
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git diff failed for ref {since_ref!r}: {proc.stderr.strip()}")

    raw_changed = sorted({ln.strip().replace("\\", "/") for ln in proc.stdout.splitlines() if ln.strip()})
    known_sources = set(ast_index.source_files)
    changed_modules = sorted(p for p in raw_changed if p in known_sources and p not in ast_index.empty_package_markers)

    impacted_1hop: set[str] = set()
    for mid in changed_modules:
        impacted_1hop.update(ast_index.module_dependencies.get(mid, set()))
    for mod, deps in ast_index.module_dependencies.items():
        if deps & set(changed_modules):
            impacted_1hop.add(mod)
    impacted_1hop -= set(changed_modules)
    impacted_1hop -= ast_index.empty_package_markers

    return {
        "since_ref": since_ref,
        "changed_files": raw_changed,
        "changed_modules": changed_modules,
        "impacted_1hop_modules": sorted(impacted_1hop),
    }
