
import tempfile
from pathlib import Path
from v0x.core.autopilot import run_autopilot
from v0x.core.schemas import SessionState
with tempfile.TemporaryDirectory() as td:
    s = run_autopilot(Path(td), "Build calculator", driver="mock", auto_approve=True)
    assert s.converged is True and s.final_state == SessionState.COMPLETED
    print("T3_AUTOPILOT_OK", s.session_id, s.final_state.value)
    print("T3_AUTOPILOT_ROUNDS", s.total_rounds, s.alignment_score)
