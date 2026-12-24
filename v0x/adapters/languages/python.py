"""Python Tree-sitter language adapter with 3-branch docstring stripping and venv isolation."""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess

from tree_sitter import Language, Node
import tree_sitter_python

from v0x.adapters.base import (
    ByteEdit,
    ExtractedEntity,
    ModulePreambleInfo,
    SandboxRuntimeInfo,
    TypeFieldsInfo,
    decode_and_normalize_source,
)
from v0x.adapters.treesitter_adapter import (
    TreeSitterAdapter,
    canonical_node_hash,
    hash_manifest_files,
    iter_tree_nodes,
    sha256_text,
)

_ENCODING_COMMENT_RE = re.compile(r"coding[:=]\s*([-\w.]+)")
_TRAILING_SEMICOLON_RE = re.compile(rb"[ \t]*;+[ \t]*")
_PY_LANGUAGE = Language(tree_sitter_python.language())


def _effective_children(node: Node) -> list[Node]:
    """Return named non-comment children (tree-sitter-python marks comments as is_named=True)."""
    return [c for c in node.children if c.is_named and c.type != "comment"]


def _is_plain_string(node: Node, source_bytes: bytes) -> bool:
    if node.type != "string":
        return False
    for child in node.children:
        if child.type == "interpolation":
            return False
        if child.type == "string_start":
            prefix = source_bytes[child.start_byte : child.end_byte].decode("utf-8", errors="replace")
            if any(ch in prefix for ch in ("f", "F", "b", "B")):
                return False
    return True


def _is_plain_docstring_expr(expr: Node, source_bytes: bytes) -> bool:
    cur = expr
    while cur.type == "parenthesized_expression":
        inner = _effective_children(cur)
        if len(inner) != 1:
            return False
        cur = inner[0]
    if cur.type == "string":
        return _is_plain_string(cur, source_bytes)
    if cur.type == "concatenated_string":
        parts = _effective_children(cur)
        return bool(parts) and all(_is_plain_string(part, source_bytes) for part in parts)
    return False


def _py_visibility(name: str) -> str:
    if name.startswith("_") and not (name.startswith("__") and name.endswith("__")):
        return "private"
    return "public"


def _decorator_texts(decorated_node: Node, source_bytes: bytes) -> list[str]:
    out: list[str] = []
    for child in decorated_node.children:
        if child.type == "decorator":
            txt = source_bytes[child.start_byte : child.end_byte].decode("utf-8", errors="replace").strip()
            out.append(txt)
    return out


