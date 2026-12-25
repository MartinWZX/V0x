# V0x v0.2.0 Architecture

V0x adopts a **Skill-First + Deterministic Atomic Toolkit** architecture aligned strictly with the end-to-end pure-code convergence workflow (`PRD V0x` → `V1..VN` → Frozen `VN` + Docs + Traceability Mindmap):

```text
Host Agent (Antigravity / Claude Code / Cursor / Codex)
  └── V0x Agent Skill (v0x/skill/SKILL.md + references/*.md)
        ├── Stage 0: CLI auto-bootstrap + auto-entry probe (`v0x strip --detect-only`)
        ├── Stage 1: Entry A (greenfield) / Entry B (Phase 0 + worktree pure strip + blind reverse)
        │            → CLI Grill-me clarification (incl. threshold θ & boundaries) → PRD V0x read-only HTML confirmation
        ├── Stage 2: Worktree-anchored pure-baseline loop (`.v0x/worktrees/cli/pure-baseline`)
        │            → In-place pure strip & commit (`--sync-worktree --fail-on-stubs`)
        │            → Hook 3 frozen guard + 3-window 5-tier tests (`--strict-tests`)
        │            → Blind reverse PRD Vn (small-repo full / large-repo diff+1-hop + `prd merge`)
        │            → Key-level Dual-Diff + Agent 4 `--judgments` + Read-Only HTML
        └── Stage 3: `freeze lock --sync-to .` → Agent 6 docs hydration → Hook 4 `freeze verify`
                     → Archive 5-tier tests → Hook 5 `v0x privacy` → Read-Only Traceability Mindmap
              │
              ▼  (shell JSON calls, strict exit codes)
Deterministic Python Toolkit (v0x/, zero LLM SDK, zero MCP, zero dead runtime code)
  ├── cli.py                   7 atomic commands: strip, slice, sandbox, prd, freeze, privacy, setup
  ├── core/schemas.py          PRDSpec, FreezeLockRecord, ModuleFreezeRecord, DualDiffReport, Judgments, Privacy
  ├── adapters/                8-language Tree-sitter adapters (incl. Rust inline #[cfg(test)] stripping)
  ├── infra/code_stripper.py   Entry auto-detection, pure-code stripping, stub/dead-code gates, test archiving
  ├── infra/ast_indexer.py     Dual-tree CST hashing, Tarjan SCC, 1-hop slice & git-diff added/modified/deleted set
  ├── infra/worktree_manager.py Pure-baseline Git worktree bootstrap/commit & Stage-3 three-set sync
  ├── infra/hooks.py           Hooks 1, 3, 4 deterministic physical guards wired directly into CLI
  ├── infra/privacy_scanner.py Error/warning graded privacy, credential, and absolute-path scanner
  ├── engines/test_runner.py   Dual-profile sandbox runner (`isolated`|`live-e2e`) + receipt anti-fabrication gate
  ├── engines/diff_engine.py   Key-level Dual-Diff, Agent 4 semantic reconciliation, `merge_prd_specs`
  ├── engines/visualizer.py    XSS-safe unified single-HTML workbench generator (`v0x_report.html` with in-HTML round switching)
  └── integrations/skill_installer.py  Multi-host Skill/rule installer
```

## Key Design Highlights

1. **Zero-LLM, Zero-MCP Deterministic Core**: All orchestration and isolated sub-agent spawning run natively in the host agent; the Python package provides pure deterministic enforcement via 7 atomic commands.
2. **Worktree-Anchored Pure Baseline**: Every Stage 2 addition and pruning round operates directly inside `.v0x/worktrees/cli/pure-baseline`, re-strips in-place (`--sync-worktree`), and commits clean round snapshots so `v0x slice --since HEAD~1` captures exact pure-code additions, modifications, and deletions.
3. **Blind Reverse Engineering Without False Non-Convergence**: `v0x prd diff --judge-slice-out` + `--judgments` enables isolated Agent 4 semantic equivalence reconciliation on free-text fields while physically blocking overrides of structural, dependency, call-graph, or stub violations.
4. **Hard Physical Enforcement Gates**: Hook 1 (syntax), Stub Gate (`--fail-on-stubs` & `prd diff --pure-dir`), Sandbox Anti-Fabrication (`--strict-tests`), Hook 3 (`freeze check-modules` immutability), Hook 4 (`freeze verify` zero AST drift), and Hook 5 (`v0x privacy`).
