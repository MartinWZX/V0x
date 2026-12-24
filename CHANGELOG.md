# Changelog

All notable changes to **V0x** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **Unified Canonical PRD Schema (`1.0`) & Key-Level Dual Diff**: Enforced shared JSON Schema validation (`get_canonical_prd_json_schema`, `validate_prd_against_canonical_schema`), deterministic key flattening (`flatten_prd_to_schema_keys`), key-level dual diffs (`compute_schema_field_diffs`), `PatchWorkOrder.field_diffs`, and schema key statistics rendered in `dual_diff_report.html`.
- **Configurable Convergence Hyperparameters**: Added `SessionHyperparams` (`--theta`/`--alignment-threshold`, `--max-rounds`, `--stagnation-limit`, `--freeze-rounds`), interactive CLI hyperparameter prompts, and pre-lock `v0_prd_mindmap.html` confirmation gate.
- **Hardened Context Isolation & Pure-Code Purification**: Enforced cold-start `cwd`/memory isolation in `LocalCLIDriver`, `pure-baseline` worktree synchronization, `RUNTIME_CONTRACT_GLOBS` preservation, conservative dead private code pruning, Protocol-aware stub detection, 3-window 5-tier testing (`5A_UNIT_TYPE`, `5B_MODULE_FLOW`, `5C_BLACKBOX_E2E`), 2-round module freeze, `git diff` + 1-hop incremental reversing with full blind calibration, and `tests_v0x/` archiving.
- **Full Traceability & Project Hydration**: Added AST `local_variable` mindmap leaf nodes, `schema_key` metadata, chunked `AGENT_5_SEMANTIC_JUDGE` batch aggregation, persisted/published `prd_schema.json`/`prd_v0.json`/`prd_vn.json`, and companion engineering docs (`docs/ARCHITECTURE.md`, `docs/DEPLOYMENT.md`).

### Fixed

- Fixed false-positive stub detection on `typing.Protocol` methods (`python.py`, `code_stripper.py`).
- Fixed false-positive dead-code deletion of decorated, module-called, callback, cross-file, and private-method-called helpers (`code_stripper.py`).
- Fixed `AGENT_4` `incremental_merge` fall-through rejection (`state_machine.py`).
- Aligned brownfield `init_session` dead-code pruning with convergence Round 1 and scoped Hook 2 patch allowlists to failing modules (`state_machine.py`).
- Exempted live private base classes, framework hook overrides, callbacks, and referenced helpers from false-positive `REDUNDANT` structural diffs (`diff_engine.py`).

## [0.1.0] - 2026-12-19

First public release of **V0x**, a universal, language-agnostic, zero-LLM-SDK deterministic AI engineering harness delivered as an MCP Server, Agent Skill, and one-command autonomous CLI.

### Added

- **Two-Layer Closed-Loop Convergence Architecture**:
  - **Layer 1 (`v0` Specification Alignment Gate)**: Enforces strict 100% readiness (`readiness_score == 100` with zero unresolved `blind_spots`) before locking `v0`.
  - **Layer 2 (`v0 -> v1 -> ... -> vn` Code Convergence)**: Deterministic 19-state SQLite WAL orchestration with idempotent artifact replay, automatic retry feedback, and dual-signal circuit breakers.
  - **Two-Mode Auto Routing (`--mode auto`)**: Routes prompt-driven invocations to **Mode 1 (`greenfield`)** and promptless invocations on existing repositories to **Mode 2 (`brownfield`)** pure-code reverse-engineering to `v0`.
- **Language-Agnostic Tree-sitter AST Engine**:
  - Built-in support for 8 languages (`python`, `typescript`, `javascript`, `go`, `rust`, `java`, `c`, `cpp`) with comment/doc stripping, dual-tree AST indexing, Tarjan SCC dependency graphs, and per-project `.v0x-adapters.yaml` customization.
- **Physical Safety & Quality Gates (Hooks 1–5)**:
  - Session-isolated Git worktrees and pure-code stripping (Hook 1).
  - Tiered test slicing and real `shell=False` external sandbox execution with 6-layer verification receipts (Hook 2).
  - Freeze-aware incremental patching protecting already-verified entities (Hook 3).
  - Final AST integrity verification ensuring zero logic mutation during documentation/comment assembly (Hook 4).
  - Zero-exemption privacy, credential, path, and symlink scanner with OS-locked three-set algebra `release-merge` (Hook 5).
- **Zero-LLM-SDK Drivers & Minimalist CLI (`v0x`)**:
  - User-facing CLI commands: `v0x run` (and bare `v0x "<goal>"`), `v0x setup`, `v0x status`, and `v0x ui`, plus 9 hidden low-level protocol/ops commands.
  - Pluggable drivers (`auto`, `http` via stdlib `urllib`, `claude-cli`, `codex-cli`, and deterministic offline `mock`).
- **MCP Server & IDE Skill Integration**:
  - Dual-compatible MCP v1/v2 stdio server exposing all 7 canonical V0x tools.
  - Non-destructive global and per-project installer (`v0x setup`) for Claude Code, Cursor, and Codex.
- **Visual Audit Suite & Live Web Monitor**:
  - Interactive HTML architecture mindmaps (`v0_prd_mindmap.html`, `mindmap.html`), XSS-safe dual-diff HTML reports, and full-lifecycle evolution timelines (`index.html`).
  - Built-in read-only SSE live web dashboard (`v0x ui` / `v0x run --ui`) with instant EN/ZH UI switcher and per-session artifact isolation.
- **Self-Bootstrap Verification & Release Hygiene**:
  - End-to-end self-bootstrap audit artifacts in `docs/bootstrap_audit/`.
  - Bilingual documentation (`README.md` / `README.zh-CN.md`), expanded `API_DOCS.md`, PEP 561 `py.typed` marker, and GitHub Actions CI/Release workflows.
