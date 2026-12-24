"""Session-isolated Git worktree manager, 4-state guard, -ffdx reset, and OS-locked release-merge."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import tomllib
from typing import Iterator, Sequence

if os.name == "nt":
    import msvcrt
else:
    import fcntl

_FORBIDDEN_ARTIFACT_DIRS: frozenset[str] = frozenset(
    {
        ".venv",
        "__pycache__",
        ".pytest_cache",
        "node_modules",
        "target",
        "dist",
        "build",
        ".mypy_cache",
        ".ruff_cache",
    }
)

_SYNC_EXCLUDED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".v0x",
        ".venv",
        "__pycache__",
        ".pytest_cache",
        "dist",
    }
)


class WorktreeError(RuntimeError):
    """Structured error raised on Git worktree or release-merge invariant violations."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class WorktreeHandle:
    """Metadata for a session-isolated Git worktree."""

    path: Path
    relpath: str
    branch: str
    base_sha: str


@dataclass
class WorktreeChangeReport:
    """Validated four-state working tree diff report inside a worktree."""

    modified: list[str] = field(default_factory=list)
    created: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    violations: list[str] = field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        return len(self.violations) == 0


@dataclass
class ReleaseMergeResult:
    """Outcome of OS-locked two-phase three-set algebra release-merge."""

    success: bool
    merged_commit_sha: str | None = None
    deleted_obsolete_files: list[str] = field(default_factory=list)
    synced_files: list[str] = field(default_factory=list)
    uv_lock_updated: bool = False
    regression_failed: bool = False
    failure_log: str = ""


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


def _run_git_bytes(cwd: Path, args: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [
            "git",
            "-c",
            "core.quotepath=false",
            "-c",
            "core.autocrlf=false",
            "-c",
            "core.fileMode=false",
            *args,
        ],
        cwd=str(cwd),
        capture_output=True,
        check=False,
    )


def current_branch(repo_root: Path) -> str:
    proc = _run_git(repo_root, ["symbolic-ref", "--quiet", "--short", "HEAD"])
    return proc.stdout.strip() if proc.returncode == 0 else ""


def head_sha(repo_root: Path) -> str | None:
    proc = _run_git(repo_root, ["rev-parse", "--verify", "--quiet", "HEAD"])
    return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else None


def is_working_tree_clean(repo_root: Path) -> bool:
    proc = _run_git_bytes(repo_root, ["status", "--porcelain=v1", "-uall", "-z"])
    return proc.returncode == 0 and len(proc.stdout) == 0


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
    """Initialize a non-Git directory cleanly; for non-Git brownfield dirs create an initial baseline commit.

    Returns True if a new Git repository was initialized, False if `.git` already existed.
    """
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


def ensure_repo_ready_for_session(repo_root: Path, mode: str) -> tuple[str, str]:
    """Validate repo state before starting a session; creates empty root commit for greenfield unborn HEAD."""
    resolved = Path(repo_root).resolve(strict=False)
    ensure_v0x_info_exclude(resolved)

    branch = current_branch(resolved)
    if not branch:
        raise WorktreeError("DETACHED_HEAD_NOT_ALLOWED", "Target repository is in detached HEAD state.")

    sha = head_sha(resolved)
    if sha is None:
        if mode == "greenfield":
            # Ensure no dirty untracked files exist if directory isn't empty? For greenfield empty root commit is allowed
            commit_p = _run_git(
                resolved,
                ["commit", "--allow-empty", "-m", "chore(v0x): initialize empty root commit"],
                extra_c=[("commit.gpgsign", "false")],
                include_identity_fallback=True,
            )
            if commit_p.returncode != 0:
                raise WorktreeError("GIT_COMMIT_FAILED", commit_p.stderr.strip() or "empty root commit failed")
            sha = head_sha(resolved)
            if not sha:
                raise WorktreeError("GIT_REV_PARSE_FAILED", "Failed to resolve newly created root commit SHA.")
            return branch, sha
        raise WorktreeError(
            "NO_COMMITS_IN_BROWNFIELD_REPO",
            "Brownfield/self_bootstrap repository has an unborn HEAD with no commits.",
        )

    if not is_working_tree_clean(resolved):
        raise WorktreeError(
            "DIRTY_WORKING_TREE",
            "Repository working tree has uncommitted changes; commit or stash before starting V0x.",
        )
    return branch, sha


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

    # Delete stale temp branch if left behind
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


