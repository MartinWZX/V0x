"""Deterministic tests for diff_engine and external sandbox test_runner (6-layer verifier)."""

from __future__ import annotations

from pathlib import Path
import sys

import pytest

from v0x.core.schemas import (
    BoundarySpec,
    FunctionSpec,
    MockInspectionResult,
    ModuleSpec,
    PRDSpec,
    SemanticVerdict,
    TestCaseExecution,
    TestTier,
    TierTestReport,
)
from v0x.engines.diff_engine import (
    build_compressed_vn_summary,
    build_patch_work_order,
    collapse_private_helpers,
    compute_full_repo_freeze_closure,
    compute_structural_diffs,
    find_reachable_private_helpers,
)
from v0x.engines.test_runner import (
    SandboxError,
    extract_inline_snippets,
    run_sandbox_command,
    strip_runner_prefix,
    validate_and_parse_command,
    verify_tier_test_report,
)
from v0x.infra.ast_indexer import index_repository_ast


def test_cycle_safe_collapse_and_leak_free_cross_module_freeze_closure(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "helpers.py").write_text(
        "def _cross_priv(x):\n    return _cycle_a(x)\n"
        "def _cycle_a(x):\n    return _cycle_b(x)\n"
        "def _cycle_b(x):\n    return target_pub(x)\n"
        "def target_pub(x):\n    return x + 1\n"
        "def _dead_priv(x):\n    return x\n",
        encoding="utf-8",
    )
    (repo / "app.py").write_text(
        "from helpers import _cross_priv\n"
        "class Service:\n"
        "    def ok_method(self, x):\n        return _cross_priv(x)\n"
        "    def fail_method(self, x):\n        return _only_for_fail(x)\n"
        "def _only_for_fail(x):\n    return x * 2\n",
        encoding="utf-8",
    )

    idx = index_repository_ast(repo)

    # Cycle-safe collapse penetrates _cross_priv -> _cycle_a -> _cycle_b -> target_pub cleanly
    collapsed = collapse_private_helpers(
        "app.py::Service::ok_method",
        idx,
        public_anchor_ids={"app.py::Service::ok_method", "helpers.py::target_pub"},
    )
    assert "helpers.py::target_pub" in collapsed

    # Reachable cross-module private helpers exempted from REDUNDANT; unreachable _dead_priv flagged
    prd = PRDSpec(
        version_tag="v0",
        source_mode="greenfield",
        project_name="svc",
        target_languages=["python"],
        business_goal="Service",
        boundaries=BoundarySpec(positive_boundaries=["run"], negative_boundaries=["no net"]),
        modules=[
            ModuleSpec(
                entity_id="helpers.py",
                file_path="helpers.py",
                language="python",
                responsibility="Helpers",
                functions=[
                    FunctionSpec(
                        entity_id="helpers.py::target_pub",
                        name="target_pub",
                        language="python",
                        signature="def target_pub(x)",
                        responsibility="pub",
                        inputs_contract=["x"],
                        outputs_contract=["x+1"],
                    )
                ],
            ),
            ModuleSpec(
                entity_id="app.py",
                file_path="app.py",
                language="python",
                responsibility="App",
                dependencies=["helpers.py"],
                functions=[],
                types=[],
            ),
        ],
        e2e_acceptance_scenarios=["ok"],
    )
    reachable = find_reachable_private_helpers({"app.py::Service::ok_method"}, idx)
    assert "helpers.py::_cross_priv" in reachable
    assert "helpers.py::_dead_priv" not in reachable

    # Two-positional-arg signature check (Invariant #14)
    diffs = compute_structural_diffs(prd, idx)
    assert any(d.entity_id == "helpers.py::_dead_priv" and d.verdict == SemanticVerdict.REDUNDANT for d in diffs)
    assert len(build_compressed_vn_summary(prd)) <= 24_000

    # Leak-free freeze closure: Service passed provisionally, ok_method passed, fail_method NOT passed
    # -> Service must be demoted AND _only_for_fail MUST NOT leak into frozen closure,
    # while ok_method + cross-module _cross_priv/_cycle_a/_cycle_b remain frozen!
    frozen = compute_full_repo_freeze_closure(
        {"app.py::Service", "app.py::Service::ok_method"},
        idx,
    )
    assert "app.py::Service::ok_method" in frozen
    assert "helpers.py::_cross_priv" in frozen
    assert "app.py::Service" not in frozen
    assert "app.py::_only_for_fail" not in frozen

    pwo = build_patch_work_order(
        round_num=1,
        base_worktree_relpath=".v0x/wt/s1",
        base_commit_sha="abcdef1",
        v0_prd=prd,
        ast_index=idx,
        failed_test_reports=[],
        vertical_diffs=diffs,
        frozen_entity_ids=frozen,
    )
    assert not (set(pwo.allowed_write_relpaths) & set(pwo.allowed_delete_relpaths))


