"""Tests for built-in read-only Web Server, SSE live monitor, per-iteration mindmaps/diffs, and EN/ZH i18n."""

from __future__ import annotations

import json
from pathlib import Path
import threading
import urllib.error
import urllib.parse
import urllib.request

from typer.testing import CliRunner

from v0x.cli import app, normalize_cli_argv
from v0x.core.autopilot import run_autopilot
from v0x.drivers.auto_driver import DeterministicMockDriver
from v0x.engines.web_server import V0xDashboardServer, build_session_snapshot, validate_artifact_relpath
from v0x.infra.privacy_scanner import scan_repository_privacy


def _http_get(url: str, timeout: float = 5.0) -> tuple[int, str, bytes]:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read()
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, exc.headers.get("Content-Type", ""), exc.read()


def _http_method(url: str, method: str) -> tuple[int, dict[str, object]]:
    req = urllib.request.Request(url, method=method, data=b"{}")
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))


def test_dashboard_read_only_empty_project_and_path_jail(tmp_path: Path) -> None:
    proj = tmp_path / "empty_proj"
    proj.mkdir()

    # Read-only snapshot MUST NOT create .v0x/ledger.db
    snap = build_session_snapshot(proj)
    assert snap["ok"] is True
    assert snap["read_only"] is True
    assert snap["has_session"] is False
    assert not (proj / ".v0x" / "ledger.db").exists()

    with V0xDashboardServer(proj, port=0, poll_interval=0.1, default_lang="zh") as srv:
        code, ctype, body = _http_get(f"{srv.url}/")
        assert code == 200
        assert "text/html" in ctype
        html = body.decode("utf-8")
        assert 'DEFAULT_LANG = "zh"' in html
        assert "v0x:set-lang" in html
        assert "中文" in html

        code_h, _, body_h = _http_get(f"{srv.url}/api/health")
        assert code_h == 200
        health = json.loads(body_h.decode("utf-8"))
        assert health["read_only"] is True

        # Strictly read-only: POST/PUT/DELETE/PATCH must return 405
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            st, err = _http_method(f"{srv.url}/api/sessions", method)
            assert st == 405
            assert err["code"] == "READ_ONLY_DASHBOARD"

        # Path jail blocks traversal, non-html, and arbitrary files
        (proj / "secret.html").write_text("<html>nope</html>", encoding="utf-8")
        for bad_rel in ("../etc/passwd", "/etc/passwd", "secret.html", ".v0x/ledger.db", "docs/v0x_audit/../secret.html"):
            st, _, payload = _http_get(
                f"{srv.url}/api/artifact?relpath={urllib.parse.quote(bad_rel, safe='')}"
            )
            assert st == 403, f"Expected 403 for {bad_rel}, got {st}"
            assert json.loads(payload.decode("utf-8"))["code"] == "ARTIFACT_PATH_FORBIDDEN"

        # Symlink inside allowed prefix MUST also be blocked
        sess_dir = proj / ".v0x" / "sessions" / "s-sym"
        sess_dir.mkdir(parents=True)
        sym = sess_dir / "link.html"
        sym.symlink_to(proj / "secret.html")
        assert validate_artifact_relpath(proj, ".v0x/sessions/s-sym/link.html") is None


