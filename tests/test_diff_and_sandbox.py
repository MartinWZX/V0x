"""Deterministic tests for diff_engine (structural, semantic reconciliation, merge) and sandbox anti-fabrication."""

from __future__ import annotations

from pathlib import Path
import sys

import pytest

from v0x.core.schemas import (
    BoundarySpec,
    CrossModuleFlowSpec,
    DiffItem,
    FunctionSpec,
    ModuleSpec,
    PRDSpec,
    SemanticJudgmentBatch,
    SemanticJudgmentItem,
    SemanticVerdict,
)
from v0x.engines.diff_engine import (
    apply_semantic_judgments,
    build_key_level_diff_slice_for_judge,
    collapse_private_helpers,
    compute_alignment_score,
    compute_prd_to_prd_diffs,
    compute_schema_field_diffs,
    compute_structural_diffs,
    find_reachable_private_helpers,
    merge_prd_specs,
)
from v0x.engines.test_runner import (
    SandboxError,
    evaluate_receipt_anti_fabrication,
    extract_inline_snippets,
    run_sandbox_command,
    strip_runner_prefix,
    validate_and_parse_command,
)
from v0x.infra.ast_indexer import index_repository_ast


def test_cycle_safe_collapse_and_structural_diffs(tmp_path: Path) -> None:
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
        "    def ok_method(self, x):\n        return _cross_priv(x)\n",
        encoding="utf-8",
    )

    idx = index_repository_ast(repo)
    collapsed = collapse_private_helpers(
        "app.py::Service::ok_method",
        idx,
        public_anchor_ids={"app.py::Service::ok_method", "helpers.py::target_pub"},
    )
    assert "helpers.py::target_pub" in collapsed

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

    diffs = compute_structural_diffs(prd, idx)
    assert any(d.entity_id == "helpers.py::_dead_priv" and d.verdict == SemanticVerdict.REDUNDANT for d in diffs)


def test_merge_prd_specs_splices_patches_and_cleans_deleted_refs() -> None:
    base = PRDSpec(
        version_tag="v1",
        source_mode="reverse_engineered",
        project_name="demo",
        target_languages=["python"],
        business_goal="Demo app",
        boundaries=BoundarySpec(positive_boundaries=["core"], negative_boundaries=[]),
        modules=[
            ModuleSpec(
                entity_id="a.py",
                file_path="a.py",
                language="python",
                responsibility="A v1",
                dependencies=["obsolete.py"],
                functions=[
                    FunctionSpec(
                        entity_id="a.py::run",
                        name="run",
                        language="python",
                        signature="def run() -> int",
                        responsibility="Run A",
                        inputs_contract=[],
                        outputs_contract=["int"],
                        calls=["obsolete.py::old"],
                    )
                ],
            ),
            ModuleSpec(
                entity_id="obsolete.py",
                file_path="obsolete.py",
                language="python",
                responsibility="Dead module",
                functions=[
                    FunctionSpec(
                        entity_id="obsolete.py::old",
                        name="old",
                        language="python",
                        signature="def old() -> int",
                        responsibility="Old",
                        inputs_contract=[],
                        outputs_contract=["int"],
                    )
                ],
            ),
        ],
        cross_module_flows=[
            CrossModuleFlowSpec(
                flow_id="dead-flow",
                name="Dead flow",
                ordered_modules=["a.py", "obsolete.py"],
                input_payload_contract="in",
                expected_output_contract="out",
                inter_module_contracts=["c"],
            )
        ],
        e2e_acceptance_scenarios=["ok"],
    )

    patch = PRDSpec(
        version_tag="patch",
        source_mode="reverse_engineered",
        project_name="demo",
        target_languages=["python"],
        business_goal="Partial slice",
        boundaries=BoundarySpec(positive_boundaries=["core"], negative_boundaries=[]),
        modules=[
            ModuleSpec(
                entity_id="b.py",
                file_path="b.py",
                language="python",
                responsibility="New B",
                functions=[
                    FunctionSpec(
                        entity_id="b.py::helper",
                        name="helper",
                        language="python",
                        signature="def helper() -> int",
                        responsibility="Help",
                        inputs_contract=[],
                        outputs_contract=["int"],
                    )
                ],
            )
        ],
        e2e_acceptance_scenarios=["ok"],
    )

    merged = merge_prd_specs(base, [patch], deleted_modules=["obsolete.py"], version_tag="v2")
    assert [m.entity_id for m in merged.modules] == ["a.py", "b.py"]
    mod_a = next(m for m in merged.modules if m.entity_id == "a.py")
    assert mod_a.dependencies == []
    assert mod_a.functions[0].calls == []
    assert merged.cross_module_flows == []


