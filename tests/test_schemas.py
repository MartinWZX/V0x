"""Deterministic unit tests for v0x.core.schemas."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from v0x.core.schemas import (
    ArtifactSubmissionResult,
    AutopilotSummary,
    BootstrapAuditReport,
    BoundarySpec,
    CrossModuleFlowSpec,
    DispatchStatus,
    DualDiffReport,
    EntityFingerprint,
    FunctionSpec,
    HookExecutionResult,
    MilestonePublishRecord,
    MockInspectionResult,
    ModuleSpec,
    PRDPatchProposal,
    PRDSpec,
    PatchCommitReport,
    PatchWorkOrder,
    SessionState,
    SubAgentDispatchPacket,
    SubAgentRole,
    TestCaseExecution,
    TestTier,
    TierTestReport,
    TypeContainerSpec,
    canonical_prd_sha256,
    extract_base_symbol_name,
)


def _sample_prd(*, version_tag: str = "v0", source_mode: str = "greenfield", neg: list[str] | None = None) -> PRDSpec:
    return PRDSpec(
        version_tag=version_tag,
        source_mode=source_mode,  # type: ignore[arg-type]
        project_name="demo",
        target_languages=["python"],
        business_goal="Compute sums deterministically",
        boundaries=BoundarySpec(
            positive_boundaries=["Support integer addition"],
            negative_boundaries=["No network access"] if neg is None else neg,
        ),
        modules=[
            ModuleSpec(
                entity_id="app/calc.py",
                file_path="app/calc.py",
                language="python",
                responsibility="Arithmetic functions",
                functions=[
                    FunctionSpec(
                        entity_id="app/calc.py::add",
                        name="add",
                        language="python",
                        signature="def add(a: int, b: int) -> int",
                        responsibility="Add two ints",
                        inputs_contract=["a: int", "b: int"],
                        outputs_contract=["int sum"],
                    )
                ],
            )
        ],
        e2e_acceptance_scenarios=["add(2, 3) returns 5"],
    )


def test_extract_base_symbol_name_iterative_stripping() -> None:
    assert extract_base_symbol_name("mod.py::Calc::val[setter]") == "val"
    assert extract_base_symbol_name("mod.py::Calc::val[deleter]") == "val"
    assert extract_base_symbol_name("mod.py::parse[overload#1]") == "parse"
    assert extract_base_symbol_name("mod.py::parse[overload#2]#3") == "parse"
    assert extract_base_symbol_name("mod.py::parse#2[overload#1]") == "parse"
    assert extract_base_symbol_name("srv.go::(Server).Handle") == "Handle"
    assert extract_base_symbol_name("fmt.rs::(Vec).[Display]fmt") == "fmt"
    assert extract_base_symbol_name("fmt.rs::MyType::[From]from#2") == "from"


def test_module_spec_local_invariants() -> None:
    with pytest.raises(ValidationError):
        ModuleSpec(
            entity_id="a.py",
            file_path="b.py",
            language="python",
            responsibility="Mismatch",
        )

    with pytest.raises(ValidationError):
        ModuleSpec(
            entity_id="a.py",
            file_path="a.py",
            language="python",
            responsibility="Self dep",
            dependencies=["a.py"],
        )

    with pytest.raises(ValidationError):
        ModuleSpec(
            entity_id="a.py",
            file_path="a.py",
            language="python",
            responsibility="Bad func prefix",
            functions=[
                FunctionSpec(
                    entity_id="other.py::fn",
                    name="fn",
                    language="python",
                    signature="def fn()",
                    responsibility="Bad",
                    inputs_contract=[],
                    outputs_contract=[],
                )
            ],
        )


def test_prd_spec_referential_integrity_and_canonical_hash() -> None:
    prd = _sample_prd()
    h1 = canonical_prd_sha256(prd)
    h2 = canonical_prd_sha256(PRDSpec.model_validate(prd.model_dump()))
    assert h1 == h2 and len(h1) == 64

    # Empty negative_boundaries forbidden for v0, allowed for baseline
    with pytest.raises(ValidationError):
        _sample_prd(version_tag="v0", source_mode="greenfield", neg=[])

    baseline = _sample_prd(version_tag="baseline", source_mode="brownfield", neg=[])
    assert baseline.version_tag == "baseline"

    # CrossModuleFlow adjacent duplicate rejected
    with pytest.raises(ValidationError):
        CrossModuleFlowSpec(
            flow_id="f1",
            name="loop",
            ordered_modules=["a.py", "a.py"],
            input_payload_contract="x",
            expected_output_contract="y",
            inter_module_contracts=["z"],
        )


def test_entity_fingerprint_prefix_invariants() -> None:
    ok_mod = EntityFingerprint(
        entity_id="pkg/mod.py",
        entity_type="module",
        visibility="public",
        language="python",
        file_path="pkg/mod.py",
        start_line=1,
        end_line=10,
        module_preamble_hash="abc",
        self_hash="h1",
        closure_hash="c1",
    )
    assert ok_mod.entity_id == ok_mod.file_path

    # Function entity_id must start with file_path::
    with pytest.raises(ValidationError):
        EntityFingerprint(
            entity_id="other/mod.py::fn",
            entity_type="function",
            visibility="public",
            language="python",
            file_path="pkg/mod.py",
            start_line=1,
            end_line=3,
            module_preamble_hash="abc",
            self_hash="h1",
            closure_hash="c1",
        )

    # Module entity_id must equal file_path
    with pytest.raises(ValidationError):
        EntityFingerprint(
            entity_id="pkg/mod.py::extra",
            entity_type="module",
            visibility="public",
            language="python",
            file_path="pkg/mod.py",
            start_line=1,
            end_line=3,
            module_preamble_hash="abc",
            self_hash="h1",
            closure_hash="c1",
        )


def test_tier_test_report_and_patch_contracts() -> None:
    mock_ok = MockInspectionResult(
        has_stub_or_empty_impl=False,
        has_hardcoded_mock_return=False,
        has_unimplemented_branch=False,
        evidence="real code",
    )
    tc1 = TestCaseExecution(
        case_id="c1",
        description="pass",
        sandbox_receipt_id="r1",
        observed_exit_code=0,
        verbatim_output_substring="OK_1",
        expects_nonzero_exit=False,
        concrete_input="2,3",
        expected_output="5",
        actual_output="5",
        passed=True,
    )
    report = TierTestReport(
        tier=TestTier.T1_FUNCTION,
        target_entity_id="app/calc.py::add",
        language="python",
        closure_hash="ch1",
        contract_hash="ct1",
        mock_inspection=mock_ok,
        test_cases=[tc1],
        overall_passed=True,
    )
    assert report.overall_passed

    # Duplicate substring on same receipt rejected
    tc2 = tc1.model_copy(update={"case_id": "c2"})
    with pytest.raises(ValidationError):
        TierTestReport(
            tier=TestTier.T1_FUNCTION,
            target_entity_id="app/calc.py::add",
            language="python",
            closure_hash="ch1",
            contract_hash="ct1",
            mock_inspection=mock_ok,
            test_cases=[tc1, tc2],
            overall_passed=True,
        )

    # PatchWorkOrder cannot have empty both allowlists or overlap
    with pytest.raises(ValidationError):
        PatchWorkOrder(
            round_num=1,
            base_worktree_relpath=".v0x/wt/s1",
            base_commit_sha="abcdef1",
            allowed_write_relpaths=[],
            allowed_delete_relpaths=[],
            frozen_entity_ids=[],
            failed_test_reports=[],
            vertical_diffs=[],
            action_items=["fix"],
        )

    with pytest.raises(ValidationError):
        PatchCommitReport(
            round_num=1,
            workspace_relpath=".v0x/wt/s1",
            modified_files=[],
            created_files=[],
            deleted_files=[],
            confirmed_no_frozen_entity_touched=True,
        )


def test_milestone_publish_record_remote_url_validation() -> None:
    def _make(url: str) -> MilestonePublishRecord:
        return MilestonePublishRecord(
            milestone_id="m0",
            tag_name="v0.0.1-m0",
            commit_sha="1234567890abcdef",
            remote_repo_url=url,
            tests_passed_count=10,
            privacy_scan_passed=True,
            pii_and_local_path_scrubbed=True,
            summary="M0",
        )

    # Valid sanitized URLs
    assert _make("https://github.com/org/repo.git").remote_repo_url.startswith("https://")
    assert _make("ssh://git@github.com/org/repo.git").remote_repo_url.startswith("ssh://")
    assert _make("git@github.com:org/repo.git").remote_repo_url.startswith("git@")
    assert _make("u@github.com:o/r.git").remote_repo_url == "u@github.com:o/r.git"
    assert _make("local://redacted-bare-repo").remote_repo_url == "local://redacted-bare-repo"

    # Dynamically assembled invalid URLs (zero self-matching literals)
    tok = "tok" + "123"
    invalid_urls = [
        "file" + "://" + "/tmp/bare.git",
        "local://other-repo",
        "https" + "://" + tok + "@github.com/org/repo.git",
        "https://github.com/org/repo.git?" + "token=" + tok,
        "https://github.com/org/repo.git#frag",
        "ssh" + "://u:p" + "@github.com/org/repo.git",
        "git" + "://u" + "@github.com/org/repo.git",
        "u:p" + "@github.com:o/r.git",
        "git" + "@:org/r.git",
        "github.com:",
        "/tmp/bare.git",
        "./bare.git",
        "bare.git",
        "C" + ":/repos/bare.git",
        "C" + ":\\repos\\bare.git",
    ]
    for bad in invalid_urls:
        with pytest.raises(ValidationError, match="MilestonePublishRecord"):
            _make(bad)


def test_bootstrap_audit_and_autopilot_and_dispatch_schemas() -> None:
    audit = BootstrapAuditReport(
        host_skill_version="0.0.1",
        target_repo_baseline_sha="abcdef1",
        total_convergence_rounds=2,
        post_round_1_cache_hits=3,
        post_round_1_total_checks=4,
        cache_hit_ratio_after_round_1=0.75,
        hooks_triggered_counts={"Hook1": 2},
        defects_discovered_and_fixed=["fixed edge case"],
        final_ast_integrity_verified=True,
        privacy_audit_passed=True,
        mindmap_artifact_relpath="docs/bootstrap_audit/mindmap.html",
        theory_feasibility_verdict="VALIDATED",
    )
    assert audit.cache_hit_ratio_after_round_1 == 0.75

    with pytest.raises(ValidationError):
        BootstrapAuditReport(
            host_skill_version="0.0.1",
            target_repo_baseline_sha="abcdef1",
            total_convergence_rounds=1,
            post_round_1_cache_hits=1,
            post_round_1_total_checks=2,
            cache_hit_ratio_after_round_1=0.9,
            hooks_triggered_counts={},
            defects_discovered_and_fixed=[],
            final_ast_integrity_verified=True,
            privacy_audit_passed=True,
            mindmap_artifact_relpath="docs/bootstrap_audit/mindmap.html",
            theory_feasibility_verdict="VALIDATED",
        )

    summary = AutopilotSummary(
        session_id="s1",
        mode="greenfield",
        driver_name="mock",
        final_state=SessionState.COMPLETED,
        total_steps=5,
        total_rounds=1,
        converged=True,
        visual_report_relpath=".v0x/sessions/s1/report.html",
        mindmap_relpath="docs/v0x_audit/mindmap.html",
    )
    assert summary.converged

    with pytest.raises(ValidationError):
        HookExecutionResult(hook_name="Hook1", passed=True, message="bad", blocked_items=["x"])

    with pytest.raises(ValidationError):
        ArtifactSubmissionResult(
            session_id="s1",
            dispatch_id=None,
            dispatch_status=None,
            accepted=True,
            idempotent_replay=True,
            current_state=SessionState.INIT,
        )

    with pytest.raises(ValidationError):
        DualDiffReport(
            phase="post_v0_convergence",
            round_num=1,
            anchor_version_tag="v0",
            prev_version_tag="v0",
            current_version_tag="v1",
            stage_rank=5,
            progress_fingerprint="fp",
            is_converged=True,
        )

    pkt = SubAgentDispatchPacket(
        dispatch_id="d1",
        batch_id="b1",
        session_id="s1",
        round_num=0,
        agent_role=SubAgentRole.AGENT_1A_DECOMPOSER,
        execution_workspace_relpath=".v0x/sessions/s1",
        write_mode="read_only",
        system_prompt="sys",
        user_prompt="usr",
        expected_schema_name="ReviewOutput",
        expected_json_schema={},
    )
    assert pkt.requires_clean_subagent is True
    assert DispatchStatus.PENDING.value == "PENDING"
    assert PRDPatchProposal(
        base_prd_sha256="a" * 64,
        target_version_tag="draft-1",
        target_source_mode="greenfield",
    ).target_version_tag == "draft-1"
    assert TypeContainerSpec(
        entity_id="a.py::Foo",
        name="Foo",
        kind="class",
        language="python",
        responsibility="demo",
    ).name == "Foo"


def test_version_fallback_without_dist_info(monkeypatch: pytest.MonkeyPatch) -> None:
    from importlib import metadata
    import v0x

    def _raise(_name: str) -> str:
        raise metadata.PackageNotFoundError("v0x")

    monkeypatch.setattr(metadata, "version", _raise)
    assert v0x._resolve_version() == "0.1.0"


def test_review_outputs_enforce_100_percent_readiness_biconditional() -> None:
    from v0x.core.schemas import ClarifyingQuestion, ReviewOutput, ReviewPatchOutput

    q = ClarifyingQuestion(
        question_id="q1",
        category="boundary",
        question="Define edge behavior?",
        why_it_matters="Removes ambiguity",
        suggested_options=["A", "B"],
    )
    prd = _sample_prd()
    patch = PRDPatchProposal(
        base_prd_sha256="a" * 64,
        target_version_tag="draft-1",
        target_source_mode="greenfield",
    )

    # 100% with zero blind spots -> valid
    assert ReviewOutput(decomposed_prd=prd, blind_spots=[], readiness_score=100).readiness_score == 100
    assert ReviewPatchOutput(prd_patch=patch, blind_spots=[], readiness_score=100).readiness_score == 100

    # 100% with remaining blind spots -> rejected
    with pytest.raises(ValidationError, match="100"):
        ReviewOutput(decomposed_prd=prd, blind_spots=[q], readiness_score=100)
    with pytest.raises(ValidationError, match="100"):
        ReviewPatchOutput(prd_patch=patch, blind_spots=[q], readiness_score=100)

    # < 100% with empty blind spots -> rejected
    with pytest.raises(ValidationError, match="100"):
        ReviewOutput(decomposed_prd=prd, blind_spots=[], readiness_score=95)
    with pytest.raises(ValidationError, match="100"):
        ReviewPatchOutput(prd_patch=patch, blind_spots=[], readiness_score=95)


