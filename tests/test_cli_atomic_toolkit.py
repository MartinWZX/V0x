"""End-to-end contract tests for the 7 atomic v0x CLI commands."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

from typer.testing import CliRunner

from v0x.cli import app
from v0x.core.schemas import BoundarySpec, FunctionSpec, ModuleSpec, PRDSpec

runner = CliRunner()


def _init_git_repo(repo: Path) -> None:
    for args in (
        ["init", "-b", "main"],
        ["config", "user.name", "v0x-bot"],
        ["config", "user.email", "v0x-bot@users.noreply.github.com"],
        ["config", "commit.gpgsign", "false"],
    ):
        subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True)


def _sample_prd(version_tag: str = "v0", responsibility: str = "Add ints") -> PRDSpec:
    return PRDSpec(
        version_tag=version_tag,
        source_mode="greenfield",
        project_name="demo",
        target_languages=["python"],
        business_goal="Simple math demo",
        boundaries=BoundarySpec(
            positive_boundaries=["Compute a + b"],
            negative_boundaries=["No network calls"],
        ),
        modules=[
            ModuleSpec(
                entity_id="calc.py",
                file_path="calc.py",
                language="python",
                responsibility="Core arithmetic",
                functions=[
                    FunctionSpec(
                        entity_id="calc.py::add",
                        name="add",
                        language="python",
                        signature="def add(a: int, b: int) -> int",
                        responsibility=responsibility,
                        inputs_contract=["a: int", "b: int"],
                        outputs_contract=["int"],
                    )
                ],
            )
        ],
        e2e_acceptance_scenarios=["add(2, 3) == 5"],
    )


def test_strip_keeps_runtime_configs_and_archives_tests(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    (repo / "tests").mkdir(parents=True)
    (repo / "scripts").mkdir(parents=True)
    (repo / "config.yaml").write_text("mode: prod\n", encoding="utf-8")
    (repo / "pytest.ini").write_text("[pytest]\naddopts = -q\n", encoding="utf-8")
    (repo / ".env.example").write_text("TOKEN=placeholder\n", encoding="utf-8")
    (repo / "run.sh").write_text("#!/usr/bin/env bash\necho ok\n", encoding="utf-8")
    (repo / "scripts" / "svc.sh").write_text("#!/usr/bin/env bash\necho svc\n", encoding="utf-8")
    (repo / "requirements.txt").write_text("pydantic>=2.0\n", encoding="utf-8")
    (repo / "calc.py").write_text('"""Docstring."""\n# comment\ndef add(a: int, b: int) -> int:\n    return a + b\n', encoding="utf-8")
    (repo / "tests" / "test_calc.py").write_text("from calc import add\ndef test_add():\n    assert add(1, 2) == 3\n", encoding="utf-8")

    pure_dir = repo / ".v0x" / "pure"
    arch_dir = repo / ".v0x" / "tests-sandbox" / "legacy"
    res = runner.invoke(
        app,
        [
            "strip",
            "--project-root",
            str(repo),
            "--output-dir",
            str(pure_dir),
            "--archive-tests-dir",
            str(arch_dir),
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    data = json.loads(res.stdout)
    assert data["ok"] is True
    for expected in ("config.yaml", "pytest.ini", ".env.example", "run.sh", "scripts/svc.sh", "requirements.txt"):
        assert expected in data["infra_manifest_files"], f"Missing {expected}"
    assert "tests/test_calc.py" in data["archived_test_files"]
    assert (arch_dir / "tests" / "test_calc.py").is_file()
    assert not (pure_dir / "tests" / "test_calc.py").exists()
    assert "Docstring" not in (pure_dir / "calc.py").read_text(encoding="utf-8")


def test_slice_sandbox_prd_freeze_privacy_setup_roundtrip(tmp_path: Path) -> None:
    repo = tmp_path / "app"
    repo.mkdir()
    _init_git_repo(repo)
    (repo / ".gitignore").write_text(".v0x/\n", encoding="utf-8")
    (repo / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    (repo / "helper.py").write_text("from calc import add\n\ndef double(x: int) -> int:\n    return add(x, x)\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)

    pure_dir = repo / ".v0x" / "pure"
    assert runner.invoke(app, ["strip", "--project-root", str(repo), "--output-dir", str(pure_dir), "--json"]).exit_code == 0

    # slice with 1-hop contract
    s_res = runner.invoke(app, ["slice", "--pure-dir", str(pure_dir), "--modules", "helper.py", "--with-1hop", "--json"])
    assert s_res.exit_code == 0, s_res.output
    s_data = json.loads(s_res.stdout)
    assert "calc.py" in s_data["downstream_modules"]
    assert "def add" in s_data["neighbor_contracts_text"]

    # sandbox (isolated profile)
    sb_res = runner.invoke(
        app,
        [
            "sandbox",
            "--project-root",
            str(repo),
            "--pure-dir",
            ".v0x/pure",
            "--profile",
            "isolated",
            "--command",
            f"{sys.executable} -c \"import helper; assert helper.double(4) == 8; print('DOUBLE_OK')\"",
            "--json",
        ],
    )
    assert sb_res.exit_code == 0, sb_res.output
    assert "DOUBLE_OK" in json.loads(sb_res.stdout)["stdout_excerpt"]

    # sandbox resolves relative --overlay-dir against --project-root (not CWD)
    ov_dir = repo / ".v0x" / "tests-sandbox" / "legacy"
    ov_dir.mkdir(parents=True, exist_ok=True)
    (ov_dir / "ov_probe.py").write_text("from helper import double\nassert double(3) == 6\nprint('REL_OVERLAY_OK')\n", encoding="utf-8")
    sb_ov = runner.invoke(
        app,
        [
            "sandbox",
            "--project-root",
            str(repo),
            "--pure-dir",
            ".v0x/pure",
            "--overlay-dir",
            ".v0x/tests-sandbox/legacy",
            "--profile",
            "isolated",
            "--command",
            f"{sys.executable} ov_probe.py",
            "--json",
        ],
    )
    assert sb_ov.exit_code == 0, sb_ov.output
    assert "REL_OVERLAY_OK" in json.loads(sb_ov.stdout)["stdout_excerpt"]

    # prd schema / validate / diff / mindmap
    schema_path = tmp_path / "prd_schema.json"
    assert runner.invoke(app, ["prd", "schema", "--output", str(schema_path), "--json"]).exit_code == 0
    assert schema_path.is_file()

    v0_path = tmp_path / "prd_v0.json"
    vn_path = tmp_path / "prd_vn.json"
    v0_path.write_text(_sample_prd("v0").model_dump_json(indent=2), encoding="utf-8")
    vn_path.write_text(_sample_prd("v1").model_dump_json(indent=2), encoding="utf-8")
    assert runner.invoke(app, ["prd", "validate", str(v0_path), "--json"]).exit_code == 0

    diff_html = repo / ".v0x" / "dual_diff.html"
    d_res = runner.invoke(
        app,
        [
            "prd",
            "diff",
            "--v0",
            str(v0_path),
            "--curr",
            str(vn_path),
            "--round",
            "1",
            "--html-out",
            str(diff_html),
            "--json",
        ],
    )
    assert d_res.exit_code == 0, d_res.output
    d_data = json.loads(d_res.stdout)
    assert d_data["is_converged"] is True
    assert diff_html.is_file()

    mm_html = repo / ".v0x" / "mindmap.html"
    assert runner.invoke(app, ["prd", "mindmap", "--v0", str(v0_path), "--source-dir", str(repo), "--html-out", str(mm_html), "--json"]).exit_code == 0
    assert mm_html.is_file()

    # freeze check-modules (2 rounds -> frozen)
    fstate = tmp_path / "freeze_state.json"
    r1 = runner.invoke(app, ["freeze", "check-modules", "--pure-dir", str(pure_dir), "--state-file", str(fstate), "--round", "1", "--freeze-rounds", "2", "--json"])
    assert json.loads(r1.stdout)["frozen_module_ids"] == []
    r2 = runner.invoke(app, ["freeze", "check-modules", "--pure-dir", str(pure_dir), "--state-file", str(fstate), "--round", "2", "--freeze-rounds", "2", "--json"])
    assert sorted(json.loads(r2.stdout)["frozen_module_ids"]) == ["calc.py", "helper.py"]

    # prd diff --freeze-state populates frozen_module_ids in JSON and rendered HTML
    frozen_html = repo / ".v0x" / "dual_diff_frozen.html"
    df_res = runner.invoke(
        app,
        [
            "prd",
            "diff",
            "--v0",
            str(v0_path),
            "--curr",
            str(vn_path),
            "--freeze-state",
            str(fstate),
            "--round",
            "2",
            "--html-out",
            str(frozen_html),
            "--json",
        ],
    )
    assert df_res.exit_code == 0, df_res.output
    assert json.loads(df_res.stdout)["frozen_module_ids"] == ["calc.py", "helper.py"]
    html_text = frozen_html.read_text(encoding="utf-8")
    assert "calc.py" in html_text and "helper.py" in html_text

    # missing --freeze-state exits 1 with FREEZE_STATE_MISSING
    df_miss = runner.invoke(
        app,
        [
            "prd",
            "diff",
            "--v0",
            str(v0_path),
            "--curr",
            str(vn_path),
            "--freeze-state",
            str(tmp_path / "does_not_exist_freeze.json"),
            "--json",
        ],
    )
    assert df_miss.exit_code == 1
    assert json.loads(df_miss.stdout)["code"] == "FREEZE_STATE_MISSING"

    # freeze lock + verify (comments OK -> exit 0; logic mutation -> exit 1)
    lock_file = tmp_path / "freeze_lock.json"
    assert runner.invoke(app, ["freeze", "lock", "--pure-dir", str(pure_dir), "--lock-file", str(lock_file), "--json"]).exit_code == 0
    (repo / "calc.py").write_text('"""Added doc."""\n# safe comment\ndef add(a: int, b: int) -> int:\n    return a + b\n', encoding="utf-8")
    v_ok = runner.invoke(app, ["freeze", "verify", "--target-dir", str(repo), "--lock-file", str(lock_file), "--json"])
    assert v_ok.exit_code == 0, v_ok.output

    (repo / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a - b\n", encoding="utf-8")
    v_fail = runner.invoke(app, ["freeze", "verify", "--target-dir", str(repo), "--lock-file", str(lock_file), "--json"])
    assert v_fail.exit_code == 1
    assert json.loads(v_fail.stdout)["drift_count"] > 0

    # privacy returns exit 1 on error
    (repo / "leak.md").write_text("path=/" + "home" + "/alice/secret\n", encoding="utf-8")
    p_fail = runner.invoke(app, ["privacy", "--project-root", str(repo), "--json"])
    assert p_fail.exit_code == 1
    assert json.loads(p_fail.stdout)["errors_count"] >= 1
    (repo / "leak.md").unlink()
    p_ok = runner.invoke(app, ["privacy", "--project-root", str(repo), "--json"])
    assert p_ok.exit_code == 0

    # setup --project --target antigravity
    st_res = runner.invoke(app, ["setup", "--project", "--target", "antigravity", "--project-root", str(repo), "--json"])
    assert st_res.exit_code == 0
    assert (repo / ".agents" / "skills" / "v0x" / "SKILL.md").is_file()


def test_cli_regression_worktree_missing_dirs_and_bad_command(tmp_path: Path) -> None:
    repo = tmp_path / "wt_app"
    repo.mkdir()
    _init_git_repo(repo)
    (repo / "mod.py").write_text("def val() -> int:\n    return 7\n", encoding="utf-8")
    (repo / "old.py").write_text("def gone() -> int:\n    return 0\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)

    pure_dir = repo / ".v0x" / "pure"
    # 1. strip --worktree creates and syncs the isolated worktree without TypeError
    s1 = runner.invoke(
        app,
        [
            "strip",
            "--project-root",
            str(repo),
            "--output-dir",
            str(pure_dir),
            "--worktree",
            "--worktree-branch",
            "v0x/test-pure",
            "--json",
        ],
    )
    assert s1.exit_code == 0, s1.output
    s1_data = json.loads(s1.stdout)
    assert s1_data["ok"] is True
    assert s1_data["worktree_relpath"] == ".v0x/worktrees/cli/pure-baseline"
    wt_dir = repo / ".v0x" / "worktrees" / "cli" / "pure-baseline"
    assert (wt_dir / "mod.py").is_file()
    assert (wt_dir / "old.py").is_file()

    # Re-running strip --worktree after deleting old.py prunes stale files in pure_dir and worktree
    (repo / "old.py").unlink()
    s2 = runner.invoke(
        app,
        [
            "strip",
            "--project-root",
            str(repo),
            "--output-dir",
            str(pure_dir),
            "--worktree",
            "--json",
        ],
    )
    assert s2.exit_code == 0, s2.output
    assert not (pure_dir / "old.py").exists()
    assert not (wt_dir / "old.py").exists()

    # 2. sandbox returns structured SandboxError on missing executable
    bad_cmd = runner.invoke(
        app,
        [
            "sandbox",
            "--project-root",
            str(repo),
            "--pure-dir",
            ".v0x/pure",
            "--command",
            "nonexistent_v0x_probe_cmd_xyz --version",
            "--json",
        ],
    )
    assert bad_cmd.exit_code == 1
    assert json.loads(bad_cmd.stdout)["code"] == "COMMAND_EXEC_FAILED"

    # 3. sandbox fails cleanly on missing --overlay-dir
    bad_ov = runner.invoke(
        app,
        [
            "sandbox",
            "--project-root",
            str(repo),
            "--pure-dir",
            ".v0x/pure",
            "--overlay-dir",
            ".v0x/does-not-exist",
            "--command",
            f"{sys.executable} -c \"import mod; print(mod.val())\"",
            "--json",
        ],
    )
    assert bad_ov.exit_code == 1
    assert json.loads(bad_ov.stdout)["code"] == "OVERLAY_DIR_MISSING"

    # 4. prd diff fails cleanly on missing --pure-dir
    v0_path = tmp_path / "v0.json"
    v0_path.write_text(_sample_prd("v0").model_dump_json(indent=2), encoding="utf-8")
    bad_pd = runner.invoke(
        app,
        [
            "prd",
            "diff",
            "--v0",
            str(v0_path),
            "--curr",
            str(v0_path),
            "--pure-dir",
            str(tmp_path / "no_such_pure"),
            "--json",
        ],
    )
    assert bad_pd.exit_code == 1
    assert json.loads(bad_pd.stdout)["code"] == "PURE_DIR_MISSING"
