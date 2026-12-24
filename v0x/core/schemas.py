"""Language-agnostic strongly typed isomorphic schemas and validators for V0x."""

from __future__ import annotations

from enum import Enum
import hashlib
import json
import re
from typing import Any, Literal, Optional
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, model_validator

ExecutionMode = Literal["greenfield", "brownfield", "self_bootstrap"]

DEFAULT_ALIGNMENT_THRESHOLD: float = 98.0
DEFAULT_FREEZE_CONSECUTIVE_ROUNDS: int = 2
DEFAULT_ARCHIVE_TESTS_DIR: str = "tests_v0x"
PRD_SCHEMA_VERSION: str = "1.0"
CANONICAL_PRD_TOP_KEYS: tuple[str, ...] = (
    "schema_version",
    "version_tag",
    "source_mode",
    "project_name",
    "target_languages",
    "business_goal",
    "boundaries",
    "modules",
    "required_static_assets",
    "cross_module_flows",
    "e2e_acceptance_scenarios",
)


def _is_windows_drive_path(s: str) -> bool:
    """Detect a Windows drive-letter path without misclassifying single-char SCP usernames."""
    return len(s) >= 2 and s[0].isalpha() and s[1] == ":" and (len(s) == 2 or s[2] in ("\\", "/"))


def _assert_safe_relpath(fp: str, label: str) -> None:
    if (
        not fp
        or fp != fp.strip()
        or fp.startswith(("/", "./", "~"))
        or fp.endswith("/")
        or "\\" in fp
        or "//" in fp
        or any(ord(ch) < 32 or ch == "\x7f" for ch in fp)
        or any(seg in ("", ".", "..") for seg in fp.split("/"))
        or (len(fp) >= 2 and fp[1] == ":")
    ):
        raise ValueError(f"非法{label}相对路径: {fp!r}")


def _assert_non_blank_items(items: list[str], label: str) -> None:
    for item in items:
        if not item or not item.strip():
            raise ValueError(f"{label} 严禁包含空白条目")


def _assert_canonical_language(lang: str, label: str) -> None:
    if not lang or lang != lang.lower() or any(ch.isspace() for ch in lang):
        raise ValueError(f"{label} 必须使用小写无空白规范语言标识: {lang!r}")


def extract_base_symbol_name(entity_id: str) -> str:
    """Deterministically extract base symbol name by stripping disambiguation suffixes iteratively."""
    sym = entity_id.split("::")[-1]
    sym = re.sub(r"^\([^)]+\)\.", "", sym)
    sym = re.sub(r"^\[[^\]]+\]\.?", "", sym)
    while True:
        nxt = re.sub(r"(?:\[(?:setter|deleter|overload#\d+)\]|#\d+)$", "", sym)
        if nxt == sym:
            break
        sym = nxt
    return sym


# ==========================================
# 0. Complete State Machine & Dispatch Lifecycle Enums
# ==========================================


class SessionState(str, Enum):
    INIT = "INIT"
    BROWNFIELD_REVERSING = "BROWNFIELD_REVERSING"
    REFINING_DECOMPOSING = "REFINING_DECOMPOSING"
    AWAITING_HUMAN_REFINEMENT = "AWAITING_HUMAN_REFINEMENT"
    REFINING_DISTILLING = "REFINING_DISTILLING"
    BUILDING_GREENFIELD = "BUILDING_GREENFIELD"
    EVOLVING_BROWNFIELD = "EVOLVING_BROWNFIELD"
    TESTING_T1_FUNCTION = "TESTING_T1_FUNCTION"
    TESTING_T2_TYPE = "TESTING_T2_TYPE"
    TESTING_T3_CROSS_MODULE = "TESTING_T3_CROSS_MODULE"
    TESTING_T4_MODULE = "TESTING_T4_MODULE"
    REVERSING_VN = "REVERSING_VN"
    JUDGING_SEMANTICS = "JUDGING_SEMANTICS"
    TESTING_T5_E2E = "TESTING_T5_E2E"
    PATCHING = "PATCHING"
    PAUSED_FOR_HUMAN = "PAUSED_FOR_HUMAN"
    ASSEMBLING_FINAL = "ASSEMBLING_FINAL"
    COMPLETED = "COMPLETED"
    ABORTED = "ABORTED"


class DispatchStatus(str, Enum):
    PENDING = "PENDING"
    ACCEPTED = "ACCEPTED"
    REJECTED_RETRYABLE = "REJECTED_RETRYABLE"
    CANCELLED = "CANCELLED"
    SUPERSEDED = "SUPERSEDED"


# ==========================================
# 1. Language-Agnostic Isomorphic PRD Spec (shared by v0 and vn)
# ==========================================


class VariableSpec(BaseModel):
    name: str = Field(..., description="变量/常量/配置项精确标识符")
    scope: Literal["local", "global", "member_attr", "module_const", "env"]
    data_type: str = Field(..., description="目标语言类型表达")
    description: str = Field(..., description="用途说明，严禁废话")
    constraints: list[str] = Field(default_factory=list, description="取值约束、空值约束或不变式")


class FunctionSpec(BaseModel):
    entity_id: str = Field(
        ...,
        description="符合规范化消歧与跨文件接收者（去指针/去泛型、Rust Trait 仅取末尾简单名）语法的全局唯一键",
    )
    name: str
    language: str = Field(
        ...,
        description="小写规范语言标识（python, typescript, javascript, go, rust, java, c, cpp 或已注册扩展语言）",
    )
    signature: str = Field(..., description="完整参数、泛型/生命周期、装饰器/注解要点与返回值类型签名")
    responsibility: str = Field(..., description="单一职责描述")
    inputs_contract: list[str] = Field(..., description="明确入参契约与边界条件")
    outputs_contract: list[str] = Field(..., description="明确出参契约、副作用与返回值形态")
    error_handling: list[str] = Field(default_factory=list, description="错误返回、异常抛出或降级策略")
    calls: list[str] = Field(
        default_factory=list,
        description="仅限仓库内部直接静态可识别调用的规范 entity_id，无重复，严禁列入第三方库/标准库",
    )
    local_variables: list[VariableSpec] = Field(
        default_factory=list,
        description="仅作语义参考，不参与机械命名 Diff",
    )


class TypeContainerSpec(BaseModel):
    entity_id: str = Field(..., description="规范唯一键: <posix_relpath>::<TypeName>")
    name: str
    kind: Literal["class", "struct", "interface", "trait", "enum", "namespace"]
    language: str = Field(..., description="必须与所属模块 language 完全一致（小写规范标识）")
    responsibility: str
    fields: list[VariableSpec] = Field(default_factory=list)
    methods: list[FunctionSpec] = Field(default_factory=list)


