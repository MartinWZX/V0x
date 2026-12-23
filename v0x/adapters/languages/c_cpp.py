"""C and C++ Tree-sitter adapters with .h disambiguation and out-of-line method extraction."""

from __future__ import annotations

import re

from tree_sitter import Language, Node
import tree_sitter_c
import tree_sitter_cpp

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

_C_LANGUAGE = Language(tree_sitter_c.language())
_CPP_LANGUAGE = Language(tree_sitter_cpp.language())

_CPP_HEADER_HINT_RE = re.compile(
    r"\b(?:class|namespace|template|typename|constexpr|nullptr|using\s+namespace)\b"
    r"|\b(?:public|private|protected)\s*:"
    r"|\bstd::"
)


def is_cpp_header(source_bytes: bytes) -> bool:
    """Deterministically disambiguate `.h` files between C and C++."""
    text = source_bytes.decode("utf-8", errors="replace")
    return bool(_CPP_HEADER_HINT_RE.search(text))


def _strip_cpp_type_name(raw_scope: str) -> str:
    """Strip C++ namespace prefixes and template args, retaining trailing simple type name."""
    cleaned = raw_scope.strip()
    while "<" in cleaned:
        cleaned = re.sub(r"<[^<>]*>", "", cleaned)
    parts = [p.strip() for p in cleaned.split("::") if p.strip()]
    return parts[-1] if parts else cleaned


def _find_function_declarator(node: Node) -> Node | None:
    cur = node.child_by_field_name("declarator")
    while cur is not None:
        if cur.type == "function_declarator":
            return cur
        nxt = cur.child_by_field_name("declarator")
        if nxt is None:
            for ch in cur.named_children:
                if ch.type in ("function_declarator", "pointer_declarator", "reference_declarator"):
                    nxt = ch
                    break
        cur = nxt
    return None


