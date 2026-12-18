"""Lossless pure-code stripper with dual-layer allowlists and deterministic POSIX ** globbing."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import re
from typing import Sequence

from v0x.adapters.base import decode_and_normalize_source
from v0x.adapters.registry import AdapterRegistry

INFRA_MANIFEST_GLOBS: tuple[str, ...] = (
    "pyproject.toml",
    "uv.lock",
    "requirements*.txt",
    "setup.py",
    "setup.cfg",
    "package.json",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "tsconfig*.json",
    "go.mod",
    "go.sum",
    "Cargo.toml",
    "Cargo.lock",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "settings.gradle*",
    "CMakeLists.txt",
    "Makefile",
    "meson.build",
    ".v0x-adapters.yaml",
    ".v0x-publish.yaml",
    "**/.v0x-adapters.yaml",
    "**/pyproject.toml",
    "**/package.json",
    "**/go.mod",
    "**/Cargo.toml",
)

RUNTIME_STATIC_ASSET_GLOBS: tuple[str, ...] = (
    "v0x/prompts/templates/**",
    "v0x/integrations/manifests/**",
    "v0x/templates/**",
)

PRUNED_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".git",
        ".v0x",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "dist",
        "build",
        "target",
        ".tox",
        ".nox",
    }
)


class StripError(RuntimeError):
    """Raised when stripping encounters an unsafe symlink or invalid source file."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Compile a POSIX glob pattern with deterministic recursive `**` support (Python 3.11+)."""
    norm = pattern.replace("\\", "/").lstrip("./")
    i = 0
    n = len(norm)
    out: list[str] = ["^"]
    while i < n:
        ch = norm[i]
        if ch == "*":
            if i + 1 < n and norm[i + 1] == "*":
                # Consume **
                if i + 2 < n and norm[i + 2] == "/":
                    out.append("(?:.+/)?")
                    i += 3
                else:
                    out.append(".*")
                    i += 2
            else:
                out.append("[^/]*")
                i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        elif ch == "[":
            j = i + 1
            if j < n and norm[j] in ("!", "^"):
                j += 1
            if j < n and norm[j] == "]":
                j += 1
            while j < n and norm[j] != "]":
                j += 1
            if j >= n:
                out.append(re.escape("["))
                i += 1
            else:
                inner = norm[i + 1 : j]
                if inner.startswith("!"):
                    inner = "^" + inner[1:]
                out.append(f"[{inner}]")
                i = j + 1
        else:
            out.append(re.escape(ch))
            i += 1
    out.append("$")
    return re.compile("".join(out))


_GLOB_CACHE: dict[str, re.Pattern[str]] = {}


def match_posix_glob(relpath: str, pattern: str) -> bool:
    """Deterministically match a POSIX relative path against a glob pattern with `**`."""
    compiled = _GLOB_CACHE.get(pattern)
    if compiled is None:
        compiled = _glob_to_regex(pattern)
        _GLOB_CACHE[pattern] = compiled
    return bool(compiled.match(relpath.replace("\\", "/")))


def matches_any_glob(relpath: str, globs: Sequence[str]) -> bool:
    return any(match_posix_glob(relpath, g) for g in globs)


def _normalize_asset_bytes(raw: bytes) -> bytes:
    if b"\x00" in raw[:8192]:
        return raw
    try:
        return decode_and_normalize_source(raw, "<asset>")
    except ValueError:
        return raw


def _hash_file_set(base_dir: Path, relpaths: Sequence[str]) -> str:
    h = hashlib.sha256()
    for rel in sorted(relpaths):
        fp = base_dir / rel
        if fp.is_file():
            h.update(rel.encode("utf-8"))
            h.update(b"\x00")
            h.update(fp.read_bytes())
            h.update(b"\x00")
    return h.hexdigest()


@dataclass
class StripResult:
    """Summary of stripped pure workspace contents and deterministic hashes."""

    pure_dir: Path
    source_files: list[str] = field(default_factory=list)
    infra_manifest_files: list[str] = field(default_factory=list)
    static_asset_files: list[str] = field(default_factory=list)
    dropped_files: list[str] = field(default_factory=list)
    functional_assets_hash: str = ""
    pure_tree_hash: str = ""


