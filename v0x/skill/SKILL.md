---
name: v0x
description: >-
  Skill-First deterministic engineering workflow backed by 7 atomic `v0x` CLI tools.
  Use when building a project from 0 to 1, taking over or refactoring an existing codebase,
  running pure-code blind audits (with 1-hop interface contracts), verifying runtime/E2E
  baselines, enforcing zero-logic-drift AST freeze checks, or gating releases for privacy leaks.
---

# V0x Skill-First Workflow

V0x separates **reasoning & orchestration** (this host agent + fresh isolated sub-agents) from **deterministic physical enforcement** (7 zero-LLM `v0x` CLI commands: `strip`, `slice`, `sandbox`, `prd`, `freeze`, `privacy`, `setup`).

## 1. Hyperparameters & Mode Routing

Before starting a full convergence loop (unless the user already specified them), confirm:
- **Mode**:
  - **`audit` (Lightweight — recommended for mature existing repos)**: Phase 0 live runtime baseline check → targeted module pure-code blind audit (with 1-hop contracts) → `v0x privacy` gate → regression test pass.
  - **`brownfield` (Deep takeover / large refactor)**: Phase 0 → Entry B pure-code reverse `PRD baseline` → interactive clarification to lock `PRD v0` → Stage 2 convergence loop → Stage 3 AST freeze & targeted doc sync.
  - **`greenfield` (0→1 build)**: Entry A interactive clarification to lock `PRD v0` (with read-only HTML blueprint) → Stage 2 convergence loop → Stage 3 AST freeze & full docs hydration.
- **Thresholds** (for `brownfield` / `greenfield`):
  - `alignment_threshold` ($\theta$): default `95%–98%` (or `100%` strict)
  - `max_rounds`: default `6`
  - `freeze_consecutive_rounds`: default `2`

## 2. Step-by-Step Reference Manuals (Load On Demand)

1. Existing repo runtime baseline (**mandatory first step for `audit` and `brownfield`**):
   [phase0_runtime_check.md](./references/phase0_runtime_check.md)
2. Stage 1 — Dual-entry requirement clarification & `PRD v0` lock:
   [stage1_v0_clarify.md](./references/stage1_v0_clarify.md)
3. Stage 2 — Module-level pure-code audit, 3-window 5-tier tests, key-level diff & convergence:
   [stage2_converge_loop.md](./references/stage2_converge_loop.md)
4. Stage 3 — AST freeze lock, docs hydration, Hook 4 verification & Hook 5 privacy gate:
   [stage3_freeze_hydrate.md](./references/stage3_freeze_hydrate.md)
5. Sub-agent isolation matrix (roles 1–6, whitelists & blind spots):
   [subagent_contracts.md](./references/subagent_contracts.md)

## 3. Atomic CLI Quick Reference

All commands support `--json` and exit non-zero (`1`) on validation, test, drift, or privacy errors:

| Command | Purpose |
| :--- | :--- |
| `v0x strip` | Strip comments/docs into pure code (keeps runtime configs), optionally archive tests (`--archive-tests-dir`), run Hook 1 syntax gate |
| `v0x slice` | Extract compact module-level pure code + 1-hop interface contracts (`--modules`, `--since`, `--all`, `--output-file`) |
| `v0x sandbox` | Run tests in external OS-temp sandbox (`--profile isolated` or `--profile live-e2e` with fresh venv & host proxy/CLI) |
| `v0x prd schema\|validate\|diff\|mindmap` | Unified PRD Schema v1.0, validation, key-level dual diff + HTML, read-only HTML blueprint/traceability map |
| `v0x freeze check-modules\|lock\|verify` | Two-round module stability freeze + Hook 4 canonical AST zero-logic-drift lock/verify |
| `v0x privacy` | Hook 3/5 privacy, credential, and absolute-path scanner (`tests/` synthetic fixtures = `warning` unless `--strict-all`) |
| `v0x setup` | Install/uninstall this Skill for Antigravity, Claude Code, Cursor, and Codex |

## 4. Non-Negotiable Isolation Invariants

- **Fresh sub-agents only**: Never reuse a contaminated sub-agent conversation across roles or rounds. Use the host's native sub-agent tool (e.g., `invoke_subagent`, `Task`/`Agent`) with minimal whitelisted inputs.
- **No blind-review leaks**: When invoking blind reverse-engineering or pure-code audit sub-agents, pass ONLY stripped pure code and `v0x slice --with-1hop` bundles — never comments, original READMEs, history, or `PRD v0`.
- **Runtime baseline before static purity**: Never rely purely on static code stripping for existing projects. Always execute Phase 0 (`--profile live-e2e`) so missing dependencies (e.g., optional extras), deprecated external models/APIs, and permission bugs surface immediately.
- **Protect mature docs**: In `audit` / `brownfield` Stage 3, update only outdated sections rather than overwriting rich human-written READMEs.