def verify_exact_case_relpath(base_dir: Path, relpath: str) -> bool:
    """Verify exact case match for every component of relpath on disk."""
    cur = base_dir
    for part in relpath.split("/"):
        if not cur.is_dir():
            return False
        try:
            entries = os.listdir(cur)
        except OSError:
            return False
        if part not in entries:
            return False
        cur = cur / part
    return True


def _detect_nested_git_entries(wt_path: Path) -> list[str]:
    """Walk worktree (skipping top-level `.git` link file) to detect nested `.git` dirs or files."""
    nested: list[str] = []
    resolved = wt_path.resolve(strict=False)
    for dirpath, dirnames, filenames in os.walk(resolved, followlinks=False):
        cur = Path(dirpath)
        is_root = cur == resolved
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            if d == ".git":
                if not is_root:
                    nested.append((cur / d).relative_to(resolved).as_posix())
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs
        for f in sorted(filenames):
            if f == ".git" and not is_root:
                nested.append((cur / f).relative_to(resolved).as_posix())
    return nested


def inspect_worktree_changes(
    repo_root: Path,
    wt_path: Path,
    *,
    expected_branch: str,
    expected_main_head: str,
    base_commit_sha: str,
) -> WorktreeChangeReport:
    """Run four-state inspection on a worktree (branch/HEAD check, reset --mixed, porcelain -z)."""
    report = WorktreeChangeReport()
    resolved_main = Path(repo_root).resolve(strict=False)
    resolved_wt = Path(wt_path).resolve(strict=False)

    actual_branch = current_branch(resolved_wt)
    if actual_branch != expected_branch:
        report.violations.append(
            f"WORKTREE_BRANCH_MUTATED: expected {expected_branch!r}, got {actual_branch!r}"
        )

    actual_main_head = head_sha(resolved_main)
    if actual_main_head != expected_main_head:
        report.violations.append(
            f"MAIN_REPO_HEAD_MUTATED: expected {expected_main_head!r}, got {actual_main_head!r}"
        )

    # Reset index to base commit so all changes appear accurately in working tree status
    reset_p = _run_git(resolved_wt, ["reset", "--mixed", base_commit_sha])
    if reset_p.returncode != 0:
        report.violations.append(f"GIT_RESET_MIXED_FAILED: {reset_p.stderr.strip()}")
        return report

    # Detect nested .git dirs or files at any subdirectory depth
    for nested_git in _detect_nested_git_entries(resolved_wt):
        report.violations.append(f"NESTED_GIT_DIR_NOT_ALLOWED: {nested_git}")

    # Parse porcelain v1 -z WITHOUT calling .strip() (leading space in XY is meaningful!)
    st_proc = _run_git_bytes(resolved_wt, ["status", "--porcelain=v1", "-uall", "--no-renames", "-z"])
    if st_proc.returncode != 0:
        report.violations.append("GIT_STATUS_FAILED")
        return report

    for rec in st_proc.stdout.split(b"\x00"):
        if not rec:
            continue
        if len(rec) < 4:
            continue
        xy = rec[:2].decode("ascii", errors="replace")
        rel = rec[3:].decode("utf-8", errors="replace").rstrip("/")
        if not rel:
            continue

        parts = rel.split("/")
        if any(seg == ".git" for seg in parts):
            report.violations.append(f"NESTED_GIT_DIR_NOT_ALLOWED: {rel}")
            continue
        if any(seg in _FORBIDDEN_ARTIFACT_DIRS for seg in parts):
            report.violations.append(f"FORBIDDEN_BUILD_ARTIFACT: {rel}")
            continue

        # Block ' T' / 'T ' symlink typechange replacement
        if "T" in xy:
            report.violations.append(f"SYMLINK_TYPECHANGE_NOT_ALLOWED: {rel}")
            continue

        full = resolved_wt / rel
        if xy == "??":
            if full.is_symlink():
                report.violations.append(f"UNTRACKED_SYMLINK_NOT_ALLOWED: {rel}")
                continue
            if not verify_exact_case_relpath(resolved_wt, rel):
                report.violations.append(f"PATH_CASE_MISMATCH: {rel}")
                continue
            report.created.append(rel)
        elif "D" in xy:
            report.deleted.append(rel)
        else:
            if full.is_symlink():
                report.violations.append(f"SYMLINK_MODIFICATION_NOT_ALLOWED: {rel}")
                continue
            if full.exists() and not verify_exact_case_relpath(resolved_wt, rel):
                report.violations.append(f"PATH_CASE_MISMATCH: {rel}")
                continue
            report.modified.append(rel)

    report.modified.sort()
    report.created.sort()
    report.deleted.sort()
    return report


