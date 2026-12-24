"""Deterministic tests for code_stripper, Hook 1, worktree_manager, and 3-set release-merge."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess

import pytest

from v0x.infra.code_stripper import StripError, match_posix_glob, strip_workspace_to_pure
from v0x.infra.hooks import post_strip_syntax_hook
from v0x.infra.worktree_manager import (
    WorktreeError,
    bootstrap_non_git_directory,
    create_worktree,
    ensure_repo_ready_for_session,
    ensure_v0x_info_exclude,
    head_sha,
    inspect_worktree_changes,
    release_merge_to_target,
    reset_worktree_atomic,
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


def test_match_posix_glob_recursive_double_star() -> None:
    assert match_posix_glob("v0x/prompts/templates/p1.j2", "v0x/prompts/templates/**")
    assert match_posix_glob("v0x/integrations/manifests/SKILL.md", "v0x/integrations/manifests/**")
    assert match_posix_glob("sub/dir/pyproject.toml", "**/pyproject.toml")
    assert match_posix_glob("pyproject.toml", "**/pyproject.toml")
    assert not match_posix_glob("v0x/core/schemas.py", "v0x/prompts/templates/**")


def test_stripper_dual_allowlist_and_hook1(tmp_path: Path) -> None:
    src = tmp_path / "src_repo"
    src.mkdir()
    # Simulate a linked worktree `.git` file (must be excluded bidirectionally!)
    (src / ".git").write_text("gitdir: ../fake\n", encoding="utf-8")
    (src / "README.md").write_text("# Drop me\n", encoding="utf-8")
    (src / "pyproject.toml").write_text("[project]\nname='demo'\nversion='0.1.0'\n", encoding="utf-8")
    (src / "v0x" / "integrations" / "manifests").mkdir(parents=True)
    (src / "v0x" / "integrations" / "manifests" / "SKILL.md").write_text("# Keep runtime asset\n", encoding="utf-8")
    (src / "v0x" / "engines").mkdir(parents=True)
    (src / "v0x" / "engines" / "test_runner.py").write_text('"""doc"""\ndef run() -> int:\n    return 1\n', encoding="utf-8")
    (src / "ui").mkdir(parents=True)
    (src / "ui" / "App.tsx").write_text("// comment\nexport const App = () => <div/>;\n", encoding="utf-8")
    (src / "tests").mkdir()
    (src / "tests" / "test_app.py").write_text("def test_x(): assert True\n", encoding="utf-8")

    pure = tmp_path / "pure_out"
    res = strip_workspace_to_pure(src, pure)

    assert not (pure / ".git").exists()
    assert "README.md" in res.dropped_files
    assert "tests/test_app.py" in res.dropped_files
    # Runtime static asset SKILL.md MUST survive despite .md suffix
    assert "v0x/integrations/manifests/SKILL.md" in res.static_asset_files
    assert "pyproject.toml" in res.infra_manifest_files
    # Business test_runner.py MUST survive!
    assert "v0x/engines/test_runner.py" in res.source_files
    assert "ui/App.tsx" in res.source_files
    assert len(res.functional_assets_hash) == 64

    # Hook 1 passes across stripped Python + TSX
    h1 = post_strip_syntax_hook(pure, res.source_files)
    assert h1.passed is True, h1.blocked_items

    # Hook 1 fails on broken syntax
    (pure / "v0x" / "engines" / "test_runner.py").write_text("def broken(:\n", encoding="utf-8")
    h1_bad = post_strip_syntax_hook(pure, res.source_files)
    assert h1_bad.passed is False and h1_bad.blocked_items

    # Escaping symlink rejected by stripper
    outside = tmp_path / "escape.py"
    outside.write_text("x = 1\n", encoding="utf-8")
    os.symlink(str(outside), src / "bad_link.py")
    with pytest.raises(StripError, match="UNSAFE_SYMLINK_IN_SOURCE"):
        strip_workspace_to_pure(src, tmp_path / "pure_out_2")


def test_worktree_four_state_guards_and_ffdx_reset(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "app.py").write_text("def val() -> int:\n    return 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")

    exclude_file = ensure_v0x_info_exclude(repo)
    assert ".v0x/" in exclude_file.read_text(encoding="utf-8")
    assert not (repo / ".gitignore").exists()

    branch, base_sha = ensure_repo_ready_for_session(repo, "brownfield")
    assert branch == "main" and base_sha == head_sha(repo)

    wt = create_worktree(repo, "sid1", "round-1", base_sha)

    # 1. Brand-new untracked symlink -> UNTRACKED_SYMLINK_NOT_ALLOWED
    os.symlink("app.py", wt.path / "new_link.py")
    rep_sym = inspect_worktree_changes(
        repo, wt.path, expected_branch=wt.branch, expected_main_head=base_sha, base_commit_sha=wt.base_sha
    )
    assert not rep_sym.is_valid
    assert any("UNTRACKED_SYMLINK_NOT_ALLOWED" in v for v in rep_sym.violations)
    reset_worktree_atomic(wt.path, wt.branch, wt.base_sha)
    assert not (wt.path / "new_link.py").exists()

    # 2. Nested .git directory -> NESTED_GIT_DIR_NOT_ALLOWED & purged by git clean -ffdx
    nested = wt.path / "subrepo"
    nested.mkdir()
    _git(nested, "init", "-b", "main")
    rep_nested = inspect_worktree_changes(
        repo, wt.path, expected_branch=wt.branch, expected_main_head=base_sha, base_commit_sha=wt.base_sha
    )
    assert not rep_nested.is_valid
    assert any("NESTED_GIT_DIR_NOT_ALLOWED" in v for v in rep_nested.violations)
    reset_worktree_atomic(wt.path, wt.branch, wt.base_sha)
    assert not nested.exists()

    # 3. Symlink typechange replacing tracked file (' T') -> SYMLINK_TYPECHANGE_NOT_ALLOWED
    (wt.path / "app.py").unlink()
    os.symlink("missing.py", wt.path / "app.py")
    rep_tc = inspect_worktree_changes(
        repo, wt.path, expected_branch=wt.branch, expected_main_head=base_sha, base_commit_sha=wt.base_sha
    )
    assert not rep_tc.is_valid
    assert any("SYMLINK_TYPECHANGE_NOT_ALLOWED" in v for v in rep_tc.violations)
    reset_worktree_atomic(wt.path, wt.branch, wt.base_sha)
    assert (wt.path / "app.py").is_file() and not (wt.path / "app.py").is_symlink()


def test_three_set_algebra_release_merge_zero_zombies_and_zero_venv_pollution(tmp_path: Path) -> None:
    repo = tmp_path / "brownfield"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "app.py").write_text("def calc() -> int:\n    return 2\n", encoding="utf-8")
    (repo / "obsolete.py").write_text("def old() -> int:\n    return 0\n", encoding="utf-8")
    (repo / "LICENSE").write_text("MIT\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_app.py").write_text("from app import calc\ndef test_calc(): assert calc() == 42\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "baseline")

    base_sha = head_sha(repo)
    assert base_sha is not None

    # Prepare R_final: updated app.py + README.md, while obsolete.py was removed!
    final_dir = tmp_path / "final_release"
    final_dir.mkdir()
    (final_dir / ".git").write_text("gitdir: ../ignore\n", encoding="utf-8")
    (final_dir / "app.py").write_text('"""Updated."""\ndef calc() -> int:\n    return 42\n', encoding="utf-8")
    (final_dir / "README.md").write_text("# Updated Repo\n", encoding="utf-8")

    # Initial pure set P_initial had app.py and obsolete.py
    result = release_merge_to_target(
        repo,
        session_id="sid-merge",
        target_branch="main",
        base_target_sha=base_sha,
        initial_pure_files={"app.py", "obsolete.py"},
        final_release_dir=final_dir,
        commit_message="feat: release merge",
        run_regression_tests=True,
        regression_test_command=["python3", "-c", "import app; assert app.calc() == 42"],
    )

    assert result.success is True, result.failure_log
    assert result.deleted_obsolete_files == ["obsolete.py"]
    assert not (repo / "obsolete.py").exists()  # Zero zombie file!
    assert (repo / "LICENSE").is_file()  # Preserved untouched T_base \ (P_initial U R_final)
    assert (repo / "tests" / "test_app.py").is_file()  # Preserved existing tests
    assert (repo / "README.md").is_file()  # Added from R_final
    assert "return 42" in (repo / "app.py").read_text(encoding="utf-8")
    assert not (repo / ".venv").exists()  # Zero .venv pollution!

    # Failing regression test MUST leave main branch SHA untouched and zero .venv pollution
    sha_before = head_sha(repo)
    assert sha_before is not None
    (final_dir / "app.py").write_text("def calc() -> int:\n    return 999\n", encoding="utf-8")
    fail_res = release_merge_to_target(
        repo,
        session_id="sid-merge-fail",
        target_branch="main",
        base_target_sha=sha_before,
        initial_pure_files={"app.py"},
        final_release_dir=final_dir,
        commit_message="feat: broken merge",
        run_regression_tests=True,
        regression_test_command=["python3", "-c", "import app; assert app.calc() == 42"],
    )
    assert fail_res.success is False and fail_res.regression_failed is True
    assert head_sha(repo) == sha_before
    assert "return 42" in (repo / "app.py").read_text(encoding="utf-8")
    assert not (repo / ".venv").exists()


def test_non_git_brownfield_bootstrap_and_unborn_errors(tmp_path: Path) -> None:
    # Non-git brownfield directory auto-initializes with baseline commit
    plain_dir = tmp_path / "plain_proj"
    plain_dir.mkdir()
    (plain_dir / "main.py").write_text("print('hi')\n", encoding="utf-8")
    assert bootstrap_non_git_directory(plain_dir, is_brownfield=True) is True
    branch, sha = ensure_repo_ready_for_session(plain_dir, "brownfield")
    assert branch == "main" and sha is not None

    # Unborn brownfield repo raises NO_COMMITS_IN_BROWNFIELD_REPO
    unborn = tmp_path / "unborn"
    unborn.mkdir()
    _git(unborn, "init", "-b", "main")
    with pytest.raises(WorktreeError) as exc:
        ensure_repo_ready_for_session(unborn, "brownfield")
    assert exc.value.code == "NO_COMMITS_IN_BROWNFIELD_REPO"

    # Unborn greenfield repo auto-creates empty root commit
    gb, gsha = ensure_repo_ready_for_session(unborn, "greenfield")
    assert gb == "main" and gsha is not None


def test_strip_workspace_to_pure_prunes_stale_deleted_files(tmp_path: Path) -> None:
    src = tmp_path / "src"
    pure = tmp_path / "pure"
    (src / "sub").mkdir(parents=True)
    (src / "keep.py").write_text("def k() -> int:\n    return 1\n", encoding="utf-8")
    (src / "sub" / "obsolete.py").write_text("def o() -> int:\n    return 2\n", encoding="utf-8")

    res1 = strip_workspace_to_pure(src, pure)
    assert "sub/obsolete.py" in res1.source_files
    assert (pure / "sub" / "obsolete.py").is_file()

    (src / "sub" / "obsolete.py").unlink()
    res2 = strip_workspace_to_pure(src, pure)
    assert "sub/obsolete.py" not in res2.source_files
    assert not (pure / "sub" / "obsolete.py").exists()
    assert not (pure / "sub").exists()
    assert (pure / "keep.py").is_file()
