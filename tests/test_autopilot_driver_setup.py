"""Deterministic tests for M8 autopilot, zero-SDK drivers, HTTP 400 downgrade, and minimalist CLI."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import threading

from typer.testing import CliRunner

from v0x.cli import app, normalize_cli_argv
from v0x.core.autopilot import run_autopilot
from v0x.core.schemas import SessionState, SubAgentDispatchPacket, SubAgentRole
from v0x.drivers.auto_driver import (
    DeterministicMockDriver,
    OpenAICompatHTTPDriver,
    _extract_balanced_json_after,
)


def test_bare_goal_cli_non_git_empty_dir_and_minimalist_help(tmp_path: Path) -> None:
    runner = CliRunner()

    # Minimalist --help shows ONLY run, setup, status (hides all 9 low-level commands!)
    help_res = runner.invoke(app, ["--help"])
    assert help_res.exit_code == 0
    for visible in ("run", "setup", "status"):
        assert visible in help_res.output
    for hidden in ("init", "submit", "sandbox", "decide", "publish", "install-skill", "uninstall-skill", "mcp-serve"):
        assert f"  {hidden} " not in help_res.output

    # Bare natural-language goal automatically injects `run`
    argv = normalize_cli_argv(["v0x", "Build calculator", "--driver", "mock", "--auto"])
    assert argv[:3] == ["v0x", "run", "Build calculator"]

    # Non-Git empty directory converges end-to-end via single CLI command!
    empty_dir = tmp_path / "brand_new_app"
    empty_dir.mkdir()
    res = runner.invoke(
        app,
        [
            "run",
            "Build a deterministic integer calculator",
            "--driver",
            "mock",
            "--auto",
            "--project-root",
            str(empty_dir),
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    summary = json.loads(res.output)
    assert summary["mode"] == "greenfield"
    assert summary["final_state"] == "COMPLETED"
    assert summary["converged"] is True
    assert (empty_dir / ".git").is_dir()
    assert (empty_dir / "calc.py").is_file()
    assert (empty_dir / "README.md").is_file()
    assert (empty_dir / "API_DOCS.md").is_file()
    assert (empty_dir / "docs" / "v0x_audit" / "index.html").is_file()
    assert (empty_dir / "docs" / "v0x_audit" / "v0_prd_mindmap.html").is_file()
    assert (empty_dir / "docs" / "v0x_audit" / "mindmap.html").is_file()
    assert (empty_dir / "docs" / "v0x_audit" / "draft_diffs" / "dual_diff_draft_1.html").is_file()
    assert (empty_dir / "docs" / "v0x_audit" / "code_rounds" / "dual_diff_vn_final.html").is_file()


def test_brownfield_auto_detection_and_convergence(tmp_path: Path) -> None:
    runner = CliRunner()

    # Bare `v0x` with no args still prints help (never auto-runs)
    bare_res = runner.invoke(app, [])
    assert bare_res.exit_code in (0, 2)
    assert "Usage:" in bare_res.output

    # Mode 2 (no prompt on existing project) -> routes strictly to brownfield reverse-engineering -> v0
    bf_dir = tmp_path / "existing_proj"
    bf_dir.mkdir()
    (bf_dir / "math_util.py").write_text("def double(x: int) -> int:\n    return x * 2\n", encoding="utf-8")

    summary = run_autopilot(
        bf_dir,
        mode="auto",
        driver=DeterministicMockDriver(),
        auto_approve=True,
    )
    assert summary.mode == "brownfield"
    assert summary.final_state == SessionState.COMPLETED
    assert summary.converged is True
    assert (bf_dir / "docs" / "v0x_audit" / "mindmap.html").is_file()

    # Mode 2 via CLI: `v0x run --project-root <dir>` without prompt
    bf_cli_dir = tmp_path / "existing_proj_cli"
    bf_cli_dir.mkdir()
    (bf_cli_dir / "math_util.py").write_text("def double(x: int) -> int:\n    return x * 2\n", encoding="utf-8")
    cli_res = runner.invoke(
        app,
        [
            "run",
            "--driver",
            "mock",
            "--auto",
            "--project-root",
            str(bf_cli_dir),
            "--json",
        ],
    )
    assert cli_res.exit_code == 0, cli_res.output
    cli_summary = json.loads(cli_res.output)
    assert cli_summary["mode"] == "brownfield"
    assert cli_summary["converged"] is True

    # Mode 1 strict routing: providing a prompt even on a directory with existing code routes to greenfield
    prompt_on_existing = tmp_path / "prompt_on_existing"
    prompt_on_existing.mkdir()
    (prompt_on_existing / "legacy.py").write_text("def old() -> int:\n    return 1\n", encoding="utf-8")
    gf_summary = run_autopilot(
        prompt_on_existing,
        "Build a brand new deterministic calculator",
        mode="auto",
        driver=DeterministicMockDriver(),
        auto_approve=True,
    )
    assert gf_summary.mode == "greenfield"
    assert gf_summary.converged is True
    assert (prompt_on_existing / "calc.py").is_file()
    assert (prompt_on_existing / "legacy.py").is_file()

    # No prompt in an empty directory raises EMPTY_GOAL cleanly without initializing Git
    empty_no_prompt = tmp_path / "empty_no_prompt"
    empty_no_prompt.mkdir()
    err_res = runner.invoke(
        app,
        [
            "run",
            "--driver",
            "mock",
            "--auto",
            "--project-root",
            str(empty_no_prompt),
            "--json",
        ],
    )
    assert err_res.exit_code == 1
    assert json.loads(err_res.output)["code"] == "EMPTY_GOAL"
    assert not (empty_no_prompt / ".git").exists()


def test_real_two_round_convergence_and_smart_v0_gate_interactive(tmp_path: Path) -> None:
    # 1. Real 2-round convergence (R1 bug -> T1 fail -> Agent 6 + Hook 3 -> R2 pass -> dual_diff_round_2.html -> COMPLETED)
    r2_dir = tmp_path / "two_round"
    r2_dir.mkdir()
    summary = run_autopilot(
        r2_dir,
        "Build deterministic calculator with 2-round self-healing",
        mode="auto",
        driver=DeterministicMockDriver(inject_round1_bug=True),
        auto_approve=True,
    )
    assert summary.converged is True
    assert summary.total_rounds == 2
    assert (r2_dir / f".v0x/sessions/{summary.session_id}/dual_diff_round_2.html").is_file()
    assert "return a + b" in (r2_dir / "calc.py").read_text(encoding="utf-8")

    # 2. Strict 100% V0 Gate: hands-off auto_approve=True refuses to lock v0 at readiness_score=70 (<100)
    blocked_dir = tmp_path / "blocked_below_100"
    blocked_dir.mkdir()
    blocked_summary = run_autopilot(
        blocked_dir,
        "Build calculator with incomplete requirements",
        mode="auto",
        driver=DeterministicMockDriver(low_initial_readiness=True),
        auto_approve=True,
    )
    assert blocked_summary.converged is False
    assert blocked_summary.final_state == SessionState.AWAITING_HUMAN_REFINEMENT
    assert any("100% alignment required" in n for n in blocked_summary.notes)

    # 3. Strict 100% V0 Gate interactive flow (readiness_score=70 -> asks user -> 1B -> 1A score=100 -> lock_v0 -> COMPLETED)
    iv_dir = tmp_path / "interactive_gate"
    iv_dir.mkdir()
    asked_questions: list[str] = []

    def _answer(prompt: str) -> str:
        asked_questions.append(prompt)
        return "Yes, support all integers"

    iv_summary = run_autopilot(
        iv_dir,
        "Build calculator with interactive boundary refinement",
        mode="auto",
        driver=DeterministicMockDriver(low_initial_readiness=True),
        auto_approve=False,
        interactive_prompt_fn=_answer,
    )
    assert len(asked_questions) == 1
    assert "q1" in asked_questions[0]
    assert iv_summary.converged is True


def test_openai_compat_http_driver_400_downgrade_and_malformed_json_tolerance(tmp_path: Path) -> None:
    seen_requests: list[dict[str, object]] = []
    mode_flag = {"malformed": False}

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            seen_requests.append(body)
            # Simulate Ollama/vLLM/reasoning server rejecting `response_format` with HTTP 400!
            if "response_format" in body:
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b'{"error": "response_format unsupported"}')
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            content = "{not valid json" if mode_flag["malformed"] else '{"ok": true}'
            resp = {"choices": [{"message": {"content": content}}]}
            self.wfile.write(json.dumps(resp).encode("utf-8"))

        def log_message(self, format: str, *args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        drv = OpenAICompatHTTPDriver(
            api_base=f"http://127.0.0.1:{port}/v1",
            api_key="",
            model="local-test",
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
        # 1. HTTP 400 with response_format triggers automatic downgrade retry -> succeeds!
        out1 = drv.execute_dispatch(pkt, project_root=tmp_path, run_sandbox_fn=lambda **kw: None)  # type: ignore[arg-type,return-value]
        assert json.loads(out1) == {"ok": True}
        assert "response_format" in seen_requests[0]
        assert "response_format" not in seen_requests[1]

        # 2. Malformed JSON MUST NOT raise in driver (returned raw for state-machine self-healing retry!)
        mode_flag["malformed"] = True
        out2 = drv.execute_dispatch(pkt, project_root=tmp_path, run_sandbox_fn=lambda **kw: None)  # type: ignore[arg-type,return-value]
        assert out2 == "{not valid json"
    finally:
        server.shutdown()
        server.server_close()

    # Balanced nested JSON extraction (Invariant #26)
    nested = '清单：\n[["a.py", "semantics"], ["project::positive_boundary::0", "positive_boundary"]]\nDone'
    parsed_pairs = _extract_balanced_json_after(nested, "清单：")
    assert parsed_pairs == [["a.py", "semantics"], ["project::positive_boundary::0", "positive_boundary"]]


def test_cli_setup_global_and_uninstall_preserves_unrelated_servers(tmp_path: Path) -> None:
    fake_home = tmp_path / "home_dir"
    fake_home.mkdir()
    (fake_home / ".claude.json").write_text(
        json.dumps({"mcpServers": {"existing": {"command": "keep", "args": []}}}),
        encoding="utf-8",
    )

    runner = CliRunner()
    ins = runner.invoke(
        app,
        ["setup", "--global", "--target", "all", "--launcher", "v0x", "--home-dir", str(fake_home), "--json"],
    )
    assert ins.exit_code == 0, ins.output
    cfg = json.loads((fake_home / ".claude.json").read_text(encoding="utf-8"))
    assert "existing" in cfg["mcpServers"] and "v0x" in cfg["mcpServers"]

    un = runner.invoke(
        app,
        ["setup", "--global", "--target", "all", "--uninstall", "--home-dir", str(fake_home), "--json"],
    )
    assert un.exit_code == 0, un.output
    cfg_after = json.loads((fake_home / ".claude.json").read_text(encoding="utf-8"))
    assert "existing" in cfg_after["mcpServers"] and "v0x" not in cfg_after["mcpServers"]
