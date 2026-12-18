"""Deterministic tests for AST indexer, Pass-2 resolution, Tarjan SCC, SQLite WAL ledger, and Hooks 2-5."""

from __future__ import annotations

from pathlib import Path
import sqlite3
import subprocess

import pytest

from v0x.core.schemas import (
    BoundarySpec,
    CrossModuleFlowSpec,
    DispatchStatus,
    DualDiffReport,
    FunctionSpec,
    MockInspectionResult,
    ModuleSpec,
    PRDSpec,
    SandboxExecutionReceipt,
    SessionState,
    SubAgentDispatchPacket,
    SubAgentRole,
    TestCaseExecution,
    TestTier,
    TierTestReport,
)
from v0x.infra.ast_indexer import (
    compute_contract_hash,
    compute_tarjan_scc,
    compute_tier_closure_hash,
    index_repository_ast,
)
from v0x.infra.cache_ledger import CacheLedger
from v0x.infra.code_stripper import strip_workspace_to_pure
from v0x.infra.hooks import (
    post_assembly_integrity_hook,
    post_patch_freeze_gate_hook,
    pre_push_privacy_and_security_guard_hook,
    pre_test_slice_hook,
)
from v0x.infra.worktree_manager import create_worktree, head_sha


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "git",
            "-c",
            "core.quotepath=false",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "user.name=v0x-bot",
            "-c",
            "user.email=v0x-bot@users.noreply.github.com",
            *args,
        ],
        cwd=str(cwd),
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )


def _make_sample_prd(extra_assets: list[str] | None = None) -> PRDSpec:
    return PRDSpec(
        version_tag="v0",
        source_mode="greenfield",
        project_name="calc",
        target_languages=["python"],
        business_goal="Compute sums",
        boundaries=BoundarySpec(
            positive_boundaries=["Add integers"],
            negative_boundaries=["No network"],
        ),
        modules=[
            ModuleSpec(
                entity_id="pkg/calc.py",
                file_path="pkg/calc.py",
                language="python",
                responsibility="Math ops",
                functions=[
                    FunctionSpec(
                        entity_id="pkg/calc.py::add",
                        name="add",
                        language="python",
                        signature="def add(a: int, b: int) -> int",
                        responsibility="Add two ints",
                        inputs_contract=["a: int", "b: int"],
                        outputs_contract=["int"],
                    )
                ],
            )
        ],
        required_static_assets=extra_assets or [],
        e2e_acceptance_scenarios=["add(1, 2) == 3"],
    )


