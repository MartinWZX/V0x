# V0x

*From rock-solid `v0` to verified convergence across any language.*

V0x is a universal, language-agnostic, zero-LLM-SDK deterministic AI engineering harness delivered as a Model Context Protocol (MCP) Server, Agent Skill, and one-command autonomous CLI.

## Zero-Friction Quickstart

1. **Install & register once globally**:

```bash
uv tool install v0x
v0x setup
```

2. **Run in Mode 1 (from prompt, 0-to-1) or Mode 2 (existing project, no prompt needed)** — no manual `git init` required:

- **In Claude Code / Cursor / Codex**: describe what you want to build (Mode 1), or ask V0x to audit/establish `v0` on the current repository (Mode 2).
- **In your terminal**:

```bash
# Mode 1 (with prompt -> greenfield 0-to-1):
v0x "Build a deterministic CLI calculator"

# Mode 2 (no prompt -> existing project reverse-engineered into first v0 baseline):
v0x run --project-root /path/to/existing-project
```

## Core Architecture

- **Zero LLM Provider SDKs**: Pure deterministic orchestration (`v0x/core/`), Tree-sitter 8-language AST engine (`python`, `typescript`, `javascript`, `go`, `rust`, `java`, `c`, `cpp` + `.v0x-adapters.yaml`), external `shell=False` sandboxes with 6-layer anti-fabrication verification, and stdlib `urllib` / local CLI drivers.
- **Physical Safety Gates**: Session-isolated Git worktrees, full-repository 4D freeze closures, SQLite WAL anti-poisoning 4-tuple cache, OS-locked 3-set algebra `release-merge`, and zero-exemption privacy scanning.
- **Self-Bootstrapped Audit**: Verified end-to-end on V0x itself (including post-M8 autopilot, zero-SDK drivers, and global setup across all 34 modules) with interactive architecture mindmap at `docs/bootstrap_audit/mindmap.html` and audit report at `docs/bootstrap_audit/bootstrap_audit_report.json`.

## Development

```bash
uv sync
uv run pytest
```

## Privacy & Security

All documentation and examples strictly use placeholders such as `<HOME_DIR>`, `<PRIVATE_IP>`, and `<TOKEN>` rather than host paths or real credentials.