def test_apply_semantic_judgments_reconciles_phrasing_but_never_excuses_stubs_or_missing() -> None:
    v0 = PRDSpec(
        version_tag="V0x",
        source_mode="greenfield",
        project_name="math",
        target_languages=["python"],
        business_goal="Add integers accurately",
        boundaries=BoundarySpec(positive_boundaries=["Integer sum"], negative_boundaries=["No network"]),
        modules=[
            ModuleSpec(
                entity_id="calc.py",
                file_path="calc.py",
                language="python",
                responsibility="Arithmetic module",
                functions=[
                    FunctionSpec(
                        entity_id="calc.py::add",
                        name="add",
                        language="python",
                        signature="def add(a: int, b: int) -> int",
                        responsibility="Return sum of two ints",
                        inputs_contract=["a: int", "b: int"],
                        outputs_contract=["integer sum"],
                    )
                ],
            )
        ],
        e2e_acceptance_scenarios=["add(1, 2) == 3"],
    )
    vn_rephrased = PRDSpec(
        version_tag="v1",
        source_mode="reverse_engineered",
        project_name="math",
        target_languages=["python"],
        business_goal="Provides deterministic integer addition",
        boundaries=BoundarySpec(positive_boundaries=["Supports summing ints"], negative_boundaries=[]),
        modules=[
            ModuleSpec(
                entity_id="calc.py",
                file_path="calc.py",
                language="python",
                responsibility="Core math helpers",
                functions=[
                    FunctionSpec(
                        entity_id="calc.py::add",
                        name="add",
                        language="python",
                        signature="def add(a: int, b: int) -> int",
                        responsibility="Computes a + b",
                        inputs_contract=["two ints a and b"],
                        outputs_contract=["sum as int"],
                    )
                ],
            )
        ],
        e2e_acceptance_scenarios=["calling add(1, 2) yields 3"],
    )

    v_fdiffs, v_stats = compute_schema_field_diffs(v0, vn_rephrased)
    h_fdiffs, _ = compute_schema_field_diffs(v0, vn_rephrased)
    v_diffs = compute_prd_to_prd_diffs(v0, vn_rephrased)
    h_diffs = compute_prd_to_prd_diffs(v0, vn_rephrased)

    # Without Agent 4 judgments, blind natural-language rephrasing fails alignment!
    assert v_stats.field_alignment_percent < 60.0
    judge_slice = build_key_level_diff_slice_for_judge(v_fdiffs, h_fdiffs, v_stats)
    assert judge_slice["needs_semantic_judge"] is True

    # Agent 4 marks every modified semantic key as EQUIVALENT
    judgments = [
        SemanticJudgmentItem(
            schema_key=d["schema_key"],
            entity_id=d["entity_id"],
            verdict=SemanticVerdict.EQUIVALENT,
            comparison_kind="both",
        )
        for d in judge_slice["vertical_vs_anchor_changed_keys"]
    ]
    # Also inject a stub violation to verify Agent 4 CANNOT override stubs!
    stub_diff = DiffItem(
        diff_id="stub-1",
        entity_id="calc.py::add",
        aspect="semantics",
        verdict=SemanticVerdict.CONFLICT,
        expected_spec="Concrete functional implementation",
        actual_spec="STUB_OR_UNIMPLEMENTED_BODY",
        rationale="Stub body",
    )
    batch = SemanticJudgmentBatch(round_num=1, judgments=judgments)

    rem_vf, new_stats, rem_vd, rem_hf, rem_hd = apply_semantic_judgments(
        batch,
        vertical_field_diffs=v_fdiffs,
        vertical_stats=v_stats,
        vertical_diffs=[*v_diffs, stub_diff],
        horizontal_field_diffs=h_fdiffs,
        horizontal_diffs=h_diffs,
    )
    assert rem_vf == []
    assert rem_hf == []
    assert rem_hd == []
    assert new_stats.field_alignment_percent == 100.0
    assert new_stats.semantically_equivalent_keys == len(judgments)
    # Stub diff MUST survive!
    assert len(rem_vd) == 1 and rem_vd[0].actual_spec == "STUB_OR_UNIMPLEMENTED_BODY"
    assert compute_alignment_score(v0, rem_vd, field_stats=new_stats) < 100.0

    # Without stub diff, alignment reaches 100.0%!
    rem_vf2, new_stats2, rem_vd2, _, _ = apply_semantic_judgments(
        batch,
        vertical_field_diffs=v_fdiffs,
        vertical_stats=v_stats,
        vertical_diffs=v_diffs,
        horizontal_field_diffs=h_fdiffs,
        horizontal_diffs=h_diffs,
    )
    assert rem_vf2 == [] and rem_vd2 == []
    assert compute_alignment_score(v0, rem_vd2, field_stats=new_stats2) == 100.0


