# Stage 2: Pure-Code Purification, 5-Tier Testing & Convergence Loop (`V1 → V2 → ... → VN`)

> Invariants: All edits happen directly inside the isolated pure-code Git worktree (`.v0x/worktrees/cli/pure-baseline`); all comparisons and reviews are presented in read-only HTML; every purification, test, reverse-engineering, judgment, and patch step runs in a **fresh isolated context window**.

## 1. Mandatory Pure-Code Purification & Worktree Snapshot (Every Round)

Strip any comments, docstrings, docs, caches, test files, dead private code, and block stub/placeholder implementations in-place on `.v0x/worktrees/cli/pure-baseline`, refresh `.v0x/pure`, and commit Round `N`:

```bash
v0x strip \
  --project-root .v0x/worktrees/cli/pure-baseline \
  --output-dir .v0x/pure \
  --sync-worktree \
  --prune-dead \
  --detect-stubs \
  --fail-on-stubs \
  --commit-message "chore(v0x): pure-baseline round-<N>" \
  --json
```
- If `stub_gate_failed == true` (exit `1`), fix every entity in `detected_stubs` inside `.v0x/worktrees/cli/pure-baseline` before proceeding.

## 2. Hook 3 Frozen-Module Guard, 5-Tier Tests & Module Freeze Update

1. **Verify no previously frozen module was mutated** (Round ≥ 2):
   ```bash
   v0x freeze check-modules \
     --pure-dir .v0x/pure \
     --state-file .v0x/freeze_state.json \
     --verify-only \
     --json
   ```
   Exits `1` immediately if any frozen module was modified or deleted.

