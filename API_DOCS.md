# V0x v0.2.0 CLI & API Reference

V0x v0.2.0 exposes **7 deterministic atomic CLI commands** (zero LLM SDK, zero MCP Server). Every command accepts `--json` and exits with code `1` on validation, syntax, test, AST drift, or privacy errors.

---

## 1. `v0x strip`

Strip comments, docstrings, docs, and bundled tests into a clean pure-code directory and execute Hook 1 syntax validation.

```bash
v0x strip --project-root <dir> [--output-dir <dir>] [--archive-tests-dir <dir>] \
  [--worktree] [--worktree-branch v0x/pure-baseline] \
  [--prune-dead | --no-prune-dead] [--detect-stubs | --no-detect-stubs] \
  [--extra-asset <relpath>]... [--json]
```

Runtime contracts preserved automatically include `pyproject.toml`, `requirements*.txt`, `package.json`, `go.mod`, `Cargo.toml`, `pytest.ini`, `tox.ini`, `config.yaml`/`config.yml`, `.env.example`/`.sample`/`.template`, `run.sh`, `scripts/*.sh`, plus `.proto`/`.graphql`/`.sql`/`openapi*.yaml`/`routes*.json`.

---

## 2. `v0x slice`

Extract compact module-level pure-code slices with optional 1-hop upstream/downstream public interface contracts.

```bash
# Index summary only
v0x slice --pure-dir <dir> --json

# Slice specific modules with 1-hop neighbor contracts
v0x slice --pure-dir <dir> --modules mod_a.py,mod_b.py --with-1hop [--output-file <path>] --json

# Slice modules changed since a git ref
v0x slice --pure-dir <dir> --project-root <repo> --since HEAD~1 --with-1hop --json
```

---

## 3. `v0x sandbox`

Run a verification command (`shell=False`) inside an external OS-temp sandbox directory with zero-tampering hash verification on `pure-dir`.

```bash
v0x sandbox --command "<cmd>" [--project-root <dir>] [--pure-dir .v0x/pure] \
  [--profile isolated|live-e2e] [--overlay-dir <dir>] \
  [--ephemeral-files <json|@file|->] [--build-command "<cmd>"] \
  [--timeout-sec 120] [--json]
```

- **`isolated` (default)**: Offline env (`UV_OFFLINE=1`, `PIP_NO_INDEX=1`), isolated `HOME`, strips secret env vars; falls back to target repo `.venv`/`venv` before V0x's Python.
- **`live-e2e`**: Builds a fresh venv from `pyproject.toml` or `requirements*.txt` (exposing missing packages immediately), preserves host proxies (`ALL_PROXY`, `HTTP_PROXY`, `HTTPS_PROXY`), `PATH`, and `HOME` for real external CLI/API tests.

---

## 4. `v0x prd`

Subcommands:
- `v0x prd schema [--output <path>] [--json]` — Export unified PRD JSON Schema (`1.0`).
- `v0x prd validate <prd.json> [--json]` — Validate against `PRDSpec` (exits `1` on schema errors).
- `v0x prd diff --v0 <v0.json> --curr <vn.json> [--prev <vn_1.json>] [--pure-dir <dir>] [--freeze-state <json>] [--round 1] [--theta 98.0] [--html-out <path>] [--repo-root <dir>] [--json]` — Compute key-level dual diff, alignment score, frozen module status, and optional read-only Dual-Diff HTML.
- `v0x prd mindmap --v0 <v0.json> --html-out <path> [--source-dir <dir>] [--repo-root <dir>] [--label <str>] [--json]` — Render read-only PRD blueprint (`v0` only) or full AST traceability mindmap (`--source-dir`).

---

## 5. `v0x freeze`

Subcommands:
- `v0x freeze check-modules --pure-dir <dir> --state-file <json> [--passed-modules <csv>] [--round 1] [--freeze-rounds 2] [--json]` — Track consecutive unchanged passing rounds and report frozen module IDs.
- `v0x freeze lock --pure-dir <dir> --lock-file <json> [--extra-asset <relpath>]... [--json]` — Capture `FreezeLockRecord` (canonical module/entity AST hashes + static-asset hash).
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
  [--uninstall] [--project-root <dir>] [--json]
```

- `antigravity`: installs full `v0x/skill/` directory to `<home>/.gemini/config/skills/v0x/` or `<root>/.agents/skills/v0x/`.
- `claude`: installs full `v0x/skill/` directory to `<home>/.claude/skills/v0x/` or `<root>/.claude/skills/v0x/`.
- `cursor`: installs `.cursor/rules/v0x.mdc`.
- `codex`: upserts marked V0x block in `.codex/AGENTS.md` or `<root>/AGENTS.md`.
