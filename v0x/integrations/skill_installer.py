"""Non-destructive atomic Skill/MCP installer and global setup/teardown manager."""

from __future__ import annotations

from importlib import resources
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Literal

_V0X_BEGIN = "<!-- V0X:BEGIN -->"
_V0X_END = "<!-- V0X:END -->"

TargetClient = Literal["claude", "cursor", "codex", "all"]
LauncherMode = Literal["uv", "v0x"]


class SkillInstallError(RuntimeError):
    """Structured error raised when existing MCP config is malformed or install fails."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


def _load_manifest(filename: str) -> str:
    return resources.files("v0x").joinpath("integrations", "manifests", filename).read_text(encoding="utf-8")


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _build_mcp_server_entry(launcher: LauncherMode) -> dict[str, Any]:
    if launcher == "uv":
        return {"command": "uv", "args": ["run", "v0x", "mcp-serve"]}
    if launcher == "v0x":
        return {"command": "v0x", "args": ["mcp-serve"]}
    raise SkillInstallError("INVALID_LAUNCHER", f"Unsupported launcher: {launcher!r}")


def _merge_mcp_json(mcp_path: Path, launcher: LauncherMode) -> Path:
    data: dict[str, Any] = {}
    if mcp_path.is_file():
        raw = mcp_path.read_text(encoding="utf-8")
        if raw.strip():
            try:
                loaded = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise SkillInstallError(
                    "INVALID_EXISTING_MCP_JSON",
                    f"Existing MCP config is invalid JSON and will not be overwritten: {mcp_path.name}: {exc}",
                ) from exc
            if not isinstance(loaded, dict):
                raise SkillInstallError(
                    "INVALID_EXISTING_MCP_JSON",
                    f"Existing MCP config root must be a JSON object: {mcp_path.name}",
                )
            data = loaded

    servers = data.get("mcpServers")
    if servers is None:
        servers = {}
        data["mcpServers"] = servers
    elif not isinstance(servers, dict):
        raise SkillInstallError(
            "INVALID_EXISTING_MCP_JSON",
            f"Existing MCP config `mcpServers` field must be an object: {mcp_path.name}",
        )

    servers["v0x"] = _build_mcp_server_entry(launcher)
    _atomic_write_text(mcp_path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    return mcp_path


def _remove_v0x_from_mcp_json(mcp_path: Path) -> bool:
    if not mcp_path.is_file():
        return False
    raw = mcp_path.read_text(encoding="utf-8")
    if not raw.strip():
        return False
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SkillInstallError(
            "INVALID_EXISTING_MCP_JSON",
            f"Existing MCP config is invalid JSON; refusing to modify: {mcp_path.name}: {exc}",
        ) from exc
    if not isinstance(loaded, dict):
        return False
    servers = loaded.get("mcpServers")
    if not isinstance(servers, dict) or "v0x" not in servers:
        return False
    del servers["v0x"]
    if not servers and list(loaded.keys()) == ["mcpServers"]:
        mcp_path.unlink()
    else:
        _atomic_write_text(mcp_path, json.dumps(loaded, indent=2, ensure_ascii=False) + "\n")
    return True


def _upsert_marked_block(md_path: Path, body: str) -> Path:
    wrapped = f"{_V0X_BEGIN}\n{body.strip()}\n{_V0X_END}\n"
    if md_path.is_file():
        existing = md_path.read_text(encoding="utf-8")
        if _V0X_BEGIN in existing and _V0X_END in existing:
            before, rest = existing.split(_V0X_BEGIN, 1)
            _, after = rest.split(_V0X_END, 1)
            after_clean = after.lstrip("\n")
            new_content = before.rstrip("\n")
            if new_content:
                new_content += "\n\n"
            new_content += wrapped
            if after_clean:
                new_content += "\n" + after_clean
            _atomic_write_text(md_path, new_content)
            return md_path
        sep = "\n\n" if existing.strip() else ""
        _atomic_write_text(md_path, existing.rstrip("\n") + sep + wrapped)
        return md_path
    _atomic_write_text(md_path, wrapped)
    return md_path


def _remove_marked_block(md_path: Path) -> bool:
    if not md_path.is_file():
        return False
    existing = md_path.read_text(encoding="utf-8")
    if _V0X_BEGIN not in existing or _V0X_END not in existing:
        return False
    before, rest = existing.split(_V0X_BEGIN, 1)
    _, after = rest.split(_V0X_END, 1)
    remaining = (before.rstrip("\n") + "\n\n" + after.lstrip("\n")).strip()
    if not remaining:
        md_path.unlink()
    else:
        _atomic_write_text(md_path, remaining + "\n")
    return True


def _resolve_targets(target: TargetClient) -> set[str]:
    if target == "all":
        return {"claude", "cursor", "codex"}
    if target in ("claude", "cursor", "codex"):
        return {target}
    raise SkillInstallError("INVALID_TARGET", f"Unsupported target: {target!r}")


def install_skill(
    project_root: Path,
    *,
    target: TargetClient = "all",
    launcher: LauncherMode = "uv",
) -> list[str]:
    """Install V0x MCP config and Agent Skill manifests non-destructively into a project."""
    root = Path(project_root).resolve(strict=False)
    targets = _resolve_targets(target)
    touched: list[str] = []

    if "claude" in targets:
        mcp_p = _merge_mcp_json(root / ".mcp.json", launcher)
        touched.append(mcp_p.relative_to(root).as_posix())
        skill_p = root / ".claude" / "skills" / "v0x" / "SKILL.md"
        _atomic_write_text(skill_p, _load_manifest("SKILL.md"))
        touched.append(skill_p.relative_to(root).as_posix())

    if "cursor" in targets:
        cmcp_p = _merge_mcp_json(root / ".cursor" / "mcp.json", launcher)
        touched.append(cmcp_p.relative_to(root).as_posix())
        rule_p = root / ".cursor" / "rules" / "v0x.mdc"
        _atomic_write_text(rule_p, _load_manifest("cursor_rule.mdc"))
        touched.append(rule_p.relative_to(root).as_posix())

    if "codex" in targets:
        agents_p = _upsert_marked_block(root / "AGENTS.md", _load_manifest("AGENTS.md"))
        touched.append(agents_p.relative_to(root).as_posix())

    return sorted(set(touched))


def uninstall_skill(
    project_root: Path,
    *,
    target: TargetClient = "all",
) -> list[str]:
    """Cleanly remove V0x MCP entries and skill blocks without touching unrelated user configs."""
    root = Path(project_root).resolve(strict=False)
    targets = _resolve_targets(target)
    removed: list[str] = []

    if "claude" in targets:
        if _remove_v0x_from_mcp_json(root / ".mcp.json"):
            removed.append(".mcp.json:mcpServers.v0x")
        skill_p = root / ".claude" / "skills" / "v0x" / "SKILL.md"
        if skill_p.is_file():
            skill_p.unlink()
            removed.append(".claude/skills/v0x/SKILL.md")

    if "cursor" in targets:
        if _remove_v0x_from_mcp_json(root / ".cursor" / "mcp.json"):
            removed.append(".cursor/mcp.json:mcpServers.v0x")
        rule_p = root / ".cursor" / "rules" / "v0x.mdc"
        if rule_p.is_file():
            rule_p.unlink()
            removed.append(".cursor/rules/v0x.mdc")

    if "codex" in targets:
        if _remove_marked_block(root / "AGENTS.md"):
            removed.append("AGENTS.md:V0X")

    return sorted(set(removed))


def setup_global(
    *,
    target: TargetClient = "all",
    launcher: LauncherMode = "v0x",
    home_dir: Path | None = None,
) -> list[str]:
    """Register V0x once globally into user-level Claude Code / Cursor / Codex configs."""
    home = Path(home_dir).resolve(strict=False) if home_dir is not None else Path.home().resolve(strict=False)
    targets = _resolve_targets(target)
    touched: list[str] = []

    if "claude" in targets:
        _merge_mcp_json(home / ".claude.json", launcher)
        touched.append(".claude.json")
        skill_p = home / ".claude" / "skills" / "v0x" / "SKILL.md"
        _atomic_write_text(skill_p, _load_manifest("SKILL.md"))
        touched.append(".claude/skills/v0x/SKILL.md")

    if "cursor" in targets:
        _merge_mcp_json(home / ".cursor" / "mcp.json", launcher)
        touched.append(".cursor/mcp.json")
        rule_p = home / ".cursor" / "rules" / "v0x.mdc"
        _atomic_write_text(rule_p, _load_manifest("cursor_rule.mdc"))
        touched.append(".cursor/rules/v0x.mdc")

    if "codex" in targets:
        _upsert_marked_block(home / ".codex" / "AGENTS.md", _load_manifest("AGENTS.md"))
        touched.append(".codex/AGENTS.md")

    return sorted(set(touched))


def teardown_global(
    *,
    target: TargetClient = "all",
    home_dir: Path | None = None,
) -> list[str]:
    """Cleanly remove V0x from user-level global configs without touching unrelated entries."""
    home = Path(home_dir).resolve(strict=False) if home_dir is not None else Path.home().resolve(strict=False)
    targets = _resolve_targets(target)
    removed: list[str] = []

    if "claude" in targets:
        if _remove_v0x_from_mcp_json(home / ".claude.json"):
            removed.append(".claude.json:mcpServers.v0x")
        skill_p = home / ".claude" / "skills" / "v0x" / "SKILL.md"
        if skill_p.is_file():
            skill_p.unlink()
            removed.append(".claude/skills/v0x/SKILL.md")

    if "cursor" in targets:
        if _remove_v0x_from_mcp_json(home / ".cursor" / "mcp.json"):
            removed.append(".cursor/mcp.json:mcpServers.v0x")
        rule_p = home / ".cursor" / "rules" / "v0x.mdc"
        if rule_p.is_file():
            rule_p.unlink()
            removed.append(".cursor/rules/v0x.mdc")

    if "codex" in targets:
        if _remove_marked_block(home / ".codex" / "AGENTS.md"):
            removed.append(".codex/AGENTS.md:V0X")

    return sorted(set(removed))
