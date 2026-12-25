---
name: v0x
description: >-
  Skill-First deterministic engineering workflow backed by 7 atomic `v0x` CLI tools.
  Use explicitly via `/v0x` (Antigravity, Claude Code, Cursor) or `$v0x` (Codex), or
  implicitly when building a project from 0 to 1, taking over/refactoring an existing
  codebase, running pure-code blind audits (with 1-hop interface contracts), verifying
  runtime/E2E baselines, enforcing zero-logic-drift AST freeze checks, or gating releases
  for privacy leaks.
argument-hint: "[可选：需求描述或改造目标]"
---

# V0x Skill-First Workflow

V0x separates **reasoning & orchestration** (this host agent + fresh isolated sub-agents) from **deterministic physical enforcement** (7 zero-LLM `v0x` CLI commands: `strip`, `slice`, `sandbox`, `prd`, `freeze`, `privacy`, `setup`).

## 0. Zero-Friction `/v0x` (`$v0x`) Takeover & Automatic Entry Routing

Once the user invokes `/v0x` (or `/v0x <提示词>`, `$v0x [提示词]` in Codex), **the host agent immediately owns the entire workflow** — the user does NOT need to pass flags or threshold parameters up front.

1. **CLI Auto-Bootstrap (for users who installed only the Skill via `npx skills add`)**:
   - Check `command -v v0x`. If missing on `PATH`, install automatically in one step via:
     ```bash
     uv tool install --force git+https://github.com/MartinWZX/V0x.git
     ```
     (or run transiently via `uvx --from git+https://github.com/MartinWZX/V0x.git v0x ...`).
