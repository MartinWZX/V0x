"""Deterministic 8-language mixed fixture tests for V0x Tree-sitter adapters."""

from __future__ import annotations

from pathlib import Path

import pytest

from v0x.adapters.base import ByteEdit, NonUTF8SourceError, apply_byte_edits
from v0x.adapters.languages.python import PythonAdapter
from v0x.adapters.registry import AdapterRegistry


def test_apply_byte_edits_discards_inner_overlapping_spans() -> None:
    src = b'def f():\n    ("a" # c\n     "b"); return 1\n'
    outer_start = src.index(b'("a"')
    outer_end = src.index(b"return 1")
    inner_start = src.index(b"# c")
    inner_end = inner_start + 3

    out = apply_byte_edits(
        src,
        [
            ByteEdit(inner_start, inner_end, b" "),
            ByteEdit(outer_start, outer_end, b""),
        ],
    )
    assert out == b"def f():\n    return 1\n"
    ns: dict[str, object] = {}
    exec(compile(out, "<test>", "exec"), ns)
    assert ns["f"]() == 1  # type: ignore[operator]


def test_python_docstring_three_branch_stripping_torture_suite() -> None:
    adapter = PythonAdapter()

    # 1. Shebang + encoding + module docstring with trailing semicolon -> Branch A (NO pass, NO orphan ;)
    mod_src = (
        b"#!/usr/bin/env python3\n"
        b"# -*- coding: utf-8 -*-\n"
        b'"""module doc""";\n'
        b"X = 10\n"
    )
    mod_stripped = adapter.strip_comments_and_docs(mod_src, "mod.py")
    assert mod_stripped.startswith(b"#!/usr/bin/env python3\n# -*- coding: utf-8 -*-")
    assert b"pass" not in mod_stripped
    assert b";" not in mod_stripped
    compile(mod_stripped, "mod.py", "exec")

    # 2. Docstring-only function with trailing comment -> Branch B (inserts pass)
    only_doc_comment = (
        b"def empty_fn():\n"
        b'    """just docs"""\n'
        b"    # trailing comment\n"
    )
    s2 = adapter.strip_comments_and_docs(only_doc_comment, "f2.py")
    assert b"pass" in s2
    compile(s2, "f2.py", "exec")

    # 3. Docstring-only function with trailing semicolon -> Branch B (inserts pass, no ;)
    only_doc_semi = b'def f(): """doc""";\n'
    s3 = adapter.strip_comments_and_docs(only_doc_semi, "f3.py")
    assert b"pass" in s3 and b";" not in s3
    compile(s3, "f3.py", "exec")

    # 4. Parenthesized concatenated docstring with embedded comment + ; return 1
    paren_doc = (
        b"def f():\n"
        b'    ("line1 " # inner comment\n'
        b'     "line2"); return 1\n'
    )
    s4 = adapter.strip_comments_and_docs(paren_doc, "f4.py")
    ns4: dict[str, object] = {}
    exec(compile(s4, "f4.py", "exec"), ns4)
    assert ns4["f"]() == 1  # type: ignore[operator]

    # 5. Multiline docstring followed by `; return 42` -> zero newline replacement (no IndentationError)
    multi_semi = (
        b"def f():\n"
        b'    """line1\n'
        b'    line2"""; return 42\n'
    )
    s5 = adapter.strip_comments_and_docs(multi_semi, "f5.py")
    ns5: dict[str, object] = {}
    exec(compile(s5, "f5.py", "exec"), ns5)
    assert ns5["f"]() == 42  # type: ignore[operator]

    # 6. Horizontal whitespace before semicolon and repeated semicolons
    ws_semi = b'def f(): """doc""" ; return 7\ndef g(): """doc""";; return 9\n'
    s6 = adapter.strip_comments_and_docs(ws_semi, "f6.py")
    ns6: dict[str, object] = {}
    exec(compile(s6, "f6.py", "exec"), ns6)
    assert ns6["f"]() == 7 and ns6["g"]() == 9  # type: ignore[operator]

    # 7. Mixed concatenated_string with f-string or bytes MUST NOT be treated as docstring
    fstr_concat = b'def f(x):\n    "a" f"{x}"\n    return x\n'
    s7 = adapter.strip_comments_and_docs(fstr_concat, "f7.py")
    assert b'f"{x}"' in s7

    bytes_lit = b'def g():\n    b"raw"\n    return 1\n'
    s8 = adapter.strip_comments_and_docs(bytes_lit, "f8.py")
    assert b'b"raw"' in s8

    # 8. Non-UTF8 rejected with NonUTF8SourceError
    with pytest.raises(NonUTF8SourceError, match="NON_UTF8_SOURCE_FILE"):
        adapter.strip_comments_and_docs(b"\xff\xfeinvalid", "bad.py")