class _BaseCCppAdapter(TreeSitterAdapter):
    comment_node_types = frozenset({"comment"})
    manifest_filenames = ("CMakeLists.txt", "Makefile", "meson.build")

    def is_bundled_test_file(self, file_relpath: str, source_bytes: bytes) -> bool:
        norm = file_relpath.replace("\\", "/")
        parts = norm.split("/")
        base = parts[-1].lower()
        if any(seg in ("tests", "test") for seg in parts[:-1]):
            return True
        return bool(re.search(r"(?:^test_|_test\.)(?:c|cc|cpp|cxx)$", base))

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
                    if txt in ("GTEST_SKIP", "SKIP") and txt not in seen:
                        seen.add(txt)
                        markers.append(txt)
        return markers

    def _extract_struct_fields(self, body: Node | None, source_bytes: bytes) -> dict[str, str]:
        fields: dict[str, str] = {}
        if body is None:
            return fields
        for member in body.named_children:
            if member.type == "field_declaration":
                decl = member.child_by_field_name("declarator")
                if decl is not None and decl.type != "function_declarator":
                    raw = source_bytes[decl.start_byte : decl.end_byte].decode("utf-8", errors="replace").strip()
                    fname = re.sub(r"[*&\[\]\s].*$", "", raw.lstrip("*& "))
                    if fname:
                        fields[fname] = canonical_node_hash(member, source_bytes, skip_comment_types=self.comment_node_types)
        return fields

    def _extract_method_refs(
        self,
        body: Node | None,
        source_bytes: bytes,
        class_fields: set[str],
        *,
        collect_all_identifiers: bool = False,
    ) -> list[str]:
        if body is None:
            return []
        refs: set[str] = set()
        for sub in iter_tree_nodes(body):
            if sub.type == "field_expression":
                arg = sub.child_by_field_name("argument")
                fld = sub.child_by_field_name("field")
                if arg is not None and fld is not None:
                    if source_bytes[arg.start_byte : arg.end_byte].decode("utf-8", errors="replace").strip() == "this":
                        refs.add(source_bytes[fld.start_byte : fld.end_byte].decode("utf-8", errors="replace").strip())
            elif sub.type == "identifier" and (collect_all_identifiers or class_fields):
                ident = source_bytes[sub.start_byte : sub.end_byte].decode("utf-8", errors="replace").strip()
                if collect_all_identifiers or ident in class_fields:
                    refs.add(ident)
        return sorted(refs)

    def extract_entities_and_calls(self, file_relpath: str, source_bytes: bytes) -> list[ExtractedEntity]:
        normalized = decode_and_normalize_source(source_bytes, file_relpath)
        tree = self.parse_bytes(normalized, file_relpath)
        entities: list[ExtractedEntity] = []
        local_types: dict[str, set[str]] = {}
        counts: dict[str, int] = {}

        def _visit_top(parent: Node) -> None:
            for stmt in parent.named_children:
                if stmt.type == "namespace_definition":
                    body = stmt.child_by_field_name("body")
                    if body is not None:
                        _visit_top(body)
                elif stmt.type in ("struct_specifier", "class_specifier", "enum_specifier"):
                    name_n = stmt.child_by_field_name("name")
                    body = stmt.child_by_field_name("body")
                    if name_n is None or body is None:
                        continue
                    tname = normalized[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace")
                    type_id = f"{file_relpath}::{tname}"
                    fields = self._extract_struct_fields(body, normalized)
                    local_types[tname] = set(fields.keys())
                    sig = " ".join(normalized[stmt.start_byte : body.start_byte].decode("utf-8", errors="replace").split())
                    entities.append(
                        ExtractedEntity(
                            entity_id=type_id,
                            entity_type="type_container",
                            name=tname,
                            visibility="public",
                            language=self.language_id,
                            file_path=file_relpath,
                            start_line=stmt.start_point.row + 1,
                            end_line=stmt.end_point.row + 1,
                            start_byte=stmt.start_byte,
                            end_byte=stmt.end_byte,
                            signature=sig,
                        )
                    )
                    cur_vis = "private" if stmt.type == "class_specifier" else "public"
                    for member in body.named_children:
                        if member.type == "access_specifier":
                            acc = normalized[member.start_byte : member.end_byte].decode("utf-8", errors="replace").strip().rstrip(":")
                            cur_vis = "private" if acc == "private" else "public"
                        elif member.type == "function_definition":
                            fdecl = _find_function_declarator(member)
                            if fdecl is None:
                                continue
                            dn = fdecl.child_by_field_name("declarator")
                            if dn is None:
                                continue
                            mname = normalized[dn.start_byte : dn.end_byte].decode("utf-8", errors="replace").split("::")[-1]
                            mbody = member.child_by_field_name("body")
                            sig_end = mbody.start_byte if mbody is not None else member.end_byte
                            msig = " ".join(normalized[member.start_byte : sig_end].decode("utf-8", errors="replace").split())
                            entities.append(
                                ExtractedEntity(
                                    entity_id=self._disambiguate_entity_id(f"{type_id}::{mname}", counts),
                                    entity_type="function",
                                    name=mname,
                                    visibility=cur_vis,  # type: ignore[arg-type]
                                    language=self.language_id,
                                    file_path=file_relpath,
                                    start_line=member.start_point.row + 1,
                                    end_line=member.end_point.row + 1,
                                    start_byte=member.start_byte,
                                    end_byte=member.end_byte,
                                    signature=msig,
                                    owner_type_id=type_id,
                                    referenced_owner_fields=self._extract_method_refs(mbody, normalized, local_types[tname]),
                                    called_symbols=self._collect_call_names(member, normalized, frozenset({"call_expression"})),
                                )
                            )
                elif stmt.type == "function_definition":
                    fdecl = _find_function_declarator(stmt)
                    if fdecl is None:
                        continue
                    dn = fdecl.child_by_field_name("declarator")
                    if dn is None:
                        continue
                    raw_name = normalized[dn.start_byte : dn.end_byte].decode("utf-8", errors="replace").strip()
                    mbody = stmt.child_by_field_name("body")
                    sig_end = mbody.start_byte if mbody is not None else stmt.end_byte
                    sig = " ".join(normalized[stmt.start_byte : sig_end].decode("utf-8", errors="replace").split())
                    vis = "private" if re.match(r"^\s*static\b", sig) else "public"

                    if "::" in raw_name:
                        scope_part, mname = raw_name.rsplit("::", 1)
                        owner_simple = _strip_cpp_type_name(scope_part)
                        if owner_simple in local_types:
                            base_id = f"{file_relpath}::{owner_simple}::{mname}"
                            owner_id = f"{file_relpath}::{owner_simple}"
                            fset = local_types[owner_simple]
                            collect_all = False
                        else:
                            base_id = f"{file_relpath}::({owner_simple}).{mname}"
                            owner_id = f"*::{owner_simple}"
                            fset = set()
                            collect_all = True
                        entities.append(
                            ExtractedEntity(
                                entity_id=self._disambiguate_entity_id(base_id, counts),
                                entity_type="function",
                                name=mname,
                                visibility=vis,  # type: ignore[arg-type]
                                language=self.language_id,
                                file_path=file_relpath,
                                start_line=stmt.start_point.row + 1,
                                end_line=stmt.end_point.row + 1,
                                start_byte=stmt.start_byte,
                                end_byte=stmt.end_byte,
                                signature=sig,
                                owner_type_id=owner_id,
                                referenced_owner_fields=self._extract_method_refs(
                                    mbody,
                                    normalized,
                                    fset,
                                    collect_all_identifiers=collect_all,
                                ),
                                called_symbols=self._collect_call_names(stmt, normalized, frozenset({"call_expression"})),
                                ref_types=[owner_simple],
                            )
                        )
                    else:
                        entities.append(
                            ExtractedEntity(
                                entity_id=self._disambiguate_entity_id(f"{file_relpath}::{raw_name}", counts),
                                entity_type="function",
                                name=raw_name,
                                visibility=vis,  # type: ignore[arg-type]
                                language=self.language_id,
                                file_path=file_relpath,
                                start_line=stmt.start_point.row + 1,
                                end_line=stmt.end_point.row + 1,
                                start_byte=stmt.start_byte,
                                end_byte=stmt.end_byte,
                                signature=sig,
                                called_symbols=self._collect_call_names(stmt, normalized, frozenset({"call_expression"})),
                            )
                        )

        _visit_top(tree.root_node)
        return entities

    def extract_module_preamble_ast(self, file_relpath: str, source_bytes: bytes) -> ModulePreambleInfo:
        normalized = decode_and_normalize_source(source_bytes, file_relpath)
        tree = self.parse_bytes(normalized, file_relpath)
        imports: list[str] = []
        constants: dict[str, str] = {}

        for stmt in tree.root_node.named_children:
            if stmt.type == "preproc_include":
                imports.append(" ".join(normalized[stmt.start_byte : stmt.end_byte].decode("utf-8", errors="replace").split()))
            elif stmt.type == "preproc_def":
                name_n = stmt.child_by_field_name("name")
                if name_n is not None:
                    cname = normalized[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace")
                    constants[cname] = canonical_node_hash(stmt, normalized, skip_comment_types=self.comment_node_types)

        sorted_imports = sorted(set(imports))
        imp_hash = sha256_text("\n".join(sorted_imports))
        const_str = "\n".join(f"{k}={v}" for k, v in sorted(constants.items()))
        return ModulePreambleInfo(
            imports_hash=imp_hash,
            import_bindings=sorted_imports,
            has_wildcard_import=False,
            module_constants_hash_map=constants,
            preamble_hash=sha256_text(f"{imp_hash}\n{const_str}"),
        )

    def extract_type_fields_ast(self, file_relpath: str, source_bytes: bytes) -> dict[str, TypeFieldsInfo]:
        normalized = decode_and_normalize_source(source_bytes, file_relpath)
        tree = self.parse_bytes(normalized, file_relpath)
        result: dict[str, TypeFieldsInfo] = {}

        for stmt in iter_tree_nodes(tree.root_node):
            if stmt.type not in ("struct_specifier", "class_specifier"):
                continue
            name_n = stmt.child_by_field_name("name")
            body = stmt.child_by_field_name("body")
            if name_n is None or body is None:
                continue
            tname = normalized[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace")
            type_id = f"{file_relpath}::{tname}"
            fields = self._extract_struct_fields(body, normalized)
            bases_hash = sha256_text(tname)
            owner_hash = sha256_text(bases_hash + "\n" + "\n".join(f"{k}:{v}" for k, v in sorted(fields.items())))
            result[type_id] = TypeFieldsInfo(
                type_entity_id=type_id,
                bases_and_generics_hash=bases_hash,
                fields_hash_map=fields,
                owner_type_fields_hash=owner_hash,
                dto_summary=f"{stmt.type.split('_')[0]} {tname} {{ {', '.join(sorted(fields.keys()))} }}",
            )
        return result


class CAdapter(_BaseCCppAdapter):
    """Canonical C adapter using tree-sitter-c."""

    language_id = "c"
    file_extensions = (".c", ".h")

    def get_language_for_file(self, file_relpath: str) -> Language:
        return _C_LANGUAGE


class CppAdapter(_BaseCCppAdapter):
    """Canonical C++ adapter using tree-sitter-cpp."""

    language_id = "cpp"
    file_extensions = (".cpp", ".cc", ".cxx", ".hpp", ".hh", ".hxx")

    def get_language_for_file(self, file_relpath: str) -> Language:
        return _CPP_LANGUAGE