def test_per_iteration_layer1_layer2_mindmaps_diffs_and_sse(tmp_path: Path) -> None:
    proj = tmp_path / "calc_live"
    proj.mkdir()

    # Two-round self-healing convergence (round 1 bug -> round 2 converged)
    summary = run_autopilot(
        proj,
        "Build a deterministic integer calculator",
        mode="auto",
        driver=DeterministicMockDriver(inject_round1_bug=True, low_initial_readiness=False),
        auto_approve=True,
    )
    assert summary.converged is True
    assert summary.total_rounds == 2

    snap = build_session_snapshot(proj, session_id=summary.session_id)
    assert snap["has_session"] is True
    sess = snap["session"]
    assert sess["current_state"] == "COMPLETED"
    assert sess["progress_percent"] == 100
    assert sess["v0_locked"] is True

    # Layer 1 must contain Draft #1 (with BOTH mindmap and diff) + Locked PRD v0 mindmap
    l1 = {item["id"]: item for item in sess["layer1_iterations"]}
    assert "draft-1" in l1
    assert l1["draft-1"]["mindmap_relpath"] is not None
    assert l1["draft-1"]["diff_relpath"] is not None
    assert "v0" in l1
    assert l1["v0"]["mindmap_relpath"] is not None

    # Layer 2 must contain Round v1 (mindmap + diff), Round v2 (mindmap + diff), and Final vn
    l2 = {item["id"]: item for item in sess["layer2_iterations"]}
    assert "round-1" in l2
    assert l2["round-1"]["mindmap_relpath"] is not None
    assert l2["round-1"]["diff_relpath"] is not None
    assert "round-2" in l2
    assert l2["round-2"]["mindmap_relpath"] is not None
    assert l2["round-2"]["diff_relpath"] is not None
    assert "final-vn" in l2
    assert l2["final-vn"]["mindmap_relpath"] is not None
    assert l2["final-vn"]["diff_relpath"] is not None
    assert sess["timeline_relpath"] == "docs/v0x_audit/index.html"

    # Activity & sandbox receipts populated
    assert len(sess["dispatches"]) > 0
    assert len(sess["sandbox_receipts"]) > 0

    with V0xDashboardServer(proj, port=0, poll_interval=0.1) as srv:
        # Serve Layer 1 draft mindmap & diff + Layer 2 round mindmap & diff + timeline
        for rel in (
            l1["draft-1"]["mindmap_relpath"],
            l1["draft-1"]["diff_relpath"],
            l1["v0"]["mindmap_relpath"],
            l2["round-1"]["mindmap_relpath"],
            l2["round-1"]["diff_relpath"],
            l2["round-2"]["mindmap_relpath"],
            l2["final-vn"]["mindmap_relpath"],
            sess["timeline_relpath"],
        ):
            st, ctype, body = _http_get(
                f"{srv.url}/api/artifact?relpath={urllib.parse.quote(str(rel), safe='')}&lang=zh"
            )
            assert st == 200, f"Failed to fetch artifact {rel}: status {st}"
            assert "text/html" in ctype
            text = body.decode("utf-8")
            assert "v0x:set-lang" in text
            assert "中文" in text

        # Verify SSE endpoint streams initial `event: snapshot` JSON cleanly
        received: list[dict[str, object]] = []

        def _read_first_sse() -> None:
            req = urllib.request.Request(
                f"{srv.url}/api/events?session_id={urllib.parse.quote(summary.session_id)}",
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                assert "text/event-stream" in resp.headers.get("Content-Type", "")
                event_name = ""
                for raw_line in resp:
                    line = raw_line.decode("utf-8").strip()
                    if line.startswith("event:"):
                        event_name = line.split(":", 1)[1].strip()
                    elif line.startswith("data:") and event_name == "snapshot":
                        received.append(json.loads(line.split(":", 1)[1].strip()))
                        break

        t = threading.Thread(target=_read_first_sse, daemon=True)
        t.start()
        t.join(timeout=5.0)
        assert len(received) == 1
        assert received[0]["session"]["session_id"] == summary.session_id  # type: ignore[index]
        assert received[0]["session"]["current_state"] == "COMPLETED"  # type: ignore[index]


def test_brownfield_baseline_mindmap_and_cli_ui_integration(tmp_path: Path) -> None:
    # Verify CLI argv normalization preserves `ui` command and `--help` exposes `ui`
    assert normalize_cli_argv(["v0x", "ui", "--port", "9000"])[:2] == ["v0x", "ui"]
    runner = CliRunner()
    help_res = runner.invoke(app, ["--help"])
    assert help_res.exit_code == 0
    assert "ui" in help_res.output

    # Run brownfield project (Mode 2: no prompt) with `--ui --ui-port 0 --lang zh --json`
    bf = tmp_path / "bf_ui"
    bf.mkdir()
    (bf / "math_util.py").write_text("def double(x: int) -> int:\n    return x * 2\n", encoding="utf-8")
    res = runner.invoke(
        app,
        [
            "run",
            "--driver",
            "mock",
            "--auto",
            "--ui",
            "--ui-port",
            "0",
            "--lang",
            "zh",
            "--project-root",
            str(bf),
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    # Output may contain stderr notice on mixed runner; extract JSON line cleanly
    json_lines = [ln for ln in res.output.splitlines() if ln.strip().startswith("{")]
    assert json_lines
    summary = json.loads(json_lines[-1])
    assert summary["converged"] is True
    assert summary["mode"] == "brownfield"

    snap = build_session_snapshot(bf, session_id=summary["session_id"])
    l1_ids = {item["id"] for item in snap["session"]["layer1_iterations"]}
    assert "baseline" in l1_ids
    assert "draft-1" in l1_ids
    assert "v0" in l1_ids


def test_in_progress_new_session_does_not_leak_previous_completed_audit(tmp_path: Path) -> None:
    proj = tmp_path / "rerun_iso"
    proj.mkdir()

    # 1. Run an initial completed session that publishes docs/v0x_audit/
    first = run_autopilot(
        proj,
        "Build a deterministic integer calculator",
        mode="auto",
        driver=DeterministicMockDriver(inject_round1_bug=False, low_initial_readiness=False),
        auto_approve=True,
    )
    assert first.converged is True

    # 2. Start a second session that pauses at AWAITING_HUMAN_REFINEMENT (low_initial_readiness=True, auto_approve=True)
    second = run_autopilot(
        proj,
        "Add division support to calculator",
        mode="auto",
        driver=DeterministicMockDriver(inject_round1_bug=False, low_initial_readiness=True),
        auto_approve=True,
    )
    assert second.converged is False
    assert second.session_id != first.session_id

    # Default snapshot (session_id=None) MUST follow the newest session (`second`) without leaking `first`'s docs/v0x_audit
    snap_new = build_session_snapshot(proj)
    assert snap_new["session"]["session_id"] == second.session_id
    assert snap_new["session"]["current_state"] == "AWAITING_HUMAN_REFINEMENT"
    assert snap_new["session"]["layer2_iterations"] == []
    assert snap_new["session"]["timeline_relpath"] is None

    # Switching explicitly to `first` still shows its completed audit suite
    snap_old = build_session_snapshot(proj, session_id=first.session_id)
    assert snap_old["session"]["current_state"] == "COMPLETED"
    assert snap_old["session"]["timeline_relpath"] == "docs/v0x_audit/index.html"
    assert any(x["id"] == "final-vn" for x in snap_old["session"]["layer2_iterations"])


def test_repo_privacy_scanner_passes_with_web_dashboard_and_i18n() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    report = scan_repository_privacy(repo_root)
    assert report.passed, f"Privacy violations found: {report.violations}"


def test_dashboard_read_only_ledger_and_real_dispatch_receipt_fields(tmp_path: Path) -> None:
    from v0x.infra.cache_ledger import CacheLedger

    proj = tmp_path / "ro_dash"
    proj.mkdir()
    summary = run_autopilot(
        proj,
        "Build a deterministic integer calculator",
        mode="auto",
        driver=DeterministicMockDriver(),
        auto_approve=True,
    )
    assert summary.converged is True

    db_path = proj / ".v0x" / "ledger.db"
    # Verify read-only CacheLedger forbids write transactions
    ro_ledger = CacheLedger(db_path, read_only=True)
    try:
        with ro_ledger.write_transaction():
            raise AssertionError("Expected RuntimeError on read-only ledger")
    except RuntimeError as exc:
        assert "READ_ONLY_LEDGER" in str(exc)

    mtime_before = db_path.stat().st_mtime_ns
    snap1 = build_session_snapshot(proj, session_id=summary.session_id)
    snap2 = build_session_snapshot(proj, session_id=summary.session_id)
    assert db_path.stat().st_mtime_ns == mtime_before
    assert snap1["session"]["session_id"] == snap2["session"]["session_id"]

    # Real target_entity_id and test_tier populated for Agent 3 dispatches
    a3_dispatches = [
        d for d in snap1["session"]["dispatches"] if d["agent_role"] == "AGENT_3_TIERED_TESTER"
    ]
    assert a3_dispatches
    assert all(d["target_entity_id"] for d in a3_dispatches)
    assert all(d["test_tier"] for d in a3_dispatches)

    # Sandbox receipts expose real output_sha256 and string command (no fabricated duration_ms)
    receipts = snap1["session"]["sandbox_receipts"]
    assert receipts
    for r in receipts:
        assert isinstance(r["command"], str) and r["command"]
        assert isinstance(r["output_sha256"], str) and len(r["output_sha256"]) == 64
        assert "duration_ms" not in r
