"""Deterministic physical guard hooks wired into V0x v0.2.0 atomic CLI commands."""

from __future__ import annotations

from pathlib import Path
import tempfile
from typing import Mapping, Sequence

from v0x.adapters.registry import AdapterRegistry
from v0x.core.schemas import (
    FreezeLockRecord,
    HookExecutionResult,
    ModuleFreezeRecord,
)
from v0x.infra.ast_indexer import ASTIndex, index_repository_ast
from v0x.infra.code_stripper import strip_workspace_to_pure


# ==========================================
# Hook 1: post_strip_syntax_hook
# ==========================================


def post_strip_syntax_hook(
    pure_dir: Path,
    source_relpaths: Sequence[str],
    *,
    registry: AdapterRegistry | None = None,
    allow_empty: bool = False,
) -> HookExecutionResult:
    """Hook 1: verify executable source set and zero-write multi-language syntax validity."""
    resolved_pure = Path(pure_dir).resolve(strict=False)
    reg = registry or AdapterRegistry(resolved_pure)

    if not source_relpaths:
        if allow_empty:
            return HookExecutionResult(
                hook_name="Hook1:post_strip_syntax",
                passed=True,
                message="Empty greenfield pure baseline initialized (--allow-empty).",
                blocked_items=[],
            )
        return HookExecutionResult(
            hook_name="Hook1:post_strip_syntax",
            passed=False,
            message="Stripped pure workspace contains zero recognized executable source files.",
            blocked_items=["EMPTY_PURE_SOURCE_SET"],
        )

    grouped: dict[str, list[str]] = {}
    for rel in sorted(source_relpaths):
        fp = resolved_pure / rel
        raw = fp.read_bytes() if fp.is_file() else b""
        adapter = reg.resolve_for_file(rel, raw)
        if adapter is None:
            continue
        grouped.setdefault(adapter.language_id, []).append(rel)

    if not grouped:
        return HookExecutionResult(
            hook_name="Hook1:post_strip_syntax",
            passed=False,
            message="No source files matched a registered LanguageAdapter.",
            blocked_items=["UNRECOGNIZED_SOURCE_FILES"],
        )

    all_errors: list[str] = []
    for lang_id, rels in sorted(grouped.items()):
        adapter = reg.get_by_language(lang_id)
        if adapter is None:
            continue
        res = adapter.check_syntax(resolved_pure, rels)
        if not res.passed:
            all_errors.extend(res.errors)

    if all_errors:
        return HookExecutionResult(
            hook_name="Hook1:post_strip_syntax",
            passed=False,
            message=f"Syntax check failed with {len(all_errors)} error(s) in pure workspace.",
            blocked_items=all_errors,
        )

    return HookExecutionResult(
        hook_name="Hook1:post_strip_syntax",
        passed=True,
        message=f"Syntax check passed across {len(source_relpaths)} stripped source file(s).",
        blocked_items=[],
    )


# ==========================================
# Hook 3: verify_frozen_modules_hook
# ==========================================


def verify_frozen_modules_hook(
    ast_idx: ASTIndex,
    prev_records: Mapping[str, ModuleFreezeRecord],
    *,
    force_unfreeze: Sequence[str] = (),
) -> HookExecutionResult:
    """Hook 3: physically block any AST mutation or deletion of already-frozen modules."""
    exempt = {m.strip().replace("\\", "/") for m in force_unfreeze if m.strip()}
    blocked: list[str] = []
    checked = 0

    for mid, rec in sorted(prev_records.items()):
        if not rec.is_frozen or mid in exempt:
            continue
        checked += 1
        cur_hash = ast_idx.module_ast_hashes.get(mid)
        if cur_hash is None:
            blocked.append(f"FROZEN_MODULE_DELETED: {mid}")
        elif rec.last_ast_hash and cur_hash != rec.last_ast_hash:
            blocked.append(f"FROZEN_MODULE_MUTATED: {mid}")

    if blocked:
        return HookExecutionResult(
            hook_name="Hook3:frozen_module_guard",
            passed=False,
            message=f"Frozen module integrity check failed with {len(blocked)} violation(s).",
            blocked_items=blocked,
        )

    return HookExecutionResult(
        hook_name="Hook3:frozen_module_guard",
        passed=True,
        message=f"Verified {checked} frozen module(s) unchanged.",
        blocked_items=[],
    )


# ==========================================
# Hook 4: verify_freeze_lock_hook
# ==========================================


def verify_freeze_lock_hook(
    target_dir: Path,
    lock: FreezeLockRecord,
    *,
    registry: AdapterRegistry | None = None,
) -> HookExecutionResult:
    """Hook 4: re-strip target_dir and verify zero executable AST or static-asset drift vs lock."""
    resolved_target = Path(target_dir).resolve(strict=False)
    reg = registry or AdapterRegistry(resolved_target)
    drift_items: list[str] = []

    with tempfile.TemporaryDirectory(prefix="v0x-freeze-verify-") as tmp_str:
        restrip_dir = Path(tmp_str) / "pure"
        re_strip = strip_workspace_to_pure(
            resolved_target,
            restrip_dir,
            registry=reg,
            extra_static_assets=tuple(lock.required_static_assets),
        )
        if re_strip.functional_assets_hash != lock.functional_assets_hash:
            drift_items.append(
                f"FUNCTIONAL_ASSETS_HASH_DRIFTED: expected {lock.functional_assets_hash}, got {re_strip.functional_assets_hash}"
            )
        if set(re_strip.source_files) != set(lock.source_files):
            added = sorted(set(re_strip.source_files) - set(lock.source_files))
            removed = sorted(set(lock.source_files) - set(re_strip.source_files))
            drift_items.append(f"SOURCE_SET_DRIFTED: added={added}, removed={removed}")
        else:
            re_ast = index_repository_ast(restrip_dir, registry=reg, explicit_files=re_strip.source_files)
            for mod, expected_hash in sorted(lock.module_ast_hashes.items()):
                actual_hash = re_ast.module_ast_hashes.get(mod)
                if actual_hash != expected_hash:
                    drift_items.append(f"MODULE_AST_DRIFTED: {mod}")
            cur_entities = {eid: ent.self_hash for eid, ent in re_ast.entities.items()}
            for eid in sorted(set(lock.entity_self_hashes) - set(cur_entities)):
                drift_items.append(f"ENTITY_REMOVED: {eid}")
            for eid in sorted(set(cur_entities) - set(lock.entity_self_hashes)):
                drift_items.append(f"ENTITY_ADDED: {eid}")
            for eid, expected_sh in sorted(lock.entity_self_hashes.items()):
                if eid in cur_entities and cur_entities[eid] != expected_sh:
                    drift_items.append(f"ENTITY_LOGIC_DRIFTED: {eid}")

    if drift_items:
        return HookExecutionResult(
            hook_name="Hook4:freeze_verify",
            passed=False,
            message=f"AST freeze verification failed with {len(drift_items)} drift item(s).",
            blocked_items=drift_items,
        )

    return HookExecutionResult(
        hook_name="Hook4:freeze_verify",
        passed=True,
        message=f"Verified zero logic or asset drift across {len(lock.source_files)} source file(s).",
        blocked_items=[],
    )