def test_python_entities_fields_overloads_and_bundled_tests() -> None:
    adapter = PythonAdapter()
    src = (
        b"from typing import TYPE_CHECKING, Protocol, overload\n"
        b"from abc import ABC, abstractmethod\n"
        b"if TYPE_CHECKING:\n"
        b"    import json\n"
        b"MAX_RETRIES = 3\n"
        b"@overload\n"
        b"def parse(x: int) -> int: ...\n"
        b"def parse(x):\n"
        b"    return _helper(x)\n"
        b"def _helper(v):\n"
        b"    return v\n"
        b"class Proto(Protocol):\n"
        b"    def run(self) -> None: ...\n"
        b"class Base(ABC):\n"
        b"    count: int\n"
        b"    label: str = 'ok'\n"
        b"    @abstractmethod\n"
        b"    def step(self) -> int: ...\n"
        b"    def concrete(self) -> int:\n"
        b"        return self.count\n"
        b"    def dynamic(self, k: str):\n"
        b"        return getattr(self, k)\n"
        b"    @property\n"
        b"    def val(self) -> int:\n"
        b"        return self.count\n"
        b"    @val.setter\n"
        b"    def val(self, v: int) -> None:\n"
        b"        self.count = v\n"
    )
    ents = {e.entity_id: e for e in adapter.extract_entities_and_calls("app/core.py", src)}

    assert "app/core.py::parse[overload#1]" in ents
    assert ents["app/core.py::parse[overload#1]"].is_abstract_or_interface is True
    assert "app/core.py::parse" in ents
    assert ents["app/core.py::parse"].is_abstract_or_interface is False
    assert ents["app/core.py::_helper"].visibility == "private"
    assert ents["app/core.py::Proto"].is_abstract_or_interface is True
    assert ents["app/core.py::Base"].is_abstract_base_with_concrete_methods is True
    assert "app/core.py::Base::val[setter]" in ents
    assert ents["app/core.py::Base::concrete"].referenced_owner_fields == ["count"]
    # Dynamic attribute access conservatively includes all owner fields (including annotation-only `count: int`)
    assert set(ents["app/core.py::Base::dynamic"].referenced_owner_fields) == {"count", "label"}

    tfields = adapter.extract_type_fields_ast("app/core.py", src)
    assert set(tfields["app/core.py::Base"].fields_hash_map.keys()) == {"count", "label"}

    pre = adapter.extract_module_preamble_ast("app/core.py", src)
    assert "MAX_RETRIES" in pre.module_constants_hash_map
    assert any("import json" in b for b in pre.import_bindings)

    # Bundled test classification protects v0x/engines/test_runner.py
    assert adapter.is_bundled_test_file("v0x/engines/test_runner.py", b"def run_sandbox(): return 1\n") is False
    assert adapter.is_bundled_test_file("tests/test_anything.py", b"x = 1\n") is True
    assert adapter.is_bundled_test_file("pkg/test_suite.py", b"import pytest\ndef test_a(): assert True\n") is True


