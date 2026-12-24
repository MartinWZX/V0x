# V0x API & CLI Reference

This document describes the CLI commands, MCP Server tools, public Python APIs, unified PRD Schema contracts, driver environment variables, and per-project adapter configuration for **V0x**.

---

## 1. CLI Reference

### User-Facing Commands (4)

| Command | Summary |
| :--- | :--- |
| `v0x run [GOAL]` | Run end-to-end `v0 -> v1 -> ... -> vn` autonomous convergence. With `--mode auto` (default), providing `GOAL` runs **Mode 1 (`greenfield`)**; omitting `GOAL` runs **Mode 2 (`brownfield`)** to reverse-engineer an existing repository into its first `v0` baseline. |
| `v0x "<GOAL>"` | Shorthand alias normalized to `v0x run "<GOAL>"`. Bare `v0x` prints help safely. |
| `v0x setup` | One-time non-destructive setup (or `--uninstall`) of V0x MCP Server and Skill manifests for Claude Code, Cursor, and Codex (`--global` by default, or `--project`). |
| `v0x status` | Inspect the latest or specified V0x session state including `alignment_threshold`, `frozen_module_ids`, and `pure_baseline_worktree_relpath` (read-only). |
| `v0x ui` | Launch the built-in read-only live SSE web monitoring dashboard (`127.0.0.1:8765` default, EN/ZH toggle). |

#### Key `v0x run` Options

- `--mode auto|greenfield|brownfield|self_bootstrap` (default: `auto`)
- `--driver auto|http|claude-cli|codex-cli|mock` (default: `auto`)
- `--auto / --interactive` (default: `--interactive`; strict 100% `v0` readiness gate always applies)
- `--alignment-threshold` / `--theta <float>`: Convergence alignment threshold theta (`0–100%`, default `98.0`, recommended `95–98` or `100` strict)
- `--max-rounds <int>`: Maximum iteration rounds before circuit-breaker pause (default `6`)
- `--stagnation-limit <int>`: Consecutive no-improvement rounds before pause (default `2`)
- `--freeze-rounds <int>`: Consecutive unchanged passing rounds before freezing a module (default `2`)
- `--target-languages <csv>`: Comma-separated canonical lowercase languages (`python`, `typescript`, `javascript`, `go`, `rust`, `java`, `c`, `cpp`)
- `--project-root <path>` (default: `.`)
- `--ui` / `--ui-port <int>` / `--lang en|zh`: Launch the live read-only web monitor alongside the run
- `--json`: Emit machine-readable JSON to stdout

### Hidden Low-Level Protocol & Ops Commands (9)

- `v0x init` (accepts `--alignment-threshold`/`--theta`, `--max-rounds`, `--stagnation-limit`, `--freeze-rounds`)
- `v0x next`, `v0x submit`, `v0x sandbox`, `v0x decide`
- `v0x publish` (supports `--dry-run --json` for CI privacy auditing)
- `v0x install-skill`, `v0x uninstall-skill`
- `v0x mcp-serve` (runs the MCP stdio server)

### Driver Environment Variables (`--driver auto` / `http`)

| Variable | Description |
| :--- | :--- |
| `V0X_API_BASE` | OpenAI-compatible base URL (e.g. `https://api.example.com/v1`). |
| `V0X_API_KEY` | Bearer token for the OpenAI-compatible endpoint (`<TOKEN>`). |
| `V0X_MODEL` | Optional model identifier sent in chat completion requests. |

---

## 2. Core MCP Tools (7)

Served over stdio via `v0x mcp-serve` (`v0x.integrations.mcp_server.create_mcp_server`):

1. **`v0x_init_session(raw_goal_or_change_request=None, mode="auto", target_languages=None, alignment_threshold=None, max_rounds=None, stagnation_limit=None, freeze_consecutive_rounds=None, project_root=None)`**
   Initialize a session with optional convergence hyperparameters.
2. **`v0x_session_status(session_id=None, project_root=None)`**
   Inspect cross-session SQLite WAL state without mutating state.
3. **`v0x_next_dispatches(session_id, project_root=None)`**
   Retrieve pending cold-start `SubAgentDispatchPacket` payloads (including `test_window` metadata for Agent 3).
4. **`v0x_submit_artifact(session_id, dispatch_id, artifact_json, project_root=None)`**
   Validate against canonical schemas, execute physical hooks (Hooks 1–4), and advance the state machine idempotently.
5. **`v0x_run_sandbox_command(session_id, dispatch_id, command, ephemeral_test_files=None, build_command=None, timeout_sec=60, project_root=None)`**
   Execute an isolated external `shell=False` verification command for an active Agent 3 dispatch and emit an unforgeable `SandboxExecutionReceipt`.
