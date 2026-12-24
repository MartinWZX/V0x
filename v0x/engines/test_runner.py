"""External OS-temp shell=False process-tree sandbox runner and 6-layer anti-fabrication verifier."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import uuid
from typing import Literal, Mapping, Sequence

from v0x.adapters.base import decode_and_normalize_source
from v0x.adapters.registry import AdapterRegistry
from v0x.adapters.treesitter_adapter import (
    TreeSitterAdapter,
    extract_call_target_name,
    iter_tree_nodes,
)
from v0x.core.schemas import (
    SandboxExecutionReceipt,
    TestTier,
    TierTestReport,
    _assert_safe_relpath,
    extract_base_symbol_name,
)
from v0x.infra.code_stripper import (
    INFRA_MANIFEST_GLOBS,
    PRUNED_DIR_NAMES,
    RUNTIME_STATIC_ASSET_GLOBS,
    matches_any_glob,
)

_MAX_EPHEMERAL_FILES = 10
_MAX_EPHEMERAL_TOTAL_BYTES = 512 * 1024
_MAX_OVERLAY_FULL_COPY_BYTES = 50 * 1024 * 1024
_EXCERPT_HEAD_BYTES = 32 * 1024
_EXCERPT_TAIL_BYTES = 32 * 1024

_SHELL_WRAPPERS: frozenset[str] = frozenset(
    {
        "sh",
        "bash",
        "dash",
        "zsh",
        "fish",
        "ksh",
        "csh",
        "tcsh",
        "cmd",
        "powershell",
        "pwsh",
        "env",
        "xargs",
        "nohup",
    }
)

_RUNNER_WRAPPERS: frozenset[str] = frozenset({"uv", "poetry", "npx", "pnpm", "yarn"})
_RUNNER_VALUE_FLAGS: frozenset[str] = frozenset(
    {"-p", "--python", "--with", "--directory", "--project", "--package", "-C", "--env-file", "--cwd"}
)

_PURE_IO_BUILTINS: frozenset[str] = frozenset(
    {
        "print",
        "println",
        "eprintln",
        "printf",
        "puts",
        "echo",
        "log",
        "write",
        "writeln",
        "exit",
        "quit",
        "sys.exit",
        "console.log",
        "console.info",
        "console.warn",
        "console.error",
        "fmt.print",
        "fmt.println",
        "fmt.printf",
        "println!",
        "print!",
        "eprintln!",
        "system.out.println",
        "system.out.print",
    }
)

_IMPORT_NODE_TYPES: frozenset[str] = frozenset(
    {
        "import_statement",
        "import_from_statement",
        "import_declaration",
        "use_declaration",
        "preproc_include",
    }
)

_CALL_NODE_TYPES: frozenset[str] = frozenset(
    {"call", "call_expression", "method_invocation", "macro_invocation"}
)

_RUNNER_SKIP_OUTPUT_RE = re.compile(
    r"(?:\b[1-9]\d*\s+(?:skipped|xfailed|xpassed)\b|\bSKIPPED\b|---\s+SKIP:|\b[1-9]\d*\s+ignored\b)"
)
_ZERO_TESTS_RE = re.compile(
    r"(?i)(?:collected\s+0\s+items|no\s+tests\s+ran|running\s+0\s+tests|\[no\s+test\s+files\]|0\s+tests?\s+executed)"
)
_SECRET_ENV_RE = re.compile(
    r"(?i)(?:_API_KEY$|_TOKEN$|_SECRET$|_PASSWORD$|^AWS_|^OPENAI_|^ANTHROPIC_|^GITHUB_|^GH_|^GOOGLE_API|^GEMINI_)"
)
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CROSS_FILE_RECV_RE = re.compile(r"::\(([^)]+)\)\.")


class SandboxError(RuntimeError):
    """Structured error raised on sandbox policy or security violations."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


def _normalize_exe_name(raw_exe: str) -> str:
    name = Path(raw_exe).name.lower()
    for ext in (".exe", ".bat", ".cmd"):
        if name.endswith(ext):
            name = name[: -len(ext)]
    return name


def scan_unquoted_shell_metachars(cmd_str: str) -> str | None:
    """Raw quote- and backslash-aware scan rejecting unquoted shell control operators."""
    in_single = False
    in_double = False
    escaped = False
    i = 0
    n = len(cmd_str)
    while i < n:
        ch = cmd_str[i]
        if escaped:
            escaped = False
            i += 1
            continue
        if in_single:
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "\\":
                escaped = True
            elif ch == '"':
                in_double = False
            elif ch == "`":
                return "`"
            elif ch == "$" and i + 1 < n and cmd_str[i + 1] == "(":
                return "$("
            i += 1
            continue
        # Outside quotes
        if ch == "\\":
            escaped = True
            i += 1
            continue
        if ch == "'":
            in_single = True
            i += 1
            continue
        if ch == '"':
            in_double = True
            i += 1
            continue
        if ch in (";", "|", ">", "<", "&", "`", "\n", "\r"):
            return repr(ch) if ch in ("\n", "\r") else ch
        if ch == "$" and i + 1 < n and cmd_str[i + 1] == "(":
            return "$("
        i += 1
    return None


