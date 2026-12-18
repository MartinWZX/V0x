"""Deterministic unit tests for cross-language atomic Git publisher."""

from __future__ import annotations

from pathlib import Path
import subprocess

import pytest

from v0x.core.schemas import MilestonePublishRecord, PrivacyScanReport
from v0x.infra.git_publisher import (
    PublishError,
    _resolve_test_command,
    publish_milestone,
)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "git",
            "-c",
            "core.quotepath=false",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "user.name=v0x-bot",
            "-c",
            "user.email=v0x-bot@users.noreply.github.com",
            *args,
        ],
        cwd=str(cwd),
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )


def _init_repo_with_bare_remote(tmp_path: Path) -> tuple[Path, Path]:
    bare = tmp_path / "remote.git"
    bare.mkdir()
    _git(bare, "init", "--bare")

    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-b", "main")
    _git(work, "remote", "add", "origin", str(bare))
    (work / "hello.py").write_text("def greet() -> str:\n    return 'hi'\n", encoding="utf-8")
    return work, bare


def test_dry_run_requires_no_remote_and_mutates_nothing(tmp_path: Path) -> None:
    repo = tmp_path / "no_remote"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")

    res = publish_milestone(
        repo,
        milestone_id="m0",
        tag_name="v0.0.1-m0",
        commit_message="chore: dry run",
        summary="Dry run check",
        dry_run=True,
    )
    assert isinstance(res, PrivacyScanReport)
    assert res.passed is True
    # Confirm still unborn (no commits created) and nothing staged
    head_check = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"],
        cwd=str(repo),
        capture_output=True,
        check=False,
    )
    assert head_check.returncode != 0


def test_publish_end_to_end_bare_repo_and_idempotency(tmp_path: Path) -> None:
    work, bare = _init_repo_with_bare_remote(tmp_path)

    rec1 = publish_milestone(
        work,
        milestone_id="m0",
        tag_name="v0.0.1-m0",
        commit_message="feat: milestone 0",
        summary="M0 release",
    )
    assert isinstance(rec1, MilestonePublishRecord)
    assert rec1.remote_repo_url == "local://redacted-bare-repo"
    assert rec1.privacy_scan_passed is True
    assert rec1.pii_and_local_path_scrubbed is True

    # Verify branch and tag actually pushed to bare remote
    remote_refs = _git(bare, "show-ref").stdout
    assert "refs/heads/main" in remote_refs
    assert "refs/tags/v0.0.1-m0" in remote_refs

    # Idempotent re-publish on clean working tree succeeds with same SHA
    rec2 = publish_milestone(
        work,
        milestone_id="m0",
        tag_name="v0.0.1-m0",
        commit_message="feat: milestone 0",
        summary="M0 release",
    )
    assert isinstance(rec2, MilestonePublishRecord)
    assert rec2.commit_sha == rec1.commit_sha


def test_publish_blocks_detached_head_and_missing_origin(tmp_path: Path) -> None:
    work, _bare = _init_repo_with_bare_remote(tmp_path)
    _git(work, "add", "-A")
    _git(work, "commit", "-m", "init")

    # Missing origin
    _git(work, "remote", "remove", "origin")
    with pytest.raises(PublishError) as exc_origin:
        publish_milestone(
            work,
            milestone_id="m0",
            tag_name="v0.0.1-m0",
            commit_message="chore: test",
            summary="test",
        )
    assert exc_origin.value.code == "MISSING_ORIGIN_REMOTE"

    # Detached HEAD
    sha = _git(work, "rev-parse", "HEAD").stdout.strip()
    _git(work, "checkout", "--detach", sha)
    with pytest.raises(PublishError) as exc_detached:
        publish_milestone(
            work,
            milestone_id="m0",
            tag_name="v0.0.1-m0",
            commit_message="chore: test",
            summary="test",
        )
    assert exc_detached.value.code == "DETACHED_HEAD_NOT_ALLOWED"


def test_publish_blocks_privacy_leak_and_rolls_back_unborn_stage(tmp_path: Path) -> None:
    work, _bare = _init_repo_with_bare_remote(tmp_path)
    leak_path = "/" + "Users" + "/alice/secret.key"
    (work / "bad.py").write_text(f"P = '{leak_path}'\n", encoding="utf-8")

    with pytest.raises(PublishError) as exc:
        publish_milestone(
            work,
            milestone_id="m0",
            tag_name="v0.0.1-m0",
            commit_message="chore: leak",
            summary="leak",
        )
    assert exc.value.code == "PRIVACY_SCAN_FAILED"
    assert exc.value.report is not None and not exc.value.report.passed

    # Also block leak in commit message
    (work / "bad.py").unlink()
    with pytest.raises(PublishError) as exc_msg:
        publish_milestone(
            work,
            milestone_id="m0",
            tag_name="v0.0.1-m0",
            commit_message=f"chore: path {leak_path}",
            summary="clean",
        )
    assert exc_msg.value.code == "PRIVACY_SCAN_FAILED"


def test_resolve_test_command_conditional_frozen_and_no_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "py_proj"
    repo.mkdir()
    (repo / "pyproject.toml").write_text("[project]\nname = 'x'\nversion = '0.1.0'\n", encoding="utf-8")
    cache_dir = tmp_path / "pcache"

    # Without uv.lock and online -> NO --frozen, NO --offline, NO --no-sync
    monkeypatch.delenv("UV_OFFLINE", raising=False)
    cmd1 = _resolve_test_command(repo, None, cache_dir)
    assert cmd1 is not None
    assert "--frozen" not in cmd1
    assert "--offline" not in cmd1
    assert "--no-sync" not in cmd1

    # With UV_OFFLINE=1 but NO .venv -> --offline present, --no-sync ABSENT
    monkeypatch.setenv("UV_OFFLINE", "1")
    cmd2 = _resolve_test_command(repo, None, cache_dir)
    assert cmd2 is not None
    assert "--offline" in cmd2
    assert "--no-sync" not in cmd2
    assert "--frozen" not in cmd2

    # With uv.lock AND .venv AND UV_OFFLINE=1 -> --frozen, --offline, --no-sync all present
    (repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (repo / ".venv").mkdir()
    cmd3 = _resolve_test_command(repo, None, cache_dir)
    assert cmd3 is not None
    assert "--frozen" in cmd3
    assert "--offline" in cmd3
    assert "--no-sync" in cmd3


def test_publish_detects_test_worktree_pollution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work, _bare = _init_repo_with_bare_remote(tmp_path)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("V0X_IN_TEST_RUNNER", raising=False)

    # Test command that creates an untracked junk file in repo
    polluting_cmd = [
        "python3",
        "-c",
        "from pathlib import Path; Path('junk_output.tmp').write_text('x')",
    ]
    with pytest.raises(PublishError) as exc:
        publish_milestone(
            work,
            milestone_id="m0",
            tag_name="v0.0.1-m0",
            commit_message="chore: test pollution",
            summary="test",
            test_command=polluting_cmd,
        )
    assert exc.value.code == "TEST_POLLUTED_WORKTREE"