def test_sandbox_fresh_code_isolation_anti_fabrication_and_security(tmp_path: Path) -> None:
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
        command=f'{sys.executable} -c "import calc; print(\'R1_A=\', calc.add(1, 2))"',
    )
    assert rcpt1.exit_code == 0 and "R1_A= 13" in rcpt1.stdout_excerpt
    assert evaluate_receipt_anti_fabrication(rcpt1, strict_tests=True, target_symbols=["add"]) == []

    (pure / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    rcpt2 = run_sandbox_command(
        proj,
        ".v0x/pure/round-1",
        session_id="s1",
        dispatch_id="d1",
        command=f'{sys.executable} -c "import calc; print(\'CASE1:\', calc.add(1, 2))"',
    )
    assert rcpt2.exit_code == 0 and "CASE1: 3" in rcpt2.stdout_excerpt

    # 2. Hollow command `python -c 'print("PASS")'` blocked under strict_tests & target_symbols
    hollow_rcpt = run_sandbox_command(
        proj,
        ".v0x/pure/round-1",
        session_id="s1",
        dispatch_id="d1",
        command=f'{sys.executable} -c "print(\'PASS\')"',
    )
    assert hollow_rcpt.has_invocation_or_import is False
    hollow_errs = evaluate_receipt_anti_fabrication(hollow_rcpt, strict_tests=True, target_symbols=["add"])
    assert "NO_INVOCATION_OR_IMPORT" in hollow_errs
    assert any("TARGET_SYMBOL_NOT_REFERENCED" in e for e in hollow_errs)

    # 3. Dual-track build_command & command injection and shell wrapper blocking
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

    # 4. Glued inline skip detection & runner prefix stripping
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
    skip_errs = evaluate_receipt_anti_fabrication(skip_rcpt, strict_tests=True)
    assert any("SKIPPED_TEST_NOT_ALLOWED" in e for e in skip_errs)

    # 5. Ephemeral file cannot overwrite existing pure file
    with pytest.raises(SandboxError, match="EPHEMERAL_OVERWRITE_PURE_FORBIDDEN"):
        run_sandbox_command(
            proj,
            ".v0x/pure/round-1",
            session_id="s1",
            dispatch_id="d1",
            command=f"{sys.executable} -c \"import calc; print(calc.add(1,1))\"",
            ephemeral_test_files={"calc.py": "def add(a,b): return 0\n"},
        )

    # 6. Process-tree timeout strong kill -> timed_out=True, exit_code != 0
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
    (legacy / "test_calc.py").write_text(
        "from calc import add\nassert add(2, 3) == 5\nprint('OVERLAY_OK')\n", encoding="utf-8"
    )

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

    ja = JavaAdapter()
    java_io = b'class T { public static void main(String[] a) { System.out.println("PASS"); } }'
    _, _, java_inv = _analyze_code_for_tokens_skips_and_invocations(java_io, "T.java", ja)
    assert java_inv is False

    ra = RustAdapter()
    rust_io = b'fn main() { println!("PASS"); }'
    _, _, rust_inv = _analyze_code_for_tokens_skips_and_invocations(rust_io, "t.rs", ra)
    assert rust_inv is False

    java_cls = b"class A { void f() { helper.compute(1); } }"
    ents = {e.entity_id: e for e in ja.extract_entities_and_calls("A.java", java_cls)}
    assert "compute" in ents["A.java::A::f"].called_symbols
    assert "helper.compute" in ents["A.java::A::f"].called_symbols

    cpp_repo = tmp_path / "cpp_cross"
    cpp_repo.mkdir()
    (cpp_repo / "foo.hpp").write_text("class Foo {\npublic:\n  int count;\n  int get();\n};\n", encoding="utf-8")
    (cpp_repo / "foo.cpp").write_text("int Foo::get() { int local = 1; return count + local; }\n", encoding="utf-8")
    idx = index_repository_ast(cpp_repo)
    assert "foo.cpp::(Foo).get" in idx.entities
    assert idx.entities["foo.cpp::(Foo).get"].owner_type_id == "foo.hpp::Foo"
    assert idx.entities["foo.cpp::(Foo).get"].referenced_owner_fields == ["count"]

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