class ModuleSpec(BaseModel):
    entity_id: str = Field(..., description="规范唯一键，必须与 file_path 完全一致（带后缀 POSIX 相对路径）")
    file_path: str = Field(
        ...,
        description="严格相对项目根目录的 POSIX 相对路径（仅限可识别可执行源码，严禁非源码静态资产）",
    )
    language: str = Field(..., description="小写规范语言标识，必须存在于 PRDSpec.target_languages")
    responsibility: str
    global_variables: list[VariableSpec] = Field(default_factory=list)
    types: list[TypeContainerSpec] = Field(default_factory=list)
    functions: list[FunctionSpec] = Field(default_factory=list)
    dependencies: list[str] = Field(
        default_factory=list,
        description="仅限仓库内部依赖的其他已声明业务模块 entity_id，无重复、无自依赖、无空包标记或第三方库",
    )

    @model_validator(mode="after")
    def validate_module_local_invariants(self) -> "ModuleSpec":
        """Validate module-local invariants immediately for Map chunks and patch proposals."""
        _assert_safe_relpath(self.file_path, "模块")
        _assert_canonical_language(self.language, f"模块 ({self.entity_id}) language")
        if self.entity_id != self.file_path:
            raise ValueError(f"模块 entity_id ({self.entity_id}) 必须与 file_path ({self.file_path}) 一致")
        if len(self.dependencies) != len(set(self.dependencies)):
            raise ValueError(f"模块 ({self.entity_id}) dependencies 包含重复项")
        if self.entity_id in self.dependencies:
            raise ValueError(f"模块 ({self.entity_id}) dependencies 严禁自依赖")

        seen_local: set[str] = {self.entity_id}
        prefix = f"{self.entity_id}::"
        for fn in self.functions:
            if fn.language != self.language:
                raise ValueError(f"函数 ({fn.entity_id}) language={fn.language} 与所属模块 {self.language} 不一致")
            suffix = fn.entity_id[len(prefix) :] if fn.entity_id.startswith(prefix) else ""
            if not fn.entity_id.startswith(prefix) or not suffix.strip() or "::" in suffix:
                raise ValueError(f"顶层/跨文件方法 entity_id ({fn.entity_id}) 必须以 {prefix} 开头且后缀非空无 '::'")
            if fn.entity_id in seen_local:
                raise ValueError(f"模块内重复的 entity_id: {fn.entity_id}")
            if len(fn.calls) != len(set(fn.calls)):
                raise ValueError(f"函数 ({fn.entity_id}) calls 包含重复项")
            seen_local.add(fn.entity_id)

        for tc in self.types:
            if tc.language != self.language:
                raise ValueError(f"类型容器 ({tc.entity_id}) language={tc.language} 与所属模块 {self.language} 不一致")
            tc_suffix = tc.entity_id[len(prefix) :] if tc.entity_id.startswith(prefix) else ""
            if not tc.entity_id.startswith(prefix) or not tc_suffix.strip() or "::" in tc_suffix:
                raise ValueError(f"类型容器 entity_id ({tc.entity_id}) 必须以 {prefix} 开头且后缀非空无 '::'")
            if tc.entity_id in seen_local:
                raise ValueError(f"模块内重复的 entity_id: {tc.entity_id}")
            seen_local.add(tc.entity_id)
            tc_prefix = f"{tc.entity_id}::"
            for m in tc.methods:
                if m.language != self.language:
                    raise ValueError(f"成员方法 ({m.entity_id}) language={m.language} 与所属模块 {self.language} 不一致")
                m_suffix = m.entity_id[len(tc_prefix) :] if m.entity_id.startswith(tc_prefix) else ""
                if not m.entity_id.startswith(tc_prefix) or not m_suffix.strip() or "::" in m_suffix:
                    raise ValueError(f"成员方法 entity_id ({m.entity_id}) 必须以 {tc_prefix} 开头且后缀非空无 '::'")
                if m.entity_id in seen_local:
                    raise ValueError(f"模块内重复的 entity_id: {m.entity_id}")
                if len(m.calls) != len(set(m.calls)):
                    raise ValueError(f"方法 ({m.entity_id}) calls 包含重复项")
                seen_local.add(m.entity_id)
        return self


class CrossModuleFlowSpec(BaseModel):
    flow_id: str
    name: str
    ordered_modules: list[str] = Field(
        ...,
        min_length=2,
        description="上下游串联调用的仓库内部模块 entity_id 序列（至少 2 个模块，且相邻模块不可相同）",
    )
    input_payload_contract: str
    expected_output_contract: str
    inter_module_contracts: list[str] = Field(..., description="模块间数据交接契约")

    @model_validator(mode="after")
    def validate_flow_invariants(self) -> "CrossModuleFlowSpec":
        if (
            not self.flow_id
            or self.flow_id != self.flow_id.strip()
            or any(ch.isspace() or ord(ch) < 32 or ch == "\x7f" for ch in self.flow_id)
        ):
            raise ValueError(f"CrossModuleFlow.flow_id 非法（严禁空白或控制字符）: {self.flow_id!r}")
        for i in range(len(self.ordered_modules) - 1):
            if self.ordered_modules[i] == self.ordered_modules[i + 1]:
                raise ValueError(
                    f"CrossModuleFlow ({self.flow_id}) ordered_modules 存在相邻自环模块: {self.ordered_modules[i]}"
                )
        return self


class BoundarySpec(BaseModel):
    positive_boundaries: list[str] = Field(..., min_length=1, description="必须实现的核心功能与约束（正向边界，禁止空白项）")
    negative_boundaries: list[str] = Field(
        default_factory=list,
        description="严禁实现的功能与过度设计（所有非逆向态 draft/v0 必填 >= 1 条非空项；仅 baseline/reverse_engineered 允许为空防幻觉）",
    )

    @model_validator(mode="after")
    def validate_non_blank_boundaries(self) -> "BoundarySpec":
        _assert_non_blank_items(self.positive_boundaries, "BoundarySpec.positive_boundaries")
        _assert_non_blank_items(self.negative_boundaries, "BoundarySpec.negative_boundaries")
        return self