def test_all_eight_languages_entities_skips_and_disambiguation(tmp_path: Path) -> None:
    reg = AdapterRegistry(tmp_path)
    assert reg.supported_languages() == ["c", "cpp", "go", "java", "javascript", "python", "rust", "typescript"]

    # TypeScript .tsx + abstract + directive comment + AST skip detection
    tsx_src = (
        b"// @ts-expect-error keep directive\n"
        b"export interface Runner { run(): void; }\n"
        b"export const View = () => <div>Hello</div>;\n"
        b"// it.skip('ignored in comment')\n"
        b"it.skip('real skip', () => {});\n"
    )
    ts_adapter = reg.resolve_for_file("ui/View.tsx", tsx_src)
    assert ts_adapter is not None and ts_adapter.language_id == "typescript"
    tsx_file = tmp_path / "ui" / "View.tsx"
    tsx_file.parent.mkdir(parents=True, exist_ok=True)
    tsx_file.write_bytes(tsx_src)
    assert ts_adapter.check_syntax(tmp_path, ["ui/View.tsx"]).passed is True
    assert b"@ts-expect-error" in ts_adapter.strip_comments_and_docs(tsx_src, "ui/View.tsx")
    assert ts_adapter.detect_ast_skip_markers(tsx_src, "ui/View.tsx") == ["it.skip"]
    ts_ents = {e.entity_id: e for e in ts_adapter.extract_entities_and_calls("ui/View.tsx", tsx_src)}
    assert "ui/View.tsx::View" in ts_ents and ts_ents["ui/View.tsx::View"].visibility == "public"

    # Go cross-file generic pointer receiver + //go: directive + Skip detection
    go_src = (
        b"package srv\n"
        b"//go:embed assets\n"
        b"func (s *Server[T]) Handle(x int) int { return s.port + x }\n"
        b"func helper() { t.Skip(\"skip\") }\n"
    )
    go_adapter = reg.resolve_for_file("srv/handler.go", go_src)
    assert go_adapter is not None and go_adapter.language_id == "go"
    assert b"//go:embed" in go_adapter.strip_comments_and_docs(go_src, "srv/handler.go")
    go_ents = {e.entity_id: e for e in go_adapter.extract_entities_and_calls("srv/handler.go", go_src)}
    assert "srv/handler.go::(Server).Handle" in go_ents
    assert go_ents["srv/handler.go::(Server).Handle"].owner_type_id == "*::Server"
    assert go_ents["srv/handler.go::(Server).Handle"].referenced_owner_fields == ["port"]
    assert go_ents["srv/handler.go::helper"].visibility == "private"
    assert go_adapter.detect_ast_skip_markers(go_src, "srv/handler.go") == ["t.Skip"]

    # Rust generic scoped trait impl -> public + [Display] simple name + #[ignore]
    rs_src = (
        b"impl std::fmt::Display for Vec<String> {\n"
        b"    fn fmt(&self) -> usize { self.len }\n"
        b"}\n"
        b"#[ignore]\n"
        b"fn skipped_test() {}\n"
    )
    rs_adapter = reg.resolve_for_file("src/fmt_impl.rs", rs_src)
    assert rs_adapter is not None and rs_adapter.language_id == "rust"
    rs_ents = {e.entity_id: e for e in rs_adapter.extract_entities_and_calls("src/fmt_impl.rs", rs_src)}
    assert "src/fmt_impl.rs::(Vec).[Display]fmt" in rs_ents
    assert rs_ents["src/fmt_impl.rs::(Vec).[Display]fmt"].visibility == "public"
    assert rs_ents["src/fmt_impl.rs::(Vec).[Display]fmt"].owner_type_id == "*::Vec"
    assert rs_adapter.detect_ast_skip_markers(rs_src, "src/fmt_impl.rs") == ["#[ignore]"]

    # Java implicit field access + @Disabled
    java_src = (
        b"public class Calc {\n"
        b"    private int base;\n"
        b"    public int add(int x) { return base + x; }\n"
        b"    @Disabled\n"
        b"    void ignored() {}\n"
        b"}\n"
    )
    java_adapter = reg.resolve_for_file("src/Calc.java", java_src)
    assert java_adapter is not None
    java_ents = {e.entity_id: e for e in java_adapter.extract_entities_and_calls("src/Calc.java", java_src)}
    assert "base" in java_ents["src/Calc.java::Calc::add"].referenced_owner_fields
    assert java_adapter.detect_ast_skip_markers(java_src, "src/Calc.java") == ["@Disabled"]

    # C vs C++ .h disambiguation and C++ out-of-line method
    c_hdr = b"struct Point { int x; int y; };\n"
    cpp_hdr = b"namespace Ns { template<typename T> class Box { public: T val; }; }\n"
    assert reg.resolve_for_file("inc/a.h", c_hdr).language_id == "c"  # type: ignore[union-attr]
    assert reg.resolve_for_file("inc/b.h", cpp_hdr).language_id == "cpp"  # type: ignore[union-attr]

    cpp_src = b"int Ns::Box<int>::get() { GTEST_SKIP(); return 1; }\n"
    cpp_adapter = reg.resolve_for_file("src/box.cpp", cpp_src)
    assert cpp_adapter is not None
    cpp_ents = {e.entity_id: e for e in cpp_adapter.extract_entities_and_calls("src/box.cpp", cpp_src)}
    assert "src/box.cpp::(Box).get" in cpp_ents
    assert cpp_ents["src/box.cpp::(Box).get"].owner_type_id == "*::Box"
    assert cpp_adapter.detect_ast_skip_markers(cpp_src, "src/box.cpp") == ["GTEST_SKIP"]

    # Python AST skip markers ignore comments & string literals
    py_skip_src = (
        b'# @pytest.mark.skip("in comment")\n'
        b'NOTE = "pytest.skip(\'in string\')"\n'
        b"@pytest.mark.xfail(reason='known')\n"
        b"def test_x():\n"
        b"    pytest.skip('real')\n"
    )
    py_adapter = reg.get_by_language("python")
    assert py_adapter is not None
    assert py_adapter.detect_ast_skip_markers(py_skip_src, "t.py") == ["@pytest.mark.xfail", "pytest.skip"]


