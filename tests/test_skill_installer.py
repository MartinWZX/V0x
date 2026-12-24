"""Tests for Skill-First multi-host installer (Antigravity, Claude, Cursor, Codex) & --install-cli."""

from __future__ import annotations

from pathlib import Path
import subprocess

import pytest

from v0x.integrations.skill_installer import (
    SkillInstallError,
    install_cli_binary,
    install_skill,
    setup_global,
    teardown_global,
    uninstall_skill,
)


def test_project_install_and_uninstall_all_hosts_no_mcp(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "AGENTS.md").write_text("# Existing Project Rules\nKeep me.\n", encoding="utf-8")
    # Seed legacy cursor rule to verify uninstall cleans it up too
    (proj / ".cursor" / "rules").mkdir(parents=True)
    (proj / ".cursor" / "rules" / "v0x.mdc").write_text("# legacy\n", encoding="utf-8")

    touched = install_skill(proj, target="all")
    assert ".agents/skills/v0x/SKILL.md" in touched
    assert ".agents/skills/v0x/references/phase0_runtime_check.md" in touched
    assert ".claude/skills/v0x/SKILL.md" in touched
    assert ".claude/skills/v0x/references/stage2_converge_loop.md" in touched
    assert ".cursor/skills/v0x/SKILL.md" in touched
    assert ".cursor/skills/v0x/references/stage3_freeze_hydrate.md" in touched
    assert "AGENTS.md" in touched

    # Zero MCP config files generated!
    assert not (proj / ".mcp.json").exists()
    assert not (proj / ".cursor" / "mcp.json").exists()

    removed = uninstall_skill(proj, target="all")
    assert ".agents/skills/v0x" in removed
    assert ".claude/skills/v0x" in removed
    assert ".cursor/skills/v0x" in removed
    assert ".cursor/rules/v0x.mdc" in removed
    assert "AGENTS.md:V0X" in removed
    # Unrelated AGENTS.md content preserved
    assert (proj / "AGENTS.md").read_text(encoding="utf-8").strip() == "# Existing Project Rules\nKeep me."


def test_global_setup_and_teardown_all_hosts_native_skills(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    touched = setup_global(target="all", home_dir=fake_home)
    assert ".gemini/config/skills/v0x/SKILL.md" in touched
    assert ".gemini/config/skills/v0x/references/subagent_contracts.md" in touched
    assert ".claude/skills/v0x/SKILL.md" in touched
    assert ".cursor/skills/v0x/SKILL.md" in touched
    assert ".codex/skills/v0x/SKILL.md" in touched
    assert ".codex/AGENTS.md" in touched

    # Zero global MCP config touched
    assert not (fake_home / ".claude.json").exists()
    assert not (fake_home / ".cursor" / "mcp.json").exists()

    removed = teardown_global(target="antigravity", home_dir=fake_home)
    assert removed == [".gemini/config/skills/v0x"]
    assert not (fake_home / ".gemini" / "config" / "skills" / "v0x").exists()
    assert (fake_home / ".claude" / "skills" / "v0x" / "SKILL.md").is_file()
    assert (fake_home / ".cursor" / "skills" / "v0x" / "SKILL.md").is_file()
    assert (fake_home / ".codex" / "skills" / "v0x" / "SKILL.md").is_file()

    removed_codex = teardown_global(target="codex", home_dir=fake_home)
    assert ".codex/skills/v0x" in removed_codex
    assert ".codex/AGENTS.md:V0X" in removed_codex

    with pytest.raises(SkillInstallError):
        install_skill(tmp_path, target="unknown")  # type: ignore[arg-type]


def test_reversed_markers_in_agents_md_do_not_crash(tmp_path: Path) -> None:
    proj = tmp_path / "proj_rev"
    proj.mkdir()
    agents = proj / "AGENTS.md"
    agents.write_text("<!-- V0X:END -->\nCustom notes\n<!-- V0X:BEGIN -->\n", encoding="utf-8")

    removed = uninstall_skill(proj, target="codex")
    assert removed == []

    touched = install_skill(proj, target="codex")
    assert "AGENTS.md" in touched
    assert ".agents/skills/v0x/SKILL.md" in touched
    assert "Custom notes" in agents.read_text(encoding="utf-8")


def test_install_cli_binary_uses_uv_and_handles_missing_installer(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[list[str]] = []

    def _fake_which(name: str) -> str | None:
        return "uv" if name == "uv" else None

    def _fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        captured.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="Installed v0x", stderr="")

    monkeypatch.setattr("v0x.integrations.skill_installer.shutil.which", _fake_which)
    monkeypatch.setattr("v0x.integrations.skill_installer.subprocess.run", _fake_run)

    info = install_cli_binary("git+https://github.com/MartinWZX/V0x.git")
    assert info["installer"] == "uv"
    assert captured == [["uv", "tool", "install", "--force", "git+https://github.com/MartinWZX/V0x.git"]]

    monkeypatch.setattr("v0x.integrations.skill_installer.shutil.which", lambda _n: None)
    with pytest.raises(SkillInstallError) as exc:
        install_cli_binary()
    assert exc.value.code == "CLI_INSTALLER_MISSING"
