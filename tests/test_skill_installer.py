"""Tests for Skill-First multi-host installer (Antigravity, Claude, Cursor, Codex)."""

from __future__ import annotations

from pathlib import Path

import pytest

from v0x.integrations.skill_installer import (
    SkillInstallError,
    install_skill,
    setup_global,
    teardown_global,
    uninstall_skill,
)


def test_project_install_and_uninstall_all_hosts_no_mcp(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "AGENTS.md").write_text("# Existing Project Rules\nKeep me.\n", encoding="utf-8")

    touched = install_skill(proj, target="all")
    assert ".agents/skills/v0x/SKILL.md" in touched
    assert ".agents/skills/v0x/references/phase0_runtime_check.md" in touched
    assert ".claude/skills/v0x/SKILL.md" in touched
    assert ".claude/skills/v0x/references/stage2_converge_loop.md" in touched
    assert ".cursor/rules/v0x.mdc" in touched
    assert "AGENTS.md" in touched

    # Zero MCP config files generated!
    assert not (proj / ".mcp.json").exists()
    assert not (proj / ".cursor" / "mcp.json").exists()

    removed = uninstall_skill(proj, target="all")
    assert ".agents/skills/v0x" in removed
    assert ".claude/skills/v0x" in removed
    assert ".cursor/rules/v0x.mdc" in removed
    assert "AGENTS.md:V0X" in removed
    # Unrelated AGENTS.md content preserved
    assert (proj / "AGENTS.md").read_text(encoding="utf-8").strip() == "# Existing Project Rules\nKeep me."


def test_global_setup_and_teardown_antigravity_and_others(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    touched = setup_global(target="all", home_dir=fake_home)
    assert ".gemini/config/skills/v0x/SKILL.md" in touched
    assert ".gemini/config/skills/v0x/references/subagent_contracts.md" in touched
    assert ".claude/skills/v0x/SKILL.md" in touched
    assert ".cursor/rules/v0x.mdc" in touched
    assert ".codex/AGENTS.md" in touched

    # Zero global MCP config touched
    assert not (fake_home / ".claude.json").exists()
    assert not (fake_home / ".cursor" / "mcp.json").exists()

    removed = teardown_global(target="antigravity", home_dir=fake_home)
    assert removed == [".gemini/config/skills/v0x"]
    assert not (fake_home / ".gemini" / "config" / "skills" / "v0x").exists()
    assert (fake_home / ".claude" / "skills" / "v0x" / "SKILL.md").is_file()

    with pytest.raises(SkillInstallError):
        install_skill(tmp_path, target="unknown")  # type: ignore[arg-type]


def test_reversed_markers_in_agents_md_do_not_crash(tmp_path: Path) -> None:
    proj = tmp_path / "proj_rev"
    proj.mkdir()
    agents = proj / "AGENTS.md"
    agents.write_text("<!-- V0X:END -->\nCustom notes\n<!-- V0X:BEGIN -->\n", encoding="utf-8")

    # uninstall_skill must return cleanly without ValueError
    removed = uninstall_skill(proj, target="codex")
    assert removed == []

    # install_skill must also succeed without crashing
    touched = install_skill(proj, target="codex")
    assert "AGENTS.md" in touched
    assert "Custom notes" in agents.read_text(encoding="utf-8")
