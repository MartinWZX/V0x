"""Non-destructive Skill-pack & CLI installer for Antigravity, Claude Code, Cursor, and Codex."""

from __future__ import annotations

from importlib import resources
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Literal

_V0X_BEGIN = "<!-- V0X:BEGIN -->"
_V0X_END = "<!-- V0X:END -->"
DEFAULT_CLI_SOURCE = "git+https://github.com/MartinWZX/V0x.git"

TargetClient = Literal["antigravity", "claude", "cursor", "codex", "all"]
_ALL_TARGETS: tuple[str, ...] = ("antigravity", "claude", "cursor", "codex")


class SkillInstallError(RuntimeError):
    """Structured error raised when skill or CLI installation/removal fails."""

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


def _copy_skill_tree(dest_dir: Path, base_root: Path) -> list[str]:
    """Recursively copy bundled `v0x/skill/` directory (SKILL.md + references/*) into dest_dir."""
    skill_root = resources.files("v0x").joinpath("skill")
    installed: list[str] = []

    def _walk(node: object, rel_parts: tuple[str, ...]) -> None:
        if node.is_file():  # type: ignore[attr-defined]
            target = dest_dir.joinpath(*rel_parts)
            content = node.read_text(encoding="utf-8")  # type: ignore[attr-defined]
            _atomic_write_text(target, content)
            installed.append(target.relative_to(base_root).as_posix())
        elif node.is_dir():  # type: ignore[attr-defined]
            for child in sorted(node.iterdir(), key=lambda c: c.name):  # type: ignore[attr-defined]
                if child.name.startswith(".") or child.name == "__pycache__":
                    continue
                _walk(child, (*rel_parts, child.name))

    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    _walk(skill_root, ())
    return installed


def _remove_skill_tree(dest_dir: Path, base_root: Path) -> list[str]:
    if not dest_dir.is_dir():
        return []
    rel = dest_dir.relative_to(base_root).as_posix()
    shutil.rmtree(dest_dir)
    return [rel]


def _upsert_marked_block(md_path: Path, body: str) -> Path:
    wrapped = f"{_V0X_BEGIN}\n{body.strip()}\n{_V0X_END}\n"
    if md_path.is_file():
        existing = md_path.read_text(encoding="utf-8")
        begin_idx = existing.find(_V0X_BEGIN)
        end_idx = existing.find(_V0X_END)
        if begin_idx != -1 and end_idx != -1 and begin_idx < end_idx:
            before = existing[:begin_idx]
            after = existing[end_idx + len(_V0X_END) :]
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
    begin_idx = existing.find(_V0X_BEGIN)
    end_idx = existing.find(_V0X_END)
    if begin_idx == -1 or end_idx == -1 or begin_idx > end_idx:
        return False
    before = existing[:begin_idx]
    after = existing[end_idx + len(_V0X_END) :]
    remaining = (before.rstrip("\n") + "\n\n" + after.lstrip("\n")).strip()
    if not remaining:
        md_path.unlink()
    else:
        _atomic_write_text(md_path, remaining + "\n")
    return True


def _resolve_targets(target: TargetClient) -> set[str]:
    if target == "all":
        return set(_ALL_TARGETS)
    if target in _ALL_TARGETS:
        return {target}
    raise SkillInstallError("INVALID_TARGET", f"Unsupported target: {target!r}")


