"""Minimalist 4-command user facade + 9 hidden protocol/ops commands (13 total)."""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any, Optional
import webbrowser

import typer

from v0x import __version__
from v0x.core.autopilot import run_autopilot
from v0x.core.protocol_broker import ProtocolBrokerError
from v0x.core.state_machine import StateMachineError, V0xStateMachine
from v0x.drivers.auto_driver import DriverError
from v0x.engines.test_runner import SandboxError
from v0x.engines.web_server import V0xDashboardServer
from v0x.infra.git_publisher import PublishError, publish_milestone
from v0x.infra.worktree_manager import WorktreeError
from v0x.integrations.mcp_server import run_mcp_stdio
from v0x.integrations.skill_installer import (
    SkillInstallError,
    install_skill,
    setup_global,
    teardown_global,
    uninstall_skill,
)

_KNOWN_COMMANDS: frozenset[str] = frozenset(
    {
        "run",
        "setup",
        "status",
        "ui",
        "init",
        "next",
        "submit",
        "sandbox",
        "decide",
        "publish",
        "install-skill",
        "uninstall-skill",
        "mcp-serve",
    }
)

app = typer.Typer(
    name="v0x",
    help='V0x — From rock-solid v0 to verified convergence. Mode 1 (0->1): `v0x "Your goal"` | Mode 2 (existing repo -> v0): `v0x run`',
    no_args_is_help=True,
)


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


def _emit_error(code: str, message: str, *, json_output: bool, extra: dict[str, Any] | None = None) -> None:
    if json_output:
        body: dict[str, Any] = {"ok": False, "code": code, "message": message}
        if extra:
            body.update(extra)
        typer.echo(json.dumps(body, ensure_ascii=False))
    else:
        typer.echo(f"Error [{code}]: {message}", err=True)
    raise typer.Exit(code=1)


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


# ==========================================
# 4 User-Facing Minimalist Commands
# ==========================================


