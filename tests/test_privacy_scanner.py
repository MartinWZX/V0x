"""Deterministic unit tests for zero-exemption privacy scanner and URL sanitizer."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess

import pytest

from v0x.infra.privacy_scanner import (
    sanitize_remote_url,
    scan_paths,
    scan_repository_privacy,
    scan_staged_index,
    scan_text_content,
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


def test_self_repository_zero_exemption_clean() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    if (repo_root / ".git").exists():
        report = scan_repository_privacy(repo_root)
    else:
        relpaths = [
            p.relative_to(repo_root).as_posix()
            for p in sorted(repo_root.rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts
        ]
        report = scan_paths(repo_root, relpaths)
    assert report.passed, f"Unexpected self-scan violations: {report.violations}"
    assert report.scanned_files_count > 0


def test_windows_path_regex_precision_and_false_positive_guards() -> None:
    # Allowed JSON escape sequences & numbered lines
    allowed_samples = [
        '{"prompt": "Q:\\nWhat is your goal?"}',
        '{"prompt": "Q:\\\\nWhat is your goal?"}',
        '{"list": "a:\\n1. First item\\n2. Second item"}',
        '{"unicode": "a:\\u4e2d\\u6587"}',
        '{"hex": "a:\\x20space"}',
        '{"end": "k:\\n"}',
    ]
    for sample in allowed_samples:
        rep = scan_text_content(sample, "<allowed-win>")
        assert rep.passed, f"False positive on {sample!r}: {rep.violations}"

    # Real Windows backslash & forward-slash paths must be flagged
    win_bs_1 = "C" + ":" + "\\" + "Users" + "\\" + "alice" + "\\project"
    win_bs_2 = "C" + ":" + "\\\\" + "Users" + "\\\\" + "alice"
    win_bs_3 = "C" + ":" + "\\" + "new_dir"
    win_fs_1 = "C" + ":" + "/" + "Users" + "/" + "alice" + "/repo"
    win_fs_2 = "D" + ":" + "/" + "work" + "/" + "app"

    for sample in (win_bs_1, win_bs_2, win_bs_3, win_fs_1, win_fs_2):
        rep = scan_text_content(sample, "<win-hit>")
        assert not rep.passed, f"Missed Windows path {sample!r}"
        assert all(v.category == "local_abs_path" for v in rep.violations)

    # Forward-slash Windows drive path must NOT double-trigger POSIX rule (only 1 violation!)
    rep_fs = scan_text_content(win_fs_1, "<win-fs-single>")
    assert len(rep_fs.violations) == 1
    assert rep_fs.violations[0].category == "local_abs_path"


def test_posix_path_precision() -> None:
    allowed = "#!/usr/bin/env python3\nredirect = '/dev/null'\nroute = '/api/v1/users'\n"
    assert scan_text_content(allowed, "<posix-ok>").passed

    bad_samples = [
        "/" + "Users" + "/alice/work",
        "/" + "home" + "/bob/code",
        "/" + "root" + "/.config",
        "/" + "mnt" + "/c/work",
        "/" + "Volumes" + "/ExtDrive/data",
        "/" + "var" + "/folders/ab/cd/T",
        "%2F" + "Users" + "%2Falice",
        "file" + "://" + "/tmp/data.json",
    ]
    for sample in bad_samples:
        rep = scan_text_content(sample, "<posix-bad>")
        assert not rep.passed, f"Missed POSIX path {sample!r}"
        assert any(v.category == "local_abs_path" for v in rep.violations)


def test_credentials_conn_strings_npm_and_no_double_email_classification() -> None:
    # npm_config_offline MUST be allowed
    assert scan_text_content("npm_config_offline=true", "<npm-ok>").passed
    # Passwordless ssh://git@github.com/org/repo.git MUST be allowed
    assert scan_text_content("ssh" + "://git" + "@github.com/org/repo.git", "<ssh-ok>").passed
    # bare.git MUST be allowed
    assert scan_text_content("git clone bare.git", "<bare-ok>").passed

    # Real npm token flagged
    npm_tok = "np" + "m_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6"
    rep_npm = scan_text_content(npm_tok, "<npm-bad>")
    assert not rep_npm.passed and rep_npm.violations[0].category == "secret_credential"

    # Single-token HTTPS URL MUST be classified ONLY as secret_credential (NOT pii_data!)
    pat_url = "https" + "://" + "my_secret_token_val" + "@github.com/org/repo.git"
    rep_pat = scan_text_content(pat_url, "<pat-url>")
    assert not rep_pat.passed
    categories = {v.category for v in rep_pat.violations}
    assert categories == {"secret_credential"}, f"Unexpected categories: {categories}"

    # DB & SSH with embedded :password@ flagged
    db_url = "postgres" + "://admin:s3cr3tPass" + "@db.internal.net:5432/app"
    ssh_pw = "ssh" + "://alice:myPass" + "@host.org/repo.git"
    for u in (db_url, ssh_pw):
        rep = scan_text_content(u, "<conn-bad>")
        assert not rep.passed
        assert all(v.category == "secret_credential" for v in rep.violations)

    # PEM private key header flagged
    pem = "-" * 5 + "BEGIN RSA PRIVATE KEY" + "-" * 5
    rep_pem = scan_text_content(pem, "<pem-bad>")
    assert not rep_pem.passed and rep_pem.violations[0].category == "secret_credential"

    # High-entropy quoted password with symbols flagged; 64-hex SHA skipped
    hi_ent_parts = ["K9!mP2$v", "X8#qL5&z", "R4*wN7@b", "T6%yC3^d", "F1+hJ0=u"]
    hi_ent = 'api_secret = "' + "".join(hi_ent_parts) + '"'
    rep_ent = scan_text_content(hi_ent, "<ent-bad>")
    assert not rep_ent.passed and rep_ent.violations[0].category == "secret_credential"

    sha_ok = 'token = "' + ("a1b2c3d4" * 8) + '"'
    assert scan_text_content(sha_ok, "<sha-ok>").passed


def test_email_and_cn_id_precision() -> None:
    # Allowed synthetic/decorator/SCP patterns
    safe_text = "\n".join(
        [
            "git" + "@github.com:org/repo.git",
            "v0x-bot" + "@users.noreply.github.com",
            "dev" + "@example.com",
            '{"code": "x = 1\\n@app.command\\ndef main(): pass"}',
            "bare.git",
        ]
    )
    rep_safe = scan_text_content(safe_text, "<email-ok>")
    assert rep_safe.passed, f"Unexpected email false positives: {rep_safe.violations}"

    # Real email flagged
    real_email = "alice.smith" + "@" + "corp-domain.io"
    rep_email = scan_text_content(real_email, "<email-bad>")
    assert not rep_email.passed and rep_email.violations[0].category == "pii_data"

    # Valid 18-digit CN ID computed dynamically
    prefix17 = "110105" + "19900307" + "123"
    weights = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
    check = "10X98765432"[sum(int(prefix17[i]) * weights[i] for i in range(17)) % 11]
    valid_id = prefix17 + check
    rep_id = scan_text_content(f"id={valid_id}", "<cn-id-bad>")
    assert not rep_id.passed and rep_id.violations[0].category == "pii_data"

    # Invalid checksum or invalid Gregorian date allowed
    bad_check = prefix17 + ("0" if check != "0" else "1")
    bad_date = "110105" + "19900230" + "123"
    bad_date_check = "10X98765432"[sum(int(bad_date[i]) * weights[i] for i in range(17)) % 11]
    assert scan_text_content(f"a={bad_check} b={bad_date + bad_date_check}", "<cn-id-ok>").passed


def test_private_ip_lockfile_exemption_and_git_boundary_symlinks(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / ".gitignore").write_text(".venv/\n.v0x/\n", encoding="utf-8")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")

    # Ignored .venv containing fake secret MUST NOT be scanned
    venv_dir = repo / ".venv"
    venv_dir.mkdir()
    (venv_dir / "leak.txt").write_text("/" + "home" + "/ignored_user/secret\n", encoding="utf-8")

    # Lockfile with private IP MUST be exempted from private_network check
    priv_ip = ".".join(["192", "168", "1", "42"])
    (repo / "uv.lock").write_text(f"# meta {priv_ip}\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")

    rep_clean = scan_repository_privacy(repo)
    assert rep_clean.passed, f"Expected clean repo: {rep_clean.violations}"

    # Normal source file with private IP MUST fail
    (repo / "net.py").write_text(f"HOST = '{priv_ip}'\n", encoding="utf-8")
    rep_ip = scan_repository_privacy(repo)
    assert not rep_ip.passed and any(v.category == "private_network" for v in rep_ip.violations)
    (repo / "net.py").unlink()

    # Escaping symlink staged in index (mode 120000) MUST fail via cat-file
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    link = repo / "escape_link"
    os.symlink(str(outside), link)
    _git(repo, "add", "escape_link")
    rep_idx = scan_staged_index(repo)
    assert not rep_idx.passed and any(v.category == "unsafe_symlink" for v in rep_idx.violations)

    # scan_paths also catches forbidden .env and allows .env.example
    (repo / ".env").write_text("A=1\n", encoding="utf-8")
    (repo / ".env.example").write_text("A=placeholder\n", encoding="utf-8")
    rep_env = scan_paths(repo, [".env", ".env.example"])
    assert not rep_env.passed
    assert [v.file_relpath for v in rep_env.violations] == [".env"]


def test_sanitize_remote_url_precision() -> None:
    # Single-letter SCP username with embedded password must NOT be misclassified as Windows drive
    scp_single = "u:p" + "@github.com:o/r.git"
    assert sanitize_remote_url(scp_single) == "u@github.com:o/r.git"

    # Standard SCP with password
    assert sanitize_remote_url("git:secret" + "@github.com:org/repo.git") == "git@github.com:org/repo.git"
    assert sanitize_remote_url("git@github.com:org/repo.git") == "git@github.com:org/repo.git"

    # HTTPS with token + query + fragment
    dirty_https = "https" + "://gh_tok" + "@github.com/org/repo.git?token=abc#sec"
    assert sanitize_remote_url(dirty_https) == "https://github.com/org/repo.git"

    # SSH with password
    dirty_ssh = "ssh" + "://alice:pw" + "@github.com:22/org/repo.git?x=1"
    assert sanitize_remote_url(dirty_ssh) == "ssh://alice@github.com:22/org/repo.git"

    # Local paths and Windows drives -> redacted local URI
    for local_url in (
        "/tmp/bare.git",
        "./bare.git",
        "bare.git",
        "file" + "://" + "/tmp/bare.git",
        "C" + ":\\repos\\bare.git",
        "C" + ":/repos/bare.git",
    ):
        assert sanitize_remote_url(local_url) == "local://redacted-bare-repo"

    # Invalid empty SCP host or empty repo path rejected
    with pytest.raises(ValueError):
        sanitize_remote_url("git" + "@:org/r.git")
    with pytest.raises(ValueError):
        sanitize_remote_url("github.com:")


def test_fixture_warning_grading_vs_strict_all(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "tests").mkdir()
    _git(repo, "init", "-b", "main")

    pem_header = "-" * 5 + "BEGIN PRIVATE KEY" + "-" * 5
    fake_email = "tester" + "@" + "example.local"
    (repo / "tests" / "test_sample.py").write_text(
        f'EMAIL = "{fake_email}"\nPEM = "{pem_header}"\n',
        encoding="utf-8",
    )
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")

    # Default mode: synthetic fixture email & PEM header are downgraded to warning -> passed=True
    rep_default = scan_repository_privacy(repo)
    assert rep_default.passed is True
    assert rep_default.errors_count == 0
    assert rep_default.warnings_count == 2
    assert all(v.severity == "warning" for v in rep_default.violations)

    # strict_all=True: all violations remain blocking errors
    rep_strict = scan_repository_privacy(repo, strict_all=True)
    assert rep_strict.passed is False
    assert rep_strict.errors_count == 2

    # Real local absolute path inside tests/ MUST STILL BE error even in default mode!
    bad_path = "/" + "home" + "/alice/secret"
    (repo / "tests" / "test_sample.py").write_text(f'P = "{bad_path}"\n', encoding="utf-8")
    rep_abs = scan_repository_privacy(repo)
    assert rep_abs.passed is False
    assert any(v.category == "local_abs_path" and v.severity == "error" for v in rep_abs.violations)


def test_nested_forbidden_local_state_reports_matched_segment(tmp_path: Path) -> None:
    repo = tmp_path / "nested_repo"
    repo.mkdir()
    rep = scan_paths(repo, ["packages/sub/.v0x/state.json"])
    assert rep.passed is False
    assert len(rep.violations) == 1
    assert ".v0x" in rep.violations[0].redacted_snippet
    assert "packages" not in rep.violations[0].redacted_snippet