def test_sandbox_fresh_code_isolation_six_layer_verifier_and_security(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    pure = proj / ".v0x" / "pure" / "round-1"
    pure.mkdir(parents=True)
    (pure / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a + b + 10\n", encoding="utf-8")

    # 1. Cross-round code modification never hits stale installed package
    rcpt1 = run_sandbox_command(
        proj,
        ".v0x/pure/round-1",
        session_id="s1",
        dispatch_id="d1",
        command=f'{sys.executable} -c "import calc; print(\'R1_A=\', calc.add(1, 2)); print(\'R1_B=\', calc.add(2, 3))"',
    )
    assert rcpt1.exit_code == 0 and "R1_A= 13" in rcpt1.stdout_excerpt
    assert rcpt1.has_invocation_or_import is True
    assert "add" in rcpt1.referenced_target_tokens

    # Modify pure code and re-run -> immediately sees new behavior (no stale package!)
    (pure / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    rcpt2 = run_sandbox_command(
        proj,
        ".v0x/pure/round-1",
        session_id="s1",
        dispatch_id="d1",
        command=f'{sys.executable} -c "import calc; print(\'CASE1:\', calc.add(1, 2)); print(\'CASE2:\', calc.add(3, 4))"',
    )
    assert rcpt2.exit_code == 0 and "CASE1: 3" in rcpt2.stdout_excerpt and "CASE2: 7" in rcpt2.stdout_excerpt

    # Valid 2-case report across 2 distinct output lines passes 6-layer verification!
    mock_ok = MockInspectionResult(
        has_stub_or_empty_impl=False,
        has_hardcoded_mock_return=False,
        has_unimplemented_branch=False,
        evidence="verified",
    )
    good_report = TierTestReport(
        tier=TestTier.T1_FUNCTION,
        target_entity_id="calc.py::add",
        language="python",
        closure_hash="ch",
        contract_hash="ct",
        mock_inspection=mock_ok,
        test_cases=[
            TestCaseExecution(
                case_id="c1",
                description="1+2",
                sandbox_receipt_id=rcpt2.receipt_id,
                observed_exit_code=0,
                verbatim_output_substring="CASE1: 3",
                concrete_input="1,2",
                expected_output="3",
                actual_output="3",
                passed=True,
            ),
            TestCaseExecution(
                case_id="c2",
                description="3+4",
                sandbox_receipt_id=rcpt2.receipt_id,
                observed_exit_code=0,
                verbatim_output_substring="CASE2: 7",
                concrete_input="3,4",
                expected_output="7",
                actual_output="7",
                passed=True,
            ),
        ],
        overall_passed=True,
    )
    assert verify_tier_test_report(good_report, {rcpt2.receipt_id: rcpt2}, session_id="s1", dispatch_id="d1") == []

    # 2. Single-line clone attack (2 cases slicing the SAME single line) -> SINGLE_LINE_CLONE_DETECTED!
    clone_rcpt = run_sandbox_command(
        proj,
        ".v0x/pure/round-1",
        session_id="s1",
        dispatch_id="d1",
        command=f'{sys.executable} -c "import calc; print(\'ALPHA_OK BETA_OK\', calc.add(1, 1))"',
    )
    clone_report = good_report.model_copy(
        update={
            "test_cases": [
                good_report.test_cases[0].model_copy(
                    update={"sandbox_receipt_id": clone_rcpt.receipt_id, "verbatim_output_substring": "ALPHA_OK"}
                ),
                good_report.test_cases[1].model_copy(
                    update={"sandbox_receipt_id": clone_rcpt.receipt_id, "verbatim_output_substring": "BETA_OK"}
                ),
            ]
        }
    )
    clone_errs = verify_tier_test_report(
        clone_report, {clone_rcpt.receipt_id: clone_rcpt}, session_id="s1", dispatch_id="d1"
    )
    assert any("SINGLE_LINE_CLONE_DETECTED" in e for e in clone_errs)

    # 3. Hollow command `python -c 'print("PASS")'` blocked by NO_INVOCATION_OR_IMPORT (Invariant #24)!
    hollow_rcpt = run_sandbox_command(
        proj,
        ".v0x/pure/round-1",
        session_id="s1",
        dispatch_id="d1",
        command=f'{sys.executable} -c "print(\'PASS\')"',
    )
    assert hollow_rcpt.has_invocation_or_import is False
    hollow_report = good_report.model_copy(
        update={
            "test_cases": [
                good_report.test_cases[0].model_copy(
                    update={"sandbox_receipt_id": hollow_rcpt.receipt_id, "verbatim_output_substring": "PASS"}
                )
            ]
        }
    )
    hollow_errs = verify_tier_test_report(
        hollow_report, {hollow_rcpt.receipt_id: hollow_rcpt}, session_id="s1", dispatch_id="d1"
    )
    assert any("NO_INVOCATION_OR_IMPORT" in e for e in hollow_errs)
    assert any("TARGET_SYMBOL_NOT_REFERENCED" in e for e in hollow_errs)

    # 4. Dual-track build_command & command injection and shell wrapper blocking
    with pytest.raises(SandboxError, match="SHELL_METACHAR_FORBIDDEN"):
        run_sandbox_command(
            proj,
            ".v0x/pure/round-1",
            session_id="s1",
            dispatch_id="d1",
            build_command="echo ok; rm -rf /",
            command=f"{sys.executable} -c \"print('x')\"",
        )
    with pytest.raises(SandboxError, match="SHELL_WRAPPER_FORBIDDEN"):
        validate_and_parse_command("uv run --python 3.12 -- bash -c 'echo hi'")

    # 5. Glued inline skip detection & runner prefix stripping (consuming `--`) + `-m pytest -c` non-false-positive
    assert strip_runner_prefix(["uv", "run", "--python", "3.12", "--", "python3", "-cprint(1)"]) == [
        "python3",
        "-cprint(1)",
    ]
    assert extract_inline_snippets(["python3", "-m", "pytest", "-c", "pyproject.toml"]) == []
    glued_snips = extract_inline_snippets(["python3", "-ucimport pytest; pytest.skip('no')"])
    assert len(glued_snips) == 1 and "pytest.skip" in glued_snips[0][1]
    js_snips = extract_inline_snippets(["node", "--eval=it.skip('x', () => {})"])
    assert len(js_snips) == 1 and "it.skip" in js_snips[0][1]

    skip_rcpt = run_sandbox_command(
        proj,
        ".v0x/pure/round-1",
        session_id="s1",
        dispatch_id="d1",
        command=f"{sys.executable} -uc\"import pytest; pytest.skip('bypass')\"",
    )
    assert "pytest.skip" in skip_rcpt.detected_skip_markers

    # 6. Ephemeral file cannot overwrite existing pure file
    with pytest.raises(SandboxError, match="EPHEMERAL_OVERWRITE_PURE_FORBIDDEN"):
        run_sandbox_command(
            proj,
            ".v0x/pure/round-1",
            session_id="s1",
            dispatch_id="d1",
            command=f"{sys.executable} -c \"import calc; print(calc.add(1,1))\"",
            ephemeral_test_files={"calc.py": "def add(a,b): return 0\n"},
        )

    # 7. Process-tree timeout strong kill -> timed_out=True, exit_code != 0
    timeout_rcpt = run_sandbox_command(
        proj,
        ".v0x/pure/round-1",
        session_id="s1",
        dispatch_id="d1",
        command=f"{sys.executable} -c \"import time; time.sleep(10)\"",
        timeout_sec=1,
    )
    assert timeout_rcpt.timed_out is True and timeout_rcpt.exit_code != 0


def test_sandbox_live_e2e_preserves_proxy_and_extra_overlay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proj = tmp_path / "proj"
    pure = proj / ".v0x" / "pure"
    legacy = proj / ".v0x" / "tests-sandbox" / "legacy"
    pure.mkdir(parents=True)
    legacy.mkdir(parents=True)
    (pure / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    (legacy / "test_calc.py").write_text("from calc import add\nassert add(2, 3) == 5\nprint('OVERLAY_OK')\n", encoding="utf-8")

    monkeypatch.setenv("ALL_PROXY", "socks5h://127.0.0.1:7897")
    rcpt = run_sandbox_command(
        proj,
        ".v0x/pure",
        profile="live-e2e",
        extra_overlay_dir=legacy,
        command=f"{sys.executable} -c \"import os, runpy; runpy.run_path('test_calc.py'); print('PROXY=', os.environ.get('ALL_PROXY'))\"",
    )
    assert rcpt.exit_code == 0
    assert "OVERLAY_OK" in rcpt.stdout_excerpt
    assert "PROXY= socks5h://127.0.0.1:7897" in rcpt.stdout_excerpt
    assert not (pure / "test_calc.py").exists()


def test_java_rust_pure_io_bypass_blocked_call_extraction_cpp_refs_and_escaping_ephemeral(tmp_path: Path) -> None:
    from v0x.adapters.languages.java import JavaAdapter
    from v0x.adapters.languages.rust import RustAdapter
    from v0x.engines.test_runner import _analyze_code_for_tokens_skips_and_invocations
    from v0x.infra.ast_indexer import index_repository_ast

    # 1. Java System.out.println("PASS") and Rust println!("PASS") MUST NOT count as real invocation/import
    ja = JavaAdapter()
    java_io = b'class T { public static void main(String[] a) { System.out.println("PASS"); } }'
    _, _, java_inv = _analyze_code_for_tokens_skips_and_invocations(java_io, "T.java", ja)
    assert java_inv is False

    ra = RustAdapter()
    rust_io = b'fn main() { println!("PASS"); }'
    _, _, rust_inv = _analyze_code_for_tokens_skips_and_invocations(rust_io, "t.rs", ra)
    assert rust_inv is False

    # 2. Java helper.compute(1) MUST extract `compute` in called_symbols
    java_cls = b"class A { void f() { helper.compute(1); } }"
    ents = {e.entity_id: e for e in ja.extract_entities_and_calls("A.java", java_cls)}
    assert "compute" in ents["A.java::A::f"].called_symbols
    assert "helper.compute" in ents["A.java::A::f"].called_symbols

    # 3. C++ cross-file out-of-line method referencing implicit member `count`
    cpp_repo = tmp_path / "cpp_cross"
    cpp_repo.mkdir()
    (cpp_repo / "foo.hpp").write_text("class Foo {\npublic:\n  int count;\n  int get();\n};\n", encoding="utf-8")
    (cpp_repo / "foo.cpp").write_text("int Foo::get() { int local = 1; return count + local; }\n", encoding="utf-8")
    idx = index_repository_ast(cpp_repo)
    assert "foo.cpp::(Foo).get" in idx.entities
    assert idx.entities["foo.cpp::(Foo).get"].owner_type_id == "foo.hpp::Foo"
    assert idx.entities["foo.cpp::(Foo).get"].referenced_owner_fields == ["count"]

    # 4. Escaping ephemeral file path MUST raise SandboxError (not bare ValueError)
    proj = tmp_path / "esc_proj"
    pure = proj / ".v0x" / "pure" / "round-1"
    pure.mkdir(parents=True)
    (pure / "mod.py").write_text("def ok() -> int:\n    return 1\n", encoding="utf-8")
    with pytest.raises(SandboxError) as exc_info:
        run_sandbox_command(
            proj,
            ".v0x/pure/round-1",
            session_id="s-esc",
            dispatch_id="d-esc",
            command=f"{sys.executable} -c \"import mod; print(mod.ok())\"",
            ephemeral_test_files={"../evil.py": "x = 1\n"},
        )
    assert exc_info.value.code == "INVALID_RELPATH"
