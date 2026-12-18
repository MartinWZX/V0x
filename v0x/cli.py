"""CLI entry point for V0x (expanded progressively across milestones)."""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Optional

import typer

from v0x import __version__
from v0x.infra.git_publisher import PublishError, publish_milestone

app = typer.Typer(
    name="v0x",
    help="V0x — From rock-solid v0 to verified convergence across any language.",
    no_args_is_help=True,
)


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


@app.command("publish", hidden=True)
def publish_cmd(
    milestone_id: str = typer.Option("m0", "--milestone-id", help="Milestone identifier."),
    tag_name: str = typer.Option("v0.0.1-m0", "--tag-name", help="Semantic Git tag name."),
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
        if json_output:
            payload = {"ok": False, "code": exc.code, "message": exc.message}
            if exc.report is not None:
                payload["report"] = exc.report.model_dump(mode="json")
            typer.echo(json.dumps(payload, ensure_ascii=False))
        else:
            typer.echo(f"Error [{exc.code}]: {exc.message}", err=True)
        raise typer.Exit(code=1) from exc

    if json_output:
        typer.echo(json.dumps(result.model_dump(mode="json"), ensure_ascii=False))
    else:
        typer.echo(result.model_dump_json(indent=2))


def main() -> None:
    """Console entry point for `v0x` and `python -m v0x`."""
    app()


if __name__ == "__main__":
    main()