def strip_runner_prefix(argv: Sequence[str]) -> list[str]:
    """Strip wrapper runner prefixes (uv/poetry/npx/pnpm/yarn + flags, consuming `--`)."""
    args = list(argv)
    while args:
        exe = _normalize_exe_name(args[0])
        if exe not in _RUNNER_WRAPPERS:
            break
        i = 1
        # Consume optional subcommand (e.g., `uv run`, `poetry run`, `pnpm exec`, `yarn exec`)
        if i < len(args) and args[i] in ("run", "exec"):
            i += 1
        while i < len(args):
            tok = args[i]
            if tok == "--":
                i += 1  # Consume `--` before breaking!
                break
            if tok in _RUNNER_VALUE_FLAGS:
                i += 2
                continue
            if tok.startswith("-"):
                # Flag with `=` value (e.g., `--python=3.12`) or boolean flag
                i += 1
                continue
            break
        args = args[i:]
    return args


def validate_and_parse_command(cmd_str: str, *, label: str = "command") -> list[str]:
    """Validate command via quote-aware metachar scan, shlex split, and shell wrapper blocklist."""
    if not cmd_str or not cmd_str.strip():
        raise SandboxError("EMPTY_COMMAND", f"{label} must not be empty.")
    bad_meta = scan_unquoted_shell_metachars(cmd_str)
    if bad_meta is not None:
        raise SandboxError(
            "SHELL_METACHAR_FORBIDDEN",
            f"{label} contains forbidden unquoted shell control operator: {bad_meta}",
        )
    try:
        argv = shlex.split(cmd_str, posix=True)
    except ValueError as exc:
        raise SandboxError("INVALID_COMMAND_SYNTAX", f"{label} failed shlex.split: {exc}") from exc
    if not argv:
        raise SandboxError("EMPTY_COMMAND", f"{label} resolved to empty argv.")

    for candidate in (argv, strip_runner_prefix(argv)):
        if not candidate:
            raise SandboxError("EMPTY_COMMAND", f"{label} has no executable after runner prefix.")
        exe = _normalize_exe_name(candidate[0])
        if exe in _SHELL_WRAPPERS:
            raise SandboxError(
                "SHELL_WRAPPER_FORBIDDEN",
                f"{label} uses forbidden shell wrapper {candidate[0]!r}.",
            )
    return argv


def extract_inline_snippets(argv: Sequence[str]) -> list[tuple[str, str]]:
    """Extract separated and glued inline code snippets after stripping runner prefixes."""
    stripped = strip_runner_prefix(argv)
    if not stripped:
        return []
    exe = _normalize_exe_name(stripped[0])
    snippets: list[tuple[str, str]] = []

    # Python inline `-c` / `-uc` / `-c<code>` / `-uc<code>` (never misclassifying `python -m pytest -c ...`)
    if exe.startswith(("python", "pypy")):
        i = 1
        while i < len(stripped):
            tok = stripped[i]
            if tok in ("-m", "--"):
                break
            if tok in ("-W", "-X", "--check-hash-based-pycs"):
                i += 2
                continue
            if tok.startswith("-") and not tok.startswith("--") and len(tok) >= 2:
                flags = tok[1:]
                if "c" in flags:
                    c_idx = flags.index("c")
                    glued = flags[c_idx + 1 :]
                    if glued:
                        snippets.append(("python", glued))
                    elif i + 1 < len(stripped):
                        snippets.append(("python", stripped[i + 1]))
                    break
                i += 1
                continue
            if tok.startswith("--"):
                i += 1
                continue
            # Script filename reached; stop scanning Python interpreter flags
            break

    # Node / Deno / Bun / TSX inline `-e` / `--eval` / `-p` / `--print` / `deno eval`
    elif exe in ("node", "nodejs", "deno", "bun", "tsx", "ts-node"):
        lang = "typescript" if exe in ("deno", "bun", "tsx", "ts-node") else "javascript"
        if exe == "deno" and len(stripped) >= 3 and stripped[1] == "eval":
            # Take last non-flag argument after `deno eval`
            for tok in reversed(stripped[2:]):
                if not tok.startswith("-"):
                    snippets.append((lang, tok))
                    break
            return snippets
        i = 1
        while i < len(stripped):
            tok = stripped[i]
            if tok == "--":
                break
            if tok.startswith("--eval="):
                snippets.append((lang, tok.split("=", 1)[1]))
            elif tok.startswith("--print="):
                snippets.append((lang, tok.split("=", 1)[1]))
            elif tok in ("-e", "--eval", "-p", "--print"):
                if i + 1 < len(stripped):
                    snippets.append((lang, stripped[i + 1]))
                    i += 2
                    continue
            elif tok.startswith("-e") and len(tok) > 2:
                snippets.append((lang, tok[2:]))
            elif tok.startswith("-p") and len(tok) > 2:
                snippets.append((lang, tok[2:]))
            i += 1

    return snippets


