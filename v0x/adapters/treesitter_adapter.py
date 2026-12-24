"""Base Tree-sitter>=0.23,<0.26 direct-traversal adapter implementation."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Iterable, Sequence

from tree_sitter import Node, Parser, Tree

from v0x.adapters.base import (
    ByteEdit,
    LanguageAdapter,
    NonUTF8SourceError,
    SandboxRuntimeInfo,
    SyntaxCheckResult,
    apply_byte_edits,
    decode_and_normalize_source,
)


def extract_call_target_name(node: Node, source_bytes: bytes) -> str:
    """Extract normalized callee/macro target name across Tree-sitter grammars."""
    if node.type == "method_invocation":
        name_n = node.child_by_field_name("name")
        if name_n is None:
            return ""
        method_name = source_bytes[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace").strip()
        obj_n = node.child_by_field_name("object")
        if obj_n is not None:
            obj_name = source_bytes[obj_n.start_byte : obj_n.end_byte].decode("utf-8", errors="replace").strip()
            if obj_name:
                return f"{obj_name}.{method_name}"
        return method_name

    if node.type == "macro_invocation":
        macro_n = node.child_by_field_name("macro") or (node.named_children[0] if node.named_children else None)
        if macro_n is None:
            return ""
        macro_txt = source_bytes[macro_n.start_byte : macro_n.end_byte].decode("utf-8", errors="replace").strip()
        if not macro_txt:
            return ""
        return macro_txt if macro_txt.endswith("!") else f"{macro_txt}!"

    fn_node = node.child_by_field_name("function") or (node.named_children[0] if node.named_children else None)
    if fn_node is None:
        return ""
    return source_bytes[fn_node.start_byte : fn_node.end_byte].decode("utf-8", errors="replace").strip()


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
            raw_name = extract_call_target_name(sub, source_bytes)
            if not raw_name:
                continue
            simple = raw_name.split(".")[-1].split("::")[-1].split("->")[-1].strip()
            for candidate in (raw_name, simple):
                if candidate and candidate not in seen_set:
                    seen_set.add(candidate)
                    seen.append(candidate)
        return seen

    def extract_local_variables_in_span(
        self,
        source_bytes: bytes,
        start_byte: int,
        end_byte: int,
        file_relpath: str = "",
    ) -> list[tuple[str, int]]:
        """Extract first-seen local variable declarations (name, 1-based line) inside a function span."""
        normalized = decode_and_normalize_source(source_bytes, file_relpath or "<source>")
        tree = self.parse_bytes(normalized, file_relpath)
        target = tree.root_node.descendant_for_byte_range(start_byte, end_byte)
        if target is None:
            return []
        while (
            target.parent is not None
            and target.parent.start_byte == start_byte
            and target.parent.end_byte == end_byte
        ):
            target = target.parent

        body = target.child_by_field_name("body") or target
        nested_scope_types = frozenset(
            {
                "function_definition",
                "async_function_definition",
                "function_declaration",
                "method_definition",
                "method_declaration",
                "class_definition",
                "class_declaration",
                "arrow_function",
                "function_expression",
                "lambda",
                "closure_expression",
                "func_literal",
            }
        )

        def _text(node: Node) -> str:
            return normalized[node.start_byte : node.end_byte].decode("utf-8", errors="replace").strip()

        def _collect_identifiers(node: Node | None, out: list[tuple[str, int]]) -> None:
            if node is None:
                return
            if node.type == "identifier":
                out.append((_text(node), node.start_point.row + 1))
            elif node.type in ("expression_list", "pattern_list", "tuple_pattern", "list_pattern"):
                for ch in node.named_children:
                    _collect_identifiers(ch, out)
            elif node.type == "pointer_declarator":
                _collect_identifiers(node.child_by_field_name("declarator"), out)

        raw_vars: list[tuple[str, int]] = []
        stack: list[Node] = list(reversed(body.children))
        while stack:
            node = stack.pop()
            if node.type in nested_scope_types and node != target:
                continue
            nt = node.type
            if nt in ("assignment", "annotated_assignment", "short_var_declaration"):
                left = node.child_by_field_name("left")
                _collect_identifiers(left, raw_vars)
            elif nt == "named_expression":
                _collect_identifiers(node.child_by_field_name("name"), raw_vars)
            elif nt == "for_statement":
                _collect_identifiers(node.child_by_field_name("left"), raw_vars)
            elif nt in ("variable_declarator", "var_spec"):
                _collect_identifiers(node.child_by_field_name("name"), raw_vars)
            elif nt == "let_declaration":
                _collect_identifiers(node.child_by_field_name("pattern"), raw_vars)
            elif nt == "init_declarator":
                _collect_identifiers(node.child_by_field_name("declarator"), raw_vars)
            if node.child_count:
                stack.extend(reversed(node.children))

        seen: set[str] = set()
        deduped: list[tuple[str, int]] = []
        for name, line_no in raw_vars:
            if not name or name == "_" or not name.replace("_", "a").replace("$", "a").isalnum():
                continue
            if name in seen:
                continue
            seen.add(name)
            deduped.append((name, line_no))
        return deduped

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
