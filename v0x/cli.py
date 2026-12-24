"""Skill-First deterministic atomic CLI toolkit (7 top-level commands)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import tempfile
from typing import Any, Literal, Optional

from pydantic import ValidationError
import typer

from v0x import __version__
from v0x.core.schemas import (
    DEFAULT_ALIGNMENT_THRESHOLD,
    DEFAULT_FREEZE_CONSECUTIVE_ROUNDS,
    DualDiffReport,
    FreezeLockRecord,
    MindmapNodeMeta,
    ModuleFreezeRecord,
    PRDSpec,
    get_canonical_prd_json_schema,
)
from v0x.engines.diff_engine import (
    compute_alignment_score,
    compute_prd_to_prd_diffs,
    compute_schema_field_diffs,
    compute_structural_diffs,
)
from v0x.engines.test_runner import SandboxError, run_sandbox_command
from v0x.engines.visualizer import (
    VisualizerError,
    render_dual_diff_html,
    render_interactive_mindmap_html,
    render_prd_v0_mindmap_html,
)
from v0x.infra.ast_indexer import (
    build_module_slice_bundle,
    compute_changed_modules_since,
    index_repository_ast,
)
from v0x.infra.code_stripper import StripError, strip_workspace_to_pure
from v0x.infra.hooks import post_strip_syntax_hook
from v0x.infra.privacy_scanner import scan_paths, scan_repository_privacy, scan_staged_index
from v0x.infra.worktree_manager import (
    WorktreeError,
    create_worktree,
    ensure_v0x_info_exclude,
    head_sha,
    sync_pure_dir_to_worktree,
)
from v0x.integrations.skill_installer import (
    SkillInstallError,
    install_skill,
    setup_global,
    teardown_global,
    uninstall_skill,
)

app = typer.Typer(
    name="v0x",
    help="V0x v0.2.0 — Skill-First deterministic atomic toolkit (strip, slice, sandbox, prd, freeze, privacy, setup).",
    no_args_is_help=True,
)
prd_app = typer.Typer(
    name="prd",
    help="Unified PRD Schema export, validation, key-level dual diff, and read-only HTML mindmap rendering.",
    no_args_is_help=True,
)
freeze_app = typer.Typer(
    name="freeze",
    help="Per-module stability freeze tracking and Stage-3 Hook 4 canonical AST zero-drift verification.",
    no_args_is_help=True,
)
app.add_typer(prd_app, name="prd")
app.add_typer(freeze_app, name="freeze")


def load_json_option(raw: str) -> str:
    """Resolve structured JSON option from inline string, `@<file>`, or `-` (stdin)."""
    if raw == "-":
        return sys.stdin.read()
    if raw.startswith("@"):
        file_path = Path(raw[1:])
        if not file_path.is_file():
            raise typer.BadParameter(f"JSON payload file not found: {file_path}")
        return file_path.read_text(encoding="utf-8")
    return raw


def _emit(payload: Any, *, json_output: bool) -> None:
    if hasattr(payload, "model_dump"):
        data = payload.model_dump(mode="json")
    elif isinstance(payload, list) and all(hasattr(x, "model_dump") for x in payload):
        data = [x.model_dump(mode="json") for x in payload]
    else:
        data = payload
    if json_output:
        typer.echo(json.dumps(data, ensure_ascii=False))
    else:
        typer.echo(json.dumps(data, indent=2, ensure_ascii=False))


def _emit_error(
    code: str,
    message: str,
    *,
    json_output: bool,
    extra: dict[str, Any] | None = None,
    exit_code: int = 1,
) -> None:
    if json_output:
        body: dict[str, Any] = {"ok": False, "code": code, "message": message}
        if extra:
            body.update(extra)
        typer.echo(json.dumps(body, ensure_ascii=False))
    else:
        typer.echo(f"Error [{code}]: {message}", err=True)
    raise typer.Exit(code=exit_code)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"v0x {__version__}")
        raise typer.Exit()


@app.callback()
def _root_callback(
    version: bool = typer.Option(
        False,
        "--version",
        callback=_version_callback,
        is_eager=True,
        help="Show V0x version and exit.",
    ),
) -> None:
    """V0x CLI root callback."""


def _display_path(target: Path, base: Path) -> str:
    resolved_t = target.resolve(strict=False)
    resolved_b = base.resolve(strict=False)
    if resolved_t.is_relative_to(resolved_b):
        rel = resolved_t.relative_to(resolved_b).as_posix()
        return rel or "."
    return resolved_t.name or "dir"


# ==========================================
# 1. v0x strip
# ==========================================


@app.command("strip")
def strip_cmd(
    project_root: Path = typer.Option(Path("."), "--project-root", help="Source project root directory."),
    output_dir: Optional[Path] = typer.Option(
        None, "--output-dir", help="Destination pure-code directory (defaults to <project-root>/.v0x/pure)."
    ),
    archive_tests_dir: Optional[Path] = typer.Option(
        None,
        "--archive-tests-dir",
        help="Optional directory to preserve original bundled tests (e.g., .v0x/tests-sandbox/legacy).",
    ),
    worktree: bool = typer.Option(
        False, "--worktree", help="Also create/update an isolated `pure-baseline` Git worktree."
    ),
    worktree_branch: str = typer.Option(
        "v0x/pure-baseline", "--worktree-branch", help="Branch name for --worktree mode."
    ),
    prune_dead: bool = typer.Option(
        False, "--prune-dead/--no-prune-dead", help="Prune unreachable private dead functions."
    ),
    detect_stubs: bool = typer.Option(
        True, "--detect-stubs/--no-detect-stubs", help="Detect unimplemented stub/placeholder functions."
    ),
    extra_asset: Optional[list[str]] = typer.Option(
        None, "--extra-asset", help="Additional runtime static asset relative path (repeatable)."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Strip comments, docs, and bundled tests into a pure-code directory and run Hook 1 syntax gate."""
    resolved_root = project_root.resolve(strict=False)
    if not resolved_root.is_dir():
        _emit_error("PROJECT_ROOT_MISSING", f"Project root does not exist: {resolved_root}", json_output=json_output)
        return

    dest_pure = (output_dir or (resolved_root / ".v0x" / "pure")).resolve(strict=False)
    try:
        res = strip_workspace_to_pure(
            resolved_root,
            dest_pure,
            extra_static_assets=tuple(extra_asset or ()),
            prune_dead_private=prune_dead,
            detect_stubs=detect_stubs,
            archive_tests_dir=archive_tests_dir,
        )
    except StripError as exc:
        _emit_error(exc.code, exc.message, json_output=json_output)
        return

    hook1 = post_strip_syntax_hook(res.pure_dir, res.source_files)
    if (resolved_root / ".git").exists():
        v0x_dir = (resolved_root / ".v0x").resolve(strict=False)
        if dest_pure.is_relative_to(v0x_dir) or (
            archive_tests_dir is not None and archive_tests_dir.resolve(strict=False).is_relative_to(v0x_dir)
        ):
            try:
                ensure_v0x_info_exclude(resolved_root)
            except WorktreeError:
                pass

    wt_relpath: str | None = None
    if worktree and hook1.passed:
        try:
            ensure_v0x_info_exclude(resolved_root)
            wt_dir = resolved_root / ".v0x" / "worktrees" / "cli" / "pure-baseline"
            if not wt_dir.is_dir():
                base_sha = head_sha(resolved_root)
                if not base_sha:
                    _emit_error(
                        "NO_COMMITS_IN_REPO",
                        "Cannot create --worktree in a repository with no commits.",
                        json_output=json_output,
                    )
                    return
                handle = create_worktree(
                    resolved_root,
                    "cli",
                    "pure-baseline",
                    base_sha,
                    branch_name=worktree_branch,
                )
                wt_dir = handle.path
            sync_pure_dir_to_worktree(res.pure_dir, wt_dir)
            wt_relpath = _display_path(wt_dir, resolved_root)
        except WorktreeError as exc:
            _emit_error(exc.code, exc.message, json_output=json_output)
            return

    payload: dict[str, Any] = {
        "ok": hook1.passed,
        "pure_dir": _display_path(res.pure_dir, resolved_root),
        "pure_dir_abs": str(res.pure_dir),
        "worktree_relpath": wt_relpath,
        "archived_tests_dir": _display_path(archive_tests_dir, resolved_root) if archive_tests_dir else None,
        "source_files_count": len(res.source_files),
        "source_files": res.source_files,
        "infra_manifest_files": res.infra_manifest_files,
        "static_asset_files": res.static_asset_files,
        "dropped_files": res.dropped_files,
        "archived_test_files": res.archived_test_files,
        "detected_stubs": res.detected_stubs,
        "removed_dead_code": res.removed_dead_code,
        "functional_assets_hash": res.functional_assets_hash,
        "pure_tree_hash": res.pure_tree_hash,
        "hook1": hook1.model_dump(mode="json"),
    }
    _emit(payload, json_output=json_output)
    if not hook1.passed:
        raise typer.Exit(code=1)


