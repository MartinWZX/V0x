
import tempfile
from pathlib import Path
from v0x.infra.code_stripper import strip_workspace_to_pure
from v0x.infra.ast_indexer import index_repository_ast
from v0x.infra.hooks import post_strip_syntax_hook
with tempfile.TemporaryDirectory() as td:
    src = Path(td) / "src"; src.mkdir()
    dst = Path(td) / "pure"
    (src / "mod.py").write_text('"""Doc."""\ndef hello() -> int:\n    # note\n    return 42\n', encoding="utf-8")
    sr = strip_workspace_to_pure(src, dst)
    idx = index_repository_ast(dst, explicit_files=sr.source_files)
    h1 = post_strip_syntax_hook(dst, sr.source_files)
    assert h1.passed is True and "mod.py::hello" in idx.entities
    print("T3_STRIP_INDEX_OK", len(sr.source_files), len(idx.entities))
    print("T3_HOOK1_OK", h1.passed)
