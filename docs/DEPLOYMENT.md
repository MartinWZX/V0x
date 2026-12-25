# V0x v0.2.0 Deployment & Operations Guide

## 1. Prerequisites

- Python `>= 3.11`
- Git (`>= 2.30` recommended for linked worktree support)
- `uv` (recommended for isolated tool installation and dependency syncing)
- A host AI agent (Antigravity, Claude Code, Cursor, or Codex) to orchestrate the Skill pack and spawn fresh isolated sub-agents

## 2. Installation (One-Line Options)

```bash
# Option 1: Universal Agent Skills CLI (auto-discovers skills.sh.json)
npx skills add MartinWZX/V0x -g

# Option 2: Zero-clone uvx bootstrap (installs persistent CLI + all global agent skills)
uvx --from git+https://github.com/MartinWZX/V0x.git v0x setup --install-cli

# Option 3: One-line shell installer
curl -fsSL https://raw.githubusercontent.com/MartinWZX/V0x/main/install.sh | bash

# Option 4: Local editable developer install
uv tool install --editable . --force
v0x --version
```

For local development and verification:

```bash
uv sync
uv run ruff check v0x tests
uv run pytest -W error -v
```

## 3. Host Skill Setup (`v0x setup`)

Install the progressive V0x Skill pack (`v0x/skill/`) non-destructively into your host agent (enabling `/v0x` in Antigravity, Claude Code, and Cursor, and `$v0x` in Codex — zero MCP configuration required):

```bash
# Global install for Antigravity (~/.gemini/config/skills/v0x/)
v0x setup --global --target antigravity --json

# Global install for all supported hosts (antigravity, claude, cursor, codex)
v0x setup --global --target all --json

# Per-project install (.agents/skills/v0x/, .claude/skills/v0x/, .cursor/skills/v0x/, AGENTS.md)
v0x setup --project --project-root <PROJECT_DIR> --target all --json

# Clean uninstall (preserves unrelated host configuration)
v0x setup --uninstall --target all --json
```

## 4. Operational Workflow (7 Atomic Commands)

```bash
# 0. Auto-detect Entry A (greenfield) vs Entry B (brownfield)
v0x strip --project-root <PROJECT_DIR> --detect-only --json

# 1. Strip comments/docs into pure-baseline worktree, preserve runtime configs, archive legacy tests
v0x strip --project-root <PROJECT_DIR> --worktree \
  --archive-tests-dir .v0x/tests-sandbox/legacy \
  --commit-message "chore(v0x): pure-baseline r0" --json

# 1b. Stage-2 per-round in-place pure-code purification + stub gate + snapshot commit
v0x strip --project-root .v0x/worktrees/cli/pure-baseline --output-dir .v0x/pure \
  --sync-worktree --prune-dead --detect-stubs --fail-on-stubs \
  --commit-message "chore(v0x): pure-baseline round-1" --json

# 2. Run tests in an external OS-temp sandbox (--strict-tests enforces anti-fabrication)
v0x sandbox --project-root <PROJECT_DIR> --pure-dir .v0x/pure \
  --overlay-dir .v0x/tests-sandbox/five_tier --profile isolated --strict-tests \
  --command "python -m pytest -q" --json

# 3. Extract pure-code slices + 1-hop contracts (tracks added/modified/deleted modules)
v0x slice --pure-dir .v0x/pure --project-root .v0x/worktrees/cli/pure-baseline \
  --since HEAD~1 --with-1hop --output-file .v0x/slice_r2.json --json

# 4. Unified PRD Schema, validation, incremental merge, key-level Dual-Diff & read-only HTML mindmap
v0x prd schema --output .v0x/prd_schema.json --json
v0x prd validate .v0x/prd_v0.json --json
v0x prd merge --base .v0x/prd_v1.json --patch .v0x/prd_patch_r2.json \
  --slice-file .v0x/slice_r2.json --version-tag v2 --output .v0x/prd_v2.json --json
v0x prd diff --v0 .v0x/prd_v0.json --prev .v0x/prd_v1.json --curr .v0x/prd_v2.json \
  --pure-dir .v0x/pure --freeze-state .v0x/freeze_state.json \
  --judge-slice-out .v0x/judge_slice_r2.json --html-out .v0x/v0x_report.html --json
v0x prd mindmap --v0 .v0x/prd_v0.json --vn .v0x/prd_v2.json \
  --diff-report .v0x/dual_diff_r2.json --source-dir <PROJECT_DIR> \
  --html-out .v0x/v0x_report.html --json

# 5. Track 2-round module freeze, Stage-3 lock + three-set sync, and Hook 4 AST verify
v0x freeze check-modules --pure-dir .v0x/pure --state-file .v0x/freeze_state.json --verify-only --json
v0x freeze lock --pure-dir .v0x/pure --lock-file .v0x/freeze_lock.json --sync-to <PROJECT_DIR> --json
v0x freeze verify --target-dir <PROJECT_DIR> --lock-file .v0x/freeze_lock.json --json

# 6. Cleanup temp sandboxes & run Hook 5 privacy gate (exits 1 on any error)
v0x sandbox --cleanup --project-root <PROJECT_DIR> --json
v0x privacy --project-root <PROJECT_DIR> --json
```

## 5. Operational Notes & Boundaries

- **`isolated` vs `live-e2e` sandbox profiles**:
  - `isolated` runs offline (`UV_OFFLINE=1`, `PIP_NO_INDEX=1`), strips secret env vars, and falls back to the target repo's `.venv`/`venv` before V0x's own Python.
  - `live-e2e` creates a fresh venv from `pyproject.toml` or `requirements*.txt` (surfacing missing packages immediately) while preserving host proxy variables (`ALL_PROXY`, `HTTP_PROXY`, `HTTPS_PROXY`), `PATH`, and `HOME` for real external CLI/API probes.
- Above `50 MiB`, sandbox overlay copying switches to subset mode (`__init__.py`, `INFRA_MANIFEST_GLOBS`, `RUNTIME_STATIC_ASSET_GLOBS`, and files `<= 256 KiB`).
- Inside test/fixture paths (`tests/`, `test/`, `__tests__/`, `fixtures/`, `test_*`, `*_test.*`, `conftest.py`), synthetic `pii_data` and bare PEM headers are downgraded to `warning` unless `--strict-all` is set. Real vendor credentials, local absolute paths, and unsafe symlinks remain blocking `error` everywhere.
- In CI, always run `v0x privacy --json` (it exits `1` whenever `errors_count > 0`).
