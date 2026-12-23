# V0x

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)
[![MCP Compatible](https://img.shields.io/badge/MCP-Server%20%2B%20Skill-10B981.svg)](API_DOCS.md)
[![Zero LLM SDK](https://img.shields.io/badge/LLM%20SDK-Zero%20Dependency-6366F1.svg)](pyproject.toml)

**English** | [简体中文](README.zh-CN.md)

*From rock-solid `v0` to verified convergence across any language.*

V0x is a universal, language-agnostic, zero-LLM-SDK deterministic AI engineering harness delivered as an **MCP Server**, **Agent Skill**, and **one-command autonomous CLI**.

---

## Background & Problem Statement

AI coding workflows often struggle to deliver production-grade reliability:

- **Ambiguous specs from the start**: Code generation begins before boundaries, failure paths, contracts, and negative constraints are clarified, causing costly rework.
- **Unverified or fabricated outputs**: Agents can claim tests pass with empty assertions, skipped cases, or unexecuted commands, leaving hidden stubs and broken paths.
- **Regression drift across iterations**: Fixing one bug frequently breaks previously verified modules, and stale comments/docs mislead subsequent rounds.
- **Vendor lock-in & messy setup**: Tightly coupling orchestration to specific LLM SDKs or polluting target repositories makes multi-language and cross-IDE adoption difficult.

---

## Solution & Architecture

V0x separates **deterministic engineering control** (Python state machine, Tree-sitter AST, Git worktrees, SQLite WAL ledger, and physical guard hooks) from **pluggable AI reasoning** (MCP host agents, OpenAI-compatible HTTP via stdlib `urllib`, or local `claude`/`codex` CLI), using a two-layer closed-loop convergence model:

1. **Layer 1 — `v0` Specification Alignment Gate**
   - Converts either a natural-language prompt (**Mode 1**) or a pure-code reverse-engineered baseline of an existing repo (**Mode 2**) into a structured, unambiguous `PRDSpec` (`v0`).
   - Enforces a strict **100% readiness gate** (`readiness_score == 100` and zero unresolved blind spots) before locking `v0` and rendering an interactive blueprint mindmap.

2. **Layer 2 — Autonomous `v0 -> v1 -> ... -> vn` Code Convergence**
   - Executes all builds, patches, and verifications inside **session-isolated Git worktrees** on comment/doc-stripped pure code.
   - Runs automated verification, pure-code reverse-engineering, structural/semantic diffing against `v0`, freeze-aware incremental patching, and final documentation/mindmap assembly.
   - Integrates verified code back to the target branch via an **OS-locked three-set algebra `release-merge`** and a **zero-exemption privacy gate**.

---

## What V0x Does

- **Deterministic 19-State WAL Orchestration**: Single-transaction SQLite WAL state machine (`v0x/core/`) with idempotent artifact submission, automatic retry feedback, and circuit breakers.
- **Language-Agnostic Tree-sitter AST Engine**: Built-in support for 8 languages (`python`, `typescript`, `javascript`, `go`, `rust`, `java`, `c`, `cpp`), extensible via per-project `.v0x-adapters.yaml`.
- **Physical Safety & Quality Gates**: Session-isolated Git worktrees, comment/doc stripping, freeze-protected patching, real external sandbox execution, AST integrity checks, and zero-exemption privacy scanning.
- **Visual Audit Suite & Live Monitor**: Generates interactive HTML architecture mindmaps (`v0_prd_mindmap.html`, `mindmap.html`), dual-diff HTML reports, evolution timelines, and a built-in read-only SSE live web dashboard (`v0x ui` / `--ui`, EN/ZH toggle).
- **Zero LLM Provider SDKs**: Works natively as an MCP Server + Agent Skill in Claude Code, Cursor, and Codex, or standalone via stdlib HTTP / local CLI drivers.

---

## Quickstart: Installation & Two Modes

### 1. Install

```bash
# Install globally as a CLI tool from a local clone (verified)
uv tool install --editable .
# Or non-editable from local clone:
# uv tool install .
# (Once published to PyPI: uv tool install v0x / pip install v0x)

# Optional: register V0x once globally into Claude Code, Cursor, and Codex
v0x setup
```

> **Driver configuration (for standalone CLI execution)**:
> With `--driver auto` (default), V0x resolves in order:
> 1. OpenAI-compatible HTTP (`V0X_API_BASE`, `V0X_API_KEY`, optional `V0X_MODEL`)
> 2. Local `claude` CLI (`--driver claude-cli`)
> 3. Local `codex` CLI (`--driver codex-cli`)
> 4. Offline deterministic testing (`--driver mock`)

### 2. Two Execution Modes

With the default `--mode auto`, V0x routes strictly by whether you provide a prompt:

| Mode | Trigger | Intended Scenario | Workflow |
| :--- | :--- | :--- | :--- |
| **Mode 1 (`greenfield`)** | **With a prompt** | Build a project from 0 to 1 | Prompt → Layer 1 (`v0` alignment) → Layer 2 (`v0 -> vn` build & convergence) |
| **Mode 2 (`brownfield`)** | **Without a prompt** | Reverse-engineer an existing repo into its first verified `v0` baseline | Pure-code reverse (`baseline`) → Layer 1 (`v0` alignment) → Layer 2 (`v0 -> vn` convergence) |

#### Mode 1: Build from 0 to 1 (With Prompt)

```bash
# Run in current directory (auto-inits Git if needed)
v0x "Build a deterministic CLI calculator"

# Target another directory & open the live web monitor
v0x run "Build a REST task service" --project-root /path/to/new-project --ui --lang en
```

#### Mode 2: Existing Project → First `v0` Baseline (No Prompt Needed)

```bash
# Inside an existing project directory
cd /path/to/existing-project
v0x run

# Or target another repository from anywhere with live monitor
v0x run --project-root /path/to/existing-project --ui --lang zh
```

> Running bare `v0x` without arguments prints help safely instead of starting a run.

#### Using Inside Claude Code / Cursor / Codex (MCP + Skill)

After `v0x setup` (global) or `v0x setup --project --project-root <dir>` (per-project):
- **Mode 1**: Ask in natural language, e.g. *"Use v0x to build a deterministic CLI calculator."*
- **Mode 2**: Open an existing repo and ask *"Use v0x to reverse-engineer this project and establish a verified v0 baseline."*

#### Common Utilities & Per-Project Customization

```bash
# Inspect session status (read-only)
v0x status --project-root /path/to/project

# Launch standalone read-only live dashboard (EN/ZH switchable)
v0x ui --project-root /path/to/project --open
```

To customize file extensions or test commands for a specific target repository, add `.v0x-adapters.yaml` at that repository's root:

```yaml
extensions:
  .mjs: javascript
test_commands:
  python: ["pytest", "-q"]
  go: ["go", "test", "./..."]
```

---

## Development & Self-Bootstrap Audit

```bash
uv sync
uv run ruff check v0x tests
uv run pytest -W default
uv run v0x publish --dry-run --json
```

V0x is self-bootstrapped and verified end-to-end on its own repository (see [docs/bootstrap_audit/index.html](docs/bootstrap_audit/index.html), [docs/bootstrap_audit/mindmap.html](docs/bootstrap_audit/mindmap.html), and [docs/bootstrap_audit/bootstrap_audit_report.json](docs/bootstrap_audit/bootstrap_audit_report.json)).

## Documentation

- [API & CLI Reference](API_DOCS.md)
- [Changelog](CHANGELOG.md)
- [MIT License](LICENSE)

## Privacy & Security

All documentation and examples strictly use placeholders such as `<HOME_DIR>`, `<PRIVATE_IP>`, and `<TOKEN>` rather than host paths or real credentials.
