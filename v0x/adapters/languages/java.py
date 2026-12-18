"""Java Tree-sitter language adapter with implicit member field tracking."""

from __future__ import annotations

from pathlib import Path
import re

from tree_sitter import Language, Node
import tree_sitter_java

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

_JAVA_LANGUAGE = Language(tree_sitter_java.language())


def _java_modifiers_text(node: Node, source_bytes: bytes) -> str:
    for ch in node.children:
        if ch.type == "modifiers":
            return source_bytes[ch.start_byte : ch.end_byte].decode("utf-8", errors="replace")
    return ""


class JavaAdapter(TreeSitterAdapter):
    """Canonical Java adapter using tree-sitter-java."""

    language_id = "java"
    file_extensions = (".java",)
    comment_node_types = frozenset({"line_comment", "block_comment"})
    manifest_filenames = ("pom.xml", "build.gradle", "build.gradle.kts")

    def get_language_for_file(self, file_relpath: str) -> Language:
        return _JAVA_LANGUAGE

    def is_bundled_test_file(self, file_relpath: str, source_bytes: bytes) -> bool:
        norm = file_relpath.replace("\\", "/")
        parts = norm.split("/")
        base = parts[-1]
        if "src/test/" in norm or any(seg in ("test", "tests") for seg in parts[:-1]):
            return True
        return base.endswith("Test.java") or base.endswith("Tests.java")

    def detect_ast_skip_markers(self, source_bytes: bytes, file_relpath: str = "") -> list[str]:
        normalized = decode_and_normalize_source(source_bytes, file_relpath or "<java>")
        tree = self.parse_bytes(normalized, file_relpath)
        markers: list[str] = []
        seen: set[str] = set()
        for node in iter_tree_nodes(tree.root_node):
            if node.type in ("marker_annotation", "annotation"):
                name_n = node.child_by_field_name("name")
                if name_n is not None:
                    nm = normalized[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace").split(".")[-1]
                    if nm in ("Disabled", "Ignore") and f"@{nm}" not in seen:
                        seen.add(f"@{nm}")
                        markers.append(f"@{nm}")
        return markers

    def _extract_class_field_names(self, body: Node | None, source_bytes: bytes) -> dict[str, str]:
        fields: dict[str, str] = {}
        if body is None:
            return fields
        for member in body.named_children:
            if member.type == "field_declaration":
                for sub in member.named_children:
                    if sub.type == "variable_declarator":
                        fn = sub.child_by_field_name("name")
                        if fn is not None:
                            fname = source_bytes[fn.start_byte : fn.end_byte].decode("utf-8", errors="replace")
                            fields[fname] = canonical_node_hash(member, source_bytes, skip_comment_types=self.comment_node_types)
        return fields

    def _extract_method_referenced_fields(
        self,
        method_node: Node,
        source_bytes: bytes,
        class_field_names: set[str],
    ) -> list[str]:
        body = method_node.child_by_field_name("body")
        if body is None:
            return []
        refs: set[str] = set()
        for sub in iter_tree_nodes(body):
            if sub.type == "field_access":
                obj = sub.child_by_field_name("object")
                fld = sub.child_by_field_name("field")
                if obj is not None and fld is not None and obj.type == "this":
                    refs.add(source_bytes[fld.start_byte : fld.end_byte].decode("utf-8", errors="replace").strip())
            elif sub.type == "identifier" and class_field_names:
                ident = source_bytes[sub.start_byte : sub.end_byte].decode("utf-8", errors="replace").strip()
                if ident in class_field_names:
                    refs.add(ident)
        return sorted(refs)

    def extract_entities_and_calls(self, file_relpath: str, source_bytes: bytes) -> list[ExtractedEntity]:
        normalized = decode_and_normalize_source(source_bytes, file_relpath)
        tree = self.parse_bytes(normalized, file_relpath)
        entities: list[ExtractedEntity] = []
        counts: dict[str, int] = {}

        def _visit_type(node: Node, parent_name: str | None) -> None:
            name_n = node.child_by_field_name("name")
            if name_n is None:
                return
            short = normalized[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace")
            qname = f"{parent_name}.{short}" if parent_name else short
            type_id = f"{file_relpath}::{qname}"
            mods = _java_modifiers_text(node, normalized)
            vis = "private" if re.search(r"\bprivate\b", mods) else "public"
            is_iface = node.type == "interface_declaration"
            is_abs_cls = bool(re.search(r"\babstract\b", mods))
            body = node.child_by_field_name("body")
            fields_map = self._extract_class_field_names(body, normalized)
            field_set = set(fields_map.keys())

            methods: list[ExtractedEntity] = []
            nested: list[Node] = []
            if body is not None:
                for member in body.named_children:
                    if member.type in ("method_declaration", "constructor_declaration"):
                        mname_n = member.child_by_field_name("name")
                        if mname_n is None:
                            continue
                        mname = normalized[mname_n.start_byte : mname_n.end_byte].decode("utf-8", errors="replace")
                        m_mods = _java_modifiers_text(member, normalized)
                        m_vis = "private" if re.search(r"\bprivate\b", m_mods) else "public"
                        m_body = member.child_by_field_name("body")
                        is_abs_m = m_body is None or bool(re.search(r"\babstract\b", m_mods))
                        sig_end = m_body.start_byte if m_body is not None else member.end_byte
                        sig = " ".join(normalized[member.start_byte : sig_end].decode("utf-8", errors="replace").split())
                        methods.append(
                            ExtractedEntity(
                                entity_id=self._disambiguate_entity_id(f"{type_id}::{mname}", counts),
                                entity_type="function",
                                name=mname,
                                visibility=m_vis,  # type: ignore[arg-type]
                                language=self.language_id,
                                file_path=file_relpath,
                                start_line=member.start_point.row + 1,
                                end_line=member.end_point.row + 1,
                                start_byte=member.start_byte,
                                end_byte=member.end_byte,
                                signature=sig,
                                is_abstract_or_interface=is_abs_m,
                                owner_type_id=type_id,
                                referenced_owner_fields=self._extract_method_referenced_fields(member, normalized, field_set),
                                called_symbols=self._collect_call_names(member, normalized, frozenset({"method_invocation"})),
                            )
                        )
                    elif member.type in ("class_declaration", "interface_declaration", "enum_declaration"):
                        nested.append(member)

            has_concrete = any(not m.is_abstract_or_interface for m in methods)
            sig_end = body.start_byte if body is not None else node.end_byte
            sig = " ".join(normalized[node.start_byte : sig_end].decode("utf-8", errors="replace").split())
            entities.append(
                ExtractedEntity(
                    entity_id=type_id,
                    entity_type="type_container",
                    name=qname,
                    visibility=vis,  # type: ignore[arg-type]
                    language=self.language_id,
                    file_path=file_relpath,
                    start_line=node.start_point.row + 1,
                    end_line=node.end_point.row + 1,
                    start_byte=node.start_byte,
                    end_byte=node.end_byte,
                    signature=sig,
                    is_abstract_or_interface=is_iface or (is_abs_cls and not has_concrete),
                    is_abstract_base_with_concrete_methods=is_abs_cls and has_concrete and not is_iface,
                )
            )
            entities.extend(methods)
            for n in nested:
                _visit_type(n, qname)

        for stmt in tree.root_node.named_children:
            if stmt.type in ("class_declaration", "interface_declaration", "enum_declaration"):
                _visit_type(stmt, None)
        return entities

    def extract_module_preamble_ast(self, file_relpath: str, source_bytes: bytes) -> ModulePreambleInfo:
        normalized = decode_and_normalize_source(source_bytes, file_relpath)
        tree = self.parse_bytes(normalized, file_relpath)
        imports: list[str] = []
        has_wildcard = False
        for stmt in tree.root_node.named_children:
            if stmt.type == "import_declaration":
                txt = " ".join(normalized[stmt.start_byte : stmt.end_byte].decode("utf-8", errors="replace").split())
                imports.append(txt)
                if ".*" in txt:
                    has_wildcard = True
        sorted_imports = sorted(set(imports))
        imp_hash = sha256_text("\n".join(sorted_imports))
        return ModulePreambleInfo(
            imports_hash=imp_hash,
            import_bindings=sorted_imports,
            has_wildcard_import=has_wildcard,
            module_constants_hash_map={},
            preamble_hash=imp_hash,
        )

    def extract_type_fields_ast(self, file_relpath: str, source_bytes: bytes) -> dict[str, TypeFieldsInfo]:
        normalized = decode_and_normalize_source(source_bytes, file_relpath)
        tree = self.parse_bytes(normalized, file_relpath)
        result: dict[str, TypeFieldsInfo] = {}

        for stmt in tree.root_node.named_children:
            if stmt.type not in ("class_declaration", "interface_declaration", "enum_declaration"):
                continue
            name_n = stmt.child_by_field_name("name")
            if name_n is None:
                continue
            cname = normalized[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace")
            type_id = f"{file_relpath}::{cname}"
            body = stmt.child_by_field_name("body")
            sig_end = body.start_byte if body is not None else stmt.end_byte
            header = " ".join(normalized[stmt.start_byte : sig_end].decode("utf-8", errors="replace").split())
            bases_hash = sha256_text(header)
            fields = self._extract_class_field_names(body, normalized)
            owner_hash = sha256_text(bases_hash + "\n" + "\n".join(f"{k}:{v}" for k, v in sorted(fields.items())))
            dto = header + " { " + "; ".join(sorted(fields.keys())) + " }"
            result[type_id] = TypeFieldsInfo(
                type_entity_id=type_id,
                bases_and_generics_hash=bases_hash,
                fields_hash_map=fields,
                owner_type_fields_hash=owner_hash,
                dto_summary=dto,
            )
        return result

    def default_test_command(self, worktree_path: Path) -> list[str]:
        if (worktree_path / "pom.xml").is_file():
            return ["mvn", "test"]
        return ["gradle", "test"]
