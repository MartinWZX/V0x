"""XSS-safe Single-HTML Workbench (PRD v0 Blueprint, Multi-Round Dual-Diff, and Traceability Mindmap)."""

from __future__ import annotations

from importlib import resources
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Sequence

from jinja2 import Environment, StrictUndefined

from v0x.core.schemas import DualDiffReport, MindmapNodeMeta, PRDSpec
from v0x.infra.ast_indexer import ASTIndex
from v0x.infra.privacy_scanner import scan_paths, scan_text_content

_DEFAULT_MAX_SOURCE_BYTES = 2 * 1024 * 1024  # 2 MiB browser OOM guard
_DEGRADED_WINDOW_LINES = 120
_UNIFIED_TEMPLATE_NAME = "v0x_report.html"

_JINJA_ENV = Environment(
    undefined=StrictUndefined,
    autoescape=False,
    keep_trailing_newline=True,
)


class VisualizerError(RuntimeError):
    """Structured error raised when visual artifact rendering fails privacy or I/O checks."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


def safe_embed_json(payload: Any) -> str:
    """Serialize JSON safely for embedding inside `<script type="application/json">`."""
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return (
        raw.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _load_html_template(filename: str) -> str:
    return resources.files("v0x").joinpath("templates", filename).read_text(encoding="utf-8")


def _atomic_write_utf8(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _is_inside_v0x_dir(output_path: Path, repo_root: Path | None) -> bool:
    resolved_out = output_path.resolve(strict=False)
    if repo_root is not None:
        v0x_dir = (repo_root.resolve(strict=False) / ".v0x").resolve(strict=False)
        if resolved_out.is_relative_to(v0x_dir):
            return True
    return ".v0x" in resolved_out.parts


def _extract_json_island(html: str, script_id: str) -> dict[str, Any] | None:
    """Safely extract and parse an embedded `<script type="application/json">` island."""
    m = re.search(
        rf'<script\s+id="{re.escape(script_id)}"\s+type="application/json">(.*?)</script>',
        html,
        flags=re.DOTALL,
    )
    if not m:
        return None
    raw = m.group(1).strip()
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def _round_sort_key(item: dict[str, Any]) -> tuple[int, int]:
    phase_rank = 0 if item.get("phase") == "pre_v0_refinement" else 1
    try:
        rnum = int(item.get("round_num", 0))
    except (TypeError, ValueError):
        rnum = 0
    return (phase_rank, rnum)


def _upsert_round(
    rounds: Sequence[dict[str, Any]],
    report: DualDiffReport,
) -> tuple[list[dict[str, Any]], int]:
    """Insert or replace a DualDiffReport matching (phase, round_num), returning (sorted_rounds, active_idx)."""
    entry = report.model_dump(mode="json")
    target_key = _round_sort_key(entry)
    merged: list[dict[str, Any]] = []
    replaced = False
    for existing in rounds:
        if not isinstance(existing, dict):
            continue
        if _round_sort_key(existing) == target_key:
            merged.append(entry)
            replaced = True
        else:
            merged.append(existing)
    if not replaced:
        merged.append(entry)
    merged.sort(key=_round_sort_key)
    active_idx = next(
        (i for i, r in enumerate(merged) if _round_sort_key(r) == target_key),
        len(merged) - 1,
    )
    return merged, active_idx


def _load_existing_workbench_state(output_path: Path) -> dict[str, Any]:
    """Load existing single-HTML workbench state so updates preserve prior blueprint/rounds/mindmap."""
    empty: dict[str, Any] = {
        "project_name": "",
        "v0_blueprint": None,
        "rounds": [],
        "final_mindmap": None,
    }
    resolved = Path(output_path).resolve(strict=False)
    if not resolved.is_file():
        return empty
    try:
        html = resolved.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return empty

    meta = _extract_json_island(html, "v0x-workbench-meta") or {}
    diff_island = _extract_json_island(html, "v0x-dual-diff-data") or {}
    v0_island = _extract_json_island(html, "v0x-v0-blueprint-data")
    mm_island = _extract_json_island(html, "v0x-mindmap-data")

    rounds: list[dict[str, Any]] = []
    raw_rounds = diff_island.get("rounds")
    if isinstance(raw_rounds, list):
        rounds = [r for r in raw_rounds if isinstance(r, dict) and r.get("round_num") is not None]
    elif diff_island.get("round_num") is not None and diff_island.get("phase") is not None:
        rounds = [diff_island]
    rounds.sort(key=_round_sort_key)

    has_v0 = bool(meta.get("has_v0_blueprint"))
    has_final = bool(meta.get("has_final_mindmap"))
    v0_blueprint: dict[str, Any] | None = None
    final_mindmap: dict[str, Any] | None = None

    if has_v0:
        if v0_island and v0_island.get("nodes"):
            v0_blueprint = v0_island
        elif not has_final and mm_island and mm_island.get("nodes"):
            v0_blueprint = mm_island
    if has_final and mm_island and mm_island.get("nodes"):
        final_mindmap = mm_island
    elif not meta and mm_island and mm_island.get("nodes"):
        # Legacy single-mindmap HTML fallback
        if mm_island.get("source_files") or mm_island.get("entity_source_windows"):
            final_mindmap = mm_island
        else:
            v0_blueprint = mm_island

    proj_name = str(meta.get("project_name") or "")
    if not proj_name:
        if final_mindmap and final_mindmap.get("project_name"):
            proj_name = str(final_mindmap["project_name"])
        elif v0_blueprint and v0_blueprint.get("project_name"):
            proj_name = str(v0_blueprint["project_name"])

    return {
        "project_name": proj_name,
        "v0_blueprint": v0_blueprint,
        "rounds": rounds,
        "final_mindmap": final_mindmap,
    }


def _write_and_verify_html(
    html: str,
    output_path: Path,
    *,
    repo_root: Path | None = None,
) -> Path:
    """Partitioned privacy self-check: pre-screen content before atomic write so existing HTML is never corrupted."""
    resolved_out = Path(output_path).resolve(strict=False)
    pre_existed = resolved_out.exists()
    in_v0x = _is_inside_v0x_dir(resolved_out, repo_root)

    # Always pre-check rendered content BEFORE touching the destination file
    pre_rep = scan_text_content(html, f"<{resolved_out.name}>")
    if not pre_rep.passed:
        details = "; ".join(f"{v.category}:{v.line_number or 0}" for v in pre_rep.violations[:5])
        raise VisualizerError(
            "VISUALIZER_PRIVACY_BLOCKED",
            f"Rendered visual report {resolved_out.name} failed content privacy check: {details}",
        )

    _atomic_write_utf8(resolved_out, html)
    if in_v0x or repo_root is None:
        return resolved_out

    # Publishable directory -> also verify via scan_paths (removing file only if newly created)
    resolved_repo = Path(repo_root).resolve(strict=False)
    if resolved_out.is_relative_to(resolved_repo):
        rel = resolved_out.relative_to(resolved_repo).as_posix()
        rep = scan_paths(resolved_repo, [rel])
        if not rep.passed:
            if not pre_existed:
                try:
                    resolved_out.unlink()
                except OSError:
                    pass
            details = "; ".join(f"{v.category}:{v.file_relpath}:{v.line_number or 0}" for v in rep.violations[:5])
            raise VisualizerError(
                "VISUALIZER_PRIVACY_BLOCKED",
                f"Publishable visual artifact failed scan_paths privacy check: {details}",
            )
    return resolved_out


def _render_workbench_html(
    output_path: Path,
    *,
    project_name: str,
    active_view: str,
    v0_blueprint: dict[str, Any] | None,
    rounds: Sequence[dict[str, Any]],
    active_round_index: int,
    final_mindmap: dict[str, Any] | None,
    repo_root: Path | None = None,
) -> Path:
    """Render the unified single-HTML workbench containing blueprint, multi-round diffs, and mindmap."""
    rounds_list = [r for r in rounds if isinstance(r, dict)]
    has_v0 = bool(v0_blueprint)
    has_diff = bool(rounds_list)
    has_final = bool(final_mindmap)

    if rounds_list:
        safe_idx = max(0, min(active_round_index, len(rounds_list) - 1))
        active_round = rounds_list[safe_idx]
        dual_diff_payload: dict[str, Any] = {
            **active_round,
            "rounds": rounds_list,
            "active_round_index": safe_idx,
        }
    else:
        dual_diff_payload = {"rounds": [], "active_round_index": 0}

    # Avoid duplicating Stage-1 payload when final mindmap has not yet been rendered:
    # `#v0x-mindmap-data` always holds final_mindmap if present, else v0_blueprint, else {}.
    if has_final:
        mindmap_island: dict[str, Any] = final_mindmap or {}
        v0_island: dict[str, Any] = v0_blueprint or {}
    elif has_v0:
        mindmap_island = v0_blueprint or {}
        v0_island = {}
    else:
        mindmap_island = {}
        v0_island = {}

    meta_payload: dict[str, Any] = {
        "schema": "v0x_workbench_v1",
        "project_name": project_name or "V0x",
        "active_view": active_view,
        "has_v0_blueprint": has_v0,
        "has_dual_diff": has_diff,
        "has_final_mindmap": has_final,
    }

    template = _JINJA_ENV.from_string(_load_html_template(_UNIFIED_TEMPLATE_NAME))
    html = template.render(
        workbench_meta_json=safe_embed_json(meta_payload),
        dual_diff_json=safe_embed_json(dual_diff_payload),
        v0_blueprint_json=safe_embed_json(v0_island),
        mindmap_json=safe_embed_json(mindmap_island),
    )
    return _write_and_verify_html(html, output_path, repo_root=repo_root)


def render_dual_diff_html(
    report: DualDiffReport,
    output_path: Path,
    *,
    repo_root: Path | None = None,
    history_reports: Sequence[DualDiffReport] | None = None,
    project_name: str | None = None,
    preserve_existing: bool = True,
) -> Path:
    """Render/update single-HTML workbench with multi-round Dual-Diff history and partitioned privacy check."""
    state = (
        _load_existing_workbench_state(output_path)
        if preserve_existing
        else {"project_name": "", "v0_blueprint": None, "rounds": [], "final_mindmap": None}
    )
    rounds: list[dict[str, Any]] = list(state["rounds"])
    for prev in history_reports or ():
        rounds, _ = _upsert_round(rounds, prev)
    rounds, active_idx = _upsert_round(rounds, report)

    resolved_project = project_name or state["project_name"] or "V0x"
    return _render_workbench_html(
        output_path,
        project_name=resolved_project,
        active_view="dual_diff",
        v0_blueprint=state["v0_blueprint"],
        rounds=rounds,
        active_round_index=active_idx,
        final_mindmap=state["final_mindmap"],
        repo_root=repo_root,
    )


def _extract_120_line_window(file_text: str, start_line: int | None, end_line: int | None) -> tuple[int, str]:
    lines = file_text.splitlines()
    total = len(lines)
    if total == 0:
        return 1, ""
    s = max(1, start_line or 1)
    e = max(s, min(total, end_line or s))
    span = e - s + 1
    if span >= _DEGRADED_WINDOW_LINES:
        w_start = s
        w_end = min(total, s + _DEGRADED_WINDOW_LINES - 1)
    else:
        pad = (_DEGRADED_WINDOW_LINES - span) // 2
        w_start = max(1, s - pad)
        w_end = min(total, w_start + _DEGRADED_WINDOW_LINES - 1)
        if w_end - w_start + 1 < _DEGRADED_WINDOW_LINES:
            w_start = max(1, w_end - _DEGRADED_WINDOW_LINES + 1)
    return w_start, "\n".join(lines[w_start - 1 : w_end])


def _format_prd_v0_root_summary(v0_prd: PRDSpec) -> str:
    parts = [
        f"PRD {v0_prd.version_tag} ({v0_prd.source_mode}) | Languages: {', '.join(v0_prd.target_languages)}",
        f"Goal: {v0_prd.business_goal}",
    ]
    if v0_prd.boundaries.positive_boundaries:
        parts.append("Positive Boundaries:\n  + " + "\n  + ".join(v0_prd.boundaries.positive_boundaries))
    if v0_prd.boundaries.negative_boundaries:
        parts.append("Negative Boundaries:\n  - " + "\n  - ".join(v0_prd.boundaries.negative_boundaries))
    if v0_prd.cross_module_flows:
        flows_str = "; ".join(f"{fl.flow_id} ({' -> '.join(fl.ordered_modules)})" for fl in v0_prd.cross_module_flows)
        parts.append(f"Cross-Module Flows: {flows_str}")
    if v0_prd.e2e_acceptance_scenarios:
        parts.append("E2E Acceptance:\n  * " + "\n  * ".join(v0_prd.e2e_acceptance_scenarios))
    return "\n".join(parts)


def _ensure_submodule_chain(
    module_relpath: str,
    root_id: str,
    node_map: dict[str, MindmapNodeMeta],
) -> str:
    """Create intermediate `submodule` package nodes for directory hierarchy and return direct parent ID."""
    parts = module_relpath.replace("\\", "/").split("/")
    if len(parts) <= 1:
        return root_id
    parent = root_id
    acc: list[str] = []
    for seg in parts[:-1]:
        acc.append(seg)
        sub_path = "/".join(acc)
        sub_id = f"submodule::{sub_path}"
        if sub_id not in node_map:
            node_map[sub_id] = MindmapNodeMeta(
                entity_id=sub_id,
                parent_entity_id=parent,
                node_kind="submodule",
                label=seg,
                responsibility_summary=f"Package / submodule directory `{sub_path}/`",
            )
        parent = sub_id
    return parent


def _find_global_var_line(file_text: str | None, var_name: str) -> int | None:
    """Locate 1-based line number of a top-level global variable/constant declaration."""
    if not file_text:
        return None
    escaped = re.escape(var_name)
    pat = re.compile(
        rf"^(?:export\s+)?(?:pub(?:\([^)]*\))?\s+)?(?:(?:const|let|var|static|final|#define)\s+)?{escaped}\b\s*(?:[:=]|$)"
    )
    for idx, line in enumerate(file_text.splitlines(), start=1):
        if pat.match(line):
            return idx
    return None


def _normalize_and_overwrite_nodes(
    project_name: str,
    v0_prd: PRDSpec,
    nodes: Sequence[MindmapNodeMeta],
    ast_index: ASTIndex,
    *,
    file_texts: dict[str, str] | None = None,
    root_extra_summary: str = "",
) -> list[MindmapNodeMeta]:
    """Deterministically build PRD-rooted tree: PRD -> submodules -> modules -> types -> functions, fields, globals & locals."""
    root_id = f"project::{project_name}"
    node_map: dict[str, MindmapNodeMeta] = {}

    # 1. Always anchor root node on PRD v0 / PRD V0x
    root_label = (
        f"PRD v0 · {project_name}"
        if v0_prd.version_tag == "v0"
        else f"PRD {v0_prd.version_tag} · {project_name}"
    )
    root_summary = _format_prd_v0_root_summary(v0_prd)
    if root_extra_summary:
        root_summary = f"{root_extra_summary}\n{root_summary}"
    node_map[root_id] = MindmapNodeMeta(
        entity_id=root_id,
        parent_entity_id=None,
        node_kind="project",
        label=root_label,
        responsibility_summary=root_summary,
        schema_key="project_name",
    )

    def _schema_key_for_fp(eid: str, fp: Any) -> str:
        if fp.entity_type == "module":
            return f"modules[{fp.file_path}]"
        if fp.entity_type == "type_container":
            return f"modules[{fp.file_path}].types[{eid}]"
        if fp.owner_type_id and fp.owner_type_id in ast_index.entities:
            return f"modules[{fp.file_path}].types[{fp.owner_type_id}].methods[{eid}]"
        return f"modules[{fp.file_path}].functions[{eid}]"

    # 2. Ingest caller-provided nodes with deterministic AST overwrite
    for node in nodes:
        if node.entity_id == root_id:
            continue
        if node.entity_id in ast_index.entities:
            fp = ast_index.entities[node.entity_id]
            parent_id = node.parent_entity_id
            if fp.entity_type == "module":
                parent_id = _ensure_submodule_chain(fp.file_path, root_id, node_map)
            elif fp.entity_type == "type_container":
                parent_id = fp.file_path
            else:
                parent_id = (
                    fp.owner_type_id
                    if (fp.owner_type_id and fp.owner_type_id in ast_index.entities)
                    else fp.file_path
                )
            updated = node.model_copy(
                update={
                    "parent_entity_id": parent_id,
                    "label": Path(fp.file_path).name if fp.entity_type == "module" else node.label,
                    "language": fp.language,
                    "file_relpath": fp.file_path,
                    "start_line": fp.start_line,
                    "end_line": fp.end_line,
                    "downstream_entity_ids": list(fp.direct_downstream_ids),
                    "schema_key": _schema_key_for_fp(node.entity_id, fp),
                }
            )
            node_map[node.entity_id] = updated
        else:
            node_map[node.entity_id] = node

    # 3. Fill any AST entities omitted by the model so the mindmap is 100% complete
    v0_mod_ids = {m.entity_id for m in v0_prd.modules}
    v0_mod_resp = {m.entity_id: m.responsibility for m in v0_prd.modules}
    for eid, fp in sorted(ast_index.entities.items()):
        if fp.is_empty_package_marker and eid not in v0_mod_ids:
            continue
        if eid in node_map:
            continue
        if fp.entity_type == "module":
            parent_id = _ensure_submodule_chain(fp.file_path, root_id, node_map)
            label = Path(fp.file_path).name
            summary = v0_mod_resp.get(eid, f"Module {eid}")
        elif fp.entity_type == "type_container":
            parent_id = fp.file_path
            label = eid.split("::")[-1]
            summary = ast_index.signatures.get(eid, eid)
        else:
            parent_id = (
                fp.owner_type_id
                if (fp.owner_type_id and fp.owner_type_id in ast_index.entities)
                else fp.file_path
            )
            label = eid.split("::")[-1]
            summary = ast_index.signatures.get(eid, eid)
        node_map[eid] = MindmapNodeMeta(
            entity_id=eid,
            parent_entity_id=parent_id,
            node_kind=fp.entity_type,
            label=label,
            language=fp.language,
            file_relpath=fp.file_path,
            start_line=fp.start_line,
            end_line=fp.end_line,
            responsibility_summary=summary,
            downstream_entity_ids=list(fp.direct_downstream_ids),
            schema_key=_schema_key_for_fp(eid, fp),
        )

    # 4. Extract module-level global variables / constants from AST preambles as `variable` leaf nodes
    texts = file_texts or {}
    for mod_fp, preamble in sorted(ast_index.module_preambles.items()):
        mod_ent = ast_index.entities.get(mod_fp)
        if mod_ent is None or (mod_ent.is_empty_package_marker and mod_fp not in v0_mod_ids):
            continue
        if mod_fp not in node_map:
            continue
        mod_text = texts.get(mod_fp)
        for cname in sorted(preamble.module_constants_hash_map.keys()):
            var_eid = f"{mod_fp}::{cname}"
            if var_eid in node_map:
                continue
            ln = _find_global_var_line(mod_text, cname)
            node_map[var_eid] = MindmapNodeMeta(
                entity_id=var_eid,
                parent_entity_id=mod_fp,
                node_kind="variable",
                label=cname,
                language=mod_ent.language,
                file_relpath=mod_fp,
                start_line=ln,
                end_line=ln,
                responsibility_summary=f"Module-level global variable / constant `{cname}` in {mod_fp}",
                schema_key=f"modules[{mod_fp}].global_variables[{cname}]",
            )

    # 4b. Extract type_container member fields as `variable` leaf nodes
    for tc_id, tinfo in sorted(ast_index.type_fields.items()):
        tc_ent = ast_index.entities.get(tc_id)
        if tc_ent is None or tc_id not in node_map:
            continue
        for fname in sorted(tinfo.fields_hash_map.keys()):
            fld_eid = f"{tc_id}.{fname}"
            if fld_eid in node_map:
                continue
            node_map[fld_eid] = MindmapNodeMeta(
                entity_id=fld_eid,
                parent_entity_id=tc_id,
                node_kind="variable",
                label=fname,
                language=tc_ent.language,
                file_relpath=tc_ent.file_path,
                start_line=tc_ent.start_line,
                end_line=tc_ent.end_line,
                responsibility_summary=f"Member field `{fname}` on {tc_id}",
                schema_key=f"modules[{tc_ent.file_path}].types[{tc_id}].fields[{fname}]",
            )

    # 5. Extract function-local variables as `local_variable` leaf nodes (PRD §6.3)
    for func_eid, local_vars in sorted(ast_index.local_variables.items()):
        func_ent = ast_index.entities.get(func_eid)
        if func_ent is None or func_eid not in node_map:
            continue
        for var_name, ln in local_vars:
            loc_eid = f"{func_eid}::local::{var_name}"
            if loc_eid in node_map:
                continue
            node_map[loc_eid] = MindmapNodeMeta(
                entity_id=loc_eid,
                parent_entity_id=func_eid,
                node_kind="local_variable",
                label=var_name,
                language=func_ent.language,
                file_relpath=func_ent.file_path,
                start_line=ln,
                end_line=ln,
                responsibility_summary=f"Local variable `{var_name}` in {func_eid}",
                schema_key=f"modules[{func_ent.file_path}].functions[{func_eid}].local_variables[{var_name}]",
            )

    kind_order = {
        "project": 0,
        "submodule": 1,
        "module": 2,
        "type_container": 3,
        "function": 4,
        "variable": 5,
        "local_variable": 6,
    }
    return sorted(node_map.values(), key=lambda n: (kind_order.get(n.node_kind, 9), n.entity_id))


def render_prd_v0_mindmap_html(
    project_name: str,
    v0_prd: PRDSpec,
    output_path: Path,
    *,
    repo_root: Path | None = None,
    audit_links: dict[str, Any] | None = None,
    version_label: str = "PRD v0 Blueprint (100% Locked)",
    preserve_existing: bool = True,
) -> Path:
    """Render/update single-HTML workbench with pure PRD Blueprint (preserving existing rounds/mindmap)."""
    root_id = f"project::{project_name}"
    root_label = (
        f"PRD v0 · {project_name}"
        if v0_prd.version_tag == "v0"
        else f"PRD {v0_prd.version_tag} · {project_name}"
    )
    node_map: dict[str, MindmapNodeMeta] = {
        root_id: MindmapNodeMeta(
            entity_id=root_id,
            parent_entity_id=None,
            node_kind="project",
            label=root_label,
            responsibility_summary=_format_prd_v0_root_summary(v0_prd),
        )
    }

    # Add PRD Boundaries & Flows intermediate branch under PRD v0 root
    bounds_id = "submodule::PRD_BOUNDARIES"
    node_map[bounds_id] = MindmapNodeMeta(
        entity_id=bounds_id,
        parent_entity_id=root_id,
        node_kind="submodule",
        label="Boundaries & E2E",
        responsibility_summary="Locked v0 positive boundaries, negative boundaries, and E2E acceptance criteria.",
    )
    for i, b in enumerate(v0_prd.boundaries.positive_boundaries):
        bid = f"project::positive_boundary::{i}"
        node_map[bid] = MindmapNodeMeta(
            entity_id=bid,
            parent_entity_id=bounds_id,
            node_kind="variable",
            label=f"+ boundary #{i + 1}",
            responsibility_summary=f"[POSITIVE BOUNDARY] {b}",
        )
    for i, b in enumerate(v0_prd.boundaries.negative_boundaries):
        bid = f"project::negative_boundary::{i}"
        node_map[bid] = MindmapNodeMeta(
            entity_id=bid,
            parent_entity_id=bounds_id,
            node_kind="variable",
            label=f"- forbidden #{i + 1}",
            responsibility_summary=f"[NEGATIVE BOUNDARY] {b}",
        )
    for i, sc in enumerate(v0_prd.e2e_acceptance_scenarios):
        eid = f"project::e2e_scenario::{i}"
        node_map[eid] = MindmapNodeMeta(
            entity_id=eid,
            parent_entity_id=bounds_id,
            node_kind="variable",
            label=f"e2e #{i + 1}",
            responsibility_summary=f"[E2E ACCEPTANCE] {sc}",
            schema_key="e2e_acceptance_scenarios",
        )
    for fl in v0_prd.cross_module_flows:
        fid = f"flow::{fl.flow_id}"
        node_map[fid] = MindmapNodeMeta(
            entity_id=fid,
            parent_entity_id=bounds_id,
            node_kind="function",
            label=f"flow: {fl.flow_id}",
            responsibility_summary=(
                f"{fl.name}\nChain: {' -> '.join(fl.ordered_modules)}\n"
                f"Input: {fl.input_payload_contract}\nOutput: {fl.expected_output_contract}"
            ),
            downstream_entity_ids=list(fl.ordered_modules),
        )

    for mod in v0_prd.modules:
        sub_parent = _ensure_submodule_chain(mod.file_path, root_id, node_map)
        node_map[mod.entity_id] = MindmapNodeMeta(
            entity_id=mod.entity_id,
            parent_entity_id=sub_parent,
            node_kind="module",
            label=Path(mod.file_path).name,
            language=mod.language,
            file_relpath=mod.file_path,
            responsibility_summary=mod.responsibility,
            downstream_entity_ids=list(mod.dependencies),
            schema_key=f"modules[{mod.entity_id}]",
        )
        for gv in mod.global_variables:
            gv_id = f"{mod.entity_id}::{gv.name}"
            node_map[gv_id] = MindmapNodeMeta(
                entity_id=gv_id,
                parent_entity_id=mod.entity_id,
                node_kind="variable",
                label=gv.name,
                language=mod.language,
                file_relpath=mod.file_path,
                responsibility_summary=f"({gv.scope}: {gv.data_type}) {gv.description}",
                schema_key=f"modules[{mod.entity_id}].global_variables[{gv.name}]",
            )
        for tc in mod.types:
            node_map[tc.entity_id] = MindmapNodeMeta(
                entity_id=tc.entity_id,
                parent_entity_id=mod.entity_id,
                node_kind="type_container",
                label=tc.name,
                language=tc.language,
                file_relpath=mod.file_path,
                responsibility_summary=f"({tc.kind}) {tc.responsibility}",
                schema_key=f"modules[{mod.entity_id}].types[{tc.entity_id}]",
            )
            for fld in tc.fields:
                fld_id = f"{tc.entity_id}.{fld.name}"
                node_map[fld_id] = MindmapNodeMeta(
                    entity_id=fld_id,
                    parent_entity_id=tc.entity_id,
                    node_kind="variable",
                    label=fld.name,
                    language=tc.language,
                    file_relpath=mod.file_path,
                    responsibility_summary=f"({fld.scope}: {fld.data_type}) {fld.description}",
                    schema_key=f"modules[{mod.entity_id}].types[{tc.entity_id}].fields[{fld.name}]",
                )
            for m in tc.methods:
                node_map[m.entity_id] = MindmapNodeMeta(
                    entity_id=m.entity_id,
                    parent_entity_id=tc.entity_id,
                    node_kind="function",
                    label=m.name,
                    language=m.language,
                    file_relpath=mod.file_path,
                    responsibility_summary=(
                        f"{m.signature}\n{m.responsibility}\n"
                        f"In: {', '.join(m.inputs_contract)} | Out: {', '.join(m.outputs_contract)}"
                    ),
                    downstream_entity_ids=list(m.calls),
                    schema_key=f"modules[{mod.entity_id}].types[{tc.entity_id}].methods[{m.entity_id}]",
                )
                for lv in m.local_variables:
                    lv_id = f"{m.entity_id}::local::{lv.name}"
                    node_map[lv_id] = MindmapNodeMeta(
                        entity_id=lv_id,
                        parent_entity_id=m.entity_id,
                        node_kind="local_variable",
                        label=lv.name,
                        language=m.language,
                        file_relpath=mod.file_path,
                        responsibility_summary=f"({lv.data_type}) {lv.description}",
                        schema_key=f"modules[{mod.entity_id}].types[{tc.entity_id}].methods[{m.entity_id}].local_variables[{lv.name}]",
                    )
        for fn in mod.functions:
            node_map[fn.entity_id] = MindmapNodeMeta(
                entity_id=fn.entity_id,
                parent_entity_id=mod.entity_id,
                node_kind="function",
                label=fn.name,
                language=fn.language,
                file_relpath=mod.file_path,
                responsibility_summary=(
                    f"{fn.signature}\n{fn.responsibility}\n"
                    f"In: {', '.join(fn.inputs_contract)} | Out: {', '.join(fn.outputs_contract)}"
                ),
                downstream_entity_ids=list(fn.calls),
                schema_key=f"modules[{mod.entity_id}].functions[{fn.entity_id}]",
            )
            for lv in fn.local_variables:
                lv_id = f"{fn.entity_id}::local::{lv.name}"
                node_map[lv_id] = MindmapNodeMeta(
                    entity_id=lv_id,
                    parent_entity_id=fn.entity_id,
                    node_kind="local_variable",
                    label=lv.name,
                    language=fn.language,
                    file_relpath=mod.file_path,
                    responsibility_summary=f"({lv.data_type}) {lv.description}",
                    schema_key=f"modules[{mod.entity_id}].functions[{fn.entity_id}].local_variables[{lv.name}]",
                )

    kind_order = {
        "project": 0,
        "submodule": 1,
        "module": 2,
        "type_container": 3,
        "function": 4,
        "variable": 5,
        "local_variable": 6,
    }
    ordered = sorted(node_map.values(), key=lambda n: (kind_order.get(n.node_kind, 9), n.entity_id))

    payload: dict[str, Any] = {
        "project_name": project_name,
        "version_label": version_label,
        "source_degraded": False,
        "total_source_bytes": 0,
        "nodes": [n.model_dump(mode="json") for n in ordered],
        "source_files": {},
        "entity_source_windows": {},
        "audit_summary": {
            "version_tag": v0_prd.version_tag,
            "source_mode": v0_prd.source_mode,
            "modules_count": len(v0_prd.modules),
            "target_languages": list(v0_prd.target_languages),
        },
        "audit_links": audit_links or {},
    }
    state = (
        _load_existing_workbench_state(output_path)
        if preserve_existing
        else {"project_name": "", "v0_blueprint": None, "rounds": [], "final_mindmap": None}
    )
    rounds = list(state["rounds"])
    return _render_workbench_html(
        output_path,
        project_name=project_name,
        active_view="v0_blueprint",
        v0_blueprint=payload,
        rounds=rounds,
        active_round_index=max(0, len(rounds) - 1),
        final_mindmap=state["final_mindmap"],
        repo_root=repo_root,
    )


def render_interactive_mindmap_html(
    project_name: str,
    v0_prd: PRDSpec,
    nodes: Sequence[MindmapNodeMeta],
    ast_index: ASTIndex,
    workspace_root: Path,
    output_path: Path,
    *,
    repo_root: Path | None = None,
    audit_summary: dict[str, Any] | None = None,
    audit_links: dict[str, Any] | None = None,
    version_label: str = "Final vn Architecture",
    max_total_source_bytes: int = _DEFAULT_MAX_SOURCE_BYTES,
    preserve_existing: bool = True,
    extra_diff_reports: Sequence[DualDiffReport] | None = None,
    active_view: str = "final_mindmap",
) -> Path:
    """Render/update single-HTML workbench with full SVG traceability mindmap and AST overwrite."""
    resolved_ws = Path(workspace_root).resolve(strict=False)

    # Pre-read source files from ASTIndex + caller nodes so global variables also get exact line numbers
    candidate_relpaths = sorted(
        {fp.file_path for fp in ast_index.entities.values() if fp.file_path}
        | {n.file_relpath for n in nodes if n.file_relpath}
    )
    file_texts: dict[str, str] = {}
    total_source_bytes = 0
    for rel in candidate_relpaths:
        fp = (resolved_ws / rel).resolve(strict=False)
        if not fp.is_relative_to(resolved_ws) or not fp.is_file() or fp.is_symlink():
            continue
        raw = fp.read_bytes()
        total_source_bytes += len(raw)
        file_texts[rel] = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")

    root_extra = ""
    if audit_summary:
        conv_tag = audit_summary.get("converged_version_tag")
        score = audit_summary.get("alignment_score")
        if conv_tag:
            score_part = f" | Alignment: {score:.2f}%" if isinstance(score, (int, float)) else ""
            root_extra = f"Aligned Delivery: PRD {v0_prd.version_tag} <-> PRD {conv_tag}{score_part}"

    normalized_nodes = _normalize_and_overwrite_nodes(
        project_name,
        v0_prd,
        nodes,
        ast_index,
        file_texts=file_texts,
        root_extra_summary=root_extra,
    )

    source_degraded = total_source_bytes > max_total_source_bytes
    embedded_sources: dict[str, str] = {}
    entity_windows: dict[str, dict[str, Any]] = {}

    if not source_degraded:
        embedded_sources = file_texts
    else:
        for node in normalized_nodes:
            if not node.file_relpath or node.file_relpath not in file_texts:
                continue
            w_start, w_content = _extract_120_line_window(
                file_texts[node.file_relpath],
                node.start_line,
                node.end_line,
            )
            entity_windows[node.entity_id] = {
                "window_start_line": w_start,
                "content": w_content,
            }

    payload: dict[str, Any] = {
        "project_name": project_name,
        "version_label": version_label,
        "source_degraded": source_degraded,
        "total_source_bytes": total_source_bytes,
        "nodes": [n.model_dump(mode="json") for n in normalized_nodes],
        "source_files": embedded_sources,
        "entity_source_windows": entity_windows,
        "audit_summary": audit_summary or {},
        "audit_links": audit_links or {},
    }

    state = (
        _load_existing_workbench_state(output_path)
        if preserve_existing
        else {"project_name": "", "v0_blueprint": None, "rounds": [], "final_mindmap": None}
    )
    rounds: list[dict[str, Any]] = list(state["rounds"])
    active_idx = max(0, len(rounds) - 1)
    for dr in extra_diff_reports or ():
        rounds, active_idx = _upsert_round(rounds, dr)

    return _render_workbench_html(
        output_path,
        project_name=project_name,
        active_view=active_view,
        v0_blueprint=state["v0_blueprint"],
        rounds=rounds,
        active_round_index=active_idx,
        final_mindmap=payload,
        repo_root=repo_root,
    )
