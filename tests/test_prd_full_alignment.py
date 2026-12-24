"""Comprehensive verification tests for full PRD alignment across P0, P1, and P2."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess

import pytest

from v0x.core.autopilot import run_autopilot
from v0x.core.schemas import (
    BoundarySpec,
    ClarifyingQuestion,
    DiffItem,
    DualDiffReport,
    FunctionSpec,
    ModuleSpec,
    PRDSpec,
    SemanticVerdict,
    SessionHyperparams,
    SubAgentDispatchPacket,
    SubAgentRole,
    TestTier,
)
from v0x.drivers.auto_driver import DeterministicMockDriver, LocalCLIDriver
from v0x.engines.diff_engine import compute_1hop_dependency_slice, compute_alignment_score
from v0x.engines.visualizer import render_interactive_mindmap_html
from v0x.engines.web_server import build_session_snapshot
from v0x.infra.ast_indexer import index_repository_ast
from v0x.infra.code_stripper import strip_workspace_to_pure
from v0x.infra.hooks import post_assembly_integrity_hook, pre_test_slice_hook
from v0x.infra.privacy_scanner import scan_repository_privacy
from v0x.infra.worktree_manager import (
    commit_worktree_changes,
    compute_git_diff_between_commits,
    create_worktree,
    ensure_repo_ready_for_session,
    sync_pure_dir_to_worktree,
)


def _sample_prd() -> PRDSpec:
    return PRDSpec(
        version_tag="v0",
        source_mode="greenfield",
        project_name="demo",
        target_languages=["python"],
        business_goal="Demo arithmetic service",
        boundaries=BoundarySpec(
            positive_boundaries=["add(a, b) returns integer sum"],
            negative_boundaries=["No network calls"],
        ),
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
                        responsibility="Return sum",
                        inputs_contract=["a: int", "b: int"],
                        outputs_contract=["int"],
                    )
                ],
            )
        ],
        e2e_acceptance_scenarios=["add(2, 3) == 5"],
    )


def test_configurable_hyperparams_interactive_prompts_and_v0_html_gate(tmp_path: Path) -> None:
    proj = tmp_path / "hp_proj"
    proj.mkdir()
    asked: list[str] = []
    answers = iter(["95", "8", "3", "Yes, all integers", "y"])

    def _prompt(msg: str) -> str:
        asked.append(msg)
        return next(answers)

    summary = run_autopilot(
        proj,
        "Build deterministic calculator",
        driver=DeterministicMockDriver(low_initial_readiness=True),
        auto_approve=False,
        interactive_prompt_fn=_prompt,
        prompt_hyperparams=True,
        confirm_v0_html=True,
    )
    assert summary.converged is True
    assert summary.alignment_threshold == 95.0
    assert summary.alignment_score == 100.0
    assert any("theta" in q.lower() for q in asked)
    assert any("Recommended: Yes, support all ints" in q for q in asked)
    assert any("v0_prd_mindmap.html" in q for q in asked)
    assert len(asked) == 5

    # Verify DualDiffReport accepts partial threshold convergence when alignment_score >= theta
    dd = DualDiffReport(
        phase="post_v0_convergence",
        round_num=2,
        anchor_version_tag="v0",
        prev_version_tag="v1",
        current_version_tag="v2",
        stage_rank=7,
        vertical_diff_vs_anchor=[
            DiffItem(
                diff_id="d1",
                entity_id="calc.py::add",
                aspect="semantics",
                verdict=SemanticVerdict.CONFLICT,
                expected_spec="a + b",
                actual_spec="a + b + 0",
                rationale="minor doc-level nuance",
            )
        ],
        progress_fingerprint="abc",
        is_converged=True,
        alignment_score=96.5,
        alignment_threshold=95.0,
        adjacent_steady_state=True,
    )
    assert dd.is_converged is True

    # Reject when threshold < 100 and score < threshold
    with pytest.raises(ValueError, match="alignment_score"):
        DualDiffReport(
            phase="post_v0_convergence",
            round_num=2,
            anchor_version_tag="v0",
            prev_version_tag="v1",
            current_version_tag="v2",
            stage_rank=7,
            progress_fingerprint="abc",
            is_converged=True,
            alignment_score=90.0,
            alignment_threshold=95.0,
        )

    # ClarifyingQuestion exposes recommended_option
    q = ClarifyingQuestion(
        question_id="q1",
        category="boundary",
        question="Negative ints?",
        why_it_matters="Range",
        suggested_options=["Yes", "No"],
        recommended_option="Yes",
    )
    assert q.recommended_option == "Yes"

    # SessionHyperparams validates bounds & archive dir
    hp = SessionHyperparams(alignment_threshold=97.0, max_rounds=10, stagnation_limit=3, freeze_consecutive_rounds=2)
    assert hp.archive_tests_dir == "tests_v0x"


def test_local_cli_driver_hard_context_isolation_and_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proj = tmp_path / "repo"
    proj.mkdir()
    pure_dir = proj / ".v0x" / "sessions" / "s1" / "pure" / "round-1"
    pure_dir.mkdir(parents=True)
    wt_dir = proj / ".v0x" / "worktrees" / "s1" / "pure-baseline"
    wt_dir.mkdir(parents=True)

    calls: list[tuple[list[str], str, dict[str, str]]] = []

    def _fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append((cmd, str(kwargs.get("cwd")), dict(kwargs.get("env", {}))))  # type: ignore[arg-type]
        if len(calls) == 1:
            return subprocess.CompletedProcess(args=cmd, returncode=2, stdout="", stderr="unknown option --no-session-persistence")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout='{"ok": true}', stderr="")

    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr("subprocess.run", _fake_run)

    drv = LocalCLIDriver("claude")

    # 1. Black-box role (Agent 5): cwd MUST be ephemeral empty dir, NOT proj
    pkt_a5 = SubAgentDispatchPacket(
        dispatch_id="d5",
        batch_id="b5",
        session_id="s1",
        round_num=1,
        agent_role=SubAgentRole.AGENT_5_SEMANTIC_JUDGE,
        execution_workspace_relpath=".v0x/sessions/s1",
        write_mode="read_only",
        system_prompt="judge",
        user_prompt="compare",
        expected_schema_name="SemanticJudgmentBatch",
        expected_json_schema={},
    )
    out = drv.execute_dispatch(pkt_a5, project_root=proj, run_sandbox_fn=lambda **kw: None)  # type: ignore[arg-type,return-value]
    assert json.loads(out) == {"ok": True}
    assert len(calls) == 2  # Fell back cleanly when older CLI rejected flag
    cmd0, cwd0, env0 = calls[0]
    assert "--no-session-persistence" in cmd0
    assert cmd0[-1].startswith("judge")
    assert Path(cwd0) != proj.resolve()
    assert not Path(cwd0).exists()  # Ephemeral jail dir cleaned up!
    assert env0["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
    assert env0["CODEX_DISABLE_PROJECT_DOC"] == "1"
    assert "GIT_CEILING_DIRECTORIES" in env0

    # 2. Pure-code read role (Agent 4): locked to pure/round-1
    calls.clear()
    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, **kw: (
            calls.append((cmd, str(kw.get("cwd")), dict(kw.get("env", {})))) or subprocess.CompletedProcess(args=cmd, returncode=0, stdout='{"ok": true}', stderr="")
        ),
    )
    pkt_a4 = SubAgentDispatchPacket(
        dispatch_id="d4",
        batch_id="b4",
        session_id="s1",
        round_num=1,
        agent_role=SubAgentRole.AGENT_4_PURE_CODE_REVERSE,
        execution_workspace_relpath=".v0x/sessions/s1/pure/round-1",
        write_mode="read_only",
        system_prompt="reverse",
        user_prompt="src",
        expected_schema_name="PRDSpec",
        expected_json_schema={},
    )
    drv.execute_dispatch(pkt_a4, project_root=proj, run_sandbox_fn=lambda **kw: None)  # type: ignore[arg-type,return-value]
    assert Path(calls[0][1]) == pure_dir.resolve()

    # 3. L5 black-box Agent 3: ephemeral empty jail dir (NEVER pure dir!)
    calls.clear()
    pkt_l5 = SubAgentDispatchPacket(
        dispatch_id="d3",
        batch_id="b3",
        session_id="s1",
        round_num=1,
        agent_role=SubAgentRole.AGENT_3_TIERED_TESTER,
        test_window="5C_BLACKBOX_E2E",
        execution_workspace_relpath=".v0x/sessions/s1/pure/round-1",
        write_mode="read_only",
        system_prompt="T5_PROJECT_E2E",
        user_prompt="e2e",
        expected_schema_name="TierTestReport",
        expected_json_schema={},
    )
    drv.execute_dispatch(pkt_l5, project_root=proj, run_sandbox_fn=lambda **kw: None)  # type: ignore[arg-type,return-value]
    assert Path(calls[0][1]) != pure_dir.resolve()
    assert Path(calls[0][1]) != proj.resolve()

    # 4. Write role (Agent 6): locked to pure-baseline worktree
    calls.clear()
    pkt_a6 = SubAgentDispatchPacket(
        dispatch_id="d6",
        batch_id="b6",
        session_id="s1",
        round_num=1,
        agent_role=SubAgentRole.AGENT_6_FREEZE_AWARE_PATCHER,
        execution_workspace_relpath=".v0x/worktrees/s1/pure-baseline",
        write_mode="scoped_paths",
        allowed_write_relpaths=["calc.py"],
        system_prompt="patch",
        user_prompt="fix",
        expected_schema_name="PatchCommitReport",
        expected_json_schema={},
    )
    drv.execute_dispatch(pkt_a6, project_root=proj, run_sandbox_fn=lambda **kw: None)  # type: ignore[arg-type,return-value]
    assert Path(calls[0][1]) == wt_dir.resolve()


def test_stripper_contracts_dead_code_pruning_and_stub_detection(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "README.md").write_text("# Old docs\n", encoding="utf-8")
    (src / "LICENSE").write_text("MIT\n", encoding="utf-8")
    (src / "schema.sql").write_text("CREATE TABLE users (id INT);\n", encoding="utf-8")
    (src / "api.proto").write_text('syntax = "proto3";\n', encoding="utf-8")
    (src / "openapi.yaml").write_text("openapi: 3.1.0\n", encoding="utf-8")
    tests_v0x = src / "tests_v0x"
    tests_v0x.mkdir()
    (tests_v0x / "manifest.json").write_text("{}\n", encoding="utf-8")

    (src / "app.py").write_text(
        '"""Docstring."""\n'
        "def _dead_helper() -> int:\n"
        "    return 99\n\n"
        "def _used_helper(x: int) -> int:\n"
        "    return x + 1\n\n"
        "def public_ok(x: int) -> int:\n"
        "    return _used_helper(x)\n\n"
        "def public_stub() -> int:\n"
        "    raise NotImplementedError('todo')\n",
        encoding="utf-8",
    )

    dst = tmp_path / "pure"
    res = strip_workspace_to_pure(src, dst, prune_dead_private=True, detect_stubs=True)
    # Contracts preserved, docs/license/archived tests dropped
    assert "schema.sql" in res.static_asset_files
    assert "api.proto" in res.static_asset_files
    assert "openapi.yaml" in res.static_asset_files
    assert "README.md" in res.dropped_files
    assert "LICENSE" in res.dropped_files
    assert not (dst / "tests_v0x").exists()

    # Dead private helper pruned, used helper preserved, stub detected!
    assert "app.py::_dead_helper" in res.removed_dead_code
    assert "app.py::public_stub" in res.detected_stubs
    purified = (dst / "app.py").read_text(encoding="utf-8")
    assert "_dead_helper" not in purified
    assert "_used_helper" in purified


def test_hook2_5b_contracts_5c_blackbox_and_hook4_full_engineering_docs(tmp_path: Path) -> None:
    repo = tmp_path / "hook_repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
    (repo / "lib.py").write_text("def helper(x: int) -> int:\n    return x * 2\n", encoding="utf-8")
    (repo / "svc.py").write_text("from lib import helper\n\ndef compute(x: int) -> int:\n    return helper(x) + 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(repo), check=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-m", "init"],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )
    branch, sha = ensure_repo_ready_for_session(repo, "brownfield")
    ast_idx = index_repository_ast(repo)
    prd = PRDSpec(
        version_tag="v0",
        source_mode="brownfield",
        project_name="svc",
        target_languages=["python"],
        business_goal="Compute",
        boundaries=BoundarySpec(positive_boundaries=["compute(2) == 5"], negative_boundaries=["no net"]),
        modules=[
            ModuleSpec(entity_id="lib.py", file_path="lib.py", language="python", responsibility="Lib"),
            ModuleSpec(entity_id="svc.py", file_path="svc.py", language="python", responsibility="Svc"),
        ],
        e2e_acceptance_scenarios=["compute(2) == 5"],
    )

    # Window 5B (T4_MODULE): neighbor interface contract included in related_type_dtos
    s_5b = pre_test_slice_hook(repo, TestTier.T4_MODULE, "svc.py", ast_idx, prd)
    assert s_5b.hook_result.passed is True
    assert "lib.py" in s_5b.related_type_dtos
    assert "helper" in s_5b.related_type_dtos

    # Window 5C (T5_PROJECT_E2E): ZERO internal source code leaked
    s_5c = pre_test_slice_hook(repo, TestTier.T5_PROJECT_E2E, "project::svc", ast_idx, prd)
    assert s_5c.hook_result.passed is True
    assert "return helper(x)" not in s_5c.sliced_source
    assert "compute(2) == 5" in s_5c.sliced_source

    # 1-hop dependency slice + alignment score
    one_hop = compute_1hop_dependency_slice(["lib.py"], ast_idx)
    assert set(one_hop) == {"lib.py", "svc.py"}
    assert compute_alignment_score(prd, []) == 100.0
    score_partial = compute_alignment_score(
        prd,
        [
            DiffItem(
                diff_id="d1",
                entity_id="svc.py::compute",
                aspect="semantics",
                verdict=SemanticVerdict.MISSING,
                expected_spec="x",
                actual_spec="y",
                rationale="gap",
            )
        ],
        expected_semantic_pairs_count=10,
    )
    assert 0.0 < score_partial < 100.0

    # Hook 4 allows full companion engineering docs while keeping AST zero-logic-change guarantee
    pure_final = tmp_path / "pure_final"
    strip_res = strip_workspace_to_pure(repo, pure_final)
    pure_ast = index_repository_ast(pure_final)
    wt = create_worktree(repo, "s-docs", "release-final", sha)
    (wt.path / "README.md").write_text("# Svc\n\n" + "Complete project overview documentation. " * 3 + "\n", encoding="utf-8")
    (wt.path / "API_DOCS.md").write_text("# API\n\n" + "Public API documentation for compute service. " * 3 + "\n", encoding="utf-8")
    (wt.path / "docs").mkdir(parents=True, exist_ok=True)
    (wt.path / "docs" / "ARCHITECTURE.md").write_text("# Arch\n\nLayered architecture.\n", encoding="utf-8")
    (wt.path / "docs" / "DEPLOYMENT.md").write_text("# Deploy\n\nRun in container.\n", encoding="utf-8")
    (wt.path / "CHANGELOG.md").write_text("# Changelog\n\n- Initial.\n", encoding="utf-8")
    (wt.path / "LICENSE").write_text("MIT License\n", encoding="utf-8")

    h4 = post_assembly_integrity_hook(
        repo,
        wt.path,
        expected_branch=wt.branch,
        expected_main_head=sha,
        batch_base_sha=wt.base_sha,
        assembly_mode="finalize_docs",
        assigned_source_relpaths=["lib.py", "svc.py"],
        pure_final_dir=pure_final,
        pure_final_ast=pure_ast,
        pure_final_functional_assets_hash=strip_res.functional_assets_hash,
        v0_prd=prd,
        expected_pure_final_tree_hash=strip_res.pure_tree_hash,
    )
    assert h4.passed is True, h4.blocked_items

    # Verify audit directory write is STILL forbidden
    audit_file = wt.path / "docs" / "v0x_audit" / "evil.md"
    audit_file.parent.mkdir(parents=True, exist_ok=True)
    audit_file.write_text("tamper\n", encoding="utf-8")
    h4_bad = post_assembly_integrity_hook(
        repo,
        wt.path,
        expected_branch=wt.branch,
        expected_main_head=sha,
        batch_base_sha=wt.base_sha,
        assembly_mode="finalize_docs",
        assigned_source_relpaths=["lib.py", "svc.py"],
        pure_final_dir=pure_final,
        pure_final_ast=pure_ast,
        pure_final_functional_assets_hash=strip_res.functional_assets_hash,
        v0_prd=prd,
        auto_reset_on_fail=False,
    )
    assert h4_bad.passed is False
    assert any("AUDIT_DIR_WRITE_FORBIDDEN" in x for x in h4_bad.blocked_items)


def test_git_diff_pure_baseline_sync_local_vars_mindmap_and_dashboard_snapshot(tmp_path: Path) -> None:
    proj = tmp_path / "full_proj"
    proj.mkdir()
    summary = run_autopilot(
        proj,
        "Build deterministic calculator",
        driver=DeterministicMockDriver(inject_round1_bug=True),
        auto_approve=True,
        freeze_consecutive_rounds=1,
    )
    assert summary.converged is True
    assert summary.archived_tests_relpath == "tests_v0x"
    assert (proj / "tests_v0x" / "manifest.json").is_file()
    assert (proj / "docs" / "ARCHITECTURE.md").is_file()
    assert (proj / "docs" / "DEPLOYMENT.md").is_file()
    assert (proj / "CHANGELOG.md").is_file()

    # Dashboard snapshot exposes hyperparams, alignment_score, frozen_module_ids, module_freeze_status
    snap = build_session_snapshot(proj, session_id=summary.session_id)
    sess = snap["session"]
    assert sess["hyperparams"]["alignment_threshold"] == 98.0
    assert sess["alignment_score"] == 100.0
    assert sess["archived_tests_relpath"] == "tests_v0x"
    assert "calc.py" in sess["frozen_module_ids"]
    assert any(m["module_id"] == "calc.py" and m["is_frozen"] is True for m in sess["module_freeze_status"])
    assert len(sess["frozen_pure_code_sha256"]) == 64

    # Local variable extraction & mindmap `local_variable` leaf nodes
    ws = tmp_path / "lv_ws"
    ws.mkdir()
    (ws / "sample.py").write_text(
        "GLOBAL_RATE = 10\n\n"
        "def compute(x: int) -> int:\n"
        "    scaled = x * GLOBAL_RATE\n"
        "    result = scaled + 1\n"
        "    return result\n",
        encoding="utf-8",
    )
    idx = index_repository_ast(ws)
    lvars = {name for name, _ln in idx.local_variables.get("sample.py::compute", [])}
    assert {"scaled", "result"} <= lvars

    prd = PRDSpec(
        version_tag="v0",
        source_mode="greenfield",
        project_name="lv",
        target_languages=["python"],
        business_goal="Local var traceability",
        boundaries=BoundarySpec(positive_boundaries=["compute"], negative_boundaries=["no net"]),
        modules=[ModuleSpec(entity_id="sample.py", file_path="sample.py", language="python", responsibility="Sample")],
        e2e_acceptance_scenarios=["compute(1) == 11"],
    )
    mm_out = tmp_path / "docs" / "mm.html"
    render_interactive_mindmap_html("lv", prd, [], idx, workspace_root=ws, output_path=mm_out, repo_root=tmp_path)
    html = mm_out.read_text(encoding="utf-8")
    m = re.search(r'<script id="v0x-mindmap-data" type="application/json">(.*?)</script>', html, flags=re.DOTALL)
    assert m is not None
    data = json.loads(m.group(1))
    local_nodes = [n for n in data["nodes"] if n["node_kind"] == "local_variable"]
    local_labels = {n["label"] for n in local_nodes}
    assert {"scaled", "result"} <= local_labels

    # Test pure-baseline worktree sync & git diff helper
    subprocess.run(["git", "init", "-b", "main"], cwd=str(ws), check=True, capture_output=True)
    subprocess.run(["git", "add", "-A"], cwd=str(ws), check=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-m", "c1"],
        cwd=str(ws),
        check=True,
        capture_output=True,
    )
    _br, sha1 = ensure_repo_ready_for_session(ws, "brownfield")
    wt = create_worktree(ws, "s-sync", "pure-baseline", sha1)
    pure_tmp = tmp_path / "pure_tmp"
    pure_tmp.mkdir()
    (pure_tmp / "sample.py").write_text("GLOBAL_RATE = 20\n", encoding="utf-8")
    sync_pure_dir_to_worktree(pure_tmp, wt.path)
    sha2 = commit_worktree_changes(wt.path, "purify")
    changed, diff_txt = compute_git_diff_between_commits(wt.path, sha1, sha2)
    assert changed == ["sample.py"]
    assert "GLOBAL_RATE = 20" in diff_txt

    # Confirm V0x repo itself still passes zero-exemption privacy scan
    repo_root = Path(__file__).resolve().parent.parent
    priv = scan_repository_privacy(repo_root)
    assert priv.passed, f"Privacy violations: {priv.violations}"


def test_unified_prd_schema_key_level_dual_diff_and_html_traceability(tmp_path: Path) -> None:
    from v0x.core.protocol_broker import validate_prd_against_canonical_schema
    from v0x.core.schemas import (
        CANONICAL_PRD_TOP_KEYS,
        PRD_SCHEMA_VERSION,
        get_canonical_prd_json_schema,
    )
    from v0x.engines.diff_engine import (
        build_key_level_diff_slice_for_judge,
        build_patch_work_order,
        compute_schema_field_diffs,
        flatten_prd_to_schema_keys,
    )
    from v0x.engines.visualizer import render_dual_diff_html

    # 1. Canonical PRD JSON Schema & validator
    schema = get_canonical_prd_json_schema()
    assert schema["type"] == "object"
    for top_key in CANONICAL_PRD_TOP_KEYS:
        assert top_key in schema["properties"]

    v0 = _sample_prd()
    assert validate_prd_against_canonical_schema(v0) == []
    bad_ver = v0.model_copy(update={"schema_version": "9.9"})
    errs = validate_prd_against_canonical_schema(bad_ver)
    assert any(PRD_SCHEMA_VERSION in e for e in errs)

    # 2. Key-level flattening & dual diff (MODIFIED / ADDED / REMOVED / MATCHED)
    flat_v0 = flatten_prd_to_schema_keys(v0)
    assert "modules[calc.py].functions[calc.py::add].signature" in flat_v0

    vn_mod = PRDSpec(
        version_tag="v1",
        source_mode="reverse_engineered",
        project_name="demo",
        target_languages=["python"],
        business_goal="Demo arithmetic service",
        boundaries=BoundarySpec(
            positive_boundaries=["add(a, b) returns integer sum"],
            negative_boundaries=[],
        ),
        modules=[
            ModuleSpec(
                entity_id="calc.py",
                file_path="calc.py",
                language="python",
                responsibility="Arithmetic module (updated)",
                functions=[
                    FunctionSpec(
                        entity_id="calc.py::add",
                        name="add",
                        language="python",
                        signature="def add(a: int, b: int) -> int",
                        responsibility="Return sum",
                        inputs_contract=["a: int", "b: int"],
                        outputs_contract=["int"],
                    ),
                    FunctionSpec(
                        entity_id="calc.py::extra",
                        name="extra",
                        language="python",
                        signature="def extra() -> int",
                        responsibility="Redundant helper",
                        inputs_contract=[],
                        outputs_contract=["int"],
                    ),
                ],
            )
        ],
        e2e_acceptance_scenarios=["add(2, 3) == 5"],
    )
    fdiffs, fstats = compute_schema_field_diffs(v0, vn_mod, comparison_kind="vertical_vs_anchor")
    # Empty negative_boundaries on reverse_engineered PRD is skipped from mechanical mismatch
    assert not any(d.schema_key == "boundaries.negative_boundaries" for d in fdiffs)
    kinds_by_key = {d.schema_key: d.change_kind for d in fdiffs}
    assert kinds_by_key["modules[calc.py].responsibility"] == "MODIFIED"
    assert kinds_by_key["modules[calc.py].functions[calc.py::extra].signature"] == "ADDED"
    assert fstats.matched_keys > 0
    assert fstats.modified_keys >= 1
    assert fstats.added_keys >= 1
    assert 0.0 < fstats.field_alignment_percent < 100.0

    # Key-level judge slice JSON & PatchWorkOrder.field_diffs
    j_slice = build_key_level_diff_slice_for_judge(fdiffs, [], fstats)
    parsed_slice = json.loads(j_slice)
    assert parsed_slice["field_alignment_stats"]["total_keys"] == fstats.total_keys
    assert len(parsed_slice["vertical_vs_anchor_changed_keys"]) == len(fdiffs)

    ws_idx = tmp_path / "wo_ws"
    ws_idx.mkdir()
    (ws_idx / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    ast_idx = index_repository_ast(ws_idx)
    wo = build_patch_work_order(
        round_num=1,
        base_worktree_relpath=".v0x/worktrees/s1/pure-baseline",
        base_commit_sha="abcdef12",
        v0_prd=v0,
        ast_index=ast_idx,
        failed_test_reports=[],
        vertical_diffs=[],
        frozen_entity_ids=[],
        field_diffs=fdiffs,
    )
    assert len(wo.field_diffs) == len(fdiffs)
    assert any("[modules[calc.py].responsibility]" in a for a in wo.action_items)

    # 3. Dual-diff HTML renders field alignment stats & key-level diffs safely (XSS-escaped)
    xss_fdiffs = [
        d.model_copy(update={"current_value": "</script><img src=x>"}) if d.change_kind == "MODIFIED" else d
        for d in fdiffs
    ]
    dd = DualDiffReport(
        phase="post_v0_convergence",
        round_num=1,
        anchor_version_tag="v0",
        prev_version_tag="v0",
        current_version_tag="v1",
        stage_rank=5,
        progress_fingerprint="fp123456",
        is_converged=False,
        vertical_field_diffs=xss_fdiffs,
        field_alignment_stats=fstats,
    )
    html_path = tmp_path / "docs" / "dd_schema.html"
    render_dual_diff_html(dd, html_path, repo_root=tmp_path)
    dd_html = html_path.read_text(encoding="utf-8")
    assert "</script><img src=x>" not in dd_html
    assert "field-stats-card" in dd_html
    assert "field-diff-grid" in dd_html
    assert "modules[calc.py].responsibility" in dd_html

    # 4. Full autopilot persists prd_schema.json, exposes field_alignment_stats in snapshot, and populates schema_key in mindmap
    ap_dir = tmp_path / "ap_schema"
    ap_dir.mkdir()
    summary = run_autopilot(
        ap_dir,
        "Build deterministic calculator",
        driver=DeterministicMockDriver(inject_round1_bug=True),
        auto_approve=True,
    )
    assert summary.converged is True
    assert (ap_dir / ".v0x" / "sessions" / summary.session_id / "prd_schema.json").is_file()
    snap = build_session_snapshot(ap_dir, session_id=summary.session_id)
    assert snap["session"]["field_alignment_stats"] is not None
    assert snap["session"]["field_alignment_stats"]["total_keys"] > 0

    mm_path = ap_dir / "docs" / "v0x_audit" / "mindmap.html"
    mm_html = mm_path.read_text(encoding="utf-8")
    m = re.search(r'<script id="v0x-mindmap-data" type="application/json">(.*?)</script>', mm_html, flags=re.DOTALL)
    assert m is not None
    mm_data = json.loads(m.group(1))
    schema_keys = {n.get("schema_key") for n in mm_data["nodes"] if n.get("schema_key")}
    assert "project_name" in schema_keys
    assert "modules[calc.py]" in schema_keys
    assert "modules[calc.py].functions[calc.py::add]" in schema_keys


def test_preflight_fixes_protocol_stubs_dead_code_safety_agent4_inc_and_agent5_chunking(tmp_path: Path) -> None:
    from v0x.core.schemas import ModuleReverseOutput, SessionState
    from v0x.core.state_machine import V0xStateMachine

    # 1. typing.Protocol methods are NOT flagged as stubs
    proto_src = tmp_path / "proto_src"
    proto_src.mkdir()
    (proto_src / "iface.py").write_text(
        "from typing import Protocol\n\n"
        "class Backend(Protocol):\n"
        "    def run(self, x: int) -> int: ...\n"
        "    def stop(self) -> None: ...\n\n"
        "def real_stub() -> int:\n"
        "    ...\n",
        encoding="utf-8",
    )
    proto_dst = tmp_path / "proto_pure"
    proto_res = strip_workspace_to_pure(proto_src, proto_dst, detect_stubs=True)
    assert "iface.py::real_stub" in proto_res.detected_stubs
    assert not any("Backend::" in s for s in proto_res.detected_stubs)

    # 2. Dead private code pruning preserves decorated, module-called, callback, private-method-called, and cross-file helpers
    dc_src = tmp_path / "dc_src"
    dc_src.mkdir()
    (dc_src / "mod.py").write_text(
        "def _genuinely_dead() -> int:\n"
        "    return 1\n\n"
        "def _mod_called() -> str:\n"
        "    return '0.1'\n\n"
        "def _used_by_private_method(x: int) -> int:\n"
        "    return x + 1\n\n"
        "def _callback_ref() -> None:\n"
        "    return None\n\n"
        "def _cross_file_helper() -> int:\n"
        "    return 42\n\n"
        "def decorator(fn):\n"
        "    return fn\n\n"
        "@decorator\n"
        "def _decorated_priv() -> int:\n"
        "    return 7\n\n"
        "VERSION = _mod_called()\n"
        "HOOK = _callback_ref\n\n"
        "class Worker:\n"
        "    def _helper_method(self, x: int) -> int:\n"
        "        return _used_by_private_method(x)\n",
        encoding="utf-8",
    )
    (dc_src / "consumer.py").write_text(
        "from mod import _cross_file_helper\n\n"
        "def use_it() -> int:\n"
        "    return _cross_file_helper()\n",
        encoding="utf-8",
    )
    dc_dst = tmp_path / "dc_pure"
    dc_res = strip_workspace_to_pure(dc_src, dc_dst, prune_dead_private=True)
    assert dc_res.removed_dead_code == ["mod.py::_genuinely_dead"]
    mod_txt = (dc_dst / "mod.py").read_text(encoding="utf-8")
    assert "_genuinely_dead" not in mod_txt
    for kept in ("_mod_called", "_used_by_private_method", "_callback_ref", "_cross_file_helper", "_decorated_priv"):
        assert kept in mod_txt

    # 3. Autopilot persists prd_v0.json and prd_vn.json into session & published audit directory
    ap_dir = tmp_path / "ap_prd_arts"
    ap_dir.mkdir()
    summary = run_autopilot(
        ap_dir,
        "Build deterministic calculator",
        driver=DeterministicMockDriver(),
        auto_approve=True,
    )
    assert summary.converged is True
    for name in ("prd_schema.json", "prd_v0.json", "prd_vn.json"):
        assert (ap_dir / ".v0x" / "sessions" / summary.session_id / name).is_file()
        assert (ap_dir / "docs" / "v0x_audit" / name).is_file()

    # 4. Agent 4 incremental_merge does not fall through to rejection
    sm = V0xStateMachine(ap_dir)
    sess_row = sm.ledger.get_session(summary.session_id)
    assert sess_row is not None
    v0 = PRDSpec.model_validate(sess_row["payload"]["v0_prd"])
    with sm.ledger.write_transaction() as tx:
        from v0x.core.schemas import SubAgentDispatchPacket
        did_inc = "d-inc-test"
        pkt_inc = SubAgentDispatchPacket(
            dispatch_id=did_inc,
            batch_id="b-inc-test",
            session_id=summary.session_id,
            round_num=2,
            agent_role=SubAgentRole.AGENT_4_PURE_CODE_REVERSE,
            execution_workspace_relpath=sess_row["payload"]["current_pure_rel"],
            write_mode="read_only",
            system_prompt="inc",
            user_prompt="inc",
            expected_schema_name="ModuleReverseOutput",
            expected_json_schema=ModuleReverseOutput.model_json_schema(),
        )
        p_copy = dict(sess_row["payload"])
        p_copy.setdefault("dispatch_meta", {})[did_inc] = {
            "expected_chunk_id": "incremental-r2",
            "assigned_module_ids": [v0.modules[0].entity_id],
            "incremental_merge": True,
            "expected_version_tag": "v2",
            "expected_source_mode": "reverse_engineered",
        }
        sm.ledger.upsert_session(
            session_id=summary.session_id,
            mode=sess_row["mode"],
            target_branch=sess_row["target_branch"],
            base_target_sha=sess_row["base_target_sha"],
            current_state=SessionState.REVERSING_VN,
            sub_phase="incremental_diff",
            paused_from_state=None,
            paused_from_sub_phase=None,
            round_num=2,
            state_seq=int(sess_row["state_seq"]) + 1,
            payload=p_copy,
            conn=tx,
        )
        sm.ledger.insert_dispatch(pkt_inc, conn=tx)
    inc_out = ModuleReverseOutput(chunk_id="incremental-r2", modules=[v0.modules[0]])
    inc_res = sm.submit_artifact(summary.session_id, did_inc, inc_out.model_dump_json())
    assert inc_res.accepted is True, inc_res.validation_errors
    assert inc_res.current_state == SessionState.JUDGING_SEMANTICS

    # 5. Agent 5 chunking splits large entity sets (> 80 pairs) and aggregates batches cleanly
    big_funcs = [
        FunctionSpec(
            entity_id=f"big.py::fn_{i}",
            name=f"fn_{i}",
            language="python",
            signature=f"def fn_{i}() -> int",
            responsibility=f"fn {i}",
            inputs_contract=[],
            outputs_contract=["int"],
        )
        for i in range(45)
    ]
    big_prd = PRDSpec(
        version_tag="v0",
        source_mode="greenfield",
        project_name="big",
        target_languages=["python"],
        business_goal="Big",
        boundaries=BoundarySpec(positive_boundaries=["ok"], negative_boundaries=["no net"]),
        modules=[
            ModuleSpec(
                entity_id="big.py",
                file_path="big.py",
                language="python",
                responsibility="Big mod",
                functions=big_funcs,
            )
        ],
        e2e_acceptance_scenarios=["ok"],
    )
    a5_payload: dict = {"dispatch_meta": {}}
    a5_pkts = sm._build_agent_5_dispatches(
        sid="s-big",
        round_num=1,
        payload=a5_payload,
        v0_prd=big_prd,
        vn_prd=big_prd.model_copy(update={"version_tag": "v1", "source_mode": "reverse_engineered"}),
    )
    assert len(a5_pkts) == 3  # 91 entity pairs -> 2 entity chunks (80 + 11) + 1 boundary chunk
    assert a5_pkts[-1].batch_id == a5_pkts[0].batch_id
    chunk_ids = [a5_payload["dispatch_meta"][p.dispatch_id]["expected_chunk_id"] for p in a5_pkts]
    assert chunk_ids == ["chunk-0", "chunk-1", "chunk-boundaries"]
    total_pairs = sum(len(a5_payload["dispatch_meta"][p.dispatch_id]["expected_pairs"]) for p in a5_pkts)
    assert total_pairs == 1 + 45 * 2 + 2

    # 6. Brownfield init_session prunes dead private code consistently with convergence round 1,
    #    and Hook 2 failure scopes allowed_write_relpaths strictly to the failing module.
    bf_repo = tmp_path / "bf_consistency"
    bf_repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=str(bf_repo), check=True, capture_output=True)
    (bf_repo / "alpha.py").write_text(
        "def _dead_only() -> int:\n    return 9\n\ndef live_a() -> int:\n    return 1\n",
        encoding="utf-8",
    )
    (bf_repo / "beta.py").write_text("def live_b() -> int:\n    return 2\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(bf_repo), check=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-m", "init"],
        cwd=str(bf_repo),
        check=True,
        capture_output=True,
    )
    bf_sm = V0xStateMachine(bf_repo)
    bf_init = bf_sm.init_session(mode="brownfield")
    bf_pure_alpha = (
        bf_repo / ".v0x" / "sessions" / bf_init.session_id / "pure" / "brownfield" / "alpha.py"
    ).read_text(encoding="utf-8")
    assert "_dead_only" not in bf_pure_alpha
    assert "live_a" in bf_pure_alpha

    bf_row = bf_sm.ledger.get_session(bf_init.session_id)
    assert bf_row is not None
    bf_v0 = PRDSpec(
        version_tag="v0",
        source_mode="brownfield",
        project_name="bf_consistency",
        target_languages=["python"],
        business_goal="Consistency test",
        boundaries=BoundarySpec(positive_boundaries=["live_a"], negative_boundaries=["no net"]),
        modules=[
            ModuleSpec(entity_id="alpha.py", file_path="alpha.py", language="python", responsibility="A"),
            ModuleSpec(entity_id="beta.py", file_path="beta.py", language="python", responsibility="B"),
        ],
        e2e_acceptance_scenarios=["live_a() == 1"],
    )
    p_bf = dict(bf_row["payload"])
    p_bf["v0_prd"] = bf_v0.model_dump(mode="json")
    p_bf["dev_worktree_rel"] = ".v0x/sessions/" + bf_init.session_id + "/pure/brownfield"
    p_bf["dev_base_sha"] = "00000000"
    p_bf["current_pure_rel"] = ".v0x/sessions/" + bf_init.session_id + "/pure/brownfield"
    with bf_sm.ledger.write_transaction() as tx:
        res_patch = bf_sm._handle_round_failure_or_patch(
            tx=tx,
            row=bf_row,
            payload=p_bf,
            round_num=1,
            stage_rank=0,
            failed_tier=TestTier.T1_FUNCTION,
            failed_entity_ids=["alpha.py::missing_fn"],
            vertical_diffs=[],
            hooks=[],
        )
    assert res_patch.current_state == SessionState.PATCHING
    assert res_patch.next_dispatches[0].allowed_write_relpaths == ["alpha.py"]

    # 7. compute_structural_diffs exempts live private base classes/overrides/callbacks/module-called
    #    helpers while STILL flagging genuinely unreachable dead private functions as REDUNDANT.
    from v0x.engines.diff_engine import compute_structural_diffs

    sd_dir = tmp_path / "sd_live_priv"
    sd_dir.mkdir()
    (sd_dir / "svc.py").write_text(
        "def _mod_init() -> int:\n"
        "    return 1\n\n"
        "def _leaf_used_by_override() -> int:\n"
        "    return 2\n\n"
        "def _dead_private() -> int:\n"
        "    return 99\n\n"
        "def _deco(fn):\n"
        "    return fn\n\n"
        "@_deco\n"
        "def _decorated_cb() -> int:\n"
        "    return 3\n\n"
        "class _PrivateBase:\n"
        "    def _hook(self) -> int:\n"
        "        return _leaf_used_by_override()\n\n"
        "class PublicImpl(_PrivateBase):\n"
        "    def run(self) -> int:\n"
        "        return self._hook()\n\n"
        "INIT_VAL = _mod_init()\n",
        encoding="utf-8",
    )
    sd_ast = index_repository_ast(sd_dir)
    sd_prd = PRDSpec(
        version_tag="v0",
        source_mode="brownfield",
        project_name="sd_live_priv",
        target_languages=["python"],
        business_goal="Test live private diff exemption",
        boundaries=BoundarySpec(positive_boundaries=["PublicImpl.run"], negative_boundaries=["no net"]),
        modules=[
            ModuleSpec(
                entity_id="svc.py",
                file_path="svc.py",
                language="python",
                responsibility="Service",
            )
        ],
        e2e_acceptance_scenarios=["PublicImpl().run() == 2"],
    )
    # Include PublicImpl and PublicImpl::run in prd_ids
    from v0x.core.schemas import TypeContainerSpec

    sd_prd = sd_prd.model_copy(
        update={
            "modules": [
                ModuleSpec(
                    entity_id="svc.py",
                    file_path="svc.py",
                    language="python",
                    responsibility="Service",
                    types=[
                        TypeContainerSpec(
                            entity_id="svc.py::PublicImpl",
                            name="PublicImpl",
                            kind="class",
                            language="python",
                            responsibility="Public subclass",
                            methods=[
                                FunctionSpec(
                                    entity_id="svc.py::PublicImpl::run",
                                    name="run",
                                    language="python",
                                    signature="def run(self) -> int",
                                    responsibility="Run hook",
                                    inputs_contract=[],
                                    outputs_contract=["int"],
                                )
                            ],
                        )
                    ],
                )
            ]
        }
    )
    sd_diffs = compute_structural_diffs(sd_prd, sd_ast)
    sd_redundant = [d.entity_id for d in sd_diffs if d.verdict == SemanticVerdict.REDUNDANT]
    assert sd_redundant == ["svc.py::_dead_private"]