class PRDSpec(BaseModel):
    schema_version: str = Field("1.0")
    version_tag: str = Field(..., description="由 protocol_broker 按权威状态机上下文校验：draft-k / baseline / v0 / v{n}")
    source_mode: Literal["greenfield", "brownfield", "reverse_engineered", "self_bootstrap"]
    project_name: str
    target_languages: list[str] = Field(
        ...,
        min_length=1,
        description="小写规范语言标识列表，严禁重复，且必须与 modules 中实际出现的语言集合完全一致",
    )
    business_goal: str = Field(..., description="一句话核心业务目标")
    boundaries: BoundarySpec
    modules: list[ModuleSpec] = Field(..., min_length=1, description="仅限已注册 LanguageAdapter 识别的可执行源码模块")
    required_static_assets: list[str] = Field(
        default_factory=list,
        description="仅限运行期必需的非源码功能静态资产 POSIX 相对路径（无重复、与 modules 严格互斥、不含 INFRA_MANIFEST_GLOBS 基建清单）",
    )
    cross_module_flows: list[CrossModuleFlowSpec] = Field(default_factory=list)
    e2e_acceptance_scenarios: list[str] = Field(..., min_length=1)

    @model_validator(mode="after")
    def validate_internal_referential_integrity(self) -> "PRDSpec":
        if not self.project_name.strip() or not self.business_goal.strip():
            raise ValueError("PRDSpec.project_name 与 business_goal 严禁为空白")
        _assert_non_blank_items(self.e2e_acceptance_scenarios, "PRDSpec.e2e_acceptance_scenarios")
        is_pure_reverse = (self.version_tag == "baseline") or (self.source_mode == "reverse_engineered")
        if not is_pure_reverse and len(self.boundaries.negative_boundaries) < 1:
            raise ValueError("所有需求草案（draft-*）与黄金基准 v0（无论绿地/棕地/自举）必须包含至少 1 条明确的 negative_boundaries")
        if len(self.target_languages) != len(set(self.target_languages)):
            raise ValueError(f"target_languages 包含重复语言项: {self.target_languages}")
        for lang in self.target_languages:
            _assert_canonical_language(lang, "target_languages")
        target_lang_set = set(self.target_languages)

        if len(self.required_static_assets) != len(set(self.required_static_assets)):
            raise ValueError(f"required_static_assets 包含重复路径: {self.required_static_assets}")
        for asset_fp in self.required_static_assets:
            _assert_safe_relpath(asset_fp, "静态资产")

        seen_ids: set[str] = set()
        module_ids: set[str] = set()
        callable_or_type_ids: set[str] = set()
        observed_module_langs: set[str] = set()
        for mod in self.modules:
            if mod.language not in target_lang_set:
                raise ValueError(f"模块 ({mod.entity_id}) language={mod.language} 不在 target_languages={self.target_languages} 中")
            observed_module_langs.add(mod.language)
            if mod.entity_id in seen_ids:
                raise ValueError(f"重复的模块 entity_id: {mod.entity_id}")
            seen_ids.add(mod.entity_id)
            module_ids.add(mod.entity_id)
            for fn in mod.functions:
                if fn.entity_id in seen_ids:
                    raise ValueError(f"全局重复的 entity_id: {fn.entity_id}")
                seen_ids.add(fn.entity_id)
                callable_or_type_ids.add(fn.entity_id)
            for tc in mod.types:
                if tc.entity_id in seen_ids:
                    raise ValueError(f"全局重复的 entity_id: {tc.entity_id}")
                seen_ids.add(tc.entity_id)
                callable_or_type_ids.add(tc.entity_id)
                for m in tc.methods:
                    if m.entity_id in seen_ids:
                        raise ValueError(f"全局重复的 entity_id: {m.entity_id}")
                    seen_ids.add(m.entity_id)
                    callable_or_type_ids.add(m.entity_id)

        if target_lang_set != observed_module_langs:
            raise ValueError(
                f"target_languages ({sorted(target_lang_set)}) 必须与 modules 实际覆盖的语言集合 ({sorted(observed_module_langs)}) 一致"
            )

        asset_module_overlap = set(self.required_static_assets) & module_ids
        if asset_module_overlap:
            raise ValueError(f"required_static_assets 与 modules 严禁路径重叠: {sorted(asset_module_overlap)}")

        for mod in self.modules:
            for dep in mod.dependencies:
                if dep not in module_ids:
                    raise ValueError(f"模块 ({mod.entity_id}) dependencies 引用了非仓库模块: {dep}（严禁列入第三方库或空包标记）")
            for fn in mod.functions:
                for callee in fn.calls:
                    if callee not in callable_or_type_ids:
                        raise ValueError(f"函数 ({fn.entity_id}) calls 引用了不存在的仓库实体: {callee}")
            for tc in mod.types:
                for m in tc.methods:
                    for callee in m.calls:
                        if callee not in callable_or_type_ids:
                            raise ValueError(f"方法 ({m.entity_id}) calls 引用了不存在的仓库实体: {callee}")

        seen_flow_ids: set[str] = set()
        for flow in self.cross_module_flows:
            if flow.flow_id in seen_flow_ids:
                raise ValueError(f"重复的 CrossModuleFlow flow_id: {flow.flow_id}")
            seen_flow_ids.add(flow.flow_id)
            for mid in flow.ordered_modules:
                if mid not in module_ids:
                    raise ValueError(f"CrossModuleFlow ({flow.flow_id}) 引用了不存在的模块: {mid}")
        return self