# ==========================================
# 2. v0x slice
# ==========================================


@app.command("slice")
def slice_cmd(
    pure_dir: Path = typer.Option(..., "--pure-dir", help="Stripped pure-code directory."),
    project_root: Optional[Path] = typer.Option(
        None, "--project-root", help="Source Git repository root (required for --since)."
    ),
    modules: Optional[str] = typer.Option(
        None, "--modules", help="Comma-separated POSIX relative module paths to slice."
    ),
    since: Optional[str] = typer.Option(
        None, "--since", help="Git ref to compute changed modules since (e.g., HEAD~1 or main)."
    ),
    all_modules: bool = typer.Option(False, "--all", help="Slice all non-empty modules."),
    with_1hop: bool = typer.Option(
        True, "--with-1hop/--no-1hop", help="Include compact 1-hop upstream/downstream interface contracts."
    ),
    output_file: Optional[Path] = typer.Option(
        None, "--output-file", help="Write slice JSON bundle to file instead of printing full source to stdout."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Extract compact module-level pure-code slices with 1-hop neighbor interface contracts."""
    resolved_pure = pure_dir.resolve(strict=False)
    if not resolved_pure.is_dir():
        _emit_error("PURE_DIR_MISSING", f"Pure directory does not exist: {resolved_pure}", json_output=json_output)
        return

    ast_idx = index_repository_ast(resolved_pure)
    changed_info: dict[str, Any] | None = None
    target_mods: list[str] | None = None

    if modules:
        target_mods = [m.strip() for m in modules.split(",") if m.strip()]
    elif since:
        repo_root = (project_root or resolved_pure).resolve(strict=False)
        try:
            changed_info = compute_changed_modules_since(repo_root, since, ast_idx)
        except RuntimeError as exc:
            _emit_error("GIT_DIFF_FAILED", str(exc), json_output=json_output)
            return
        target_mods = changed_info["changed_modules"]
    elif all_modules:
        target_mods = None
    else:
        # Summary mode: list modules and dependency edges cleanly without dumping full source
        summary_mods = [
            {
                "file_path": mid,
                "language": ast_idx.entities[mid].language if mid in ast_idx.entities else "unknown",
                "module_ast_hash": ast_idx.module_ast_hashes[mid],
                "direct_downstream": sorted(ast_idx.module_dependencies.get(mid, set())),
                "entity_count": sum(
                    1
                    for e in ast_idx.entities.values()
                    if e.file_path == mid and e.entity_type in ("function", "type_container")
                ),
            }
            for mid in sorted(ast_idx.module_ast_hashes.keys())
            if mid not in ast_idx.empty_package_markers
        ]
        _emit(
            {
                "ok": True,
                "mode": "index_summary",
                "modules_count": len(summary_mods),
                "total_entities": len(ast_idx.entities),
                "modules": summary_mods,
            },
            json_output=json_output,
        )
        return

    bundle = build_module_slice_bundle(resolved_pure, ast_idx, target_modules=target_mods, with_1hop=with_1hop)
    payload: dict[str, Any] = {"ok": True, **bundle}
    if changed_info is not None:
        payload["git_diff_summary"] = changed_info

    if output_file is not None:
        out_p = output_file.resolve(strict=False)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        _emit(
            {
                "ok": True,
                "output_file": str(out_p),
                "target_modules_count": len(bundle["target_modules"]),
                "missing_modules": bundle["missing_modules"],
                "upstream_modules": bundle["upstream_modules"],
                "downstream_modules": bundle["downstream_modules"],
                "total_chars": bundle["total_chars"],
            },
            json_output=json_output,
        )
        return

    _emit(payload, json_output=json_output)


# ==========================================
# 3. v0x sandbox
# ==========================================


@app.command("sandbox")
def sandbox_cmd(
    command: str = typer.Option(..., "--command", help="Verification command (shell=False)."),
    project_root: Path = typer.Option(Path("."), "--project-root", help="Target project root directory."),
    pure_dir: str = typer.Option(".v0x/pure", "--pure-dir", help="Pure-code directory (relative to project-root or absolute)."),
    profile: str = typer.Option(
        "isolated",
        "--profile",
        help="Execution profile: isolated (offline anti-fabrication) | live-e2e (fresh venv + host proxy/CLI).",
    ),
    overlay_dir: Optional[Path] = typer.Option(
        None, "--overlay-dir", help="Optional extra test overlay directory (e.g., .v0x/tests-sandbox/legacy)."
    ),
    ephemeral_files: Optional[str] = typer.Option(
        None, "--ephemeral-files", help="Optional JSON map, @<file>, or '-' stdin of ephemeral test files."
    ),
    build_command: Optional[str] = typer.Option(None, "--build-command", help="Optional build command (shell=False)."),
    timeout_sec: int = typer.Option(120, "--timeout-sec", help="Timeout in seconds."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Execute a verification command in an external OS-temp sandbox (isolated or live-e2e profile)."""
    if profile not in ("isolated", "live-e2e"):
        _emit_error("INVALID_PROFILE", f"Unsupported profile: {profile!r} (expected isolated|live-e2e)", json_output=json_output)
        return

    eph_dict: dict[str, str] | None = None
    if ephemeral_files is not None:
        raw_eph = load_json_option(ephemeral_files)
        try:
            loaded = json.loads(raw_eph)
            if not isinstance(loaded, dict):
                raise ValueError("ephemeral-files JSON must be an object mapping relpath -> content")
            eph_dict = {str(k): str(v) for k, v in loaded.items()}
        except Exception as exc:
            _emit_error("INVALID_EPHEMERAL_FILES_JSON", str(exc), json_output=json_output)
            return

    resolved_overlay: Path | None = None
    if overlay_dir is not None:
        resolved_overlay = (
            overlay_dir.resolve(strict=False)
            if overlay_dir.is_absolute()
            else (project_root.resolve(strict=False) / overlay_dir).resolve(strict=False)
        )
        if not resolved_overlay.is_dir():
            _emit_error(
                "OVERLAY_DIR_MISSING",
                f"Overlay directory does not exist: {resolved_overlay}",
                json_output=json_output,
            )
            return

    prof_lit: Literal["isolated", "live-e2e"] = "live-e2e" if profile == "live-e2e" else "isolated"
    try:
        rcpt = run_sandbox_command(
            project_root,
            pure_dir,
            command=command,
            ephemeral_test_files=eph_dict,
            build_command=build_command,
            timeout_sec=timeout_sec,
            profile=prof_lit,
            extra_overlay_dir=resolved_overlay,
        )
    except SandboxError as exc:
        _emit_error(exc.code, exc.message, json_output=json_output)
        return

    _emit(rcpt, json_output=json_output)
    if rcpt.exit_code != 0 or rcpt.timed_out:
        raise typer.Exit(code=1)


# ==========================================
# 4. v0x prd (schema | validate | diff | mindmap)
# ==========================================


@prd_app.command("schema")
def prd_schema_cmd(
    output: Optional[Path] = typer.Option(None, "--output", help="Optional output file path."),
    json_output: bool = typer.Option(False, "--json", help="Emit compact JSON to stdout."),
) -> None:
    """Export the unified canonical PRD JSON Schema (v1.0)."""
    schema = get_canonical_prd_json_schema()
    if output is not None:
        out_p = output.resolve(strict=False)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(schema, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        _emit({"ok": True, "output": str(out_p)}, json_output=json_output)
        return
    _emit(schema, json_output=json_output)


@prd_app.command("validate")
def prd_validate_cmd(
    prd_file: Path = typer.Argument(..., help="Path to PRD JSON file."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Validate a PRD JSON file against the unified PRDSpec schema."""
    if not prd_file.is_file():
        _emit_error("PRD_FILE_MISSING", f"PRD file not found: {prd_file}", json_output=json_output)
        return
    try:
        prd = PRDSpec.model_validate_json(prd_file.read_text(encoding="utf-8"))
    except ValidationError as exc:
        errs = [f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in exc.errors()]
        _emit_error(
            "SCHEMA_VALIDATION_ERROR",
            f"PRD validation failed with {len(errs)} error(s).",
            json_output=json_output,
            extra={"errors": errs},
        )
        return
    except Exception as exc:
        _emit_error("INVALID_JSON", str(exc), json_output=json_output)
        return

    _emit(
        {
            "ok": True,
            "version_tag": prd.version_tag,
            "source_mode": prd.source_mode,
            "project_name": prd.project_name,
            "modules_count": len(prd.modules),
            "target_languages": prd.target_languages,
        },
        json_output=json_output,
    )


@prd_app.command("diff")
def prd_diff_cmd(
    v0_file: Path = typer.Option(..., "--v0", help="Locked baseline PRD v0 JSON file."),
    curr_file: Path = typer.Option(..., "--curr", help="Current reverse-engineered PRD vn JSON file."),
    prev_file: Optional[Path] = typer.Option(None, "--prev", help="Previous round PRD v(n-1) JSON file."),
    pure_dir: Optional[Path] = typer.Option(None, "--pure-dir", help="Optional pure-code dir for structural AST diff."),
    freeze_state: Optional[Path] = typer.Option(
        None,
        "--freeze-state",
        help="Optional freeze_state.json from `v0x freeze check-modules` to populate frozen_module_ids in report & HTML.",
    ),
    round_num: int = typer.Option(1, "--round", help="Iteration round number."),
    theta: float = typer.Option(DEFAULT_ALIGNMENT_THRESHOLD, "--theta", help="Alignment threshold percent (0-100)."),
    html_out: Optional[Path] = typer.Option(None, "--html-out", help="Optional path to render read-only Dual-Diff HTML."),
    repo_root: Optional[Path] = typer.Option(None, "--repo-root", help="Optional repo root for privacy-verified HTML write."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Compute deterministic key-level Dual-Diff (curr vs v0, curr vs prev) and alignment score."""
    try:
        v0_prd = PRDSpec.model_validate_json(v0_file.read_text(encoding="utf-8"))
        curr_prd = PRDSpec.model_validate_json(curr_file.read_text(encoding="utf-8"))
        prev_prd = PRDSpec.model_validate_json(prev_file.read_text(encoding="utf-8")) if prev_file else v0_prd
    except Exception as exc:
        _emit_error("PRD_LOAD_FAILED", str(exc), json_output=json_output)
        return

    vert_field_diffs, v_stats = compute_schema_field_diffs(
        v0_prd, curr_prd, comparison_kind="vertical_vs_anchor"
    )
    horiz_field_diffs, _h_stats = compute_schema_field_diffs(
        prev_prd, curr_prd, comparison_kind="horizontal_vs_prev"
    )
    vertical_diffs = compute_prd_to_prd_diffs(v0_prd, curr_prd)
    horizontal_diffs = compute_prd_to_prd_diffs(prev_prd, curr_prd)

    if pure_dir is not None:
        resolved_pure = pure_dir.resolve(strict=False)
        if not resolved_pure.is_dir():
            _emit_error(
                "PURE_DIR_MISSING",
                f"Pure directory does not exist: {resolved_pure}",
                json_output=json_output,
            )
            return
        ast_idx = index_repository_ast(resolved_pure)
        struct_diffs = compute_structural_diffs(v0_prd, ast_idx)
        existing_keys = {(d.entity_id, d.aspect, d.verdict) for d in vertical_diffs}
        for sd in struct_diffs:
            if (sd.entity_id, sd.aspect, sd.verdict) not in existing_keys:
                vertical_diffs.append(sd)

    alignment_score = compute_alignment_score(v0_prd, vertical_diffs, field_stats=v_stats)
    adjacent_steady = (len(horiz_field_diffs) == 0) and (len(horizontal_diffs) == 0)
    is_converged = (
        (alignment_score >= theta)
        and (alignment_score == 100.0 or theta < 100.0)
        and (len(vertical_diffs) == 0 if theta >= 100.0 else True)
        and adjacent_steady
    )
    fp_raw = json.dumps(
        sorted(f"{d.entity_id}:{d.aspect}:{d.verdict.value}" for d in vertical_diffs),
        separators=(",", ":"),
    )
    progress_fp = hashlib.sha256(fp_raw.encode("utf-8")).hexdigest()[:16]

    frozen_module_ids: list[str] = []
    if freeze_state is not None:
        resolved_fs = freeze_state.resolve(strict=False)
        if not resolved_fs.is_file():
            _emit_error(
                "FREEZE_STATE_MISSING",
                f"Freeze state file not found: {resolved_fs}",
                json_output=json_output,
            )
            return
        try:
            raw_fs = json.loads(resolved_fs.read_text(encoding="utf-8"))
            if not isinstance(raw_fs, dict):
                raise ValueError("freeze state JSON must be an object mapping module_id -> ModuleFreezeRecord")
            frozen_module_ids = sorted(
                mid
                for mid, rdata in raw_fs.items()
                if ModuleFreezeRecord.model_validate(rdata).is_frozen
            )
        except Exception as exc:
            _emit_error("INVALID_FREEZE_STATE", str(exc), json_output=json_output)
            return

    report = DualDiffReport(
        phase="post_v0_convergence",
        round_num=max(1, round_num),
        anchor_version_tag=v0_prd.version_tag,
        prev_version_tag=prev_prd.version_tag,
        current_version_tag=curr_prd.version_tag,
        stage_rank=7 if is_converged else 5,
        vertical_diff_vs_anchor=vertical_diffs,
        horizontal_diff_vs_prev=horizontal_diffs,
        progress_fingerprint=progress_fp,
        is_converged=is_converged,
        alignment_score=alignment_score,
        alignment_threshold=theta,
        adjacent_steady_state=adjacent_steady,
        frozen_module_ids=frozen_module_ids,
        vertical_field_diffs=vert_field_diffs,
        horizontal_field_diffs=horiz_field_diffs,
        field_alignment_stats=v_stats,
    )

    html_path: str | None = None
    if html_out is not None:
        try:
            rendered = render_dual_diff_html(report, html_out, repo_root=repo_root)
            html_path = str(rendered)
        except VisualizerError as exc:
            _emit_error(exc.code, exc.message, json_output=json_output)
            return

    out: dict[str, Any] = report.model_dump(mode="json")
    if html_path is not None:
        out["html_report_path"] = html_path
    _emit(out, json_output=json_output)


@prd_app.command("mindmap")
def prd_mindmap_cmd(
    v0_file: Path = typer.Option(..., "--v0", help="Locked baseline PRD v0 JSON file."),
    html_out: Path = typer.Option(..., "--html-out", help="Output HTML file path."),
    source_dir: Optional[Path] = typer.Option(
        None, "--source-dir", help="Optional source directory for full code-level traceability mindmap."
    ),
    repo_root: Optional[Path] = typer.Option(None, "--repo-root", help="Optional repo root for privacy check."),
    label: Optional[str] = typer.Option(None, "--label", help="Optional header label."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Render read-only HTML PRD Blueprint (v0-only) or full traceability mindmap (with --source-dir)."""
    try:
        v0_prd = PRDSpec.model_validate_json(v0_file.read_text(encoding="utf-8"))
    except Exception as exc:
        _emit_error("PRD_LOAD_FAILED", str(exc), json_output=json_output)
        return

    try:
        if source_dir is None:
            rendered = render_prd_v0_mindmap_html(
                v0_prd.project_name,
                v0_prd,
                html_out,
                repo_root=repo_root,
                version_label=label or f"PRD {v0_prd.version_tag} Blueprint",
            )
        else:
            resolved_src = source_dir.resolve(strict=False)
            if not resolved_src.is_dir():
                _emit_error("SOURCE_DIR_MISSING", f"Source dir not found: {resolved_src}", json_output=json_output)
                return
            ast_idx = index_repository_ast(resolved_src)
            nodes: list[MindmapNodeMeta] = []
            for mod in v0_prd.modules:
                nodes.append(
                    MindmapNodeMeta(
                        entity_id=mod.entity_id,
                        parent_entity_id=f"project::{v0_prd.project_name}",
                        node_kind="module",
                        label=mod.file_path,
                        language=mod.language,
                        file_relpath=mod.file_path,
                        responsibility_summary=mod.responsibility,
                        downstream_entity_ids=mod.dependencies,
                    )
                )
                for fn in mod.functions:
                    nodes.append(
                        MindmapNodeMeta(
                            entity_id=fn.entity_id,
                            parent_entity_id=mod.entity_id,
                            node_kind="function",
                            label=fn.name,
                            language=fn.language,
                            file_relpath=mod.file_path,
                            responsibility_summary=fn.responsibility,
                            downstream_entity_ids=fn.calls,
                        )
                    )
                for tc in mod.types:
                    nodes.append(
                        MindmapNodeMeta(
                            entity_id=tc.entity_id,
                            parent_entity_id=mod.entity_id,
                            node_kind="type_container",
                            label=tc.name,
                            language=tc.language,
                            file_relpath=mod.file_path,
                            responsibility_summary=tc.responsibility,
                        )
                    )
                    for m in tc.methods:
                        nodes.append(
                            MindmapNodeMeta(
                                entity_id=m.entity_id,
                                parent_entity_id=tc.entity_id,
                                node_kind="function",
                                label=m.name,
                                language=m.language,
                                file_relpath=mod.file_path,
                                responsibility_summary=m.responsibility,
                                downstream_entity_ids=m.calls,
                            )
                        )
            rendered = render_interactive_mindmap_html(
                v0_prd.project_name,
                v0_prd,
                nodes,
                ast_idx,
                resolved_src,
                html_out,
                repo_root=repo_root,
                version_label=label or "Final vn Traceability Map",
            )
    except VisualizerError as exc:
        _emit_error(exc.code, exc.message, json_output=json_output)
        return

    _emit({"ok": True, "html_out": str(rendered)}, json_output=json_output)


# ==========================================
# 5. v0x freeze (check-modules | lock | verify)
# ==========================================


@freeze_app.command("check-modules")
def freeze_check_modules_cmd(
    pure_dir: Path = typer.Option(..., "--pure-dir", help="Current stripped pure-code directory."),
    state_file: Path = typer.Option(..., "--state-file", help="JSON file storing per-module stability history."),
    passed_modules: Optional[str] = typer.Option(
        None, "--passed-modules", help="Optional comma-separated list of modules that passed tests this round (defaults to all)."
    ),
    round_num: int = typer.Option(1, "--round", help="Current round number."),
    freeze_rounds: int = typer.Option(
        DEFAULT_FREEZE_CONSECUTIVE_ROUNDS, "--freeze-rounds", help="Consecutive unchanged passing rounds required to freeze."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Update module AST stability counters and report frozen modules."""
    resolved_pure = pure_dir.resolve(strict=False)
    if not resolved_pure.is_dir():
        _emit_error("PURE_DIR_MISSING", f"Pure directory not found: {resolved_pure}", json_output=json_output)
        return

    ast_idx = index_repository_ast(resolved_pure)
    all_mods = sorted(m for m in ast_idx.module_ast_hashes if m not in ast_idx.empty_package_markers)
    passed_set = (
        {m.strip() for m in passed_modules.split(",") if m.strip()}
        if passed_modules is not None
        else set(all_mods)
    )

    prev_records: dict[str, ModuleFreezeRecord] = {}
    if state_file.is_file():
        try:
            raw_state = json.loads(state_file.read_text(encoding="utf-8"))
            if isinstance(raw_state, dict):
                for mid, rdata in raw_state.items():
                    prev_records[mid] = ModuleFreezeRecord.model_validate(rdata)
        except Exception as exc:
            _emit_error("INVALID_STATE_FILE", str(exc), json_output=json_output)
            return

    new_records: dict[str, ModuleFreezeRecord] = {}
    frozen_ids: list[str] = []
    for mid in all_mods:
        cur_hash = ast_idx.module_ast_hashes.get(mid, "")
        rec = prev_records.get(mid, ModuleFreezeRecord(module_id=mid))
        if mid not in passed_set:
            rec = ModuleFreezeRecord(
                module_id=mid,
                is_frozen=False,
                consecutive_unchanged_passed_rounds=0,
                frozen_at_round=None,
                last_ast_hash=cur_hash,
            )
        elif cur_hash and cur_hash == rec.last_ast_hash:
            streak = rec.consecutive_unchanged_passed_rounds + 1
            now_frozen = streak >= freeze_rounds
            rec = ModuleFreezeRecord(
                module_id=mid,
                is_frozen=now_frozen,
                consecutive_unchanged_passed_rounds=streak,
                frozen_at_round=rec.frozen_at_round if rec.frozen_at_round is not None else (round_num if now_frozen else None),
                last_ast_hash=cur_hash,
            )
        else:
            now_frozen = freeze_rounds <= 1
            rec = ModuleFreezeRecord(
                module_id=mid,
                is_frozen=now_frozen,
                consecutive_unchanged_passed_rounds=1,
                frozen_at_round=round_num if now_frozen else None,
                last_ast_hash=cur_hash,
            )
        if rec.is_frozen:
            frozen_ids.append(mid)
        new_records[mid] = rec

    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        json.dumps({k: v.model_dump(mode="json") for k, v in sorted(new_records.items())}, indent=2, ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )
    _emit(
        {
            "ok": True,
            "round_num": round_num,
            "freeze_rounds": freeze_rounds,
            "frozen_module_ids": sorted(frozen_ids),
            "total_modules": len(all_mods),
            "modules": {k: v.model_dump(mode="json") for k, v in sorted(new_records.items())},
        },
        json_output=json_output,
    )


@freeze_app.command("lock")
def freeze_lock_cmd(
    pure_dir: Path = typer.Option(..., "--pure-dir", help="Final pure-code directory to lock."),
    lock_file: Path = typer.Option(..., "--lock-file", help="Output path for FreezeLockRecord JSON."),
    extra_asset: Optional[list[str]] = typer.Option(
        None, "--extra-asset", help="Additional runtime static asset relative path (repeatable)."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Snapshot canonical AST and static-asset hashes for Stage-3 zero-drift verification."""
    resolved_pure = pure_dir.resolve(strict=False)
    if not resolved_pure.is_dir():
        _emit_error("PURE_DIR_MISSING", f"Pure directory not found: {resolved_pure}", json_output=json_output)
        return

    with tempfile.TemporaryDirectory(prefix="v0x-freeze-lock-") as tmp_str:
        clean_dir = Path(tmp_str) / "pure"
        strip_res = strip_workspace_to_pure(
            resolved_pure,
            clean_dir,
            extra_static_assets=tuple(extra_asset or ()),
        )
        ast_idx = index_repository_ast(clean_dir, explicit_files=strip_res.source_files)
        lock = FreezeLockRecord(
            pure_tree_hash=strip_res.pure_tree_hash,
            functional_assets_hash=strip_res.functional_assets_hash,
            source_files=strip_res.source_files,
            required_static_assets=list(extra_asset or ()),
            module_ast_hashes=dict(sorted(ast_idx.module_ast_hashes.items())),
            entity_self_hashes={
                eid: ent.self_hash for eid, ent in sorted(ast_idx.entities.items())
            },
        )

    lock_file.parent.mkdir(parents=True, exist_ok=True)
    lock_file.write_text(lock.model_dump_json(indent=2) + "\n", encoding="utf-8")
    _emit(
        {
            "ok": True,
            "lock_file": str(lock_file.resolve(strict=False)),
            "pure_tree_hash": lock.pure_tree_hash,
            "functional_assets_hash": lock.functional_assets_hash,
            "source_files_count": len(lock.source_files),
            "entities_count": len(lock.entity_self_hashes),
        },
        json_output=json_output,
    )


@freeze_app.command("verify")
def freeze_verify_cmd(
    target_dir: Path = typer.Option(..., "--target-dir", help="Documented/hydrated directory to verify against lock."),
    lock_file: Path = typer.Option(..., "--lock-file", help="FreezeLockRecord JSON created by `v0x freeze lock`."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Hook 4: re-strip target_dir and verify zero executable AST or static-asset drift vs lock."""
    resolved_target = target_dir.resolve(strict=False)
    if not resolved_target.is_dir():
        _emit_error("TARGET_DIR_MISSING", f"Target directory not found: {resolved_target}", json_output=json_output)
        return
    if not lock_file.is_file():
        _emit_error("LOCK_FILE_MISSING", f"Lock file not found: {lock_file}", json_output=json_output)
        return

    try:
        lock = FreezeLockRecord.model_validate_json(lock_file.read_text(encoding="utf-8"))
    except Exception as exc:
        _emit_error("INVALID_LOCK_FILE", str(exc), json_output=json_output)
        return

    drift_items: list[str] = []
    with tempfile.TemporaryDirectory(prefix="v0x-freeze-verify-") as tmp_str:
        restrip_dir = Path(tmp_str) / "pure"
        re_strip = strip_workspace_to_pure(
            resolved_target,
            restrip_dir,
            extra_static_assets=tuple(lock.required_static_assets),
        )
        if re_strip.functional_assets_hash != lock.functional_assets_hash:
            drift_items.append(
                f"FUNCTIONAL_ASSETS_HASH_DRIFTED: expected {lock.functional_assets_hash}, got {re_strip.functional_assets_hash}"
            )
        if set(re_strip.source_files) != set(lock.source_files):
            added = sorted(set(re_strip.source_files) - set(lock.source_files))
            removed = sorted(set(lock.source_files) - set(re_strip.source_files))
            drift_items.append(f"SOURCE_SET_DRIFTED: added={added}, removed={removed}")
        else:
            re_ast = index_repository_ast(restrip_dir, explicit_files=re_strip.source_files)
            for mod, expected_hash in sorted(lock.module_ast_hashes.items()):
                actual_hash = re_ast.module_ast_hashes.get(mod)
                if actual_hash != expected_hash:
                    drift_items.append(f"MODULE_AST_DRIFTED: {mod}")
            cur_entities = {eid: ent.self_hash for eid, ent in re_ast.entities.items()}
            for eid in sorted(set(lock.entity_self_hashes) - set(cur_entities)):
                drift_items.append(f"ENTITY_REMOVED: {eid}")
            for eid in sorted(set(cur_entities) - set(lock.entity_self_hashes)):
                drift_items.append(f"ENTITY_ADDED: {eid}")
            for eid, expected_sh in sorted(lock.entity_self_hashes.items()):
                if eid in cur_entities and cur_entities[eid] != expected_sh:
                    drift_items.append(f"ENTITY_LOGIC_DRIFTED: {eid}")

    passed = len(drift_items) == 0
    _emit(
        {
            "ok": passed,
            "hook": "Hook4:freeze_verify",
            "drift_count": len(drift_items),
            "drift_items": drift_items,
        },
        json_output=json_output,
    )
    if not passed:
        raise typer.Exit(code=1)


# ==========================================
# 6. v0x privacy
# ==========================================


@app.command("privacy")
def privacy_cmd(
    project_root: Path = typer.Option(Path("."), "--project-root", help="Target repository root directory."),
    paths: Optional[str] = typer.Option(None, "--paths", help="Optional comma-separated relative paths to scan."),
    staged: bool = typer.Option(False, "--staged", help="Scan Git staged index only."),
    strict_all: bool = typer.Option(
        False, "--strict-all", help="Treat synthetic test fixture warnings as blocking errors."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Hook 3/5 privacy, credential, and absolute-path scanner (exits 1 on any error)."""
    resolved_root = project_root.resolve(strict=False)
    if not resolved_root.is_dir():
        _emit_error("PROJECT_ROOT_MISSING", f"Project root not found: {resolved_root}", json_output=json_output)
        return

    if staged:
        report = scan_staged_index(resolved_root, strict_all=strict_all)
    elif paths:
        rel_list = [p.strip() for p in paths.split(",") if p.strip()]
        report = scan_paths(resolved_root, rel_list, strict_all=strict_all)
    else:
        report = scan_repository_privacy(resolved_root, strict_all=strict_all)

    _emit(report, json_output=json_output)
    if not report.passed:
        raise typer.Exit(code=1)


# ==========================================
# 7. v0x setup
# ==========================================


@app.command("setup")
def setup_cmd(
    global_install: bool = typer.Option(
        True, "--global/--project", help="Install globally in user AI IDE configs or into current project."
    ),
    target: str = typer.Option("all", "--target", help="Target host: antigravity|claude|cursor|codex|all."),
    uninstall: bool = typer.Option(False, "--uninstall", help="Remove V0x skill/rule registration cleanly."),
    project_root: Path = typer.Option(Path("."), "--project-root", help="Project root (used with --project)."),
    home_dir: Optional[Path] = typer.Option(None, "--home-dir", hidden=True, help="Override home directory."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Install or uninstall the V0x Skill pack for Antigravity, Claude Code, Cursor, and Codex."""
    try:
        if global_install:
            if uninstall:
                items = teardown_global(target=target, home_dir=home_dir)  # type: ignore[arg-type]
                _emit({"ok": True, "scope": "global", "action": "uninstall", "removed": items}, json_output=json_output)
            else:
                items = setup_global(target=target, home_dir=home_dir)  # type: ignore[arg-type]
                _emit({"ok": True, "scope": "global", "action": "install", "installed": items}, json_output=json_output)
        else:
            if uninstall:
                items = uninstall_skill(project_root, target=target)  # type: ignore[arg-type]
                _emit({"ok": True, "scope": "project", "action": "uninstall", "removed": items}, json_output=json_output)
            else:
                items = install_skill(project_root, target=target)  # type: ignore[arg-type]
                _emit({"ok": True, "scope": "project", "action": "install", "installed": items}, json_output=json_output)
    except SkillInstallError as exc:
        _emit_error(exc.code, exc.message, json_output=json_output)


def main() -> None:
    """Console entry point for `v0x` and `python -m v0x`."""
    app()


if __name__ == "__main__":
    main()
