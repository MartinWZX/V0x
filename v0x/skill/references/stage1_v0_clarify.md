# Stage 1: Dual-Entry Clarification, Prompt Fusion, Integrated Grill-me & `PRD V0x` Lock

All PRD artifacts must conform to the unified canonical JSON Schema exported by:
```bash
v0x prd schema --output .v0x/prd_schema.json --json
```

## Integrated CLI Grill-me Protocol (Shared by Entry A & Entry B)

Act as **Agent 1 (Requirement Clarifier)** in CLI using structured multiple-choice questions (use the host's interactive question tool such as `ask_question` / `AskUserQuestion` when available, or numbered CLI choices):
- **Every question MUST provide explicit options and ONE `(Recommended)` option** for the user to confirm.
- **Fold Alignment Threshold $\theta$ naturally into Grill-me** (unless the user already specified one in their prompt):
  - `(Recommended) 95%–98%（默认 98.0%，兼顾严格对齐与收敛效率）`
  - `97%–99%（默认 99.0%，高严格度工程对齐）`
  - `100%（零差异绝对对齐）`
- Clarify all ambiguous requirements, data/error/retry/concurrency semantics, conflicts, and explicit **negative boundaries** (what must NOT be built or changed).
- Repeat Grill-me rounds only as needed until zero critical blind spots remain.

---

## Entry A: Empty Folder / 0 → 1 New Project (`source_files_count == 0`)

1. Gather initial input:
   - If the user invoked `/v0x <提示词>`, use `<提示词>` directly as the initial requirement input.
   - If bare `/v0x` was invoked with no prompt, inspect any draft docs listed in `doc_files` (from `v0x strip --detect-only`); if completely empty, ask the user in 1 brief sentence what they want to build.
2. Run the **Integrated CLI Grill-me Protocol** above (confirming $\theta$, scope, edge cases, and positive/negative boundaries).
3. Produce `.v0x/prd_v0.json` conforming to `.v0x/prd_schema.json` (`version_tag: "V0x"`, `source_mode: "greenfield"`, non-empty `boundaries.negative_boundaries`).

---

## Entry B: Existing Codebase (`source_files_count >= 1`) — Bare `/v0x` vs `/v0x <提示词>`

1. Complete [phase0_runtime_check.md](./phase0_runtime_check.md) first so `.v0x/pure` and the isolated `.v0x/worktrees/cli/pure-baseline` worktree are initialized and runtime-verified.
2. Inspect the pure module graph without dumping full source:
   ```bash
   v0x slice --pure-dir .v0x/pure --json
   ```
3. **Reverse-engineer the objective baseline PRD FIRST** in **fresh blind Agent 3 (Reverse Analyst)** context(s) — **STRICTLY DO NOT pass the user's new prompt into Agent 3** so `.v0x/prd_baseline.json` reflects 100% objective truth of what existing code currently does:
   - Small repo: `v0x slice --pure-dir .v0x/pure --all --with-1hop --output-file .v0x/slice_baseline.json --json` → single fresh Agent 3 outputs `.v0x/prd_baseline.json` (`version_tag: "baseline"`, `source_mode: "reverse_engineered"`).
   - Large repo: slice logical module groups (`--modules <mod_a,mod_b> --with-1hop --output-file .v0x/slice_grpK.json`), spawn one fresh Agent 3 per group, and merge deterministically:
     ```bash
     v0x prd merge \
       --base .v0x/prd_grp1.json \
       --patch .v0x/prd_grp2.json \
       --version-tag baseline \
       --source-mode reverse_engineered \
       --output .v0x/prd_baseline.json \
       --json
     ```
4. **Branch by whether the user supplied prompt text after `/v0x`**:
   - **Sub-Case B1 — Bare `/v0x` (no prompt provided)**:
     - Feed `.v0x/prd_baseline.json` directly into **Agent 1's Integrated CLI Grill-me Protocol** to confirm $\theta$, real business intent, suspected redundant/dead behaviors to prune, and explicit `negative_boundaries`.
   - **Sub-Case B2 — `/v0x <提示词>` (prompt provided on existing project)**:
     - **Fuse** `.v0x/prd_baseline.json` (existing capabilities & module contracts) **with** the user's `<提示词>` (new features, refactorings, bug fixes, or removals).
     - Explicitly map which existing modules stay intact, which modules expand/change, which obsolete modules should be pruned, and where the new prompt conflicts with current code behavior.
     - Run **Agent 1's Integrated CLI Grill-me Protocol** on the fused specification (confirming $\theta$, resolving any conflicts/ambiguities between existing behavior and new prompt, and locking positive/negative boundaries).
5. Output the locked target `.v0x/prd_v0.json` (`version_tag: "V0x"`, `source_mode: "brownfield"`, non-empty `boundaries.negative_boundaries`).

---

## Dual-Entry Convergence: Read-Only HTML Confirmation & Initial V1 Launch

1. Validate `.v0x/prd_v0.json` deterministically (must exit `0`):
   ```bash
   v0x prd validate .v0x/prd_v0.json --json
   ```
2. Render/update the unified single-HTML workbench with the read-only blueprint of `PRD V0x`:
   ```bash
   v0x prd mindmap --v0 .v0x/prd_v0.json --html-out .v0x/v0x_report.html --json
   ```
3. Present `.v0x/v0x_report.html` to the user and **obtain explicit confirmation** before starting Stage 2 coding.
4. Prepare the isolated `pure-baseline` worktree and launch initial V1 development:
   - For **Entry A (`greenfield`)**: initialize the empty pure-baseline worktree first:
     ```bash
     v0x strip --project-root . --output-dir .v0x/pure --worktree --allow-empty \
       --commit-message "chore(v0x): pure-baseline r0" --json
     ```
   - Spawn a **fresh isolated Agent 2 (Builder)** to implement initial V1 code (or Entry B delta) directly inside `.v0x/worktrees/cli/pure-baseline` based on `.v0x/prd_v0.json`, then enter [stage2_converge_loop.md](./stage2_converge_loop.md).
