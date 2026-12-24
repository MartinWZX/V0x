# Changelog

All notable changes to **V0x** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.0] - 2026-12-24

Architectural refactor to **Skill-First + Deterministic Atomic Toolkit**. Legacy v0.1.0 is archived at Git tag `v0.1.0-legacy`.

### Added
- **7 Atomic CLI Commands**: `v0x strip`, `v0x slice`, `v0x sandbox`, `v0x prd` (`schema`, `validate`, `merge`, `diff`, `mindmap`), `v0x freeze` (`check-modules`, `lock`, `verify`), `v0x privacy`, and `v0x setup`.
- **Worktree-Anchored Pure-Baseline Lifecycle**: `v0x strip` adds `--detect-only` (auto Entry A/B routing), `--allow-empty`, `--sync-worktree`, `--commit-message`, and `--fail-on-stubs`; `v0x freeze lock --sync-to` performs Stage-3 three-set sync back to the target workspace.
- **Blind Reverse Convergence & Incremental Splicing**: `v0x slice --since` tracks added/modified/deleted modules with automatic small-repo full vs large-repo diff+1-hop strategy; `v0x prd merge` splices module patches and prunes deleted modules; `v0x prd diff` adds `--judge-slice-out`, `--judgments` (Agent 4 semantic reconciliation with structural/stub non-override guard), and stub detection.
- **Physical Anti-Fabrication & Freeze Gates**: `v0x freeze check-modules` enforces Hook 3 immutability (exits `1` on mutated/deleted frozen modules); `v0x sandbox` adds `--strict-tests`, `--target-symbol`, and `--cleanup`; `RustAdapter` strips inline `#[cfg(test)]` / `#[test]` blocks.
- **Progressive Agent Skill Pack (`v0x/skill/`)**: `SKILL.md` plus `references/` manuals covering Phase 0 live runtime checks, Stage 1 clarification, Stage 2 module-level 3-window convergence, Stage 3 AST freeze & doc protection, and the 6-role isolation matrix.
- **First-class Antigravity Skill Support**: `v0x setup --target antigravity` installs to `.agents/skills/v0x/` (project) or `~/.gemini/config/skills/v0x/` (global).
- **1-Hop Module Slicing & Git Diff Impact Set**: `collect_1hop_neighbor_contracts`, `build_module_slice_bundle`, and `compute_changed_modules_since` in `ast_indexer.py`.
- **Dual-Profile Sandbox (`isolated` | `live-e2e`)**: Supports `requirements*.txt`, target repo `.venv`/`venv` fallback in isolated mode, fresh venv + host proxy/CLI passthrough in `live-e2e` mode, and `extra_overlay_dir` mounting for archived legacy tests.
- **Privacy Severity Grading & Strict Exit Codes**: `PrivacyViolation.severity` (`error` | `warning`) downgrades synthetic test fixture PII/bare PEM headers to `warning` unless `--strict-all`; `v0x privacy` always exits `1` when errors exist.
- **Test Archiving & Runtime Contract Allowlist**: `strip_workspace_to_pure` accepts `archive_tests_dir` and preserves `pytest.ini`, `tox.ini`, `config.yaml`/`config.yml`, `.env.example`/`.sample`/`.template`, `run.sh`, and `scripts/*.sh`.

### Changed
- Slimmed `v0x/core/schemas.py` by removing state-machine dispatch models and adding `FreezeLockRecord` and `SessionManifest`.
- Updated `v0x/integrations/skill_installer.py` to copy the full `v0x/skill/` directory tree without touching MCP configs.

### Removed
- Removed `state_machine.py`, `auto_driver.py`, `autopilot.py`, `protocol_broker.py`, `circuit_breaker.py`, `cache_ledger.py`, `web_server.py`, `live_dashboard.html`, `mcp_server.py`, `v0x/prompts/`, `tests_v0x/`, and the `mcp` dependency.

### Fixed
- Fixed `_glob_to_regex` in `code_stripper.py` stripping leading dots from dotfiles (`.env.example`, `.v0x-adapters.yaml`, `.v0x-publish.yaml`) due to `.lstrip("./")`.

## [0.1.0] - 2026-12-19

First public release (archived under tag `v0.1.0-legacy`).
