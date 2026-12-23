# V0x API & CLI Reference

This document describes the user-facing CLI, MCP Server tools, public Python APIs, driver environment variables, and per-project adapter configuration for **V0x**.

---

## 1. CLI Reference

### User-Facing Commands (4)

| Command | Summary |
| :--- | :--- |
| `v0x run [GOAL]` | Run end-to-end `v0 -> v1 -> ... -> vn` autonomous convergence. With `--mode auto` (default), providing `GOAL` runs **Mode 1 (`greenfield`)**; omitting `GOAL` runs **Mode 2 (`brownfield`)** to reverse-engineer an existing repository into its first `v0` baseline. |
| `v0x "<GOAL>"` | Shorthand alias automatically normalized to `v0x run "<GOAL>"`. Running bare `v0x` with no arguments prints help safely. |
| `v0x setup` | One-time non-destructive setup (or `--uninstall`) of V0x MCP Server and Skill manifests for Claude Code, Cursor, and Codex (`--global` by default, or `--project`). |
| `v0x status` | Inspect the latest or specified V0x session state (read-only). |
| `v0x ui` | Launch the built-in read-only live SSE web monitoring dashboard (`127.0.0.1:8765` by default, with EN/ZH toggle). |

#### Key `v0x run` Options

- `--mode auto|greenfield|brownfield|self_bootstrap` (default: `auto`)
- `--driver auto|http|claude-cli|codex-cli|mock` (default: `auto`)
- `--auto / --interactive` (default: `--interactive`; strict 100% `v0` readiness gate always applies)
- `--target-languages <csv>`: Comma-separated canonical lowercase languages (`python`, `typescript`, `javascript`, `go`, `rust`, `java`, `c`, `cpp`)
- `--project-root <path>` (default: `.`)
- `--ui` / `--ui-port <int>` / `--lang en|zh`: Launch the live web monitor alongside the run
- `--json`: Emit machine-readable JSON to stdout

### Hidden Low-Level Protocol & Ops Commands (9)

Exposed for automation, CI, and protocol integrations:

- `v0x init`, `v0x next`, `v0x submit`, `v0x sandbox`, `v0x decide`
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

1. **`v0x_init_session(raw_goal_or_change_request=None, mode="auto", target_languages=None, project_root=None)`**
   Initialize a session (`mode="auto"` routes prompt -> Mode 1 greenfield, omitted prompt -> Mode 2 brownfield; explicit `greenfield`, `brownfield`, or `self_bootstrap` also supported).
2. **`v0x_session_status(session_id=None, project_root=None)`**
   Inspect cross-session SQLite WAL state without mutating state.
3. **`v0x_next_dispatches(session_id, project_root=None)`**
   Retrieve pending cold-start `SubAgentDispatchPacket` payloads for the active state.
4. **`v0x_submit_artifact(session_id, dispatch_id, artifact_json, project_root=None)`**
   Validate schema, execute physical hooks (Hooks 1–4), and advance the state machine idempotently.
5. **`v0x_run_sandbox_command(session_id, dispatch_id, command, ephemeral_test_files=None, build_command=None, timeout_sec=60, project_root=None)`**
   Execute an isolated external `shell=False` verification command for an active Agent 3 dispatch and emit an unforgeable `SandboxExecutionReceipt`.
6. **`v0x_submit_human_decision(session_id, decision_json, project_root=None)`**
   Submit a `HumanDecisionPayload` (`lock_v0`, `continue_refining`, `resume`, or `abort`).
7. **`v0x_privacy_check_and_publish(milestone_id, tag_name, commit_message, summary, test_command=None, dry_run=False, project_root=None)`**
   Run Hook 5 zero-exemption privacy scan and atomically publish a milestone.

---

## 3. Public Python APIs

### Autopilot & State Machine

- `v0x.core.autopilot.validate_max_steps(max_steps: int) -> int`
  Enforces a strictly positive (`> 0`) autopilot step budget, raising `ValueError` otherwise.
- `v0x.core.autopilot.run_autopilot(project_root, goal=None, *, mode="auto", driver="auto", auto_approve=True, interactive_prompt_fn=None, target_languages=None, max_steps=600, max_interactive_refinements=5) -> AutopilotSummary`
  Executes deterministic `v0 -> vn` convergence using zero-SDK pluggable drivers (note: the CLI `v0x run` defaults to `--interactive`, passing `auto_approve=False`).
- `v0x.core.state_machine.V0xStateMachine(project_root)`
  19-state SQLite WAL protocol engine backing both the CLI and MCP Server.

### Observability & Drivers

- `v0x.core.circuit_breaker.CircuitBreaker.summary_dict() -> dict[str, int]`
  Returns current circuit-breaker failure and stall counters.
- `v0x.infra.cache_ledger.CacheLedger.get_cache_stats() -> dict[str, int]`
  Returns read-only row counts across all 5 SQLite WAL ledger tables (`sessions`, `dispatches`, `test_cache`, `sandbox_receipts`, `round_history`).
- `v0x.drivers.resolve_driver(driver_spec: str) -> BaseSubAgentDriver`
  Resolves `auto`, `http`, `claude-cli`, `codex-cli`, or `mock` drivers.
- `v0x.engines.web_server.V0xDashboardServer(project_root, host="127.0.0.1", port=8765, ...)`
  Embeddable read-only HTTP + SSE live monitor server.

### Privacy & Publishing

- `v0x.infra.privacy_scanner.scan_repository_privacy(project_root) -> PrivacyScanReport`
  Runs Hook 5 zero-exemption privacy, credential, path, and symlink audit.
- `v0x.infra.git_publisher.publish_milestone(project_root, ..., dry_run=False)`
  Validates privacy & verification gates and publishes a milestone atomically.

---

## 4. Per-Project Adapter Configuration (`.v0x-adapters.yaml`)

Place an optional `.v0x-adapters.yaml` at the root of a target repository to extend file extension mappings or override default test commands:

```yaml
extensions:
  .mjs: javascript
  .mts: typescript
test_commands:
  python: ["pytest", "-q"]
  go: ["go", "test", "./..."]
```
