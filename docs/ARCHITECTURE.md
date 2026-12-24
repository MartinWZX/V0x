# V0x Architecture

This document summarizes the verified architecture of **V0x** derived from the frozen pure code (`pure/round-final`, SHA-256 `285b73995005561625146f7aa0f5f3f21ff8c51257d803efe79a4012058e1fa6`) and converged specification (`prd_vn.json`).

![V0x Three-Stage Pure-Code Reverse Auditing & Requirement Convergence Architecture](assets/V0x-Arch-En.jpeg)

---

## 1. Deterministic Orchestrator vs. Ephemeral Subagents

V0x enforces a strict boundary between deterministic control code (zero LLM SDK dependencies) and stateless cold-start reasoning packets (`SubAgentDispatchPacket`):

- **Deterministic Orchestrator (`V0xStateMachine`)**: Manages a 19-state lifecycle persisted in a 5-table SQLite WAL `CacheLedger` (`sessions`, `dispatches`, `test_cache`, `sandbox_receipts`, `round_history`) using `BEGIN IMMEDIATE` transactions, `state_seq` optimistic concurrency, and idempotent `ACCEPTED` dispatch replay.
- **9 Protocol Roles (Fine-Grained Mapping of 6 Conceptual Agent Roles)**:
  - Clarification & Baseline: `AGENT_1C_BROWNFIELD_REVERSE` (Entry B blind reverse), `AGENT_1A_DECOMPOSER` (option-guided Grill-me & readiness scoring), `AGENT_1B_DISTILLER` (answer distillation).
  - Pure-Code Builder / Patcher: `AGENT_2_PRIMARY_BUILDER` (greenfield build), `AGENT_6_FREEZE_AWARE_PATCHER` (freeze-aware additive/subtractive patching on `pure-baseline`).
  - Blind Reverse Analyst: `AGENT_4_PURE_CODE_REVERSE` (strictly blind pure-code reverse to `PRD vn`, never sees `v0` or `vn-1`).
  - Dual-PRD Field Judge: `AGENT_5_SEMANTIC_JUDGE` (chunked, source-blind comparison of `v0` / `vn-1` / `vn` pairs plus pre-aligned Schema key-level diff slice).
  - 5-Tier Independent Tester: `AGENT_3_TIERED_TESTER` (split across `5A_UNIT_TYPE`, `5B_MODULE_FLOW`, and `5C_BLACKBOX_E2E` windows).
  - Documentation Hydrator: `AGENT_7_FINAL_ASSEMBLER` (`annotate_batch` + `finalize_docs` on `release-final`).

---

## 2. Three-Layer Pure Context Hard Isolation

1. **Process / Session Cold Start**: `OpenAICompatHTTPDriver` sends stateless single-turn messages via stdlib `urllib`; `LocalCLIDriver` launches `claude`/`codex` subprocesses with `--no-session-persistence --setting-sources ""` / `--ephemeral`, `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`, `CODEX_DISABLE_PROJECT_DOC=1`, and `GIT_CEILING_DIRECTORIES`.
2. **Physical Filesystem Isolation**:
   - `pure-baseline` linked Git worktree holds comment/doc/test-stripped pure functional code (preserving static/runtime contracts via `RUNTIME_CONTRACT_GLOBS`, `RUNTIME_STATIC_ASSET_GLOBS`, and `INFRA_MANIFEST_GLOBS`).
   - External OS-temp `tests-sandbox` runs `shell=False` verification commands on read-only overlays with secret-env stripping and process-group timeout termination.
   - `LocalCLIDriver` locks `cwd` to ephemeral empty jail directories for black-box roles (`AGENT_1A`, `AGENT_1B`, `AGENT_5`, and `5C_BLACKBOX_E2E`) and to the minimal authorized directory for pure-read/write roles.
3. **Protocolized Minimal Handoff**: `ProtocolBroker` validates JSON schemas, locks authoritative metadata (`tier`, `closure_hash`, `contract_hash`, `version_tag`, `base_prd_sha256`), and enforces single-writer serialization per worktree.

---

## 3. Unified Canonical PRD Schema & Key-Level Dual Diff

- Both `PRD v0` and every reverse-engineered `PRD vn` conform to `PRD_SCHEMA_VERSION = "1.0"` (`get_canonical_prd_json_schema()`).
- `flatten_prd_to_schema_keys` flattens top-level fields, boundaries, modules, global variables, types, fields, methods, functions, and cross-module flows into deterministic key paths.
- `compute_schema_field_diffs` computes `MODIFIED`, `ADDED`, `REMOVED`, and `MATCHED` keys for both `vn vs v0` (vertical) and `vn vs vn-1` (horizontal), feeding pre-aligned diff slices to `AGENT_5` and rendering field alignment metrics in `dual_diff_report.html`.
- `compute_structural_diffs` combines entity checks, dependency/collapsed call-graph checks, and a fixed-point live-private closure (`_find_live_private_entities`) so inherited private base classes, framework hook overrides, callbacks, and referenced helpers are never falsely flagged `REDUNDANT`.

---

## 4. Five Physical Guard Hooks

| Hook | Module | Responsibility |
| :--- | :--- | :--- |
| Hook 1 | `post_strip_syntax_hook` | Non-empty source verification & multi-language zero-write syntax gate after stripping. |
| Hook 2 | `pre_test_slice_hook` | Exact-case check, missing-entity fast-fail, abstract/empty-init skip, T1 BFS private-helper inlining, 5B neighbor interface contracts, and 5C source-hidden black-box E2E slicing. |
| Hook 3 | `post_patch_freeze_gate_hook` | 4-state worktree guard, strict write/delete separation, 4D full-repo freeze closure, syntax & privacy gate, atomic `-ffdx` rollback on violation. |
| Hook 4 | `post_assembly_integrity_hook` | Dual-anchor canonical AST + entity `self_hash` + `functional_assets_hash` verification against `pure/round-final` while permitting core + companion engineering docs. |
| Hook 5 | `pre_push_privacy_and_security_guard_hook` | Zero-exemption privacy, credential, path, and symlink audit before publishing or releasing. |

---

## 5. Multi-Language Tree-sitter Adapters & Observability

- Built-in Tree-sitter adapters (`python`, `typescript`, `javascript`, `go`, `rust`, `java`, `c`, `cpp`) share `TreeSitterAdapter` for comment stripping, syntax checks, call extraction, and local variable extraction (`extract_local_variables_in_span`).
- `ASTIndex` computes Pass-2 cross-file owner resolution, iterative Tarjan SCC closure hashes, module preamble hashes, type-field hashes, and local variable maps.
- `visualizer.py` renders XSS-safe HTML artifacts: `dual_diff_report.html`, `v0_prd_mindmap.html`, `mindmap.html` (including `local_variable` and `schema_key` traceability), and `evolution_timeline.html`.
- `web_server.py` serves a strictly read-only (`?mode=ro`, `GET`/`HEAD` only) loopback-default dashboard with SSE live updates.
