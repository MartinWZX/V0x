"""Deterministic tests for 9 .j2 templates, ProtocolBroker, MCP 7 tools, and Skill installer."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from v0x.core.protocol_broker import (
    ProtocolBroker,
    ProtocolBrokerError,
    apply_prd_patch,
    reduce_reverse_prd,
    validate_map_module_chunk,
    validate_semantic_judgment_batch,
)
from v0x.core.schemas import (
    ArtifactSubmissionResult,
    BoundarySpec,
    DispatchStatus,
    FunctionSpec,
    MockInspectionResult,
    ModuleReverseOutput,
    ModuleSpec,
    PRDPatchProposal,
    PRDSpec,
    PRDSynthesisOutput,
    SemanticJudgmentBatch,
    SemanticJudgmentItem,
    SemanticVerdict,
    SessionState,
    SubAgentDispatchPacket,
    SubAgentRole,
    TestCaseExecution,
    TestTier,
    TierTestReport,
    canonical_prd_sha256,
)
from v0x.infra.cache_ledger import CacheLedger
from v0x.infra.privacy_scanner import scan_text_content
from v0x.integrations.mcp_server import create_mcp_server
from v0x.integrations.skill_installer import (
    SkillInstallError,
    _load_manifest,
    install_skill,
    setup_global,
    teardown_global,
    uninstall_skill,
)
from v0x.prompts.registry import (
    TEMPLATE_VARIABLES,
    get_template_undeclared_variables,
    render_prompt_template,
)


def _base_prd() -> PRDSpec:
    return PRDSpec(
        version_tag="draft-1",
        source_mode="greenfield",
        project_name="demo",
        target_languages=["python"],
        business_goal="Compute values",
        boundaries=BoundarySpec(
            positive_boundaries=["Provide add"],
            negative_boundaries=["No network"],
        ),
        modules=[
            ModuleSpec(
                entity_id="app/a.py",
                file_path="app/a.py",
                language="python",
                responsibility="Module A",
                functions=[
                    FunctionSpec(
                        entity_id="app/a.py::add",
                        name="add",
                        language="python",
                        signature="def add(x: int, y: int) -> int",
                        responsibility="Add",
                        inputs_contract=["x: int", "y: int"],
                        outputs_contract=["int"],
                    )
                ],
            )
        ],
        e2e_acceptance_scenarios=["add(1, 2) == 3"],
    )


def test_all_nine_j2_templates_strict_variables_and_zero_privacy_hits() -> None:
    assert len(TEMPLATE_VARIABLES) == 9
    for role, expected_vars in TEMPLATE_VARIABLES.items():
        actual_vars = get_template_undeclared_variables(role)
        assert actual_vars == set(expected_vars), f"{role.value}: expected {expected_vars}, got {sorted(actual_vars)}"

        ctx = {var: f"val_{var}" for var in expected_vars}
        sys_p, usr_p = render_prompt_template(role, ctx)
        assert sys_p and usr_p
        rep = scan_text_content(sys_p + "\n" + usr_p, f"<{role.value}>")
        assert rep.passed, f"Privacy false positive in {role.value}: {rep.violations}"

        # Missing variable rejected by StrictUndefined / registry guard
        bad_ctx = dict(ctx)
        bad_ctx.pop(expected_vars[0])
        with pytest.raises(ValueError, match="Missing required template variables"):
            render_prompt_template(role, bad_ctx)

    # Verify Template 3 contains all 5 authoritative metadata keys
    t3_vars = set(TEMPLATE_VARIABLES[SubAgentRole.AGENT_3_TIERED_TESTER])
    assert {"test_tier", "target_entity_id", "language", "closure_hash", "contract_hash"} <= t3_vars


def test_manifests_use_valid_human_actions_and_pass_privacy() -> None:
    for fname in ("SKILL.md", "cursor_rule.mdc", "AGENTS.md"):
        content = _load_manifest(fname)
        assert 'action="accept"' not in content, f"{fname} must never reference nonexistent action='accept'"
        assert "lock_v0" in content and "continue_refining" in content and "resume" in content
        rep = scan_text_content(content, f"<{fname}>")
        assert rep.passed, f"Privacy hit in {fname}: {rep.violations}"


def test_protocol_broker_patch_map_reduce_idempotency_and_locks(tmp_path: Path) -> None:
    prd = _base_prd()
    sha = canonical_prd_sha256(prd)

    # 1. apply_prd_patch SHA check & unknown delete check & valid upsert
    bad_sha_patch = PRDPatchProposal(
        base_prd_sha256="0" * 64,
        target_version_tag="v0",
        target_source_mode="greenfield",
    )
    with pytest.raises(ProtocolBrokerError) as exc_sha:
        apply_prd_patch(prd, bad_sha_patch)
    assert exc_sha.value.code == "BASE_PRD_SHA256_MISMATCH"

    bad_del_patch = PRDPatchProposal(
        base_prd_sha256=sha,
        target_version_tag="v0",
        target_source_mode="greenfield",
        delete_module_ids=["app/nonexistent.py"],
    )
    with pytest.raises(ProtocolBrokerError) as exc_del:
        apply_prd_patch(prd, bad_del_patch)
    assert exc_del.value.code == "UNKNOWN_DELETE_TARGET"

    good_patch = PRDPatchProposal(
        base_prd_sha256=sha,
        target_version_tag="v0",
        target_source_mode="greenfield",
        upsert_modules=[
            ModuleSpec(
                entity_id="app/b.ts",
                file_path="app/b.ts",
                language="typescript",
                responsibility="TS module",
            )
        ],
    )
    merged = apply_prd_patch(prd, good_patch)
    assert merged.version_tag == "v0"
    assert merged.target_languages == ["python", "typescript"]

    # 2. Map chunk validation & Reduce assembly
    m_out = ModuleReverseOutput(chunk_id="c1", modules=[prd.modules[0]])
    assert validate_map_module_chunk(m_out, expected_chunk_id="c1", assigned_module_ids=["app/a.py"]) == []
    assert validate_map_module_chunk(m_out, expected_chunk_id="c1", assigned_module_ids=["app/a.py", "app/x.py"])

    synth = PRDSynthesisOutput(
        project_name="demo",
        business_goal="Goal",
        boundaries=BoundarySpec(positive_boundaries=["ok"], negative_boundaries=[]),
        required_static_assets=["ignored_by_override.txt"],
        e2e_acceptance_scenarios=["run ok"],
    )
    reduced = reduce_reverse_prd(
        synth,
        [prd.modules[0]],
        version_tag="baseline",
        source_mode="brownfield",
        pure_static_assets=["assets/template.j2"],
    )
    assert reduced.target_languages == ["python"]
    assert reduced.required_static_assets == ["assets/template.j2"]

    # 3. Semantic judgment batch exact 1:1 coverage
    batch = SemanticJudgmentBatch(
        round_num=1,
        chunk_id="chunk-0",
        judgments=[
            SemanticJudgmentItem(
                entity_id="app/a.py::add",
                aspect="semantics",
                verdict=SemanticVerdict.EQUIVALENT,
                rationale="Matches",
            )
        ],
    )
    assert validate_semantic_judgment_batch(
        batch,
        expected_round_num=1,
        expected_chunk_id="chunk-0",
        expected_pairs=[("app/a.py::add", "semantics")],
    ) == []
    assert validate_semantic_judgment_batch(
        batch,
        expected_round_num=1,
        expected_chunk_id="chunk-0",
        expected_pairs=[("app/a.py::add", "semantics"), ("app/a.py::sub", "semantics")],
    )

    # 4. Single-tx idempotent replay, single-writer guard, sandbox role guard, authoritative metadata lock
    ledger = CacheLedger(tmp_path / ".v0x" / "ledger.db")
    ledger.upsert_session(
        session_id="s1",
        mode="greenfield",
        target_branch="main",
        base_target_sha="abcdef1",
        current_state=SessionState.TESTING_T1_FUNCTION,
        sub_phase=None,
        paused_from_state=None,
        paused_from_sub_phase=None,
        round_num=1,
        state_seq=1,
        payload={},
    )
    broker = ProtocolBroker(ledger)

    t3_pkt = SubAgentDispatchPacket(
        dispatch_id="d-test",
        batch_id="b1",
        session_id="s1",
        round_num=1,
        agent_role=SubAgentRole.AGENT_3_TIERED_TESTER,
        execution_workspace_relpath=".v0x/pure/round-1",
        write_mode="read_only",
        system_prompt="sys",
        user_prompt="usr",
        expected_schema_name="TierTestReport",
        expected_json_schema=TierTestReport.model_json_schema(),
    )
    ledger.insert_dispatch(t3_pkt)
    assert broker.assert_sandbox_dispatch_active("s1", "d-test").dispatch_id == "d-test"

    # Authoritative TIER_MISMATCH lock
    bad_tier_report = TierTestReport(
        tier=TestTier.T1_FUNCTION,
        target_entity_id="app/a.py::add",
        language="python",
        closure_hash="ch1",
        contract_hash="ct1",
        mock_inspection=MockInspectionResult(
            has_stub_or_empty_impl=False,
            has_hardcoded_mock_return=False,
            has_unimplemented_branch=False,
            evidence="ok",
        ),
        test_cases=[
            TestCaseExecution(
                case_id="c1",
                description="ok",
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
    parsed_bad, errs = broker.parse_and_validate_artifact(
        t3_pkt,
        bad_tier_report.model_dump_json(),
        authoritative_context={"tier": TestTier.T5_PROJECT_E2E},
    )
    assert parsed_bad is None and any("TIER_MISMATCH" in e for e in errs)

    # Mark accepted and verify idempotent replay inside single transaction
    accepted_res = ArtifactSubmissionResult(
        session_id="s1",
        dispatch_id="d-test",
        dispatch_status=DispatchStatus.ACCEPTED,
        accepted=True,
        current_state=SessionState.TESTING_T1_FUNCTION,
        state_seq=2,
    )
    ledger.update_dispatch_status("d-test", DispatchStatus.ACCEPTED, result=accepted_res)
    with ledger.write_transaction() as tx:
        _pkt, replay = broker.check_dispatch_for_submission("s1", "d-test", tx)
        assert replay is not None and replay.idempotent_replay is True and replay.state_seq == 2

    # Single writer guard blocks concurrent writer on same worktree
    w_pkt = SubAgentDispatchPacket(
        dispatch_id="d-write",
        batch_id="b2",
        session_id="s1",
        round_num=1,
        agent_role=SubAgentRole.AGENT_6_FREEZE_AWARE_PATCHER,
        execution_workspace_relpath=".v0x/worktrees/s1/patch",
        write_mode="scoped_paths",
        allowed_write_relpaths=["app/a.py"],
        system_prompt="sys",
        user_prompt="usr",
        expected_schema_name="PatchCommitReport",
        expected_json_schema={},
    )
    ledger.insert_dispatch(w_pkt)
    with ledger.write_transaction() as tx:
        with pytest.raises(ProtocolBrokerError) as exc_w:
            broker.assert_single_writer_available("s1", ".v0x/worktrees/s1/patch", tx)
        assert exc_w.value.code == "CONCURRENT_WRITER_BLOCKED"


def test_mcp_server_registers_all_seven_tools_and_dry_run_works(tmp_path: Path) -> None:
    server = create_mcp_server()
    tools = asyncio.run(server.list_tools())
    tool_names = {t.name for t in tools}
    expected = {
        "v0x_init_session",
        "v0x_session_status",
        "v0x_next_dispatches",
        "v0x_submit_artifact",
        "v0x_run_sandbox_command",
        "v0x_submit_human_decision",
        "v0x_privacy_check_and_publish",
    }
    assert tool_names == expected

    # Execute v0x_privacy_check_and_publish dry_run on current repo
    repo_root = Path(__file__).resolve().parent.parent
    result = asyncio.run(
        server.call_tool(
            "v0x_privacy_check_and_publish",
            {
                "milestone_id": "m3",
                "tag_name": "v0.3.0-m3",
                "commit_message": "chore: dry run test",
                "summary": "test",
                "dry_run": True,
                "project_root": str(repo_root),
            },
        )
    )
    assert result is not None

    # Mode 2 via MCP: v0x_init_session with NO raw_goal_or_change_request routes to BROWNFIELD_REVERSING
    bf_mcp = tmp_path / "bf_mcp"
    bf_mcp.mkdir()
    (bf_mcp / "app.py").write_text("def ping() -> str:\n    return 'pong'\n", encoding="utf-8")
    init_m2 = asyncio.run(
        server.call_tool(
            "v0x_init_session",
            {
                "project_root": str(bf_mcp),
            },
        )
    )
    assert init_m2 is not None
    assert "BROWNFIELD_REVERSING" in str(init_m2)


def test_skill_installer_non_destructive_merge_uninstall_and_global(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()

    # Pre-populate unrelated MCP server and custom AGENTS.md content
    (proj / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"other_tool": {"command": "other", "args": []}}, "customKey": 1}),
        encoding="utf-8",
    )
    (proj / "AGENTS.md").write_text("# My Repo Rules\nKeep everything deterministic.\n", encoding="utf-8")

    touched = install_skill(proj, target="all", launcher="uv")
    assert ".mcp.json" in touched
    assert ".claude/skills/v0x/SKILL.md" in touched
    assert ".cursor/mcp.json" in touched
    assert ".cursor/rules/v0x.mdc" in touched
    assert "AGENTS.md" in touched

    # Unrelated server and custom key preserved!
    mcp_data = json.loads((proj / ".mcp.json").read_text(encoding="utf-8"))
    assert "other_tool" in mcp_data["mcpServers"]
    assert mcp_data["mcpServers"]["v0x"] == {"command": "uv", "args": ["run", "v0x", "mcp-serve"]}
    assert mcp_data["customKey"] == 1

    # Idempotent second install does not duplicate V0X block in AGENTS.md
    install_skill(proj, target="codex", launcher="uv")
    agents_txt = (proj / "AGENTS.md").read_text(encoding="utf-8")
    assert agents_txt.count("<!-- V0X:BEGIN -->") == 1
    assert "# My Repo Rules" in agents_txt

    # Uninstall cleanly removes only V0x entries and preserves unrelated data
    removed = uninstall_skill(proj, target="all")
    assert ".mcp.json:mcpServers.v0x" in removed
    mcp_after = json.loads((proj / ".mcp.json").read_text(encoding="utf-8"))
    assert "v0x" not in mcp_after["mcpServers"] and "other_tool" in mcp_after["mcpServers"]
    assert "# My Repo Rules" in (proj / "AGENTS.md").read_text(encoding="utf-8")
    assert "<!-- V0X:BEGIN -->" not in (proj / "AGENTS.md").read_text(encoding="utf-8")

    # Malformed .mcp.json refused without overwrite
    broken = tmp_path / "broken_proj"
    broken.mkdir()
    (broken / ".mcp.json").write_text("{not valid json", encoding="utf-8")
    with pytest.raises(SkillInstallError) as exc_bad:
        install_skill(broken, target="claude")
    assert exc_bad.value.code == "INVALID_EXISTING_MCP_JSON"
    assert (broken / ".mcp.json").read_text(encoding="utf-8") == "{not valid json"

    # Global setup & teardown in isolated fake HOME
    fake_home = tmp_path / "fake_home"
    fake_home.mkdir()
    (fake_home / ".claude.json").write_text(
        json.dumps({"mcpServers": {"keep_me": {"command": "k", "args": []}}}),
        encoding="utf-8",
    )
    g_touched = setup_global(target="all", launcher="v0x", home_dir=fake_home)
    assert ".claude.json" in g_touched and ".cursor/mcp.json" in g_touched and ".codex/AGENTS.md" in g_touched
    claude_cfg = json.loads((fake_home / ".claude.json").read_text(encoding="utf-8"))
    assert claude_cfg["mcpServers"]["v0x"] == {"command": "v0x", "args": ["mcp-serve"]}
    assert "keep_me" in claude_cfg["mcpServers"]

    g_removed = teardown_global(target="all", home_dir=fake_home)
    assert ".claude.json:mcpServers.v0x" in g_removed
    claude_after = json.loads((fake_home / ".claude.json").read_text(encoding="utf-8"))
    assert "v0x" not in claude_after["mcpServers"] and "keep_me" in claude_after["mcpServers"]