6. **`v0x_submit_human_decision(session_id, decision_json, project_root=None)`**
   Submit a `HumanDecisionPayload` (`lock_v0`, `continue_refining`, `resume`, or `abort`).
7. **`v0x_privacy_check_and_publish(milestone_id, tag_name, commit_message, summary, test_command=None, dry_run=False, project_root=None)`**
   Run Hook 5 zero-exemption privacy scan and atomically publish a milestone.

---

## 3. Public Python APIs

### Core Schemas, Broker & State Machine

- `v0x.core.schemas.PRD_SCHEMA_VERSION` (`"1.0"`), `CANONICAL_PRD_TOP_KEYS`, `get_canonical_prd_json_schema()`
- `v0x.core.schemas.SessionHyperparams`: Validated hyperparameter model (`alignment_threshold`, `max_rounds`, `stagnation_limit`, `max_retries`, `freeze_consecutive_rounds`, `archive_tests_dir`).
- `v0x.core.schemas.SchemaFieldDiffItem` / `SchemaFieldAlignmentStats`: Canonical key-level diff and alignment statistics models.
- `v0x.core.protocol_broker.validate_prd_against_canonical_schema(prd: PRDSpec) -> list[str]`
- `v0x.core.autopilot.validate_max_steps(max_steps: int) -> int`
- `v0x.core.autopilot.run_autopilot(...) -> AutopilotSummary`: Supports `alignment_threshold`, `max_rounds`, `stagnation_limit`, `freeze_consecutive_rounds`, `prompt_hyperparams`, and `confirm_v0_html`.
- `v0x.core.state_machine.V0xStateMachine(project_root)`: 19-state SQLite WAL protocol engine.

### Engines, AST & Infrastructure

- `v0x.engines.diff_engine.flatten_prd_to_schema_keys(prd)` / `compute_schema_field_diffs(base_prd, current_prd, ...)` / `build_key_level_diff_slice_for_judge(...)` / `compute_1hop_dependency_slice(...)` / `compute_alignment_score(...)`
- `v0x.engines.diff_engine.compute_structural_diffs(target_prd, ast_idx, *, is_evolution=False)`: Computes missing, redundant, and dependency diffs while exempting live private classes, overrides, callbacks, and referenced helpers.
- `v0x.infra.code_stripper.strip_workspace_to_pure(..., prune_dead_private=False, detect_stubs=False, extra_test_dirs=("tests_v0x",))`: Lossless pure-code stripper preserving `INFRA_MANIFEST_GLOBS`, `RUNTIME_STATIC_ASSET_GLOBS`, and `RUNTIME_CONTRACT_GLOBS`.
- `v0x.infra.worktree_manager.sync_pure_dir_to_worktree(pure_dir, wt_path)` / `compute_git_diff_between_commits(wt_path, old_sha, new_sha)`
- `v0x.infra.cache_ledger.CacheLedger.get_cache_stats() -> dict[str, int]`
- `v0x.core.circuit_breaker.CircuitBreaker.summary_dict() -> dict[str, int]`
- `v0x.drivers.resolve_driver(driver_spec: str) -> BaseSubAgentDriver`
- `v0x.infra.privacy_scanner.scan_repository_privacy(project_root) -> PrivacyScanReport`
- `v0x.infra.git_publisher.publish_milestone(project_root, ..., dry_run=False)`

---

## 4. Read-Only Live Dashboard Endpoints (`V0xDashboardServer`)

All mutating HTTP methods (`POST`, `PUT`, `PATCH`, `DELETE`) return `405 Method Not Allowed`. Reads query SQLite via `?mode=ro` and restrict `/api/artifact` strictly to non-symlink HTML files inside `.v0x/sessions/`, `docs/v0x_audit/`, and `docs/bootstrap_audit/`.

- `GET /` / `/index.html`: Live monitoring SPA with EN/ZH toggle
- `GET /api/health`: Service version, project name, and `read_only: true`
- `GET /api/sessions`: Recent session summaries and SQLite ledger stats
- `GET /api/snapshot?session_id=<sid>`: Full session state snapshot including `hyperparams`, `alignment_score`, `field_alignment_stats`, `frozen_module_ids`, `module_freeze_status`, `frozen_pure_code_sha256`, and `archived_tests_relpath`
- `GET /api/artifact?relpath=<rel>`: Safe read-only HTML artifact streaming
- `GET /api/events?session_id=<sid>`: SSE live snapshot stream (`poll_interval` clamped `>= 0.1s`)
