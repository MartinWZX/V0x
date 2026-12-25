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
    DiffItem,
    DualDiffReport,
    FreezeLockRecord,
    MindmapNodeMeta,
    ModuleFreezeRecord,
    PRDSpec,
    SemanticJudgmentBatch,
    SemanticVerdict,
    get_canonical_prd_json_schema,
)
from v0x.engines.diff_engine import (
    apply_semantic_judgments,
    build_key_level_diff_slice_for_judge,
    compute_alignment_score,
    compute_prd_to_prd_diffs,
    compute_schema_field_diffs,
    compute_structural_diffs,
    merge_prd_specs,
)
from v0x.engines.test_runner import (
    SandboxError,
    cleanup_session_sandbox,
    evaluate_receipt_anti_fabrication,
    run_sandbox_command,
)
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
from v0x.infra.code_stripper import (
    StripError,
    detect_stub_entities,
    detect_workspace_entry_state,
    strip_workspace_to_pure,
)
from v0x.infra.hooks import (
    post_strip_syntax_hook,
    verify_freeze_lock_hook,
    verify_frozen_modules_hook,
)
from v0x.infra.privacy_scanner import scan_paths, scan_repository_privacy, scan_staged_index
from v0x.infra.worktree_manager import (
    WorktreeError,
    commit_worktree_changes,
    create_worktree,
    ensure_git_repo_with_head,
    ensure_v0x_info_exclude,
    resolve_main_repo_root,
    sync_pure_baseline_to_target,
    sync_pure_dir_to_worktree,
)
from v0x.integrations.skill_installer import (
    DEFAULT_CLI_SOURCE,
    SkillInstallError,
    install_cli_binary,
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
    help="Unified PRD Schema export, validation, merge, key-level dual diff, and read-only HTML mindmap rendering.",
    no_args_is_help=True,
)
freeze_app = typer.Typer(
    name="freeze",
    help="Per-module stability freeze tracking, Stage-3 sync/lock, and Hook 4 canonical AST zero-drift verification.",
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
    project_root: Path = typer.Option(Path("."), "--project-root", help="Source project root or pure-baseline worktree."),
    output_dir: Optional[Path] = typer.Option(
        None, "--output-dir", help="Destination pure-code directory (defaults to <main-repo>/.v0x/pure)."
    ),
    archive_tests_dir: Optional[Path] = typer.Option(
        None,
        "--archive-tests-dir",
        help="Optional directory to preserve original bundled tests (e.g., .v0x/tests-sandbox/legacy).",
    ),
    detect_only: bool = typer.Option(
        False, "--detect-only", help="Read-only probe to auto-detect Entry A (greenfield) vs Entry B (brownfield)."
    ),
    allow_empty: bool = typer.Option(
        False, "--allow-empty", help="Allow empty source set (used to initialize Entry A greenfield pure-baseline worktree)."
    ),
    worktree: bool = typer.Option(
        False, "--worktree", help="Create/update isolated `pure-baseline` Git worktree (auto-bootstraps Git if needed)."
    ),
    sync_worktree: bool = typer.Option(
        False, "--sync-worktree", help="Sync purified code back into the active pure-baseline worktree (in-place purification)."
    ),
    worktree_branch: str = typer.Option(
        "v0x/pure-baseline", "--worktree-branch", help="Branch name for --worktree mode."
    ),
    commit_message: Optional[str] = typer.Option(
        None, "--commit-message", help="Commit purified snapshot inside pure-baseline worktree after sync."
    ),
    prune_dead: bool = typer.Option(
        False, "--prune-dead/--no-prune-dead", help="Prune unreachable private dead functions."
    ),
    detect_stubs: bool = typer.Option(
        True, "--detect-stubs/--no-detect-stubs", help="Detect unimplemented stub/placeholder functions."
    ),
    fail_on_stubs: bool = typer.Option(
        False, "--fail-on-stubs", help="Exit 1 if any stub/placeholder implementations are detected."
    ),
    extra_asset: Optional[list[str]] = typer.Option(
        None, "--extra-asset", help="Additional runtime static asset relative path (repeatable)."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Strip comments, docs, and bundled tests into pure code, manage pure-baseline worktree, and run Hook 1."""
    resolved_root = project_root.resolve(strict=False)
    if not resolved_root.is_dir():
        _emit_error("PROJECT_ROOT_MISSING", f"Project root does not exist: {resolved_root}", json_output=json_output)
        return

    if detect_only:
        probe = detect_workspace_entry_state(resolved_root)
        _emit(probe, json_output=json_output)
        return

    main_repo_root = resolve_main_repo_root(resolved_root)
    dest_pure = (output_dir or (main_repo_root / ".v0x" / "pure")).resolve(strict=False)
    resolved_archive = (
        archive_tests_dir.resolve(strict=False)
        if archive_tests_dir is not None and archive_tests_dir.is_absolute()
        else ((main_repo_root / archive_tests_dir).resolve(strict=False) if archive_tests_dir is not None else None)
    )

    try:
        res = strip_workspace_to_pure(
            resolved_root,
            dest_pure,
            extra_static_assets=tuple(extra_asset or ()),
            prune_dead_private=prune_dead,
            detect_stubs=detect_stubs,
            archive_tests_dir=resolved_archive,
        )
    except StripError as exc:
        _emit_error(exc.code, exc.message, json_output=json_output)
        return

    hook1 = post_strip_syntax_hook(res.pure_dir, res.source_files, allow_empty=allow_empty)

    if (main_repo_root / ".git").exists():
        v0x_dir = (main_repo_root / ".v0x").resolve(strict=False)
        if dest_pure.is_relative_to(v0x_dir) or (
            resolved_archive is not None and resolved_archive.is_relative_to(v0x_dir)
        ):
            try:
                ensure_v0x_info_exclude(main_repo_root)
            except WorktreeError:
                pass

    # Persist initial pure file set P_initial when first stripping from the main repository root
    if hook1.passed and resolved_root == main_repo_root:
        init_manifest = main_repo_root / ".v0x" / "initial_pure_files.json"
        if not init_manifest.is_file():
            init_manifest.parent.mkdir(parents=True, exist_ok=True)
            initial_files = sorted(
                set(res.source_files) | set(res.infra_manifest_files) | set(res.static_asset_files)
            )
            init_manifest.write_text(
                json.dumps({"initial_pure_files": initial_files}, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

    wt_relpath: str | None = None
    wt_head_sha: str | None = None
    if (worktree or sync_worktree) and hook1.passed:
        try:
            is_linked_worktree = (resolved_root / ".git").is_file()
            if sync_worktree and is_linked_worktree:
                wt_dir = resolved_root
            else:
                base_sha = ensure_git_repo_with_head(
                    main_repo_root,
                    has_existing_sources=bool(res.source_files),
                )
                wt_dir = main_repo_root / ".v0x" / "worktrees" / "cli" / "pure-baseline"
                if not wt_dir.is_dir():
                    handle = create_worktree(
                        main_repo_root,
                        "cli",
                        "pure-baseline",
                        base_sha,
                        branch_name=worktree_branch,
                    )
                    wt_dir = handle.path
            sync_pure_dir_to_worktree(res.pure_dir, wt_dir)
            wt_relpath = _display_path(wt_dir, main_repo_root)
            if commit_message:
                wt_head_sha = commit_worktree_changes(wt_dir, commit_message)
        except WorktreeError as exc:
            _emit_error(exc.code, exc.message, json_output=json_output)
            return

    stub_gate_failed = bool(fail_on_stubs and res.detected_stubs)
    overall_ok = hook1.passed and not stub_gate_failed

    payload: dict[str, Any] = {
        "ok": overall_ok,
        "pure_dir": _display_path(res.pure_dir, main_repo_root),
        "pure_dir_abs": str(res.pure_dir),
        "worktree_relpath": wt_relpath,
        "worktree_head_sha": wt_head_sha,
        "archived_tests_dir": _display_path(resolved_archive, main_repo_root) if resolved_archive else None,
        "source_files_count": len(res.source_files),
        "source_files": res.source_files,
        "infra_manifest_files": res.infra_manifest_files,
        "static_asset_files": res.static_asset_files,
        "dropped_files": res.dropped_files,
        "archived_test_files": res.archived_test_files,
        "detected_stubs": res.detected_stubs,
        "stub_gate_failed": stub_gate_failed,
        "removed_dead_code": res.removed_dead_code,
        "functional_assets_hash": res.functional_assets_hash,
        "pure_tree_hash": res.pure_tree_hash,
        "hook1": hook1.model_dump(mode="json"),
    }
    _emit(payload, json_output=json_output)
    if not overall_ok:
        raise typer.Exit(code=1)


# ==========================================
# 2. v0x slice
# ==========================================


@app.command("slice")
def slice_cmd(
    pure_dir: Path = typer.Option(..., "--pure-dir", help="Stripped pure-code directory."),
    project_root: Optional[Path] = typer.Option(
        None, "--project-root", help="Source Git repository or pure-baseline worktree (required for --since)."
    ),
    modules: Optional[str] = typer.Option(
        None, "--modules", help="Comma-separated POSIX relative module paths to slice."
    ),
    since: Optional[str] = typer.Option(
        None, "--since", help="Git ref to compute added/modified/deleted modules since (e.g., HEAD~1)."
    ),
    changed_only: bool = typer.Option(
        False, "--changed-only", help="With --since, always force incremental diff slicing even on small repos."
    ),
    full_threshold_modules: int = typer.Option(
        12, "--full-threshold-modules", help="Max modules for automatic small-repo full analysis under --since."
    ),
    full_threshold_chars: int = typer.Option(
        48000, "--full-threshold-chars", help="Max pure chars for automatic small-repo full analysis under --since."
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
    analysis_strategy = "explicit_modules"

    if modules:
        target_mods = [m.strip() for m in modules.split(",") if m.strip()]
    elif since:
        repo_root = (project_root or resolved_pure).resolve(strict=False)
        try:
            changed_info = compute_changed_modules_since(repo_root, since, ast_idx)
        except RuntimeError as exc:
            _emit_error("GIT_DIFF_FAILED", str(exc), json_output=json_output)
            return
        non_empty_mods = [m for m in ast_idx.source_files if m not in ast_idx.empty_package_markers]
        repo_total_chars = sum(
            (resolved_pure / m).stat().st_size for m in non_empty_mods if (resolved_pure / m).is_file()
        )
        if (
            not changed_only
            and len(non_empty_mods) <= full_threshold_modules
            and repo_total_chars <= full_threshold_chars
        ):
            analysis_strategy = "full_small_repo"
            target_mods = None
        else:
            analysis_strategy = "incremental_diff_1hop"
            target_mods = changed_info["changed_modules"]
    elif all_modules:
        analysis_strategy = "full_all"
        target_mods = None
    else:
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
    payload: dict[str, Any] = {"ok": True, "analysis_strategy": analysis_strategy, **bundle}
    if changed_info is not None:
        payload["git_diff_summary"] = changed_info

    if output_file is not None:
        out_p = output_file.resolve(strict=False)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        summary_out: dict[str, Any] = {
            "ok": True,
            "analysis_strategy": analysis_strategy,
            "output_file": str(out_p),
            "target_modules_count": len(bundle["target_modules"]),
            "missing_modules": bundle["missing_modules"],
            "upstream_modules": bundle["upstream_modules"],
            "downstream_modules": bundle["downstream_modules"],
            "total_chars": bundle["total_chars"],
        }
        if changed_info is not None:
            summary_out["deleted_modules"] = changed_info["deleted_modules"]
            summary_out["changed_modules"] = changed_info["changed_modules"]
        _emit(summary_out, json_output=json_output)
        return

    _emit(payload, json_output=json_output)


# ==========================================
# 3. v0x sandbox
# ==========================================


@app.command("sandbox")
def sandbox_cmd(
    command: Optional[str] = typer.Option(None, "--command", help="Verification command (shell=False)."),
    project_root: Path = typer.Option(Path("."), "--project-root", help="Target project root directory."),
    pure_dir: str = typer.Option(
        ".v0x/pure", "--pure-dir", help="Pure-code directory (relative to project-root or absolute)."
    ),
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
    strict_tests: bool = typer.Option(
        False,
        "--strict-tests",
        help="Enforce strict anti-fabrication gate (fail on skip/xfail markers, empty output, or no import/call).",
    ),
    allow_empty_tests: bool = typer.Option(
        False, "--allow-empty-tests", help="Bypass zero-tests-executed anti-fabrication failure."
    ),
    target_symbol: Optional[list[str]] = typer.Option(
        None, "--target-symbol", help="Require at least one expected symbol token to be referenced (repeatable)."
    ),
    session_id: str = typer.Option("adhoc", "--session-id", help="Sandbox session identifier."),
    cleanup: bool = typer.Option(False, "--cleanup", help="Remove external OS-temp sandbox directory for --session-id."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Execute a verification command in an external OS-temp sandbox with anti-fabrication guards."""
    if cleanup:
        cleanup_session_sandbox(project_root, session_id)
        _emit({"ok": True, "action": "cleanup", "session_id": session_id}, json_output=json_output)
        return

    if not command:
        _emit_error("MISSING_COMMAND", "--command is required unless --cleanup is set.", json_output=json_output)
        return

    if profile not in ("isolated", "live-e2e"):
        _emit_error(
            "INVALID_PROFILE",
            f"Unsupported profile: {profile!r} (expected isolated|live-e2e)",
            json_output=json_output,
        )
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
            session_id=session_id,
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

    anti_fab_errors = (
        []
        if allow_empty_tests and not strict_tests and not target_symbol
        else evaluate_receipt_anti_fabrication(
            rcpt,
            strict_tests=strict_tests,
            target_symbols=tuple(target_symbol or ()),
        )
    )
    if allow_empty_tests:
        anti_fab_errors = [e for e in anti_fab_errors if e != "ZERO_TESTS_EXECUTED_NOT_ALLOWED"]

    out = rcpt.model_dump(mode="json")
    out["anti_fabrication_passed"] = len(anti_fab_errors) == 0
    out["anti_fabrication_errors"] = anti_fab_errors
    _emit(out, json_output=json_output)
    if rcpt.exit_code != 0 or rcpt.timed_out or anti_fab_errors:
        raise typer.Exit(code=1)


# ==========================================
# 4. v0x prd (schema | validate | merge | diff | mindmap)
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


@prd_app.command("merge")
def prd_merge_cmd(
    base_file: Path = typer.Option(..., "--base", help="Base PRDSpec JSON (e.g., prd_vPrev.json or batch 1)."),
    patch_files: Optional[list[Path]] = typer.Option(
        None, "--patch", help="Patch PRDSpec JSON file(s) containing updated/added modules (repeatable)."
    ),
    slice_file: Optional[Path] = typer.Option(
        None, "--slice-file", help="Optional `v0x slice --since` JSON bundle to auto-read deleted_modules."
    ),
    deleted_modules: Optional[str] = typer.Option(
        None, "--deleted-modules", help="Optional comma-separated deleted module paths to prune."
    ),
    version_tag: str = typer.Option(..., "--version-tag", help="Output PRD version_tag (e.g., v2 or baseline)."),
    source_mode: Optional[str] = typer.Option(None, "--source-mode", help="Optional override for source_mode."),
    output: Path = typer.Option(..., "--output", help="Destination merged PRD JSON path."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Deterministically splice incremental module PRD patches and prune deleted modules."""
    try:
        base_prd = PRDSpec.model_validate_json(base_file.read_text(encoding="utf-8"))
        patches = [PRDSpec.model_validate_json(p.read_text(encoding="utf-8")) for p in (patch_files or ())]
    except Exception as exc:
        _emit_error("PRD_LOAD_FAILED", str(exc), json_output=json_output)
        return

    del_set: set[str] = set()
    if deleted_modules:
        del_set.update(m.strip() for m in deleted_modules.split(",") if m.strip())
    if slice_file is not None:
        if not slice_file.is_file():
            _emit_error("SLICE_FILE_MISSING", f"Slice file not found: {slice_file}", json_output=json_output)
            return
        try:
            slice_data = json.loads(slice_file.read_text(encoding="utf-8"))
            gds = slice_data.get("git_diff_summary", {}) if isinstance(slice_data, dict) else {}
            if isinstance(gds, dict):
                for dm in gds.get("deleted_modules", []) or []:
                    if isinstance(dm, str) and dm.strip():
                        del_set.add(dm.strip())
        except Exception as exc:
            _emit_error("INVALID_SLICE_FILE", str(exc), json_output=json_output)
            return

    try:
        merged = merge_prd_specs(
            base_prd,
            patches,
            deleted_modules=sorted(del_set),
            version_tag=version_tag,
            source_mode=source_mode,
        )
    except Exception as exc:
        _emit_error("PRD_MERGE_FAILED", str(exc), json_output=json_output)
        return

    out_p = output.resolve(strict=False)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(merged.model_dump_json(indent=2) + "\n", encoding="utf-8")
    _emit(
        {
            "ok": True,
            "output": str(out_p),
            "version_tag": merged.version_tag,
            "modules_count": len(merged.modules),
            "deleted_modules": sorted(del_set),
            "target_languages": merged.target_languages,
        },
        json_output=json_output,
    )


@prd_app.command("diff")
def prd_diff_cmd(
    v0_file: Path = typer.Option(..., "--v0", help="Locked baseline PRD v0 / V0x JSON file."),
    curr_file: Path = typer.Option(..., "--curr", help="Current reverse-engineered PRD vn JSON file."),
    prev_file: Optional[Path] = typer.Option(None, "--prev", help="Previous round PRD v(n-1) JSON file."),
    pure_dir: Optional[Path] = typer.Option(
        None, "--pure-dir", help="Optional pure-code dir for structural AST diff and stub detection."
    ),
    freeze_state: Optional[Path] = typer.Option(
        None,
        "--freeze-state",
        help="Optional freeze_state.json from `v0x freeze check-modules` to populate frozen_module_ids in report & HTML.",
    ),
    judgments: Optional[Path] = typer.Option(
        None,
        "--judgments",
        help="Optional Agent 4 SemanticJudgmentBatch JSON to reconcile semantically EQUIVALENT free-text fields.",
    ),
    judge_slice_out: Optional[Path] = typer.Option(
        None,
        "--judge-slice-out",
        help="Optional path to write compact semantic key-level diff slice for isolated Agent 4 review.",
    ),
    round_num: int = typer.Option(1, "--round", help="Iteration round number."),
    theta: float = typer.Option(DEFAULT_ALIGNMENT_THRESHOLD, "--theta", help="Alignment threshold percent (0-100)."),
    history_reports: Optional[list[Path]] = typer.Option(
        None,
        "--history-report",
        help="Optional previous DualDiffReport JSON file(s) to merge into the single HTML report.",
    ),
    html_out: Optional[Path] = typer.Option(None, "--html-out", help="Optional path to render/update unified single-HTML report."),
    repo_root: Optional[Path] = typer.Option(None, "--repo-root", help="Optional repo root for privacy-verified HTML write."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Compute deterministic key-level Dual-Diff (curr vs v0, curr vs prev), stub gate, and alignment score."""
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
        detected_stubs = detect_stub_entities(resolved_pure, ast_idx)
        for idx_s, stub_eid in enumerate(detected_stubs, start=1):
            vertical_diffs.append(
                DiffItem(
                    diff_id=f"stub-{idx_s}",
                    entity_id=stub_eid,
                    aspect="semantics",
                    verdict=SemanticVerdict.CONFLICT,
                    expected_spec="Concrete functional implementation",
                    actual_spec="STUB_OR_UNIMPLEMENTED_BODY",
                    rationale=f"Entity {stub_eid} contains an unimplemented stub/placeholder body.",
                )
            )

    if judgments is not None:
        if not judgments.is_file():
            _emit_error("JUDGMENTS_FILE_MISSING", f"Judgments file not found: {judgments}", json_output=json_output)
            return
        try:
            batch = SemanticJudgmentBatch.model_validate_json(judgments.read_text(encoding="utf-8"))
        except Exception as exc:
            _emit_error("INVALID_JUDGMENTS_FILE", str(exc), json_output=json_output)
            return
        vert_field_diffs, v_stats, vertical_diffs, horiz_field_diffs, horizontal_diffs = apply_semantic_judgments(
            batch,
            vertical_field_diffs=vert_field_diffs,
            vertical_stats=v_stats,
            vertical_diffs=vertical_diffs,
            horizontal_field_diffs=horiz_field_diffs,
            horizontal_diffs=horizontal_diffs,
        )

    judge_slice = build_key_level_diff_slice_for_judge(vert_field_diffs, horiz_field_diffs, v_stats)
    judge_slice_path: str | None = None
    if judge_slice_out is not None:
        js_p = judge_slice_out.resolve(strict=False)
        js_p.parent.mkdir(parents=True, exist_ok=True)
        js_p.write_text(json.dumps(judge_slice, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        judge_slice_path = str(js_p)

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

    loaded_history: list[DualDiffReport] = []
    for hp in history_reports or ():
        resolved_hp = hp.resolve(strict=False)
        if not resolved_hp.is_file():
            _emit_error(
                "HISTORY_REPORT_MISSING",
                f"History report not found: {resolved_hp}",
                json_output=json_output,
            )
            return
        try:
            loaded_history.append(DualDiffReport.model_validate_json(resolved_hp.read_text(encoding="utf-8")))
        except Exception as exc:
            _emit_error("INVALID_HISTORY_REPORT", str(exc), json_output=json_output)
            return

    html_path: str | None = None
    if html_out is not None:
        try:
            rendered = render_dual_diff_html(
                report,
                html_out,
                repo_root=repo_root,
                history_reports=loaded_history or None,
                project_name=v0_prd.project_name,
            )
            html_path = str(rendered)
        except VisualizerError as exc:
            _emit_error(exc.code, exc.message, json_output=json_output)
            return

    out: dict[str, Any] = report.model_dump(mode="json")
    out["needs_semantic_judge"] = judge_slice["needs_semantic_judge"]
    if judge_slice_path is not None:
        out["judge_slice_path"] = judge_slice_path
    if html_path is not None:
        out["html_report_path"] = html_path
    _emit(out, json_output=json_output)


@prd_app.command("mindmap")
def prd_mindmap_cmd(
    v0_file: Path = typer.Option(..., "--v0", help="Locked baseline PRD v0 / V0x JSON file."),
    html_out: Path = typer.Option(..., "--html-out", help="Output HTML file path."),
    vn_file: Optional[Path] = typer.Option(
        None, "--vn", help="Optional converged PRD vN JSON to display root alignment metadata."
    ),
    diff_report: Optional[Path] = typer.Option(
        None, "--diff-report", help="Optional final DualDiffReport JSON to embed alignment score metadata."
    ),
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
        vn_prd = PRDSpec.model_validate_json(vn_file.read_text(encoding="utf-8")) if vn_file else None
    except Exception as exc:
        _emit_error("PRD_LOAD_FAILED", str(exc), json_output=json_output)
        return

    audit_summary: dict[str, Any] = {
        "anchor_version_tag": v0_prd.version_tag,
        "modules_count": len(v0_prd.modules),
    }
    if vn_prd is not None:
        audit_summary["converged_version_tag"] = vn_prd.version_tag
    extra_diff_reports: list[DualDiffReport] = []
    if diff_report is not None:
        if not diff_report.is_file():
            _emit_error("DIFF_REPORT_MISSING", f"Diff report not found: {diff_report}", json_output=json_output)
            return
        try:
            dr = DualDiffReport.model_validate_json(diff_report.read_text(encoding="utf-8"))
            extra_diff_reports.append(dr)
            audit_summary["alignment_score"] = dr.alignment_score
            audit_summary["is_converged"] = dr.is_converged
            audit_summary["round_num"] = dr.round_num
            audit_summary.setdefault("converged_version_tag", dr.current_version_tag)
        except Exception as exc:
            _emit_error("INVALID_DIFF_REPORT", str(exc), json_output=json_output)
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
            default_lbl = (
                f"PRD {v0_prd.version_tag} <-> {audit_summary['converged_version_tag']} Traceability Map"
                if "converged_version_tag" in audit_summary
                else "Final vn Traceability Map"
            )
            rendered = render_interactive_mindmap_html(
                v0_prd.project_name,
                v0_prd,
                nodes,
                ast_idx,
                resolved_src,
                html_out,
                repo_root=repo_root,
                audit_summary=audit_summary,
                version_label=label or default_lbl,
                extra_diff_reports=extra_diff_reports or None,
            )
    except VisualizerError as exc:
        _emit_error(exc.code, exc.message, json_output=json_output)
        return

    _emit({"ok": True, "html_out": str(rendered), "audit_summary": audit_summary}, json_output=json_output)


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
    failed_modules: Optional[str] = typer.Option(
        None, "--failed-modules", help="Optional comma-separated list of modules that failed tests this round."
    ),
    force_unfreeze: Optional[str] = typer.Option(
        None, "--force-unfreeze", help="Explicitly allow modifying/unfreezing specific previously frozen module(s)."
    ),
    verify_only: bool = typer.Option(
        False, "--verify-only", help="Hook 3 pre-test guard: verify frozen modules unchanged without advancing round streaks."
    ),
    round_num: int = typer.Option(1, "--round", help="Current round number."),
    freeze_rounds: int = typer.Option(
        DEFAULT_FREEZE_CONSECUTIVE_ROUNDS, "--freeze-rounds", help="Consecutive unchanged passing rounds required to freeze."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Enforce Hook 3 frozen-module immutability and update module AST stability counters."""
    resolved_pure = pure_dir.resolve(strict=False)
    if not resolved_pure.is_dir():
        _emit_error("PURE_DIR_MISSING", f"Pure directory not found: {resolved_pure}", json_output=json_output)
        return

    ast_idx = index_repository_ast(resolved_pure)
    all_mods = sorted(m for m in ast_idx.module_ast_hashes if m not in ast_idx.empty_package_markers)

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

    unfreeze_list = [m.strip() for m in (force_unfreeze or "").split(",") if m.strip()]
    hook3 = verify_frozen_modules_hook(ast_idx, prev_records, force_unfreeze=unfreeze_list)
    if not hook3.passed:
        _emit(
            {
                "ok": False,
                "hook": hook3.hook_name,
                "message": hook3.message,
                "violations": hook3.blocked_items,
                "frozen_module_ids": sorted(k for k, v in prev_records.items() if v.is_frozen),
            },
            json_output=json_output,
        )
        raise typer.Exit(code=1)

    if verify_only:
        verified_frozen = sorted(k for k, v in prev_records.items() if v.is_frozen and k not in set(unfreeze_list))
        _emit(
            {
                "ok": True,
                "hook": hook3.hook_name,
                "verified_frozen_modules": verified_frozen,
            },
            json_output=json_output,
        )
        return

    passed_set = (
        {m.strip() for m in passed_modules.split(",") if m.strip()}
        if passed_modules is not None
        else set(all_mods)
    )
    if failed_modules:
        passed_set -= {m.strip() for m in failed_modules.split(",") if m.strip()}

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
    sync_to: Optional[Path] = typer.Option(
        None,
        "--sync-to",
        help="Optional target repo root to sync converged pure code (and delete obsolete pruned files) before doc hydration.",
    ),
    extra_asset: Optional[list[str]] = typer.Option(
        None, "--extra-asset", help="Additional runtime static asset relative path (repeatable)."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Snapshot canonical AST/static-asset hashes and optionally sync converged pure code to target workspace."""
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

    sync_info: dict[str, list[str]] | None = None
    if sync_to is not None:
        resolved_sync = sync_to.resolve(strict=False)
        initial_files: list[str] = []
        init_manifest = resolved_sync / ".v0x" / "initial_pure_files.json"
        if init_manifest.is_file():
            try:
                raw_init = json.loads(init_manifest.read_text(encoding="utf-8"))
                if isinstance(raw_init, dict) and isinstance(raw_init.get("initial_pure_files"), list):
                    initial_files = [str(p) for p in raw_init["initial_pure_files"]]
            except Exception:
                initial_files = []
        try:
            sync_info = sync_pure_baseline_to_target(
                resolved_pure,
                resolved_sync,
                initial_pure_files=initial_files,
            )
        except WorktreeError as exc:
            _emit_error(exc.code, exc.message, json_output=json_output)
            return

    lock_file.parent.mkdir(parents=True, exist_ok=True)
    lock_file.write_text(lock.model_dump_json(indent=2) + "\n", encoding="utf-8")
    payload: dict[str, Any] = {
        "ok": True,
        "lock_file": str(lock_file.resolve(strict=False)),
        "pure_tree_hash": lock.pure_tree_hash,
        "functional_assets_hash": lock.functional_assets_hash,
        "source_files_count": len(lock.source_files),
        "entities_count": len(lock.entity_self_hashes),
    }
    if sync_info is not None:
        payload["synced_files_count"] = len(sync_info["synced_files"])
        payload["deleted_obsolete_files"] = sync_info["deleted_obsolete_files"]
    _emit(payload, json_output=json_output)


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

    hook4 = verify_freeze_lock_hook(resolved_target, lock)
    _emit(
        {
            "ok": hook4.passed,
            "hook": hook4.hook_name,
            "drift_count": len(hook4.blocked_items),
            "drift_items": hook4.blocked_items,
        },
        json_output=json_output,
    )
    if not hook4.passed:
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
    """Hook 5 privacy, credential, and absolute-path scanner (exits 1 on any error)."""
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
    install_cli: bool = typer.Option(
        False,
        "--install-cli",
        help="Also install the persistent `v0x` CLI binary via `uv tool install` (or `pipx`), enabling 1-command `uvx` bootstrap.",
    ),
    cli_source: str = typer.Option(
        DEFAULT_CLI_SOURCE,
        "--cli-source",
        help="Package source passed to `uv tool install` / `pipx` when --install-cli is set.",
    ),
    project_root: Path = typer.Option(Path("."), "--project-root", help="Project root (used with --project)."),
    home_dir: Optional[Path] = typer.Option(None, "--home-dir", hidden=True, help="Override home directory."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Install or uninstall the V0x Skill pack (/v0x & $v0x) for Antigravity, Claude Code, Cursor, and Codex."""
    try:
        cli_info: dict[str, object] | None = None
        if install_cli and not uninstall:
            cli_info = install_cli_binary(source=cli_source)
        if global_install:
            if uninstall:
                items = teardown_global(target=target, home_dir=home_dir)  # type: ignore[arg-type]
                _emit({"ok": True, "scope": "global", "action": "uninstall", "removed": items}, json_output=json_output)
            else:
                items = setup_global(target=target, home_dir=home_dir)  # type: ignore[arg-type]
                payload: dict[str, object] = {"ok": True, "scope": "global", "action": "install", "installed": items}
                if cli_info is not None:
                    payload["cli_install"] = cli_info
                _emit(payload, json_output=json_output)
        else:
            if uninstall:
                items = uninstall_skill(project_root, target=target)  # type: ignore[arg-type]
                _emit({"ok": True, "scope": "project", "action": "uninstall", "removed": items}, json_output=json_output)
            else:
                items = install_skill(project_root, target=target)  # type: ignore[arg-type]
                payload = {"ok": True, "scope": "project", "action": "install", "installed": items}
                if cli_info is not None:
                    payload["cli_install"] = cli_info
                _emit(payload, json_output=json_output)
    except SkillInstallError as exc:
        _emit_error(exc.code, exc.message, json_output=json_output)


def main() -> None:
    """Console entry point for `v0x` and `python -m v0x`."""
    app()


if __name__ == "__main__":
    main()
