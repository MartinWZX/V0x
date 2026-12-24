"""Isolated Git worktree lifecycle, pure-baseline snapshots, and Stage-3 three-set sync."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import subprocess
from typing import Iterable, Sequence


class WorktreeError(RuntimeError):
    """Structured error raised on Git worktree or pure-baseline sync violations."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class WorktreeHandle:
    """Metadata for an isolated linked Git worktree."""

    path: Path
    relpath: str
    branch: str
    base_sha: str


def _run_git(
    cwd: Path,
    args: Sequence[str],
    *,
    extra_c: Sequence[tuple[str, str]] = (),
    include_identity_fallback: bool = False,
) -> subprocess.CompletedProcess[str]:
    cmd: list[str] = [
        "git",
        "-c",
        "core.quotepath=false",
        "-c",
        "core.autocrlf=false",
        "-c",
        "core.fileMode=false",
    ]
    if include_identity_fallback:
        name_p = subprocess.run(
            ["git", "config", "--get", "user.name"],
            cwd=str(cwd),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        email_p = subprocess.run(
            ["git", "config", "--get", "user.email"],
            cwd=str(cwd),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if name_p.returncode != 0 or not name_p.stdout.strip():
            cmd.extend(["-c", "user.name=v0x-bot"])
        if email_p.returncode != 0 or not email_p.stdout.strip():
            cmd.extend(["-c", "user.email=v0x-bot@users.noreply.github.com"])
    for key, val in extra_c:
        cmd.extend(["-c", f"{key}={val}"])
    cmd.extend(args)
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def head_sha(repo_root: Path) -> str | None:
    """Return current HEAD commit SHA or None if repository has an unborn HEAD."""
    proc = _run_git(repo_root, ["rev-parse", "--verify", "--quiet", "HEAD"])
    return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else None


def resolve_main_repo_root(path: Path) -> Path:
    """Resolve the main repository root even when path is inside a linked Git worktree."""
    resolved = Path(path).resolve(strict=False)
    if not resolved.is_dir():
        return resolved
    proc = _run_git(resolved, ["rev-parse", "--git-common-dir"])
    if proc.returncode != 0 or not proc.stdout.strip():
        return resolved
    raw_common = Path(proc.stdout.strip())
    common_dir = raw_common if raw_common.is_absolute() else (resolved / raw_common).resolve(strict=False)
    if common_dir.name == ".git":
        return common_dir.parent.resolve(strict=False)
    return resolved


def ensure_v0x_info_exclude(repo_root: Path) -> Path:
    """Idempotently add `.v0x/` to `<git-common-dir>/info/exclude` without touching `.gitignore`."""
    resolved = Path(repo_root).resolve(strict=False)
    proc = _run_git(resolved, ["rev-parse", "--git-common-dir"])
    if proc.returncode != 0 or not proc.stdout.strip():
        raise WorktreeError("NOT_A_GIT_REPO", f"Not a Git repository: {resolved}")
    raw_common = Path(proc.stdout.strip())
    common_dir = raw_common if raw_common.is_absolute() else (resolved / raw_common).resolve(strict=False)
    exclude_path = common_dir / "info" / "exclude"
    exclude_path.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude_path.read_text(encoding="utf-8") if exclude_path.is_file() else ""
    lines = [line.strip() for line in existing.splitlines()]
    if ".v0x/" not in lines:
        sep = "" if (not existing or existing.endswith("\n")) else "\n"
        exclude_path.write_text(f"{existing}{sep}.v0x/\n", encoding="utf-8")
    return exclude_path


def bootstrap_non_git_directory(target_dir: Path, *, is_brownfield: bool) -> bool:
    """Initialize a non-Git directory cleanly; for non-Git brownfield dirs create an initial baseline commit."""
    resolved = Path(target_dir).resolve(strict=False)
    resolved.mkdir(parents=True, exist_ok=True)
    if (resolved / ".git").exists():
        return False
    init_p = _run_git(resolved, ["init", "-b", "main"])
    if init_p.returncode != 0:
        raise WorktreeError("GIT_INIT_FAILED", init_p.stderr.strip() or "git init -b main failed")
    ensure_v0x_info_exclude(resolved)
    if is_brownfield:
        add_p = _run_git(resolved, ["add", "-A"])
        if add_p.returncode != 0:
            raise WorktreeError("GIT_ADD_FAILED", add_p.stderr.strip() or "git add -A failed")
        commit_p = _run_git(
            resolved,
            ["commit", "--allow-empty", "-m", "chore(v0x): capture initial brownfield baseline"],
            extra_c=[("commit.gpgsign", "false")],
            include_identity_fallback=True,
        )
        if commit_p.returncode != 0:
            raise WorktreeError("GIT_COMMIT_FAILED", commit_p.stderr.strip() or "initial brownfield commit failed")
    return True


def ensure_git_repo_with_head(repo_root: Path, *, has_existing_sources: bool) -> str:
    """Ensure repo_root is a Git repo with a valid HEAD commit (auto-bootstrapping non-Git/unborn repos)."""
    resolved = Path(repo_root).resolve(strict=False)
    if not (resolved / ".git").exists():
        bootstrap_non_git_directory(resolved, is_brownfield=has_existing_sources)
    ensure_v0x_info_exclude(resolved)

    sha = head_sha(resolved)
    if sha is None:
        if has_existing_sources:
            add_p = _run_git(resolved, ["add", "-A"])
            if add_p.returncode != 0:
                raise WorktreeError("GIT_ADD_FAILED", add_p.stderr.strip() or "git add -A failed")
        commit_p = _run_git(
            resolved,
            [
                "commit",
                "--allow-empty",
                "-m",
                "chore(v0x): initialize baseline commit",
            ],
            extra_c=[("commit.gpgsign", "false")],
            include_identity_fallback=True,
        )
        if commit_p.returncode != 0:
            raise WorktreeError("GIT_COMMIT_FAILED", commit_p.stderr.strip() or "baseline commit failed")
        sha = head_sha(resolved)
        if not sha:
            raise WorktreeError("GIT_REV_PARSE_FAILED", "Failed to resolve newly created baseline commit SHA.")
    return sha


def create_worktree(
    repo_root: Path,
    session_id: str,
    label: str,
    base_ref: str,
    *,
    branch_name: str | None = None,
) -> WorktreeHandle:
    """Create a session-isolated linked worktree under `.v0x/worktrees/<sid>/<label>`."""
    resolved = Path(repo_root).resolve(strict=False)
    ensure_v0x_info_exclude(resolved)

    wt_rel = f".v0x/worktrees/{session_id}/{label}"
    wt_path = resolved / wt_rel
    branch = branch_name.strip() if (branch_name and branch_name.strip()) else f"v0x/{session_id}/{label}"

    if wt_path.exists():
        remove_worktree(resolved, wt_path, branch_name=branch)
    wt_path.parent.mkdir(parents=True, exist_ok=True)

    _run_git(resolved, ["branch", "-D", branch])

    proc = _run_git(resolved, ["worktree", "add", "-b", branch, str(wt_path), base_ref])
    if proc.returncode != 0:
        raise WorktreeError(
            "WORKTREE_CREATE_FAILED",
            proc.stderr.strip() or f"Failed to create worktree {wt_rel}",
        )

    sha = head_sha(wt_path) or base_ref
    return WorktreeHandle(path=wt_path, relpath=wt_rel, branch=branch, base_sha=sha)


def remove_worktree(repo_root: Path, wt_path: Path, branch_name: str | None = None) -> None:
    """Force-remove a linked worktree, prune metadata, and delete its temporary branch."""
    resolved = Path(repo_root).resolve(strict=False)
    _run_git(resolved, ["worktree", "remove", "--force", str(wt_path)])
    if wt_path.exists():
        shutil.rmtree(wt_path, ignore_errors=True)
    _run_git(resolved, ["worktree", "prune"])
    if branch_name:
        _run_git(resolved, ["branch", "-D", branch_name])


def commit_worktree_changes(wt_path: Path, message: str) -> str:
    """Stage all changes in worktree and commit with bot identity fallback."""
    resolved_wt = Path(wt_path).resolve(strict=False)
    add_p = _run_git(resolved_wt, ["add", "-A"])
    if add_p.returncode != 0:
        raise WorktreeError("GIT_ADD_FAILED", add_p.stderr.strip() or "git add -A failed")
    diff_p = _run_git(resolved_wt, ["diff", "--cached", "--quiet"])
    if diff_p.returncode == 1:
        commit_p = _run_git(
            resolved_wt,
            ["commit", "-m", message],
            extra_c=[("commit.gpgsign", "false")],
            include_identity_fallback=True,
        )
        if commit_p.returncode != 0:
            raise WorktreeError("GIT_COMMIT_FAILED", commit_p.stderr.strip() or "git commit failed")
    sha = head_sha(resolved_wt)
    if not sha:
        raise WorktreeError("GIT_REV_PARSE_FAILED", "Failed to read committed worktree SHA.")
    return sha


def sync_pure_dir_to_worktree(pure_dir: Path, wt_path: Path) -> None:
    """Replace all non-.git contents of wt_path with the purified files from pure_dir."""
    resolved_pure = Path(pure_dir).resolve(strict=False)
    resolved_wt = Path(wt_path).resolve(strict=False)
    for child in list(resolved_wt.iterdir()):
        if child.name == ".git":
            continue
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    for dirpath, dirnames, filenames in os.walk(resolved_pure, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        cur = Path(dirpath)
        for fname in sorted(filenames):
            if fname == ".git":
                continue
            src = cur / fname
            if src.is_symlink() or not src.is_file():
                continue
            rel = src.relative_to(resolved_pure)
            dst = resolved_wt / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)


def sync_pure_baseline_to_target(
    pure_dir: Path,
    target_repo_root: Path,
    *,
    initial_pure_files: Iterable[str] = (),
) -> dict[str, list[str]]:
    """Stage-3 three-set sync: copy converged pure files to target repo and delete obsolete pruned files.

    Preserves untouched non-pure files in target_repo_root (e.g., README.md, docs/, LICENSE, tests/).
    """
    resolved_pure = Path(pure_dir).resolve(strict=False)
    resolved_target = Path(target_repo_root).resolve(strict=False)
    if not resolved_pure.is_dir():
        raise WorktreeError("PURE_DIR_MISSING", f"Pure directory not found: {resolved_pure}")
    if not resolved_target.is_dir():
        raise WorktreeError("TARGET_DIR_MISSING", f"Target directory not found: {resolved_target}")

    r_final: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(resolved_pure, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in (".git", ".v0x"))
        cur = Path(dirpath)
        for fname in sorted(filenames):
            if fname == ".git":
                continue
            src = cur / fname
            if src.is_symlink() or not src.is_file():
                continue
            rel = src.relative_to(resolved_pure).as_posix()
            r_final.add(rel)

    p_initial = {p.replace("\\", "/") for p in initial_pure_files if p.strip()}
    d_obsolete = sorted(p_initial - r_final)
    deleted_obsolete: list[str] = []

    for rel in d_obsolete:
        dst = (resolved_target / rel).resolve(strict=False)
        if not dst.is_relative_to(resolved_target):
            continue
        if dst.is_file() or dst.is_symlink():
            dst.unlink(missing_ok=True)
            deleted_obsolete.append(rel)
            # Clean empty parent directories up to target root
            parent = dst.parent
            while parent != resolved_target and parent.is_relative_to(resolved_target):
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent

    synced_files = sorted(r_final)
    for rel in synced_files:
        src = resolved_pure / rel
        dst = resolved_target / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    return {
        "synced_files": synced_files,
        "deleted_obsolete_files": deleted_obsolete,
    }
