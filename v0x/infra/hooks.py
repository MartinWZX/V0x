"""Deterministic physical guard hooks (Hook 1 implemented in M1; Hooks 2-5 expanded in M2)."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

from v0x.adapters.registry import AdapterRegistry
from v0x.core.schemas import HookExecutionResult


def post_strip_syntax_hook(
    pure_dir: Path,
    source_relpaths: Sequence[str],
    *,
    registry: AdapterRegistry | None = None,
) -> HookExecutionResult:
    """Hook 1: verify >= 1 executable source file and zero-write multi-language syntax validity."""
    resolved_pure = Path(pure_dir).resolve(strict=False)
    reg = registry or AdapterRegistry(resolved_pure)

    if not source_relpaths:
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