def install_cli_binary(source: str = DEFAULT_CLI_SOURCE) -> dict[str, object]:
    """Install the persistent `v0x` CLI binary via `uv tool install` (or `pipx` fallback)."""
    uv_bin = shutil.which("uv")
    pipx_bin = shutil.which("pipx")
    if uv_bin:
        cmd = [uv_bin, "tool", "install", "--force", source]
        installer = "uv"
    elif pipx_bin:
        cmd = [pipx_bin, "install", "--force", source]
        installer = "pipx"
    else:
        raise SkillInstallError(
            "CLI_INSTALLER_MISSING",
            "Neither 'uv' nor 'pipx' was found on PATH; install uv first (https://astral.sh/uv).",
        )

    proc = subprocess.run(
        cmd,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()[-500:]
        raise SkillInstallError("CLI_INSTALL_FAILED", f"Failed to install v0x CLI via {installer}: {detail}")

    return {
        "installer": installer,
        "source": source,
        "command": " ".join(cmd),
    }


def install_skill(
    project_root: Path,
    *,
    target: TargetClient = "all",
) -> list[str]:
    """Install full V0x Skill pack non-destructively into a project (enabling /v0x & $v0x)."""
    root = Path(project_root).resolve(strict=False)
    targets = _resolve_targets(target)
    touched: list[str] = []

    if "antigravity" in targets:
        touched.extend(_copy_skill_tree(root / ".agents" / "skills" / "v0x", root))

    if "claude" in targets:
        touched.extend(_copy_skill_tree(root / ".claude" / "skills" / "v0x", root))

    if "cursor" in targets:
        touched.extend(_copy_skill_tree(root / ".cursor" / "skills" / "v0x", root))

    if "codex" in targets:
        touched.extend(_copy_skill_tree(root / ".agents" / "skills" / "v0x", root))
        agents_p = _upsert_marked_block(root / "AGENTS.md", _load_manifest("AGENTS.md"))
        touched.append(agents_p.relative_to(root).as_posix())

    return sorted(set(touched))


def uninstall_skill(
    project_root: Path,
    *,
    target: TargetClient = "all",
) -> list[str]:
    """Cleanly remove V0x Skill pack / rules from a project without touching unrelated configs."""
    root = Path(project_root).resolve(strict=False)
    targets = _resolve_targets(target)
    removed: list[str] = []

    if "antigravity" in targets:
        removed.extend(_remove_skill_tree(root / ".agents" / "skills" / "v0x", root))

    if "claude" in targets:
        removed.extend(_remove_skill_tree(root / ".claude" / "skills" / "v0x", root))

    if "cursor" in targets:
        removed.extend(_remove_skill_tree(root / ".cursor" / "skills" / "v0x", root))
        legacy_rule = root / ".cursor" / "rules" / "v0x.mdc"
        if legacy_rule.is_file():
            legacy_rule.unlink()
            removed.append(".cursor/rules/v0x.mdc")

    if "codex" in targets:
        if "antigravity" not in targets:
            removed.extend(_remove_skill_tree(root / ".agents" / "skills" / "v0x", root))
        if _remove_marked_block(root / "AGENTS.md"):
            removed.append("AGENTS.md:V0X")

    return sorted(set(removed))


def setup_global(
    *,
    target: TargetClient = "all",
    home_dir: Path | None = None,
) -> list[str]:
    """Install full V0x Skill pack once globally in user-level host configs (enabling /v0x & $v0x)."""
    home = Path(home_dir).resolve(strict=False) if home_dir is not None else Path.home().resolve(strict=False)
    targets = _resolve_targets(target)
    touched: list[str] = []

    if "antigravity" in targets:
        touched.extend(_copy_skill_tree(home / ".gemini" / "config" / "skills" / "v0x", home))

    if "claude" in targets:
        touched.extend(_copy_skill_tree(home / ".claude" / "skills" / "v0x", home))

    if "cursor" in targets:
        touched.extend(_copy_skill_tree(home / ".cursor" / "skills" / "v0x", home))

    if "codex" in targets:
        touched.extend(_copy_skill_tree(home / ".codex" / "skills" / "v0x", home))
        _upsert_marked_block(home / ".codex" / "AGENTS.md", _load_manifest("AGENTS.md"))
        touched.append(".codex/AGENTS.md")

    return sorted(set(touched))


def teardown_global(
    *,
    target: TargetClient = "all",
    home_dir: Path | None = None,
) -> list[str]:
    """Cleanly remove V0x Skill pack / rules from user-level global configs."""
    home = Path(home_dir).resolve(strict=False) if home_dir is not None else Path.home().resolve(strict=False)
    targets = _resolve_targets(target)
    removed: list[str] = []

    if "antigravity" in targets:
        removed.extend(_remove_skill_tree(home / ".gemini" / "config" / "skills" / "v0x", home))

    if "claude" in targets:
        removed.extend(_remove_skill_tree(home / ".claude" / "skills" / "v0x", home))

    if "cursor" in targets:
        removed.extend(_remove_skill_tree(home / ".cursor" / "skills" / "v0x", home))
        legacy_rule = home / ".cursor" / "rules" / "v0x.mdc"
        if legacy_rule.is_file():
            legacy_rule.unlink()
            removed.append(".cursor/rules/v0x.mdc")

    if "codex" in targets:
        removed.extend(_remove_skill_tree(home / ".codex" / "skills" / "v0x", home))
        if _remove_marked_block(home / ".codex" / "AGENTS.md"):
            removed.append(".codex/AGENTS.md:V0X")

    return sorted(set(removed))
