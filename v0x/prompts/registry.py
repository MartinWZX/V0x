"""Resource-based Jinja2 StrictUndefined prompt registry for the 9 V0x sub-agent templates."""

from __future__ import annotations

from importlib import resources
from typing import Any

from jinja2 import Environment, StrictUndefined, meta

from v0x.core.schemas import SubAgentRole

TEMPLATE_FILES: dict[SubAgentRole, str] = {
    SubAgentRole.AGENT_1A_DECOMPOSER: "prompt_1a_decomposer_reviewer.j2",
    SubAgentRole.AGENT_1B_DISTILLER: "prompt_1b_prd_distiller.j2",
    SubAgentRole.AGENT_1C_BROWNFIELD_REVERSE: "prompt_1c_brownfield_reverse.j2",
    SubAgentRole.AGENT_2_PRIMARY_BUILDER: "prompt_2_primary_builder.j2",
    SubAgentRole.AGENT_3_TIERED_TESTER: "prompt_3_tiered_tester.j2",
    SubAgentRole.AGENT_4_PURE_CODE_REVERSE: "prompt_4_pure_code_reverse_vn.j2",
    SubAgentRole.AGENT_5_SEMANTIC_JUDGE: "prompt_5_semantic_judge.j2",
    SubAgentRole.AGENT_6_FREEZE_AWARE_PATCHER: "prompt_6_freeze_aware_patcher.j2",
    SubAgentRole.AGENT_7_FINAL_ASSEMBLER: "prompt_7_final_assembler.j2",
}

TEMPLATE_VARIABLES: dict[SubAgentRole, tuple[str, ...]] = {
    SubAgentRole.AGENT_1A_DECOMPOSER: (
        "refinement_output_mode",
        "base_prd_sha256",
        "target_languages",
        "current_clean_prd_or_raw_prompt",
        "latest_context_note",
        "expected_version_tag",
        "expected_source_mode",
    ),
    SubAgentRole.AGENT_1B_DISTILLER: (
        "distill_output_mode",
        "proposed_prd_sha256",
        "previous_clean_prd_or_revert_snippets",
        "proposed_prd",
        "human_question_answers",
        "human_diff_decisions",
        "expected_version_tag",
        "expected_source_mode",
    ),
    SubAgentRole.AGENT_1C_BROWNFIELD_REVERSE: (
        "reverse_mode",
        "chunk_id",
        "expected_source_mode",
        "target_languages",
        "repo_tree",
        "ast_symbol_summary",
        "payload_content",
    ),
    SubAgentRole.AGENT_2_PRIMARY_BUILDER: (
        "locked_v0_prd",
        "target_workspace_relpath",
    ),
    SubAgentRole.AGENT_3_TIERED_TESTER: (
        "test_tier",
        "target_entity_id",
        "language",
        "closure_hash",
        "contract_hash",
        "tier_specific_directive",
        "target_entity_v0_contract",
        "sliced_pure_source_code",
        "related_type_definitions",
        "sandbox_execution_guide",
    ),
    SubAgentRole.AGENT_4_PURE_CODE_REVERSE: (
        "round_num",
        "reverse_mode",
        "chunk_id",
        "target_languages",
        "ast_structure_skeleton",
        "payload_content",
    ),
    SubAgentRole.AGENT_5_SEMANTIC_JUDGE: (
        "round_num",
        "chunk_id",
        "chunk_kind",
        "negative_boundaries",
        "expected_pairs",
        "comparison_payload",
    ),
    SubAgentRole.AGENT_6_FREEZE_AWARE_PATCHER: (
        "patch_work_order_json",
        "locked_v0_subset",
        "dirty_target_source_files",
        "frozen_signature_summary",
    ),
    SubAgentRole.AGENT_7_FINAL_ASSEMBLER: (
        "assembly_mode",
        "chunk_id",
        "target_workspace_relpath",
        "locked_v0_prd",
        "assigned_pure_source_files",
        "visual_audit_history",
        "existing_readme_reference",
    ),
}

_JINJA_ENV = Environment(
    undefined=StrictUndefined,
    autoescape=False,
    keep_trailing_newline=True,
)


def load_template_source(role: SubAgentRole) -> str:
    """Load raw `.j2` template text via importlib.resources (never relies on cwd)."""
    filename = TEMPLATE_FILES[role]
    return resources.files("v0x").joinpath("prompts", "templates", filename).read_text(encoding="utf-8")


def get_template_undeclared_variables(role: SubAgentRole) -> set[str]:
    """Return exact set of Jinja2 template variables referenced in the template."""
    source = load_template_source(role)
    ast = _JINJA_ENV.parse(source)
    return set(meta.find_undeclared_variables(ast))


def render_prompt_template(role: SubAgentRole, context: dict[str, Any]) -> tuple[str, str]:
    """Render a role template with StrictUndefined and split into (system_prompt, user_prompt)."""
    expected_vars = set(TEMPLATE_VARIABLES[role])
    missing = expected_vars - set(context.keys())
    if missing:
        raise ValueError(f"Missing required template variables for {role.value}: {sorted(missing)}")
    extra = set(context.keys()) - expected_vars
    if extra:
        raise ValueError(f"Unexpected extra template variables for {role.value}: {sorted(extra)}")

    source = load_template_source(role)
    template = _JINJA_ENV.from_string(source)
    rendered = template.render(**context)

    if "[USER]" not in rendered:
        raise ValueError(f"Template for {role.value} missing [USER] section marker")
    sys_part, usr_part = rendered.split("[USER]", 1)
    system_prompt = sys_part.replace("[SYSTEM]", "", 1).strip()
    user_prompt = usr_part.strip()
    return system_prompt, user_prompt
