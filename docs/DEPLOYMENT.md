# V0x v0.2.0 Deployment & Operations Guide

## 1. Prerequisites

- Python `>= 3.11`
- Git (`>= 2.30` recommended for linked worktree support)
- `uv` (recommended for isolated tool installation and dependency syncing)
- A host AI agent (Antigravity, Claude Code, Cursor, or Codex) to orchestrate the Skill pack and spawn isolated sub-agents

## 2. Installation

```bash
# Install V0x CLI globally from the repository root
uv tool install --editable . --force

# Verify CLI installation
v0x --version
v0x --help
```

For local development and verification:

```bash
uv sync
uv run ruff check v0x tests
uv run pytest -W error -v
```

## 3. Host Skill Setup (`v0x setup`)

Install the progressive V0x Skill pack (`v0x/skill/`) non-destructively into your host agent (no MCP server configuration required):

```bash
# Global install for Antigravity (~/.gemini/config/skills/v0x/)
v0x setup --global --target antigravity --json

# Global install for all supported hosts (antigravity, claude, cursor, codex)
v0x setup --global --target all --json

# Per-project install (e.g., .agents/skills/v0x/ or .claude/skills/v0x/)
v0x setup --project --project-root <PROJECT_DIR> --target all --json

# Clean uninstall (preserves unrelated host configuration)
v0x setup --uninstall --target all --json
```

## 4. Operational Workflow (7 Atomic Commands)

```bash
# 1. Strip comments/docs, keep runtime configs, archive legacy tests
v0x strip --project-root <PROJECT_DIR> --archive-tests-dir .v0x/tests-sandbox/legacy --json

# 2. Run tests in an external OS-temp sandbox (live-e2e builds a fresh venv + preserves host proxy/CLI)
v0x sandbox --project-root <PROJECT_DIR> --pure-dir .v0x/pure \
  --overlay-dir .v0x/tests-sandbox/legacy --profile live-e2e \
  --command "python -m pytest -q" --json

# 3. Extract compact module-level pure code + 1-hop interface contracts
v0x slice --pure-dir .v0x/pure --modules <mod_a,mod_b> --with-1hop --json

# 4. Validate unified PRD Schema, compute key-level dual diff, or render HTML mindmaps
v0x prd schema --output .v0x/prd_schema.json --json
v0x prd validate .v0x/prd_v0.json --json
v0x prd diff --v0 .v0x/prd_v0.json --curr .v0x/prd_vn.json --html-out .v0x/dual_diff.html --json
v0x prd mindmap --v0 .v0x/prd_v0.json --source-dir <PROJECT_DIR> --html-out .v0x/mindmap.html --json

# 5. Track 2-round module freeze & enforce Stage-3 zero-logic-drift lock
v0x freeze check-modules --pure-dir .v0x/pure --state-file .v0x/freeze_state.json --round 1 --json
v0x freeze lock --pure-dir .v0x/pure --lock-file .v0x/freeze_lock.json --json
v0x freeze verify --target-dir <PROJECT_DIR> --lock-file .v0x/freeze_lock.json --json

# 6. CI / pre-release privacy & absolute-path gate (exits 1 on any error)
v0x privacy --project-root <PROJECT_DIR> --json
```

## 5. Operational Notes & Boundaries

- **`isolated` vs `live-e2e` sandbox profiles**:
  - `isolated` runs offline (`UV_OFFLINE=1`, `PIP_NO_INDEX=1`), strips secret env vars, and falls back to the target repo's `.venv`/`venv` before V0x's own Python.
  - `live-e2e` creates a fresh venv from `pyproject.toml` or `requirements*.txt` (surfacing missing packages immediately) while preserving host proxy variables (`ALL_PROXY`, `HTTP_PROXY`, `HTTPS_PROXY`), `PATH`, and `HOME` for real external CLI/API probes.
- Above `50 MiB`, sandbox overlay copying switches to subset mode (`__init__.py`, `INFRA_MANIFEST_GLOBS`, `RUNTIME_STATIC_ASSET_GLOBS`, and files `<= 256 KiB`).
- Inside test/fixture paths (`tests/`, `test/`, `__tests__/`, `fixtures/`, `test_*`, `*_test.*`, `conftest.py`), synthetic `pii_data` and bare PEM headers are downgraded to `warning` unless `--strict-all` is set. Real vendor credentials, local absolute paths, and unsafe symlinks remain blocking `error` everywhere.
- In CI, always run `v0x privacy --json` (it exits `1` whenever `errors_count > 0`).
