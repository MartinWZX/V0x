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
    MindmapNodeMeta,
    ModuleSpec,
    PRDSpec,
    SemanticVerdict,
)
from v0x.engines.visualizer import (
    VisualizerError,
    render_dual_diff_html,
    render_evolution_timeline_html,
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

    # Index real v0x/infra/privacy_scanner.py and v0x/cli.py from the live repository!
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
            ),
            ModuleSpec(
                entity_id="v0x/cli.py",
                file_path="v0x/cli.py",
                language="python",
                responsibility="CLI entrypoint",
            ),
        ],
        e2e_acceptance_scenarios=["CLI publish dry-run passes"],
    )

    # Supply bogus model line numbers (999) + XSS payload in responsibility_summary!
    xss_payload = "</script><img src=x onerror=alert(1)>\u2028\u2029"
    model_nodes = [
        MindmapNodeMeta(
            entity_id="v0x/cli.py::publish_cmd",
            parent_entity_id="v0x/cli.py",
            node_kind="function",
            label="publish_cmd",
            file_relpath="v0x/cli.py",
            start_line=999,
            end_line=1050,
            responsibility_summary=f"CLI command with XSS test: {xss_payload}",
            downstream_entity_ids=["bogus::edge"],
        )
    ]

    # Output into a publishable docs/ directory inside tmp_path so scan_paths executes
    out_file = tmp_path / "docs" / "audit" / "mindmap.html"
    written = render_interactive_mindmap_html(
        "V0x",
        prd,
        model_nodes,
        ast_idx,
        workspace_root=repo_root,
        output_path=out_file,
        repo_root=tmp_path,
    )
    assert written.is_file()
    html = written.read_text(encoding="utf-8")

    # Zero-exemption privacy scan on generated offline HTML MUST pass!
    priv = scan_paths(tmp_path, ["docs/audit/mindmap.html"])
    assert priv.passed, f"Mindmap HTML failed privacy scan: {priv.violations}"

    # XSS check: no unescaped </script><img or raw U+2028/U+2029 in HTML
    assert "</script><img" not in html
    assert "\u2028" not in html and "\u2029" not in html

    # AST deterministic overwrite corrected bogus line 999 and bogus edge!
    data = _extract_embedded_json(html, "v0x-mindmap-data")
    assert data["source_degraded"] is False
    nodes_by_id = {n["entity_id"]: n for n in data["nodes"]}  # type: ignore[index]
    # Root is PRD v0, intermediate submodule chain exists, and global variables are extracted as leaves!
    assert nodes_by_id["project::V0x"]["label"] == "PRD v0 · V0x"
    assert "submodule::v0x" in nodes_by_id
    assert "submodule::v0x/infra" in nodes_by_id
    assert nodes_by_id["v0x/infra/privacy_scanner.py"]["parent_entity_id"] == "submodule::v0x/infra"
    assert any(n["node_kind"] == "variable" for n in data["nodes"])  # type: ignore[union-attr]
    pub_node = nodes_by_id["v0x/cli.py::publish_cmd"]
    real_fp = ast_idx.entities["v0x/cli.py::publish_cmd"]
    assert pub_node["start_line"] == real_fp.start_line and pub_node["start_line"] != 999
    assert pub_node["end_line"] == real_fp.end_line
    assert pub_node["downstream_entity_ids"] == real_fp.direct_downstream_ids
    assert "v0x/infra/privacy_scanner.py" in data["source_files"]  # type: ignore[operator]
    assert "v0x/cli.py" in data["source_files"]  # type: ignore[operator]

    # Verify pure PRD v0 blueprint mindmap & full-lifecycle timeline render cleanly and pass privacy scan
    v0_out = tmp_path / "docs" / "audit" / "v0_prd_mindmap.html"
    render_prd_v0_mindmap_html("V0x", prd, v0_out, repo_root=tmp_path)
    assert v0_out.is_file()
    v0_data = _extract_embedded_json(v0_out.read_text(encoding="utf-8"), "v0x-mindmap-data")
    v0_nodes = {n["entity_id"]: n for n in v0_data["nodes"]}  # type: ignore[index]
    assert v0_nodes["project::V0x"]["label"] == "PRD v0 · V0x"
    assert "submodule::PRD_BOUNDARIES" in v0_nodes

    tl_out = tmp_path / "docs" / "audit" / "index.html"
    render_evolution_timeline_html(
        "V0x",
        "self_bootstrap",
        "s-test",
        {"total_rounds": 2, "draft_diffs": [], "v0_mindmap": "v0_prd_mindmap.html", "code_rounds": [], "vn_mindmap": "mindmap.html"},
        tl_out,
        repo_root=tmp_path,
    )
    assert tl_out.is_file()
    assert scan_paths(tmp_path, ["docs/audit/v0_prd_mindmap.html", "docs/audit/index.html"]).passed


def test_mindmap_2mb_graceful_degradation_120_line_windows(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    long_body = "\n".join(f"    x += {i}" for i in range(250))
    (ws / "big.py").write_text(f"def heavy(x: int) -> int:\n{long_body}\n    return x\n", encoding="utf-8")
    ast_idx = index_repository_ast(ws)
    prd = PRDSpec(
        version_tag="v0",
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
    # Force degradation with low threshold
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
    win = data["entity_source_windows"]["big.py::heavy"]  # type: ignore[index]
    assert win["window_start_line"] == 1
    assert len(win["content"].splitlines()) <= 120


def test_dual_diff_v0x_partitioned_privacy_and_block_on_leak(tmp_path: Path) -> None:
    report = DualDiffReport(
        phase="post_v0_convergence",
        round_num=1,
        anchor_version_tag="v0",
        raw_prompt_banner="Build a deterministic calculator with </script> safety",
        prev_version_tag="v0",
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

    # Writing inside `.v0x/` uses scan_text_content -> succeeds with zero self-block!
    v0x_out = tmp_path / ".v0x" / "sessions" / "s1" / "dual_diff_round_1.html"
    written = render_dual_diff_html(report, v0x_out, repo_root=tmp_path)
    assert written.is_file()
    html = written.read_text(encoding="utf-8")
    assert "</script> safety" not in html
    assert "\\u003c/script\\u003e" in safe_embed_json("</script>")

    # Leaking a host absolute path inside banner MUST be blocked by VisualizerError!
    leak_path = "/" + "Users" + "/alice/private"
    leaked_report = report.model_copy(update={"raw_prompt_banner": f"Inspect {leak_path}"})
    leaked_out = tmp_path / ".v0x" / "sessions" / "s1" / "leaked.html"
    with pytest.raises(VisualizerError) as exc:
        render_dual_diff_html(leaked_report, leaked_out, repo_root=tmp_path)
    assert exc.value.code == "VISUALIZER_PRIVACY_BLOCKED"
    assert not leaked_out.exists()
