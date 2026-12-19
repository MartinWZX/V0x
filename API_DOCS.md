# V0x API Documentation

## Core MCP Tools (7)

- `v0x_init_session`: Initialize a session (`mode="auto"` routes prompt -> Mode 1 greenfield, omitted prompt -> Mode 2 brownfield; explicit `greenfield`, `brownfield`, or `self_bootstrap` also supported).
- `v0x_session_status`: Inspect cross-session WAL state without mutation.
- `v0x_next_dispatches`: Retrieve pending cold-start SubAgentDispatchPackets.
- `v0x_submit_artifact`: Validate, run physical hooks, and advance state idempotently.
- `v0x_run_sandbox_command`: Execute external shell=False verification and emit receipt.
- `v0x_submit_human_decision`: Submit `lock_v0`, `continue_refining`, `resume`, or `abort`.
- `v0x_privacy_check_and_publish`: Run Hook 5 zero-exemption privacy gate and publish.

## Observability & Autopilot APIs

- `CircuitBreaker.summary_dict() -> dict[str, int]`
- `CacheLedger.get_cache_stats() -> dict[str, int]`
- `validate_max_steps(max_steps: int) -> int`: Enforce strictly positive (`> 0`) autopilot step budget, raising `ValueError` otherwise.
- `run_autopilot(project_root, goal, ..., max_steps=600) -> AutopilotSummary`: Execute deterministic V0-to-Vn convergence using zero-SDK pluggable drivers.