def reset_worktree_atomic(wt_path: Path, expected_branch: str, base_commit_sha: str) -> None:
    """Atomically restore a worktree to base_commit_sha using `git reset --hard` + `git clean -ffdx`."""
    resolved_wt = Path(wt_path).resolve(strict=False)
    _run_git(resolved_wt, ["checkout", "-f", expected_branch])
    hard_p = _run_git(resolved_wt, ["reset", "--hard", base_commit_sha])
    if hard_p.returncode != 0:
        raise WorktreeError("GIT_RESET_HARD_FAILED", hard_p.stderr.strip() or "git reset --hard failed")
    clean_p = _run_git(resolved_wt, ["clean", "-ffdx"])
    if clean_p.returncode != 0:
        raise WorktreeError("GIT_CLEAN_FAILED", clean_p.stderr.strip() or "git clean -ffdx failed")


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


@contextmanager
def _release_advisory_lock(repo_root: Path) -> Iterator[None]:
    lock_path = Path(repo_root).resolve(strict=False) / ".v0x" / "release.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as fh:
        if os.name == "nt":
            msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _list_tracked_files(wt_path: Path) -> set[str]:
    proc = _run_git_bytes(wt_path, ["ls-files", "-z"])
    if proc.returncode != 0 or not proc.stdout:
        return set()
    return {chunk.decode("utf-8", errors="replace").rstrip("/") for chunk in proc.stdout.split(b"\x00") if chunk}


def _collect_release_files(release_dir: Path) -> set[str]:
    """Collect all relative files in final_release_dir, bidirectionally excluding `.git`."""
    resolved = release_dir.resolve(strict=False)
    files: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(resolved, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in _SYNC_EXCLUDED_DIRS and d != ".git")
        cur = Path(dirpath)
        for fname in sorted(filenames):
            if fname == ".git":
                continue
            rel = (cur / fname).relative_to(resolved).as_posix()
            files.add(rel)
    return files


def _extract_pyproject_deps(raw_toml: str) -> tuple[object, object]:
    try:
        data = tomllib.loads(raw_toml)
    except tomllib.TOMLDecodeError:
        return None, None
    project = data.get("project", {})
    deps = project.get("dependencies", []) if isinstance(project, dict) else []
    dep_groups = data.get("dependency-groups", {})
    return deps, dep_groups


def _pyproject_deps_changed(merge_wt: Path, base_target_sha: str) -> bool:
    cur_path = merge_wt / "pyproject.toml"
    if not cur_path.is_file():
        return False
    base_proc = _run_git(merge_wt, ["show", f"{base_target_sha}:pyproject.toml"])
    if base_proc.returncode != 0:
        return True
    return _extract_pyproject_deps(base_proc.stdout) != _extract_pyproject_deps(cur_path.read_text(encoding="utf-8"))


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


def compute_git_diff_between_commits(
    wt_path: Path,
    old_sha: str,
    new_sha: str,
) -> tuple[list[str], str]:
    """Return (sorted_changed_relpaths, unified_diff_text) between two commits in wt_path."""
    resolved_wt = Path(wt_path).resolve(strict=False)
    names_p = _run_git(resolved_wt, ["diff", "--name-only", old_sha, new_sha])
    changed: list[str] = []
    if names_p.returncode == 0:
        changed = sorted(
            {
                ln.strip().replace("\\", "/")
                for ln in names_p.stdout.splitlines()
                if ln.strip()
            }
        )
    diff_p = _run_git(resolved_wt, ["diff", "-U3", old_sha, new_sha])
    diff_text = diff_p.stdout if diff_p.returncode == 0 else ""
    return changed, diff_text


