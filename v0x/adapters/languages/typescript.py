"""TypeScript (.ts/.tsx) and JavaScript (.js/.jsx/.mjs/.cjs) Tree-sitter adapters."""

from __future__ import annotations

from pathlib import Path
import re

from tree_sitter import Language, Node
import tree_sitter_javascript
import tree_sitter_typescript

from v0x.adapters.base import (
    ExtractedEntity,
    ModulePreambleInfo,
    TypeFieldsInfo,
    decode_and_normalize_source,
)
from v0x.adapters.treesitter_adapter import (
    TreeSitterAdapter,
    canonical_node_hash,
    iter_tree_nodes,
    sha256_text,
)

_TS_LANGUAGE = Language(tree_sitter_typescript.language_typescript())
_TSX_LANGUAGE = Language(tree_sitter_typescript.language_tsx())
_JS_LANGUAGE = Language(tree_sitter_javascript.language())

_TS_DIRECTIVE_RE = re.compile(r"^(?:///\s*<reference\b|//\s*@ts-)")
_JS_TS_SKIP_RE = re.compile(r"^(?:it|test|describe)\.(?:skip|todo)$")


class _BaseJSTSAdapter(TreeSitterAdapter):
    comment_node_types = frozenset({"comment"})
    manifest_filenames = ("package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "tsconfig.json")

    def _is_preserved_directive_comment(self, text: str, node: Node) -> bool:
        stripped = text.strip()
        if node.start_point.row == 0 and stripped.startswith("#!"):
            return True
        return bool(_TS_DIRECTIVE_RE.match(stripped))

    def is_bundled_test_file(self, file_relpath: str, source_bytes: bytes) -> bool:
        norm = file_relpath.replace("\\", "/")
        parts = norm.split("/")
        base = parts[-1]
        if any(seg in ("__tests__", "tests", "test") for seg in parts[:-1]):
            return True
        return bool(re.search(r"\.(?:test|spec)\.[cm]?[jt]sx?$", base))

    def detect_ast_skip_markers(self, source_bytes: bytes, file_relpath: str = "") -> list[str]:
        normalized = decode_and_normalize_source(source_bytes, file_relpath or f"<{self.language_id}>")
        tree = self.parse_bytes(normalized, file_relpath)
        markers: list[str] = []
        seen: set[str] = set()
        for node in iter_tree_nodes(tree.root_node):
            if node.type == "call_expression":
                fn = node.child_by_field_name("function")
                if fn is not None:
                    txt = normalized[fn.start_byte : fn.end_byte].decode("utf-8", errors="replace").strip()
                    if _JS_TS_SKIP_RE.match(txt) and txt not in seen:
                        seen.add(txt)
                        markers.append(txt)
        return markers

    def _extract_method_this_fields(self, node: Node, source_bytes: bytes) -> list[str]:
        fields: set[str] = set()
        for sub in iter_tree_nodes(node):
            if sub.type == "member_expression":
                obj = sub.child_by_field_name("object")
                prop = sub.child_by_field_name("property")
                if obj is not None and prop is not None and obj.type == "this":
                    fields.add(source_bytes[prop.start_byte : prop.end_byte].decode("utf-8", errors="replace").strip())
        return sorted(fields)

    def extract_entities_and_calls(self, file_relpath: str, source_bytes: bytes) -> list[ExtractedEntity]:
        normalized = decode_and_normalize_source(source_bytes, file_relpath)
        tree = self.parse_bytes(normalized, file_relpath)
        entities: list[ExtractedEntity] = []
        counts: dict[str, int] = {}

        def _handle_class(node: Node, outer: Node, exported: bool) -> None:
            name_n = node.child_by_field_name("name")
            if name_n is None:
                return
            cname = normalized[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace")
            type_id = self._disambiguate_entity_id(f"{file_relpath}::{cname}", counts)
            is_interface = node.type == "interface_declaration"
            is_abstract_cls = node.type == "abstract_class_declaration"
            body = node.child_by_field_name("body")

            methods: list[ExtractedEntity] = []
            if body is not None:
                for member in body.named_children:
                    if member.type in ("method_definition", "abstract_method_signature", "method_signature"):
                        mname_n = member.child_by_field_name("name")
                        if mname_n is None:
                            continue
                        mname = normalized[mname_n.start_byte : mname_n.end_byte].decode("utf-8", errors="replace")
                        mid = self._disambiguate_entity_id(f"{type_id}::{mname}", counts)
                        mtxt = normalized[member.start_byte : member.end_byte].decode("utf-8", errors="replace")
                        vis = "private" if re.match(r"^\s*private\b", mtxt) or mname.startswith("#") else "public"
                        is_abs_m = member.type in ("abstract_method_signature", "method_signature")
                        m_body = member.child_by_field_name("body")
                        sig_end = m_body.start_byte if m_body is not None else member.end_byte
                        sig = " ".join(normalized[member.start_byte : sig_end].decode("utf-8", errors="replace").split())
                        methods.append(
                            ExtractedEntity(
                                entity_id=mid,
                                entity_type="function",
                                name=mname,
                                visibility=vis,  # type: ignore[arg-type]
                                language=self.language_id,
                                file_path=file_relpath,
                                start_line=member.start_point.row + 1,
                                end_line=member.end_point.row + 1,
                                start_byte=member.start_byte,
                                end_byte=member.end_byte,
                                signature=sig,
                                is_abstract_or_interface=is_abs_m or is_interface,
                                owner_type_id=type_id,
                                referenced_owner_fields=self._extract_method_this_fields(member, normalized),
                                called_symbols=self._collect_call_names(member, normalized, frozenset({"call_expression"})),
                            )
                        )

            has_concrete = any(not m.is_abstract_or_interface for m in methods)
            is_abs_with_concrete = is_abstract_cls and has_concrete
            is_pure_abs = is_interface or (is_abstract_cls and not has_concrete)
            sig_end = body.start_byte if body is not None else node.end_byte
            sig = " ".join(normalized[outer.start_byte : sig_end].decode("utf-8", errors="replace").split())
            entities.append(
                ExtractedEntity(
                    entity_id=type_id,
                    entity_type="type_container",
                    name=cname,
                    visibility="public" if exported else "private",
                    language=self.language_id,
                    file_path=file_relpath,
                    start_line=outer.start_point.row + 1,
                    end_line=outer.end_point.row + 1,
                    start_byte=outer.start_byte,
                    end_byte=outer.end_byte,
                    signature=sig,
                    is_abstract_or_interface=is_pure_abs,
                    is_abstract_base_with_concrete_methods=is_abs_with_concrete,
                )
            )
            entities.extend(methods)

        def _handle_stmt(stmt: Node, exported: bool, outer: Node) -> None:
            if stmt.type == "export_statement":
                decl = stmt.child_by_field_name("declaration")
                if decl is not None:
                    _handle_stmt(decl, exported=True, outer=stmt)
                return
            if stmt.type in ("function_declaration", "generator_function_declaration"):
                name_n = stmt.child_by_field_name("name")
                if name_n is None:
                    return
                fname = normalized[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace")
                eid = self._disambiguate_entity_id(f"{file_relpath}::{fname}", counts)
                body = stmt.child_by_field_name("body")
                sig_end = body.start_byte if body is not None else stmt.end_byte
                sig = " ".join(normalized[outer.start_byte : sig_end].decode("utf-8", errors="replace").split())
                entities.append(
                    ExtractedEntity(
                        entity_id=eid,
                        entity_type="function",
                        name=fname,
                        visibility="public" if exported else "private",
                        language=self.language_id,
                        file_path=file_relpath,
                        start_line=outer.start_point.row + 1,
                        end_line=outer.end_point.row + 1,
                        start_byte=outer.start_byte,
                        end_byte=outer.end_byte,
                        signature=sig,
                        called_symbols=self._collect_call_names(stmt, normalized, frozenset({"call_expression"})),
                    )
                )
            elif stmt.type in ("lexical_declaration", "variable_declaration"):
                for decl in stmt.named_children:
                    if decl.type != "variable_declarator":
                        continue
                    name_n = decl.child_by_field_name("name")
                    val_n = decl.child_by_field_name("value")
                    if name_n is not None and val_n is not None and val_n.type in ("arrow_function", "function_expression"):
                        fname = normalized[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace")
                        eid = self._disambiguate_entity_id(f"{file_relpath}::{fname}", counts)
                        sig = " ".join(normalized[outer.start_byte : val_n.start_byte + 40].decode("utf-8", errors="replace").split())
                        entities.append(
                            ExtractedEntity(
                                entity_id=eid,
                                entity_type="function",
                                name=fname,
                                visibility="public" if exported else "private",
                                language=self.language_id,
                                file_path=file_relpath,
                                start_line=outer.start_point.row + 1,
                                end_line=outer.end_point.row + 1,
                                start_byte=outer.start_byte,
                                end_byte=outer.end_byte,
                                signature=sig,
                                called_symbols=self._collect_call_names(val_n, normalized, frozenset({"call_expression"})),
                            )
                        )
            elif stmt.type in ("class_declaration", "abstract_class_declaration", "interface_declaration", "enum_declaration"):
                _handle_class(stmt, outer=outer, exported=exported)

        for stmt in tree.root_node.named_children:
            _handle_stmt(stmt, exported=False, outer=stmt)
        return entities

    def extract_module_preamble_ast(self, file_relpath: str, source_bytes: bytes) -> ModulePreambleInfo:
        normalized = decode_and_normalize_source(source_bytes, file_relpath)
        tree = self.parse_bytes(normalized, file_relpath)
        imports: list[str] = []
        has_wildcard = False
        constants: dict[str, str] = {}

        for stmt in tree.root_node.named_children:
            target = stmt.child_by_field_name("declaration") if stmt.type == "export_statement" else stmt
            if target is None:
                continue
            if stmt.type == "import_statement":
                txt = " ".join(normalized[stmt.start_byte : stmt.end_byte].decode("utf-8", errors="replace").split())
                imports.append(txt)
                if "*" in txt:
                    has_wildcard = True
            elif target.type in ("lexical_declaration", "variable_declaration"):
                for decl in target.named_children:
                    if decl.type != "variable_declarator":
                        continue
                    name_n = decl.child_by_field_name("name")
                    val_n = decl.child_by_field_name("value")
                    if name_n is not None and (val_n is None or val_n.type not in ("arrow_function", "function_expression")):
                        cname = normalized[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace")
                        constants[cname] = canonical_node_hash(decl, normalized, skip_comment_types=self.comment_node_types)

        sorted_imports = sorted(set(imports))
        imp_hash = sha256_text("\n".join(sorted_imports))
        const_str = "\n".join(f"{k}={v}" for k, v in sorted(constants.items()))
        return ModulePreambleInfo(
            imports_hash=imp_hash,
            import_bindings=sorted_imports,
            has_wildcard_import=has_wildcard,
            module_constants_hash_map=constants,
            preamble_hash=sha256_text(f"{imp_hash}\n{const_str}"),
        )

    def extract_type_fields_ast(self, file_relpath: str, source_bytes: bytes) -> dict[str, TypeFieldsInfo]:
        normalized = decode_and_normalize_source(source_bytes, file_relpath)
        tree = self.parse_bytes(normalized, file_relpath)
        result: dict[str, TypeFieldsInfo] = {}

        for stmt in tree.root_node.named_children:
            target = stmt.child_by_field_name("declaration") if stmt.type == "export_statement" else stmt
            if target is None or target.type not in ("class_declaration", "abstract_class_declaration", "interface_declaration"):
                continue
            name_n = target.child_by_field_name("name")
            if name_n is None:
                continue
            cname = normalized[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace")
            type_id = f"{file_relpath}::{cname}"
            body = target.child_by_field_name("body")
            sig_end = body.start_byte if body is not None else target.end_byte
            header = normalized[target.start_byte : sig_end].decode("utf-8", errors="replace").strip()
            bases_hash = sha256_text(" ".join(header.split()))
            fields: dict[str, str] = {}
            dto_lines = [header + " {"]
            if body is not None:
                for member in body.named_children:
                    if member.type in ("public_field_definition", "field_definition", "property_signature"):
                        fn = member.child_by_field_name("name")
                        if fn is not None:
                            fname = normalized[fn.start_byte : fn.end_byte].decode("utf-8", errors="replace")
                            fields[fname] = canonical_node_hash(member, normalized, skip_comment_types=self.comment_node_types)
                            dto_lines.append("  " + normalized[member.start_byte : member.end_byte].decode("utf-8", errors="replace").strip())
            dto_lines.append("}")
            owner_hash = sha256_text(bases_hash + "\n" + "\n".join(f"{k}:{v}" for k, v in sorted(fields.items())))
            result[type_id] = TypeFieldsInfo(
                type_entity_id=type_id,
                bases_and_generics_hash=bases_hash,
                fields_hash_map=fields,
                owner_type_fields_hash=owner_hash,
                dto_summary="\n".join(dto_lines),
            )
        return result

    def default_test_command(self, worktree_path: Path) -> list[str]:
        return ["npm", "test"]


class TypeScriptAdapter(_BaseJSTSAdapter):
    """Canonical TypeScript adapter supporting both .ts and .tsx grammars."""

    language_id = "typescript"
    file_extensions = (".ts", ".tsx")

    def get_language_for_file(self, file_relpath: str) -> Language:
        if file_relpath.lower().endswith(".tsx"):
            return _TSX_LANGUAGE
        return _TS_LANGUAGE


class JavaScriptAdapter(_BaseJSTSAdapter):
    """Canonical JavaScript adapter."""

    language_id = "javascript"
    file_extensions = (".js", ".jsx", ".mjs", ".cjs")

    def get_language_for_file(self, file_relpath: str) -> Language:
        return _JS_LANGUAGE
