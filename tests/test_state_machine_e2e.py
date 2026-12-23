"""External temporary-directory end-to-end smoke tests for V0xStateMachine and CLI."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

from typer.testing import CliRunner

from v0x.cli import app
from v0x.core.schemas import (
    BoundarySpec,
    BuildManifest,
    ClarifyingQuestion,
    FinalAssemblyOutput,
    FunctionSpec,
    HumanDecisionPayload,
    MindmapNodeMeta,
    MockInspectionResult,
    ModuleSpec,
    PRDSpec,
    PatchCommitReport,
    ReviewOutput,
    SemanticJudgmentBatch,
    SemanticJudgmentItem,
    SemanticVerdict,
    SessionState,
    SubAgentRole,
    TestCaseExecution,
    TestTier,
    TierTestReport,
)
from v0x.core.state_machine import StateMachineError, V0xStateMachine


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


def _calc_prd(*, version_tag: str, source_mode: str, neg: list[str] | None = None) -> PRDSpec:
    return PRDSpec(
        version_tag=version_tag,
        source_mode=source_mode,  # type: ignore[arg-type]
        project_name="calc",
        target_languages=["python"],
        business_goal="Deterministic integer calculator",
        boundaries=BoundarySpec(
            positive_boundaries=["Support add(a, b)"],
            negative_boundaries=["No network access"] if neg is None else neg,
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
                        responsibility="Return a + b",
                        inputs_contract=["a: int", "b: int"],
                        outputs_contract=["int sum"],
                    )
                ],
            )
        ],
        e2e_acceptance_scenarios=["add(2, 3) == 5"],
    )


def _mock_ok() -> MockInspectionResult:
    return MockInspectionResult(
        has_stub_or_empty_impl=False,
        has_hardcoded_mock_return=False,
        has_unimplemented_branch=False,
        evidence="verified real implementation",
    )


def test_greenfield_full_two_round_convergence_1a_1b_1a_cli_atfile_and_tier_lock(tmp_path: Path) -> None:
    repo = tmp_path / "greenfield_repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")

    sm = V0xStateMachine(repo)
    init_res = sm.init_session(
        mode="greenfield",
        raw_goal_or_change_request="Build a deterministic calculator module calc.py with add(a, b)",
        target_languages=["python"],
    )
    sid = init_res.session_id
    assert init_res.current_state == SessionState.REFINING_DECOMPOSING
    d_1a_1 = init_res.next_dispatches[0]

    # Submit Agent 1A draft-1 via CLI `--artifact-json @file`!
    rev1 = ReviewOutput(
        decomposed_prd=_calc_prd(version_tag="draft-1", source_mode="greenfield"),
        blind_spots=[
            ClarifyingQuestion(
                question_id="q1",
                category="boundary",
                question="Should add accept negative integers?",
                why_it_matters="Defines numeric domain",
                suggested_options=["Yes", "Non-negative only"],
            )
        ],
        readiness_score=70,
    )
    payload_file = tmp_path / "rev1.json"
    payload_file.write_text(rev1.model_dump_json(), encoding="utf-8")

    runner = CliRunner()
    cli_res = runner.invoke(
        app,
        [
            "submit",
            "--session-id",
            sid,
            "--dispatch-id",
            d_1a_1.dispatch_id,
            "--artifact-json",
            f"@{payload_file}",
            "--project-root",
            str(repo),
            "--json",
        ],
    )
    assert cli_res.exit_code == 0, cli_res.output
    sub1 = json.loads(cli_res.output)
    assert sub1["current_state"] == SessionState.AWAITING_HUMAN_REFINEMENT.value
    assert "readiness_score=70/100" in sub1["human_decision_prompt"]

    # Idempotent replay on already-ACCEPTED dispatch returns idempotent_replay=True!
    replay = sm.submit_artifact(sid, d_1a_1.dispatch_id, rev1.model_dump_json())
    assert replay.idempotent_replay is True and replay.accepted is True

    # 100% PRD v0 gate: attempting lock_v0 while readiness_score=70 (<100) MUST fail with PRD_V0_NOT_100_ALIGNED!
    try:
        sm.submit_human_decision(sid, HumanDecisionPayload(action="lock_v0").model_dump_json())
        raise AssertionError("Expected PRD_V0_NOT_100_ALIGNED when locking v0 at score 70")
    except StateMachineError as exc:
        assert exc.code == "PRD_V0_NOT_100_ALIGNED"

    # Test 1A -> 1B -> 1A refinement loop (Invariant #29)!
    dec_refine = HumanDecisionPayload(
        action="continue_refining",
        question_answers={"q1": "Yes, support all Python ints"},
        confirm_lock_after_distill=False,
    )
    ref_res = sm.submit_human_decision(sid, dec_refine.model_dump_json())
    assert ref_res.current_state == SessionState.REFINING_DISTILLING
    d_1b = ref_res.next_dispatches[0]

    distilled = _calc_prd(version_tag="draft-1", source_mode="greenfield")
    after_1b = sm.submit_artifact(sid, d_1b.dispatch_id, distilled.model_dump_json())
    # Must loop back to Agent 1A for draft-2 re-evaluation (NOT bounce directly to AWAITING_HUMAN_REFINEMENT!)
    assert after_1b.current_state == SessionState.REFINING_DECOMPOSING
    d_1a_2 = after_1b.next_dispatches[0]
    assert d_1a_2.agent_role == SubAgentRole.AGENT_1A_DECOMPOSER

    rev2 = ReviewOutput(
        decomposed_prd=_calc_prd(version_tag="draft-2", source_mode="greenfield"),
        blind_spots=[],
        readiness_score=100,
    )
    await2 = sm.submit_artifact(sid, d_1a_2.dispatch_id, rev2.model_dump_json())
    assert await2.current_state == SessionState.AWAITING_HUMAN_REFINEMENT

    # Lock v0 -> BUILDING_GREENFIELD (Agent 2)
    lock_res = sm.submit_human_decision(sid, HumanDecisionPayload(action="lock_v0").model_dump_json())
    assert lock_res.current_state == SessionState.BUILDING_GREENFIELD
    d_2 = lock_res.next_dispatches[0]
    wt_dev = repo / d_2.execution_workspace_relpath

    # Deliberately write BUGGY Round 1 implementation (`a - b`) to force Round 1 T1 fail -> PATCHING -> Round 2 converge!
    (wt_dev / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a - b\n", encoding="utf-8")
    bm = BuildManifest(workspace_relpath=d_2.execution_workspace_relpath, created_files=["calc.py"])
    r1_t1 = sm.submit_artifact(sid, d_2.dispatch_id, bm.model_dump_json())
    assert r1_t1.current_state == SessionState.TESTING_T1_FUNCTION
    d_t1_r1 = r1_t1.next_dispatches[0]

    # Run real sandbox test on buggy Round 1 -> observe failure
    rcpt_r1 = sm.run_sandbox_command(
        session_id=sid,
        dispatch_id=d_t1_r1.dispatch_id,
        command=f'{sys.executable} -c "import calc; res = calc.add(2, 3); print(\'GOT=\', res); raise SystemExit(0 if res == 5 else 1)"',
    )
    assert rcpt_r1.exit_code == 1
    meta_r1 = json.loads(d_t1_r1.user_prompt.split("外部沙箱测试运行指引")[1].split("\n", 1)[1].strip())
    assert meta_r1["dispatch_id"] == d_t1_r1.dispatch_id

    sess_row = sm.ledger.get_session(sid)
    assert sess_row is not None
    dm_r1 = sess_row["payload"]["dispatch_meta"][d_t1_r1.dispatch_id]
    fail_t1_rep = TierTestReport(
        tier=TestTier.T1_FUNCTION,
        target_entity_id=dm_r1["target_entity_id"],
        language="python",
        closure_hash=dm_r1["closure_hash"],
        contract_hash=dm_r1["contract_hash"],
        mock_inspection=_mock_ok(),
        test_cases=[
            TestCaseExecution(
                case_id="c1",
                description="add(2,3)==5",
                sandbox_receipt_id=rcpt_r1.receipt_id,
                observed_exit_code=1,
                verbatim_output_substring="GOT= -1",
                concrete_input="2, 3",
                expected_output="5",
                actual_output="-1",
                passed=False,
            )
        ],
        overall_passed=False,
        failure_root_cause="Returned a - b instead of a + b",
    )
    patch_res = sm.submit_artifact(sid, d_t1_r1.dispatch_id, fail_t1_rep.model_dump_json())
    # Invariant #12: PATCHING MUST NOT return empty next_dispatches!
    assert patch_res.current_state == SessionState.PATCHING
    assert len(patch_res.next_dispatches) == 1
    d_6 = patch_res.next_dispatches[0]
    assert d_6.agent_role == SubAgentRole.AGENT_6_FREEZE_AWARE_PATCHER

    # Agent 6 fixes calc.py -> Hook 3 passes -> Round 2 convergence starts!
    (wt_dev / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    pcr = PatchCommitReport(
        round_num=1,
        workspace_relpath=d_6.execution_workspace_relpath,
        modified_files=["calc.py"],
        addressed_failed_entity_ids=["calc.py::add"],
        confirmed_no_frozen_entity_touched=True,
    )
    r2_t1 = sm.submit_artifact(sid, d_6.dispatch_id, pcr.model_dump_json())
    assert r2_t1.current_state == SessionState.TESTING_T1_FUNCTION

    # Helper to pass T1, T4, and T5 dispatches cleanly
    def _pass_test_dispatch(pkt: object) -> object:
        row_cur = sm.ledger.get_session(sid)
        assert row_cur is not None
        dm = row_cur["payload"]["dispatch_meta"][pkt.dispatch_id]  # type: ignore[attr-defined]
        rcpt = sm.run_sandbox_command(
            session_id=sid,
            dispatch_id=pkt.dispatch_id,  # type: ignore[attr-defined]
            command=f'{sys.executable} -c "import calc; print(\'OK_SUM=\', calc.add(2, 3))"',
        )
        rep = TierTestReport(
            tier=TestTier(dm["tier"]),
            target_entity_id=dm["target_entity_id"],
            language=dm["language"],
            closure_hash=dm["closure_hash"],
            contract_hash=dm["contract_hash"],
            mock_inspection=_mock_ok(),
            test_cases=[
                TestCaseExecution(
                    case_id="c1",
                    description="add(2,3)==5",
                    sandbox_receipt_id=rcpt.receipt_id,
                    observed_exit_code=0,
                    verbatim_output_substring="OK_SUM= 5",
                    concrete_input="2, 3",
                    expected_output="5",
                    actual_output="5",
                    passed=True,
                )
            ],
            overall_passed=True,
        )
        return sm.submit_artifact(sid, pkt.dispatch_id, rep.model_dump_json())  # type: ignore[attr-defined]

    # Round 2 T1 pass -> T4 pass -> REVERSING_VN (Agent 4)
    r2_t4 = _pass_test_dispatch(r2_t1.next_dispatches[0])
    assert r2_t4.current_state == SessionState.TESTING_T4_MODULE  # type: ignore[attr-defined]
    r2_a4 = _pass_test_dispatch(r2_t4.next_dispatches[0])  # type: ignore[attr-defined]
    assert r2_a4.current_state == SessionState.REVERSING_VN  # type: ignore[attr-defined]

    # Agent 4 submits v2 reverse-engineered PRD -> renders dual_diff_round_2.html (is_converged=False) -> Agent 5
    d_4 = r2_a4.next_dispatches[0]  # type: ignore[attr-defined]
    v2_prd = _calc_prd(version_tag="v2", source_mode="reverse_engineered", neg=[])
    r2_a5 = sm.submit_artifact(sid, d_4.dispatch_id, v2_prd.model_dump_json())
    assert r2_a5.current_state == SessionState.JUDGING_SEMANTICS
    assert (repo / f".v0x/sessions/{sid}/dual_diff_round_2.html").is_file()

    # Agent 5 marks all expected pairs EQUIVALENT (100% module + function semantics + signature_equivalence + boundaries)
    d_5 = r2_a5.next_dispatches[0]
    dm_5 = sm.ledger.get_session(sid)["payload"]["dispatch_meta"][d_5.dispatch_id]  # type: ignore[index]
    expected_set = {(eid, asp) for eid, asp in dm_5["expected_pairs"]}
    assert ("calc.py", "semantics") in expected_set
    assert ("calc.py::add", "semantics") in expected_set
    assert ("calc.py::add", "signature_equivalence") in expected_set
    assert ("project::positive_boundary::0", "positive_boundary") in expected_set
    assert ("project::negative_boundary::0", "negative_boundary") in expected_set
    j_batch = SemanticJudgmentBatch(
        round_num=2,
        chunk_id="chunk-0",
        judgments=[
            SemanticJudgmentItem(
                entity_id=eid,
                aspect=asp,
                verdict=SemanticVerdict.EQUIVALENT,
                rationale="Equivalent",
            )
            for eid, asp in dm_5["expected_pairs"]
        ],
    )
    r2_t5 = sm.submit_artifact(sid, d_5.dispatch_id, j_batch.model_dump_json())
    assert r2_t5.current_state == SessionState.TESTING_T5_E2E
    d_t5 = r2_t5.next_dispatches[0]

    # Invariant #11: submitting T1_FUNCTION report during TESTING_T5_E2E MUST be rejected with TIER_MISMATCH!
    dm_t5 = sm.ledger.get_session(sid)["payload"]["dispatch_meta"][d_t5.dispatch_id]  # type: ignore[index]
    rcpt_bad_tier = sm.run_sandbox_command(
        session_id=sid,
        dispatch_id=d_t5.dispatch_id,
        command=f'{sys.executable} -c "import calc; print(\'E2E=\', calc.add(2, 3))"',
    )
    wrong_tier_rep = TierTestReport(
        tier=TestTier.T1_FUNCTION,
        target_entity_id=dm_t5["target_entity_id"],
        language="python",
        closure_hash=dm_t5["closure_hash"],
        contract_hash=dm_t5["contract_hash"],
        mock_inspection=_mock_ok(),
        test_cases=[
            TestCaseExecution(
                case_id="c1",
                description="wrong tier",
                sandbox_receipt_id=rcpt_bad_tier.receipt_id,
                observed_exit_code=0,
                verbatim_output_substring="E2E= 5",
                concrete_input="2, 3",
                expected_output="5",
                actual_output="5",
                passed=True,
            )
        ],
        overall_passed=True,
    )
    rej_t5 = sm.submit_artifact(sid, d_t5.dispatch_id, wrong_tier_rep.model_dump_json())
    assert rej_t5.accepted is False
    assert any("TIER_MISMATCH" in e for e in rej_t5.validation_errors)

    # Now pass T5 on retry dispatch -> ASSEMBLING_FINAL (Agent 7)
    r2_a7 = _pass_test_dispatch(rej_t5.next_dispatches[0])
    assert r2_a7.current_state == SessionState.ASSEMBLING_FINAL  # type: ignore[attr-defined]
    d_7 = r2_a7.next_dispatches[0]  # type: ignore[attr-defined]
    rel_wt = repo / d_7.execution_workspace_relpath

    # Agent 7 annotates calc.py (zero logic change) + writes README.md & API_DOCS.md (>= 50 bytes)
    (rel_wt / "calc.py").write_text(
        '"""Arithmetic module."""\ndef add(a: int, b: int) -> int:\n    """Add two integers."""\n    return a + b\n',
        encoding="utf-8",
    )
    (rel_wt / "README.md").write_text("# Calc\n\n" + "Deterministic calculator library for integer sums. " * 3 + "\n", encoding="utf-8")
    (rel_wt / "API_DOCS.md").write_text("# API Docs\n\n" + "`add(a: int, b: int) -> int` returns `a + b`. " * 3 + "\n", encoding="utf-8")

    fin_out = FinalAssemblyOutput(
        workspace_relpath=d_7.execution_workspace_relpath,
        annotated_file_relpaths=["calc.py"],
        mindmap_nodes=[
            MindmapNodeMeta(
                entity_id="calc.py::add",
                parent_entity_id="calc.py",
                node_kind="function",
                label="add",
                file_relpath="calc.py",
                start_line=1,
                end_line=3,
                responsibility_summary="Add two integers",
            )
        ],
    )
    done = sm.submit_artifact(sid, d_7.dispatch_id, fin_out.model_dump_json())
    assert done.accepted is True
    assert done.current_state == SessionState.COMPLETED
    assert (repo / "calc.py").is_file()
    assert (repo / "README.md").is_file()
    assert (repo / "API_DOCS.md").is_file()
    assert (repo / "docs" / "v0x_audit" / "mindmap.html").is_file()

    # CLI `v0x status --json` reflects COMPLETED
    st_cli = runner.invoke(app, ["status", "--project-root", str(repo), "--json"])
    assert st_cli.exit_code == 0
    assert json.loads(st_cli.output)["current_state"] == "COMPLETED"


def test_non_git_brownfield_auto_bootstrap_and_paused_retry_resume(tmp_path: Path) -> None:
    # Non-Git brownfield directory (Invariant #30): auto-inits Git + baseline commit cleanly!
    bf_dir = tmp_path / "plain_brownfield"
    bf_dir.mkdir()
    (bf_dir / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")

    sm = V0xStateMachine(bf_dir)
    res = sm.init_session(mode="auto")
    sid = res.session_id
    assert res.current_state == SessionState.BROWNFIELD_REVERSING
    d_1c = res.next_dispatches[0]

    # Trigger max_retries (3 invalid JSON submissions) -> PAUSED_FOR_HUMAN
    cur_pkt = d_1c
    for _ in range(3):
        rej = sm.submit_artifact(sid, cur_pkt.dispatch_id, "{invalid json")
        assert rej.accepted is False
        if rej.current_state == SessionState.PAUSED_FOR_HUMAN:
            break
        cur_pkt = rej.next_dispatches[0]

    status = sm.get_session_status(sid)
    assert status.current_state == SessionState.PAUSED_FOR_HUMAN
    assert status.paused_from_state == SessionState.BROWNFIELD_REVERSING

    # Resume with override_instructions -> restores BROWNFIELD_REVERSING with retry_attempt=0!
    resumed = sm.submit_human_decision(
        sid,
        HumanDecisionPayload(
            action="resume",
            expected_state_seq=status.state_seq,
            override_instructions="Return valid baseline PRDSpec JSON.",
        ).model_dump_json(),
    )
    assert resumed.current_state == SessionState.BROWNFIELD_REVERSING
    assert len(resumed.next_dispatches) == 1
    assert resumed.next_dispatches[0].retry_attempt == 0
    assert "Return valid baseline PRDSpec JSON." in resumed.next_dispatches[0].user_prompt


def test_agent5_v0_vs_vn_payload_agent3_contract_slice_and_resume_preserves_diffs(tmp_path: Path) -> None:
    repo = tmp_path / "sliced_and_resume"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    sm = V0xStateMachine(repo)
    init_res = sm.init_session(mode="greenfield", raw_goal_or_change_request="Two-module app", target_languages=["python"])
    sid = init_res.session_id

    two_mod_prd = PRDSpec(
        version_tag="draft-1",
        source_mode="greenfield",
        project_name="two_mod",
        target_languages=["python"],
        business_goal="Two-module arithmetic app",
        boundaries=BoundarySpec(positive_boundaries=["Support add and mul"], negative_boundaries=["No network"]),
        modules=[
            ModuleSpec(
                entity_id="add_mod.py",
                file_path="add_mod.py",
                language="python",
                responsibility="Addition",
                functions=[
                    FunctionSpec(
                        entity_id="add_mod.py::add",
                        name="add",
                        language="python",
                        signature="def add(a: int, b: int) -> int",
                        responsibility="Add integers",
                        inputs_contract=["a: int", "b: int"],
                        outputs_contract=["int"],
                    )
                ],
            ),
            ModuleSpec(
                entity_id="mul_mod.py",
                file_path="mul_mod.py",
                language="python",
                responsibility="Multiplication",
                functions=[
                    FunctionSpec(
                        entity_id="mul_mod.py::mul",
                        name="mul",
                        language="python",
                        signature="def mul(a: int, b: int) -> int",
                        responsibility="Multiply integers",
                        inputs_contract=["a: int", "b: int"],
                        outputs_contract=["int"],
                    )
                ],
            ),
        ],
        e2e_acceptance_scenarios=["add(1, 2) == 3 and mul(2, 3) == 6"],
    )
    rev = ReviewOutput(decomposed_prd=two_mod_prd, blind_spots=[], readiness_score=100)
    sm.submit_artifact(sid, init_res.next_dispatches[0].dispatch_id, rev.model_dump_json())
    lock_res = sm.submit_human_decision(sid, HumanDecisionPayload(action="lock_v0").model_dump_json())
    d2 = lock_res.next_dispatches[0]
    wt = repo / d2.execution_workspace_relpath
    (wt / "add_mod.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    (wt / "mul_mod.py").write_text("def mul(a: int, b: int) -> int:\n    return a * b\n", encoding="utf-8")
    bm = BuildManifest(workspace_relpath=d2.execution_workspace_relpath, created_files=["add_mod.py", "mul_mod.py"])
    t1_res = sm.submit_artifact(sid, d2.dispatch_id, bm.model_dump_json())
    assert t1_res.current_state == SessionState.TESTING_T1_FUNCTION

    # Agent 3 target_entity_v0_contract MUST be sliced to ONLY the target entity (not dumping unrelated module)
    add_pkt = next(p for p in t1_res.next_dispatches if "add_mod.py::add" in p.system_prompt)
    contract_raw = add_pkt.user_prompt.split("v0 黄金契约（仅限当前待测目标）：", 1)[1].split("待测纯功能源码切片", 1)[0].strip()
    assert "add_mod.py::add" in contract_raw
    assert "mul_mod.py::mul" not in contract_raw

    # Pass T1 & T4 quickly
    def _pass_all(res_obj: object) -> object:
        cur = res_obj
        for pkt in list(cur.next_dispatches):  # type: ignore[attr-defined]
            dm = sm.ledger.get_session(sid)["payload"]["dispatch_meta"][pkt.dispatch_id]  # type: ignore[index]
            rcpt = sm.run_sandbox_command(
                session_id=sid,
                dispatch_id=pkt.dispatch_id,
                command=f'{sys.executable} -c "import add_mod, mul_mod; print(\'OK=\', add_mod.add(1,2), mul_mod.mul(2,3))"',
            )
            rep = TierTestReport(
                tier=TestTier(dm["tier"]),
                target_entity_id=dm["target_entity_id"],
                language=dm["language"],
                closure_hash=dm["closure_hash"],
                contract_hash=dm["contract_hash"],
                mock_inspection=_mock_ok(),
                test_cases=[
                    TestCaseExecution(
                        case_id="c1",
                        description="ok",
                        sandbox_receipt_id=rcpt.receipt_id,
                        observed_exit_code=0,
                        verbatim_output_substring="OK= 3 6",
                        concrete_input="1,2 / 2,3",
                        expected_output="3 6",
                        actual_output="3 6",
                        passed=True,
                    )
                ],
                overall_passed=True,
            )
            cur = sm.submit_artifact(sid, pkt.dispatch_id, rep.model_dump_json())
        return cur

    t4_res = _pass_all(t1_res)
    assert t4_res.current_state == SessionState.TESTING_T4_MODULE  # type: ignore[attr-defined]
    a4_res = _pass_all(t4_res)
    assert a4_res.current_state == SessionState.REVERSING_VN  # type: ignore[attr-defined]
    d4 = a4_res.next_dispatches[0]  # type: ignore[attr-defined]
    v1_prd = two_mod_prd.model_copy(update={"version_tag": "v1", "source_mode": "reverse_engineered"})
    a5_res = sm.submit_artifact(sid, d4.dispatch_id, v1_prd.model_dump_json())
    d5 = a5_res.next_dispatches[0]

    # Agent 5 user_prompt MUST contain side-by-side V0_VS_VN_ENTITY_PAIRS!
    assert "V0_VS_VN_ENTITY_PAIRS:" in d5.user_prompt
    assert "Add integers" in d5.user_prompt

    # Submit a non-equivalent judgment to verify diffs persist in payload even when pausing & resuming
    dm_5 = sm.ledger.get_session(sid)["payload"]["dispatch_meta"][d5.dispatch_id]  # type: ignore[index]
    judgments = [
        SemanticJudgmentItem(
            entity_id=eid,
            aspect=asp,
            verdict=SemanticVerdict.CONFLICT if eid == "add_mod.py::add" and asp == "semantics" else SemanticVerdict.EQUIVALENT,
            rationale="Mismatch detected" if eid == "add_mod.py::add" and asp == "semantics" else "OK",
        )
        for eid, asp in dm_5["expected_pairs"]
    ]
    patch_res = sm.submit_artifact(
        sid,
        d5.dispatch_id,
        SemanticJudgmentBatch(round_num=1, chunk_id="chunk-0", judgments=judgments).model_dump_json(),
    )
    assert patch_res.current_state == SessionState.PATCHING
    persisted_diffs = sm.ledger.get_session(sid)["payload"]["vertical_structural_diffs"]  # type: ignore[index]
    assert any(d["entity_id"] == "add_mod.py::add" and d["verdict"] == "CONFLICT" for d in persisted_diffs)

    # Abort cancels all pending dispatches and removes worktree
    abort_res = sm.submit_human_decision(sid, HumanDecisionPayload(action="abort").model_dump_json())
    assert abort_res.current_state == SessionState.ABORTED
    assert patch_res.next_dispatches[0].dispatch_id in abort_res.cancelled_dispatch_ids
    assert sm.get_next_dispatches(sid) == []
    assert not wt.exists()


def test_map_reduce_batched_assembly_and_broker_patch_locks(tmp_path: Path, monkeypatch: object) -> None:
    import v0x.core.state_machine as sm_mod
    from v0x.core.protocol_broker import ProtocolBroker
    from v0x.core.schemas import (
        AnnotationBatchOutput,
        DocsSynthesisOutput,
        ModuleReverseOutput,
        PRDPatchProposal,
        PRDSynthesisOutput,
        ReviewPatchOutput,
        SubAgentDispatchPacket,
        canonical_prd_sha256,
    )

    monkeypatch.setattr(sm_mod, "_MAP_REDUCE_THRESHOLD_CHARS", 1)  # type: ignore[attr-defined]
    monkeypatch.setattr(sm_mod, "_ASSEMBLY_BATCH_THRESHOLD_CHARS", 1)  # type: ignore[attr-defined]

    bf = tmp_path / "mr_repo"
    bf.mkdir()
    (bf / "mod_a.py").write_text("def fa(x: int) -> int:\n    return x + 1\n", encoding="utf-8")
    (bf / "mod_b.py").write_text("def fb(x: int) -> int:\n    return x + 2\n", encoding="utf-8")
    _git(bf, "init", "-b", "main")
    _git(bf, "add", "-A")
    _git(bf, "commit", "-m", "init")

    sm = V0xStateMachine(bf)
    init_res = sm.init_session(mode="brownfield")
    sid = init_res.session_id
    assert init_res.current_state == SessionState.BROWNFIELD_REVERSING
    assert len(init_res.next_dispatches) == 2
    assert sm.get_session_status(sid).sub_phase == "map_modules"

    # Submit both map chunks -> emits reduce_prd (PRDSynthesisOutput)
    map_mods = {
        "mod_a.py": ModuleSpec(
            entity_id="mod_a.py",
            file_path="mod_a.py",
            language="python",
            responsibility="Mod A",
            functions=[
                FunctionSpec(
                    entity_id="mod_a.py::fa",
                    name="fa",
                    language="python",
                    signature="def fa(x: int) -> int",
                    responsibility="x + 1",
                    inputs_contract=["x: int"],
                    outputs_contract=["int"],
                )
            ],
        ),
        "mod_b.py": ModuleSpec(
            entity_id="mod_b.py",
            file_path="mod_b.py",
            language="python",
            responsibility="Mod B",
            functions=[
                FunctionSpec(
                    entity_id="mod_b.py::fb",
                    name="fb",
                    language="python",
                    signature="def fb(x: int) -> int",
                    responsibility="x + 2",
                    inputs_contract=["x: int"],
                    outputs_contract=["int"],
                )
            ],
        ),
    }
    res = init_res
    for pkt in init_res.next_dispatches:
        dm = sm.ledger.get_session(sid)["payload"]["dispatch_meta"][pkt.dispatch_id]  # type: ignore[index]
        chunk_out = ModuleReverseOutput(
            chunk_id=dm["expected_chunk_id"],
            modules=[map_mods[m] for m in dm["assigned_module_ids"]],
        )
        res = sm.submit_artifact(sid, pkt.dispatch_id, chunk_out.model_dump_json())

    assert res.current_state == SessionState.BROWNFIELD_REVERSING
    assert sm.get_session_status(sid).sub_phase == "reduce_prd"
    d_red = res.next_dispatches[0]
    syn = PRDSynthesisOutput(
        project_name="mr_repo",
        business_goal="Two-module repo",
        boundaries=BoundarySpec(positive_boundaries=["fa and fb"], negative_boundaries=[]),
        e2e_acceptance_scenarios=["fa(1)==2 and fb(1)==3"],
    )
    after_1c = sm.submit_artifact(sid, d_red.dispatch_id, syn.model_dump_json())
    assert after_1c.current_state == SessionState.REFINING_DECOMPOSING

    # Check ProtocolBroker authoritative locks on ReviewPatchOutput, PRDPatchProposal, AnnotationBatchOutput
    broker = ProtocolBroker(sm.ledger)
    base_prd = _calc_prd(version_tag="draft-1", source_mode="greenfield")
    good_sha = canonical_prd_sha256(base_prd)
    bad_patch = PRDPatchProposal(
        base_prd_sha256=good_sha,
        target_version_tag="wrong-tag",
        target_source_mode="greenfield",
    )
    pkt_1b = SubAgentDispatchPacket(
        dispatch_id="d-pb",
        batch_id="b-pb",
        session_id=sid,
        round_num=0,
        agent_role=SubAgentRole.AGENT_1B_DISTILLER,
        execution_workspace_relpath=".v0x/sessions/s",
        write_mode="read_only",
        system_prompt="s",
        user_prompt="u",
        expected_schema_name="PRDPatchProposal",
        expected_json_schema={},
    )
    _, errs_1b = broker.parse_and_validate_artifact(
        pkt_1b,
        bad_patch.model_dump_json(),
        authoritative_context={
            "expected_version_tag": "draft-2",
            "expected_source_mode": "greenfield",
            "expected_base_prd_sha256": good_sha,
        },
    )
    assert any("VERSION_TAG_MISMATCH" in e for e in errs_1b)

    pkt_1a = pkt_1b.model_copy(
        update={
            "agent_role": SubAgentRole.AGENT_1A_DECOMPOSER,
            "expected_schema_name": "ReviewPatchOutput",
        }
    )
    bad_rev = ReviewPatchOutput(prd_patch=bad_patch, blind_spots=[], readiness_score=100)
    _, errs_1a = broker.parse_and_validate_artifact(
        pkt_1a,
        bad_rev.model_dump_json(),
        authoritative_context={
            "expected_version_tag": "draft-2",
            "expected_source_mode": "greenfield",
            "expected_base_prd_sha256": good_sha,
        },
    )
    assert any("VERSION_TAG_MISMATCH" in e for e in errs_1a)

    pkt_7 = pkt_1b.model_copy(
        update={
            "agent_role": SubAgentRole.AGENT_7_FINAL_ASSEMBLER,
            "execution_workspace_relpath": ".v0x/worktrees/s/rel",
            "write_mode": "scoped_paths",
            "expected_schema_name": "AnnotationBatchOutput",
        }
    )
    bad_ann = AnnotationBatchOutput(
        chunk_id="wrong-batch",
        workspace_relpath=".v0x/worktrees/s/rel",
        annotated_file_relpaths=["mod_a.py"],
        mindmap_nodes=[
            MindmapNodeMeta(
                entity_id="mod_a.py",
                node_kind="module",
                label="mod_a.py",
                file_relpath="mod_a.py",
                responsibility_summary="Mod A",
            )
        ],
    )
    _, errs_7 = broker.parse_and_validate_artifact(
        pkt_7,
        bad_ann.model_dump_json(),
        authoritative_context={"expected_chunk_id": "batch-0"},
    )
    assert any("CHUNK_ID_MISMATCH" in e for e in errs_7)

    # Also complete batched final assembly (annotate_batch -> annotate_batch -> finalize_docs -> COMPLETED)
    v0_prd = PRDSpec(
        version_tag="draft-1",
        source_mode="brownfield",
        project_name="mr_repo",
        target_languages=["python"],
        business_goal="Two-module repo",
        boundaries=BoundarySpec(positive_boundaries=["fa and fb"], negative_boundaries=["No network"]),
        modules=[map_mods["mod_a.py"], map_mods["mod_b.py"]],
        e2e_acceptance_scenarios=["fa(1)==2 and fb(1)==3"],
    )
    r1a = sm.submit_artifact(
        sid,
        after_1c.next_dispatches[0].dispatch_id,
        ReviewOutput(decomposed_prd=v0_prd, blind_spots=[], readiness_score=100).model_dump_json(),
    )
    assert r1a.current_state == SessionState.AWAITING_HUMAN_REFINEMENT
    locked = sm.submit_human_decision(sid, HumanDecisionPayload(action="lock_v0").model_dump_json())
    assert locked.current_state == SessionState.TESTING_T1_FUNCTION

    def _pass_tier_batch(cur_res: object) -> object:
        cur = cur_res
        for pkt in list(cur.next_dispatches):  # type: ignore[attr-defined]
            dm = sm.ledger.get_session(sid)["payload"]["dispatch_meta"][pkt.dispatch_id]  # type: ignore[index]
            rcpt = sm.run_sandbox_command(
                session_id=sid,
                dispatch_id=pkt.dispatch_id,
                command=f'{sys.executable} -c "import mod_a, mod_b; print(\'MR_OK=\', mod_a.fa(1), mod_b.fb(1))"',
            )
            rep = TierTestReport(
                tier=TestTier(dm["tier"]),
                target_entity_id=dm["target_entity_id"],
                language=dm["language"],
                closure_hash=dm["closure_hash"],
                contract_hash=dm["contract_hash"],
                mock_inspection=_mock_ok(),
                test_cases=[
                    TestCaseExecution(
                        case_id="c1",
                        description="ok",
                        sandbox_receipt_id=rcpt.receipt_id,
                        observed_exit_code=0,
                        verbatim_output_substring="MR_OK= 2 3",
                        concrete_input="1",
                        expected_output="2 3",
                        actual_output="2 3",
                        passed=True,
                    )
                ],
                overall_passed=True,
            )
            cur = sm.submit_artifact(sid, pkt.dispatch_id, rep.model_dump_json())
        return cur

    t4 = _pass_tier_batch(locked)
    a4 = _pass_tier_batch(t4)
    assert a4.current_state == SessionState.REVERSING_VN  # type: ignore[attr-defined]
    assert len(a4.next_dispatches) == 2  # type: ignore[attr-defined]
    for pkt in a4.next_dispatches:  # type: ignore[attr-defined]
        dm = sm.ledger.get_session(sid)["payload"]["dispatch_meta"][pkt.dispatch_id]  # type: ignore[index]
        a4 = sm.submit_artifact(
            sid,
            pkt.dispatch_id,
            ModuleReverseOutput(
                chunk_id=dm["expected_chunk_id"],
                modules=[map_mods[m] for m in dm["assigned_module_ids"]],
            ).model_dump_json(),
        )
    a5_res = sm.submit_artifact(sid, a4.next_dispatches[0].dispatch_id, syn.model_dump_json())  # type: ignore[attr-defined]
    d5 = a5_res.next_dispatches[0]
    dm5 = sm.ledger.get_session(sid)["payload"]["dispatch_meta"][d5.dispatch_id]  # type: ignore[index]
    t5_res = sm.submit_artifact(
        sid,
        d5.dispatch_id,
        SemanticJudgmentBatch(
            round_num=1,
            chunk_id="chunk-0",
            judgments=[
                SemanticJudgmentItem(entity_id=eid, aspect=asp, verdict=SemanticVerdict.EQUIVALENT, rationale="OK")
                for eid, asp in dm5["expected_pairs"]
            ],
        ).model_dump_json(),
    )
    a7_b0 = _pass_tier_batch(t5_res)
    assert a7_b0.current_state == SessionState.ASSEMBLING_FINAL  # type: ignore[attr-defined]
    assert sm.get_session_status(sid).sub_phase == "annotate_batch:0/2"

    d_b0 = a7_b0.next_dispatches[0]  # type: ignore[attr-defined]
    rel_wt = bf / d_b0.execution_workspace_relpath
    (rel_wt / "mod_a.py").write_text('"""Mod A."""\ndef fa(x: int) -> int:\n    return x + 1\n', encoding="utf-8")
    a7_b1 = sm.submit_artifact(
        sid,
        d_b0.dispatch_id,
        AnnotationBatchOutput(
            chunk_id="batch-0",
            workspace_relpath=d_b0.execution_workspace_relpath,
            annotated_file_relpaths=["mod_a.py"],
            mindmap_nodes=[
                MindmapNodeMeta(entity_id="mod_a.py", node_kind="module", label="mod_a.py", file_relpath="mod_a.py", responsibility_summary="Mod A")
            ],
        ).model_dump_json(),
    )
    assert sm.get_session_status(sid).sub_phase == "annotate_batch:1/2"
    d_b1 = a7_b1.next_dispatches[0]
    (rel_wt / "mod_b.py").write_text('"""Mod B."""\ndef fb(x: int) -> int:\n    return x + 2\n', encoding="utf-8")
    a7_docs = sm.submit_artifact(
        sid,
        d_b1.dispatch_id,
        AnnotationBatchOutput(
            chunk_id="batch-1",
            workspace_relpath=d_b1.execution_workspace_relpath,
            annotated_file_relpaths=["mod_b.py"],
            mindmap_nodes=[
                MindmapNodeMeta(entity_id="mod_b.py", node_kind="module", label="mod_b.py", file_relpath="mod_b.py", responsibility_summary="Mod B")
            ],
        ).model_dump_json(),
    )
    assert sm.get_session_status(sid).sub_phase == "finalize_docs"
    d_docs = a7_docs.next_dispatches[0]
    (rel_wt / "README.md").write_text("# MR Repo\n\n" + "Verified two-module repository built and tested by V0x. " * 2 + "\n", encoding="utf-8")
    (rel_wt / "API_DOCS.md").write_text("# API Docs\n\n" + "`fa(x)` returns `x + 1`; `fb(x)` returns `x + 2`. " * 2 + "\n", encoding="utf-8")
    done = sm.submit_artifact(
        sid,
        d_docs.dispatch_id,
        DocsSynthesisOutput(
            workspace_relpath=d_docs.execution_workspace_relpath,
            project_node_summary="Verified two-module repo",
        ).model_dump_json(),
    )
    assert done.accepted is True
    assert done.current_state == SessionState.COMPLETED
    assert (bf / "docs" / "v0x_audit" / "mindmap.html").is_file()
