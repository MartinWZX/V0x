# V0x API Documentation

## Core MCP Tools (7)

- `v0x_init_session`: Initialize a greenfield, brownfield, auto, or self_bootstrap session.
- `v0x_session_status`: Inspect cross-session WAL state without mutation.
- `v0x_next_dispatches`: Retrieve pending cold-start SubAgentDispatchPackets.
- `v0x_submit_artifact`: Validate, run physical hooks, and advance state idempotently.
- `v0x_run_sandbox_command`: Execute external shell=False verification and emit receipt.
- `v0x_submit_human_decision`: Submit `lock_v0`, `continue_refining`, `resume`, or `abort`.
- `v0x_privacy_check_and_publish`: Run Hook 5 zero-exemption privacy gate and publish.

## Observability APIs

- `CircuitBreaker.summary_dict() -> dict[str, int]`
- `CacheLedger.get_cache_stats() -> dict[str, int]`
