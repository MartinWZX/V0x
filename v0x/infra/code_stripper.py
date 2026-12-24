"""Lossless pure-code stripper with dual-layer allowlists and deterministic POSIX ** globbing."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import re
from typing import Any, Sequence

from v0x.adapters.base import ByteEdit, apply_byte_edits, decode_and_normalize_source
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
    "pytest.ini",
    "tox.ini",
    "config.yaml",
    "config.yml",
    "**/config.yaml",
    "**/config.yml",
    ".env.example",
    ".env.sample",
    ".env.template",
    "run.sh",
    "scripts/*.sh",
    ".v0x-adapters.yaml",
    ".v0x-publish.yaml",
    "**/.v0x-adapters.yaml",
    "**/pyproject.toml",
    "**/package.json",
    "**/go.mod",
    "**/Cargo.toml",
)

RUNTIME_STATIC_ASSET_GLOBS: tuple[str, ...] = (
    "v0x/skill/**",
    "v0x/integrations/manifests/**",
    "v0x/templates/**",
)

RUNTIME_CONTRACT_GLOBS: tuple[str, ...] = (
    "**/*.proto",
    "**/*.graphql",
    "**/*.gql",
    "**/*.sql",
    "**/openapi*.yaml",
    "**/openapi*.yml",
    "**/openapi*.json",
    "**/swagger*.yaml",
    "**/swagger*.json",
    "**/*.avsc",
    "**/schema.prisma",
    "**/routes*.yaml",
    "**/routes*.json",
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
    norm = pattern.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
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
    archived_test_files: list[str] = field(default_factory=list)
    functional_assets_hash: str = ""
    pure_tree_hash: str = ""
    detected_stubs: list[str] = field(default_factory=list)
    removed_dead_code: list[str] = field(default_factory=list)


_STUB_BODY_TOKENS: frozenset[str] = frozenset({"", "pass", "..."})
_STUB_CALL_PATTERNS: tuple[str, ...] = (
    "raise NotImplementedError",
    "todo!()",
    "unimplemented!()",
    'panic("not implemented")',
    "UnsupportedOperationException",
)


def _is_stub_function_body(body_text: str) -> bool:
    """Return True if a concrete function/method body is clearly an unimplemented stub/placeholder."""
    lines = [ln.strip() for ln in body_text.splitlines() if ln.strip()]
    if not lines:
        return True
    # Strip enclosing braces for brace-delimited languages
    if len(lines) >= 2 and lines[0] == "{" and lines[-1] == "}":
        inner = [ln.strip() for ln in lines[1:-1] if ln.strip()]
    elif len(lines) == 1 and lines[0] in ("{}", "{ }"):
        inner = []
    else:
        inner = lines
    if not inner:
        return True
    joined = "\n".join(inner).strip()
    if joined in _STUB_BODY_TOKENS:
        return True
    if len(inner) == 1 and any(pat in inner[0] for pat in _STUB_CALL_PATTERNS):
        return True
    return False


def detect_stub_entities(
    pure_dir: Path,
    ast_index: object,
    *,
    registry: AdapterRegistry | None = None,
) -> list[str]:
    """Deterministically detect pure stub/unimplemented concrete functions & methods."""
    resolved_pure = Path(pure_dir).resolve(strict=False)
    reg = registry or AdapterRegistry(resolved_pure)
    stubs: list[str] = []
    entities = getattr(ast_index, "entities", {})
    byte_spans = getattr(ast_index, "stripped_byte_spans", {})

    for eid, ent in sorted(entities.items()):
        if ent.entity_type != "function" or ent.is_abstract_or_interface:
            continue
        if ent.owner_type_id:
            owner_ent = entities.get(ent.owner_type_id)
            if owner_ent is not None and owner_ent.is_abstract_or_interface:
                continue
        span = byte_spans.get(eid)
        if span is None:
            continue
        fp = resolved_pure / ent.file_path
        if not fp.is_file():
            continue
        raw = fp.read_bytes()
        adapter = reg.resolve_for_file(ent.file_path, raw)
        if adapter is None or not hasattr(adapter, "parse_bytes"):
            continue
        tree = adapter.parse_bytes(raw, ent.file_path)  # type: ignore[attr-defined]
        target = tree.root_node.descendant_for_byte_range(span[0], span[1])
        if target is None:
            continue
        while (
            target.parent is not None
            and target.parent.start_byte == span[0]
            and target.parent.end_byte == span[1]
        ):
            target = target.parent
        body = target.child_by_field_name("body")
        if body is None:
            continue
        body_text = raw[body.start_byte : body.end_byte].decode("utf-8", errors="replace").strip()
        if _is_stub_function_body(body_text):
            stubs.append(eid)
    return stubs


def prune_unreachable_private_dead_code(
    pure_dir: Path,
    ast_index: object,
    *,
    entry_entity_ids: set[str] | None = None,
    registry: AdapterRegistry | None = None,
) -> list[str]:
    """Prune unreachable non-dunder non-decorated private functions with per-file syntax rollback."""
    from collections import deque

    resolved_pure = Path(pure_dir).resolve(strict=False)
    reg = registry or AdapterRegistry(resolved_pure)
    entities = getattr(ast_index, "entities", {})
    edges = getattr(ast_index, "conservative_static_edges", {})
    byte_spans = getattr(ast_index, "stripped_byte_spans", {})

    seeds = {
        eid
        for eid, ent in entities.items()
        if ent.entity_type == "function" and (ent.visibility == "public" or ent.owner_type_id is not None)
    }
    if entry_entity_ids:
        seeds |= set(entry_entity_ids)

    reachable: set[str] = set(seeds)
    queue: deque[str] = deque(sorted(seeds))
    while queue:
        cur = queue.popleft()
        for callee in sorted(edges.get(cur, set())):
            if callee not in reachable:
                reachable.add(callee)
                queue.append(callee)

    # Cache decoded source texts of all stripped source files for conservative whole-word ref guard
    all_file_texts: dict[str, str] = {}
    source_files = getattr(ast_index, "source_files", None)
    if source_files:
        for srel in source_files:
            sfp = resolved_pure / srel
            if sfp.is_file():
                all_file_texts[srel] = sfp.read_text(encoding="utf-8", errors="replace")

    dead_by_file: dict[str, list[tuple[str, tuple[int, int]]]] = {}
    for eid, ent in sorted(entities.items()):
        if ent.entity_type != "function" or ent.visibility != "private":
            continue
        if eid in reachable:
            continue
        sym = eid.split("::")[-1]
        # Preserve dunder / magic hooks and method members
        if ent.owner_type_id is not None or (sym.startswith("__") and sym.endswith("__")):
            continue
        span = byte_spans.get(eid)
        if span is None:
            continue
        fp = resolved_pure / ent.file_path
        if not fp.is_file():
            continue
        orig_bytes = fp.read_bytes()
        # Preserve decorated private functions (callbacks, handlers, validators, etc.)
        if orig_bytes[span[0] : span[1]].lstrip().startswith(b"@"):
            continue
        # Preserve private functions referenced anywhere outside their own definition span
        # (protects module-level calls, callbacks, dispatch tables, and cross-file private imports)
        base_sym = sym.split("[", 1)[0].split("#", 1)[0]
        if base_sym:
            word_re = re.compile(rf"\b{re.escape(base_sym)}\b")
            outside_self = (
                orig_bytes[: span[0]] + b"\n" + orig_bytes[span[1] :]
            ).decode("utf-8", errors="replace")
            if word_re.search(outside_self):
                continue
            if any(
                srel != ent.file_path and word_re.search(txt)
                for srel, txt in all_file_texts.items()
            ):
                continue
        dead_by_file.setdefault(ent.file_path, []).append((eid, span))

    removed: list[str] = []
    for rel, items in sorted(dead_by_file.items()):
        fp = resolved_pure / rel
        if not fp.is_file():
            continue
        orig_bytes = fp.read_bytes()
        adapter = reg.resolve_for_file(rel, orig_bytes)
        if adapter is None:
            continue
        edits = [ByteEdit(s, e, b"") for _eid, (s, e) in items]
        new_bytes = apply_byte_edits(orig_bytes, edits)
        fp.write_bytes(new_bytes)
        syn = adapter.check_syntax(resolved_pure, [rel])
        if not syn.passed:
            fp.write_bytes(orig_bytes)
            continue
        removed.extend(eid for eid, _span in items)
    return sorted(removed)


def detect_workspace_entry_state(
    source_root: Path,
    *,
    registry: AdapterRegistry | None = None,
    extra_test_dirs: Sequence[str] = ("tests_v0x",),
) -> dict[str, Any]:
    """Read-only workspace probe determining Entry A (greenfield) vs Entry B (brownfield)."""
    resolved_src = Path(source_root).resolve(strict=False)
    reg = registry or AdapterRegistry(resolved_src)
    test_dir_set = {d.strip().strip("/").replace("\\", "/") for d in extra_test_dirs if d.strip()}

    source_files: list[str] = []
    bundled_test_files: list[str] = []
    doc_files: list[str] = []
    languages: set[str] = set()

    for dirpath, dirnames, filenames in os.walk(resolved_src, followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames if d not in PRUNED_DIR_NAMES and d != ".git" and d not in test_dir_set
        )
        cur_dir = Path(dirpath)
        for fname in sorted(filenames):
            if fname == ".git":
                continue
            full_path = cur_dir / fname
            if full_path.is_symlink() or not full_path.is_file():
                continue
            rel = full_path.relative_to(resolved_src).as_posix()
            raw_bytes = full_path.read_bytes()
            adapter = reg.resolve_for_file(rel, raw_bytes)
            if adapter is None:
                if Path(rel).suffix.lower() in (".md", ".txt") and len(doc_files) < 20:
                    doc_files.append(rel)
                continue
            if adapter.is_bundled_test_file(rel, raw_bytes):
                bundled_test_files.append(rel)
                continue
            source_files.append(rel)
            languages.add(adapter.language_id)

    source_files.sort()
    bundled_test_files.sort()
    doc_files.sort()
    return {
        "ok": True,
        "recommended_entry": "brownfield" if source_files else "greenfield",
        "has_git": (resolved_src / ".git").exists(),
        "source_files_count": len(source_files),
        "source_files": source_files,
        "bundled_test_files_count": len(bundled_test_files),
        "doc_files": doc_files,
        "detected_languages": sorted(languages),
    }


def strip_workspace_to_pure(
    source_root: Path,
    dest_pure_dir: Path,
    *,
    registry: AdapterRegistry | None = None,
    extra_static_assets: Sequence[str] = (),
    extra_infra_globs: Sequence[str] = (),
    prune_dead_private: bool = False,
    detect_stubs: bool = False,
    extra_test_dirs: Sequence[str] = ("tests_v0x",),
    archive_tests_dir: Path | None = None,
) -> StripResult:
    """Strip comments, docs, and bundled tests from source_root into dest_pure_dir."""
    resolved_src = Path(source_root).resolve(strict=False)
    resolved_dst = Path(dest_pure_dir).resolve(strict=False)
    resolved_archive = Path(archive_tests_dir).resolve(strict=False) if archive_tests_dir is not None else None
    reg = registry or AdapterRegistry(resolved_src)

    infra_globs = tuple(INFRA_MANIFEST_GLOBS) + tuple(extra_infra_globs)
    static_globs = tuple(RUNTIME_STATIC_ASSET_GLOBS) + tuple(RUNTIME_CONTRACT_GLOBS)
    explicit_assets = {p.replace("\\", "/") for p in extra_static_assets if p.strip()}
    test_dir_set = {d.strip().strip("/").replace("\\", "/") for d in extra_test_dirs if d.strip()}

    resolved_dst.mkdir(parents=True, exist_ok=True)
    if resolved_archive is not None:
        resolved_archive.mkdir(parents=True, exist_ok=True)

    source_files: list[str] = []
    infra_files: list[str] = []
    static_files: list[str] = []
    dropped_files: list[str] = []
    archived_test_files: list[str] = []

    for dirpath, dirnames, filenames in os.walk(resolved_src, followlinks=False):
        # Bidirectionally prune .git, build/cache dirs, and archived test dirs from BOTH dirnames and filenames
        dirnames[:] = sorted(
            d for d in dirnames if d not in PRUNED_DIR_NAMES and d != ".git" and d not in test_dir_set
        )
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
                if resolved_archive is not None:
                    arch_path = resolved_archive / rel
                    arch_path.parent.mkdir(parents=True, exist_ok=True)
                    arch_path.write_bytes(raw_bytes)
                    archived_test_files.append(rel)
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
    archived_test_files.sort()

    # Remove stale files left over from previous strips in dest_pure_dir
    if resolved_dst != resolved_src and not resolved_src.is_relative_to(resolved_dst):
        written_rels = set(source_files) | set(infra_files) | set(static_files)
        for dirpath, dirnames, filenames in os.walk(resolved_dst, topdown=False, followlinks=False):
            if ".git" in dirnames:
                dirnames.remove(".git")
            cur_dst = Path(dirpath)
            if cur_dst.name == ".git" or ".git" in cur_dst.relative_to(resolved_dst).parts:
                continue
            for fname in filenames:
                if fname == ".git":
                    continue
                fp = cur_dst / fname
                rel = fp.relative_to(resolved_dst).as_posix()
                if rel not in written_rels:
                    fp.unlink(missing_ok=True)
            if cur_dst != resolved_dst:
                try:
                    cur_dst.rmdir()
                except OSError:
                    pass

    detected_stubs: list[str] = []
    removed_dead_code: list[str] = []
    if (prune_dead_private or detect_stubs) and source_files:
        from v0x.infra.ast_indexer import index_repository_ast

        ast_idx = index_repository_ast(resolved_dst, registry=reg, explicit_files=source_files)
        if prune_dead_private:
            removed_dead_code = prune_unreachable_private_dead_code(resolved_dst, ast_idx, registry=reg)
            if removed_dead_code:
                ast_idx = index_repository_ast(resolved_dst, registry=reg, explicit_files=source_files)
        if detect_stubs:
            detected_stubs = detect_stub_entities(resolved_dst, ast_idx, registry=reg)

    functional_assets_hash = _hash_file_set(resolved_dst, static_files)
    pure_tree_hash = _hash_file_set(resolved_dst, source_files + infra_files + static_files)

    return StripResult(
        pure_dir=resolved_dst,
        source_files=source_files,
        infra_manifest_files=infra_files,
        static_asset_files=static_files,
        dropped_files=dropped_files,
        archived_test_files=archived_test_files,
        functional_assets_hash=functional_assets_hash,
        pure_tree_hash=pure_tree_hash,
        detected_stubs=detected_stubs,
        removed_dead_code=removed_dead_code,
    )