2. **Three-Window Five-Tier Testing (`函数级 → 类型/类别级 → 模块级 → 模块间数据流 → 全项目 E2E`)**:
   Persist passing test scripts under `.v0x/tests-sandbox/five_tier/` (`L1_L2/`, `L3_L4/`, `L5_e2e/`) — strictly outside `.v0x/worktrees/cli/pure-baseline` — and run every tier with `--strict-tests` (blocks `0 tests`, `@skip`/`@xfail`, and hollow print-only commands):
   - **Window 5A (L1 Function → L2 Type/Class)**: Fresh sub-agent per changed non-frozen module (input: that module's pure source only). Execute via `v0x sandbox --project-root . --pure-dir .v0x/pure --overlay-dir .v0x/tests-sandbox/five_tier --profile isolated --strict-tests --command "..." --json`.
   - **Window 5B (L3 Module → L4 Cross-Module Data Flow)**: Fresh sub-agent per affected dependency subgraph (input: target modules + 1-hop interface contracts). Execute via `v0x sandbox --profile isolated --strict-tests`.
   - **Window 5C (L5 Full-Project Black-Box E2E)**: Fresh pure black-box sub-agent with **all internal source strictly hidden** (input: ONLY `.v0x/prd_v0.json` acceptance criteria + external CLI/API contracts). Execute via `v0x sandbox --profile live-e2e --strict-tests`.

3. **Update Module Freeze Tracking** after 5-tier tests complete:
   ```bash
   v0x freeze check-modules \
     --pure-dir .v0x/pure \
     --state-file .v0x/freeze_state.json \
     --round <N> \
     --freeze-rounds 2 \
     --json
   ```
   Pass `--failed-modules <csv>` for any failing modules. Modules unchanged and passing for 2 consecutive rounds are locked in `frozen_module_ids`.

## 3. Blind Reverse-Engineering `PRD Vn` (Round 1 vs Round ≥ 2 Branching)

- **Round 1 (`N = 1`)**: Extract all pure modules:
  ```bash
  v0x slice --pure-dir .v0x/pure --all --with-1hop --output-file .v0x/slice_r1.json --json
  ```
  Spawn a **fresh blind Agent 3** with ONLY `.v0x/slice_r1.json` and `.v0x/prd_schema.json` (**strictly hiding `PRD V0x`, comments, docs, tests, and chat history**) to emit `.v0x/prd_v1.json` (`version_tag: "v1"`, `source_mode: "reverse_engineered"`).

- **Round `N ≥ 2`**: Diff against Round `N-1` inside the committed `pure-baseline` worktree:
  ```bash
  v0x slice \
    --pure-dir .v0x/pure \
    --project-root .v0x/worktrees/cli/pure-baseline \
    --since HEAD~1 \
    --with-1hop \
    --output-file .v0x/slice_r<N>.json \
    --json
  ```
  - **Small repo (`analysis_strategy == "full_small_repo"`)**: Fresh blind **Agent 3** analyzes `.v0x/slice_r<N>.json` directly → `.v0x/prd_v<N>.json`.
  - **Large repo (`analysis_strategy == "incremental_diff_1hop"`)**: Fresh blind **Agent 3** analyzes ONLY changed/added modules in `.v0x/slice_r<N>.json` → `.v0x/prd_patch_r<N>.json`, then splice unchanged modules and prune `deleted_modules` deterministically:
    ```bash
    v0x prd merge \
      --base .v0x/prd_v<N-1>.json \
      --patch .v0x/prd_patch_r<N>.json \
      --slice-file .v0x/slice_r<N>.json \
      --version-tag v<N> \
      --source-mode reverse_engineered \
      --output .v0x/prd_v<N>.json \
      --json
    ```
    (If only modules were deleted and `changed_modules` is empty, run `v0x prd merge --base .v0x/prd_v<N-1>.json --slice-file .v0x/slice_r<N>.json --version-tag v<N> --output .v0x/prd_v<N>.json --json` without `--patch`.)

- Validate `.v0x/prd_v<N>.json`:
  ```bash
  v0x prd validate .v0x/prd_v<N>.json --json
  ```

## 4. Schema Key-Level Dual-Diff, Semantic Equivalence Judge & Read-Only HTML

1. Compute initial key-level Dual-Diff and **always update the same single HTML file `.v0x/v0x_report.html`** so every round accumulates and can be switched inside the HTML (omit `--prev` on Round 1; pass `--prev .v0x/prd_v<N-1>.json` on Round ≥ 2):
   ```bash
   v0x prd diff \
     --v0 .v0x/prd_v0.json \
     --prev .v0x/prd_v<N-1>.json \
     --curr .v0x/prd_v<N>.json \
     --pure-dir .v0x/pure \
     --freeze-state .v0x/freeze_state.json \
     --round <N> \
     --theta <theta> \
     --judge-slice-out .v0x/judge_slice_r<N>.json \
     --html-out .v0x/v0x_report.html \
     --json
   ```
2. If `needs_semantic_judge == true`: spawn a **fresh isolated Agent 4 (Dual-PRD Judge)** passing ONLY `.v0x/judge_slice_r<N>.json` (never internal source code) to emit `.v0x/judgments_r<N>.json` (`SemanticJudgmentBatch`), then re-run `v0x prd diff` with `--judgments .v0x/judgments_r<N>.json` and save the final report JSON to `.v0x/dual_diff_r<N>.json`, updating the same `.v0x/v0x_report.html` (Round `N` is replaced in-place while prior rounds remain switchable inside the HTML).
   - Deterministic guard: `--judgments` can reconcile free-text wording equivalence (`responsibility`, `business_goal`, contracts) ONLY — structural `MISSING`/`REDUNDANT` entities, dependencies, calls, and `STUB_OR_UNIMPLEMENTED_BODY` violations can NEVER be excused.
3. Present `.v0x/v0x_report.html` (switching rounds directly inside the single HTML) to highlight both adjacent changes (`PRD Vn` vs `PRD Vn-1`) and baseline alignment (`PRD Vn` vs `PRD V0x`).

## 5. Convergence Gate & Bidirectional Patching

- **Not converged → Next iteration** (spawn a **fresh isolated Agent 2** working directly in `.v0x/worktrees/cli/pure-baseline`, strictly respecting `frozen_module_ids` as read-only):
  - **Case 1 (Addition / Alignment)**: Implement `MISSING` items and fix `CONFLICT` items on top of the current pure-code baseline.
  - **Case 2 (Subtraction / Pruning)**: Directly delete `REDUNDANT` / unused modules and entities from `.v0x/worktrees/cli/pure-baseline`.
  - Return to **Step 1**.
- **Converged → Exit loop and enter Stage 3** when **all 3** hold:
  1. `adjacent_steady_state == true` (`PRD VN` vs `PRD V(N-1)` has zero unresolved Schema key-level diff; if Round 1 alignment `< 100%`, always run Round 2 to confirm steady state),
  2. `alignment_score >= theta`,
  3. All 5 test tiers pass with zero anti-fabrication errors and zero detected stubs.
- Pause and consult the user if `round_num >= max_rounds` or alignment score fails to improve for `2` consecutive rounds.
