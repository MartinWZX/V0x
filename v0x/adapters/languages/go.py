"""Go Tree-sitter language adapter with cross-file receiver methods and gofmt check."""

from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess

from tree_sitter import Language, Node
import tree_sitter_go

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

_GO_LANGUAGE = Language(tree_sitter_go.language())
_GO_DIRECTIVE_RE = re.compile(r"^//(?:go:|export\b|\s*\+build\b)")


def _go_visibility(name: str) -> str:
    return "public" if name and name[0].isupper() else "private"


def _strip_go_receiver_type(raw: str) -> str:
    cleaned = raw.strip().lstrip("*").strip()
    if "[" in cleaned:
        cleaned = cleaned.split("[", 1)[0].strip()
    return cleaned.split(".")[-1]


class GoAdapter(TreeSitterAdapter):
    """Canonical Go adapter using tree-sitter-go."""

    language_id = "go"
    file_extensions = (".go",)
    comment_node_types = frozenset({"comment"})
    manifest_filenames = ("go.mod", "go.sum")

    def get_language_for_file(self, file_relpath: str) -> Language:
        return _GO_LANGUAGE

    def _is_preserved_directive_comment(self, text: str, node: Node) -> bool:
        return bool(_GO_DIRECTIVE_RE.match(text.strip()))

    def _extra_syntax_checks(self, file_relpath: str, normalized_bytes: bytes) -> list[str]:
        gofmt = shutil.which("gofmt")
        if not gofmt:
            return []
        proc = subprocess.run(
            [gofmt, "-e"],
            input=normalized_bytes.decode("utf-8", errors="replace"),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if proc.returncode != 0 and proc.stderr.strip():
            return [f"{file_relpath}: gofmt error: {proc.stderr.strip()}"]
        return []

    def is_bundled_test_file(self, file_relpath: str, source_bytes: bytes) -> bool:
        return file_relpath.replace("\\", "/").endswith("_test.go")

    def detect_ast_skip_markers(self, source_bytes: bytes, file_relpath: str = "") -> list[str]:
        normalized = decode_and_normalize_source(source_bytes, file_relpath or "<go>")
        tree = self.parse_bytes(normalized, file_relpath)
        markers: list[str] = []
        seen: set[str] = set()
        for node in iter_tree_nodes(tree.root_node):
            if node.type == "call_expression":
                fn = node.child_by_field_name("function")
                if fn is not None:
                    txt = normalized[fn.start_byte : fn.end_byte].decode("utf-8", errors="replace").strip()
                    if re.search(r"\.Skip(?:f|Now)?$", txt) and txt not in seen:
                        seen.add(txt)
                        markers.append(txt)
        return markers

    def _extract_receiver(self, method_node: Node, source_bytes: bytes) -> tuple[str | None, str | None]:
        recv = method_node.child_by_field_name("receiver")
        if recv is None:
            return None, None
        for ch in recv.named_children:
            if ch.type == "parameter_declaration":
                name_n = ch.child_by_field_name("name")
                type_n = ch.child_by_field_name("type")
                rvar = (
                    source_bytes[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace").strip()
                    if name_n is not None
                    else None
                )
                if type_n is not None:
                    raw_t = source_bytes[type_n.start_byte : type_n.end_byte].decode("utf-8", errors="replace")
                    return rvar, _strip_go_receiver_type(raw_t)
        return None, None

    def _extract_receiver_fields(self, body: Node | None, rvar: str | None, source_bytes: bytes) -> list[str]:
        if body is None or not rvar:
            return []
        fields: set[str] = set()
        for sub in iter_tree_nodes(body):
            if sub.type == "selector_expression":
                op = sub.child_by_field_name("operand")
                fld = sub.child_by_field_name("field")
                if op is not None and fld is not None:
                    if source_bytes[op.start_byte : op.end_byte].decode("utf-8", errors="replace").strip() == rvar:
                        fields.add(source_bytes[fld.start_byte : fld.end_byte].decode("utf-8", errors="replace").strip())
        return sorted(fields)

    def extract_entities_and_calls(self, file_relpath: str, source_bytes: bytes) -> list[ExtractedEntity]:
        normalized = decode_and_normalize_source(source_bytes, file_relpath)
        tree = self.parse_bytes(normalized, file_relpath)
        entities: list[ExtractedEntity] = []
        local_types: set[str] = set()

        # Pass 1: collect local types in this file
        for stmt in tree.root_node.named_children:
            if stmt.type == "type_declaration":
                for spec in stmt.named_children:
                    if spec.type == "type_spec":
                        name_n = spec.child_by_field_name("name")
                        type_n = spec.child_by_field_name("type")
                        if name_n is None:
                            continue
                        tname = normalized[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace")
                        local_types.add(tname)
                        is_iface = type_n is not None and type_n.type == "interface_type"
                        sig = " ".join(normalized[spec.start_byte : spec.end_byte].decode("utf-8", errors="replace").split())[:160]
                        entities.append(
                            ExtractedEntity(
                                entity_id=f"{file_relpath}::{tname}",
                                entity_type="type_container",
                                name=tname,
                                visibility=_go_visibility(tname),  # type: ignore[arg-type]
                                language=self.language_id,
                                file_path=file_relpath,
                                start_line=spec.start_point.row + 1,
                                end_line=spec.end_point.row + 1,
                                start_byte=spec.start_byte,
                                end_byte=spec.end_byte,
                                signature=sig,
                                is_abstract_or_interface=is_iface,
                            )
                        )

        # Pass 2: collect functions and methods
        for stmt in tree.root_node.named_children:
            if stmt.type == "function_declaration":
                name_n = stmt.child_by_field_name("name")
                if name_n is None:
                    continue
                fname = normalized[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace")
                body = stmt.child_by_field_name("body")
                sig_end = body.start_byte if body is not None else stmt.end_byte
                sig = " ".join(normalized[stmt.start_byte : sig_end].decode("utf-8", errors="replace").split())
                entities.append(
                    ExtractedEntity(
                        entity_id=f"{file_relpath}::{fname}",
                        entity_type="function",
                        name=fname,
                        visibility=_go_visibility(fname),  # type: ignore[arg-type]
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
            elif stmt.type == "method_declaration":
                name_n = stmt.child_by_field_name("name")
                if name_n is None:
                    continue
                mname = normalized[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace")
                rvar, rtype = self._extract_receiver(stmt, normalized)
                body = stmt.child_by_field_name("body")
                sig_end = body.start_byte if body is not None else stmt.end_byte
                sig = " ".join(normalized[stmt.start_byte : sig_end].decode("utf-8", errors="replace").split())
                if rtype and rtype in local_types:
                    eid = f"{file_relpath}::{rtype}::{mname}"
                    owner_id = f"{file_relpath}::{rtype}"
                    ref_types = [rtype]
                elif rtype:
                    eid = f"{file_relpath}::({rtype}).{mname}"
                    owner_id = f"*::{rtype}"
                    ref_types = [rtype]
                else:
                    eid = f"{file_relpath}::{mname}"
                    owner_id = None
                    ref_types = []
                entities.append(
                    ExtractedEntity(
                        entity_id=eid,
                        entity_type="function",
                        name=mname,
                        visibility=_go_visibility(mname),  # type: ignore[arg-type]
                        language=self.language_id,
                        file_path=file_relpath,
                        start_line=stmt.start_point.row + 1,
                        end_line=stmt.end_point.row + 1,
                        start_byte=stmt.start_byte,
                        end_byte=stmt.end_byte,
                        signature=sig,
                        owner_type_id=owner_id,
                        referenced_owner_fields=self._extract_receiver_fields(body, rvar, normalized),
                        called_symbols=self._collect_call_names(stmt, normalized, frozenset({"call_expression"})),
                        ref_types=ref_types,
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
            if stmt.type == "import_declaration":
                for sub in iter_tree_nodes(stmt):
                    if sub.type == "import_spec":
                        txt = " ".join(normalized[sub.start_byte : sub.end_byte].decode("utf-8", errors="replace").split())
                        imports.append(txt)
                        if txt.startswith(". "):
                            has_wildcard = True
            elif stmt.type in ("const_declaration", "var_declaration"):
                for spec in stmt.named_children:
                    if spec.type in ("const_spec", "var_spec"):
                        name_n = spec.child_by_field_name("name")
                        if name_n is not None:
                            cname = normalized[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace")
                            constants[cname] = canonical_node_hash(spec, normalized, skip_comment_types=self.comment_node_types)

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
            if stmt.type != "type_declaration":
                continue
            for spec in stmt.named_children:
                if spec.type != "type_spec":
                    continue
                name_n = spec.child_by_field_name("name")
                type_n = spec.child_by_field_name("type")
                if name_n is None or type_n is None or type_n.type != "struct_type":
                    continue
                tname = normalized[name_n.start_byte : name_n.end_byte].decode("utf-8", errors="replace")
                type_id = f"{file_relpath}::{tname}"
                fields: dict[str, str] = {}
                dto_lines = [f"type {tname} struct {{"]
                for sub in iter_tree_nodes(type_n):
                    if sub.type == "field_declaration":
                        fn = sub.child_by_field_name("name")
                        if fn is not None:
                            fname = normalized[fn.start_byte : fn.end_byte].decode("utf-8", errors="replace")
                            fields[fname] = canonical_node_hash(sub, normalized, skip_comment_types=self.comment_node_types)
                            dto_lines.append("  " + normalized[sub.start_byte : sub.end_byte].decode("utf-8", errors="replace").strip())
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
        return ["go", "test", "./..."]
