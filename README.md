# V0x

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)
[![MCP Compatible](https://img.shields.io/badge/MCP-Server%20%2B%20Skill-10B981.svg)](API_DOCS.md)
[![Zero LLM SDK](https://img.shields.io/badge/LLM%20SDK-Zero%20Dependency-6366F1.svg)](pyproject.toml)

**English** | [简体中文](README.zh-CN.md)

*From rock-solid `v0` to verified convergence across any language.*

V0x is a universal, language-agnostic, zero-LLM-SDK deterministic AI engineering harness delivered as an **MCP Server**, **Agent Skill**, and **one-command autonomous CLI**.

---

## Architecture Overview

![V0x Three-Stage Pure-Code Reverse Auditing & Requirement Convergence Architecture](docs/assets/V0x-Arch-En.jpeg)

## Background & Core Capabilities

AI coding workflows frequently suffer from ambiguous specs, stale comments/docs, unverified or stubbed implementations, and regression drift across rounds. V0x wraps software engineering in a **three-phase deterministic closed loop** separating a **deterministic orchestrator** (`V0xStateMachine`, Tree-sitter AST, Git worktrees, SQLite WAL ledger, unified PRD Schema validator, and 5 physical guard hooks) from **stateless cold-start subagents**:

1. **Phase 1 — Dual-Entry Clarification & Structured `PRD v0` Baseline Lock**
   - **Mode 1 (`greenfield`)**: Natural-language goal -> interactive option-guided clarification (`ClarifyingQuestion` with `recommended_option`) -> locked `PRD v0`.
   - **Mode 2 (`brownfield` / `self_bootstrap`)**: Strip existing repo to pure code (comments, docs, bundled tests, and unreachable dead private code removed; static/runtime contracts preserved) -> blind reverse-engineered `baseline` -> option-guided clarification -> locked `PRD v0`.
   - Enforces strict **100% readiness gate** (`readiness_score == 100` and zero unresolved `blind_spots`) and renders a read-only HTML blueprint (`v0_prd_mindmap.html`) prior to development confirmation.

2. **Phase 2 — Pure-Code Purification, 5-Tier Verification & Schema Key-Level Convergence (`v1 -> ... -> vn`)**
   - **3-Layer Pure Context Hard Isolation**: Stateless cold-start subagent execution (CLI disables session resume / auto-memory and locks `cwd`), physical `pure-baseline` linked Git worktree, and isolated OS-temp `tests-sandbox` execution.
   - **Unified Canonical PRD Schema (`1.0`)**: Every `PRD v0` and reverse-engineered `PRD vn` conforms to the same JSON Schema (`prd_schema.json`) with deterministic key-level dual diffs (`vn vs vn-1` and `vn vs v0`) and field alignment statistics.
   - **5-Tier Testing in 3 Isolated Windows**: `5A_UNIT_TYPE` (L1 function + L2 type), `5B_MODULE_FLOW` (L3 module + L4 cross-module flows), and `5C_BLACKBOX_E2E` (L5 black-box E2E with internal source hidden), verified by 6-layer anti-fabrication receipts.
   - **2-Round Module Freeze & Incremental Reverse**: Modules unchanged and passing for `freeze_consecutive_rounds` (default `2`) freeze automatically, skipping L1/L2 test regeneration. Medium/large repos support `git diff` + 1-hop dependency slice incremental reversing with full blind calibration before T5.
   - **Configurable Hyperparameters**: Interactive CLI prompts or flags for alignment threshold `--theta` / `--alignment-threshold` (default `98%`), `--max-rounds` (`6`), `--stagnation-limit` (`2`), and `--freeze-rounds` (`2`).

3. **Phase 3 — Code Freeze, Full Project Hydration & Deliverables**
   - Locks `pure/round-final` SHA-256 (`frozen_pure_code_sha256`) and persists `prd_schema.json`, `prd_v0.json`, and `prd_vn.json`.
   - Hydrates clean docstrings/comments and companion engineering documentation (`README.md`, `API_DOCS.md`, `docs/ARCHITECTURE.md`, `docs/DEPLOYMENT.md`, `CHANGELOG.md`) verified by **Hook 4** canonical AST zero-logic-change checks.
   - Archives passing 5-tier verification records into `tests_v0x/` and publishes the interactive read-only HTML traceability mindmap (Root=`PRD v0` -> submodules -> modules -> types -> functions -> global variables -> local variables).
   - Integrates back to the target branch via OS-locked three-set algebra `release-merge` with regression tests and Hook 5 zero-exemption privacy scanning.

---

## Quickstart

### 1. Install

```bash
uv tool install --editable .
# Optional: register globally for Claude Code, Cursor, and Codex
v0x setup
```

> **Driver resolution (`--driver auto`)**:
> 1. OpenAI-compatible HTTP (`V0X_API_BASE`, `V0X_API_KEY`, optional `V0X_MODEL`)
> 2. Local `claude` CLI (`--driver claude-cli`)
> 3. Local `codex` CLI (`--driver codex-cli`)
> 4. Offline deterministic mock (`--driver mock`)

### 2. Run

```bash
# Mode 1: Greenfield 0 -> 1 (with configurable theta & circuit breaker)
v0x run "Build a deterministic CLI calculator" --theta 98 --max-rounds 6 --ui

# Shorthand for Mode 1
v0x "Build a deterministic CLI calculator"

# Mode 2: Brownfield existing repo -> verified v0 baseline (no prompt)
v0x run --project-root <PROJECT_DIR> --ui --lang zh

# Read-only status & standalone live dashboard
v0x status --project-root <PROJECT_DIR>
v0x ui --project-root <PROJECT_DIR> --open
```

### 3. Per-Project Adapter Customization (`.v0x-adapters.yaml`)

```yaml
extensions:
  .mjs: javascript
test_commands:
  python: ["pytest", "-q"]
  go: ["go", "test", "./..."]
```

---

## Self-Bootstrap Verification & Visual Artifacts

V0x is verified end-to-end on its own repository (session `s-121f9458a5`, pure code frozen at SHA-256 `285b73995005561625146f7aa0f5f3f21ff8c51257d803efe79a4012058e1fa6`):

- [Full-Lifecycle Timeline](docs/bootstrap_audit/index.html)
- [Interactive Traceability Mindmap (`PRD v0` -> code & local vars)](docs/bootstrap_audit/mindmap.html)
- [Locked `PRD v0` Blueprint](docs/bootstrap_audit/v0_prd_mindmap.html)
- [Bootstrap Audit Report JSON](docs/bootstrap_audit/bootstrap_audit_report.json)
- [Canonical PRD Schema (`prd_schema.json`)](docs/bootstrap_audit/prd_schema.json)
- [Locked `PRD v0` (`prd_v0.json`)](docs/bootstrap_audit/prd_v0.json) | [Converged `PRD vn` (`prd_vn.json`)](docs/bootstrap_audit/prd_vn.json)

## Documentation

- [API & CLI Reference](API_DOCS.md)
- [Architecture Overview](docs/ARCHITECTURE.md)
- [Deployment & Operations Guide](docs/DEPLOYMENT.md)
- [Changelog](CHANGELOG.md)
- [MIT License](LICENSE)

## Privacy & Security

All documentation and examples strictly use placeholders such as `<HOME_DIR>`, `<PRIVATE_IP>`, `<PROJECT_DIR>`, and `<TOKEN>`.
