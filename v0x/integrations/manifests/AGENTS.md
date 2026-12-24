## V0x Skill-First Deterministic Protocol

Use the host agent for orchestration and fresh isolated sub-agents, backed by the 7 deterministic atomic `v0x` CLI commands:

- `v0x strip --project-root . --detect-only --json` — Auto-detect Entry A (`greenfield`) vs Entry B (`brownfield`).
- `v0x strip --project-root . --worktree --archive-tests-dir .v0x/tests-sandbox/legacy --commit-message "chore(v0x): pure-baseline r0" --json` — Strip comments/docs/inline Rust tests into `.v0x/pure` + isolated `pure-baseline` worktree; in Stage 2 re-strip in-place via `--sync-worktree --prune-dead --fail-on-stubs --commit-message ...`.
- `v0x slice --pure-dir .v0x/pure --project-root .v0x/worktrees/cli/pure-baseline --since HEAD~1 --with-1hop --json` — Extract pure-code slices + 1-hop contracts with added/modified/deleted module tracking and automatic small-repo full vs large-repo diff+1-hop branching.
- `v0x sandbox --command "<cmd>" --profile <isolated|live-e2e> --strict-tests --json` — Execute tests in an external OS-temp sandbox with anti-fabrication guards (0-test, skip/xfail, no-import, symbol reference checks) and `--cleanup`.
- `v0x prd schema | validate | merge | diff | mindmap` — Unified PRD Schema, incremental module splicing (`merge`), key-level Dual-Diff + `--judge-slice-out`/`--judgments` semantic reconciliation + HTML, and read-only blueprint/traceability mindmaps (`--vn`, `--diff-report`).
- `v0x freeze check-modules | lock | verify` — Hook 3 frozen-module immutability guard (`--verify-only`) + 2-round freeze tracking, Stage-3 `lock --sync-to .` three-set sync, and Hook 4 AST zero-logic-drift verification.
- `v0x privacy --project-root . --json` — Hook 5 privacy/secret/absolute-path gate (exits `1` on any `error`; test fixtures are `warning` unless `--strict-all`).

Core invariants:
1. On `/v0x` (`$v0x`) invocation, auto-detect empty (`greenfield`) vs existing (`brownfield`) workspace via `v0x strip --detect-only`; for existing repos with a user prompt, reverse-engineer `prd_baseline.json` from pure code FIRST, then fuse with the prompt before Grill-me.
2. Include alignment threshold $\theta$ (`95%–98%` recommended) and requirement boundaries naturally inside CLI Grill-me options (each with 1 recommended choice) — users do not need to pass upfront flags.
3. Perform all Stage 2 additions and deletions directly inside `.v0x/worktrees/cli/pure-baseline` and re-strip + commit every round.
4. Execute Agent 2/3/4/5/6 roles in fresh isolated sub-agents; never leak comments, docs, user's new prompt, `PRD V0x`, or `PRD V(n-1)` into blind Agent 3.
