"""Deterministic tests for XSS-safe Dual-Diff & Interactive Mindmap visualizers."""

from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

from v0x.core.schemas import (
    BoundarySpec,
    DiffItem,
    DualDiffReport,
    FunctionSpec,
    MindmapNodeMeta,
    ModuleSpec,
    PRDSpec,
    SemanticVerdict,
    TypeContainerSpec,
    VariableSpec,
)
from v0x.engines.visualizer import (
    VisualizerError,
    render_dual_diff_html,
    render_interactive_mindmap_html,
    render_prd_v0_mindmap_html,
    safe_embed_json,
)
from v0x.infra.ast_indexer import index_repository_ast
from v0x.infra.privacy_scanner import scan_paths


def _extract_embedded_json(html: str, script_id: str) -> dict[str, object]:
    m = re.search(
        rf'<script id="{re.escape(script_id)}" type="application/json">(.*?)</script>',
        html,
        flags=re.DOTALL,
    )
    assert m is not None, f"Missing embedded JSON script #{script_id}"
    return json.loads(m.group(1))  # type: ignore[no-any-return]


def test_mindmap_embeds_real_privacy_scanner_cli_and_xss_payload_zero_exemption(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parent.parent

    ast_idx = index_repository_ast(
        repo_root,
        explicit_files=["v0x/infra/privacy_scanner.py", "v0x/cli.py"],
    )
    prd = PRDSpec(
        version_tag="v0",
        source_mode="self_bootstrap",
        project_name="V0x",
        target_languages=["python"],
        business_goal="Deterministic engineering harness",
        boundaries=BoundarySpec(
            positive_boundaries=["Zero-exemption privacy scan"],
            negative_boundaries=["No LLM SDKs"],
        ),
        modules=[
            ModuleSpec(
                entity_id="v0x/infra/privacy_scanner.py",
                file_path="v0x/infra/privacy_scanner.py",
                language="python",
                responsibility="Privacy scanner",
                global_variables=[
                    VariableSpec(name="_LOCKFILE_BASENAMES", scope="module_const", data_type="frozenset", description="Lockfiles")
                ],
            ),
            ModuleSpec(
                entity_id="v0x/cli.py",
                file_path="v0x/cli.py",
                language="python",
                responsibility="CLI entrypoint",
                types=[
                    TypeContainerSpec(
                        entity_id="v0x/cli.py::DemoType",
                        name="DemoType",
                        kind="class",
                        language="python",
                        responsibility="Demo type",
                        fields=[VariableSpec(name="flag", scope="member_attr", data_type="bool", description="Toggle")],
                    )
                ],
                functions=[
                    FunctionSpec(
                        entity_id="v0x/cli.py::privacy_cmd",
                        name="privacy_cmd",
                        language="python",
                        signature="def privacy_cmd()",
                        responsibility="Run privacy scan",
                        inputs_contract=[],
                        outputs_contract=[],
                        local_variables=[VariableSpec(name="report", scope="local", data_type="PrivacyScanReport", description="Scan result")],
                    )
                ],
            ),
        ],
        e2e_acceptance_scenarios=["CLI privacy passes"],
    )

    xss_payload = "</script><img src=x onerror=alert(1)>\u2028\u2029"
    model_nodes = [
        MindmapNodeMeta(
            entity_id="v0x/cli.py::privacy_cmd",
            parent_entity_id="v0x/cli.py",
            node_kind="function",
            label="privacy_cmd",
            file_relpath="v0x/cli.py",
            start_line=999,
            end_line=1050,
            responsibility_summary=f"CLI command with XSS test: {xss_payload}",
            downstream_entity_ids=["bogus::edge"],
        )
    ]

    out_file = tmp_path / "docs" / "audit" / "mindmap.html"
    written = render_interactive_mindmap_html(
        "V0x",
        prd,
        model_nodes,
        ast_idx,
        workspace_root=repo_root,
        output_path=out_file,
        repo_root=tmp_path,
        audit_summary={"converged_version_tag": "v2", "alignment_score": 100.0},
    )
    assert written.is_file()
    html = written.read_text(encoding="utf-8")

    priv = scan_paths(tmp_path, ["docs/audit/mindmap.html"])
    assert priv.passed, f"Mindmap HTML failed privacy scan: {priv.violations}"

    assert "</script><img" not in html
    assert "\u2028" not in html and "\u2029" not in html

    data = _extract_embedded_json(html, "v0x-mindmap-data")
    assert data["source_degraded"] is False
    nodes_by_id = {n["entity_id"]: n for n in data["nodes"]}  # type: ignore[index]
    assert nodes_by_id["project::V0x"]["label"] == "PRD v0 · V0x"
    assert "PRD v0 <-> PRD v2" in nodes_by_id["project::V0x"]["responsibility_summary"]
    assert "submodule::v0x" in nodes_by_id
    assert "submodule::v0x/infra" in nodes_by_id
    assert nodes_by_id["v0x/infra/privacy_scanner.py"]["parent_entity_id"] == "submodule::v0x/infra"
    assert any(n["node_kind"] == "variable" for n in data["nodes"])  # type: ignore[union-attr]
    assert any(n["node_kind"] == "local_variable" for n in data["nodes"])  # type: ignore[union-attr]
    pub_node = nodes_by_id["v0x/cli.py::privacy_cmd"]
    real_fp = ast_idx.entities["v0x/cli.py::privacy_cmd"]
    assert pub_node["start_line"] == real_fp.start_line and pub_node["start_line"] != 999
    assert pub_node["end_line"] == real_fp.end_line
    assert pub_node["downstream_entity_ids"] == real_fp.direct_downstream_ids

    # Verify Stage-1 PRD blueprint renders globals, fields, locals, and E2E nodes
    v0_out = tmp_path / "docs" / "audit" / "v0_prd_mindmap.html"
    render_prd_v0_mindmap_html("V0x", prd, v0_out, repo_root=tmp_path)
    assert v0_out.is_file()
    v0_data = _extract_embedded_json(v0_out.read_text(encoding="utf-8"), "v0x-mindmap-data")
    v0_nodes = {n["entity_id"]: n for n in v0_data["nodes"]}  # type: ignore[index]
    assert v0_nodes["project::V0x"]["label"] == "PRD v0 · V0x"
    assert "project::e2e_scenario::0" in v0_nodes
    assert "v0x/infra/privacy_scanner.py::_LOCKFILE_BASENAMES" in v0_nodes
    assert "v0x/cli.py::DemoType.flag" in v0_nodes
    assert "v0x/cli.py::privacy_cmd::local::report" in v0_nodes
    assert scan_paths(tmp_path, ["docs/audit/v0_prd_mindmap.html"]).passed


def test_mindmap_2mb_graceful_degradation_120_line_windows_and_type_fields(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    long_body = "\n".join(f"    x += {i}" for i in range(250))
    (ws / "big.py").write_text(
        f"class Box:\n    size: int = 1\n\ndef heavy(x: int) -> int:\n{long_body}\n    return x\n",
        encoding="utf-8",
    )
    ast_idx = index_repository_ast(ws)
    prd = PRDSpec(
        version_tag="V0x",
        source_mode="greenfield",
        project_name="bigproj",
        target_languages=["python"],
        business_goal="Heavy compute",
        boundaries=BoundarySpec(positive_boundaries=["run"], negative_boundaries=["no net"]),
        modules=[
            ModuleSpec(entity_id="big.py", file_path="big.py", language="python", responsibility="Big"),
        ],
        e2e_acceptance_scenarios=["runs"],
    )

    out_file = tmp_path / "docs" / "mindmap.html"
    render_interactive_mindmap_html(
        "bigproj",
        prd,
        [],
        ast_idx,
        workspace_root=ws,
        output_path=out_file,
        repo_root=tmp_path,
        max_total_source_bytes=100,
    )
    data = _extract_embedded_json(out_file.read_text(encoding="utf-8"), "v0x-mindmap-data")
    assert data["source_degraded"] is True
    assert data["source_files"] == {}
    nodes_by_id = {n["entity_id"]: n for n in data["nodes"]}  # type: ignore[index]
    assert nodes_by_id["project::bigproj"]["label"] == "PRD V0x · bigproj"
    assert "big.py::Box.size" in nodes_by_id
    win = data["entity_source_windows"]["big.py::heavy"]  # type: ignore[index]
    assert win["window_start_line"] >= 1
    assert len(win["content"].splitlines()) <= 120


def test_dual_diff_v0x_partitioned_privacy_and_block_on_leak(tmp_path: Path) -> None:
    report = DualDiffReport(
        phase="post_v0_convergence",
        round_num=1,
        anchor_version_tag="V0x",
        raw_prompt_banner="Build a deterministic calculator with </script> safety",
        prev_version_tag="V0x",
        current_version_tag="v1",
        stage_rank=5,
        vertical_diff_vs_anchor=[
            DiffItem(
                diff_id="d1",
                entity_id="calc.py::add",
                aspect="semantics",
                verdict=SemanticVerdict.CONFLICT,
                expected_spec="a + b",
                actual_spec="a - b",
                rationale="Wrong operator",
            )
        ],
        progress_fingerprint="abc123",
        is_converged=False,
    )

    v0x_out = tmp_path / ".v0x" / "sessions" / "s1" / "dual_diff_round_1.html"
    written = render_dual_diff_html(report, v0x_out, repo_root=tmp_path)
    assert written.is_file()
    html = written.read_text(encoding="utf-8")
    assert "</script> safety" not in html
    assert "\\u003c/script\\u003e" in safe_embed_json("</script>")

    leak_path = "/" + "Users" + "/alice/private"
    leaked_report = report.model_copy(update={"raw_prompt_banner": f"Inspect {leak_path}"})
    leaked_out = tmp_path / ".v0x" / "sessions" / "s1" / "leaked.html"
    with pytest.raises(VisualizerError) as exc:
        render_dual_diff_html(leaked_report, leaked_out, repo_root=tmp_path)
    assert exc.value.code == "VISUALIZER_PRIVACY_BLOCKED"
    assert not leaked_out.exists()


def test_single_html_lifecycle_multi_round_upsert_and_preservation(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    ast_idx = index_repository_ast(ws)
    prd = PRDSpec(
        version_tag="V0x",
        source_mode="greenfield",
        project_name="SingleDemo",
        target_languages=["python"],
        business_goal="Single HTML iterative diff workbench test",
        boundaries=BoundarySpec(positive_boundaries=["add"], negative_boundaries=["no net"]),
        modules=[
            ModuleSpec(
                entity_id="calc.py",
                file_path="calc.py",
                language="python",
                responsibility="Math",
                functions=[
                    FunctionSpec(
                        entity_id="calc.py::add",
                        name="add",
                        language="python",
                        signature="def add(a: int, b: int) -> int",
                        responsibility="Sum two ints",
                        inputs_contract=["a: int", "b: int"],
                        outputs_contract=["int"],
                    )
                ],
            )
        ],
        e2e_acceptance_scenarios=["add(1, 2) == 3"],
    )

    out_html = tmp_path / "v0x_report.html"

    # 1. Stage 1 blueprint
    render_prd_v0_mindmap_html("SingleDemo", prd, out_html, repo_root=tmp_path)
    meta1 = _extract_embedded_json(out_html.read_text(encoding="utf-8"), "v0x-workbench-meta")
    assert meta1["has_v0_blueprint"] is True
    assert meta1["has_dual_diff"] is False
    assert meta1["has_final_mindmap"] is False

    # 2. Stage 2 Round 1 preserves v0_blueprint
    r1 = DualDiffReport(
        phase="post_v0_convergence",
        round_num=1,
        anchor_version_tag="V0x",
        prev_version_tag="V0x",
        current_version_tag="v1",
        stage_rank=5,
        alignment_score=65.0,
        alignment_threshold=98.0,
        progress_fingerprint="fp1",
        is_converged=False,
    )
    render_dual_diff_html(r1, out_html, repo_root=tmp_path, project_name="SingleDemo")
    html2 = out_html.read_text(encoding="utf-8")
    meta2 = _extract_embedded_json(html2, "v0x-workbench-meta")
    diff2 = _extract_embedded_json(html2, "v0x-dual-diff-data")
    assert meta2["has_v0_blueprint"] is True
    assert meta2["has_dual_diff"] is True
    assert len(diff2["rounds"]) == 1  # type: ignore[arg-type]
    assert diff2["rounds"][0]["alignment_score"] == 65.0  # type: ignore[index]

    # 3. Re-running Round 1 replaces in-place instead of duplicating
    r1_updated = r1.model_copy(update={"alignment_score": 80.0, "progress_fingerprint": "fp1b"})
    render_dual_diff_html(r1_updated, out_html, repo_root=tmp_path)
    diff3 = _extract_embedded_json(out_html.read_text(encoding="utf-8"), "v0x-dual-diff-data")
    assert len(diff3["rounds"]) == 1  # type: ignore[arg-type]
    assert diff3["rounds"][0]["alignment_score"] == 80.0  # type: ignore[index]

    # 4. Round 2 appends while preserving Round 1
    r2 = DualDiffReport(
        phase="post_v0_convergence",
        round_num=2,
        anchor_version_tag="V0x",
        prev_version_tag="v1",
        current_version_tag="v2",
        stage_rank=7,
        alignment_score=100.0,
        alignment_threshold=98.0,
        adjacent_steady_state=True,
        frozen_module_ids=["calc.py"],
        progress_fingerprint="fp2",
        is_converged=True,
    )
    render_dual_diff_html(r2, out_html, repo_root=tmp_path)
    diff4 = _extract_embedded_json(out_html.read_text(encoding="utf-8"), "v0x-dual-diff-data")
    assert len(diff4["rounds"]) == 2  # type: ignore[arg-type]
    assert diff4["active_round_index"] == 1
    assert diff4["rounds"][0]["round_num"] == 1  # type: ignore[index]
    assert diff4["rounds"][1]["round_num"] == 2  # type: ignore[index]

    # 5. Stage 3 final mindmap preserves v0_blueprint and both rounds
    render_interactive_mindmap_html(
        "SingleDemo",
        prd,
        [],
        ast_idx,
        workspace_root=ws,
        output_path=out_html,
        repo_root=tmp_path,
        audit_summary={"converged_version_tag": "v2", "alignment_score": 100.0},
    )
    final_html = out_html.read_text(encoding="utf-8")
    meta_f = _extract_embedded_json(final_html, "v0x-workbench-meta")
    diff_f = _extract_embedded_json(final_html, "v0x-dual-diff-data")
    v0_f = _extract_embedded_json(final_html, "v0x-v0-blueprint-data")
    mm_f = _extract_embedded_json(final_html, "v0x-mindmap-data")
    assert meta_f["has_v0_blueprint"] is True
    assert meta_f["has_dual_diff"] is True
    assert meta_f["has_final_mindmap"] is True
    assert len(diff_f["rounds"]) == 2  # type: ignore[arg-type]
    assert len(v0_f["nodes"]) > 0  # type: ignore[arg-type]
    assert "calc.py" in mm_f["source_files"]  # type: ignore[operator]

    # 6. Privacy check passes cleanly
    assert scan_paths(tmp_path, ["v0x_report.html"]).passed

    # 7. Privacy failure on update leaves existing valid HTML intact
    leaked_path = "/" + "Users" + "/alice/secret"
    bad_r3 = r2.model_copy(update={"round_num": 3, "raw_prompt_banner": leaked_path})
    with pytest.raises(VisualizerError) as exc:
        render_dual_diff_html(bad_r3, out_html, repo_root=tmp_path)
    assert exc.value.code == "VISUALIZER_PRIVACY_BLOCKED"
    assert out_html.is_file()
    still_ok = _extract_embedded_json(out_html.read_text(encoding="utf-8"), "v0x-dual-diff-data")
    assert len(still_ok["rounds"]) == 2  # type: ignore[arg-type]