class PythonAdapter(TreeSitterAdapter):
    """Canonical Python adapter using tree-sitter-python."""

    language_id = "python"
    file_extensions = (".py",)
    comment_node_types = frozenset({"comment"})
    manifest_filenames = (
        "pyproject.toml",
        "uv.lock",
        "requirements.txt",
        "requirements-dev.txt",
        "requirements_dev.txt",
        "setup.cfg",
        "setup.py",
    )

    def get_language_for_file(self, file_relpath: str) -> Language:
        return _PY_LANGUAGE

    def _is_preserved_directive_comment(self, text: str, node: Node) -> bool:
        row = node.start_point.row
        if row == 0 and text.startswith("#!"):
            return True
        if row <= 1 and _ENCODING_COMMENT_RE.search(text):
            return True
        return False

    def _extra_strip_edits(self, root: Node, source_bytes: bytes, file_relpath: str) -> list[ByteEdit]:
        edits: list[ByteEdit] = []

        def _process_body(body: Node, is_module: bool) -> None:
            stmts = _effective_children(body)
            if not stmts:
                return
            first = stmts[0]
            if first.type == "expression_statement":
                exprs = _effective_children(first)
                if len(exprs) == 1 and _is_plain_docstring_expr(exprs[0], source_bytes):
                    doc_start = first.start_byte
                    doc_end = first.end_byte
                    semi_m = _TRAILING_SEMICOLON_RE.match(source_bytes, doc_end)
                    swallowed_semi = semi_m is not None
                    span_end = semi_m.end() if semi_m is not None else doc_end
                    raw_doc = source_bytes[doc_start:doc_end]

                    if is_module:
                        # Branch A: module root NEVER inserts pass
                        repl = b"" if swallowed_semi else (b"\n" * raw_doc.count(b"\n"))
                        edits.append(ByteEdit(doc_start, span_end, repl))
                    elif len(stmts) == 1:
                        # Branch B: class/func with no subsequent effective statements -> pass
                        edits.append(ByteEdit(doc_start, span_end, b"pass"))
                    else:
                        # Branch C: subsequent effective statement exists
                        # If semicolon swallowed, MUST replace with b"" (zero newlines) to preserve indentation
                        repl = b"" if swallowed_semi else (b"\n" * raw_doc.count(b"\n"))
                        edits.append(ByteEdit(doc_start, span_end, repl))

            for stmt in stmts:
                _visit_stmt(stmt)

        def _visit_stmt(node: Node) -> None:
            target = node
            if target.type == "decorated_definition":
                defn = target.child_by_field_name("definition")
                if defn is not None:
                    target = defn
            if target.type in ("class_definition", "function_definition"):
                body = target.child_by_field_name("body")
                if body is not None:
                    _process_body(body, is_module=False)
                return
            for child in _effective_children(target):
                if child.type in (
                    "class_definition",
                    "function_definition",
                    "decorated_definition",
                    "if_statement",
                    "elif_clause",
                    "else_clause",
                    "try_statement",
                    "except_clause",
                    "finally_clause",
                    "with_statement",
                    "for_statement",
                    "while_statement",
                    "match_statement",
                    "case_clause",
                    "block",
                ):
                    _visit_stmt(child)

        _process_body(root, is_module=True)
        return edits

    def _extra_syntax_checks(self, file_relpath: str, normalized_bytes: bytes) -> list[str]:
        try:
            compile(normalized_bytes, file_relpath, "exec")
        except SyntaxError as exc:
            return [f"{file_relpath}:{exc.lineno or 1}:{exc.offset or 1}: python SyntaxError: {exc.msg}"]
        return []

    def is_bundled_test_file(self, file_relpath: str, source_bytes: bytes) -> bool:
        norm = file_relpath.replace("\\", "/")
        parts = norm.split("/")
        base = parts[-1]

        if any(seg in ("tests", "test") for seg in parts[:-1]):
            return True
        if base == "conftest.py" or base.endswith("_test.py"):
            return True
        if base.startswith("test_") and base.endswith(".py"):
            try:
                normalized = decode_and_normalize_source(source_bytes, file_relpath)
            except ValueError:
                return False
            tree = self.parse_bytes(normalized, file_relpath)
            has_test_import = False
            has_test_def_or_case = False
            for node in iter_tree_nodes(tree.root_node):
                if node.type in ("import_statement", "import_from_statement"):
                    txt = normalized[node.start_byte : node.end_byte].decode("utf-8", errors="replace")
                    if re.search(r"\b(?:pytest|unittest)\b", txt):
                        has_test_import = True
                elif node.type == "function_definition":
                    name_n = node.child_by_field_name("name")
                    if name_n is not None:
                        nm = normalized[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace")
                        if nm.startswith("test_"):
                            has_test_def_or_case = True
                elif node.type == "class_definition":
                    sc = node.child_by_field_name("superclasses")
                    if sc is not None:
                        sc_txt = normalized[sc.start_byte : sc.end_byte].decode("utf-8", errors="replace")
                        if "TestCase" in sc_txt:
                            has_test_def_or_case = True
            return has_test_import and has_test_def_or_case
        return False

    def detect_ast_skip_markers(self, source_bytes: bytes, file_relpath: str = "") -> list[str]:
        normalized = decode_and_normalize_source(source_bytes, file_relpath or "<python>")
        tree = self.parse_bytes(normalized, file_relpath)
        markers: list[str] = []
        seen: set[str] = set()

        def _add(m: str) -> None:
            if m not in seen:
                seen.add(m)
                markers.append(m)

        for node in iter_tree_nodes(tree.root_node):
            if node.type == "decorator":
                txt = normalized[node.start_byte : node.end_byte].decode("utf-8", errors="replace").strip()
                if re.search(
                    r"@(?:pytest\.mark\.(?:skip|skipif|xfail)|unittest\.(?:skip|skipIf|skipUnless|expectedFailure))\b",
                    txt,
                ):
                    _add(txt.split("(", 1)[0])
            elif node.type == "call":
                fn_node = node.child_by_field_name("function")
                if fn_node is not None:
                    fn_txt = normalized[fn_node.start_byte : fn_node.end_byte].decode("utf-8", errors="replace").strip()
                    if fn_txt in ("pytest.skip", "pytest.xfail") or fn_txt.endswith(".skipTest") or fn_txt == "skipTest":
                        _add(fn_txt)
        return markers

    def _extract_method_receiver_fields(
        self,
        func_node: Node,
        source_bytes: bytes,
        all_owner_fields: list[str],
    ) -> list[str]:
        params = func_node.child_by_field_name("parameters")
        receiver: str | None = None
        if params is not None:
            for ch in _effective_children(params):
                if ch.type == "identifier":
                    receiver = source_bytes[ch.start_byte : ch.end_byte].decode("utf-8", errors="replace")
                    break
                if ch.type in ("typed_parameter", "default_parameter", "typed_default_parameter"):
                    for sub in _effective_children(ch):
                        if sub.type == "identifier":
                            receiver = source_bytes[sub.start_byte : sub.end_byte].decode("utf-8", errors="replace")
                            break
                    if receiver:
                        break
        if not receiver:
            return []

        body = func_node.child_by_field_name("body")
        if body is None:
            return []

        found: set[str] = set()
        dynamic_access = False
        for sub in iter_tree_nodes(body):
            if sub.type == "attribute":
                obj = sub.child_by_field_name("object")
                attr = sub.child_by_field_name("attribute")
                if obj is not None and attr is not None:
                    obj_txt = source_bytes[obj.start_byte : obj.end_byte].decode("utf-8", errors="replace").strip()
                    attr_txt = source_bytes[attr.start_byte : attr.end_byte].decode("utf-8", errors="replace").strip()
                    if obj_txt == receiver:
                        if attr_txt == "__dict__":
                            dynamic_access = True
                        else:
                            found.add(attr_txt)
            elif sub.type == "call":
                fn = sub.child_by_field_name("function")
                args = sub.child_by_field_name("arguments")
                if fn is not None and args is not None:
                    fn_txt = source_bytes[fn.start_byte : fn.end_byte].decode("utf-8", errors="replace").strip()
                    if fn_txt in ("getattr", "setattr", "delattr", "vars"):
                        arg_children = _effective_children(args)
                        if arg_children:
                            first_arg = source_bytes[arg_children[0].start_byte : arg_children[0].end_byte].decode(
                                "utf-8", errors="replace"
                            ).strip()
                            if first_arg == receiver:
                                dynamic_access = True

        if dynamic_access:
            found.update(all_owner_fields)
        return sorted(found)

    def _extract_class_fields_map(self, class_node: Node, source_bytes: bytes) -> dict[str, str]:
        fields: dict[str, str] = {}
        body = class_node.child_by_field_name("body")
        if body is None:
            return fields
        for stmt in _effective_children(body):
            if stmt.type != "expression_statement":
                continue
            exprs = _effective_children(stmt)
            if len(exprs) != 1:
                continue
            expr = exprs[0]
            if expr.type in ("assignment", "annotated_assignment"):
                left = expr.child_by_field_name("left")
                if left is not None and left.type == "identifier":
                    fname = source_bytes[left.start_byte : left.end_byte].decode("utf-8", errors="replace")
                    fields[fname] = canonical_node_hash(expr, source_bytes, skip_comment_types=self.comment_node_types)
        return fields

    def extract_entities_and_calls(self, file_relpath: str, source_bytes: bytes) -> list[ExtractedEntity]:
        normalized = decode_and_normalize_source(source_bytes, file_relpath)
        tree = self.parse_bytes(normalized, file_relpath)
        entities: list[ExtractedEntity] = []
        overload_counts: dict[str, int] = {}
        disambig_counts: dict[str, int] = {}

        def _extract_func(
            outer_node: Node,
            func_node: Node,
            decorators: list[str],
            *,
            owner_type_id: str | None,
            owner_fields: list[str],
            in_protocol: bool = False,
        ) -> ExtractedEntity:
            name_n = func_node.child_by_field_name("name")
            name = (
                normalized[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace")
                if name_n is not None
                else "<anon>"
            )
            base_prefix = f"{owner_type_id}::{name}" if owner_type_id else f"{file_relpath}::{name}"

            is_overload = any(
                re.search(r"@(?:typing\.)?overload\b", dec) for dec in decorators
            )
            is_setter = any(re.search(rf"@{re.escape(name)}\.setter\b", dec) for dec in decorators)
            is_deleter = any(re.search(rf"@{re.escape(name)}\.deleter\b", dec) for dec in decorators)
            is_abstractmethod = any(
                re.search(r"@(?:abc\.)?abstractmethod\b", dec) for dec in decorators
            )

            if is_overload:
                k = overload_counts.get(base_prefix, 0) + 1
                overload_counts[base_prefix] = k
                entity_id = f"{base_prefix}[overload#{k}]"
            elif is_setter:
                entity_id = f"{base_prefix}[setter]"
            elif is_deleter:
                entity_id = f"{base_prefix}[deleter]"
            else:
                entity_id = self._disambiguate_entity_id(base_prefix, disambig_counts)

            sig_end = func_node.child_by_field_name("body").start_byte if func_node.child_by_field_name("body") else func_node.end_byte
            sig_line = normalized[outer_node.start_byte : sig_end].decode("utf-8", errors="replace").strip()
            sig_line = " ".join(sig_line.split())

            calls = self._collect_call_names(func_node, normalized, frozenset({"call"}))
            ref_fields = (
                self._extract_method_receiver_fields(func_node, normalized, owner_fields)
                if owner_type_id
                else []
            )
            return ExtractedEntity(
                entity_id=entity_id,
                entity_type="function",
                name=name,
                visibility=_py_visibility(name),  # type: ignore[arg-type]
                language=self.language_id,
                file_path=file_relpath,
                start_line=outer_node.start_point.row + 1,
                end_line=outer_node.end_point.row + 1,
                start_byte=outer_node.start_byte,
                end_byte=outer_node.end_byte,
                signature=sig_line,
                is_abstract_or_interface=is_overload or is_abstractmethod or in_protocol,
                owner_type_id=owner_type_id,
                referenced_owner_fields=ref_fields,
                called_symbols=calls,
            )

        def _extract_class(outer_node: Node, class_node: Node, decorators: list[str], parent_type_name: str | None) -> None:
            name_n = class_node.child_by_field_name("name")
            short_name = (
                normalized[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace")
                if name_n is not None
                else "<AnonClass>"
            )
            qualified_name = f"{parent_type_name}.{short_name}" if parent_type_name else short_name
            type_entity_id = f"{file_relpath}::{qualified_name}"

            sc_node = class_node.child_by_field_name("superclasses")
            sc_text = normalized[sc_node.start_byte : sc_node.end_byte].decode("utf-8", errors="replace") if sc_node else ""
            is_protocol = bool(re.search(r"\b(?:typing\.)?Protocol\b", sc_text))
            is_abc = bool(re.search(r"\b(?:abc\.)?ABC\b", sc_text)) or "ABCMeta" in sc_text

            fields_map = self._extract_class_fields_map(class_node, normalized)
            field_names = sorted(fields_map.keys())

            body = class_node.child_by_field_name("body")
            method_entities: list[ExtractedEntity] = []
            nested_classes: list[tuple[Node, Node, list[str]]] = []

            if body is not None:
                for stmt in _effective_children(body):
                    if stmt.type == "decorated_definition":
                        defn = stmt.child_by_field_name("definition")
                        decs = _decorator_texts(stmt, normalized)
                        if defn is not None and defn.type == "function_definition":
                            method_entities.append(
                                _extract_func(
                                    stmt,
                                    defn,
                                    decs,
                                    owner_type_id=type_entity_id,
                                    owner_fields=field_names,
                                    in_protocol=is_protocol,
                                )
                            )
                        elif defn is not None and defn.type == "class_definition":
                            nested_classes.append((stmt, defn, decs))
                    elif stmt.type == "function_definition":
                        method_entities.append(
                            _extract_func(
                                stmt,
                                stmt,
                                [],
                                owner_type_id=type_entity_id,
                                owner_fields=field_names,
                                in_protocol=is_protocol,
                            )
                        )
                    elif stmt.type == "class_definition":
                        nested_classes.append((stmt, stmt, []))

            has_concrete_method = any(not m.is_abstract_or_interface for m in method_entities)
            has_abstract_method = any(m.is_abstract_or_interface for m in method_entities)
            is_abstract_base_with_concrete = (is_abc or has_abstract_method) and has_concrete_method and not is_protocol
            is_pure_abstract = is_protocol or ((is_abc or has_abstract_method) and not has_concrete_method)

            sig_end = body.start_byte if body is not None else class_node.end_byte
            sig_line = " ".join(normalized[outer_node.start_byte : sig_end].decode("utf-8", errors="replace").split())

            entities.append(
                ExtractedEntity(
                    entity_id=type_entity_id,
                    entity_type="type_container",
                    name=qualified_name,
                    visibility=_py_visibility(short_name),  # type: ignore[arg-type]
                    language=self.language_id,
                    file_path=file_relpath,
                    start_line=outer_node.start_point.row + 1,
                    end_line=outer_node.end_point.row + 1,
                    start_byte=outer_node.start_byte,
                    end_byte=outer_node.end_byte,
                    signature=sig_line,
                    is_abstract_or_interface=is_pure_abstract,
                    is_abstract_base_with_concrete_methods=is_abstract_base_with_concrete,
                )
            )
            entities.extend(method_entities)
            for n_outer, n_cls, n_decs in nested_classes:
                _extract_class(n_outer, n_cls, n_decs, parent_type_name=qualified_name)

        for stmt in _effective_children(tree.root_node):
            if stmt.type == "decorated_definition":
                defn = stmt.child_by_field_name("definition")
                decs = _decorator_texts(stmt, normalized)
                if defn is not None and defn.type == "function_definition":
                    entities.append(
                        _extract_func(stmt, defn, decs, owner_type_id=None, owner_fields=[])
                    )
                elif defn is not None and defn.type == "class_definition":
                    _extract_class(stmt, defn, decs, parent_type_name=None)
            elif stmt.type == "function_definition":
                entities.append(_extract_func(stmt, stmt, [], owner_type_id=None, owner_fields=[]))
            elif stmt.type == "class_definition":
                _extract_class(stmt, stmt, [], parent_type_name=None)

        return entities

    def extract_module_preamble_ast(self, file_relpath: str, source_bytes: bytes) -> ModulePreambleInfo:
        normalized = decode_and_normalize_source(source_bytes, file_relpath)
        tree = self.parse_bytes(normalized, file_relpath)
        import_bindings: list[str] = []
        has_wildcard = False
        module_constants: dict[str, str] = {}

        def _collect_import(node: Node) -> None:
            nonlocal has_wildcard
            if node.type == "import_statement":
                for child in _effective_children(node):
                    binding = normalized[child.start_byte : child.end_byte].decode("utf-8", errors="replace").strip()
                    if binding:
                        import_bindings.append(f"import {binding}")
            elif node.type == "import_from_statement":
                mod_node = node.child_by_field_name("module_name")
                mod_txt = (
                    normalized[mod_node.start_byte : mod_node.end_byte].decode("utf-8", errors="replace").strip()
                    if mod_node is not None
                    else ""
                )
                for child in node.children:
                    if child.type == "wildcard_import":
                        has_wildcard = True
                        import_bindings.append(f"from {mod_txt} import *")
                    elif child.is_named and child != mod_node and child.type != "comment":
                        item = normalized[child.start_byte : child.end_byte].decode("utf-8", errors="replace").strip()
                        if item:
                            import_bindings.append(f"from {mod_txt} import {item}")

        for stmt in _effective_children(tree.root_node):
            if stmt.type in ("import_statement", "import_from_statement"):
                _collect_import(stmt)
            elif stmt.type == "if_statement":
                cond = stmt.child_by_field_name("condition")
                if cond is not None and "TYPE_CHECKING" in normalized[cond.start_byte : cond.end_byte].decode("utf-8", errors="replace"):
                    cons = stmt.child_by_field_name("consequence")
                    if cons is not None:
                        for inner in _effective_children(cons):
                            if inner.type in ("import_statement", "import_from_statement"):
                                _collect_import(inner)
            elif stmt.type == "expression_statement":
                exprs = _effective_children(stmt)
                if len(exprs) == 1 and exprs[0].type in ("assignment", "annotated_assignment"):
                    left = exprs[0].child_by_field_name("left")
                    if left is not None and left.type == "identifier":
                        cname = normalized[left.start_byte : left.end_byte].decode("utf-8", errors="replace")
                        module_constants[cname] = canonical_node_hash(
                            exprs[0], normalized, skip_comment_types=self.comment_node_types
                        )

        sorted_imports = sorted(set(import_bindings))
        imports_hash = sha256_text("\n".join(sorted_imports))
        const_summary = "\n".join(f"{k}={v}" for k, v in sorted(module_constants.items()))
        preamble_hash = sha256_text(f"{imports_hash}\n{const_summary}")
        return ModulePreambleInfo(
            imports_hash=imports_hash,
            import_bindings=sorted_imports,
            has_wildcard_import=has_wildcard,
            module_constants_hash_map=module_constants,
            preamble_hash=preamble_hash,
        )

    def extract_type_fields_ast(self, file_relpath: str, source_bytes: bytes) -> dict[str, TypeFieldsInfo]:
        normalized = decode_and_normalize_source(source_bytes, file_relpath)
        tree = self.parse_bytes(normalized, file_relpath)
        result: dict[str, TypeFieldsInfo] = {}

        def _visit_class(class_node: Node, parent_name: str | None) -> None:
            name_n = class_node.child_by_field_name("name")
            short_name = (
                normalized[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace")
                if name_n is not None
                else "<AnonClass>"
            )
            qname = f"{parent_name}.{short_name}" if parent_name else short_name
            type_id = f"{file_relpath}::{qname}"

            sc = class_node.child_by_field_name("superclasses")
            bases_hash = (
                canonical_node_hash(sc, normalized, skip_comment_types=self.comment_node_types)
                if sc is not None
                else sha256_text("")
            )
            fields_map = self._extract_class_fields_map(class_node, normalized)
            owner_hash = sha256_text(
                bases_hash + "\n" + "\n".join(f"{k}:{v}" for k, v in sorted(fields_map.items()))
            )

            dto_lines = [f"class {qname}{normalized[sc.start_byte:sc.end_byte].decode('utf-8', errors='replace') if sc else ''}:"]
            body = class_node.child_by_field_name("body")
            if body is not None:
                for stmt in _effective_children(body):
                    if stmt.type == "expression_statement":
                        exprs = _effective_children(stmt)
                        if len(exprs) == 1 and exprs[0].type in ("assignment", "annotated_assignment"):
                            dto_lines.append(
                                "    " + normalized[exprs[0].start_byte : exprs[0].end_byte].decode("utf-8", errors="replace").strip()
                            )
                    elif stmt.type == "class_definition":
                        _visit_class(stmt, qname)
                    elif stmt.type == "decorated_definition":
                        defn = stmt.child_by_field_name("definition")
                        if defn is not None and defn.type == "class_definition":
                            _visit_class(defn, qname)

            result[type_id] = TypeFieldsInfo(
                type_entity_id=type_id,
                bases_and_generics_hash=bases_hash,
                fields_hash_map=fields_map,
                owner_type_fields_hash=owner_hash,
                dto_summary="\n".join(dto_lines),
            )

        for stmt in _effective_children(tree.root_node):
            if stmt.type == "class_definition":
                _visit_class(stmt, None)
            elif stmt.type == "decorated_definition":
                defn = stmt.child_by_field_name("definition")
                if defn is not None and defn.type == "class_definition":
                    _visit_class(defn, None)
        return result

    def prepare_sandbox_env(
        self,
        worktree_path: Path,
        external_sandbox_dir: Path,
        *,
        allow_network: bool = False,
        project_root: Path | None = None,
    ) -> SandboxRuntimeInfo:
        external_sandbox_dir.mkdir(parents=True, exist_ok=True)
        resolved_wt = Path(worktree_path).resolve(strict=False)
        req_files = sorted(
            p.name
            for p in resolved_wt.iterdir()
            if p.is_file() and p.name.startswith("requirements") and p.name.endswith(".txt")
        )
        manifest_names = tuple(dict.fromkeys([*self.manifest_filenames, *req_files]))
        mode_tag = "live" if allow_network else "iso"
        deps_hash = hash_manifest_files(resolved_wt, manifest_names)
        venv_dir = external_sandbox_dir / f"venv-{mode_tag}-{deps_hash[:12]}"
        venv_python = venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        marker = venv_dir / ".v0x_deps_ready"

        def _find_project_venv_python(root: Path | None) -> Path | None:
            if root is None:
                return None
            resolved_root = Path(root).resolve(strict=False)
            for cand_dir in (".venv", "venv"):
                py = resolved_root / cand_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
                if py.is_file():
                    return py
            return None

        has_pyproject = (resolved_wt / "pyproject.toml").is_file()
        has_requirements = bool(req_files)

        if not (venv_python.is_file() and marker.is_file()) and (has_pyproject or has_requirements):
            env = os.environ.copy()
            env.pop("VIRTUAL_ENV", None)
            env.pop("UV_PROJECT_ENVIRONMENT", None)
            if allow_network:
                env.pop("UV_OFFLINE", None)
                env.pop("PIP_NO_INDEX", None)
            env.setdefault("UV_LINK_MODE", "copy")
            subprocess.run(
                ["uv", "venv", str(venv_dir)],
                cwd=str(external_sandbox_dir),
                env=env,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            deps_ok = True
            offline = (not allow_network) or (os.environ.get("UV_OFFLINE") == "1" and not allow_network)
            if has_pyproject and venv_python.is_file():
                # Install ONLY third-party dependencies (--no-emit-project); NEVER install the target project itself!
                reqs_file = external_sandbox_dir / f"reqs-{mode_tag}-{deps_hash[:12]}.txt"
                export_cmd = ["uv", "export", "--no-emit-project", "--no-hashes", "-o", str(reqs_file)]
                if (resolved_wt / "uv.lock").is_file():
                    export_cmd.insert(2, "--frozen")
                if offline:
                    export_cmd.append("--offline")
                exp = subprocess.run(
                    export_cmd,
                    cwd=str(resolved_wt),
                    env=env,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                )
                if exp.returncode == 0 and reqs_file.is_file():
                    pip_cmd = [
                        "uv",
                        "pip",
                        "install",
                        "--python",
                        str(venv_python),
                        "--no-deps",
                        "-r",
                        str(reqs_file),
                    ]
                    if offline:
                        pip_cmd.append("--offline")
                    pip_proc = subprocess.run(
                        pip_cmd,
                        cwd=str(external_sandbox_dir),
                        env=env,
                        capture_output=True,
                        encoding="utf-8",
                        errors="replace",
                        check=False,
                    )
                    deps_ok = pip_proc.returncode == 0
                else:
                    deps_ok = False
            elif has_requirements and venv_python.is_file():
                for rf_name in req_files:
                    pip_cmd = [
                        "uv",
                        "pip",
                        "install",
                        "--python",
                        str(venv_python),
                        "-r",
                        str(resolved_wt / rf_name),
                    ]
                    if offline:
                        pip_cmd.append("--offline")
                    pip_proc = subprocess.run(
                        pip_cmd,
                        cwd=str(external_sandbox_dir),
                        env=env,
                        capture_output=True,
                        encoding="utf-8",
                        errors="replace",
                        check=False,
                    )
                    if pip_proc.returncode != 0:
                        deps_ok = False
                        break
            if venv_python.is_file() and deps_ok:
                marker.write_text(deps_hash, encoding="utf-8")

        chosen_python: Path | None = None
        if venv_python.is_file() and marker.is_file():
            chosen_python = venv_python
        elif not allow_network:
            # In isolated offline mode, prefer target project's existing venv over falling back to V0x's own python.
            chosen_python = _find_project_venv_python(project_root) or _find_project_venv_python(resolved_wt)
            if chosen_python is None and venv_python.is_file():
                chosen_python = venv_python
        elif venv_python.is_file():
            # In live-e2e mode, always use the freshly built sandbox venv so missing deps in requirements.txt surface!
            chosen_python = venv_python
        else:
            chosen_python = _find_project_venv_python(project_root)

        return SandboxRuntimeInfo(
            language=self.language_id,
            sandbox_dir=external_sandbox_dir,
            deps_manifest_hash=deps_hash,
            venv_python=chosen_python,
            env_overrides={"PYTHONDONTWRITEBYTECODE": "1"},
            available_test_runners=["pytest", "python -m unittest"],
        )

    def default_test_command(self, worktree_path: Path) -> list[str]:
        return ["pytest", "-q"]