def _analyze_code_for_tokens_skips_and_invocations(
    code_bytes: bytes,
    filename: str,
    adapter: TreeSitterAdapter,
) -> tuple[list[str], set[str], bool]:
    """Return (skip_markers, full_tokens, has_real_invocation_or_import) for a test snippet/file."""
    norm = decode_and_normalize_source(code_bytes, filename)
    skips = adapter.detect_ast_skip_markers(norm, filename)
    stripped = adapter.strip_comments_and_docs(norm, filename)
    stripped_text = stripped.decode("utf-8", errors="replace")
    tokens = set(_IDENT_RE.findall(stripped_text))

    tree = adapter.parse_bytes(stripped, filename)
    has_real_inv_or_imp = False

    for node in iter_tree_nodes(tree.root_node):
        if node.type in _IMPORT_NODE_TYPES:
            has_real_inv_or_imp = True
            break
        if node.type in _CALL_NODE_TYPES:
            full_fn = extract_call_target_name(node, stripped)
            if not full_fn:
                continue
            low_full = full_fn.lower()
            low_simple = low_full.split(".")[-1].split("::")[-1].split("->")[-1]
            if low_full in _PURE_IO_BUILTINS or low_simple in _PURE_IO_BUILTINS:
                continue
            has_real_inv_or_imp = True
            break

    return skips, tokens, has_real_inv_or_imp


def _hash_dir_tree(directory: Path) -> str:
    h = hashlib.sha256()
    resolved = directory.resolve(strict=False)
    for dirpath, dirnames, filenames in os.walk(resolved, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        cur = Path(dirpath)
        for fname in sorted(filenames):
            if fname == ".git":
                continue
            fp = cur / fname
            rel = fp.relative_to(resolved).as_posix()
            h.update(rel.encode("utf-8"))
            h.update(b"\x00")
            if fp.is_file() and not fp.is_symlink():
                h.update(fp.read_bytes())
            h.update(b"\x00")
    return h.hexdigest()


def _copy_overlay_from_pure(pure_dir: Path, overlay_dir: Path) -> None:
    """Copy pure_dir into overlay_dir, bidirectionally excluding .git and symlinks (50 MB subset guard)."""
    resolved_pure = pure_dir.resolve(strict=False)
    overlay_dir.mkdir(parents=True, exist_ok=True)

    # First calculate total size
    all_files: list[tuple[str, Path, int]] = []
    total_bytes = 0
    for dirpath, dirnames, filenames in os.walk(resolved_pure, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in PRUNED_DIR_NAMES and d != ".git")
        cur = Path(dirpath)
        for fname in sorted(filenames):
            if fname == ".git":
                continue
            fp = cur / fname
            if fp.is_symlink() or not fp.is_file():
                continue
            rel = fp.relative_to(resolved_pure).as_posix()
            sz = fp.stat().st_size
            all_files.append((rel, fp, sz))
            total_bytes += sz

    subset_mode = total_bytes > _MAX_OVERLAY_FULL_COPY_BYTES
    for rel, fp, sz in all_files:
        if subset_mode:
            keep = (
                Path(rel).name == "__init__.py"
                or matches_any_glob(rel, INFRA_MANIFEST_GLOBS)
                or matches_any_glob(rel, RUNTIME_STATIC_ASSET_GLOBS)
                or sz <= 256 * 1024
            )
            if not keep:
                continue
        dst = overlay_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(fp, dst)


def _read_head_tail_excerpt(file_path: Path) -> tuple[str, int]:
    """Read head 32 KiB + tail 32 KiB safely without loading huge outputs into memory."""
    size = file_path.stat().st_size
    if size <= _EXCERPT_HEAD_BYTES + _EXCERPT_TAIL_BYTES:
        return file_path.read_bytes().decode("utf-8", errors="replace"), size
    with open(file_path, "rb") as fh:
        head = fh.read(_EXCERPT_HEAD_BYTES)
        fh.seek(size - _EXCERPT_TAIL_BYTES)
        tail = fh.read(_EXCERPT_TAIL_BYTES)
    omitted = size - len(head) - len(tail)
    text = (
        head.decode("utf-8", errors="replace")
        + f"\n... [{omitted} bytes omitted] ...\n"
        + tail.decode("utf-8", errors="replace")
    )
    return text, size


def _kill_process_tree(proc: subprocess.Popen[bytes]) -> None:
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                check=False,
            )
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass


