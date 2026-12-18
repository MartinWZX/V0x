"""Base Tree-sitter>=0.23,<0.26 direct-traversal adapter implementation."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Iterable, Sequence

from tree_sitter import Language, Node, Parser, Tree

from v0x.adapters.base import (
    ByteEdit,
    ExtractedEntity,
    LanguageAdapter,
    ModulePreambleInfo,
    NonUTF8SourceError,
    SandboxRuntimeInfo,
    SyntaxCheckResult,
    TypeFieldsInfo,
    apply_byte_edits,
    decode_and_normalize_source,
)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical_node_cst(node: Node, source_bytes: bytes, *, skip_comment_types: frozenset[str]) -> str:
    """Compute position-independent operator-preserving canonical CST representation."""
    if node.type in skip_comment_types:
        return ""
    if node.child_count == 0:
        tok = source_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace").strip()
        return f"({node.type}:{tok})"
    parts: list[str] = []
    for child in node.children:
        if child.type in skip_comment_types:
            continue
        rendered = canonical_node_cst(child, source_bytes, skip_comment_types=skip_comment_types)
        if rendered:
            parts.append(rendered)
    return f"({node.type} {' '.join(parts)})"


def canonical_node_hash(node: Node, source_bytes: bytes, *, skip_comment_types: frozenset[str]) -> str:
    return sha256_text(canonical_node_cst(node, source_bytes, skip_comment_types=skip_comment_types))


def iter_tree_nodes(root: Node) -> Iterable[Node]:
    """Iterative pre-order DFS traversal safe against deep AST recursion."""
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        if node.child_count:
            stack.extend(reversed(node.children))


def hash_manifest_files(worktree_path: Path, filenames: Sequence[str]) -> str:
    h = hashlib.sha256()
    for name in sorted(filenames):
        fp = worktree_path / name
        if fp.is_file():
            h.update(name.encode("utf-8"))
            h.update(b"\x00")
            h.update(fp.read_bytes())
            h.update(b"\x00")
    return h.hexdigest()


class TreeSitterAdapter(LanguageAdapter):
    """Shared Tree-sitter direct-traversal base adapter for all 8 built-in languages."""

    comment_node_types: frozenset[str] = frozenset({"comment"})
    manifest_filenames: tuple[str, ...] = ()

    def make_parser(self, file_relpath: str = "") -> Parser:
        return Parser(self.get_language_for_file(file_relpath))

    def parse_bytes(self, source_bytes: bytes, file_relpath: str = "") -> Tree:
        parser = self.make_parser(file_relpath)
        return parser.parse(source_bytes)

    def _is_preserved_directive_comment(self, text: str, node: Node) -> bool:
        """Override in subclasses to keep compiler/type/encoding directives."""
        return False

    def _comment_replacement(self, raw_comment: bytes) -> bytes:
        """Replace comment preserving line breaks or single space to prevent token pasting."""
        nl_count = raw_comment.count(b"\n")
        if nl_count > 0:
            return b"\n" * nl_count
        return b" "

    def _extra_strip_edits(self, root: Node, source_bytes: bytes, file_relpath: str) -> list[ByteEdit]:
        """Hook for language-specific stripping (e.g. Python docstrings)."""
        return []

    def strip_comments_and_docs(self, source_bytes: bytes, file_relpath: str = "") -> bytes:
        normalized = decode_and_normalize_source(source_bytes, file_relpath or "<source>")
        tree = self.parse_bytes(normalized, file_relpath)
        edits: list[ByteEdit] = list(self._extra_strip_edits(tree.root_node, normalized, file_relpath))

        for node in iter_tree_nodes(tree.root_node):
            if node.type in self.comment_node_types:
                raw = normalized[node.start_byte : node.end_byte]
                text = raw.decode("utf-8", errors="replace")
                if self._is_preserved_directive_comment(text, node):
                    continue
                edits.append(ByteEdit(node.start_byte, node.end_byte, self._comment_replacement(raw)))

        return apply_byte_edits(normalized, edits)

    def _extra_syntax_checks(self, file_relpath: str, normalized_bytes: bytes) -> list[str]:
        return []

    def check_syntax(self, worktree_path: Path, file_relpaths: Sequence[str]) -> SyntaxCheckResult:
        errors: list[str] = []
        for rel in file_relpaths:
            fp = worktree_path / rel
            if not fp.is_file():
                errors.append(f"{rel}: file not found")
                continue
            try:
                normalized = decode_and_normalize_source(fp.read_bytes(), rel)
            except NonUTF8SourceError as exc:
                errors.append(str(exc))
                continue
            tree = self.parse_bytes(normalized, rel)
            for node in iter_tree_nodes(tree.root_node):
                if node.type == "ERROR" or node.is_missing:
                    line = node.start_point.row + 1
                    col = node.start_point.column + 1
                    kind = "MISSING" if node.is_missing else "ERROR"
                    errors.append(f"{rel}:{line}:{col}: tree-sitter syntax {kind} ({node.type})")
                    break
            errors.extend(self._extra_syntax_checks(rel, normalized))
        return SyntaxCheckResult(passed=len(errors) == 0, errors=errors)

    def _collect_call_names(self, node: Node, source_bytes: bytes, call_node_types: frozenset[str]) -> list[str]:
        seen: list[str] = []
        seen_set: set[str] = set()
        for sub in iter_tree_nodes(node):
            if sub.type not in call_node_types:
                continue
            fn_node = sub.child_by_field_name("function") or (sub.named_children[0] if sub.named_children else None)
            if fn_node is None:
                continue
            raw_name = source_bytes[fn_node.start_byte : fn_node.end_byte].decode("utf-8", errors="replace").strip()
            if not raw_name:
                continue
            simple = raw_name.split(".")[-1].split("::")[-1].split("->")[-1].strip()
            for candidate in (raw_name, simple):
                if candidate and candidate not in seen_set:
                    seen_set.add(candidate)
                    seen.append(candidate)
        return seen

    def _disambiguate_entity_id(self, base_id: str, counts: dict[str, int]) -> str:
        c = counts.get(base_id, 0) + 1
        counts[base_id] = c
        return base_id if c == 1 else f"{base_id}#{c}"

    def prepare_sandbox_env(self, worktree_path: Path, external_sandbox_dir: Path) -> SandboxRuntimeInfo:
        external_sandbox_dir.mkdir(parents=True, exist_ok=True)
        deps_hash = hash_manifest_files(worktree_path, self.manifest_filenames)
        return SandboxRuntimeInfo(
            language=self.language_id,
            sandbox_dir=external_sandbox_dir,
            deps_manifest_hash=deps_hash,
            venv_python=None,
            env_overrides={},
            available_test_runners=self.default_test_command(worktree_path),
        )
