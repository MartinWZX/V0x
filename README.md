# V0x

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)
[![Skill-First](https://img.shields.io/badge/Architecture-Skill--First%20%2B%20Atomic%20CLI-10B981.svg)](API_DOCS.md)
[![Zero LLM SDK](https://img.shields.io/badge/LLM%20SDK-Zero%20Dependency-6366F1.svg)](pyproject.toml)

**English** | [简体中文](README.zh-CN.md)

*Skill-First deterministic atomic toolkit for pure-code auditing, dual-profile testing, AST freeze locking, and privacy gating.*

V0x v0.2.0 uses a pure **Skill + Atomic CLI** dual-layer architecture (**zero LLM SDK, zero MCP Server**): **reasoning, orchestration, and isolated sub-agent scheduling** live natively in your host AI agent via progressive Agent Skills, while **physical isolation, AST enforcement, sandbox execution, and privacy gating** converge into 7 deterministic atomic CLI commands backed by Tree-sitter across 8 languages (Python, TypeScript, JavaScript, Go, Rust, Java, C, and C++).

> Looking for the full file inventory and step-by-step walkthrough? See the [Complete User Guide (zh-CN)](docs/USER_GUIDE.md).

---

## Architecture

![V0x v0.2.0 Skill-First + Deterministic Atomic CLI Architecture](docs/assets/V0x-Arch-En.svg)

- **Upper Layer (`v0x/skill/`)**: Full progressive-disclosure Agent Skill (`SKILL.md` + `references/*.md`) installed natively into **Antigravity**, **Claude Code**, **Cursor**, and **Codex**. Simply invoke **`/v0x`** (or `/v0x <goal>`, **`$v0x`** in Codex) with zero upfront flags — the AI takes over workspace detection, Grill-me clarification (including alignment threshold $\theta$ and boundaries), `PRD V0x` locking, convergence, and delivery.
- **Lower Layer (`v0x` CLI)**: 7 deterministic atomic commands with structured `--json` output and strict non-zero exit codes on failures:
  1. `v0x strip` — Auto-entry detection (`--detect-only`), Tree-sitter pure-code stripping (including Rust inline `#[cfg(test)]`), isolated `pure-baseline` Git worktree sync/commit (`--worktree`, `--sync-worktree`, `--commit-message`), stub gate (`--fail-on-stubs`), legacy test archiving (`--archive-tests-dir`), and Hook 1 syntax validation.
  2. `v0x slice` — Compact module-level pure-code slices + 1-hop interface contracts (`--modules`, `--since`, `--all`), tracking added/modified/deleted modules with automatic small-repo full vs large-repo diff+1-hop branching.
  3. `v0x sandbox` — External OS-temp sandbox runner (`--profile isolated|live-e2e`) with `--strict-tests` anti-fabrication guards (0-test, skip/xfail, no-import, `--target-symbol`) and `--cleanup`.
  4. `v0x prd schema | validate | merge | diff | mindmap` — Unified PRD Schema (`1.0`), incremental module splicing (`merge`), key-level Dual-Diff + Agent 4 `--judgments` semantic reconciliation + stub gate + read-only HTML, and blueprint / full traceability mindmap (`--vn`, `--diff-report`).
  5. `v0x freeze check-modules | lock | verify` — Hook 3 frozen-module immutability guard (`--verify-only`) + 2-round freeze tracking, Stage-3 `lock --sync-to .` three-set sync, and Hook 4 canonical AST zero-logic-drift verification.
  6. `v0x privacy` — Hook 5 credential, PII, and local absolute-path scanner (test fixtures downgraded to `warning` unless `--strict-all`; exits `1` on any `error`).
  7. `v0x setup` — Install/uninstall the full `/v0x` (`$v0x`) Skill pack + optional `--install-cli` bootstrap.

---

## 1. Download & Installation

### Prerequisites

- Python `>= 3.11` (3.11 / 3.12 / 3.13)
- Git (`>= 2.30` recommended for linked `pure-baseline` worktrees)
- `uv` (recommended: `curl -LsSf https://astral.sh/uv/install.sh | sh`) or `pipx` / `npx`
- A host AI coding agent (Antigravity, Claude Code, Cursor, OpenAI Codex, etc.)

### Option 1: Universal Agent Skills Manager (`npx skills` — Recommended, No `git clone`)

This repo ships a standard [skills.sh.json](skills.sh.json) manifest for the mainstream `skills` CLI:

```bash
# Install globally across all detected AI coding agents (Claude Code, Cursor, Codex, Antigravity, etc.)
npx skills add MartinWZX/V0x -g

# Or target a specific agent (-a cursor, -a claude-code, -a codex) or project scope (omit -g)
npx skills add MartinWZX/V0x
```

> On your first `/v0x` run, `SKILL.md` includes a built-in CLI auto-bootstrap check: if `v0x` is not yet on `PATH`, the agent installs it automatically via `uv tool install` (or runs via `uvx`).

### Option 2: Zero-Clone `uvx` All-in-One Bootstrap (CLI + All Agent Skills in 1 Command)

```bash
uvx --from git+https://github.com/MartinWZX/V0x.git v0x setup --install-cli
```

### Option 3: `curl | bash` One-Liner Installer

```bash
curl -fsSL https://raw.githubusercontent.com/MartinWZX/V0x/main/install.sh | bash
```

> Customize via environment variables, e.g.: `V0X_TARGET=claude curl -fsSL https://raw.githubusercontent.com/MartinWZX/V0x/main/install.sh | bash`.

### Option 4: Local Git Clone & Editable Dev Install

```bash
git clone https://github.com/MartinWZX/V0x.git && cd V0x
uv tool install --editable . --force
v0x setup --global --target all --json
```

### Verify Installation

```bash
v0x --version
v0x --help
python -m v0x --version
```

<details>
<summary>Single-Host Target / Project Scope / Upgrade & Clean Uninstall</summary>

```bash
# Install for a single host (antigravity | claude | cursor | codex | all)
v0x setup --global --target claude --json

# Project-scoped install (share with teammates via Git)
v0x setup --project --project-root <PROJECT_DIR> --target all --json

# Upgrade CLI + global skills to latest main
uvx --from git+https://github.com/MartinWZX/V0x.git v0x setup --install-cli

# Clean non-destructive uninstall (skills + CLI)
v0x setup --global --uninstall --target all --json
uv tool uninstall v0x
```
</details>

---

## 2. End-to-End Usage Walkthrough

V0x supports both **Explicit Skill Invocation (`/v0x` or `$v0x` — Recommended)** and **Implicit Natural-Language Activation (Progressive Disclosure)**.

### Step 1: Enter Your Target Project & Invoke `/v0x` (3 Zero-Flag Scenarios)

Inside any target project chat, simply type **`/v0x`** (or **`$v0x`** in Codex) — **no upfront threshold or mode flags are needed**:

```text
# Scenario 1 (Empty folder, 0→1 greenfield build): pass your goal
/v0x Build a CLI task manager with Markdown export

# Scenario 2 (Existing repo, pure takeover): bare /v0x
/v0x

# Scenario 3 (Existing repo + new feature/refactor): reverse existing code FIRST, then fuse with your prompt
/v0x Add JWT auth middleware to this service and remove legacy BasicAuth

# Optional lightweight shortcut (read-only health audit without full convergence)
/v0x audit
```

### Step 2: Auto-Detection, Phase 0 Baseline & Stage 1 `PRD V0x` Confirmation

- **Stage 0**: Automatically runs `v0x strip --project-root . --detect-only --json` to route Entry A (`greenfield`) vs Entry B (`brownfield`).
- **Phase 0 (Entry B only)**: Strips pure code into `.v0x/pure`, initializes the isolated `.v0x/worktrees/cli/pure-baseline` worktree, archives legacy tests under `.v0x/tests-sandbox/legacy`, and runs a `live-e2e` sandbox baseline check.
- **Stage 1**:
  - For existing repos, a fresh blind **Agent 3** first reverse-engineers `.v0x/prd_baseline.json` solely from pure code (never leaking your new prompt, comments, or docs). If you provided a prompt, it is then fused with the baseline PRD to surface deltas and conflicts.
  - Runs interactive **CLI Grill-me** (every question offers explicit options + 1 recommended choice), folding **alignment threshold $\theta$** (default `95%–98%`) and positive/negative boundaries together.
  - Validates `.v0x/prd_v0.json` and renders read-only HTML blueprint into the single workbench **`.v0x/v0x_report.html`** for your explicit confirmation before coding begins.

### Step 3: Stage 2 Worktree-Anchored Pure-Code Convergence (`V1 → ... → VN`)

Every round operates directly inside `.v0x/worktrees/cli/pure-baseline`:
1. **In-place purification & snapshot commit**: `v0x strip --sync-worktree --prune-dead --detect-stubs --fail-on-stubs --commit-message ...` (blocks stub/placeholder code).
2. **Hook 3 freeze guard + 3-window 5-tier tests**: Persists tests under `.v0x/tests-sandbox/five_tier/` and executes `L1/L2`, `L3/L4` (`isolated`), and pure black-box `L5` E2E (`live-e2e`) with `--strict-tests`. Modules unchanged and passing for 2 consecutive rounds lock into `frozen_module_ids`.
3. **Blind reverse `PRD Vn`**: Full slice on small repos; `v0x slice --since HEAD~1 --with-1hop` + `v0x prd merge` on large repos (pruning deleted modules).
4. **Key-level Dual-Diff + semantic reconciliation + single HTML**: Runs `v0x prd diff`; when needed, isolated **Agent 4** reconciles free-text wording equivalence via `--judgments` (never overriding structural, dependency, or stub diffs) and upserts the round into **`.v0x/v0x_report.html`** with in-HTML round switching.
5. **Bidirectional patching & exit**: Fresh **Agent 2** implements gaps or prunes redundancies (keeping frozen modules read-only) until `adjacent_steady_state == true`, `alignment_score >= theta`, and all 5 test tiers pass with zero stubs.

### Step 4: Stage 3 AST Freeze Lock, Docs Hydration & Final Delivery

1. `v0x freeze lock --pure-dir .v0x/pure --lock-file .v0x/freeze_lock.json --sync-to . --json` snapshots canonical AST hashes and applies three-set sync back to the target workspace (preserving human-written docs and tests).
2. Fresh **Agent 6** hydrates documentation (in Entry B, protects mature docs and updates only drifted sections).
3. `v0x freeze verify` (Hook 4) enforces zero executable AST or static-asset drift.
4. Delivers the 5-tier test suite, runs `v0x sandbox --cleanup`, enforces `v0x privacy --project-root . --json` (Hook 5), and updates **`.v0x/v0x_report.html`** with the final traceability mindmap tab.

### Per-Agent Installation Paths & Trigger Reference

| Agent | Global Skill Path | Project Skill Path | Explicit Invocation |
| :--- | :--- | :--- | :--- |
| **Antigravity** | `~/.gemini/config/skills/v0x/` | `<PROJECT_DIR>/.agents/skills/v0x/` | Type **`/v0x`** or **`/v0x <goal>`** (renders skill pill & automates full workflow) |
| **Claude Code** | `~/.claude/skills/v0x/` | `<PROJECT_DIR>/.claude/skills/v0x/` | Type **`/v0x`** or **`/v0x <goal>`** (passes `$ARGUMENTS` into auto-routed workflow) |
| **Cursor** | `~/.cursor/skills/v0x/` | `<PROJECT_DIR>/.cursor/skills/v0x/` | Type **`/v0x`** or **`/v0x <goal>`** in Cursor Agent chat (native Agent Skill menu) |
| **OpenAI Codex** | `~/.codex/skills/v0x/` + `~/.codex/AGENTS.md` | `<PROJECT_DIR>/.agents/skills/v0x/` + `AGENTS.md` | Type **`$v0x`** or **`$v0x <goal>`** (manage skills via `/skills`) |
| **Other AI Agents**<br>(Gemini CLI, OpenCode, Windsurf, Cline, Roo Code, Copilot, Aider) | Auto-routed by `npx skills add MartinWZX/V0x -g` | `<PROJECT_DIR>/.agents/skills/v0x/` or `AGENTS.md` | Use `/v0x` in `.agents/skills/`-compatible hosts, or reference `SKILL.md` / `AGENTS.md` with `v0x` on `PATH` |

> You can also activate V0x implicitly with natural language (e.g., *"Use the V0x workflow to take over this repo with theta=98%"* or *"Run a 1-hop pure-code blind audit and privacy check"*).

**Unified Single Read-Only HTML Artifact (open directly in any browser)**:
- `.v0x/v0x_report.html` — Single self-contained HTML workbench across the whole lifecycle with top-level tabs (**PRD v0 Blueprint**, **Iteration Diffs** with in-HTML round switcher across Round 1..N, and **Traceability Mindmap**: `PRD V0x` ↔ `PRD VN` → Submodules → Modules → Types → Functions/Methods → Fields/Globals/Locals)

---

## 3. CLI Quick Reference

```bash
# 0. Auto-detect Entry A (greenfield) vs Entry B (brownfield)
v0x strip --project-root . --detect-only --json

# 1. Phase 0 / Entry B: strip pure code, init pure-baseline worktree, archive legacy tests
v0x strip --project-root . --worktree --archive-tests-dir .v0x/tests-sandbox/legacy \
  --commit-message "chore(v0x): pure-baseline r0" --json

# 2. Run archived tests in a fresh dependency venv with live host proxy/CLI (use --strict-tests in Stage 2)
v0x sandbox --project-root . --pure-dir .v0x/pure \
  --overlay-dir .v0x/tests-sandbox/legacy --profile live-e2e \
  --command "python -m pytest -q" --json

# 3. Extract a compact module slice with 1-hop neighbor interface contracts
v0x slice --pure-dir .v0x/pure --modules app.py --with-1hop --json

# 4. PRD validation & key-level Dual-Diff HTML
v0x prd validate .v0x/prd_v0.json --json
v0x prd diff --v0 .v0x/prd_v0.json --curr .v0x/prd_v1.json --pure-dir .v0x/pure --html-out .v0x/v0x_report.html --json

# 5. Freeze guard, Stage-3 lock/sync & Hook 4 zero-drift verify
v0x freeze check-modules --pure-dir .v0x/pure --state-file .v0x/freeze_state.json --verify-only --json
v0x freeze lock --pure-dir .v0x/pure --lock-file .v0x/freeze_lock.json --sync-to . --json
v0x freeze verify --target-dir . --lock-file .v0x/freeze_lock.json --json

# 6. Privacy gate (exits 1 on any error)
v0x privacy --project-root . --json
```

---

## 4. Project Structure Overview

```text
V0x/
├── pyproject.toml / uv.lock      # Package metadata (v0.2.0), deps, CLI entry point, Ruff/Pytest config
├── install.sh / skills.sh.json   # One-line installer and npx skills manifest
├── README.md / README.zh-CN.md   # Bilingual overview, install & full usage walkthrough
├── API_DOCS.md / CHANGELOG.md    # CLI reference & release changelog
├── LICENSE                       # MIT License
├── .github/workflows/            # ci.yml (Py 3.11-3.13 + privacy + wheel smoke) & release.yml
├── docs/
│   ├── USER_GUIDE.md             # Complete file inventory & end-to-end guide (zh-CN)
│   ├── ARCHITECTURE.md           # Dual-layer architecture documentation
│   ├── DEPLOYMENT.md             # Deployment & operations guide
│   └── assets/                   # V0x-Arch-En.svg / V0x-Arch-Zh.svg
├── tests/                        # 9 test modules (adapters, AST, CLI, sandbox, privacy, skill, HTML)
└── v0x/
    ├── __init__.py / __main__.py / cli.py / py.typed
    ├── core/schemas.py           # Unified PRD, DualDiff, Freeze & Privacy Pydantic schemas
    ├── adapters/                 # 8-language Tree-sitter adapters & .v0x-adapters.yaml registry
    ├── infra/                    # code_stripper, ast_indexer, worktree_manager, hooks, privacy_scanner
    ├── engines/                  # test_runner, diff_engine, visualizer
    ├── integrations/             # skill_installer.py & manifests/AGENTS.md
    ├── skill/                    # SKILL.md & references/ (5 stage & isolation manuals)
    └── templates/                # v0x_report.html (unified single-HTML workbench)
```

> Legacy v0.1.0 (state machine, self-managed drivers, MCP server, live SSE dashboard) is archived under Git tag `v0.1.0-legacy`.

## Documentation

- [Complete User Guide (zh-CN)](docs/USER_GUIDE.md)
- [API & CLI Reference](API_DOCS.md)
- [Architecture Guide](docs/ARCHITECTURE.md)
- [Deployment & Operations Guide](docs/DEPLOYMENT.md)
- [Changelog](CHANGELOG.md)
- [License (MIT)](LICENSE)
