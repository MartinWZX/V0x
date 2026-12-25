# V0x v0.2.0 CLI & API Reference

V0x v0.2.0 exposes **7 deterministic atomic CLI commands** (zero LLM SDK, zero MCP Server). Every command accepts `--json` and exits with code `1` on validation, syntax, stub, freeze, test, AST drift, or privacy errors.

---

## 1. `v0x strip`

Auto-detect workspace entry (`greenfield` vs `brownfield`), strip comments/docstrings/docs/bundled tests/inline Rust tests into pure code, manage the isolated `pure-baseline` Git worktree, and run Hook 1 syntax validation.

```bash
# Auto-detect Entry A (greenfield) vs Entry B (brownfield)
v0x strip --project-root . --detect-only --json

# Initial strip + pure-baseline worktree bootstrap + legacy test archive
v0x strip --project-root . [--output-dir .v0x/pure] [--archive-tests-dir .v0x/tests-sandbox/legacy] \
  [--worktree] [--allow-empty] [--worktree-branch v0x/pure-baseline] \
  [--commit-message "chore(v0x): pure-baseline r0"] [--extra-asset <relpath>]... [--json]

# Stage-2 per-round in-place pure-code purification + snapshot commit + stub gate
v0x strip --project-root .v0x/worktrees/cli/pure-baseline --output-dir .v0x/pure \
  --sync-worktree --prune-dead --detect-stubs --fail-on-stubs \
  --commit-message "chore(v0x): pure-baseline round-1" --json
```

Runtime contracts preserved automatically include `pyproject.toml`, `requirements*.txt`, `package.json`, `go.mod`, `Cargo.toml`, `pytest.ini`, `tox.ini`, `config.yaml`/`config.yml`, `.env.example`/`.sample`/`.template`, `run.sh`, `scripts/*.sh`, plus `.proto`/`.graphql`/`.sql`/`openapi*.yaml`/`routes*.json`.

---

## 2. `v0x slice`

Extract compact module-level pure-code slices with optional 1-hop upstream/downstream public interface contracts. With `--since`, tracks `added_modules`, `modified_modules`, `deleted_modules`, and `impacted_1hop_modules`, automatically selecting `full_small_repo` vs `incremental_diff_1hop`.

```bash
# Index summary only
v0x slice --pure-dir .v0x/pure --json

# Slice specific modules with 1-hop neighbor contracts
v0x slice --pure-dir .v0x/pure --modules mod_a.py,mod_b.py --with-1hop [--output-file <path>] --json

# Slice pure-code diff since previous round commit inside pure-baseline worktree
v0x slice --pure-dir .v0x/pure --project-root .v0x/worktrees/cli/pure-baseline \
  --since HEAD~1 [--changed-only] [--full-threshold-modules 12] [--full-threshold-chars 48000] \
  --with-1hop [--output-file .v0x/slice_r2.json] --json
```

---

## 3. `v0x sandbox`

Run a verification command (`shell=False`) inside an external OS-temp sandbox directory with zero-tampering hash verification on `pure-dir` and anti-fabrication guards.

```bash
v0x sandbox --command "<cmd>" [--project-root <dir>] [--pure-dir .v0x/pure] \
  [--profile isolated|live-e2e] [--overlay-dir <dir>] \
  [--ephemeral-files <json|@file|->] [--build-command "<cmd>"] \
  [--strict-tests] [--allow-empty-tests] [--target-symbol <sym>]... \
  [--session-id adhoc] [--timeout-sec 120] [--json]

# Cleanup temporary OS-temp sandbox directory for a session
v0x sandbox --cleanup --project-root . [--session-id adhoc] --json
```

- **`isolated` (default)**: Offline env (`UV_OFFLINE=1`, `PIP_NO_INDEX=1`), isolated `HOME`, strips secret env vars; falls back to target repo `.venv`/`venv` before V0x's Python.
- **`live-e2e`**: Builds a fresh venv from `pyproject.toml` or `requirements*.txt` (exposing missing packages immediately), preserves host proxies (`ALL_PROXY`, `HTTP_PROXY`, `HTTPS_PROXY`), `PATH`, and `HOME` for real external CLI/API tests.
- **`--strict-tests`**: Enforces hard exit `1` on `zero_tests_executed_detected`, `detected_skip_markers` (`@pytest.mark.skip`, `xfail`, `it.skip`, `#[ignore]`, `@Disabled`), empty output, or missing real import/invocation (`echo PASS`, `python -c "print('ok')"`).

---

## 4. `v0x prd`

