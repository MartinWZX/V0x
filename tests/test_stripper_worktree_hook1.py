"""Deterministic tests for code_stripper, Hook 1, worktree_manager, and Stage-3 three-set sync."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess

import pytest

from v0x.infra.code_stripper import (
    StripError,
    detect_workspace_entry_state,
    match_posix_glob,
    strip_workspace_to_pure,
)
from v0x.infra.hooks import post_strip_syntax_hook
from v0x.infra.worktree_manager import (
    bootstrap_non_git_directory,
    commit_worktree_changes,
    create_worktree,
    ensure_git_repo_with_head,
    ensure_v0x_info_exclude,
    head_sha,
    resolve_main_repo_root,
    sync_pure_baseline_to_target,
    sync_pure_dir_to_worktree,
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


def test_detect_workspace_entry_state_greenfield_and_brownfield(tmp_path: Path) -> None:
    empty = tmp_path / "empty_proj"
    empty.mkdir()
    (empty / "README.md").write_text("# Idea\n", encoding="utf-8")
    p_green = detect_workspace_entry_state(empty)
    assert p_green["recommended_entry"] == "greenfield"
    assert p_green["source_files_count"] == 0
    assert p_green["doc_files"] == ["README.md"]

    existing = tmp_path / "existing_proj"
    (existing / "tests").mkdir(parents=True)
    (existing / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    (existing / "tests" / "test_app.py").write_text("def test_x(): assert True\n", encoding="utf-8")
    p_brown = detect_workspace_entry_state(existing)
    assert p_brown["recommended_entry"] == "brownfield"
    assert p_brown["source_files_count"] == 1
    assert p_brown["bundled_test_files_count"] == 1
    assert p_brown["detected_languages"] == ["python"]


def test_stripper_dual_allowlist_and_hook1(tmp_path: Path) -> None:
    src = tmp_path / "src_repo"
    src.mkdir()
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
    assert "v0x/integrations/manifests/SKILL.md" in res.static_asset_files
    assert "pyproject.toml" in res.infra_manifest_files
    assert "v0x/engines/test_runner.py" in res.source_files
    assert "ui/App.tsx" in res.source_files
    assert len(res.functional_assets_hash) == 64

    h1 = post_strip_syntax_hook(pure, res.source_files)
    assert h1.passed is True, h1.blocked_items

    (pure / "v0x" / "engines" / "test_runner.py").write_text("def broken(:\n", encoding="utf-8")
    h1_bad = post_strip_syntax_hook(pure, res.source_files)
    assert h1_bad.passed is False and h1_bad.blocked_items

    outside = tmp_path / "escape.py"
    outside.write_text("x = 1\n", encoding="utf-8")
    os.symlink(str(outside), src / "bad_link.py")
    with pytest.raises(StripError, match="UNSAFE_SYMLINK_IN_SOURCE"):
        strip_workspace_to_pure(src, tmp_path / "pure_out_2")


def test_worktree_bootstrap_commit_and_stage3_three_set_sync(tmp_path: Path) -> None:
    # Non-Git brownfield auto-bootstrap
    repo = tmp_path / "brownfield"
    repo.mkdir()
    (repo / "app.py").write_text("def calc() -> int:\n    return 2\n", encoding="utf-8")
    (repo / "obsolete.py").write_text("def old() -> int:\n    return 0\n", encoding="utf-8")
    (repo / "LICENSE").write_text("MIT\n", encoding="utf-8")
    (repo / "README.md").write_text("# Rich Human Docs\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_app.py").write_text("from app import calc\ndef test_calc(): assert calc() == 42\n", encoding="utf-8")

    base_sha = ensure_git_repo_with_head(repo, has_existing_sources=True)
    assert base_sha == head_sha(repo)
    exclude_file = ensure_v0x_info_exclude(repo)
    assert ".v0x/" in exclude_file.read_text(encoding="utf-8")

    # Create pure-baseline worktree and resolve main repo root from inside it
    wt = create_worktree(repo, "cli", "pure-baseline", base_sha, branch_name="v0x/pure-baseline")
    assert resolve_main_repo_root(wt.path) == repo.resolve(strict=False)

    # Sync pure files into worktree and commit snapshot
    pure_dir = repo / ".v0x" / "pure"
    pure_dir.mkdir(parents=True)
    (pure_dir / "app.py").write_text("def calc() -> int:\n    return 42\n", encoding="utf-8")
    sync_pure_dir_to_worktree(pure_dir, wt.path)
    sha2 = commit_worktree_changes(wt.path, "chore(v0x): pure-baseline r1")
    assert sha2 != base_sha

    # Stage-3 three-set sync back to main repo: deletes obsolete.py, updates app.py, preserves LICENSE/README/tests!
    sync_res = sync_pure_baseline_to_target(
        pure_dir,
        repo,
        initial_pure_files=["app.py", "obsolete.py"],
    )
    assert sync_res["deleted_obsolete_files"] == ["obsolete.py"]
    assert sync_res["synced_files"] == ["app.py"]
    assert not (repo / "obsolete.py").exists()
    assert (repo / "LICENSE").is_file()
    assert (repo / "README.md").read_text(encoding="utf-8") == "# Rich Human Docs\n"
    assert (repo / "tests" / "test_app.py").is_file()
    assert "return 42" in (repo / "app.py").read_text(encoding="utf-8")

    # Unborn greenfield Git repo auto-creates empty root commit
    unborn = tmp_path / "unborn_greenfield"
    unborn.mkdir()
    _git(unborn, "init", "-b", "main")
    gsha = ensure_git_repo_with_head(unborn, has_existing_sources=False)
    assert gsha is not None and head_sha(unborn) == gsha

    # Plain non-Git greenfield dir bootstraps cleanly
    plain_green = tmp_path / "plain_green"
    plain_green.mkdir()
    assert bootstrap_non_git_directory(plain_green, is_brownfield=False) is True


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
