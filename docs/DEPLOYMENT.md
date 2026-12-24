# V0x Deployment & Operations Guide

## 1. Prerequisites

- Python `>= 3.11`
- Git (`>= 2.30` recommended for linked worktree support)
- `uv` (recommended for isolated tool installation and dependency syncing)
- Optional local CLI drivers: `claude` or `codex` (or an OpenAI-compatible HTTP endpoint)

## 2. Installation

```bash
# Install V0x CLI globally from the repository root
uv tool install --editable .

# Verify CLI installation
v0x --version
v0x --help
```

For development and running tests locally:

```bash
uv sync
uv run pytest -q
uv run ruff check v0x tests
```

## 3. IDE Integration (`v0x setup`)

Register V0x MCP Server and Skill manifests non-destructively into Claude Code, Cursor, and Codex:

```bash
# Global registration (default)
v0x setup --target all --launcher v0x

# Per-project registration
v0x setup --project --project-root <PROJECT_DIR> --target all

# Clean uninstall (preserves unrelated user configuration)
v0x setup --uninstall --target all
```

## 4. Running Convergence Sessions

```bash
# Standalone with OpenAI-compatible HTTP endpoint
export V0X_API_BASE="https://api.example.com/v1"
export V0X_API_KEY="<TOKEN>"
export V0X_MODEL="<MODEL_NAME>"
v0x run "Build a deterministic CLI utility" --theta 98 --max-rounds 6 --stagnation-limit 2 --freeze-rounds 2

# Standalone brownfield baseline audit with live monitor
v0x run --project-root <PROJECT_DIR> --driver claude-cli --ui --ui-port 8765 --lang zh

# Offline deterministic self-test
v0x run "Build calculator" --project-root <TEMP_DIR> --driver mock --auto
```

## 5. Read-Only Live Monitor (`v0x ui`)

```bash
v0x ui --host 127.0.0.1 --port 8765 --project-root <PROJECT_DIR> --open
```

- Default binding is loopback `127.0.0.1`.
- Strictly read-only: queries `.v0x/ledger.db` with `?mode=ro` and rejects `POST`, `PUT`, `PATCH`, and `DELETE` with HTTP `405`.
- Keep single-session-per-repo sequential execution during final `release-merge` operations.

## 6. Operational Constraints & Known Boundaries

- Callers should sanitize host environment variables before invoking `v0x` (the sandbox strips keys matching `_SECRET_ENV_RE` and sets offline ecosystem env vars).
- Above `50 MiB`, sandbox overlay copying switches to subset mode (`__init__.py`, `INFRA_MANIFEST_GLOBS`, `RUNTIME_STATIC_ASSET_GLOBS`, and files `<= 256 KiB`).
- Existing repositories (`brownfield` / `self_bootstrap`) must have a clean Git working tree before initializing a session.
- Always run the zero-exemption privacy check prior to publishing:

```bash
v0x publish --dry-run --json
```
