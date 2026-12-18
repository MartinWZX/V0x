# V0x

*From rock-solid `v0` to verified convergence across any language.*

V0x is a universal, language-agnostic, zero-LLM-SDK deterministic AI engineering harness delivered as a Model Context Protocol (MCP) Server, Agent Skill, and CLI workflow.

## Core Design Principles

- **Zero LLM Provider SDKs**: Pure deterministic orchestration, AST analysis, sandbox execution, and verification gates driven by your host AI coding agent or pluggable local/HTTP drivers.
- **Language-Agnostic Multi-Language AST Engine**: Built on precompiled `tree-sitter` grammars covering `python`, `typescript`, `javascript`, `go`, `rust`, `java`, `c`, and `cpp` (plus `.v0x-adapters.yaml` extensions).
- **Deterministic Physical Gates**: Worktree isolation, four-dimensional full-repository freeze closures, external `shell=False` sandboxes, six-layer anti-fabrication verification, and zero-exemption privacy scanning.

## Development Setup

```bash
uv sync
uv run pytest
```

## Privacy & Security

All public documentation and examples strictly use placeholders such as `<HOME_DIR>`, `<PRIVATE_IP>`, and `<TOKEN>` rather than real host paths or credentials.

## Self-Bootstrapped Observability

- `CircuitBreaker.summary_dict()` exposes structured convergence health counters.
- `CacheLedger.get_cache_stats()` provides read-only row counts across all 5 SQLite WAL tables.
- Interactive architecture mindmap & audit report: `docs/bootstrap_audit/mindmap.html`.
