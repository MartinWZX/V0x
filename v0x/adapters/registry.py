"""Central registry of the 8 canonical LanguageAdapters plus .v0x-adapters.yaml extensions."""

from __future__ import annotations

from pathlib import Path
import yaml

from v0x.adapters.base import LanguageAdapter
from v0x.adapters.languages.c_cpp import CAdapter, CppAdapter, is_cpp_header
from v0x.adapters.languages.go import GoAdapter
from v0x.adapters.languages.java import JavaAdapter
from v0x.adapters.languages.python import PythonAdapter
from v0x.adapters.languages.rust import RustAdapter
from v0x.adapters.languages.typescript import JavaScriptAdapter, TypeScriptAdapter


class AdapterRegistry:
    """Maps canonical language IDs and file paths to LanguageAdapter instances."""

    def __init__(self, repo_root: Path | None = None) -> None:
        self._by_lang: dict[str, LanguageAdapter] = {}
        self._by_ext: dict[str, LanguageAdapter] = {}
        self._custom_test_commands: dict[str, list[str]] = {}

        for adapter in (
            PythonAdapter(),
            TypeScriptAdapter(),
            JavaScriptAdapter(),
            GoAdapter(),
            RustAdapter(),
            JavaAdapter(),
            CAdapter(),
            CppAdapter(),
        ):
            self.register(adapter)

        if repo_root is not None:
            self._load_custom_config(Path(repo_root))

    def register(self, adapter: LanguageAdapter) -> None:
        lang = adapter.language_id.lower()
        self._by_lang[lang] = adapter
        for ext in adapter.file_extensions:
            self._by_ext[ext.lower()] = adapter

    def _load_custom_config(self, repo_root: Path) -> None:
        cfg_path = repo_root / ".v0x-adapters.yaml"
        if not cfg_path.is_file():
            return
        data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            return
        ext_map = data.get("extensions", {})
        if isinstance(ext_map, dict):
            for ext, lang_id in ext_map.items():
                if isinstance(ext, str) and isinstance(lang_id, str):
                    target = self._by_lang.get(lang_id.lower())
                    if target is not None:
                        norm_ext = ext.lower() if ext.startswith(".") else f".{ext.lower()}"
                        self._by_ext[norm_ext] = target
        test_cmds = data.get("test_commands", {})
        if isinstance(test_cmds, dict):
            for lang_id, cmd in test_cmds.items():
                if isinstance(lang_id, str) and isinstance(cmd, list):
                    self._custom_test_commands[lang_id.lower()] = [str(c) for c in cmd]

    def supported_languages(self) -> list[str]:
        return sorted(self._by_lang.keys())

    def get_by_language(self, language_id: str) -> LanguageAdapter | None:
        return self._by_lang.get(language_id.lower())

    def resolve_for_file(
        self,
        file_relpath: str,
        source_bytes: bytes | None = None,
    ) -> LanguageAdapter | None:
        ext = Path(file_relpath).suffix.lower()
        if not ext:
            return None
        if ext == ".h" and source_bytes is not None and is_cpp_header(source_bytes):
            return self._by_lang["cpp"]
        return self._by_ext.get(ext)

    def default_test_command_for_language(self, language_id: str, worktree_path: Path) -> list[str]:
        low = language_id.lower()
        if low in self._custom_test_commands:
            return list(self._custom_test_commands[low])
        adapter = self._by_lang.get(low)
        if adapter is None:
            return []
        return adapter.default_test_command(worktree_path)