2. **Auto-Detect Workspace State Immediately**:
   ```bash
   v0x strip --project-root . --detect-only --json
   ```
   Inspect `recommended_entry`, `source_files_count`, `doc_files`, and whether the user provided prompt text (`$ARGUMENTS`) after `/v0x`:
   - **Branch A — Empty Folder / No Executable Code (`source_files_count == 0`, Entry A `greenfield`)**:
     - If user passed prompt text after `/v0x`: treat it directly as the initial requirement draft.
     - If bare `/v0x` with no prompt: read any draft docs in `doc_files` (e.g., `PRD.md`); if truly empty, ask the user in 1 concise sentence what they want to build.
     - Immediately enter **Stage 1 Grill-me** (asking structured options + 1 `(Recommended)` option per question — **including alignment threshold $\theta$** and requirement boundaries) → lock `PRD V0x` (read-only HTML confirmation) → enter **0→1 build (`pure-baseline` worktree) → Stage 2 convergence (`V1..VN`) → Stage 3 freeze, full docs & traceability mindmap**.
   - **Branch B1 — Existing Project + Bare `/v0x` (`source_files_count >= 1`, no prompt after `/v0x`, Entry B Takeover)**:
     - Run Phase 0 runtime check + `pure-baseline` worktree pure-code strip → **fresh blind Agent 3** reverse-engineers `.v0x/prd_baseline.json` from existing pure code → enter **Stage 1 Grill-me** (**including alignment threshold $\theta$**, confirming real intent, edge cases, redundant code pruning & negative boundaries) → lock `PRD V0x` (read-only HTML) → Stage 2 → Stage 3.
   - **Branch B2 — Existing Project + `/v0x <提示词>` (`source_files_count >= 1`, with prompt after `/v0x`, Entry B Reverse + Prompt Fusion)**:
     - **First**, run Phase 0 runtime check + `pure-baseline` worktree pure-code strip → **fresh blind Agent 3** objectively reverse-engineers `.v0x/prd_baseline.json` purely from existing code (do NOT leak the user's new prompt into Agent 3).
     - **Second**, fuse `.v0x/prd_baseline.json` (existing code truth) **with** the user's `<提示词>` (desired additions, changes, refactorings, or removals), identify deltas/conflicts/integration boundaries, and enter **Stage 1 Grill-me** (**including alignment threshold $\theta$**) → lock fused `PRD V0x` (read-only HTML) → Stage 2 → Stage 3.
   - *Optional opt-in shortcut*: Only if the user explicitly asks for a lightweight read-only audit without code convergence (e.g., `/v0x audit` or "只做轻量体检不收敛"), run Phase 0 runtime check → targeted 1-hop pure-code blind review → `v0x privacy` gate.

> **Integrated Grill-me Threshold Rule**: Do NOT ask users to memorize `--theta` flags. Fold alignment threshold $\theta$ directly into the Grill-me questions (unless the user already stated one in their prompt), recommending `95%–98%` (default `98.0%`), alongside `97%–99%` (default `99.0%`, strict) and `100%` (zero-diff strict). Auxiliary defaults: `max_rounds = 6`, `freeze_consecutive_rounds = 2`.

## 1. Step-by-Step Reference Manuals (Load On Demand)

1. Existing repo runtime baseline (**mandatory first step for Entry B `brownfield` / `audit`**):
   [phase0_runtime_check.md](./references/phase0_runtime_check.md)
2. Stage 1 — Dual-entry reverse/fusion, integrated Grill-me (incl. $\theta$), `PRD V0x` lock & read-only HTML confirmation:
   [stage1_v0_clarify.md](./references/stage1_v0_clarify.md)
3. Stage 2 — Worktree-anchored pure-code purification, 5-tier tests, module freeze, blind `PRD Vn`, key-level Dual-Diff & convergence:
   [stage2_converge_loop.md](./references/stage2_converge_loop.md)
4. Stage 3 — AST freeze lock + three-set sync, docs hydration, Hook 4 verification, Hook 5 privacy gate & traceability mindmap:
   [stage3_freeze_hydrate.md](./references/stage3_freeze_hydrate.md)
5. Sub-agent isolation matrix (roles 1–6, whitelists & blind spots):
   [subagent_contracts.md](./references/subagent_contracts.md)

## 2. Atomic CLI Quick Reference (7 Top-Level Commands)

All commands support `--json` and exit non-zero (`1`) on validation, syntax, stub, freeze, test, drift, or privacy errors:

| Command | Purpose |
| :--- | :--- |
| `v0x strip` | Auto-detect entry & draft docs (`--detect-only`), strip comments/docs/inline tests (`--worktree`, `--sync-worktree`, `--commit-message`, `--prune-dead`, `--fail-on-stubs`), archive legacy tests (`--archive-tests-dir`), Hook 1 syntax gate |
| `v0x slice` | Extract module-level pure code + 1-hop contracts; with `--since <ref>` tracks added/modified/deleted modules and auto-branches small-repo full analysis vs large-repo diff+1-hop hybrid |
| `v0x sandbox` | Run tests in external OS-temp sandbox (`--profile isolated\|live-e2e`, `--strict-tests` anti-fabrication gate, `--target-symbol`, `--cleanup`) |
| `v0x prd schema\|validate\|merge\|diff\|mindmap` | Unified PRD Schema v1.0, validation, incremental module `merge`, key-level Dual-Diff + `--judge-slice-out`/`--judgments` semantic reconciliation + HTML, read-only HTML blueprint & traceability mindmap |
| `v0x freeze check-modules\|lock\|verify` | Hook 3 frozen-module immutability guard (`--verify-only`) + 2-round freeze tracking, Stage-3 `lock --sync-to` three-set sync, Hook 4 canonical AST zero-logic-drift verification |
| `v0x privacy` | Hook 5 privacy, credential, and absolute-path scanner (`tests/` synthetic fixtures = `warning` unless `--strict-all`) |
| `v0x setup` | Install/uninstall this Skill (`/v0x` & `$v0x`) + optional `--install-cli` for Antigravity, Claude Code, Cursor, and Codex |

## 3. Non-Negotiable Architecture Invariants

- **Worktree-anchored pure baseline**: All Stage 2 additions and pruning operate directly on the isolated pure-code Git worktree (`.v0x/worktrees/cli/pure-baseline`), re-stripped in-place and committed every round — never edited on top of stale comments/docs.
- **Fresh isolated sub-agents only**: Never reuse a contaminated sub-agent conversation across roles or rounds. Use the host's native sub-agent tool with minimal whitelisted inputs.
- **Strict blind isolation**: Pass ONLY stripped pure code (`v0x slice --with-1hop`) and `v0x prd schema` to Agent 3 — never comments, docs, tests, history, user's new change prompt, `PRD V0x`, or `PRD V(n-1)`.
- **CLI for Stage 1 Grill-me clarification; Unified Single Read-Only HTML for all visual reviews**: Stage 1 Q&A (including $\theta$ and boundaries) happens in CLI; throughout Stage 1 (`PRD V0x` confirmation), Stage 2 (every round's key-level Dual-Diff accumulated with in-HTML round switching), and Stage 3 (full-chain traceability mindmap), **always write to the same single HTML file `.v0x/v0x_report.html`**.
- **Protect mature docs**: In Entry B (`brownfield`) Stage 3, preserve rich existing human-written docs and update only sections drifted from locked verified code.