def test_rust_inline_cfg_test_and_test_attr_stripping(tmp_path: Path) -> None:
    reg = AdapterRegistry(tmp_path)
    rs_adapter = reg.get_by_language("rust")
    assert rs_adapter is not None

    src = (
        b"// business logic\n"
        b"pub fn add(a: i32, b: i32) -> i32 { a + b }\n\n"
        b"#[cfg(test)]\n"
        b"#[allow(dead_code)]\n"
        b"mod tests {\n"
        b"    use super::*;\n"
        b"    #[test]\n"
        b"    fn test_add() { assert_eq!(add(1, 2), 3); }\n"
        b"}\n\n"
        b"#[tokio::test]\n"
        b"async fn async_test() { assert_eq!(add(2, 2), 4); }\n"
    )
    stripped = rs_adapter.strip_comments_and_docs(src, "src/lib.rs")
    assert b"pub fn add" in stripped
    assert b"mod tests" not in stripped
    assert b"test_add" not in stripped
    assert b"async_test" not in stripped

    out_f = tmp_path / "src" / "lib.rs"
    out_f.parent.mkdir(parents=True, exist_ok=True)
    out_f.write_bytes(stripped)
    assert rs_adapter.check_syntax(tmp_path, ["src/lib.rs"]).passed is True

    # Bundled test files preserve #[test] bodies for sandbox token/invocation inspection
    kept_test = rs_adapter.strip_comments_and_docs(src, "tests/integration_test.rs")
    assert b"test_add" in kept_test

