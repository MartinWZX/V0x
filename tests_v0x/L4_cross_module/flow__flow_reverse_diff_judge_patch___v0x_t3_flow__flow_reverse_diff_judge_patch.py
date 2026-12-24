
import tempfile
from pathlib import Path
from v0x.core.circuit_breaker import CircuitBreaker, CircuitBreakerState, STAGE_DIFF
from v0x.core.schemas import BoundarySpec, DualDiffReport, FunctionSpec, ModuleSpec, PRDSpec
from v0x.engines.diff_engine import compute_schema_field_diffs
from v0x.engines.visualizer import render_dual_diff_html
prd = PRDSpec(
    version_tag="v0", source_mode="greenfield", project_name="demo", target_languages=["python"],
    business_goal="Demo", boundaries=BoundarySpec(positive_boundaries=["ok"], negative_boundaries=["no net"]),
    modules=[ModuleSpec(entity_id="a.py", file_path="a.py", language="python", responsibility="A",
        functions=[FunctionSpec(entity_id="a.py::f", name="f", language="python", signature="def f()->int", responsibility="f", inputs_contract=[], outputs_contract=["int"])])],
    e2e_acceptance_scenarios=["ok"],
)
fdiffs, fstats = compute_schema_field_diffs(prd, prd)
cb = CircuitBreaker(CircuitBreakerState())
dec = cb.evaluate_round(round_num=1, pure_round_tree_hash="h1", stage_rank=STAGE_DIFF, progress_fingerprint="p1")
dd = DualDiffReport(phase="post_v0_convergence", round_num=1, anchor_version_tag="v0", prev_version_tag="v0", current_version_tag="v1", stage_rank=STAGE_DIFF, progress_fingerprint="p1", is_converged=False, field_alignment_stats=fstats)
with tempfile.TemporaryDirectory() as td:
    out = render_dual_diff_html(dd, Path(td) / "dd.html")
    assert out.is_file() and fstats.field_alignment_percent == 100.0
    print("T3_DIFF_CB_OK", fstats.total_keys, dec.should_pause)
    print("T3_VISUALIZER_OK", out.stat().st_size > 100)
