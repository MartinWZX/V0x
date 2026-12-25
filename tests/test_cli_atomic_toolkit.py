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


def test_end_to_end_worktree_pure_loop_freeze_guard_merge_judgments_and_sandbox_strict(tmp_path: Path) -> None:
    # 1. Auto-detect Entry A (greenfield) vs Entry B (brownfield)
    empty_dir = tmp_path / "green_proj"
    empty_dir.mkdir()
    det_green = runner.invoke(app, ["strip", "--project-root", str(empty_dir), "--detect-only", "--json"])
    assert det_green.exit_code == 0
    assert json.loads(det_green.stdout)["recommended_entry"] == "greenfield"

    # Greenfield empty pure-baseline worktree bootstrap (--allow-empty)
    init_green = runner.invoke(
        app,
        [
            "strip",
            "--project-root",
            str(empty_dir),
            "--worktree",
            "--allow-empty",
            "--commit-message",
            "chore(v0x): pure-baseline r0",
            "--json",
        ],
    )
    assert init_green.exit_code == 0, init_green.output
    assert (empty_dir / ".v0x" / "worktrees" / "cli" / "pure-baseline").is_dir()

    # 2. Brownfield worktree-anchored Stage 2 multi-round loop (non-Git dir auto-bootstraps!)
    repo = tmp_path / "brown_proj"
    repo.mkdir()
    (repo / "README.md").write_text("# Human Docs\n", encoding="utf-8")
    (repo / "calc.py").write_text('"""doc"""\ndef add(a: int, b: int) -> int:\n    return a + b\n', encoding="utf-8")
    (repo / "obsolete.py").write_text("def dead() -> int:\n    return 0\n", encoding="utf-8")

    det_brown = runner.invoke(app, ["strip", "--project-root", str(repo), "--detect-only", "--json"])
    assert det_brown.exit_code == 0
    assert json.loads(det_brown.stdout)["recommended_entry"] == "brownfield"

    r0 = runner.invoke(
        app,
        [
            "strip",
            "--project-root",
            str(repo),
            "--worktree",
            "--commit-message",
            "chore(v0x): pure-baseline r0",
            "--json",
        ],
    )
    assert r0.exit_code == 0, r0.output
    r0_data = json.loads(r0.stdout)
    assert r0_data["worktree_head_sha"] is not None
    wt_dir = repo / ".v0x" / "worktrees" / "cli" / "pure-baseline"
    pure_dir = repo / ".v0x" / "pure"

    # Round 1: Agent 2 writes a stub inside pure-baseline -> --fail-on-stubs MUST exit 1!
    (wt_dir / "stub_mod.py").write_text("def todo_fn(x: int) -> int:\n    pass\n", encoding="utf-8")
    r_stub = runner.invoke(
        app,
        [
            "strip",
            "--project-root",
            str(wt_dir),
            "--output-dir",
            str(pure_dir),
            "--sync-worktree",
            "--fail-on-stubs",
            "--json",
        ],
    )
    assert r_stub.exit_code == 1
    assert json.loads(r_stub.stdout)["stub_gate_failed"] is True
    (wt_dir / "stub_mod.py").unlink()

    # Round 1 real edit: delete obsolete.py & add mul.py with comments inside pure-baseline -> in-place purify + commit!
    (wt_dir / "obsolete.py").unlink()
    (wt_dir / "mul.py").write_text("# comment to strip\ndef mul(a: int, b: int) -> int:\n    return a * b\n", encoding="utf-8")
    r1 = runner.invoke(
        app,
        [
            "strip",
            "--project-root",
            str(wt_dir),
            "--output-dir",
            str(pure_dir),
            "--sync-worktree",
            "--prune-dead",
            "--fail-on-stubs",
            "--commit-message",
            "chore(v0x): pure-baseline r1",
            "--json",
        ],
    )
    assert r1.exit_code == 0, r1.output
    assert "# comment to strip" not in (wt_dir / "mul.py").read_text(encoding="utf-8")
    assert not (wt_dir / "obsolete.py").exists()

    # slice --since HEAD~1 detects full_small_repo by default and incremental_diff_1hop + deleted_modules with --changed-only
    slice_full = runner.invoke(
        app,
        ["slice", "--pure-dir", str(pure_dir), "--project-root", str(wt_dir), "--since", "HEAD~1", "--json"],
    )
    assert slice_full.exit_code == 0, slice_full.output
    sf_data = json.loads(slice_full.stdout)
    assert sf_data["analysis_strategy"] == "full_small_repo"
    assert sf_data["git_diff_summary"]["added_modules"] == ["mul.py"]
    assert sf_data["git_diff_summary"]["deleted_modules"] == ["obsolete.py"]

    slice_inc_path = repo / ".v0x" / "slice_r2.json"
    slice_inc = runner.invoke(
        app,
        [
            "slice",
            "--pure-dir",
            str(pure_dir),
            "--project-root",
            str(wt_dir),
            "--since",
            "HEAD~1",
            "--changed-only",
            "--output-file",
            str(slice_inc_path),
            "--json",
        ],
    )
    assert slice_inc.exit_code == 0, slice_inc.output
    si_data = json.loads(slice_inc.stdout)
    assert si_data["analysis_strategy"] == "incremental_diff_1hop"
    assert si_data["deleted_modules"] == ["obsolete.py"]

    # 3. Hook 3 freeze guard: mutating a frozen module MUST exit 1 without unfreezing!
    fstate = repo / ".v0x" / "freeze_state.json"
    assert runner.invoke(app, ["freeze", "check-modules", "--pure-dir", str(pure_dir), "--state-file", str(fstate), "--round", "1", "--freeze-rounds", "2", "--json"]).exit_code == 0
    assert runner.invoke(app, ["freeze", "check-modules", "--pure-dir", str(pure_dir), "--state-file", str(fstate), "--round", "2", "--freeze-rounds", "2", "--json"]).exit_code == 0
    assert runner.invoke(app, ["freeze", "check-modules", "--pure-dir", str(pure_dir), "--state-file", str(fstate), "--verify-only", "--json"]).exit_code == 0

    (pure_dir / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a - b\n", encoding="utf-8")
    mut_res = runner.invoke(
        app,
        ["freeze", "check-modules", "--pure-dir", str(pure_dir), "--state-file", str(fstate), "--round", "3", "--json"],
    )
    assert mut_res.exit_code == 1
    assert any("FROZEN_MODULE_MUTATED: calc.py" in v for v in json.loads(mut_res.stdout)["violations"])
    # Restore calc.py
    (pure_dir / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")

    # 4. prd merge + prd diff --judge-slice-out + --judgments + mindmap --vn --diff-report
    v0_prd = _sample_prd("V0x", responsibility="Add two ints")
    v1_rephrased = _sample_prd("v1", responsibility="Sum two integers")
    v1_rephrased.source_mode = "reverse_engineered"
    v1_rephrased.boundaries.negative_boundaries = []
    v0_p = tmp_path / "v0_sem.json"
    v1_p = tmp_path / "v1_sem.json"
    v0_p.write_text(v0_prd.model_dump_json(indent=2), encoding="utf-8")
    v1_p.write_text(v1_rephrased.model_dump_json(indent=2), encoding="utf-8")

    # prd merge prunes obsolete.py via --slice-file
    base_with_obs = _sample_prd("v1")
    base_with_obs.modules.append(
        ModuleSpec(entity_id="obsolete.py", file_path="obsolete.py", language="python", responsibility="Old")
    )
    base_obs_p = tmp_path / "base_obs.json"
    merged_p = tmp_path / "merged_v2.json"
    base_obs_p.write_text(base_with_obs.model_dump_json(indent=2), encoding="utf-8")
    m_res = runner.invoke(
        app,
        [
            "prd",
            "merge",
            "--base",
            str(base_obs_p),
            "--slice-file",
            str(slice_inc_path),
            "--version-tag",
            "v2",
            "--output",
            str(merged_p),
            "--json",
        ],
    )
    assert m_res.exit_code == 0, m_res.output
    assert json.loads(m_res.stdout)["modules_count"] == 1

    # prd diff --judge-slice-out then --judgments -> converges to 100%!
    jslice_p = tmp_path / "judge_slice.json"
    d1 = runner.invoke(
        app,
        [
            "prd",
            "diff",
            "--v0",
            str(v0_p),
            "--curr",
            str(v1_p),
            "--judge-slice-out",
            str(jslice_p),
            "--theta",
            "98.0",
            "--json",
        ],
    )
    assert d1.exit_code == 0, d1.output
    d1_data = json.loads(d1.stdout)
    assert d1_data["needs_semantic_judge"] is True
    assert d1_data["is_converged"] is False

    judgments_p = tmp_path / "judgments.json"
    judgments_p.write_text(
        json.dumps(
            {
                "round_num": 1,
                "judgments": [
                    {
                        "schema_key": "modules[calc.py].functions[calc.py::add].responsibility",
                        "entity_id": "calc.py::add",
                        "aspect": "semantics",
                        "comparison_kind": "both",
                        "verdict": "EQUIVALENT",
                        "rationale": "Same addition semantics",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    diff_html = repo / ".v0x" / "dual_diff_sem.html"
    d2 = runner.invoke(
        app,
        [
            "prd",
            "diff",
            "--v0",
            str(v0_p),
            "--curr",
            str(v1_p),
            "--judgments",
            str(judgments_p),
            "--theta",
            "98.0",
            "--html-out",
            str(diff_html),
            "--json",
        ],
    )
    assert d2.exit_code == 0, d2.output
    d2_data = json.loads(d2.stdout)
    assert d2_data["is_converged"] is True
    assert d2_data["field_alignment_stats"]["semantically_equivalent_keys"] == 1

    diff_json_p = tmp_path / "final_diff.json"
    diff_json_p.write_text(json.dumps(d2_data), encoding="utf-8")

    # 5. Stage-3 freeze lock --sync-to . removes obsolete.py, syncs mul.py, keeps README.md, and freeze verify passes!
    lock_p = repo / ".v0x" / "freeze_lock.json"
    lk = runner.invoke(
        app,
        ["freeze", "lock", "--pure-dir", str(pure_dir), "--lock-file", str(lock_p), "--sync-to", str(repo), "--json"],
    )
    assert lk.exit_code == 0, lk.output
    assert json.loads(lk.stdout)["deleted_obsolete_files"] == ["obsolete.py"]
    assert not (repo / "obsolete.py").exists()
    assert (repo / "mul.py").is_file()
    assert (repo / "README.md").read_text(encoding="utf-8") == "# Human Docs\n"

    vf = runner.invoke(app, ["freeze", "verify", "--target-dir", str(repo), "--lock-file", str(lock_p), "--json"])
    assert vf.exit_code == 0, vf.output

    # mindmap with --vn & --diff-report
    mm_p = repo / ".v0x" / "final_mindmap.html"
    mm = runner.invoke(
        app,
        [
            "prd",
            "mindmap",
            "--v0",
            str(v0_p),
            "--vn",
            str(v1_p),
            "--diff-report",
            str(diff_json_p),
            "--source-dir",
            str(repo),
            "--html-out",
            str(mm_p),
            "--json",
        ],
    )
    assert mm.exit_code == 0, mm.output
    assert json.loads(mm.stdout)["audit_summary"]["alignment_score"] == 100.0

    # 6. sandbox --strict-tests blocks hollow print('PASS') and --cleanup succeeds
    hollow_sb = runner.invoke(
        app,
        [
            "sandbox",
            "--project-root",
            str(repo),
            "--pure-dir",
            ".v0x/pure",
            "--strict-tests",
            "--command",
            f"{sys.executable} -c \"print('PASS')\"",
            "--json",
        ],
    )
    assert hollow_sb.exit_code == 1
    assert "NO_INVOCATION_OR_IMPORT" in json.loads(hollow_sb.stdout)["anti_fabrication_errors"]

    cl_sb = runner.invoke(app, ["sandbox", "--cleanup", "--project-root", str(repo), "--json"])
    assert cl_sb.exit_code == 0

    # 7. setup --install-cli wires install_cli_binary cleanly
    from unittest.mock import patch

    fake_home = tmp_path / "fake_home"
    fake_home.mkdir()
    with patch("v0x.cli.install_cli_binary", return_value={"installer": "uv", "source": "demo"}) as mock_cli:
        st_cli = runner.invoke(
            app,
            [
                "setup",
                "--global",
                "--target",
                "cursor",
                "--install-cli",
                "--home-dir",
                str(fake_home),
                "--json",
            ],
        )
    assert st_cli.exit_code == 0, st_cli.output
    st_data = json.loads(st_cli.stdout)
    assert st_data["cli_install"]["installer"] == "uv"
    assert ".cursor/skills/v0x/SKILL.md" in st_data["installed"]
    mock_cli.assert_called_once()


def test_prd_diff_accumulates_multiple_rounds_in_single_html(tmp_path: Path) -> None:
    import re

    v0_p = tmp_path / "v0.json"
    v1_p = tmp_path / "v1.json"
    v2_p = tmp_path / "v2.json"
    v0_p.write_text(_sample_prd("V0x", responsibility="Add two ints").model_dump_json(indent=2), encoding="utf-8")
    v1_p.write_text(_sample_prd("v1", responsibility="Sum two integers").model_dump_json(indent=2), encoding="utf-8")
    v2_p.write_text(_sample_prd("v2", responsibility="Add two ints").model_dump_json(indent=2), encoding="utf-8")

    single_html = tmp_path / "v0x_report.html"
    r1 = runner.invoke(
        app,
        ["prd", "diff", "--v0", str(v0_p), "--curr", str(v1_p), "--round", "1", "--html-out", str(single_html), "--json"],
    )
    assert r1.exit_code == 0, r1.output
    r2 = runner.invoke(
        app,
        [
            "prd",
            "diff",
            "--v0",
            str(v0_p),
            "--prev",
            str(v1_p),
            "--curr",
            str(v2_p),
            "--round",
            "2",
            "--html-out",
            str(single_html),
            "--json",
        ],
    )
    assert r2.exit_code == 0, r2.output
    html = single_html.read_text(encoding="utf-8")
    m = re.search(r'<script id="v0x-dual-diff-data" type="application/json">(.*?)</script>', html, flags=re.DOTALL)
    assert m is not None
    payload = json.loads(m.group(1))
    assert len(payload["rounds"]) == 2
    assert [r["round_num"] for r in payload["rounds"]] == [1, 2]
    assert payload["active_round_index"] == 1
    assert payload["rounds"][1]["current_version_tag"] == "v2"