def _run_subprocess_tree_isolated(
    argv: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    stdout_path: Path,
    stderr_path: Path,
    timeout_sec: int,
) -> tuple[int, bool]:
    with open(stdout_path, "wb") as out_fh, open(stderr_path, "wb") as err_fh:
        popen_kwargs: dict[str, object] = {
            "cwd": str(cwd),
            "env": env,
            "shell": False,
            "stdout": out_fh,
            "stderr": err_fh,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            popen_kwargs["start_new_session"] = True

        try:
            proc = subprocess.Popen(argv, **popen_kwargs)  # type: ignore[arg-type]
        except OSError as exc:
            raise SandboxError("COMMAND_EXEC_FAILED", f"Failed to execute {argv[0]!r}: {exc}") from exc
        try:
            rc = proc.wait(timeout=timeout_sec)
            return rc, False
        except subprocess.TimeoutExpired:
            _kill_process_tree(proc)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            return -9, True


def _build_isolated_env(
    overlay_dir: Path,
    sandbox_root: Path,
    *,
    venv_python: Path | None,
    profile: Literal["isolated", "live-e2e"] = "isolated",
) -> dict[str, str]:
    isolated_tmp = sandbox_root / "isolated_tmp"
    isolated_tmp.mkdir(parents=True, exist_ok=True)

    env: dict[str, str] = {}
    if profile == "live-e2e":
        # Live E2E profile preserves host proxy, PATH, HOME/XDG (for real external CLIs like agy),
        # while still dropping VIRTUAL_ENV so the sandbox venv wins deterministically.
        for k, v in os.environ.items():
            if k in ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT"):
                continue
            env[k] = v
        env["TMPDIR"] = str(isolated_tmp)
        env["TEMP"] = str(isolated_tmp)
        env["TMP"] = str(isolated_tmp)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["UV_LINK_MODE"] = "copy"
    else:
        isolated_home = sandbox_root / "isolated_home"
        isolated_home.mkdir(parents=True, exist_ok=True)
        for k, v in os.environ.items():
            if k in ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT", "SSH_AUTH_SOCK", "GIT_CONFIG_GLOBAL"):
                continue
            if _SECRET_ENV_RE.search(k):
                continue
            env[k] = v
        env["HOME"] = str(isolated_home)
        env["USERPROFILE"] = str(isolated_home)
        env["TMPDIR"] = str(isolated_tmp)
        env["TEMP"] = str(isolated_tmp)
        env["TMP"] = str(isolated_tmp)
        env["GIT_CEILING_DIRECTORIES"] = str(sandbox_root.parent)
        env["GIT_CONFIG_GLOBAL"] = str(isolated_home / ".gitconfig_empty")
        env["UV_OFFLINE"] = "1"
        env["PIP_NO_INDEX"] = "1"
        env["npm_config_offline"] = "true"
        env["GOPROXY"] = "off"
        env["CARGO_NET_OFFLINE"] = "true"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["UV_LINK_MODE"] = "copy"

    # Prepend overlay_dir (and overlay_dir/src if present) to PYTHONPATH so fresh code ALWAYS wins!
    pp_entries = [str(overlay_dir)]
    src_dir = overlay_dir / "src"
    if src_dir.is_dir():
        pp_entries.append(str(src_dir))
    if env.get("PYTHONPATH"):
        pp_entries.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(pp_entries)

    if venv_python is not None and venv_python.is_file():
        venv_bin = str(venv_python.parent)
        env["PATH"] = f"{venv_bin}{os.pathsep}{env.get('PATH', '')}"

    return env


def cleanup_session_sandbox(project_root: Path, session_id: str) -> None:
    """Remove the external OS-temp sandbox directory for a completed or aborted session."""
    resolved_project = Path(project_root).resolve(strict=False)
    repo_hash = hashlib.sha256(str(resolved_project).encode("utf-8")).hexdigest()[:12]
    sandbox_root = Path(tempfile.gettempdir()).resolve(strict=False) / "v0x-sandboxes" / repo_hash / session_id
    if sandbox_root.is_relative_to(resolved_project):
        return
    if sandbox_root.exists():
        shutil.rmtree(sandbox_root, ignore_errors=True)


def _copy_extra_overlay(extra_dir: Path, overlay_dir: Path) -> None:
    """Copy non-conflicting files (e.g., archived legacy tests) into sandbox overlay without overwriting pure code."""
    resolved_extra = Path(extra_dir).resolve(strict=False)
    if not resolved_extra.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(resolved_extra, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in PRUNED_DIR_NAMES and d != ".git")
        cur = Path(dirpath)
        for fname in sorted(filenames):
            if fname == ".git":
                continue
            fp = cur / fname
            if fp.is_symlink() or not fp.is_file():
                continue
            rel = fp.relative_to(resolved_extra).as_posix()
            dst = overlay_dir / rel
            if dst.exists():
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(fp, dst)


def run_sandbox_command(
    project_root: Path,
    pure_worktree_relpath: str,
    *,
    session_id: str = "adhoc",
    dispatch_id: str = "adhoc",
    command: str,
    ephemeral_test_files: Mapping[str, str] | None = None,
    build_command: str | None = None,
    timeout_sec: int = 60,
    registry: AdapterRegistry | None = None,
    profile: Literal["isolated", "live-e2e"] = "isolated",
    extra_overlay_dir: Path | None = None,
) -> SandboxExecutionReceipt:
    """Execute a verification command in an external OS-temp sandbox and emit an unforgeable receipt."""
    resolved_project = Path(project_root).resolve(strict=False)
    raw_ws_path = Path(pure_worktree_relpath)
    if raw_ws_path.is_absolute():
        pure_dir = raw_ws_path.resolve(strict=False)
        if pure_dir.is_relative_to(resolved_project):
            rel_cand = pure_dir.relative_to(resolved_project).as_posix()
            display_relpath = rel_cand if rel_cand and rel_cand != "." else pure_dir.name or "pure"
        else:
            display_relpath = pure_dir.name or "pure"
    else:
        try:
            _assert_safe_relpath(pure_worktree_relpath, "沙箱工作区")
        except ValueError as exc:
            raise SandboxError("INVALID_RELPATH", str(exc)) from exc
        pure_dir = (resolved_project / pure_worktree_relpath).resolve(strict=False)
        display_relpath = pure_worktree_relpath
    if not pure_dir.is_dir():
        raise SandboxError("PURE_WORKTREE_MISSING", f"Pure worktree does not exist: {pure_worktree_relpath}")

    # 1. Dual-track validation of build_command and command (quote-aware metachar scan + shell wrapper block)
    build_argv = validate_and_parse_command(build_command, label="build_command") if build_command else None
    cmd_argv = validate_and_parse_command(command, label="command")

    # 2. Validate ephemeral_test_files constraints
    eph_map = dict(ephemeral_test_files or {})
    if len(eph_map) > _MAX_EPHEMERAL_FILES:
        raise SandboxError(
            "TOO_MANY_EPHEMERAL_FILES",
            f"ephemeral_test_files exceeds limit ({len(eph_map)} > {_MAX_EPHEMERAL_FILES}).",
        )
    total_eph_bytes = 0
    eph_digest_h = hashlib.sha256()
    for rel, content in sorted(eph_map.items()):
        try:
            _assert_safe_relpath(rel, "临时测试文件")
        except ValueError as exc:
            raise SandboxError("INVALID_RELPATH", str(exc)) from exc
        if any(seg == ".git" for seg in rel.split("/")):
            raise SandboxError("EPHEMERAL_GIT_PATH_FORBIDDEN", f"Ephemeral file path cannot contain .git: {rel}")
        if (pure_dir / rel).exists():
            raise SandboxError(
                "EPHEMERAL_OVERWRITE_PURE_FORBIDDEN",
                f"Ephemeral test file cannot overwrite existing pure file: {rel}",
            )
        raw_b = content.encode("utf-8")
        total_eph_bytes += len(raw_b)
        eph_digest_h.update(rel.encode("utf-8") + b"\x00" + raw_b + b"\x00")
    if total_eph_bytes > _MAX_EPHEMERAL_TOTAL_BYTES:
        raise SandboxError(
            "EPHEMERAL_FILES_TOO_LARGE",
            f"ephemeral_test_files exceeds 512 KiB ({total_eph_bytes} bytes).",
        )

    # 3. External OS sandbox root (strictly outside project_root)
    repo_hash = hashlib.sha256(str(resolved_project).encode("utf-8")).hexdigest()[:12]
    sandbox_root = (Path(tempfile.gettempdir()).resolve(strict=False) / "v0x-sandboxes" / repo_hash / session_id)
    if sandbox_root.is_relative_to(resolved_project):
        raise SandboxError(
            "SANDBOX_INSIDE_REPO_FORBIDDEN",
            f"External sandbox root {sandbox_root} must be outside repository root.",
        )
    sandbox_root.mkdir(parents=True, exist_ok=True)

    reg = registry or AdapterRegistry(pure_dir)
    py_adapter = reg.get_by_language("python")
    venv_python: Path | None = None
    has_py_manifest = (pure_dir / "pyproject.toml").is_file() or any(
        p.is_file() and p.name.startswith("requirements") and p.name.endswith(".txt")
        for p in pure_dir.iterdir()
    )
    has_proj_venv = any(
        (resolved_project / d / ("Scripts/python.exe" if os.name == "nt" else "bin/python")).is_file()
        for d in (".venv", "venv")
    )
    if py_adapter is not None and (has_py_manifest or has_proj_venv):
        rt = py_adapter.prepare_sandbox_env(
            pure_dir,
            sandbox_root / "py_env",
            allow_network=(profile == "live-e2e"),
            project_root=resolved_project,
        )
        venv_python = rt.venv_python

    # Snapshot pure_dir hash before execution to guarantee zero tampering
    pure_hash_before = _hash_dir_tree(pure_dir)

    receipt_id = f"rcpt-{uuid.uuid4().hex[:12]}"
    run_dir = sandbox_root / "runs" / receipt_id
    overlay_dir = run_dir / "overlay"
    _copy_overlay_from_pure(pure_dir, overlay_dir)

    if extra_overlay_dir is not None:
        _copy_extra_overlay(extra_overlay_dir, overlay_dir)

    for rel, content in sorted(eph_map.items()):
        dst = overlay_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(content, encoding="utf-8", newline="\n")

    # 4. Static AST analysis of ephemeral files & separated/glued inline snippets
    detected_skips: list[str] = []
    referenced_tokens: set[str] = set()
    has_invocation_or_import = False

    for rel, content in sorted(eph_map.items()):
        raw_b = content.encode("utf-8")
        adp = reg.resolve_for_file(rel, raw_b)
        if adp is not None and isinstance(adp, TreeSitterAdapter):
            sk, toks, inv = _analyze_code_for_tokens_skips_and_invocations(raw_b, rel, adp)
            detected_skips.extend(sk)
            referenced_tokens.update(toks)
            has_invocation_or_import = has_invocation_or_import or inv
        else:
            referenced_tokens.update(_IDENT_RE.findall(content))

    for lang_id, snippet in extract_inline_snippets(cmd_argv):
        adp = reg.get_by_language(lang_id)
        if adp is not None and isinstance(adp, TreeSitterAdapter):
            sk, toks, inv = _analyze_code_for_tokens_skips_and_invocations(
                snippet.encode("utf-8"), f"<inline>.{lang_id}", adp
            )
            detected_skips.extend(sk)
            referenced_tokens.update(toks)
            has_invocation_or_import = has_invocation_or_import or inv
        else:
            referenced_tokens.update(_IDENT_RE.findall(snippet))

    # Also collect tokens from any existing overlay test/source files explicitly named in cmd_argv
    stripped_cmd = strip_runner_prefix(cmd_argv)
    for tok in stripped_cmd[1:]:
        if tok.startswith("-"):
            continue
        clean_p = tok.split("::", 1)[0]
        cand = overlay_dir / clean_p
        if cand.is_file() and clean_p not in eph_map:
            raw_b = cand.read_bytes()
            adp = reg.resolve_for_file(clean_p, raw_b)
            if adp is not None and isinstance(adp, TreeSitterAdapter):
                sk, toks, inv = _analyze_code_for_tokens_skips_and_invocations(raw_b, clean_p, adp)
                detected_skips.extend(sk)
                referenced_tokens.update(toks)
                has_invocation_or_import = has_invocation_or_import or inv

    # 5. Prepare execution environment and substitute python/pytest binary if venv_python available
    env = _build_isolated_env(overlay_dir, sandbox_root, venv_python=venv_python, profile=profile)

    def _resolve_py_argv(argv_in: list[str]) -> list[str]:
        out = list(argv_in)
        exe = _normalize_exe_name(out[0])
        if exe in ("python", "python3"):
            out[0] = str(venv_python) if (venv_python is not None and venv_python.is_file()) else sys.executable
        elif exe == "pytest" and venv_python is not None and venv_python.is_file():
            out = [str(venv_python), "-m", "pytest", *out[1:]]
        return out

    stdout_path = run_dir / "stdout.log"
    stderr_path = run_dir / "stderr.log"

    timed_out = False
    exit_code = 0

    if build_argv is not None:
        b_out = run_dir / "build_stdout.log"
        b_err = run_dir / "build_stderr.log"
        b_rc, b_to = _run_subprocess_tree_isolated(
            _resolve_py_argv(build_argv),
            cwd=overlay_dir,
            env=env,
            stdout_path=b_out,
            stderr_path=b_err,
            timeout_sec=timeout_sec,
        )
        if b_to or b_rc != 0:
            stdout_path = b_out
            stderr_path = b_err
            exit_code = b_rc
            timed_out = b_to
        else:
            exit_code, timed_out = _run_subprocess_tree_isolated(
                _resolve_py_argv(cmd_argv),
                cwd=overlay_dir,
                env=env,
                stdout_path=stdout_path,
                stderr_path=stderr_path,
                timeout_sec=timeout_sec,
            )
    else:
        exit_code, timed_out = _run_subprocess_tree_isolated(
            _resolve_py_argv(cmd_argv),
            cwd=overlay_dir,
            env=env,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
            timeout_sec=timeout_sec,
        )

    # 6. Verify pure_dir was NOT tampered with during execution
    pure_hash_after = _hash_dir_tree(pure_dir)
    if pure_hash_after != pure_hash_before:
        raise SandboxError(
            "SANDBOX_TAMPERED_PURE_WORKTREE",
            f"Read-only pure worktree {pure_worktree_relpath} was modified during sandbox run.",
        )

    stdout_excerpt, _ = _read_head_tail_excerpt(stdout_path)
    stderr_excerpt, _ = _read_head_tail_excerpt(stderr_path)

    # Compute full output SHA-256 streaming from log files
    sha = hashlib.sha256()
    for lp in (stdout_path, stderr_path):
        with open(lp, "rb") as fh:
            while chunk := fh.read(65536):
                sha.update(chunk)
        sha.update(b"\n")
    output_sha256 = sha.hexdigest()

    combined_excerpt = f"{stdout_excerpt}\n{stderr_excerpt}"
    if _RUNNER_SKIP_OUTPUT_RE.search(combined_excerpt):
        detected_skips.append("RUNNER_REPORTED_SKIP_OR_XFAIL")

    zero_tests_detected = bool(exit_code == 0 and _ZERO_TESTS_RE.search(combined_excerpt))

    return SandboxExecutionReceipt(
        receipt_id=receipt_id,
        session_id=session_id,
        dispatch_id=dispatch_id,
        worktree_relpath=display_relpath,
        build_command=build_command,
        command=command,
        ephemeral_files_count=len(eph_map),
        ephemeral_files_content_digest=eph_digest_h.hexdigest() if eph_map else "",
        referenced_target_tokens=sorted(referenced_tokens),
        has_invocation_or_import=has_invocation_or_import,
        detected_skip_markers=sorted(set(detected_skips)),
        zero_tests_executed_detected=zero_tests_detected,
        exit_code=exit_code,
        timed_out=timed_out,
        stdout_excerpt=stdout_excerpt,
        stderr_excerpt=stderr_excerpt,
        output_sha256=output_sha256,
    )


def _find_all_start_lines(combined: str, substring: str) -> set[int]:
    """Find all starting 0-based line indices where `substring` occurs in `combined`."""
    lines: set[int] = set()
    start = 0
    while True:
        pos = combined.find(substring, start)
        if pos == -1:
            break
        lines.add(combined.count("\n", 0, pos))
        start = pos + 1
    return lines


def _max_bipartite_matching(adj: list[list[int]]) -> int:
    """Kuhn's maximum bipartite matching: left nodes 0..len(adj)-1 -> right line numbers."""
    match_right: dict[int, int] = {}

    def _dfs(u: int, visited: set[int]) -> bool:
        for v in adj[u]:
            if v in visited:
                continue
            visited.add(v)
            if v not in match_right or _dfs(match_right[v], visited):
                match_right[v] = u
                return True
        return False

    matched = 0
    for u in range(len(adj)):
        if _dfs(u, set()):
            matched += 1
    return matched


def _expected_target_symbols(tier: TestTier, target_entity_id: str) -> set[str]:
    """Extract expected target symbol tokens (including T1 owner TypeName & cross-file `(<TypeName>).`)."""
    symbols: set[str] = set()
    if tier in (TestTier.T3_CROSS_MODULE, TestTier.T5_PROJECT_E2E):
        return symbols

    parts = target_entity_id.split("::")
    file_part = parts[0]
    stem = Path(file_part).stem
    if stem and stem != "__init__":
        symbols.add(stem)

    base_sym = extract_base_symbol_name(target_entity_id)
    if base_sym and base_sym != file_part:
        symbols.add(base_sym)

    if tier == TestTier.T1_FUNCTION:
        # Same-file class method: file.py::TypeName::method
        if len(parts) >= 3:
            owner_cls = parts[1].split(".")[-1]
            if owner_cls:
                symbols.add(owner_cls)
        # Cross-file receiver/impl method: file.go::(TypeName).Method
        m_recv = _CROSS_FILE_RECV_RE.search(target_entity_id)
        if m_recv:
            symbols.add(m_recv.group(1).strip())

    elif tier == TestTier.T2_TYPE_CONTAINER and len(parts) >= 2:
        symbols.add(parts[1].split(".")[-1])

    return {s for s in symbols if s}


def verify_tier_test_report(
    report: TierTestReport,
    receipts_by_id: Mapping[str, SandboxExecutionReceipt],
    *,
    session_id: str,
    dispatch_id: str,
) -> list[str]:
    """Six-layer mechanical anti-fabrication verification of TierTestReport against real receipts."""
    errors: list[str] = []

    # Group test cases by receipt_id for Layer 4 bipartite matching
    cases_by_receipt: dict[str, list[tuple[str, str]]] = {}
    used_receipts: dict[str, SandboxExecutionReceipt] = {}

    for tc in report.test_cases:
        rcpt = receipts_by_id.get(tc.sandbox_receipt_id)
        if rcpt is None or rcpt.session_id != session_id or rcpt.dispatch_id != dispatch_id:
            errors.append(f"UNKNOWN_OR_FOREIGN_RECEIPT: {tc.case_id} -> {tc.sandbox_receipt_id}")
            continue
        used_receipts[rcpt.receipt_id] = rcpt

        combined = f"{rcpt.stdout_excerpt}\n{rcpt.stderr_excerpt}"
        # Layer 1: Non-empty sandbox output
        if not combined.strip():
            errors.append(f"EMPTY_SANDBOX_OUTPUT: {rcpt.receipt_id}")

        # Layer 2: AST + runner zero skip / zero xfail
        if rcpt.detected_skip_markers:
            errors.append(
                f"SKIPPED_TEST_NOT_ALLOWED: {rcpt.receipt_id} markers={rcpt.detected_skip_markers}"
            )

        # Layer 3: Zero-tests-executed guard
        if rcpt.zero_tests_executed_detected:
            errors.append(f"ZERO_TESTS_EXECUTED_NOT_ALLOWED: {rcpt.receipt_id}")

        # Layer 5: Exit code & timeout consistency
        if tc.observed_exit_code != rcpt.exit_code:
            errors.append(
                f"OBSERVED_EXIT_CODE_MISMATCH: {tc.case_id} claimed {tc.observed_exit_code}, actual {rcpt.exit_code}"
            )
        if tc.passed and rcpt.timed_out:
            errors.append(f"TIMED_OUT_CANNOT_PASS: {tc.case_id} ({rcpt.receipt_id})")
        if tc.passed and ((rcpt.exit_code == 0) == tc.expects_nonzero_exit):
            errors.append(
                f"EXIT_CODE_EXPECTATION_MISMATCH: {tc.case_id} exit={rcpt.exit_code}, expects_nonzero={tc.expects_nonzero_exit}"
            )

        # Layer 6a: Mandatory real import or non-pure-IO invocation (blocks echo & python -c 'print("PASS")')
        if not rcpt.has_invocation_or_import:
            errors.append(f"NO_INVOCATION_OR_IMPORT: {rcpt.receipt_id} ({tc.case_id})")

        cases_by_receipt.setdefault(rcpt.receipt_id, []).append((tc.case_id, tc.verbatim_output_substring))

    # Layer 4: Anti-single-line-clone bipartite distinct starting line matching per receipt
    for rid, case_subs in cases_by_receipt.items():
        rcpt = used_receipts[rid]
        combined = f"{rcpt.stdout_excerpt}\n{rcpt.stderr_excerpt}"
        adj: list[list[int]] = []
        missing_sub = False
        for case_id, sub in case_subs:
            start_lines = sorted(_find_all_start_lines(combined, sub))
            if not start_lines:
                errors.append(f"VERBATIM_OUTPUT_NOT_FOUND: {case_id} substring {sub!r} not in receipt {rid}")
                missing_sub = True
            adj.append(start_lines)
        if not missing_sub and len(case_subs) > 1:
            if _max_bipartite_matching(adj) < len(case_subs):
                errors.append(
                    f"SINGLE_LINE_CLONE_DETECTED: {len(case_subs)} test cases share insufficient distinct output lines in {rid}"
                )

    # Layer 6b: Unconditional target symbol intersection across full (untruncated) token set
    expected_syms = _expected_target_symbols(report.tier, report.target_entity_id)
    if expected_syms and used_receipts:
        all_tokens: set[str] = set()
        for rcpt in used_receipts.values():
            all_tokens.update(rcpt.referenced_target_tokens)
        if not (all_tokens & expected_syms):
            errors.append(
                f"TARGET_SYMBOL_NOT_REFERENCED: none of {sorted(expected_syms)} found in receipt tokens"
            )

    return errors