@app.command("run")
def run_cmd(
    goal: Optional[str] = typer.Argument(
        None,
        help="Natural-language requirement (Mode 1: greenfield 0->1). Omit to run Mode 2 (brownfield reverse-engineer existing project to v0).",
    ),
    mode: str = typer.Option(
        "auto",
        "--mode",
        help="Execution mode: auto (prompt->greenfield, no prompt->brownfield)|greenfield|brownfield|self_bootstrap.",
    ),
    driver: str = typer.Option("auto", "--driver", help="Sub-agent driver: auto|http|claude-cli|codex-cli|mock."),
    auto: bool = typer.Option(
        False,
        "--auto/--interactive",
        help="Interactive 100% PRD v0 refinement prompts (default) vs hands-off mode (still requires 100% v0).",
    ),
    target_languages: Optional[str] = typer.Option(
        None, "--target-languages", help="Comma-separated canonical lowercase languages."
    ),
    alignment_threshold: Optional[float] = typer.Option(
        None,
        "--alignment-threshold",
        "--theta",
        help="Convergence alignment threshold theta (0-100%, recommended 95-98, or 100 for strict).",
    ),
    max_rounds: Optional[int] = typer.Option(
        None, "--max-rounds", help="Maximum iteration rounds before circuit breaker pause (default 6)."
    ),
    stagnation_limit: Optional[int] = typer.Option(
        None, "--stagnation-limit", help="Consecutive no-improvement rounds before pause (default 2)."
    ),
    freeze_rounds: Optional[int] = typer.Option(
        None, "--freeze-rounds", help="Consecutive unchanged passing rounds before freezing a module (default 2)."
    ),
    project_root: Path = typer.Option(Path("."), "--project-root", help="Target directory (auto-inits Git if needed)."),
    ui: bool = typer.Option(False, "--ui", help="Start built-in read-only live web monitor alongside run."),
    ui_port: int = typer.Option(8765, "--ui-port", help="Port for built-in live web monitor (used with --ui)."),
    lang: Optional[str] = typer.Option(None, "--lang", help="Optional initial UI language: en|zh (also switchable in Web UI)."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Run one-command end-to-end V0 -> V1 -> ... -> Vn autonomous convergence."""
    langs = [x.strip().lower() for x in target_languages.split(",") if x.strip()] if target_languages else None
    prompt_fn = (lambda msg: typer.prompt(msg)) if not auto else None
    ui_server: V0xDashboardServer | None = None
    if ui:
        norm_lang = lang.strip().lower() if lang else "en"
        if norm_lang not in ("en", "zh"):
            _emit_error("INVALID_UI_LANG", f"Unsupported UI language: {lang} (expected en or zh)", json_output=json_output)
            return
        ui_server = V0xDashboardServer(project_root, port=ui_port, default_lang=norm_lang)
        url = ui_server.start()
        display_url = f"{url}/?lang={norm_lang}" if lang else f"{url}/"
        typer.echo(f"V0x Live Monitor (read-only): {display_url}", err=True)
    try:
        summary = run_autopilot(
            project_root,
            goal,
            mode=mode,
            driver=driver,
            auto_approve=auto,
            interactive_prompt_fn=prompt_fn,
            target_languages=langs,
            alignment_threshold=alignment_threshold,
            max_rounds=max_rounds,
            stagnation_limit=stagnation_limit,
            freeze_consecutive_rounds=freeze_rounds,
            prompt_hyperparams=(
                not auto and alignment_threshold is None and max_rounds is None and stagnation_limit is None
            ),
            confirm_v0_html=(not auto),
        )
    except (StateMachineError, DriverError, WorktreeError, ProtocolBrokerError, SandboxError) as exc:
        _emit_error(exc.code, exc.message, json_output=json_output)
        return
    finally:
        if ui_server is not None:
            ui_server.stop()
    _emit(summary, json_output=json_output)


@app.command("setup")
def setup_cmd(
    global_install: bool = typer.Option(
        True, "--global/--project", help="Register globally in user AI IDE configs or into current project."
    ),
    target: str = typer.Option("all", "--target", help="Target client: claude|cursor|codex|all."),
    launcher: str = typer.Option("v0x", "--launcher", help="MCP launcher command: v0x|uv."),
    uninstall: bool = typer.Option(False, "--uninstall", help="Remove V0x registration cleanly."),
    project_root: Path = typer.Option(Path("."), "--project-root", help="Project root (used with --project)."),
    home_dir: Optional[Path] = typer.Option(None, "--home-dir", hidden=True, help="Override home directory."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """One-time non-destructive setup (or teardown) for Claude Code, Cursor, and Codex."""
    try:
        if global_install:
            if uninstall:
                items = teardown_global(target=target, home_dir=home_dir)  # type: ignore[arg-type]
                _emit({"ok": True, "scope": "global", "action": "uninstall", "removed": items}, json_output=json_output)
            else:
                items = setup_global(
                    target=target,  # type: ignore[arg-type]
                    launcher=launcher,  # type: ignore[arg-type]
                    home_dir=home_dir,
                )
                _emit({"ok": True, "scope": "global", "action": "install", "installed": items}, json_output=json_output)
        else:
            if uninstall:
                items = uninstall_skill(project_root, target=target)  # type: ignore[arg-type]
                _emit({"ok": True, "scope": "project", "action": "uninstall", "removed": items}, json_output=json_output)
            else:
                items = install_skill(
                    project_root,
                    target=target,  # type: ignore[arg-type]
                    launcher=launcher,  # type: ignore[arg-type]
                )
                _emit({"ok": True, "scope": "project", "action": "install", "installed": items}, json_output=json_output)
    except SkillInstallError as exc:
        _emit_error(exc.code, exc.message, json_output=json_output)


@app.command("status")
def status_cmd(
    session_id: Optional[str] = typer.Option(None, "--session-id", help="Session ID (defaults to latest)."),
    project_root: Path = typer.Option(Path("."), "--project-root", help="Target project root directory."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Show read-only status summary for the latest or specified V0x session."""
    try:
        sm = V0xStateMachine(project_root)
        res = sm.get_session_status(session_id=session_id)
    except StateMachineError as exc:
        _emit_error(exc.code, exc.message, json_output=json_output)
        return
    _emit(res, json_output=json_output)


@app.command("ui")
def ui_cmd(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host address (default loopback 127.0.0.1)."),
    port: int = typer.Option(8765, "--port", help="Bind port (use 0 for OS-assigned ephemeral port)."),
    lang: Optional[str] = typer.Option(None, "--lang", help="Optional initial UI language: en|zh (switchable anytime in Web UI)."),
    poll_interval: float = typer.Option(0.5, "--poll-interval", help="SSE ledger poll interval in seconds."),
    open_browser: bool = typer.Option(False, "--open/--no-open", help="Open dashboard URL in default browser."),
    project_root: Path = typer.Option(Path("."), "--project-root", help="Target project root directory."),
) -> None:
    """Launch built-in read-only live web monitor dashboard with EN/ZH UI toggle."""
    norm_lang = lang.strip().lower() if lang else "en"
    if norm_lang not in ("en", "zh"):
        _emit_error("INVALID_UI_LANG", f"Unsupported UI language: {lang} (expected en or zh)", json_output=False)
        return
    srv = V0xDashboardServer(
        project_root,
        host=host,
        port=port,
        poll_interval=poll_interval,
        default_lang=norm_lang,
    )
    url = srv.start()
    full_url = f"{url}/?lang={norm_lang}" if lang else f"{url}/"
    typer.echo(f"V0x Live Monitor (read-only) listening at {full_url}")
    if open_browser:
        webbrowser.open(full_url)
    try:
        while srv._thread is not None and srv._thread.is_alive():
            srv._thread.join(timeout=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        srv.stop()


# ==========================================
# 9 Hidden Low-Level Protocol & Ops Commands
# ==========================================


@app.command("init", hidden=True)
def init_cmd(
    goal: Optional[str] = typer.Option(
        None,
        "--goal",
        help="Natural-language prompt (Mode 1: greenfield if provided; Mode 2: brownfield reverse-engineer if omitted).",
    ),
    mode: str = typer.Option(
        "auto",
        "--mode",
        help="Session mode: auto (prompt->greenfield, no prompt->brownfield)|greenfield|brownfield|self_bootstrap.",
    ),
    target_languages: Optional[str] = typer.Option(
        None, "--target-languages", help="Comma-separated canonical lowercase languages."
    ),
    alignment_threshold: Optional[float] = typer.Option(
        None, "--alignment-threshold", "--theta", help="Alignment threshold theta (0-100%)."
    ),
    max_rounds: Optional[int] = typer.Option(None, "--max-rounds", help="Maximum iteration rounds."),
    stagnation_limit: Optional[int] = typer.Option(None, "--stagnation-limit", help="Stagnation circuit-breaker limit."),
    freeze_rounds: Optional[int] = typer.Option(None, "--freeze-rounds", help="Consecutive unchanged passing rounds to freeze."),
    project_root: Path = typer.Option(Path("."), "--project-root", help="Target Git repository root."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Initialize a new V0x protocol session inside an existing Git repository."""
    langs = [x.strip().lower() for x in target_languages.split(",") if x.strip()] if target_languages else None
    try:
        sm = V0xStateMachine(project_root)
        res = sm.init_session(
            mode=mode,
            raw_goal_or_change_request=goal,
            target_languages=langs,
            allow_auto_git_init=False,
            alignment_threshold=alignment_threshold,
            max_rounds=max_rounds,
            stagnation_limit=stagnation_limit,
            freeze_consecutive_rounds=freeze_rounds,
        )
    except (StateMachineError, WorktreeError) as exc:
        _emit_error(exc.code, exc.message, json_output=json_output)
        return
    _emit(res, json_output=json_output)


@app.command("next", hidden=True)
def next_cmd(
    session_id: str = typer.Option(..., "--session-id", help="Session ID."),
    project_root: Path = typer.Option(Path("."), "--project-root", help="Target project root."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """List pending cold-start SubAgentDispatchPackets for a session."""
    try:
        sm = V0xStateMachine(project_root)
        packets = sm.get_next_dispatches(session_id)
    except StateMachineError as exc:
        _emit_error(exc.code, exc.message, json_output=json_output)
        return
    _emit(packets, json_output=json_output)


@app.command("submit", hidden=True)
def submit_cmd(
    session_id: str = typer.Option(..., "--session-id", help="Session ID."),
    dispatch_id: str = typer.Option(..., "--dispatch-id", help="Dispatch ID."),
    artifact_json: str = typer.Option(
        ..., "--artifact-json", help="JSON string, @<file> path, or '-' for stdin."
    ),
    project_root: Path = typer.Option(Path("."), "--project-root", help="Target project root."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Submit a sub-agent JSON artifact (supports inline JSON, @<file>, or '-' stdin)."""
    payload_str = load_json_option(artifact_json)
    try:
        sm = V0xStateMachine(project_root)
        res = sm.submit_artifact(session_id, dispatch_id, payload_str)
    except (StateMachineError, ProtocolBrokerError, WorktreeError) as exc:
        _emit_error(exc.code, exc.message, json_output=json_output)
        return
    _emit(res, json_output=json_output)


@app.command("sandbox", hidden=True)
def sandbox_cmd(
    session_id: str = typer.Option(..., "--session-id", help="Session ID."),
    dispatch_id: str = typer.Option(..., "--dispatch-id", help="Active AGENT_3 dispatch ID."),
    command: str = typer.Option(..., "--command", help="Verification command (shell=False)."),
    ephemeral_files: Optional[str] = typer.Option(
        None, "--ephemeral-files", help="Optional JSON map, @<file>, or '-' stdin of ephemeral test files."
    ),
    build_command: Optional[str] = typer.Option(None, "--build-command", help="Optional build command (shell=False)."),
    timeout_sec: int = typer.Option(60, "--timeout-sec", help="Timeout in seconds."),
    project_root: Path = typer.Option(Path("."), "--project-root", help="Target project root."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Execute an isolated external sandbox verification command and emit an unforgeable receipt."""
    eph_dict: dict[str, str] | None = None
    if ephemeral_files is not None:
        raw_eph = load_json_option(ephemeral_files)
        try:
            loaded = json.loads(raw_eph)
            if not isinstance(loaded, dict):
                raise ValueError("ephemeral_files JSON must be an object mapping relpath -> content")
            eph_dict = {str(k): str(v) for k, v in loaded.items()}
        except Exception as exc:
            _emit_error("INVALID_EPHEMERAL_FILES_JSON", str(exc), json_output=json_output)
            return
    try:
        sm = V0xStateMachine(project_root)
        rcpt = sm.run_sandbox_command(
            session_id=session_id,
            dispatch_id=dispatch_id,
            command=command,
            ephemeral_test_files=eph_dict,
            build_command=build_command,
            timeout_sec=timeout_sec,
        )
    except (StateMachineError, ProtocolBrokerError, SandboxError) as exc:
        _emit_error(exc.code, exc.message, json_output=json_output)
        return
    _emit(rcpt, json_output=json_output)


@app.command("decide", hidden=True)
def decide_cmd(
    session_id: str = typer.Option(..., "--session-id", help="Session ID."),
    decision_json: str = typer.Option(
        ..., "--decision-json", help="HumanDecisionPayload JSON string, @<file>, or '-' stdin."
    ),
    project_root: Path = typer.Option(Path("."), "--project-root", help="Target project root."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Submit a HumanDecisionPayload (`lock_v0`, `continue_refining`, `resume`, or `abort`)."""
    raw_dec = load_json_option(decision_json)
    try:
        sm = V0xStateMachine(project_root)
        res = sm.submit_human_decision(session_id, raw_dec)
    except (StateMachineError, WorktreeError) as exc:
        _emit_error(exc.code, exc.message, json_output=json_output)
        return
    _emit(res, json_output=json_output)


@app.command("publish", hidden=True)
def publish_cmd(
    milestone_id: str = typer.Option("m0", "--milestone-id", help="Milestone identifier."),
    tag_name: str = typer.Option("v0.1.0-m0", "--tag-name", help="Semantic Git tag name."),
    commit_message: str = typer.Option("chore: release milestone", "--commit-message", help="Commit message."),
    summary: str = typer.Option("Milestone release", "--summary", help="Release summary."),
    test_command: Optional[str] = typer.Option(None, "--test-command", help="Override verification test command."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Run read-only privacy scan without mutating Git state."),
    project_root: Path = typer.Option(Path("."), "--project-root", help="Target project root directory."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Run Hook 5 privacy gate and atomically publish a milestone."""
    try:
        result = publish_milestone(
            project_root,
            milestone_id=milestone_id,
            tag_name=tag_name,
            commit_message=commit_message,
            summary=summary,
            test_command=test_command,
            dry_run=dry_run,
        )
    except PublishError as exc:
        extra = {"report": exc.report.model_dump(mode="json")} if exc.report is not None else None
        _emit_error(exc.code, exc.message, json_output=json_output, extra=extra)
        return
    _emit(result, json_output=json_output)


@app.command("install-skill", hidden=True)
def install_skill_cmd(
    target: str = typer.Option("all", "--target", help="Target client: claude|cursor|codex|all."),
    launcher: str = typer.Option("uv", "--launcher", help="MCP launcher command: uv|v0x."),
    project_root: Path = typer.Option(Path("."), "--project-root", help="Target project root."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Install V0x MCP config and Agent Skill manifests non-destructively into a project."""
    try:
        touched = install_skill(
            project_root,
            target=target,  # type: ignore[arg-type]
            launcher=launcher,  # type: ignore[arg-type]
        )
    except SkillInstallError as exc:
        _emit_error(exc.code, exc.message, json_output=json_output)
        return
    _emit({"ok": True, "installed_files": touched}, json_output=json_output)


@app.command("uninstall-skill", hidden=True)
def uninstall_skill_cmd(
    target: str = typer.Option("all", "--target", help="Target client: claude|cursor|codex|all."),
    project_root: Path = typer.Option(Path("."), "--project-root", help="Target project root."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output to stdout."),
) -> None:
    """Remove V0x MCP config and Skill blocks cleanly without affecting unrelated settings."""
    try:
        removed = uninstall_skill(project_root, target=target)  # type: ignore[arg-type]
    except SkillInstallError as exc:
        _emit_error(exc.code, exc.message, json_output=json_output)
        return
    _emit({"ok": True, "removed": removed}, json_output=json_output)


@app.command("mcp-serve", hidden=True)
def mcp_serve_cmd() -> None:
    """Run the V0x MCP Server over stdio transport."""
    run_mcp_stdio()


def normalize_cli_argv(argv: list[str]) -> list[str]:
    """Inject `run` automatically when first argument is a natural-language goal."""
    if len(argv) >= 2 and not argv[1].startswith("-") and argv[1] not in _KNOWN_COMMANDS:
        return [argv[0], "run", *argv[1:]]
    return argv


def main() -> None:
    """Console entry point for `v0x` and `python -m v0x`."""
    sys.argv = normalize_cli_argv(sys.argv)
    app()


if __name__ == "__main__":
    main()
