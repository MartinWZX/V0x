"""Abstract LanguageAdapter contract and overlap-safe byte editing primitives."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Sequence

from tree_sitter import Language


class NonUTF8SourceError(ValueError):
    """Raised when a source file cannot be decoded as valid UTF-8."""

    code = "NON_UTF8_SOURCE_FILE"


@dataclass(frozen=True)
class ByteEdit:
    """Single half-open byte span replacement [start_byte, end_byte)."""

    start_byte: int
    end_byte: int
    replacement: bytes


def apply_byte_edits(source_bytes: bytes, edits: Sequence[ByteEdit]) -> bytes:
    """Apply byte edits deterministically, discarding inner spans covered by outer edits."""
    if not edits:
        return source_bytes

    ordered = sorted(
        (e for e in edits if 0 <= e.start_byte <= e.end_byte <= len(source_bytes)),
        key=lambda e: (e.start_byte, -(e.end_byte - e.start_byte)),
    )
    accepted: list[ByteEdit] = []
    last_end = -1
    for edit in ordered:
        if edit.start_byte < last_end:
            # Covered or overlapped by an outer span already selected
            continue
        accepted.append(edit)
        last_end = edit.end_byte

    buf = bytearray(source_bytes)
    for edit in reversed(accepted):
        buf[edit.start_byte : edit.end_byte] = edit.replacement
    return bytes(buf)


def decode_and_normalize_source(source_bytes: bytes, file_relpath: str = "<source>") -> bytes:
    """Validate UTF-8, strip UTF-8 BOM, and normalize CRLF/CR line endings to LF."""
    try:
        text = source_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise NonUTF8SourceError(f"NON_UTF8_SOURCE_FILE: {file_relpath}: {exc}") from exc
    if text.startswith("\ufeff"):
        text = text[1:]
    if "\r" in text:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text.encode("utf-8")


@dataclass
class ExtractedEntity:
    """Deterministic AST entity extracted from a single source file."""

    entity_id: str
    entity_type: Literal["function", "type_container"]
    name: str
    visibility: Literal["public", "private"]
    language: str
    file_path: str
    start_line: int
    end_line: int
    start_byte: int
    end_byte: int
    signature: str
    is_abstract_or_interface: bool = False
    is_abstract_base_with_concrete_methods: bool = False
    owner_type_id: str | None = None
    referenced_owner_fields: list[str] = field(default_factory=list)
    called_symbols: list[str] = field(default_factory=list)
    ref_types: list[str] = field(default_factory=list)
    local_variables: list[tuple[str, int]] = field(default_factory=list)


@dataclass
class ModulePreambleInfo:
    """Module-level atomic imports and constants AST fingerprint data."""

    imports_hash: str
    import_bindings: list[str] = field(default_factory=list)
    has_wildcard_import: bool = False
    module_constants_hash_map: dict[str, str] = field(default_factory=dict)
    preamble_hash: str = ""


@dataclass
class TypeFieldsInfo:
    """Per-type container base classes, field AST hash map, and minimal DTO text."""

    type_entity_id: str
    bases_and_generics_hash: str
    fields_hash_map: dict[str, str] = field(default_factory=dict)
    owner_type_fields_hash: str = ""
    dto_summary: str = ""


@dataclass
class SyntaxCheckResult:
    """Zero-write syntax verification outcome."""

    passed: bool
    errors: list[str] = field(default_factory=list)


@dataclass
class SandboxRuntimeInfo:
    """Prepared external sandbox environment metadata for a target language."""

    language: str
    sandbox_dir: Path
    deps_manifest_hash: str
    venv_python: Path | None = None
    env_overrides: dict[str, str] = field(default_factory=dict)
    available_test_runners: list[str] = field(default_factory=list)


class LanguageAdapter(ABC):
    """Abstract language adapter implemented via precompiled Tree-sitter grammars."""

    language_id: str
    file_extensions: tuple[str, ...]

    @abstractmethod
    def get_language_for_file(self, file_relpath: str) -> Language:
        """Return Tree-sitter Language object for the given relative file path."""

    @abstractmethod
    def strip_comments_and_docs(self, source_bytes: bytes, file_relpath: str = "") -> bytes:
        """Strip comments and docstrings cleanly without breaking syntax or indentation."""

    @abstractmethod
    def check_syntax(self, worktree_path: Path, file_relpaths: Sequence[str]) -> SyntaxCheckResult:
        """Perform zero-write syntax validation across the provided relative paths."""

    @abstractmethod
    def is_bundled_test_file(self, file_relpath: str, source_bytes: bytes) -> bool:
        """Return True if the file is a bundled test file (never misclassifying business modules)."""

    @abstractmethod
    def detect_ast_skip_markers(self, source_bytes: bytes, file_relpath: str = "") -> list[str]:
        """Detect real AST-level skipped/xfail test markers ignoring comments and string literals."""

    @abstractmethod
    def extract_entities_and_calls(self, file_relpath: str, source_bytes: bytes) -> list[ExtractedEntity]:
        """Extract all top-level/member functions, type containers, visibility, and direct call names."""

    @abstractmethod
    def extract_module_preamble_ast(self, file_relpath: str, source_bytes: bytes) -> ModulePreambleInfo:
        """Extract atomic imports and module-level constants hash map."""

    @abstractmethod
    def extract_type_fields_ast(self, file_relpath: str, source_bytes: bytes) -> dict[str, TypeFieldsInfo]:
        """Extract bases/generics and per-field AST hashes for every type container in file."""

    @abstractmethod
    def prepare_sandbox_env(self, worktree_path: Path, external_sandbox_dir: Path) -> SandboxRuntimeInfo:
        """Prepare or reuse an isolated external runtime environment without installing the target package."""

    def default_test_command(self, worktree_path: Path) -> list[str]:
        """Return default test command for this language."""
        return []
