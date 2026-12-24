"""Language-agnostic strongly typed schemas and validators for V0x v0.2.0 deterministic toolkit."""

from __future__ import annotations

from enum import Enum
import hashlib
import json
import re
from typing import Any, Literal, Optional
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, model_validator

ExecutionMode = Literal["audit", "greenfield", "brownfield", "self_bootstrap"]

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
# 1. Unified PRD Schema (shared by v0 and vn)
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
        description="符合规范化消歧与跨文件接收者语法的全局唯一键",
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
    positive_boundaries: list[str] = Field(..., min_length=1, description="必须实现的核心功能与约束（正向边界）")
    negative_boundaries: list[str] = Field(
        default_factory=list,
        description="严禁实现的功能与过度设计（所有非逆向态 draft/v0 必填 >= 1 条非空项）",
    )

    @model_validator(mode="after")
    def validate_non_blank_boundaries(self) -> "BoundarySpec":
        _assert_non_blank_items(self.positive_boundaries, "BoundarySpec.positive_boundaries")
        _assert_non_blank_items(self.negative_boundaries, "BoundarySpec.negative_boundaries")
        return self


class PRDSpec(BaseModel):
    schema_version: str = Field("1.0")
    version_tag: str = Field(..., description="版本标签：draft-k / baseline / v0 / v{n}")
    source_mode: Literal["greenfield", "brownfield", "reverse_engineered", "self_bootstrap"]
    project_name: str
    target_languages: list[str] = Field(..., min_length=1, description="小写规范语言标识列表")
    business_goal: str = Field(..., description="一句话核心业务目标")
    boundaries: BoundarySpec
    modules: list[ModuleSpec] = Field(..., min_length=1, description="可执行源码模块列表")
    required_static_assets: list[str] = Field(
        default_factory=list,
        description="运行期必需的非源码功能静态资产 POSIX 相对路径",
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
            raise ValueError("所有需求草案（draft-*）与黄金基准 v0 必须包含至少 1 条明确的 negative_boundaries")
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
                    raise ValueError(f"模块 ({mod.entity_id}) dependencies 引用了非仓库模块: {dep}")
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
# 2. Hyperparameters, Hooks, Freezing & Session Manifest
# ==========================================


class SessionHyperparams(BaseModel):
    """Configurable session hyperparameters."""

    alignment_threshold: float = Field(DEFAULT_ALIGNMENT_THRESHOLD, ge=0.0, le=100.0)
    max_rounds: int = Field(6, ge=1, le=50)
    stagnation_limit: int = Field(2, ge=1, le=20)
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


class FreezeLockRecord(BaseModel):
    """Deterministic Stage-3 AST and asset lock snapshot used by Hook 4 (`v0x freeze verify`)."""

    pure_tree_hash: str = Field(..., min_length=1)
    functional_assets_hash: str = Field("", description="Hash of runtime static assets & contract files")
    source_files: list[str] = Field(default_factory=list)
    required_static_assets: list[str] = Field(default_factory=list)
    module_ast_hashes: dict[str, str] = Field(default_factory=dict)
    entity_self_hashes: dict[str, str] = Field(default_factory=dict)


class SessionManifest(BaseModel):
    """Lightweight JSON session metadata replacing the legacy SQLite state ledger."""

    session_id: str
    mode: ExecutionMode = "audit"
    round_num: int = Field(0, ge=0)
    hyperparams: SessionHyperparams = Field(default_factory=SessionHyperparams)
    frozen_module_ids: list[str] = Field(default_factory=list)
    prd_v0_path: Optional[str] = None
    prd_latest_path: Optional[str] = None
    freeze_lock_path: Optional[str] = None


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


class ClarifyingQuestion(BaseModel):
    question_id: str
    target_entity_id: Optional[str] = None
    category: Literal["trigger", "failure_retry", "concurrency", "boundary", "data_contract", "negative_scope"]
    question: str
    why_it_matters: str
    suggested_options: list[str] = Field(default_factory=list)
    recommended_option: Optional[str] = Field(None, description="本轮反问唯一推荐建议")


# ==========================================
# 3. AST Fingerprints, Sandbox Receipts & Tiered Tests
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
    owner_type_id: Optional[str] = None
    owner_type_fields_hash: str = ""
    referenced_owner_fields: list[str] = Field(default_factory=list)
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
    language: str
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
# 4. Semantic Judging, Dual-Diff & Patch Work Order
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
                raise ValueError("DualDiffReport 逻辑矛盾：存在纵向未解差异时严禁标记 is_converged=True")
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


# ==========================================
# 5. Mindmap Visualization, Privacy Audit & Publish Record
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
    severity: Literal["error", "warning"] = "error"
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
    errors_count: int = Field(0, ge=0)
    warnings_count: int = Field(0, ge=0)
    violations: list[PrivacyViolation] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_passed_consistency(self) -> "PrivacyScanReport":
        actual_errors = sum(1 for v in self.violations if v.severity == "error")
        actual_warnings = sum(1 for v in self.violations if v.severity == "warning")
        if self.errors_count == 0 and actual_errors > 0:
            self.errors_count = actual_errors
        if self.warnings_count == 0 and actual_warnings > 0:
            self.warnings_count = actual_warnings
        if self.passed and actual_errors > 0:
            raise ValueError("PrivacyScanReport 逻辑矛盾：存在 error 级 violations 时严禁标记 passed=True")
        return self


class MilestonePublishRecord(BaseModel):
    milestone_id: str
    tag_name: str
    commit_sha: str
    remote_repo_url: str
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