def strip_workspace_to_pure(
    source_root: Path,
    dest_pure_dir: Path,
    *,
    registry: AdapterRegistry | None = None,
    extra_static_assets: Sequence[str] = (),
    extra_infra_globs: Sequence[str] = (),
) -> StripResult:
    """Strip comments, docs, and bundled tests from source_root into dest_pure_dir."""
    resolved_src = Path(source_root).resolve(strict=False)
    resolved_dst = Path(dest_pure_dir).resolve(strict=False)
    reg = registry or AdapterRegistry(resolved_src)

    infra_globs = tuple(INFRA_MANIFEST_GLOBS) + tuple(extra_infra_globs)
    static_globs = tuple(RUNTIME_STATIC_ASSET_GLOBS)
    explicit_assets = {p.replace("\\", "/") for p in extra_static_assets if p.strip()}

    resolved_dst.mkdir(parents=True, exist_ok=True)

    source_files: list[str] = []
    infra_files: list[str] = []
    static_files: list[str] = []
    dropped_files: list[str] = []

    for dirpath, dirnames, filenames in os.walk(resolved_src, followlinks=False):
        # Bidirectionally prune .git and build/cache dirs from BOTH dirnames and filenames
        dirnames[:] = sorted(d for d in dirnames if d not in PRUNED_DIR_NAMES and d != ".git")
        cur_dir = Path(dirpath)

        for fname in sorted(filenames):
            if fname == ".git":
                continue
            full_path = cur_dir / fname
            rel = full_path.relative_to(resolved_src).as_posix()

            # Check symlink safety
            if full_path.is_symlink():
                target = os.readlink(full_path)
                if os.path.isabs(target):
                    raise StripError("UNSAFE_SYMLINK_IN_SOURCE", f"Absolute symlink forbidden: {rel}")
                resolved_target = (full_path.parent / target).resolve(strict=False)
                if not resolved_target.is_relative_to(resolved_src):
                    raise StripError("UNSAFE_SYMLINK_IN_SOURCE", f"Escaping symlink forbidden: {rel}")
                # Do not materialize symlinks into pure copy; read target bytes if regular file
                if not resolved_target.is_file():
                    dropped_files.append(rel)
                    continue
                raw_bytes = resolved_target.read_bytes()
            else:
                raw_bytes = full_path.read_bytes()

            # Layer 1 & 2 allowlists strictly take precedence over doc/test stripping!
            if rel in explicit_assets or matches_any_glob(rel, static_globs):
                norm_bytes = _normalize_asset_bytes(raw_bytes)
                out_path = resolved_dst / rel
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(norm_bytes)
                static_files.append(rel)
                continue

            if matches_any_glob(rel, infra_globs):
                norm_bytes = _normalize_asset_bytes(raw_bytes)
                out_path = resolved_dst / rel
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(norm_bytes)
                infra_files.append(rel)
                continue

            adapter = reg.resolve_for_file(rel, raw_bytes)
            if adapter is None:
                # Non-source, non-allowlisted docs/assets are dropped
                dropped_files.append(rel)
                continue

            if adapter.is_bundled_test_file(rel, raw_bytes):
                dropped_files.append(rel)
                continue

            stripped = adapter.strip_comments_and_docs(raw_bytes, rel)
            out_path = resolved_dst / rel
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(stripped)
            source_files.append(rel)

    source_files.sort()
    infra_files.sort()
    static_files.sort()
    dropped_files.sort()

    functional_assets_hash = _hash_file_set(resolved_dst, static_files)
    pure_tree_hash = _hash_file_set(resolved_dst, source_files + infra_files + static_files)

    return StripResult(
        pure_dir=resolved_dst,
        source_files=source_files,
        infra_manifest_files=infra_files,
        static_asset_files=static_files,
        dropped_files=dropped_files,
        functional_assets_hash=functional_assets_hash,
        pure_tree_hash=pure_tree_hash,
    )
