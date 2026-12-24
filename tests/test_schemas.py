"""Deterministic unit tests for v0x.core.schemas."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from v0x.core.schemas import (
    BoundarySpec,
    CrossModuleFlowSpec,
    DualDiffReport,
    EntityFingerprint,
    FreezeLockRecord,
    FunctionSpec,
    HookExecutionResult,
    ModuleFreezeRecord,
    ModuleSpec,
    PRDSpec,
    PrivacyScanReport,
    PrivacyViolation,
    SchemaFieldAlignmentStats,
    SemanticJudgmentBatch,
    SemanticJudgmentItem,
    SemanticVerdict,
    TypeContainerSpec,
    extract_base_symbol_name,
)


def _sample_prd(*, version_tag: str = "v0", source_mode: str = "greenfield", neg: list[str] | None = None) -> PRDSpec:
    return PRDSpec(
        version_tag=version_tag,
        source_mode=source_mode,  # type: ignore[arg-type]
        project_name="demo",
        target_languages=["python"],
        business_goal="Compute sums deterministically",
        boundaries=BoundarySpec(
            positive_boundaries=["Support integer addition"],
            negative_boundaries=["No network access"] if neg is None else neg,
        ),
        modules=[
            ModuleSpec(
                entity_id="app/calc.py",
                file_path="app/calc.py",
                language="python",
                responsibility="Arithmetic functions",
                functions=[
                    FunctionSpec(
                        entity_id="app/calc.py::add",
                        name="add",
                        language="python",
                        signature="def add(a: int, b: int) -> int",
                        responsibility="Add two ints",
                        inputs_contract=["a: int", "b: int"],
                        outputs_contract=["int sum"],
                    )
                ],
            )
        ],
        e2e_acceptance_scenarios=["add(2, 3) returns 5"],
    )


def test_extract_base_symbol_name_iterative_stripping() -> None:
    assert extract_base_symbol_name("mod.py::Calc::val[setter]") == "val"
    assert extract_base_symbol_name("mod.py::Calc::val[deleter]") == "val"
    assert extract_base_symbol_name("mod.py::parse[overload#1]") == "parse"
    assert extract_base_symbol_name("mod.py::parse[overload#2]#3") == "parse"
    assert extract_base_symbol_name("mod.py::parse#2[overload#1]") == "parse"
    assert extract_base_symbol_name("srv.go::(Server).Handle") == "Handle"
    assert extract_base_symbol_name("fmt.rs::(Vec).[Display]fmt") == "fmt"
    assert extract_base_symbol_name("fmt.rs::MyType::[From]from#2") == "from"


def test_module_spec_local_invariants() -> None:
    with pytest.raises(ValidationError):
        ModuleSpec(
            entity_id="a.py",
            file_path="b.py",
            language="python",
            responsibility="Mismatch",
        )

    with pytest.raises(ValidationError):
        ModuleSpec(
            entity_id="a.py",
            file_path="a.py",
            language="python",
            responsibility="Self dep",
            dependencies=["a.py"],
        )

    with pytest.raises(ValidationError):
        ModuleSpec(
            entity_id="a.py",
            file_path="a.py",
            language="python",
            responsibility="Bad func prefix",
            functions=[
                FunctionSpec(
                    entity_id="other.py::fn",
                    name="fn",
                    language="python",
                    signature="def fn()",
                    responsibility="Bad",
                    inputs_contract=[],
                    outputs_contract=[],
                )
            ],
        )


def test_prd_spec_referential_integrity() -> None:
    prd = _sample_prd()
    assert prd.version_tag == "v0"

    # Empty negative_boundaries forbidden for v0, allowed for baseline
    with pytest.raises(ValidationError):
        _sample_prd(version_tag="v0", source_mode="greenfield", neg=[])

    baseline = _sample_prd(version_tag="baseline", source_mode="brownfield", neg=[])
    assert baseline.version_tag == "baseline"

    # CrossModuleFlow adjacent duplicate rejected
    with pytest.raises(ValidationError):
        CrossModuleFlowSpec(
            flow_id="f1",
            name="loop",
            ordered_modules=["a.py", "a.py"],
            input_payload_contract="x",
            expected_output_contract="y",
            inter_module_contracts=["z"],
        )


def test_entity_fingerprint_prefix_invariants() -> None:
    ok_mod = EntityFingerprint(
        entity_id="pkg/mod.py",
        entity_type="module",
        visibility="public",
        language="python",
        file_path="pkg/mod.py",
        start_line=1,
        end_line=10,
        module_preamble_hash="abc",
        self_hash="h1",
        closure_hash="c1",
    )
    assert ok_mod.entity_id == ok_mod.file_path

    # Function entity_id must start with file_path::
    with pytest.raises(ValidationError):
        EntityFingerprint(
            entity_id="other/mod.py::fn",
            entity_type="function",
            visibility="public",
            language="python",
            file_path="pkg/mod.py",
            start_line=1,
            end_line=3,
            module_preamble_hash="abc",
            self_hash="h1",
            closure_hash="c1",
        )

    # Module entity_id must equal file_path
    with pytest.raises(ValidationError):
        EntityFingerprint(
            entity_id="pkg/mod.py::extra",
            entity_type="module",
            visibility="public",
            language="python",
            file_path="pkg/mod.py",
            start_line=1,
            end_line=3,
            module_preamble_hash="abc",
            self_hash="h1",
            closure_hash="c1",
        )


def test_semantic_judgment_batch_and_field_stats() -> None:
    j1 = SemanticJudgmentItem(
        schema_key="modules[calc.py].functions[calc.py::add].responsibility",
        entity_id="calc.py::add",
        aspect="semantics",
        comparison_kind="vertical",
        verdict=SemanticVerdict.EQUIVALENT,
        rationale="Equivalent integer addition phrasing",
    )
    j2 = SemanticJudgmentItem(
        schema_key="business_goal",
        verdict=SemanticVerdict.EQUIVALENT,
        comparison_kind="both",
    )
    batch = SemanticJudgmentBatch(round_num=1, judgments=[j1, j2])
    assert len(batch.judgments) == 2

    # Missing both schema_key and entity_id rejected
    with pytest.raises(ValidationError):
        SemanticJudgmentItem(verdict=SemanticVerdict.EQUIVALENT)

    # Non-EQUIVALENT without rationale rejected
    with pytest.raises(ValidationError):
        SemanticJudgmentItem(schema_key="business_goal", verdict=SemanticVerdict.CONFLICT, rationale="   ")

    # Duplicate key rejected
    with pytest.raises(ValidationError):
        SemanticJudgmentBatch(round_num=1, judgments=[j1, j1])

    stats = SchemaFieldAlignmentStats(
        total_keys=10,
        matched_keys=10,
        semantically_equivalent_keys=3,
        field_alignment_percent=100.0,
    )
    assert stats.semantically_equivalent_keys == 3


def test_freeze_and_privacy_severity_schemas() -> None:
    lock = FreezeLockRecord(
        pure_tree_hash="a" * 64,
        functional_assets_hash="b" * 64,
        source_files=["calc.py"],
        module_ast_hashes={"calc.py": "c" * 64},
        entity_self_hashes={"calc.py::add": "d" * 64},
    )
    assert lock.source_files == ["calc.py"]

    rec = ModuleFreezeRecord(module_id="calc.py", is_frozen=True, consecutive_unchanged_passed_rounds=2, frozen_at_round=2)
    assert rec.is_frozen is True

    warn_v = PrivacyViolation(
        category="pii_data",
        severity="warning",
        file_relpath="tests/test_demo.py",
        line_number=3,
        redacted_snippet="test...<REDACTED>...ocal",
    )
    warn_rep = PrivacyScanReport(passed=True, scanned_files_count=1, violations=[warn_v])
    assert warn_rep.warnings_count == 1 and warn_rep.errors_count == 0

    err_v = PrivacyViolation(
        category="local_abs_path",
        severity="error",
        file_relpath="README.md",
        line_number=1,
        redacted_snippet="/hom...<REDACTED>...user",
    )
    with pytest.raises(ValidationError):
        PrivacyScanReport(passed=True, scanned_files_count=1, violations=[err_v])

    with pytest.raises(ValidationError):
        HookExecutionResult(hook_name="Hook1", passed=True, message="bad", blocked_items=["x"])

    with pytest.raises(ValidationError):
        DualDiffReport(
            phase="post_v0_convergence",
            round_num=1,
            anchor_version_tag="v0",
            prev_version_tag="v0",
            current_version_tag="v1",
            stage_rank=5,
            progress_fingerprint="fp",
            is_converged=True,
        )

    assert TypeContainerSpec(
        entity_id="a.py::Foo",
        name="Foo",
        kind="class",
        language="python",
        responsibility="demo",
    ).name == "Foo"


def test_version_fallback_without_dist_info(monkeypatch: pytest.MonkeyPatch) -> None:
    from importlib import metadata
    import v0x

    def _raise(_name: str) -> str:
        raise metadata.PackageNotFoundError("v0x")

    monkeypatch.setattr(metadata, "version", _raise)
    assert v0x._resolve_version() == "0.2.0"
