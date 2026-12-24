"""Rust Tree-sitter language adapter with trait impl visibility and simple trait names."""

from __future__ import annotations

from pathlib import Path
import re

from tree_sitter import Language, Node
import tree_sitter_rust

from v0x.adapters.base import (
    ByteEdit,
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

_RUST_LANGUAGE = Language(tree_sitter_rust.language())
_RUST_INLINE_TEST_ATTR_RE = re.compile(r"#\[\s*(?:cfg\s*\(\s*test\s*\)|(?:\w+::)*test\b)")


def _rust_simple_ident(raw: str) -> str:
    """Strip generics and module paths, keeping only the trailing simple identifier."""
    cleaned = raw.strip()
    # Strip trailing generic arguments <...> iteratively
    while "<" in cleaned:
        cleaned = re.sub(r"<[^<>]*>", "", cleaned)
    cleaned = cleaned.strip().lstrip("&").strip()
    if cleaned.startswith("mut "):
        cleaned = cleaned[4:].strip()
    return cleaned.split("::")[-1].strip()


def _has_pub_modifier(node: Node, source_bytes: bytes) -> bool:
    for ch in node.children:
        if ch.type == "visibility_modifier":
            txt = source_bytes[ch.start_byte : ch.end_byte].decode("utf-8", errors="replace").strip()
            return txt.startswith("pub")
    return False


class RustAdapter(TreeSitterAdapter):
    """Canonical Rust adapter using tree-sitter-rust."""

    language_id = "rust"
    file_extensions = (".rs",)
    comment_node_types = frozenset({"line_comment", "block_comment"})
    manifest_filenames = ("Cargo.toml", "Cargo.lock")

    def get_language_for_file(self, file_relpath: str) -> Language:
        return _RUST_LANGUAGE

    def is_bundled_test_file(self, file_relpath: str, source_bytes: bytes) -> bool:
        norm = file_relpath.replace("\\", "/")
        parts = norm.split("/")
        return any(seg == "tests" for seg in parts[:-1]) or parts[-1].endswith("_test.rs")

    def _extra_strip_edits(self, root: Node, source_bytes: bytes, file_relpath: str) -> list[ByteEdit]:
        if file_relpath.startswith("<") or self.is_bundled_test_file(file_relpath, source_bytes):
            return []
        edits: list[ByteEdit] = []

        def _scan_container(container: Node) -> None:
            children = list(container.children)
            i = 0
            n = len(children)
            while i < n:
                ch = children[i]
                if ch.type == "attribute_item":
                    attr_start = ch.start_byte
                    is_test_item = False
                    j = i
                    while j < n and children[j].type in ("attribute_item", "line_comment", "block_comment"):
                        if children[j].type == "attribute_item":
                            txt = source_bytes[children[j].start_byte : children[j].end_byte].decode(
                                "utf-8", errors="replace"
                            )
                            if _RUST_INLINE_TEST_ATTR_RE.search(txt):
                                is_test_item = True
                        j += 1
                    if is_test_item and j < n and children[j].type in ("mod_item", "function_item"):
                        span_end = children[j].end_byte
                        nl_count = source_bytes[attr_start:span_end].count(b"\n")
                        edits.append(ByteEdit(attr_start, span_end, b"\n" * nl_count))
                        i = j + 1
                        continue
                if ch.type == "mod_item":
                    body = ch.child_by_field_name("body")
                    if body is not None:
                        _scan_container(body)
                i += 1

        _scan_container(root)
        return edits

    def detect_ast_skip_markers(self, source_bytes: bytes, file_relpath: str = "") -> list[str]:
        normalized = decode_and_normalize_source(source_bytes, file_relpath or "<rust>")
        tree = self.parse_bytes(normalized, file_relpath)
        markers: list[str] = []
        seen: set[str] = set()
        for node in iter_tree_nodes(tree.root_node):
            if node.type == "attribute_item":
                txt = normalized[node.start_byte : node.end_byte].decode("utf-8", errors="replace").strip()
                if re.search(r"#\[\s*ignore(?:\s*=|\s*\(|\s*\])", txt) and "#[ignore]" not in seen:
                    seen.add("#[ignore]")
                    markers.append("#[ignore]")
        return markers

    def _extract_self_fields(self, body: Node | None, source_bytes: bytes) -> list[str]:
        if body is None:
            return []
        fields: set[str] = set()
        for sub in iter_tree_nodes(body):
            if sub.type == "field_expression":
                val = sub.child_by_field_name("value")
                fld = sub.child_by_field_name("field")
                if val is not None and fld is not None:
                    if source_bytes[val.start_byte : val.end_byte].decode("utf-8", errors="replace").strip() == "self":
                        fields.add(source_bytes[fld.start_byte : fld.end_byte].decode("utf-8", errors="replace").strip())
        return sorted(fields)

    def extract_entities_and_calls(self, file_relpath: str, source_bytes: bytes) -> list[ExtractedEntity]:
        normalized = decode_and_normalize_source(source_bytes, file_relpath)
        tree = self.parse_bytes(normalized, file_relpath)
        entities: list[ExtractedEntity] = []
        local_types: set[str] = set()
        counts: dict[str, int] = {}

        # Pass 1: collect local structs, enums, traits
        for stmt in tree.root_node.named_children:
            if stmt.type in ("struct_item", "enum_item", "trait_item"):
                name_n = stmt.child_by_field_name("name")
                if name_n is None:
                    continue
                tname = normalized[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace")
                local_types.add(tname)
                vis = "public" if _has_pub_modifier(stmt, normalized) else "private"
                sig = " ".join(normalized[stmt.start_byte : stmt.end_byte].decode("utf-8", errors="replace").split())[:160]
                entities.append(
                    ExtractedEntity(
                        entity_id=f"{file_relpath}::{tname}",
                        entity_type="type_container",
                        name=tname,
                        visibility=vis,  # type: ignore[arg-type]
                        language=self.language_id,
                        file_path=file_relpath,
                        start_line=stmt.start_point.row + 1,
                        end_line=stmt.end_point.row + 1,
                        start_byte=stmt.start_byte,
                        end_byte=stmt.end_byte,
                        signature=sig,
                        is_abstract_or_interface=stmt.type == "trait_item",
                    )
                )

        # Pass 2: collect free functions and impl methods
        for stmt in tree.root_node.named_children:
            if stmt.type == "function_item":
                name_n = stmt.child_by_field_name("name")
                if name_n is None:
                    continue
                fname = normalized[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace")
                body = stmt.child_by_field_name("body")
                sig_end = body.start_byte if body is not None else stmt.end_byte
                sig = " ".join(normalized[stmt.start_byte : sig_end].decode("utf-8", errors="replace").split())
                vis = "public" if _has_pub_modifier(stmt, normalized) else "private"
                entities.append(
                    ExtractedEntity(
                        entity_id=self._disambiguate_entity_id(f"{file_relpath}::{fname}", counts),
                        entity_type="function",
                        name=fname,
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
            elif stmt.type == "impl_item":
                trait_n = stmt.child_by_field_name("trait")
                type_n = stmt.child_by_field_name("type")
                body = stmt.child_by_field_name("body")
                if type_n is None or body is None:
                    continue
                target_type = _rust_simple_ident(normalized[type_n.start_byte : type_n.end_byte].decode("utf-8", errors="replace"))
                trait_simple = (
                    _rust_simple_ident(normalized[trait_n.start_byte : trait_n.end_byte].decode("utf-8", errors="replace"))
                    if trait_n is not None
                    else None
                )
                is_local = target_type in local_types
                owner_id = f"{file_relpath}::{target_type}" if is_local else f"*::{target_type}"

                for item in body.named_children:
                    if item.type != "function_item":
                        continue
                    mname_n = item.child_by_field_name("name")
                    if mname_n is None:
                        continue
                    mname = normalized[mname_n.start_byte : mname_n.end_byte].decode("utf-8", errors="replace")
                    mbody = item.child_by_field_name("body")
                    sig_end = mbody.start_byte if mbody is not None else item.end_byte
                    sig = " ".join(normalized[item.start_byte : sig_end].decode("utf-8", errors="replace").split())

                    # Rust trait impl methods are ALWAYS public, with simple [TraitName] prefix
                    if trait_simple:
                        vis = "public"
                        base_id = (
                            f"{file_relpath}::{target_type}::[{trait_simple}]{mname}"
                            if is_local
                            else f"{file_relpath}::({target_type}).[{trait_simple}]{mname}"
                        )
                    else:
                        vis = "public" if _has_pub_modifier(item, normalized) else "private"
                        base_id = (
                            f"{file_relpath}::{target_type}::{mname}"
                            if is_local
                            else f"{file_relpath}::({target_type}).{mname}"
                        )
                    entities.append(
                        ExtractedEntity(
                            entity_id=self._disambiguate_entity_id(base_id, counts),
                            entity_type="function",
                            name=mname,
                            visibility=vis,  # type: ignore[arg-type]
                            language=self.language_id,
                            file_path=file_relpath,
                            start_line=item.start_point.row + 1,
                            end_line=item.end_point.row + 1,
                            start_byte=item.start_byte,
                            end_byte=item.end_byte,
                            signature=sig,
                            owner_type_id=owner_id,
                            referenced_owner_fields=self._extract_self_fields(mbody, normalized),
                            called_symbols=self._collect_call_names(item, normalized, frozenset({"call_expression"})),
                            ref_types=[target_type],
                        )
                    )
        return entities

    def extract_module_preamble_ast(self, file_relpath: str, source_bytes: bytes) -> ModulePreambleInfo:
        normalized = decode_and_normalize_source(source_bytes, file_relpath)
        tree = self.parse_bytes(normalized, file_relpath)
        imports: list[str] = []
        has_wildcard = False
        constants: dict[str, str] = {}

        for stmt in tree.root_node.named_children:
            if stmt.type == "use_declaration":
                txt = " ".join(normalized[stmt.start_byte : stmt.end_byte].decode("utf-8", errors="replace").split())
                imports.append(txt)
                if "::*" in txt:
                    has_wildcard = True
            elif stmt.type in ("const_item", "static_item"):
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
            has_wildcard_import=has_wildcard,
            module_constants_hash_map=constants,
            preamble_hash=sha256_text(f"{imp_hash}\n{const_str}"),
        )

    def extract_type_fields_ast(self, file_relpath: str, source_bytes: bytes) -> dict[str, TypeFieldsInfo]:
        normalized = decode_and_normalize_source(source_bytes, file_relpath)
        tree = self.parse_bytes(normalized, file_relpath)
        result: dict[str, TypeFieldsInfo] = {}

        for stmt in tree.root_node.named_children:
            if stmt.type != "struct_item":
                continue
            name_n = stmt.child_by_field_name("name")
            body = stmt.child_by_field_name("body")
            if name_n is None:
                continue
            tname = normalized[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace")
            type_id = f"{file_relpath}::{tname}"
            fields: dict[str, str] = {}
            dto_lines = [f"struct {tname} {{"]
            if body is not None:
                for fd in body.named_children:
                    if fd.type == "field_declaration":
                        fn = fd.child_by_field_name("name")
                        if fn is not None:
                            fname = normalized[fn.start_byte : fn.end_byte].decode("utf-8", errors="replace")
                            fields[fname] = canonical_node_hash(fd, normalized, skip_comment_types=self.comment_node_types)
                            dto_lines.append("  " + normalized[fd.start_byte : fd.end_byte].decode("utf-8", errors="replace").strip())
            dto_lines.append("}")
            bases_hash = sha256_text(tname)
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
        return ["cargo", "test"]
