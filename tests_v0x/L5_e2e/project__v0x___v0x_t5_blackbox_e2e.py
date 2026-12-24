
import json, subprocess, sys, tempfile, urllib.error, urllib.request
from pathlib import Path
from v0x.core.autopilot import run_autopilot
from v0x.core.schemas import SessionState
from v0x.engines.web_server import V0xDashboardServer

# 1. External CLI contract: --version & --help
p_ver = subprocess.run([sys.executable, "-m", "v0x", "--version"], capture_output=True, text=True, check=True)
assert p_ver.stdout.strip().startswith("v0x ")
p_help = subprocess.run([sys.executable, "-m", "v0x", "--help"], capture_output=True, text=True, check=True)
assert all(cmd in p_help.stdout for cmd in ("run", "setup", "status", "ui"))
print("T5_CLI_OK", p_ver.stdout.strip())

# 2. Full end-to-end greenfield autopilot run + artifact verification
with tempfile.TemporaryDirectory() as td:
    proj = Path(td) / "e2e_app"
    summary = run_autopilot(proj, "Build deterministic calculator", driver="mock", auto_approve=True, alignment_threshold=98.0)
    assert summary.converged is True and summary.final_state == SessionState.COMPLETED
    assert (proj / "README.md").is_file() and (proj / "API_DOCS.md").is_file()
    assert (proj / "docs" / "v0x_audit" / "prd_schema.json").is_file()
    assert (proj / "docs" / "v0x_audit" / "prd_v0.json").is_file()
    assert (proj / "docs" / "v0x_audit" / "prd_vn.json").is_file()
    assert (proj / "docs" / "v0x_audit" / "mindmap.html").is_file()
    assert (proj / "tests_v0x" / "manifest.json").is_file()
    print("T5_AUTOPILOT_E2E_OK", summary.final_state.value, summary.alignment_score)

    # 3. Read-only live dashboard HTTP & 405 enforcement
    srv = V0xDashboardServer(proj, host="127.0.0.1", port=0)
    url = srv.start()
    try:
        with urllib.request.urlopen(url + "/api/health", timeout=5) as r:
            h = json.loads(r.read().decode())
            assert r.status == 200 and h["read_only"] is True
        with urllib.request.urlopen(url + "/api/snapshot", timeout=5) as r:
            sn = json.loads(r.read().decode())
            assert sn["has_session"] is True and sn["session"]["current_state"] == "COMPLETED"
        req = urllib.request.Request(url + "/api/decide", data=b"{}", method="POST")
        try:
            urllib.request.urlopen(req, timeout=5)
            raise AssertionError("POST must return 405")
        except urllib.error.HTTPError as e:
            assert e.code == 405
        print("T5_DASHBOARD_E2E_OK", 200, 405)
    finally:
        srv.stop()
