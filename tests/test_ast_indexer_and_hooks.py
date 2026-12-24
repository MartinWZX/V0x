"""Deterministic tests for AST indexer, Pass-2 resolution, Tarjan SCC, 1-hop slicing, and Hooks 1/3/4."""

from __future__ import annotations

from pathlib import Path
import subprocess

from v0x.core.schemas import FreezeLockRecord, ModuleFreezeRecord
from v0x.infra.ast_indexer import (
    build_module_slice_bundle,
    compute_changed_modules_since,
    compute_tarjan_scc,
    index_repository_ast,
)
from v0x.infra.code_stripper import strip_workspace_to_pure
from v0x.infra.hooks import (
    post_strip_syntax_hook,
    verify_freeze_lock_hook,
    verify_frozen_modules_hook,
)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "git",
            "-c",
            "core.quotepath=false",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "user.name=v0x-bot",
            "-c",
            "user.email=v0x-bot@users.noreply.github.com",
            *args,
        ],
        cwd=str(cwd),
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )


def test_dual_tree_cst_hash_invariance_and_operator_sensitivity(tmp_path: Path) -> None:
    d1 = tmp_path / "r1"
    d1.mkdir()
    (d1 / "pkg").mkdir()
    (d1 / "pkg" / "__init__.py").write_text('"""Docstring only init."""\n# comment\n', encoding="utf-8")
    (d1 / "pkg" / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")

    # d2 adds comments, docstrings, and leading blank lines (shifts byte offsets and line numbers!)
    d2 = tmp_path / "r2"
    d2.mkdir()
    (d2 / "pkg").mkdir()
    (d2 / "pkg" / "__init__.py").write_text("# empty init\n", encoding="utf-8")
    (d2 / "pkg" / "calc.py").write_text(
        "\n\n# Header comment\ndef add(a, b):\n    '''Compute sum.'''\n    # inline\n    return a + b\n",
        encoding="utf-8",
    )

    # d3 changes operator + to -
    d3 = tmp_path / "r3"
    d3.mkdir()
    (d3 / "pkg").mkdir()
    (d3 / "pkg" / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")

    idx1 = index_repository_ast(d1)
    idx2 = index_repository_ast(d2)
    idx3 = index_repository_ast(d3)

    assert "pkg/__init__.py" in idx1.empty_package_markers
    assert idx1.entities["pkg/__init__.py"].is_empty_package_marker is True

    # Byte offset / blank line / comment changes do NOT change self_hash or module_ast_hash!
    assert idx1.entities["pkg/calc.py::add"].self_hash == idx2.entities["pkg/calc.py::add"].self_hash
    assert idx1.module_ast_hashes["pkg/calc.py"] == idx2.module_ast_hashes["pkg/calc.py"]
    assert idx1.entities["pkg/calc.py::add"].start_line == 1
    assert idx2.entities["pkg/calc.py::add"].start_line == 4

    # Operator mutation MUST change both self_hash and module_ast_hash!
    assert idx1.entities["pkg/calc.py::add"].self_hash != idx3.entities["pkg/calc.py::add"].self_hash
    assert idx1.module_ast_hashes["pkg/calc.py"] != idx3.module_ast_hashes["pkg/calc.py"]


def test_pass2_cross_file_owner_resolution_and_tarjan_scc(tmp_path: Path) -> None:
    repo = tmp_path / "go_repo"
    repo.mkdir()
    (repo / "types.go").write_text(
        "package srv\ntype Server struct {\n    port int\n    label string\n}\n",
        encoding="utf-8",
    )
    (repo / "handler.go").write_text(
        "package srv\nfunc (s *Server) Handle() int {\n    return s.port + ping()\n}\n"
        "func ping() int { return pong() }\n"
        "func pong() int { return ping() }\n",
        encoding="utf-8",
    )

    idx = index_repository_ast(repo)
    handle = idx.entities["handler.go::(Server).Handle"]
    assert handle.owner_type_id == "types.go::Server"
    assert handle.owner_type_fields_hash == idx.type_fields["types.go::Server"].owner_type_fields_hash
    assert handle.referenced_owner_fields == ["port"]

    sccs = compute_tarjan_scc(["a", "b", "c"], {"a": {"b"}, "b": {"a", "c"}, "c": set()})
    assert ["a", "b"] in sccs and ["c"] in sccs


def test_module_slice_bundle_1hop_and_changed_deleted_modules(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "db.py").write_text(
        "class Connection:\n    closed: bool = False\n\ndef open_conn(path: str) -> Connection:\n    return Connection()\n",
        encoding="utf-8",
    )
    (repo / "service.py").write_text(
        "from db import open_conn\n\ndef get_stats(path: str) -> dict:\n    c = open_conn(path)\n    return {'closed': c.closed}\n",
        encoding="utf-8",
    )
    (repo / "api.py").write_text(
        "from service import get_stats\n\ndef handle(path: str) -> dict:\n    return get_stats(path)\n",
        encoding="utf-8",
    )
    (repo / "obsolete.py").write_text("def legacy() -> int:\n    return 0\n", encoding="utf-8")
    (repo / "caller_of_obsolete.py").write_text(
        "from obsolete import legacy\n\ndef wrap() -> int:\n    return legacy()\n",
        encoding="utf-8",
    )
    (repo / "unrelated.py").write_text("def noise() -> int:\n    return 42\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")

    idx = index_repository_ast(repo)
    bundle = build_module_slice_bundle(repo, idx, target_modules=["service.py"], with_1hop=True)
    assert [m["file_path"] for m in bundle["target_modules"]] == ["service.py"]
    assert "db.py" in bundle["downstream_modules"]
    assert "api.py" in bundle["upstream_modules"]
    assert "unrelated.py" not in bundle["neighbor_contracts"]
    assert "def open_conn" in bundle["neighbor_contracts_text"]
    assert "def handle" in bundle["neighbor_contracts_text"]
    assert "def noise" not in bundle["neighbor_contracts_text"]

    # Modify service.py, add new_mod.py, and DELETE obsolete.py
    (repo / "service.py").write_text(
        "from db import open_conn\n\ndef get_stats(path: str) -> dict:\n    return {'ok': bool(open_conn(path))}\n",
        encoding="utf-8",
    )
    (repo / "new_mod.py").write_text("def added() -> int:\n    return 1\n", encoding="utf-8")
    (repo / "obsolete.py").unlink()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "round-2")

    idx2 = index_repository_ast(repo)
    diff_info = compute_changed_modules_since(repo, "HEAD~1", idx2)
    assert diff_info["added_modules"] == ["new_mod.py"]
    assert diff_info["modified_modules"] == ["service.py"]
    assert diff_info["deleted_modules"] == ["obsolete.py"]
    assert diff_info["changed_modules"] == ["new_mod.py", "service.py"]
    assert {"api.py", "db.py", "caller_of_obsolete.py"}.issubset(set(diff_info["impacted_1hop_modules"]))


def test_hooks_1_3_4_deterministic_guards(tmp_path: Path) -> None:
    # Hook 1 allow_empty for greenfield Entry A init
    empty_dir = tmp_path / "empty_pure"
    empty_dir.mkdir()
    assert post_strip_syntax_hook(empty_dir, []).passed is False
    assert post_strip_syntax_hook(empty_dir, [], allow_empty=True).passed is True

    # Hook 3 frozen module immutability guard
    pure = tmp_path / "pure"
    pure.mkdir()
    (pure / "a.py").write_text("def f(x: int) -> int:\n    return x + 1\n", encoding="utf-8")
    (pure / "b.py").write_text("def g(x: int) -> int:\n    return x * 2\n", encoding="utf-8")
    idx1 = index_repository_ast(pure)

    prev = {
        "a.py": ModuleFreezeRecord(
            module_id="a.py",
            is_frozen=True,
            consecutive_unchanged_passed_rounds=2,
            frozen_at_round=2,
            last_ast_hash=idx1.module_ast_hashes["a.py"],
        ),
        "b.py": ModuleFreezeRecord(
            module_id="b.py",
            is_frozen=True,
            consecutive_unchanged_passed_rounds=2,
            frozen_at_round=2,
            last_ast_hash=idx1.module_ast_hashes["b.py"],
        ),
    }
    assert verify_frozen_modules_hook(idx1, prev).passed is True

    # Mutate a.py and delete b.py -> Hook 3 blocks both!
    (pure / "a.py").write_text("def f(x: int) -> int:\n    return x + 2\n", encoding="utf-8")
    (pure / "b.py").unlink()
    idx2 = index_repository_ast(pure)
    h3_bad = verify_frozen_modules_hook(idx2, prev)
    assert h3_bad.passed is False
    assert "FROZEN_MODULE_MUTATED: a.py" in h3_bad.blocked_items
    assert "FROZEN_MODULE_DELETED: b.py" in h3_bad.blocked_items

    # Explicit force_unfreeze bypasses only listed modules
    h3_forced = verify_frozen_modules_hook(idx2, prev, force_unfreeze=["a.py", "b.py"])
    assert h3_forced.passed is True

    # Hook 4 verify_freeze_lock_hook (comments/docs pass; logic or static-asset drift fails)
    repo = tmp_path / "repo"
    (repo / "assets").mkdir(parents=True)
    (repo / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    (repo / "assets" / "data.txt").write_text("V1\n", encoding="utf-8")
    pure_lock = tmp_path / "pure_lock"
    sres = strip_workspace_to_pure(repo, pure_lock, extra_static_assets=("assets/data.txt",))
    s_ast = index_repository_ast(pure_lock, explicit_files=sres.source_files)
    lock = FreezeLockRecord(
        pure_tree_hash=sres.pure_tree_hash,
        functional_assets_hash=sres.functional_assets_hash,
        source_files=sres.source_files,
        required_static_assets=["assets/data.txt"],
        module_ast_hashes=s_ast.module_ast_hashes,
        entity_self_hashes={k: v.self_hash for k, v in s_ast.entities.items()},
    )

    (repo / "calc.py").write_text('"""Docs."""\n# comment\ndef add(a: int, b: int) -> int:\n    return a + b\n', encoding="utf-8")
    (repo / "README.md").write_text("# Docs\n", encoding="utf-8")
    assert verify_freeze_lock_hook(repo, lock).passed is True

    (repo / "assets" / "data.txt").write_text("V2\n", encoding="utf-8")
    h4_asset = verify_freeze_lock_hook(repo, lock)
    assert h4_asset.passed is False
    assert any("FUNCTIONAL_ASSETS_HASH_DRIFTED" in b for b in h4_asset.blocked_items)
