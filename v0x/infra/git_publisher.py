"""Cross-language atomic idempotent Git publisher with Hook 5 privacy gate."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
from typing import Sequence

import yaml

from v0x.core.schemas import MilestonePublishRecord, PrivacyScanReport
from v0x.infra.privacy_scanner import (
    sanitize_remote_url,
    scan_repository_privacy,
    scan_staged_index,
)

_PYTEST_PASSED_RE = re.compile(r"(\d+)\s+passed")


class PublishError(RuntimeError):
    """Structured error raised when any publishing or privacy gate blocks release."""

    def __init__(self, code: str, message: str, *, report: PrivacyScanReport | None = None) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.report = report


def _run_git(
    repo_root: Path,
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
        name_check = subprocess.run(
            ["git", "config", "--get", "user.name"],
            cwd=str(repo_root),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        email_check = subprocess.run(
            ["git", "config", "--get", "user.email"],
            cwd=str(repo_root),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if name_check.returncode != 0 or not name_check.stdout.strip():
            cmd.extend(["-c", "user.name=v0x-bot"])
        if email_check.returncode != 0 or not email_check.stdout.strip():
            cmd.extend(["-c", "user.email=v0x-bot@users.noreply.github.com"])
    for key, val in extra_c:
        cmd.extend(["-c", f"{key}={val}"])
    cmd.extend(args)
    return subprocess.run(
        cmd,
        cwd=str(repo_root),
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _list_untracked_non_ignored(repo_root: Path) -> set[str]:
    proc = subprocess.run(
        ["git", "-c", "core.quotepath=false", "ls-files", "--others", "--exclude-standard", "-z"],
        cwd=str(repo_root),
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout:
        return set()
    return {
        chunk.decode("utf-8", errors="replace").rstrip("/")
        for chunk in proc.stdout.split(b"\x00")
        if chunk
    }


def _has_head_commit(repo_root: Path) -> bool:
    proc = _run_git(repo_root, ["rev-parse", "--verify", "--quiet", "HEAD"])
    return proc.returncode == 0


def _resolve_test_command(
    repo_root: Path,
    explicit_test_command: Sequence[str] | str | None,
    pytest_cache_dir: Path,
) -> list[str] | None:
    if explicit_test_command is not None:
        if isinstance(explicit_test_command, str):
            parts = shlex.split(explicit_test_command)
            return parts if parts else None
        return list(explicit_test_command) if explicit_test_command else None

    publish_cfg = repo_root / ".v0x-publish.yaml"
    if publish_cfg.is_file():
        raw_cfg = yaml.safe_load(publish_cfg.read_text(encoding="utf-8")) or {}
        if isinstance(raw_cfg, dict) and raw_cfg.get("test_command"):
            cfg_cmd = raw_cfg["test_command"]
            if isinstance(cfg_cmd, str):
                return shlex.split(cfg_cmd)
            if isinstance(cfg_cmd, list):
                return [str(x) for x in cfg_cmd]

    if (repo_root / "pyproject.toml").is_file():
        cmd = ["uv", "run"]
        if (repo_root / "uv.lock").is_file():
            cmd.append("--frozen")
        if os.environ.get("UV_OFFLINE") == "1":
            cmd.append("--offline")
            if (repo_root / ".venv").is_dir():
                cmd.append("--no-sync")
        cmd.extend(["pytest", "-q", "-o", "addopts=", "-o", f"cache_dir={pytest_cache_dir}"])
        return cmd

    if (repo_root / "package.json").is_file():
        return ["npm", "test"]
    if (repo_root / "go.mod").is_file():
        return ["go", "test", "./..."]
    if (repo_root / "Cargo.toml").is_file():
        return ["cargo", "test"]
    if (repo_root / "pom.xml").is_file():
        return ["mvn", "test"]
    if (repo_root / "build.gradle").is_file() or (repo_root / "build.gradle.kts").is_file():
        return ["gradle", "test"]
    return None


def _run_verification_tests(
    repo_root: Path,
    explicit_test_command: Sequence[str] | str | None,
) -> int:
    # Recursion guard: avoid spawning recursive pytest inside an active test runner
    if os.environ.get("V0X_IN_TEST_RUNNER") == "1" or os.environ.get("PYTEST_CURRENT_TEST"):
        return 0

    before_untracked = _list_untracked_non_ignored(repo_root)

    with tempfile.TemporaryDirectory(prefix="v0x-pub-test-") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        pytest_cache_dir = tmp_dir / "pytest_cache"
        cmd = _resolve_test_command(repo_root, explicit_test_command, pytest_cache_dir)
        if not cmd:
            return 0

        env = os.environ.copy()
        env.pop("VIRTUAL_ENV", None)
        env.pop("UV_PROJECT_ENVIRONMENT", None)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["TMPDIR"] = tmp_dir_str
        env["TEMP"] = tmp_dir_str
        env["TMP"] = tmp_dir_str
        env["V0X_IN_TEST_RUNNER"] = "1"
        env.setdefault("UV_LINK_MODE", "copy")

        proc = subprocess.run(
            cmd,
            cwd=str(repo_root),
            env=env,
            shell=False,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if proc.returncode != 0:
            detail = (proc.stdout + "\n" + proc.stderr).strip()[-1000:]
            raise PublishError(
                "TESTS_FAILED",
                f"Test command {cmd!r} failed with exit code {proc.returncode}: {detail}",
            )

        after_untracked = _list_untracked_non_ignored(repo_root)
        new_junk = sorted(after_untracked - before_untracked)
        if new_junk:
            raise PublishError(
                "TEST_POLLUTED_WORKTREE",
                f"Tests left untracked files in repository: {new_junk}",
            )

        combined = f"{proc.stdout}\n{proc.stderr}"
        m = _PYTEST_PASSED_RE.search(combined)
        if m:
            return int(m.group(1))
        return 1


def _has_staged_changes(repo_root: Path, has_head: bool) -> bool:
    if has_head:
        proc = _run_git(repo_root, ["diff", "--cached", "--quiet"])
        return proc.returncode == 1
    proc = subprocess.run(
        ["git", "-c", "core.quotepath=false", "ls-files", "-s", "-z"],
        cwd=str(repo_root),
        capture_output=True,
        check=False,
    )
    return proc.returncode == 0 and bool(proc.stdout)


def _rollback_staging(repo_root: Path, has_head: bool) -> None:
    if has_head:
        _run_git(repo_root, ["reset", "--quiet"])
    else:
        _run_git(repo_root, ["rm", "--cached", "-r", "--quiet", "."])


def publish_milestone(
    repo_root: Path,
    *,
    milestone_id: str,
    tag_name: str,
    commit_message: str,
    summary: str,
    test_command: Sequence[str] | str | None = None,
    dry_run: bool = False,
) -> PrivacyScanReport | MilestonePublishRecord:
    """Run Hook 5 privacy gate, verification tests, idempotent commit/tag, and safe push."""
    resolved_root = Path(repo_root).resolve(strict=False)
    extra_texts = [
        ("<commit_message>", commit_message),
        ("<tag_name>", tag_name),
        ("<summary>", summary),
    ]

    if dry_run:
        return scan_repository_privacy(resolved_root, extra_texts=extra_texts)

    # 1. Verify non-detached HEAD and origin remote
    branch_proc = _run_git(resolved_root, ["symbolic-ref", "--quiet", "--short", "HEAD"])
    target_branch = branch_proc.stdout.strip()
    if branch_proc.returncode != 0 or not target_branch:
        raise PublishError(
            "DETACHED_HEAD_NOT_ALLOWED",
            "Cannot publish from detached HEAD; checkout a target branch first.",
        )

    origin_proc = _run_git(resolved_root, ["remote", "get-url", "origin"])
    raw_origin_url = origin_proc.stdout.strip()
    if origin_proc.returncode != 0 or not raw_origin_url:
        raise PublishError(
            "MISSING_ORIGIN_REMOTE",
            "Git remote 'origin' is not configured.",
        )

    try:
        sanitized_url = sanitize_remote_url(raw_origin_url)
    except ValueError as exc:
        raise PublishError("INVALID_REMOTE_URL", str(exc)) from exc

    # 2. Pre-test privacy gate across Git publishable set + metadata
    pre_report = scan_repository_privacy(resolved_root, extra_texts=extra_texts)
    if not pre_report.passed:
        raise PublishError(
            "PRIVACY_SCAN_FAILED",
            f"Privacy scan found {len(pre_report.violations)} violation(s) before publishing.",
            report=pre_report,
        )

    # 3. Cross-language tests with untracked snapshot & recursion guard
    tests_passed_count = _run_verification_tests(resolved_root, test_command)

    # 4. Stage changes without -f
    add_proc = _run_git(resolved_root, ["add", "-A"])
    if add_proc.returncode != 0:
        raise PublishError("GIT_ADD_FAILED", add_proc.stderr.strip() or "git add -A failed")

    # 5. Full staged index privacy verification and idempotent commit
    has_head = _has_head_commit(resolved_root)
    has_staged = _has_staged_changes(resolved_root, has_head)

    if has_staged:
        staged_report = scan_staged_index(resolved_root, extra_texts=extra_texts)
        if not staged_report.passed:
            _rollback_staging(resolved_root, has_head)
            raise PublishError(
                "STAGED_PRIVACY_SCAN_FAILED",
                f"Staged index privacy scan found {len(staged_report.violations)} violation(s); staging rolled back.",
                report=staged_report,
            )
        commit_proc = _run_git(
            resolved_root,
            ["commit", "-m", commit_message],
            extra_c=[("commit.gpgsign", "false")],
            include_identity_fallback=True,
        )
        if commit_proc.returncode != 0:
            raise PublishError(
                "GIT_COMMIT_FAILED",
                commit_proc.stderr.strip() or commit_proc.stdout.strip() or "git commit failed",
            )
    else:
        if not has_head:
            raise PublishError("NOTHING_TO_COMMIT", "Repository has no commits and no staged files.")
        staged_report = scan_staged_index(resolved_root, extra_texts=extra_texts)
        if not staged_report.passed:
            raise PublishError(
                "STAGED_PRIVACY_SCAN_FAILED",
                f"Index privacy scan found {len(staged_report.violations)} violation(s).",
                report=staged_report,
            )

    # 6. Resolve HEAD SHA & create semantic tag idempotently
    sha_proc = _run_git(resolved_root, ["rev-parse", "HEAD"])
    if sha_proc.returncode != 0 or not sha_proc.stdout.strip():
        raise PublishError("GIT_REV_PARSE_FAILED", "Failed to determine HEAD commit SHA.")
    commit_sha = sha_proc.stdout.strip()

    tag_ref = f"refs/tags/{tag_name}"
    tag_check = _run_git(resolved_root, ["rev-parse", "--verify", "--quiet", tag_ref])
    if tag_check.returncode == 0:
        tag_target = _run_git(resolved_root, ["rev-list", "-n", "1", tag_ref]).stdout.strip()
        if tag_target != commit_sha:
            raise PublishError(
                "TAG_CONFLICT",
                f"Tag {tag_name!r} already exists pointing to {tag_target}, not {commit_sha}.",
            )
    else:
        tag_proc = _run_git(
            resolved_root,
            ["tag", "-a", tag_name, "-m", summary],
            extra_c=[("tag.gpgsign", "false")],
            include_identity_fallback=True,
        )
        if tag_proc.returncode != 0:
            raise PublishError(
                "GIT_TAG_FAILED",
                tag_proc.stderr.strip() or f"Failed to create tag {tag_name!r}",
            )

    # 7. Push current target branch with -u and single tag refspec only
    push_branch = _run_git(resolved_root, ["push", "-u", "origin", target_branch])
    if push_branch.returncode != 0:
        raise PublishError(
            "GIT_PUSH_BRANCH_FAILED",
            push_branch.stderr.strip() or f"Failed to push branch {target_branch!r}",
        )

    push_tag = _run_git(resolved_root, ["push", "origin", tag_ref])
    if push_tag.returncode != 0:
        raise PublishError(
            "GIT_PUSH_TAG_FAILED",
            push_tag.stderr.strip() or f"Failed to push tag {tag_ref!r}",
        )

    return MilestonePublishRecord(
        milestone_id=milestone_id,
        tag_name=tag_name,
        commit_sha=commit_sha,
        remote_repo_url=sanitized_url,
        tests_passed_count=tests_passed_count,
        privacy_scan_passed=True,
        pii_and_local_path_scrubbed=True,
        summary=summary,
    )