def canonical_prd_sha256(prd: PRDSpec) -> str:
    """Compute canonical SHA-256 of PRDSpec independent of formatting or key order."""
    canonical = json.dumps(prd.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def get_canonical_prd_json_schema() -> dict[str, Any]:
    """Return the single unified JSON Schema shared by PRD v0x and all reverse-engineered PRD vn."""
    return PRDSpec.model_json_schema()


# ==========================================
# 2. Skill / MCP Protocol Dispatch, Idempotency & Status Recovery
# ==========================================


class SubAgentRole(str, Enum):
    AGENT_1A_DECOMPOSER = "AGENT_1A_DECOMPOSER"
    AGENT_1B_DISTILLER = "AGENT_1B_DISTILLER"
    AGENT_1C_BROWNFIELD_REVERSE = "AGENT_1C_BROWNFIELD_REVERSE"
    AGENT_2_PRIMARY_BUILDER = "AGENT_2_PRIMARY_BUILDER"
    AGENT_3_TIERED_TESTER = "AGENT_3_TIERED_TESTER"
    AGENT_4_PURE_CODE_REVERSE = "AGENT_4_PURE_CODE_REVERSE"
    AGENT_5_SEMANTIC_JUDGE = "AGENT_5_SEMANTIC_JUDGE"
    AGENT_6_FREEZE_AWARE_PATCHER = "AGENT_6_FREEZE_AWARE_PATCHER"
    AGENT_7_FINAL_ASSEMBLER = "AGENT_7_FINAL_ASSEMBLER"


class SessionHyperparams(BaseModel):
    """Configurable session hyperparameters (PRD §2.2)."""

    alignment_threshold: float = Field(DEFAULT_ALIGNMENT_THRESHOLD, ge=0.0, le=100.0)
    max_rounds: int = Field(6, ge=1, le=50)
    stagnation_limit: int = Field(2, ge=1, le=20)
    max_retries: int = Field(3, ge=1, le=10)
    freeze_consecutive_rounds: int = Field(DEFAULT_FREEZE_CONSECUTIVE_ROUNDS, ge=1, le=10)
    archive_tests_dir: str = Field(DEFAULT_ARCHIVE_TESTS_DIR)

    @model_validator(mode="after")
    def validate_archive_dir(self) -> "SessionHyperparams":
        _assert_safe_relpath(self.archive_tests_dir, "测试归档目录")
        return self


class ModuleFreezeRecord(BaseModel):
    """Per-module stability and freeze tracking across consecutive rounds."""

    module_id: str
    is_frozen: bool = False
    consecutive_unchanged_passed_rounds: int = Field(0, ge=0)
    frozen_at_round: Optional[int] = None
    last_ast_hash: str = ""


class SubAgentDispatchPacket(BaseModel):
    dispatch_id: str
    batch_id: str = Field(..., description="并发批次号，用于原子汇聚同批次多个只读子智能体结果")
    session_id: str
    round_num: int = Field(..., ge=0)
    agent_role: SubAgentRole
    requires_clean_subagent: Literal[True] = True
    test_window: Optional[Literal["5A_UNIT_TYPE", "5B_MODULE_FLOW", "5C_BLACKBOX_E2E"]] = None
    execution_workspace_relpath: str = Field(
        ...,
        description="限定操作的 worktree 相对路径；无代码 worktree 的纯只读推理任务包统一填写 .v0x/sessions/<sid>",
    )
    write_mode: Literal["read_only", "scoped_paths", "workspace_all"] = Field(
        ...,
        description="显式写权限：只读可并发；scoped_paths/workspace_all 严守单写者串行不变式与拒收 -ffdx 原子归零",
    )
    allowed_write_relpaths: list[str] = Field(default_factory=list, description="仅限修改/新建的文件白名单（严禁借此删除文件）")
    allowed_delete_relpaths: list[str] = Field(
        default_factory=list,
        description="物理分离的删除白名单（仅限 REDUNDANT 或演进裁剪的零冻结多余源码文件，严禁含 required_static_assets 或基建清单）",
    )
    frozen_entity_ids: list[str] = Field(default_factory=list, description="满足无泄漏全仓四维冻结闭包的物理冻结实体清单")
    system_prompt: str
    user_prompt: str
    expected_schema_name: str
    expected_json_schema: dict[str, Any]
    retry_attempt: int = Field(0, ge=0)
    previous_validation_errors: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_dispatch_permissions_and_paths(self) -> "SubAgentDispatchPacket":
        _assert_safe_relpath(self.execution_workspace_relpath, "执行工作区")
        if self.write_mode == "read_only" and (self.allowed_write_relpaths or self.allowed_delete_relpaths):
            raise ValueError("read_only 任务包的 allowed_write_relpaths 与 allowed_delete_relpaths 必须为空")
        if self.write_mode == "scoped_paths" and not (self.allowed_write_relpaths or self.allowed_delete_relpaths):
            raise ValueError("scoped_paths 任务包的写/删白名单不可同时为空")
        for label, files in (("写白名单", self.allowed_write_relpaths), ("删白名单", self.allowed_delete_relpaths)):
            if len(files) != len(set(files)):
                raise ValueError(f"SubAgentDispatchPacket.{label} 包含重复路径")
            for fp in files:
                _assert_safe_relpath(fp, label)
        overlap = set(self.allowed_write_relpaths) & set(self.allowed_delete_relpaths)
        if overlap:
            raise ValueError(f"allowed_write_relpaths 与 allowed_delete_relpaths 严禁重叠: {sorted(overlap)}")
        return self


class SessionStatusSummary(BaseModel):
    session_id: str
    mode: ExecutionMode
    state_seq: int = Field(0, ge=0)
    current_state: SessionState
    sub_phase: Optional[str] = None
    paused_from_state: Optional[SessionState] = None
    paused_from_sub_phase: Optional[str] = None
    round_num: int = Field(..., ge=0)
    pending_dispatch_ids: list[str] = Field(default_factory=list)
    latest_visual_report_relpath: Optional[str] = None
    requires_human_decision: bool = False
    recent_session_ids: list[str] = Field(default_factory=list)
    alignment_threshold: float = DEFAULT_ALIGNMENT_THRESHOLD
    frozen_module_ids: list[str] = Field(default_factory=list)
    pure_baseline_worktree_relpath: Optional[str] = None


class HookExecutionResult(BaseModel):
    hook_name: str
    passed: bool
    message: str
    blocked_items: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_hook_consistency(self) -> "HookExecutionResult":
        if self.passed and self.blocked_items:
            raise ValueError("HookExecutionResult 逻辑矛盾：存在 blocked_items 时严禁标记 passed=True")
        return self


class ArtifactSubmissionResult(BaseModel):
    session_id: str
    dispatch_id: Optional[str] = None
    dispatch_status: Optional[DispatchStatus] = None
    accepted: bool
    idempotent_replay: bool = False
    current_state: SessionState
    state_seq: int = Field(0, ge=0)
    pending_in_batch_count: int = Field(0, ge=0)
    cancelled_dispatch_ids: list[str] = Field(default_factory=list)
    validation_errors: list[str] = Field(default_factory=list)
    hook_results: list[HookExecutionResult] = Field(default_factory=list)
    visual_report_relpath: Optional[str] = None
    requires_human_decision: bool = False
    human_decision_prompt: Optional[str] = None
    next_dispatches: list[SubAgentDispatchPacket] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_idempotent_replay_invariants(self) -> "ArtifactSubmissionResult":
        if self.idempotent_replay and (
            not self.accepted or self.dispatch_id is None or self.dispatch_status != DispatchStatus.ACCEPTED
        ):
            raise ValueError("idempotent_replay=True 仅允许在已 ACCEPTED 的有效 dispatch_id 重放时置位")
        return self


class DiffDecisionItem(BaseModel):
    diff_id: str
    decision: Literal["accept", "reject", "modify"]
    note: Optional[str] = None


class HumanDecisionPayload(BaseModel):
    action: Literal["continue_refining", "lock_v0", "resume", "abort"]
    expected_state_seq: Optional[int] = Field(None, ge=0)
    question_answers: dict[str, str] = Field(default_factory=dict)
    diff_decisions: list[DiffDecisionItem] = Field(default_factory=list)
    confirm_lock_after_distill: bool = False
    override_instructions: Optional[str] = None

    @model_validator(mode="after")
    def validate_unique_diff_decisions(self) -> "HumanDecisionPayload":
        seen: set[str] = set()
        for item in self.diff_decisions:
            if item.diff_id in seen:
                raise ValueError(f"HumanDecisionPayload.diff_decisions 包含冲突重复的 diff_id: {item.diff_id}")
            seen.add(item.diff_id)
        return self


# ==========================================
# 3. Refinement, Chunked Reverse Engineering & Primary Build Contracts
# ==========================================


class ClarifyingQuestion(BaseModel):
    question_id: str
    target_entity_id: Optional[str] = None
    category: Literal["trigger", "failure_retry", "concurrency", "boundary", "data_contract", "negative_scope"]
    question: str
    why_it_matters: str
    suggested_options: list[str] = Field(default_factory=list)
    recommended_option: Optional[str] = Field(None, description="本轮反问唯一推荐建议")


V0_REQUIRED_READINESS_SCORE: int = 100


class ReviewOutput(BaseModel):
    decomposed_prd: PRDSpec
    blind_spots: list[ClarifyingQuestion]
    readiness_score: int = Field(..., ge=0, le=100)

    @model_validator(mode="after")
    def enforce_draft_negative_boundaries(self) -> "ReviewOutput":
        if len(self.decomposed_prd.boundaries.negative_boundaries) < 1:
            raise ValueError("Agent 1A 输出的 decomposed_prd 必须包含至少 1 条 negative_boundaries")
        qids = [q.question_id for q in self.blind_spots]
        if len(qids) != len(set(qids)):
            raise ValueError("ReviewOutput.blind_spots 包含重复的 question_id")
        if self.readiness_score == V0_REQUIRED_READINESS_SCORE and self.blind_spots:
            raise ValueError("ReviewOutput 存在未解 blind_spots 时 readiness_score 必须 < 100")
        if self.readiness_score < V0_REQUIRED_READINESS_SCORE and not self.blind_spots:
            raise ValueError("ReviewOutput.readiness_score < 100 时必须至少提出 1 个 blind_spots 追问以推进 100% 对齐")
        return self


class PRDPatchProposal(BaseModel):
    base_prd_sha256: str
    target_version_tag: str
    target_source_mode: ExecutionMode
    updated_target_languages: Optional[list[str]] = Field(None, min_length=1)
    updated_business_goal: Optional[str] = None
    updated_boundaries: Optional[BoundarySpec] = None
    upsert_modules: list[ModuleSpec] = Field(default_factory=list)
    delete_module_ids: list[str] = Field(default_factory=list)
    updated_required_static_assets: Optional[list[str]] = None
    upsert_cross_module_flows: list[CrossModuleFlowSpec] = Field(default_factory=list)
    delete_flow_ids: list[str] = Field(default_factory=list)
    updated_e2e_acceptance_scenarios: Optional[list[str]] = None

    @model_validator(mode="after")
    def validate_patch_disjoint_keys_and_boundaries(self) -> "PRDPatchProposal":
        if not self.target_version_tag.strip() or self.target_version_tag.strip().lower() == "baseline":
            raise ValueError(f"PRDPatchProposal.target_version_tag 不得为空或 baseline: {self.target_version_tag!r}")
        if self.updated_target_languages is not None:
            if len(self.updated_target_languages) != len(set(self.updated_target_languages)):
                raise ValueError(f"PRDPatchProposal.updated_target_languages 包含重复项: {self.updated_target_languages}")
            for lang in self.updated_target_languages:
                _assert_canonical_language(lang, "PRDPatchProposal.updated_target_languages")
        if self.updated_required_static_assets is not None:
            if len(self.updated_required_static_assets) != len(set(self.updated_required_static_assets)):
                raise ValueError("PRDPatchProposal.updated_required_static_assets 包含重复路径")
            for asset_fp in self.updated_required_static_assets:
                _assert_safe_relpath(asset_fp, "静态资产")
        if self.updated_business_goal is not None and not self.updated_business_goal.strip():
            raise ValueError("PRDPatchProposal.updated_business_goal 严禁为空白")
        if self.updated_boundaries is not None and len(self.updated_boundaries.negative_boundaries) < 1:
            raise ValueError("PRDPatchProposal.updated_boundaries 必须包含至少 1 条 negative_boundaries")
        if self.updated_e2e_acceptance_scenarios is not None:
            if len(self.updated_e2e_acceptance_scenarios) < 1:
                raise ValueError("PRDPatchProposal.updated_e2e_acceptance_scenarios 至少包含 1 条非空验收场景")
            _assert_non_blank_items(self.updated_e2e_acceptance_scenarios, "PRDPatchProposal.updated_e2e_acceptance_scenarios")
        upsert_mids = [m.entity_id for m in self.upsert_modules]
        if len(upsert_mids) != len(set(upsert_mids)):
            raise ValueError("PRDPatchProposal.upsert_modules 包含重复的 module entity_id")
        if len(self.delete_module_ids) != len(set(self.delete_module_ids)):
            raise ValueError("PRDPatchProposal.delete_module_ids 包含重复的 module entity_id")
        for del_mid in self.delete_module_ids:
            _assert_safe_relpath(del_mid, "待删模块")
        overlap_m = set(upsert_mids) & set(self.delete_module_ids)
        if overlap_m:
            raise ValueError(f"PRDPatchProposal 同一模块不得同时出现在 upsert 与 delete 中: {sorted(overlap_m)}")
        upsert_fids = [f.flow_id for f in self.upsert_cross_module_flows]
        if len(upsert_fids) != len(set(upsert_fids)):
            raise ValueError("PRDPatchProposal.upsert_cross_module_flows 包含重复的 flow_id")
        if len(self.delete_flow_ids) != len(set(self.delete_flow_ids)):
            raise ValueError("PRDPatchProposal.delete_flow_ids 包含重复的 flow_id")
        overlap_f = set(upsert_fids) & set(self.delete_flow_ids)
        if overlap_f:
            raise ValueError(f"PRDPatchProposal 同一流不得同时出现在 upsert 与 delete 中: {sorted(overlap_f)}")
        return self


class ReviewPatchOutput(BaseModel):
    prd_patch: PRDPatchProposal
    blind_spots: list[ClarifyingQuestion]
    readiness_score: int = Field(..., ge=0, le=100)

    @model_validator(mode="after")
    def validate_unique_question_ids(self) -> "ReviewPatchOutput":
        qids = [q.question_id for q in self.blind_spots]
        if len(qids) != len(set(qids)):
            raise ValueError("ReviewPatchOutput.blind_spots 包含重复的 question_id")
        if self.readiness_score == V0_REQUIRED_READINESS_SCORE and self.blind_spots:
            raise ValueError("ReviewPatchOutput 存在未解 blind_spots 时 readiness_score 必须 < 100")
        if self.readiness_score < V0_REQUIRED_READINESS_SCORE and not self.blind_spots:
            raise ValueError("ReviewPatchOutput.readiness_score < 100 时必须至少提出 1 个 blind_spots 追问以推进 100% 对齐")
        return self


class ModuleReverseOutput(BaseModel):
    chunk_id: str
    modules: list[ModuleSpec] = Field(..., min_length=1)

    @model_validator(mode="after")
    def validate_unique_module_ids(self) -> "ModuleReverseOutput":
        mids = [m.entity_id for m in self.modules]
        if len(mids) != len(set(mids)):
            raise ValueError("ModuleReverseOutput.modules 包含重复的 module entity_id")
        return self


class PRDSynthesisOutput(BaseModel):
    project_name: str
    business_goal: str
    boundaries: BoundarySpec
    required_static_assets: list[str] = Field(default_factory=list)
    cross_module_flows: list[CrossModuleFlowSpec] = Field(default_factory=list)
    e2e_acceptance_scenarios: list[str] = Field(..., min_length=1)

    @model_validator(mode="after")
    def validate_synthesis_integrity(self) -> "PRDSynthesisOutput":
        if not self.project_name.strip():
            raise ValueError("PRDSynthesisOutput.project_name 严禁为空白")
        if not self.business_goal.strip():
            raise ValueError("PRDSynthesisOutput.business_goal 严禁为空白")
        _assert_non_blank_items(self.e2e_acceptance_scenarios, "PRDSynthesisOutput.e2e_acceptance_scenarios")
        if len(self.required_static_assets) != len(set(self.required_static_assets)):
            raise ValueError("PRDSynthesisOutput.required_static_assets 包含重复路径")
        for asset in self.required_static_assets:
            _assert_safe_relpath(asset, "运行期静态资产")
        seen_flows: set[str] = set()
        for flow in self.cross_module_flows:
            if flow.flow_id in seen_flows:
                raise ValueError(f"PRDSynthesisOutput.cross_module_flows 存在重复 flow_id: {flow.flow_id}")
            seen_flows.add(flow.flow_id)
        return self


class BuildManifest(BaseModel):
    workspace_relpath: str
    created_files: list[str] = Field(..., min_length=1)
    dependency_install_commands: list[str] = Field(default_factory=list)
    build_or_entry_commands: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_created_files(self) -> "BuildManifest":
        _assert_safe_relpath(self.workspace_relpath, "工作区")
        if len(self.created_files) != len(set(self.created_files)):
            raise ValueError("BuildManifest.created_files 包含重复路径")
        for fp in self.created_files:
            _assert_safe_relpath(fp, "新建文件")
        return self


# ==========================================
# 4. AST Fingerprints, Unforgeable Sandbox Receipts & Tiered Tests
# ==========================================


class EntityFingerprint(BaseModel):
    entity_id: str
    entity_type: Literal["function", "type_container", "module"]
    visibility: Literal["public", "private"] = Field(
        "public",
        description="Tree-sitter 确定性可见性；模块级与 Rust trait impl 恒为 public",
    )
    language: str
    file_path: str
    is_empty_package_marker: bool = False
    is_abstract_or_interface: bool = False
    is_abstract_base_with_concrete_methods: bool = False
    start_line: int = Field(..., ge=1)
    end_line: int = Field(..., ge=1)
    module_preamble_hash: str
    owner_type_id: Optional[str] = Field(
        None,
        description="成员方法所属 TypeContainer 的规范 entity_id（跨文件方法由 Pass 2 解析并回填 owner_type_fields_hash）",
    )
    owner_type_fields_hash: str = ""
    referenced_owner_fields: list[str] = Field(
        default_factory=list,
        description="成员方法体内经 Tree-sitter 提取的 self/this/接收者属性访问字段名集合，供 Hook 3 单字段保护",
    )
    self_hash: str = Field(..., min_length=1)
    closure_hash: str = Field(..., min_length=1)
    direct_downstream_ids: list[str] = Field(default_factory=list)
    conservative_downstream_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_entity_invariants(self) -> "EntityFingerprint":
        _assert_safe_relpath(self.file_path, "实体源码")
        _assert_canonical_language(self.language, f"EntityFingerprint ({self.entity_id}) language")
        if self.end_line < self.start_line:
            raise ValueError(f"EntityFingerprint ({self.entity_id}) end_line ({self.end_line}) 小于 start_line ({self.start_line})")
        if not self.self_hash.strip() or not self.closure_hash.strip():
            raise ValueError(f"EntityFingerprint ({self.entity_id}) self_hash 与 closure_hash 严禁为空白")
        if self.entity_type == "module" and self.entity_id != self.file_path:
            raise ValueError(f"模块级 EntityFingerprint entity_id ({self.entity_id}) 必须等于 file_path ({self.file_path})")
        if self.entity_type in ("function", "type_container") and not self.entity_id.startswith(f"{self.file_path}::"):
            raise ValueError(f"实体 EntityFingerprint ({self.entity_id}) 必须以 {self.file_path}:: 开头")
        if self.entity_type == "module" and self.visibility != "public":
            raise ValueError(f"模块级 EntityFingerprint ({self.entity_id}) visibility 恒为 public")
        if self.is_empty_package_marker and self.entity_type != "module":
            raise ValueError(f"仅 module 实体允许 is_empty_package_marker=True: {self.entity_id}")
        if self.owner_type_id is not None:
            if (
                self.entity_type != "function"
                or "::" not in self.owner_type_id
                or not all(p.strip() for p in self.owner_type_id.split("::", 1))
            ):
                raise ValueError(f"EntityFingerprint ({self.entity_id}) 非法 owner_type_id: {self.owner_type_id!r}")
        return self


class TestTier(str, Enum):
    __test__ = False
    T1_FUNCTION = "T1_FUNCTION"
    T2_TYPE_CONTAINER = "T2_TYPE_CONTAINER"
    T3_CROSS_MODULE = "T3_CROSS_MODULE"
    T4_MODULE = "T4_MODULE"
    T5_PROJECT_E2E = "T5_PROJECT_E2E"


class SandboxExecutionReceipt(BaseModel):
    receipt_id: str
    session_id: str
    dispatch_id: str
    worktree_relpath: str
    build_command: Optional[str] = None
    command: str
    ephemeral_files_count: int = Field(0, ge=0)
    ephemeral_files_content_digest: str = ""
    referenced_target_tokens: list[str] = Field(default_factory=list)
    has_invocation_or_import: bool = False
    detected_skip_markers: list[str] = Field(default_factory=list)
    zero_tests_executed_detected: bool = False
    exit_code: int
    timed_out: bool = False
    stdout_excerpt: str
    stderr_excerpt: str
    output_sha256: str

    @model_validator(mode="after")
    def validate_receipt_invariants(self) -> "SandboxExecutionReceipt":
        _assert_safe_relpath(self.worktree_relpath, "沙箱工作区")
        if self.timed_out and self.exit_code == 0:
            raise ValueError("SandboxExecutionReceipt 逻辑矛盾：timed_out=True 时 exit_code 严禁为 0")
        return self


class TestCaseExecution(BaseModel):
    __test__ = False
    case_id: str
    description: str
    sandbox_receipt_id: str
    observed_exit_code: int
    verbatim_output_substring: str = Field(..., min_length=1)
    expects_nonzero_exit: bool = False
    concrete_input: str
    expected_output: str
    actual_output: str
    passed: bool

    @model_validator(mode="after")
    def enforce_non_blank_substring(self) -> "TestCaseExecution":
        if not self.verbatim_output_substring.strip():
            raise ValueError(f"TestCaseExecution ({self.case_id}) verbatim_output_substring 严禁为空白字符串")
        return self


class MockInspectionResult(BaseModel):
    has_stub_or_empty_impl: bool
    has_hardcoded_mock_return: bool
    has_unimplemented_branch: bool
    evidence: str


class TierTestReport(BaseModel):
    tier: TestTier
    target_entity_id: str
    language: str = Field(
        ...,
        description="单语言目标填规范小写 language_id；跨多语言的 T3_CROSS_MODULE / T5_PROJECT_E2E 填 multi 或逗号排序语言集",
    )
    closure_hash: str
    contract_hash: str
    cache_hit: bool = False
    mock_inspection: MockInspectionResult
    test_cases: list[TestCaseExecution] = Field(..., min_length=1)
    overall_passed: bool
    failure_root_cause: Optional[str] = None

    @model_validator(mode="after")
    def enforce_overall_passed_and_distinct_citations(self) -> "TierTestReport":
        has_mock = (
            self.mock_inspection.has_stub_or_empty_impl
            or self.mock_inspection.has_hardcoded_mock_return
            or self.mock_inspection.has_unimplemented_branch
        )
        all_cases_passed = all(c.passed for c in self.test_cases)
        expected_overall = (not has_mock) and all_cases_passed
        if self.overall_passed != expected_overall:
            raise ValueError(
                f"overall_passed={self.overall_passed} 与实测证据矛盾（has_mock={has_mock}, all_cases_passed={all_cases_passed}）"
            )
        seen_case_ids: set[str] = set()
        seen_by_receipt: dict[str, set[str]] = {}
        for c in self.test_cases:
            if c.case_id in seen_case_ids:
                raise ValueError(f"TierTestReport.test_cases 包含重复的 case_id: {c.case_id!r}")
            seen_case_ids.add(c.case_id)
            if c.passed and ((c.observed_exit_code == 0) == c.expects_nonzero_exit):
                raise ValueError(
                    f"通过用例 ({c.case_id}) 的 observed_exit_code={c.observed_exit_code} 与 expects_nonzero_exit={c.expects_nonzero_exit} 矛盾"
                )
            sub = c.verbatim_output_substring.strip()
            bucket = seen_by_receipt.setdefault(c.sandbox_receipt_id, set())
            if sub in bucket:
                raise ValueError(
                    f"同一回执 ({c.sandbox_receipt_id}) 被多条用例重复引用相同 verbatim_output_substring: {sub!r}"
                )
            bucket.add(sub)
        return self


# ==========================================
# 5. Semantic Judging, Dual-Diff & Patch Contracts
# ==========================================


class SemanticVerdict(str, Enum):
    EQUIVALENT = "EQUIVALENT"
    MISSING = "MISSING"
    REDUNDANT = "REDUNDANT"
    CONFLICT = "CONFLICT"


class SemanticJudgmentItem(BaseModel):
    entity_id: str
    aspect: Literal["semantics", "positive_boundary", "negative_boundary", "signature_equivalence"]
    verdict: SemanticVerdict
    rationale: str

    @model_validator(mode="after")
    def enforce_rationale_for_non_equivalent(self) -> "SemanticJudgmentItem":
        if self.verdict != SemanticVerdict.EQUIVALENT and not self.rationale.strip():
            raise ValueError(f"非 EQUIVALENT 裁决 ({self.entity_id}, {self.aspect}) 必须提供非空 rationale")
        return self


class SemanticJudgmentBatch(BaseModel):
    round_num: int = Field(..., ge=1)
    chunk_id: str = Field("chunk-0")
    judgments: list[SemanticJudgmentItem]

    @model_validator(mode="after")
    def enforce_unique_judgment_pairs(self) -> "SemanticJudgmentBatch":
        seen: set[tuple[str, str]] = set()
        for item in self.judgments:
            key = (item.entity_id, item.aspect)
            if key in seen:
                raise ValueError(f"SemanticJudgmentBatch 包含重复判定二元组: {key}")
            seen.add(key)
        return self


class SchemaFieldDiffItem(BaseModel):
    """Single canonical PRD Schema key-level diff entry."""

    schema_key: str
    module_id: Optional[str] = None
    entity_id: str
    field_name: str
    change_kind: Literal["ADDED", "REMOVED", "MODIFIED", "MATCHED"]
    verdict: SemanticVerdict
    base_value: str
    current_value: str
    requires_semantic_check: bool = False


class SchemaFieldAlignmentStats(BaseModel):
    """Deterministic key-level alignment summary computed across unified PRD Schema."""

    total_keys: int = Field(0, ge=0)
    matched_keys: int = Field(0, ge=0)
    added_keys: int = Field(0, ge=0)
    removed_keys: int = Field(0, ge=0)
    modified_keys: int = Field(0, ge=0)
    field_alignment_percent: float = Field(0.0, ge=0.0, le=100.0)


class DiffItem(BaseModel):
    diff_id: str
    entity_id: str
    aspect: Literal[
        "structure",
        "signature",
        "dependency",
        "semantics",
        "positive_boundary",
        "negative_boundary",
        "evolution_delta",
    ]
    verdict: SemanticVerdict
    expected_spec: str
    actual_spec: str
    rationale: str
    schema_key: Optional[str] = None


class DualDiffReport(BaseModel):
    phase: Literal["pre_v0_refinement", "post_v0_convergence"]
    round_num: int = Field(..., ge=0)
    anchor_version_tag: str
    raw_prompt_banner: Optional[str] = None
    prev_version_tag: str
    current_version_tag: str
    pure_round_tree_hash: Optional[str] = None
    stage_rank: int = Field(0, ge=0, le=7)
    fast_fail_triggered: bool = False
    failed_tier: Optional[TestTier] = None
    failed_entity_ids: list[str] = Field(default_factory=list)
    vertical_diff_vs_anchor: list[DiffItem] = Field(default_factory=list)
    horizontal_diff_vs_prev: list[DiffItem] = Field(default_factory=list)
    progress_fingerprint: str
    is_converged: bool
    stagnation_detected: bool = False
    alignment_score: float = Field(0.0, ge=0.0, le=100.0)
    alignment_threshold: float = Field(100.0, ge=0.0, le=100.0)
    adjacent_steady_state: bool = False
    frozen_entity_ids: list[str] = Field(default_factory=list)
    frozen_module_ids: list[str] = Field(default_factory=list)
    vertical_field_diffs: list[SchemaFieldDiffItem] = Field(default_factory=list)
    horizontal_field_diffs: list[SchemaFieldDiffItem] = Field(default_factory=list)
    field_alignment_stats: Optional[SchemaFieldAlignmentStats] = None

    @model_validator(mode="after")
    def validate_convergence_consistency(self) -> "DualDiffReport":
        if self.is_converged:
            if self.fast_fail_triggered or self.failed_entity_ids:
                raise ValueError("DualDiffReport 逻辑矛盾：存在快败或失败实体时严禁标记 is_converged=True")
            if self.alignment_threshold >= 100.0 and self.vertical_diff_vs_anchor:
                raise ValueError("DualDiffReport 逻辑矛盾：存在快败、失败实体或纵向未解差异时严禁标记 is_converged=True")
            if self.alignment_threshold < 100.0 and self.alignment_score < self.alignment_threshold:
                raise ValueError(
                    f"DualDiffReport 逻辑矛盾：alignment_score ({self.alignment_score}) < alignment_threshold ({self.alignment_threshold}) 时严禁标记 is_converged=True"
                )
        if self.phase == "post_v0_convergence" and self.is_converged and self.stage_rank != 7:
            raise ValueError("post_v0_convergence 态 is_converged=True 必须满足 stage_rank == 7")
        return self


class PatchWorkOrder(BaseModel):
    round_num: int = Field(..., ge=1)
    base_worktree_relpath: str
    base_commit_sha: str = Field(..., min_length=7)
    allowed_write_relpaths: list[str] = Field(default_factory=list)
    allowed_delete_relpaths: list[str] = Field(default_factory=list)
    frozen_entity_ids: list[str]
    failed_test_reports: list[TierTestReport]
    vertical_diffs: list[DiffItem]
    action_items: list[str]
    field_diffs: list[SchemaFieldDiffItem] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_worktree_and_permissions(self) -> "PatchWorkOrder":
        _assert_safe_relpath(self.base_worktree_relpath, "修补基线工作区")
        if not (self.allowed_write_relpaths or self.allowed_delete_relpaths):
            raise ValueError("PatchWorkOrder 的写白名单与删白名单不可同时为空")
        for label, files in (("写白名单", self.allowed_write_relpaths), ("删白名单", self.allowed_delete_relpaths)):
            if len(files) != len(set(files)):
                raise ValueError(f"PatchWorkOrder.{label} 包含重复路径")
            for fp in files:
                _assert_safe_relpath(fp, label)
        overlap = set(self.allowed_write_relpaths) & set(self.allowed_delete_relpaths)
        if overlap:
            raise ValueError(f"PatchWorkOrder 读写与删除白名单严禁重叠: {sorted(overlap)}")
        return self


class PatchCommitReport(BaseModel):
    round_num: int = Field(..., ge=1)
    workspace_relpath: str
    modified_files: list[str] = Field(default_factory=list)
    created_files: list[str] = Field(default_factory=list)
    deleted_files: list[str] = Field(default_factory=list)
    addressed_diff_ids: list[str] = Field(default_factory=list)
    addressed_failed_entity_ids: list[str] = Field(default_factory=list)
    confirmed_no_frozen_entity_touched: bool

    @model_validator(mode="after")
    def enforce_non_empty_and_disjoint_patch(self) -> "PatchCommitReport":
        _assert_safe_relpath(self.workspace_relpath, "工作区")
        if not (self.modified_files or self.created_files or self.deleted_files):
            raise ValueError("PatchCommitReport 严禁空卷提交")
        for label, files in (
            ("修改文件", self.modified_files),
            ("新建文件", self.created_files),
            ("删除文件", self.deleted_files),
        ):
            if len(files) != len(set(files)):
                raise ValueError(f"PatchCommitReport.{label} 包含重复路径")
            for fp in files:
                _assert_safe_relpath(fp, label)
        mod_set, add_set, del_set = set(self.modified_files), set(self.created_files), set(self.deleted_files)
        if (mod_set & add_set) or (mod_set & del_set) or (add_set & del_set):
            raise ValueError("PatchCommitReport 同一文件不得同时出现在 modified/created/deleted 多个列表中")
        return self


# ==========================================
# 6. Final Assembly, Privacy Audit, Publish, Bootstrap & Autopilot
# ==========================================


class MindmapNodeMeta(BaseModel):
    entity_id: str
    parent_entity_id: Optional[str] = None
    node_kind: Literal[
        "project",
        "submodule",
        "module",
        "type_container",
        "function",
        "variable",
        "local_variable",
    ]
    label: str
    language: Optional[str] = None
    file_relpath: Optional[str] = None
    start_line: Optional[int] = Field(None, ge=1)
    end_line: Optional[int] = Field(None, ge=1)
    responsibility_summary: str
    downstream_entity_ids: list[str] = Field(default_factory=list)
    schema_key: Optional[str] = None

    @model_validator(mode="after")
    def validate_optional_line_range(self) -> "MindmapNodeMeta":
        if self.file_relpath is not None:
            _assert_safe_relpath(self.file_relpath, "脑图节点源码")
        if self.start_line is not None and self.end_line is not None and self.end_line < self.start_line:
            raise ValueError(
                f"MindmapNodeMeta ({self.entity_id}) end_line ({self.end_line}) 小于 start_line ({self.start_line})"
            )
        return self


class AnnotationBatchOutput(BaseModel):
    chunk_id: str
    workspace_relpath: str
    annotated_file_relpaths: list[str] = Field(..., min_length=1)
    mindmap_nodes: list[MindmapNodeMeta] = Field(..., min_length=1)

    @model_validator(mode="after")
    def validate_paths(self) -> "AnnotationBatchOutput":
        _assert_safe_relpath(self.workspace_relpath, "工作区")
        if len(self.annotated_file_relpaths) != len(set(self.annotated_file_relpaths)):
            raise ValueError("AnnotationBatchOutput.annotated_file_relpaths 包含重复路径")
        for fp in self.annotated_file_relpaths:
            _assert_safe_relpath(fp, "注释源码")
        return self


class DocsSynthesisOutput(BaseModel):
    workspace_relpath: str
    readme_relpath: Literal["README.md"] = "README.md"
    api_docs_relpath: Literal["API_DOCS.md"] = "API_DOCS.md"
    extra_doc_relpaths: list[str] = Field(default_factory=list)
    project_node_summary: str

    @model_validator(mode="after")
    def validate_workspace(self) -> "DocsSynthesisOutput":
        _assert_safe_relpath(self.workspace_relpath, "工作区")
        if len(self.extra_doc_relpaths) != len(set(self.extra_doc_relpaths)):
            raise ValueError("DocsSynthesisOutput.extra_doc_relpaths 包含重复路径")
        for fp in self.extra_doc_relpaths:
            _assert_safe_relpath(fp, "附加文档")
        return self


class FinalAssemblyOutput(BaseModel):
    workspace_relpath: str
    annotated_file_relpaths: list[str] = Field(..., min_length=1)
    readme_relpath: Literal["README.md"] = "README.md"
    api_docs_relpath: Literal["API_DOCS.md"] = "API_DOCS.md"
    extra_doc_relpaths: list[str] = Field(default_factory=list)
    mindmap_nodes: list[MindmapNodeMeta] = Field(..., min_length=1)

    @model_validator(mode="after")
    def validate_paths(self) -> "FinalAssemblyOutput":
        _assert_safe_relpath(self.workspace_relpath, "工作区")
        if len(self.annotated_file_relpaths) != len(set(self.annotated_file_relpaths)):
            raise ValueError("FinalAssemblyOutput.annotated_file_relpaths 包含重复路径")
        for fp in self.annotated_file_relpaths:
            _assert_safe_relpath(fp, "注释源码")
        if len(self.extra_doc_relpaths) != len(set(self.extra_doc_relpaths)):
            raise ValueError("FinalAssemblyOutput.extra_doc_relpaths 包含重复路径")
        for fp in self.extra_doc_relpaths:
            _assert_safe_relpath(fp, "附加文档")
        return self


class PrivacyViolation(BaseModel):
    category: Literal[
        "secret_credential",
        "local_abs_path",
        "pii_data",
        "private_network",
        "untracked_local_state",
        "unsafe_symlink",
        "disallowed_binary",
    ]
    file_relpath: str
    line_number: Optional[int] = Field(None, ge=1)
    redacted_snippet: str

    @model_validator(mode="after")
    def validate_violation_relpath(self) -> "PrivacyViolation":
        if not (self.file_relpath.startswith("<") and self.file_relpath.endswith(">")):
            _assert_safe_relpath(self.file_relpath, "隐私违规文件")
        return self


class PrivacyScanReport(BaseModel):
    passed: bool
    scanned_files_count: int = Field(..., ge=0)
    violations: list[PrivacyViolation] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_passed_consistency(self) -> "PrivacyScanReport":
        if self.passed and self.violations:
            raise ValueError("PrivacyScanReport 逻辑矛盾：存在 violations 时严禁标记 passed=True")
        return self


class MilestonePublishRecord(BaseModel):
    milestone_id: str
    tag_name: str
    commit_sha: str
    remote_repo_url: str = Field(
        ...,
        description="已剥离标准 URL userinfo/Token 及 SCP 凭据后的安全公开 URL（严禁本地文件 URI 或裸本地/相对路径）",
    )
    tests_passed_count: int = Field(..., ge=0)
    privacy_scan_passed: bool
    pii_and_local_path_scrubbed: bool
    summary: str

    @model_validator(mode="after")
    def validate_sanitized_remote_url(self) -> "MilestonePublishRecord":
        url = self.remote_repo_url.strip()
        if not url:
            raise ValueError("MilestonePublishRecord.remote_repo_url 严禁为空白")
        if "://" in url:
            parsed = urlsplit(url)
            if parsed.scheme not in ("http", "https", "ssh", "git", "local"):
                raise ValueError(f"MilestonePublishRecord.remote_repo_url 禁止协议: {parsed.scheme!r}")
            if parsed.scheme == "local" and url != "local://redacted-bare-repo":
                raise ValueError("MilestonePublishRecord.remote_repo_url local 协议仅允许唯一常量 local://redacted-bare-repo")
            if parsed.scheme in ("http", "https", "git") and "@" in parsed.netloc:
                raise ValueError("MilestonePublishRecord.remote_repo_url 严禁包含 userinfo/Token 凭据")
            if parsed.scheme == "ssh" and "@" in parsed.netloc and ":" in parsed.netloc.split("@", 1)[0]:
                raise ValueError("MilestonePublishRecord.remote_repo_url SSH 地址严禁包含密码/Token 凭据")
            if parsed.query or parsed.fragment:
                raise ValueError("MilestonePublishRecord.remote_repo_url 严禁携带 query 或 fragment 参数（防 query 令牌泄露）")
        else:
            if (
                url.startswith(("/", "~", "./", "../", "."))
                or _is_windows_drive_path(url)
                or "\\" in url
                or ":" not in url
            ):
                raise ValueError("MilestonePublishRecord.remote_repo_url 严禁包含裸本机或相对文件系统路径")
            if "@" in url and ":" in url.split("@", 1)[0]:
                raise ValueError("MilestonePublishRecord.remote_repo_url SCP 风格地址严禁包含密码/Token 凭据")
            host_part, repo_path = url.split(":", 1)
            host_only = host_part.split("@", 1)[1] if "@" in host_part else host_part
            if not host_only or not repo_path.strip():
                raise ValueError("MilestonePublishRecord.remote_repo_url SCP 风格地址缺少合法主机名或仓库路径")
        return self


class BootstrapAuditReport(BaseModel):
    host_skill_version: str
    target_repo_baseline_sha: str
    total_convergence_rounds: int = Field(..., ge=0)
    post_round_1_cache_hits: int = Field(0, ge=0)
    post_round_1_total_checks: int = Field(0, ge=0)
    cache_hit_ratio_after_round_1: float = Field(0.0, ge=0.0, le=1.0)
    hooks_triggered_counts: dict[str, int]
    defects_discovered_and_fixed: list[str]
    final_ast_integrity_verified: bool
    privacy_audit_passed: bool
    mindmap_artifact_relpath: str
    theory_feasibility_verdict: Literal["VALIDATED", "PARTIALLY_VALIDATED", "FAILED"]

    @model_validator(mode="after")
    def validate_audit_consistency(self) -> "BootstrapAuditReport":
        _assert_safe_relpath(self.mindmap_artifact_relpath, "脑图产物")
        if self.post_round_1_cache_hits > self.post_round_1_total_checks:
            raise ValueError("post_round_1_cache_hits 不得大于 post_round_1_total_checks")
        expected = (
            0.0
            if self.post_round_1_total_checks == 0
            else (self.post_round_1_cache_hits / self.post_round_1_total_checks)
        )
        if abs(self.cache_hit_ratio_after_round_1 - expected) > 1e-4:
            raise ValueError(
                f"cache_hit_ratio_after_round_1 ({self.cache_hit_ratio_after_round_1}) 与计数比值 ({expected:.6f}) 不一致"
            )
        if self.theory_feasibility_verdict == "VALIDATED" and not (
            self.final_ast_integrity_verified and self.privacy_audit_passed
        ):
            raise ValueError("仅当 final_ast_integrity_verified 与 privacy_audit_passed 均为 True 时方可裁决 VALIDATED")
        return self


class AutopilotSummary(BaseModel):
    """Summary contract returned by `v0x run` autonomous convergence."""

    session_id: str
    mode: ExecutionMode
    driver_name: str
    final_state: SessionState
    total_steps: int = Field(..., ge=0)
    total_rounds: int = Field(..., ge=0)
    converged: bool
    visual_report_relpath: Optional[str] = None
    mindmap_relpath: Optional[str] = None
    notes: list[str] = Field(default_factory=list)
    alignment_threshold: float = DEFAULT_ALIGNMENT_THRESHOLD
    alignment_score: Optional[float] = None
    archived_tests_relpath: Optional[str] = None

    @model_validator(mode="after")
    def validate_optional_relpaths(self) -> "AutopilotSummary":
        if self.visual_report_relpath is not None:
            _assert_safe_relpath(self.visual_report_relpath, "自治视觉报告路径")
        if self.mindmap_relpath is not None:
            _assert_safe_relpath(self.mindmap_relpath, "自治脑图路径")
        if self.archived_tests_relpath is not None:
            _assert_safe_relpath(self.archived_tests_relpath, "归档测试目录路径")
        return self
