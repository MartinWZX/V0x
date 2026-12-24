
import tempfile
from pathlib import Path
from v0x.integrations.skill_installer import install_skill, uninstall_skill
with tempfile.TemporaryDirectory() as td:
    root = Path(td)
    installed = install_skill(root, target="claude", launcher="v0x")
    removed = uninstall_skill(root, target="claude")
    assert len(installed) >= 1 and len(removed) >= 1
    print("T3_SKILL_INSTALL_OK", len(installed))
    print("T3_SKILL_UNINSTALL_OK", len(removed))
