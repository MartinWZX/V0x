# V0x v0.2.0 Architecture

V0x adopts a **Skill-First + Deterministic Atomic Toolkit** architecture:

```text
Host Agent (Antigravity / Claude Code / Cursor / Codex)
  └── V0x Agent Skill (v0x/skill/SKILL.md + references/*.md)
        ├── Phase 0: Live runtime baseline check (`v0x sandbox --profile live-e2e`)
        ├── Stage 1: Dual-entry clarification & PRD v0 lock (`v0x prd schema/validate/mindmap`)
        ├── Stage 2: Module-level 1-hop blind audit & 3-window 5-tier tests
        └── Stage 3: AST freeze lock, targeted docs sync, privacy gate
              │
              ▼  (shell JSON calls, strict exit codes)
Deterministic Python Toolkit (v0x/, zero LLM SDK, zero MCP)
  ├── cli.py                   7 atomic commands: strip, slice, sandbox, prd, freeze, privacy, setup
  ├── core/schemas.py          Unified PRDSpec, FreezeLockRecord, Receipt, Diff, Privacy schemas
  ├── adapters/                8-language Tree-sitter adapters (Python supports pyproject + requirements*.txt)
  ├── infra/code_stripper.py   Pure-code stripping + runtime config allowlist + legacy test archiving
  ├── infra/ast_indexer.py     Dual-tree CST hashing, Tarjan SCC, 1-hop slice & git-diff impact set
  ├── infra/worktree_manager.py Isolated git worktrees & atomic sync/reset
  ├── infra/hooks.py           Hooks 1–5 deterministic guards
  ├── infra/privacy_scanner.py Error/warning graded privacy & credential scanner
  ├── infra/git_publisher.py   Atomic milestone publisher with privacy gate
  ├── engines/test_runner.py   Dual-profile sandbox runner + 6-layer anti-fabrication verifier
  ├── engines/diff_engine.py   Key-level dual diff & alignment score engine
  ├── engines/visualizer.py    XSS-safe read-only HTML generators (dual_diff, mindmap, timeline)
  └── integrations/skill_installer.py  Multi-host Skill/rule installer
```

## Key Design Changes from v0.1.0 (`v0.1.0-legacy`)

1. **Removed heavy orchestration & driver layers**: Deleted `state_machine.py`, `auto_driver.py`, `autopilot.py`, `protocol_broker.py`, `circuit_breaker.py`, `cache_ledger.py`, `web_server.py`, `mcp_server.py`, and `prompts/`.
2. **Removed `mcp` dependency tree**: Pure Skill + atomic CLI invocation with 24 fewer transitive dependencies.
3. **Closed real-world brownfield gaps**:
   - Runtime config allowlist preserves `config.yaml`, `pytest.ini`, `.env.example`, and entry scripts.
   - `strip --archive-tests-dir` preserves legacy tests outside `pure-baseline` for Phase 0 regression.
   - `sandbox --profile live-e2e` supports `requirements*.txt` and fresh venvs with host proxies/CLIs.
   - `slice --with-1hop` eliminates cross-module false positives and repeated full-repo prompt bloat.
   - `privacy` grades synthetic test fixtures as `warning` (unless `--strict-all`) and always exits `1` on errors.
   - `setup` adds first-class Antigravity Skill installation.