def test_dual_tree_cst_hash_invariance_and_operator_sensitivity(tmp_path: Path) -> None:
    d1 = tmp_path / "r1"
    d1.mkdir()
    (d1 / "pkg").mkdir()
    (d1 / "pkg" / "__init__.py").write_text('"""Docstring only init."""\n# comment\n', encoding="utf-8")
    (d1 / "pkg" / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")

    # d2 adds comments, docstrings, and leading blank lines (shifts byte offsets and line numbers!)
    d2 = tmp_path / "r2"
    d2.mkdir()
    (d2 / "pkg").mkdir()
    (d2 / "pkg" / "__init__.py").write_text("# empty init\n", encoding="utf-8")
    (d2 / "pkg" / "calc.py").write_text(
        "\n\n# Header comment\ndef add(a, b):\n    '''Compute sum.'''\n    # inline\n    return a + b\n",
        encoding="utf-8",
    )

    # d3 changes operator + to -
    d3 = tmp_path / "r3"
    d3.mkdir()
    (d3 / "pkg").mkdir()
    (d3 / "pkg" / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")

    idx1 = index_repository_ast(d1)
    idx2 = index_repository_ast(d2)
    idx3 = index_repository_ast(d3)

    # Docstring-only __init__.py detected as empty package marker
    assert "pkg/__init__.py" in idx1.empty_package_markers
    assert idx1.entities["pkg/__init__.py"].is_empty_package_marker is True

    # Byte offset / blank line / comment changes do NOT change self_hash or module_ast_hash!
    assert idx1.entities["pkg/calc.py::add"].self_hash == idx2.entities["pkg/calc.py::add"].self_hash
    assert idx1.module_ast_hashes["pkg/calc.py"] == idx2.module_ast_hashes["pkg/calc.py"]
    # Original-tree line numbers accurately track the shift!
    assert idx1.entities["pkg/calc.py::add"].start_line == 1
    assert idx2.entities["pkg/calc.py::add"].start_line == 4

    # Operator mutation MUST change both self_hash and module_ast_hash!
    assert idx1.entities["pkg/calc.py::add"].self_hash != idx3.entities["pkg/calc.py::add"].self_hash
    assert idx1.module_ast_hashes["pkg/calc.py"] != idx3.module_ast_hashes["pkg/calc.py"]


def test_pass2_cross_file_owner_resolution_and_tarjan_scc(tmp_path: Path) -> None:
    repo = tmp_path / "go_repo"
    repo.mkdir()
    (repo / "types.go").write_text(
        "package srv\ntype Server struct {\n    port int\n    label string\n}\n",
        encoding="utf-8",
    )
    (repo / "handler.go").write_text(
        "package srv\nfunc (s *Server) Handle() int {\n    return s.port + ping()\n}\n"
        "func ping() int { return pong() }\n"
        "func pong() int { return ping() }\n",
        encoding="utf-8",
    )

    idx = index_repository_ast(repo)
    handle = idx.entities["handler.go::(Server).Handle"]
    assert handle.owner_type_id == "types.go::Server"
    assert handle.owner_type_fields_hash == idx.type_fields["types.go::Server"].owner_type_fields_hash
    assert handle.referenced_owner_fields == ["port"]

    # Mutual recursion handled cleanly by Tarjan SCC
    sccs = compute_tarjan_scc(["a", "b", "c"], {"a": {"b"}, "b": {"a", "c"}, "c": set()})
    assert ["a", "b"] in sccs and ["c"] in sccs

    # 5-tier closed-form closure & contract hashes
    prd = _make_sample_prd()
    flow = CrossModuleFlowSpec(
        flow_id="f1",
        name="go-flow",
        ordered_modules=["types.go", "handler.go"],
        input_payload_contract="in",
        expected_output_contract="out",
        inter_module_contracts=["c"],
    )
    assert len(compute_tier_closure_hash(TestTier.T3_CROSS_MODULE, "flow::f1", idx, flow=flow)) == 64
    assert len(compute_tier_closure_hash(TestTier.T5_PROJECT_E2E, "project::demo", idx)) == 64
    assert len(compute_contract_hash(TestTier.T1_FUNCTION, "pkg/calc.py::add", prd)) == 64


def test_sqlite_wal_cache_ledger_and_anti_poisoning(tmp_path: Path) -> None:
    db_path = tmp_path / ".v0x" / "ledger.db"
    ledger = CacheLedger(db_path)

    # Verify WAL mode and user_version = 1
    conn = sqlite3.connect(str(db_path))
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    finally:
        conn.close()

    # Sessions & dispatches & receipts & round history
    ledger.upsert_session(
        session_id="s1",
        mode="greenfield",
        target_branch="main",
        base_target_sha="abcdef1",
        current_state=SessionState.INIT,
        sub_phase=None,
        paused_from_state=None,
        paused_from_sub_phase=None,
        round_num=0,
        state_seq=1,
        payload={"goal": "demo"},
    )
    assert ledger.get_session("s1")["state_seq"] == 1  # type: ignore[index]
    assert ledger.list_recent_session_ids() == ["s1"]

    pkt = SubAgentDispatchPacket(
        dispatch_id="d1",
        batch_id="b1",
        session_id="s1",
        round_num=1,
        agent_role=SubAgentRole.AGENT_3_TIERED_TESTER,
        execution_workspace_relpath=".v0x/sessions/s1",
        write_mode="read_only",
        system_prompt="s",
        user_prompt="u",
        expected_schema_name="TierTestReport",
        expected_json_schema={},
    )
    ledger.insert_dispatch(pkt)
    assert len(ledger.list_pending_dispatches("s1")) == 1
    cancelled = ledger.cancel_pending_in_batch("s1", "b1")
    assert cancelled == ["d1"]
    assert ledger.get_dispatch_row("d1")["status"] == DispatchStatus.CANCELLED.value  # type: ignore[index]

    rcpt = SandboxExecutionReceipt(
        receipt_id="r1",
        session_id="s1",
        dispatch_id="d1",
        worktree_relpath=".v0x/pure/round-1",
        command="pytest",
        exit_code=0,
        stdout_excerpt="PASS",
        stderr_excerpt="",
        output_sha256="a" * 64,
    )
    ledger.save_sandbox_receipt(rcpt)
    assert ledger.get_sandbox_receipt("r1") is not None

    # Anti-poisoning: failed TierTestReport MUST be rejected from test_cache
    mock_ok = MockInspectionResult(
        has_stub_or_empty_impl=False,
        has_hardcoded_mock_return=False,
        has_unimplemented_branch=False,
        evidence="real",
    )
    fail_report = TierTestReport(
        tier=TestTier.T1_FUNCTION,
        target_entity_id="pkg/calc.py::add",
        language="python",
        closure_hash="ch1",
        contract_hash="ct1",
        mock_inspection=mock_ok,
        test_cases=[
            TestCaseExecution(
                case_id="c1",
                description="fail",
                sandbox_receipt_id="r1",
                observed_exit_code=1,
                verbatim_output_substring="FAIL",
                concrete_input="1,2",
                expected_output="3",
                actual_output="4",
                passed=False,
            )
        ],
        overall_passed=False,
    )
    with pytest.raises(ValueError, match="CACHE_POISON_BLOCKED"):
        ledger.put_test_cache(fail_report)

    pass_report = TierTestReport(
        tier=TestTier.T1_FUNCTION,
        target_entity_id="pkg/calc.py::add",
        language="python",
        closure_hash="ch1",
        contract_hash="ct1",
        mock_inspection=mock_ok,
        test_cases=[
            TestCaseExecution(
                case_id="c1",
                description="pass",
                sandbox_receipt_id="r1",
                observed_exit_code=0,
                verbatim_output_substring="PASS",
                concrete_input="1,2",
                expected_output="3",
                actual_output="3",
                passed=True,
            )
        ],
        overall_passed=True,
    )
    ledger.put_test_cache(pass_report)
    hit = ledger.get_test_cache("pkg/calc.py::add", TestTier.T1_FUNCTION, "ch1", "ct1")
    assert hit is not None and hit.cache_hit is True
    assert ledger.get_test_cache("pkg/calc.py::add", TestTier.T1_FUNCTION, "ch2", "ct1") is None

    # Idempotent upsert_round_history
    dd = DualDiffReport(
        phase="post_v0_convergence",
        round_num=1,
        anchor_version_tag="v0",
        prev_version_tag="v0",
        current_version_tag="v1",
        stage_rank=5,
        progress_fingerprint="fp1",
        is_converged=False,
    )
    ledger.upsert_round_history("s1", dd)
    ledger.upsert_round_history("s1", dd.model_copy(update={"stage_rank": 6}))
    hist = ledger.list_round_history("s1")
    assert len(hist) == 1 and hist[0].stage_rank == 6
    stats = ledger.get_cache_stats()
    assert stats["sessions"] == 1 and stats["test_cache"] == 1 and stats["round_history"] == 1


def test_hook2_slicing_and_inlining(tmp_path: Path) -> None:
    pure = tmp_path / "pure"
    (pure / "pkg").mkdir(parents=True)
    (pure / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (pure / "pkg" / "calc.py").write_text(
        "def _priv(v):\n    return v * 2\n"
        "def add(a, b):\n    return _priv(a) + b\n"
        "def other():\n    return 99\n",
        encoding="utf-8",
    )
    idx = index_repository_ast(pure)
    prd = _make_sample_prd()

    # T1 slices target + inlines same-file private helper `_priv`, excluding `other`
    res = pre_test_slice_hook(pure, TestTier.T1_FUNCTION, "pkg/calc.py::add", idx, prd)
    assert res.hook_result.passed is True and res.skipped is False
    assert "def add(" in res.sliced_source
    assert "def _priv(" in res.sliced_source
    assert "def other(" not in res.sliced_source

    # Undeclared empty __init__.py skipped cleanly
    res_init = pre_test_slice_hook(pure, TestTier.T4_MODULE, "pkg/__init__.py", idx, prd)
    assert res_init.hook_result.passed is True and res_init.skipped is True

    # Missing entity fast-fails
    res_miss = pre_test_slice_hook(pure, TestTier.T1_FUNCTION, "pkg/calc.py::missing", idx, prd)
    assert res_miss.hook_result.passed is False
    assert any("MISSING_V0_ENTITY_IN_PURE" in b for b in res_miss.hook_result.blocked_items)


def test_hook3_delete_only_no_bypass_constants_and_cross_file_field_protection(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "mod.py").write_text(
        "MAX_N = 10\n"
        "def frozen_fn(x):\n    return x + MAX_N\n"
        "def mutable_fn(x):\n    return x\n",
        encoding="utf-8",
    )
    (repo / "dead.py").write_text("def unused():\n    return 0\n", encoding="utf-8")
    (repo / "types.go").write_text(
        "package srv\ntype Server struct {\n    port int\n    label string\n}\n",
        encoding="utf-8",
    )
    (repo / "handler.go").write_text(
        "package srv\nfunc (s *Server) Handle() int {\n    return s.port\n}\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "base")
    base_sha = head_sha(repo)
    assert base_sha is not None

    baseline_ast = index_repository_ast(repo)
    wt = create_worktree(repo, "s-h3", "patch", base_sha)

    # 1. Delete-only work order (empty allowed_write_relpaths): writing ANY file MUST be blocked!
    (wt.path / "mod.py").write_text("# sneaked edit\n", encoding="utf-8")
    h3_bypass = post_patch_freeze_gate_hook(
        repo,
        wt.path,
        expected_branch=wt.branch,
        expected_main_head=base_sha,
        base_commit_sha=wt.base_sha,
        write_mode="scoped_paths",
        allowed_write_relpaths=[],
        allowed_delete_relpaths=["dead.py"],
        frozen_entity_ids=[],
        baseline_ast=baseline_ast,
    )
    assert h3_bypass.passed is False
    assert any("WRITE_OUTSIDE_ALLOWLIST" in b for b in h3_bypass.blocked_items)
    # Rolled back atomically!
    assert "def frozen_fn" in (wt.path / "mod.py").read_text(encoding="utf-8")

    # Deleting allowed dead.py passes!
    (wt.path / "dead.py").unlink()
    h3_del_ok = post_patch_freeze_gate_hook(
        repo,
        wt.path,
        expected_branch=wt.branch,
        expected_main_head=base_sha,
        base_commit_sha=wt.base_sha,
        write_mode="scoped_paths",
        allowed_write_relpaths=[],
        allowed_delete_relpaths=["dead.py"],
        frozen_entity_ids=["mod.py::frozen_fn"],
        baseline_ast=baseline_ast,
    )
    assert h3_del_ok.passed is True, h3_del_ok.blocked_items
    (wt.path / "dead.py").write_text("def unused():\n    return 0\n", encoding="utf-8")

    # 2. Module constant: adding NEW constant passes; modifying existing MAX_N blocks!
    (wt.path / "mod.py").write_text(
        "MAX_N = 10\nNEW_CONST = 99\n"
        "def frozen_fn(x):\n    return x + MAX_N\n"
        "def mutable_fn(x):\n    return x + NEW_CONST\n",
        encoding="utf-8",
    )
    h3_const_add = post_patch_freeze_gate_hook(
        repo,
        wt.path,
        expected_branch=wt.branch,
        expected_main_head=base_sha,
        base_commit_sha=wt.base_sha,
        write_mode="scoped_paths",
        allowed_write_relpaths=["mod.py"],
        allowed_delete_relpaths=[],
        frozen_entity_ids=["mod.py::frozen_fn"],
        baseline_ast=baseline_ast,
    )
    assert h3_const_add.passed is True, h3_const_add.blocked_items

    (wt.path / "mod.py").write_text(
        "MAX_N = 20\n"
        "def frozen_fn(x):\n    return x + MAX_N\n"
        "def mutable_fn(x):\n    return x\n",
        encoding="utf-8",
    )
    h3_const_mod = post_patch_freeze_gate_hook(
        repo,
        wt.path,
        expected_branch=wt.branch,
        expected_main_head=base_sha,
        base_commit_sha=wt.base_sha,
        write_mode="scoped_paths",
        allowed_write_relpaths=["mod.py"],
        allowed_delete_relpaths=[],
        frozen_entity_ids=["mod.py::frozen_fn"],
        baseline_ast=baseline_ast,
    )
    assert h3_const_mod.passed is False
    assert any("FROZEN_MODULE_CONSTANT_MUTATED" in b for b in h3_const_mod.blocked_items)

    # 3. Cross-file single-field protection (Go receiver method `handler.go::(Server).Handle` uses `port`, not `label`)
    (wt.path / "types.go").write_text(
        "package srv\ntype Server struct {\n    port int\n    label int64\n}\n",
        encoding="utf-8",
    )
    h3_unreferenced = post_patch_freeze_gate_hook(
        repo,
        wt.path,
        expected_branch=wt.branch,
        expected_main_head=base_sha,
        base_commit_sha=wt.base_sha,
        write_mode="scoped_paths",
        allowed_write_relpaths=["types.go"],
        allowed_delete_relpaths=[],
        frozen_entity_ids=["handler.go::(Server).Handle"],
        baseline_ast=baseline_ast,
    )
    assert h3_unreferenced.passed is True, h3_unreferenced.blocked_items

    (wt.path / "types.go").write_text(
        "package srv\ntype Server struct {\n    port string\n    label string\n}\n",
        encoding="utf-8",
    )
    h3_referenced = post_patch_freeze_gate_hook(
        repo,
        wt.path,
        expected_branch=wt.branch,
        expected_main_head=base_sha,
        base_commit_sha=wt.base_sha,
        write_mode="scoped_paths",
        allowed_write_relpaths=["types.go"],
        allowed_delete_relpaths=[],
        frozen_entity_ids=["handler.go::(Server).Handle"],
        baseline_ast=baseline_ast,
    )
    assert h3_referenced.passed is False
    assert any("FROZEN_OWNER_FIELD_MUTATED" in b for b in h3_referenced.blocked_items)


def test_hook4_dual_anchor_static_assets_and_hook5(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "pkg").mkdir()
    (repo / "pkg" / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    (repo / "assets").mkdir()
    (repo / "assets" / "custom.txt").write_text("STATIC_V1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "final-pure")
    base_sha = head_sha(repo)
    assert base_sha is not None

    prd = _make_sample_prd(extra_assets=["assets/custom.txt"])
    pure_final = tmp_path / "pure_final"
    strip_res = strip_workspace_to_pure(repo, pure_final, extra_static_assets=prd.required_static_assets)
    pure_ast = index_repository_ast(pure_final, explicit_files=strip_res.source_files)

    wt = create_worktree(repo, "s-h4", "release-final", base_sha)

    # Valid single_shot assembly: add docstrings + >=50 byte README.md & API_DOCS.md
    (wt.path / "pkg" / "calc.py").write_text(
        '"""Arithmetic module."""\ndef add(a: int, b: int) -> int:\n    """Add two integers."""\n    return a + b\n',
        encoding="utf-8",
    )
    (wt.path / "README.md").write_text("# Calc Project\n\n" + "Deterministic addition library documentation. " * 3 + "\n", encoding="utf-8")
    (wt.path / "API_DOCS.md").write_text("# API Reference\n\n" + "`add(a: int, b: int) -> int` returns sum. " * 3 + "\n", encoding="utf-8")

    h4_ok = post_assembly_integrity_hook(
        repo,
        wt.path,
        expected_branch=wt.branch,
        expected_main_head=base_sha,
        batch_base_sha=wt.base_sha,
        assembly_mode="single_shot",
        assigned_source_relpaths=["pkg/calc.py"],
        pure_final_dir=pure_final,
        pure_final_ast=pure_ast,
        pure_final_functional_assets_hash=strip_res.functional_assets_hash,
        v0_prd=prd,
    )
    assert h4_ok.passed is True, h4_ok.blocked_items

    # Logic tampering during assembly MUST be blocked and rolled back!
    (wt.path / "pkg" / "calc.py").write_text(
        '"""Arithmetic module."""\ndef add(a: int, b: int) -> int:\n    return a + b + 1\n',
        encoding="utf-8",
    )
    h4_bad = post_assembly_integrity_hook(
        repo,
        wt.path,
        expected_branch=wt.branch,
        expected_main_head=base_sha,
        batch_base_sha=wt.base_sha,
        assembly_mode="single_shot",
        assigned_source_relpaths=["pkg/calc.py"],
        pure_final_dir=pure_final,
        pure_final_ast=pure_ast,
        pure_final_functional_assets_hash=strip_res.functional_assets_hash,
        v0_prd=prd,
    )
    assert h4_bad.passed is False
    assert any("DRIFTED" in b for b in h4_bad.blocked_items)

    # Hook 5 passes on clean repo and blocks on leaked local path
    h5_ok = pre_push_privacy_and_security_guard_hook(repo, commit_message="feat: clean")
    assert h5_ok.passed is True
    leak = "/" + "home" + "/alice/secret"
    h5_bad = pre_push_privacy_and_security_guard_hook(repo, commit_message=f"leak {leak}")
    assert h5_bad.passed is False and h5_bad.blocked_items
