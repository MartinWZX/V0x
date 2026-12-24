
import tempfile
from pathlib import Path
from v0x.core.schemas import BoundarySpec, ModuleSpec, PRDSpec, SubAgentRole, TestTier
from v0x.engines.test_runner import validate_and_parse_command
from v0x.infra.ast_indexer import index_repository_ast
from v0x.infra.hooks import pre_test_slice_hook
from v0x.prompts.registry import render_prompt_template
with tempfile.TemporaryDirectory() as td:
    d = Path(td)
    (d / "m.py").write_text("def g() -> int:\n    return 7\n", encoding="utf-8")
    idx = index_repository_ast(d)
    prd = PRDSpec(
        version_tag="v0", source_mode="greenfield", project_name="p", target_languages=["python"],
        business_goal="g", boundaries=BoundarySpec(positive_boundaries=["g"], negative_boundaries=["no net"]),
        modules=[ModuleSpec(entity_id="m.py", file_path="m.py", language="python", responsibility="m")],
        e2e_acceptance_scenarios=["g()==7"],
    )
    sl = pre_test_slice_hook(d, TestTier.T4_MODULE, "m.py", idx, prd)
    argv = validate_and_parse_command("python -c 'print(1)'")
    sp, up = render_prompt_template(SubAgentRole.AGENT_3_TIERED_TESTER, {
        "test_tier": "T4_MODULE", "target_entity_id": "m.py", "language": "python",
        "closure_hash": "c", "contract_hash": "k", "tier_specific_directive": "verify",
        "target_entity_v0_contract": "{}", "sliced_pure_source_code": sl.sliced_source,
        "related_type_definitions": "None", "sandbox_execution_guide": "{}",
    })
    assert sl.hook_result.passed and argv[0] == "python" and len(sp) > 0
    print("T3_HOOK2_CMD_OK", sl.hook_result.passed, len(argv))
    print("T3_PROMPT_RENDER_OK", len(sp) > 0, len(up) > 0)
