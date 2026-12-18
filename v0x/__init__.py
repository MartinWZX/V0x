"""V0x deterministic AI engineering harness package."""

from __future__ import annotations

from importlib import metadata
from pathlib import Path
import tomllib

_FALLBACK_VERSION = "0.0.1"


def _resolve_version() -> str:
    """Resolve package version with safe fallback when running without dist-info."""
    try:
        return metadata.version("v0x")
    except metadata.PackageNotFoundError:
        pyproject_path = Path(__file__).resolve().parent.parent / "pyproject.toml"
        if pyproject_path.is_file():
            try:
                data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
                project = data.get("project", {})
                ver = project.get("version")
                if isinstance(ver, str) and ver.strip():
                    return ver.strip()
            except (OSError, tomllib.TOMLDecodeError):
                return _FALLBACK_VERSION
        return _FALLBACK_VERSION


__version__: str = _resolve_version()
__all__ = ["__version__"]