Subcommands:
- `v0x prd schema [--output <path>] [--json]` — Export unified PRD JSON Schema (`1.0`).
- `v0x prd validate <prd.json> [--json]` — Validate against `PRDSpec` (exits `1` on schema errors).
- `v0x prd merge --base <base.json> [--patch <patch.json>]... [--slice-file <slice.json>] [--deleted-modules <csv>] --version-tag <tag> [--source-mode <mode>] --output <out.json> [--json]` — Deterministically splice incremental module PRD patches, prune deleted modules, and clean dangling dependencies/calls/flows.
- `v0x prd diff --v0 <v0.json> --curr <vn.json> [--prev <vn_1.json>] [--pure-dir <dir>] [--freeze-state <json>] [--judgments <batch.json>] [--judge-slice-out <slice.json>] [--history-report <prev_diff.json>]... [--round 1] [--theta 98.0] [--html-out .v0x/v0x_report.html] [--repo-root <dir>] [--json]` — Compute key-level Dual-Diff, stub gate (when `--pure-dir` set), optional Agent 4 semantic equivalence reconciliation (`--judgments`, never overriding structural/stub diffs), alignment score, frozen module status, and upsert into the unified single-HTML workbench (preserving prior rounds, blueprint, and mindmap).
- `v0x prd mindmap --v0 <v0.json> --html-out .v0x/v0x_report.html [--vn <vn.json>] [--diff-report <diff.json>] [--source-dir <dir>] [--repo-root <dir>] [--label <str>] [--json]` — Render/update the unified single-HTML workbench with the read-only `PRD V0x` blueprint (`v0` only) or Stage-3 full AST traceability mindmap (`--source-dir`, including types, functions, member fields, globals, and local variables), preserving existing blueprint and switchable iteration rounds.

---

## 5. `v0x freeze`

Subcommands:
- `v0x freeze check-modules --pure-dir <dir> --state-file <json> [--verify-only] [--passed-modules <csv>] [--failed-modules <csv>] [--force-unfreeze <csv>] [--round 1] [--freeze-rounds 2] [--json]` — Hook 3 frozen-module immutability guard (exits `1` if any frozen module was mutated/deleted) and 2-round module stability freeze tracker.
- `v0x freeze lock --pure-dir <dir> --lock-file <json> [--sync-to <repo_root>] [--extra-asset <relpath>]... [--json]` — Capture `FreezeLockRecord` (canonical module/entity AST hashes + static-asset hash) and optionally perform Stage-3 three-set sync back to `<repo_root>` (copying converged pure files and removing pruned obsolete files while preserving docs/tests).
- `v0x freeze verify --target-dir <dir> --lock-file <json> [--json]` — Hook 4: re-strip `target-dir` and verify zero executable logic or static-asset drift (exits `1` on any drift).

---

## 6. `v0x privacy`

```bash
v0x privacy [--project-root <dir>] [--paths <csv>] [--staged] [--strict-all] [--json]
```

- Returns `PrivacyScanReport` containing `passed`, `errors_count`, `warnings_count`, and `violations`.
- Inside test/fixture paths (`tests/`, `test/`, `__tests__/`, `fixtures/`, `test_*`, `*_test.*`, `conftest.py`), synthetic `pii_data` and bare PEM header assertions are graded as `warning` (non-blocking) unless `--strict-all` is set.
- Real vendor credentials, local absolute paths, and unsafe symlinks remain `error` everywhere.
- **Always exits `1` when `passed == false`.**

---

## 7. `v0x setup`

```bash
v0x setup [--global | --project] [--target antigravity|claude|cursor|codex|all] \
  [--install-cli] [--cli-source <url_or_path>] [--uninstall] [--project-root <dir>] [--json]
```

- `--install-cli`: Installs the persistent `v0x` CLI binary via `uv tool install --force` (or `pipx` fallback) before registering Skills — enabling single-command `uvx --from git+https://github.com/MartinWZX/V0x.git v0x setup --install-cli`.
- `antigravity`: installs full `v0x/skill/` directory to `<home>/.gemini/config/skills/v0x/` or `<root>/.agents/skills/v0x/` (explicit `/v0x`).
- `claude`: installs full `v0x/skill/` directory to `<home>/.claude/skills/v0x/` or `<root>/.claude/skills/v0x/` (explicit `/v0x`).
- `cursor`: installs full `v0x/skill/` directory to `<home>/.cursor/skills/v0x/` or `<root>/.cursor/skills/v0x/` (explicit `/v0x`).
- `codex`: installs full `v0x/skill/` directory to `<home>/.codex/skills/v0x/` (or `<root>/.agents/skills/v0x/`) AND upserts marked V0x block in `.codex/AGENTS.md` or `<root>/AGENTS.md` (explicit `$v0x` & `/skills`).
