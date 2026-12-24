# Stage 2: Pure-Code Convergence Loop (`v1 → ... → vn`)

Run Stage 2 as a repeatable deterministic cycle until convergence criteria hold.

## 1. Strip & Refresh `pure-baseline`

```bash
v0x strip --project-root . \
  --output-dir .v0x/pure \
  --worktree \
  --archive-tests-dir .v0x/tests-sandbox/legacy \
  --prune-dead \
  --detect-stubs \
  --json
```
Always apply iterative additions/deletions on the clean pure-code baseline (never on top of stale comments/docs).

## 2. Targeted Slice Extraction (Avoid Token Explosion)

- For incremental rounds (Round ≥ 2) or `audit` mode:
  ```bash
  v0x slice --pure-dir .v0x/pure --project-root . --since <prev_ref> --with-1hop --output-file .v0x/slice_rN.json --json
  ```
- For specific modules:
  ```bash
  v0x slice --pure-dir .v0x/pure --modules <mod_a,mod_b> --with-1hop --output-file .v0x/slice_target.json --json
  ```
**Why `--with-1hop` matters**: Including direct upstream/downstream public interface contracts eliminates cross-module false positives (e.g., falsely flagging missing chunking or thread-safety wrappers that live in an adjacent module).

## 3. Three-Window Five-Tier Testing (Module-Level, NOT Per-Function)

Spawn fresh isolated sub-agents per window (skipping modules listed in `frozen_module_ids` for L1/L2 regeneration):

- **Window 5A (L1 function + L2 type/class)**: **One sub-agent per changed module** (not per single function!). Input: that module's pure source only. Execute via `v0x sandbox --profile isolated`.
- **Window 5B (L3 module + L4 cross-module flow)**: One sub-agent per affected dependency subgraph. Input: target modules + 1-hop interface contracts. Execute via `v0x sandbox --profile isolated`.
- **Window 5C (L5 black-box E2E)**: One **pure black-box** sub-agent with internal source code strictly hidden. Input: ONLY `PRD v0` acceptance criteria and public external contracts (CLI/API/UI). Execute via `v0x sandbox --profile live-e2e`.

## 4. Module Freeze Tracking

After tests finish for Round `N`:
```bash
v0x freeze check-modules \
  --pure-dir .v0x/pure \
  --state-file .v0x/freeze_state.json \
  --passed-modules <csv_of_passing_modules> \
  --round <N> \
  --freeze-rounds 2 \
  --json
```
Modules unchanged and passing for `freeze_consecutive_rounds` (default `2`) are locked and protected against unnecessary rewrites and L1/L2 test regeneration.

## 5. Blind Reverse-Engineering & Key-Level Dual Diff

1. Spawn a **fresh isolated Agent 3** sub-agent with ONLY `.v0x/slice_rN.json` (or full pure slices on the final calibration round) and `.v0x/prd_schema.json`. **Strictly forbid** viewing `PRD v0`, `PRD v(n-1)`, comments, docs, tests, or chat history.
2. Validate output: `v0x prd validate .v0x/prd_vN.json --json`.
3. Compute deterministic key-level dual diff + render read-only HTML:
   ```bash
   v0x prd diff \
     --v0 .v0x/prd_v0.json \
     --prev .v0x/prd_vPrev.json \
     --curr .v0x/prd_vN.json \
     --pure-dir .v0x/pure \
     --freeze-state .v0x/freeze_state.json \
     --round <N> \
     --theta <theta> \
     --html-out .v0x/dual_diff_rN.html \
     --json
   ```
4. If semantic ambiguity exists on changed keys only, spawn a **fresh Agent 4 (Dual-PRD Judge)** with only the key-level diff slice.

## 6. Bidirectional Patching & Convergence Gate

- If not converged: spawn a **fresh Agent 2 (Builder / Pruner)** with current pure code, frozen module list, and exact field-level diff work order to perform additions (missing/drifted keys) or pruning (redundant/dead code). Return to Step 1.
- Stop and enter Stage 3 when **all 3** hold:
  1. `adjacent_steady_state == true` (no key-level drift vs previous round),
  2. `alignment_score >= theta`,
  3. All 5 test tiers pass (including live E2E).
- Pause and ask the user if `round_num >= max_rounds` or alignment score fails to improve for `stagnation_limit` consecutive rounds.