def _run_merge_regression_tests(
    merge_wt: Path,
    *,
    regression_test_command: Sequence[str] | None,
    archived_tests_relpath: str | None = None,
) -> tuple[bool, str]:
    """Run regression tests inside linked merge worktree using external UV_PROJECT_ENVIRONMENT."""
    with tempfile.TemporaryDirectory(prefix="v0x-merge-reg-") as tmp_str:
        tmp_dir = Path(tmp_str)
        merge_venv = tmp_dir / "merge_venv"
        pytest_cache = tmp_dir / "pytest_cache"

        env = os.environ.copy()
        env.pop("VIRTUAL_ENV", None)
        env["UV_PROJECT_ENVIRONMENT"] = str(merge_venv)
        env["UV_LINK_MODE"] = "copy"
        prev_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{merge_wt}{os.pathsep}{prev_pp}" if prev_pp else str(merge_wt)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["V0X_IN_TEST_RUNNER"] = "1"
        env["TMPDIR"] = tmp_str
        env["TEMP"] = tmp_str
        env["TMP"] = tmp_str

        used_default_pytest = False
        if regression_test_command is not None:
            cmd = list(regression_test_command)
        elif (merge_wt / "pyproject.toml").is_file():
            sync_cmd = ["uv", "sync", "--no-install-project"]
            if (merge_wt / "uv.lock").is_file():
                sync_cmd.append("--frozen")
            if os.environ.get("UV_OFFLINE") == "1":
                sync_cmd.append("--offline")
            sync_proc = subprocess.run(
                sync_cmd,
                cwd=str(merge_wt),
                env=env,
                shell=False,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            if sync_proc.returncode != 0:
                return False, (sync_proc.stdout + "\n" + sync_proc.stderr).strip()[-2000:]
            venv_python = merge_venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            cmd = [
                str(venv_python),
                "-m",
                "pytest",
                "-q",
                "-o",
                "addopts=",
                "-o",
                f"cache_dir={pytest_cache}",
            ]
            used_default_pytest = True
        elif (merge_wt / "package.json").is_file():
            cmd = ["npm", "test"]
        elif (merge_wt / "go.mod").is_file():
            cmd = ["go", "test", "./..."]
        elif (merge_wt / "Cargo.toml").is_file():
            cmd = ["cargo", "test"]
        elif archived_tests_relpath and (merge_wt / archived_tests_relpath).is_dir():
            import sys as _sys

            arch_dir = merge_wt / archived_tests_relpath
            runner_script = arch_dir / "run_all.py"
            if runner_script.is_file():
                cmd = [_sys.executable, str(runner_script)]
            else:
                cmd = [
                    _sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "-o",
                    "addopts=",
                    "-o",
                    f"cache_dir={pytest_cache}",
                    archived_tests_relpath,
                ]
                used_default_pytest = True
        else:
            return True, ""

        proc = subprocess.run(
            cmd,
            cwd=str(merge_wt),
            env=env,
            shell=False,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        # Ensure linked worktree was NOT polluted with a local .venv/
        if (merge_wt / ".venv").exists():
            return False, "REGRESSION_POLLUTED_WORKTREE_WITH_VENV"
        if used_default_pytest and proc.returncode == 5:
            return True, ""
        if proc.returncode != 0:
            return False, (proc.stdout + "\n" + proc.stderr).strip()[-2000:]
        return True, ""


def release_merge_to_target(
    repo_root: Path,
    *,
    session_id: str,
    target_branch: str,
    base_target_sha: str,
    initial_pure_files: set[str],
    final_release_dir: Path,
    commit_message: str,
    run_regression_tests: bool = True,
    regression_test_command: Sequence[str] | None = None,
    archived_tests_relpath: str | None = None,
) -> ReleaseMergeResult:
    """Atomically integrate final release into target_branch via OS lock and three-set algebra.

    Three-set algebra:
      - Preserved untouched: T_base \\ (P_initial U R_final)
      - Deleted obsolete:    D_obsolete = (P_initial \\ R_final) & T_base
      - Synced final:        R_final (copied cleanly, excluding `.git`)
    """
    resolved_root = Path(repo_root).resolve(strict=False)
    resolved_final = Path(final_release_dir).resolve(strict=False)
    ensure_v0x_info_exclude(resolved_root)

    with _release_advisory_lock(resolved_root):
        handle = create_worktree(resolved_root, session_id, "release-merge", base_target_sha)
        try:
            t_base = _list_tracked_files(handle.path)
            r_final = _collect_release_files(resolved_final)
            p_initial = {p.replace("\\", "/") for p in initial_pure_files}

            # Step 1: Remove obsolete files D_obsolete = (P_initial \ R_final) ∩ T_base
            d_obsolete = sorted((p_initial - r_final) & t_base)
            for rel in d_obsolete:
                rm_p = _run_git(handle.path, ["rm", "-f", "--", rel])
                if rm_p.returncode != 0:
                    raise WorktreeError("GIT_RM_OBSOLETE_FAILED", rm_p.stderr.strip() or f"Failed git rm {rel}")

            # Step 2: Copy R_final into release-merge worktree
            synced = sorted(r_final)
            for rel in synced:
                src = resolved_final / rel
                dst = handle.path / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)

            # Step 3: Conditional `uv lock` only if pyproject.toml dependencies changed and uv.lock exists
            uv_lock_updated = False
            if (handle.path / "uv.lock").is_file() and _pyproject_deps_changed(handle.path, base_target_sha):
                lock_cmd = ["uv", "lock"]
                if os.environ.get("UV_OFFLINE") == "1":
                    lock_cmd.append("--offline")
                lock_env = os.environ.copy()
                lock_env.setdefault("UV_LINK_MODE", "copy")
                lock_p = subprocess.run(
                    lock_cmd,
                    cwd=str(handle.path),
                    env=lock_env,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                )
                if lock_p.returncode != 0:
                    return ReleaseMergeResult(
                        success=False,
                        deleted_obsolete_files=d_obsolete,
                        synced_files=synced,
                        regression_failed=True,
                        failure_log=f"uv lock failed: {lock_p.stderr.strip()}",
                    )
                uv_lock_updated = True

            # Step 4: Linked worktree zero-pollution regression tests
            if run_regression_tests:
                ok, fail_log = _run_merge_regression_tests(
                    handle.path,
                    regression_test_command=regression_test_command,
                    archived_tests_relpath=archived_tests_relpath,
                )
                if not ok:
                    return ReleaseMergeResult(
                        success=False,
                        deleted_obsolete_files=d_obsolete,
                        synced_files=synced,
                        uv_lock_updated=uv_lock_updated,
                        regression_failed=True,
                        failure_log=fail_log,
                    )

            # Step 5: Re-verify target branch and clean working tree inside OS lock before ff-only merge
            cur_branch = current_branch(resolved_root)
            if cur_branch != target_branch:
                raise WorktreeError(
                    "TARGET_BRANCH_DRIFT",
                    f"Main repository branch drifted from {target_branch!r} to {cur_branch!r}.",
                )
            if not is_working_tree_clean(resolved_root):
                raise WorktreeError(
                    "TARGET_BRANCH_DRIFT",
                    "Main repository working tree became dirty before release-merge.",
                )

            merged_sha = commit_worktree_changes(handle.path, commit_message)

            merge_p = _run_git(resolved_root, ["merge", "--ff-only", handle.branch])
            if merge_p.returncode != 0:
                raise WorktreeError(
                    "FF_ONLY_MERGE_FAILED",
                    merge_p.stderr.strip() or f"git merge --ff-only {handle.branch} failed",
                )

            return ReleaseMergeResult(
                success=True,
                merged_commit_sha=merged_sha,
                deleted_obsolete_files=d_obsolete,
                synced_files=synced,
                uv_lock_updated=uv_lock_updated,
                regression_failed=False,
            )
        finally:
            remove_worktree(resolved_root, handle.path, branch_name=handle.branch)
