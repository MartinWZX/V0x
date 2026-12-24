# V0x

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)
[![Skill-First](https://img.shields.io/badge/Architecture-Skill--First%20%2B%20Atomic%20CLI-10B981.svg)](API_DOCS.md)
[![Zero LLM SDK](https://img.shields.io/badge/LLM%20SDK-Zero%20Dependency-6366F1.svg)](pyproject.toml)

**English** | [简体中文](README.zh-CN.md)

*Skill-First deterministic atomic toolkit for pure-code auditing, dual-profile testing, AST freeze locking, and privacy gating.*

V0x v0.2.0 decouples **reasoning & orchestration** (handled natively by your host agent + isolated sub-agents via progressive Agent Skills) from **deterministic physical enforcement** (7 zero-LLM, zero-MCP atomic CLI commands backed by Tree-sitter across 8 languages).

---

## Architecture

![V0x v0.2.0 Skill-First + Deterministic Atomic CLI Architecture](docs/assets/V0x-Arch-En.svg)

- **Upper Layer (`v0x/skill/`)**: Progressive-disclosure Agent Skill (`SKILL.md` + `references/`) running natively in **Antigravity**, **Claude Code**, **Cursor**, and **Codex**. Supports 3 practical modes:
  - **`audit`** (lightweight for mature existing repos): Phase 0 live runtime baseline check → targeted module blind audit with 1-hop contracts → `v0x privacy` gate.
  - **`brownfield`** (deep takeover / refactor): Phase 0 → Entry B reverse `PRD baseline` → interactive `PRD v0` lock → Stage 2 convergence loop → Stage 3 AST freeze & targeted doc sync.
  - **`greenfield`** (0→1 build): Entry A interactive `PRD v0` lock → Stage 2 module-level 3-window 5-tier convergence → Stage 3 AST freeze & full docs hydration.
- **Lower Layer (`v0x` CLI)**: 7 deterministic atomic commands with structured `--json` output and strict non-zero exit codes on failures:
  1. `v0x strip` — Tree-sitter comment/doc stripping (preserving `config.yaml`, `pytest.ini`, `.env.example`, entry scripts), optional legacy test archiving (`--archive-tests-dir`), dead-code/stub detection, and Hook 1 syntax validation.
  2. `v0x slice` — Compact module-level pure-code slices with 1-hop upstream/downstream interface contracts (`--modules`, `--since`, `--all`, `--output-file`).
  3. `v0x sandbox` — External OS-temp sandbox runner supporting `pyproject.toml` and `requirements*.txt` with `--profile isolated` (offline anti-fabrication) and `--profile live-e2e` (fresh venv + host proxy/CLI).
  4. `v0x prd schema | validate | diff | mindmap` — Unified PRD Schema (`1.0`), validation, key-level dual diff + read-only HTML report, and blueprint / full traceability mindmap rendering.
  5. `v0x freeze check-modules | lock | verify` — Two-round module stability freeze and Stage-3 Hook 4 canonical AST zero-logic-drift verification.
  6. `v0x privacy` — Hook 3/5 credential, PII, and local absolute-path scanner (test fixtures downgraded to `warning` unless `--strict-all`; exits `1` on any `error`).
  7. `v0x setup` — Install/uninstall the Skill pack for `antigravity`, `claude`, `cursor`, `codex`, or `all`.

---

## Quick Start

```bash
# Install globally as an editable CLI tool
uv tool install --editable . --force

# Register the V0x Skill pack globally in Antigravity (or --target all)
v0x setup --global --target antigravity --json

# Phase 0: strip pure code, preserve runtime configs, archive legacy tests
v0x strip --project-root . --archive-tests-dir .v0x/tests-sandbox/legacy --json

# Run archived tests in a fresh dependency venv with live host proxy/CLI
v0x sandbox --project-root . --pure-dir .v0x/pure \
  --overlay-dir .v0x/tests-sandbox/legacy --profile live-e2e \
  --command "python -m pytest -q" --json

# Extract a compact module slice with 1-hop neighbor interface contracts
v0x slice --pure-dir .v0x/pure --modules app.py --with-1hop --json

# Privacy gate (exits 1 on any error)
v0x privacy --project-root . --json
```

> Legacy v0.1.0 (state machine, self-managed drivers, MCP server, live SSE dashboard) is archived under Git tag `v0.1.0-legacy`.

## Documentation

- [API & CLI Reference](API_DOCS.md)
- [Architecture Guide](docs/ARCHITECTURE.md)
- [Deployment & Operations Guide](docs/DEPLOYMENT.md)
- [Changelog](CHANGELOG.md)
- [License (MIT)](LICENSE)
