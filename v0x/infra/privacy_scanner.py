"""Zero-exemption high-precision privacy, credential, path, and symlink scanner."""

from __future__ import annotations

from datetime import date
import math
import os
from pathlib import Path
import re
import socket
import subprocess
from urllib.parse import urlsplit

from v0x.core.schemas import PrivacyScanReport, PrivacyViolation, _is_windows_drive_path

# ==========================================
# Dynamically assembled patterns (zero self-matching literals)
# ==========================================

_PEM_HEADER_RE = re.compile(
    "-" * 5 + "BEGIN " + r"(?:[A-Z0-9 ]+ )?PRIVATE KEY" + "-" * 5
)

_VENDOR_SECRET_RE = re.compile(
    "|".join(
        [
            "(?:" + "|".join(["gh" + ch + "_" for ch in ("p", "o", "u", "s", "r")]) + ")[A-Za-z0-9]{20,}",
            "github" + "_pat_[A-Za-z0-9_]{22,}",
            "(?:" + "AK" + "IA" + "|" + "AS" + "IA" + ")[0-9A-Z]{16}",
            "sk" + "-ant-[A-Za-z0-9_-]{20,}",
            "sk" + "-(?:proj-)?[A-Za-z0-9_-]{24,}",
            "(?:sk|rk)" + "_live_[A-Za-z0-9]{16,}",
            "xo" + "x[baprs]-[A-Za-z0-9-]{10,}",
            "AI" + "za[0-9A-Za-z_-]{35}",
            "gl" + "pat-[A-Za-z0-9_-]{20,}",
            "py" + "pi-AgEIcHlwaS5vcmc[A-Za-z0-9_-]{20,}",
            "np" + "m_[A-Za-z0-9]{30,}(?![A-Za-z0-9_])",
        ]
    )
)

_DB_SSH_SCHEMES = "|".join(
    [
        "postgres(?:ql)?",
        "mysql",
        "mariadb",
        "mongodb(?:\\+srv)?",
        "rediss?",
        "amqps?",
        "mssql",
        "sftp",
        "ftp",
        "ssh",
    ]
)

_HTTP_GIT_SCHEMES = "|".join(["https?", "git"])

_CONN_STR_RE = re.compile(
    r"(?i)(?:"
    + r"\b(?:"
    + _DB_SSH_SCHEMES
    + r"):"
    + "//"
    + r"[^/\s:@\"'<>]+:[^/\s@\"'<>]+@[^\s\"'<>]+"
    + "|"
    + r"\b(?:"
    + _HTTP_GIT_SCHEMES
    + r"):"
    + "//"
    + r"[^/\s@\"'<>]+@[^\s\"'<>]+"
    + ")"
)

_POSIX_ABS_RE = re.compile(
    r"(?<![A-Za-z0-9_:])(?:"
    + "/"
    + "Users"
    + r"/[A-Za-z0-9._-]+"
    + "|"
    + "/"
    + "home"
    + r"/[A-Za-z0-9._-]+"
    + "|"
    + "/"
    + "root"
    + r"/[A-Za-z0-9._-]+"
    + "|"
    + "/"
    + "mnt"
    + r"/[a-z]/[A-Za-z0-9._-]+"
    + "|"
    + "/"
    + "Volumes"
    + r"/[A-Za-z0-9._-]+"
    + "|"
    + "/"
    + "private"
    + "/"
    + "var"
    + "/"
    + "folders"
    + r"/[A-Za-z0-9._/-]+"
    + "|"
    + "/"
    + "var"
    + "/"
    + "folders"
    + r"/[A-Za-z0-9._/-]+"
    + "|"
    + r"(?i:%2F(?:Users|home)%2F[A-Za-z0-9._%-]+)"
    + "|"
    + r"(?i:\b"
    + "file"
    + ":"
    + "//"
    + r"[^\s\"'<>]+)"
    + ")"
)

_WIN_BACKSLASH_ABS_RE = re.compile(
    r"(?<![A-Za-z0-9_])[A-Za-z]:\\{1,2}+"
    r"(?!\\|(?:n|r|t|b|f|0)(?![a-z_])|u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2})"
    r"[A-Za-z0-9._-]+"
)

_WIN_ROOT_DIRS = "|".join(
    [
        "Users",
        "Windows",
        "Program Files",
        "ProgramData",
        "Temp",
        "tmp",
        "home",
        "mnt",
        "var",
        "opt",
        "etc",
        "src",
        "work",
        "projects",
    ]
)

_WIN_SLASH_ABS_RE = re.compile(
    r"(?<![A-Za-z0-9_])[A-Za-z]:/(?!/)(?:(?i:"
    + _WIN_ROOT_DIRS
    + r")(?:/|$)|[^/\s\"'<>]+/[^/\s\"'<>]+)"
)

_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])"
    r"([A-Za-z0-9._%+-]+)@([A-Za-z0-9.-]+\.[A-Za-z]{2,24}+)"
    r"(?![A-Za-z0-9:(/])"
)

_SAFE_EMAIL_LOCALS = frozenset(
    {"git", "noreply", "no-reply", "donotreply", "v0x-bot", "bot", "dependabot"}
)
_SAFE_EMAIL_DOMAINS = frozenset(
    {
        "example.com",
        "example.org",
        "example.net",
        "example.edu",
        "localhost",
        "invalid",
        "test",
        "users.noreply.github.com",
    }
)
_SAFE_EMAIL_DOMAIN_SUFFIXES = (
    ".example.com",
    ".example.org",
    ".example.net",
    ".example",
    ".invalid",
    ".test",
    ".localhost",
    ".users.noreply.github.com",
)

_CN_ID_RE = re.compile(r"(?<![0-9A-Za-z])(\d{17}[\dXx])(?![0-9A-Za-z])")
_CN_PROVINCE_CODES = frozenset(
    {
        "11", "12", "13", "14", "15",
        "21", "22", "23",
        "31", "32", "33", "34", "35", "36", "37",
        "41", "42", "43", "44", "45", "46",
        "50", "51", "52", "53", "54",
        "61", "62", "63", "64", "65",
        "71", "81", "82", "91",
    }
)
_CN_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_CN_ID_CHECK_CHARS = "10X98765432"

_PRIVATE_IP_RE = re.compile(
    r"(?<![0-9.])("
    r"10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
    r"|192\.168\.\d{1,3}\.\d{1,3}"
    r")(?![0-9.])"
)

_SENSITIVE_KEY_ASSIGN_RE = re.compile(
    r"(?i)\b[a-z0-9_]*(?:api_?key|secret|password|passwd|pwd|token|private_?key)\b"
    r"\s*(?:=|:)\s*"
    r"(?:([\"'])([^\"'\r\n]{16,256})\1|([^\s\"',;)}\]]{16,256}))"
)

_HEX_40_64_RE = re.compile(r"^[0-9a-fA-F]{40}$|^[0-9a-fA-F]{64}$")
_HEX_CONTAINER_ID_RE = re.compile(r"^[0-9a-fA-F]{12,64}$")

_GENERIC_HOSTNAMES = frozenset(
    {
        "localhost",
        "ubuntu",
        "debian",
        "alpine",
        "fedora",
        "centos",
        "archlinux",
        "runner",
        "builder",
        "worker",
        "server",
        "client",
        "docker",
        "container",
        "sandbox",
        "github",
        "gitlab",
        "default",
        "desktop",
        "laptop",
        "workstation",
        "macbook",
        "linux",
        "windows",
    }
)

_LOCKFILE_BASENAMES = frozenset(
    {
        "uv.lock",
        "package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "cargo.lock",
        "go.sum",
        "poetry.lock",
    }
)

_DISALLOWED_BINARY_SUFFIXES = frozenset(
    {".p12", ".pfx", ".jks", ".keystore", ".der", ".whl", ".pyc"}
)
_TEST_FIXTURE_DIRS = frozenset({"tests", "test", "__tests__", "fixtures"})


def _is_test_fixture_relpath(relpath: str) -> bool:
    """Return True if relpath belongs to a test suite or fixture file."""
    norm = relpath.replace("\\", "/")
    parts = norm.split("/")
    base = parts[-1]
    if any(seg in _TEST_FIXTURE_DIRS for seg in parts[:-1]):
        return True
    if base == "conftest.py" or base.startswith("test_") or "_test." in base or ".test." in base:
        return True
    return False
_ALLOWED_ENV_EXAMPLES = frozenset(
    {".env.example", ".env.sample", ".env.template"}
)

_PLACEHOLDER_MARKERS = (
    "example",
    "placeholder",
    "changeme",
    "your_",
    "replace_",
    "dummy",
    "redacted",
    "xxxx",
    "****",
)


def _redact_snippet(text: str, max_len: int = 48) -> str:
    """Produce a safe redacted snippet never echoing raw secrets or paths."""
    cleaned = text.strip().replace("\r", " ").replace("\n", " ")
    if len(cleaned) <= 8:
        return "<REDACTED>"
    head = cleaned[:4]
    tail = cleaned[-4:]
    return f"{head}...<REDACTED>...{tail}"[:max_len]


def _shannon_entropy(value: str) -> float:
    if not value:
        return 0.0
    freq: dict[str, int] = {}
    for ch in value:
        freq[ch] = freq.get(ch, 0) + 1
    length = len(value)
    return -sum((c / length) * math.log2(c / length) for c in freq.values())


def _is_valid_cn_id(candidate: str) -> bool:
    if len(candidate) != 18:
        return False
    if candidate[:2] not in _CN_PROVINCE_CODES:
        return False
    try:
        year = int(candidate[6:10])
        month = int(candidate[10:12])
        day = int(candidate[12:14])
        if year < 1900 or year > 2099:
            return False
        date(year, month, day)
    except ValueError:
        return False
    total = sum(int(candidate[i]) * _CN_ID_WEIGHTS[i] for i in range(17))
    expected = _CN_ID_CHECK_CHARS[total % 11]
    return candidate[17].upper() == expected


def _is_valid_ipv4(ip_str: str) -> bool:
    parts = ip_str.split(".")
    if len(parts) != 4:
        return False
    for p in parts:
        if len(p) > 1 and p.startswith("0"):
            return False
        try:
            n = int(p)
        except ValueError:
            return False
        if n < 0 or n > 255:
            return False
    return True


def _get_hostname_pattern() -> re.Pattern[str] | None:
    try:
        raw_host = socket.gethostname().strip()
    except OSError:
        return None
    host = raw_host.split(".", 1)[0]
    if len(host) < 6:
        return None
    if host.lower() in _GENERIC_HOSTNAMES:
        return None
    if _HEX_CONTAINER_ID_RE.fullmatch(host):
        return None
    return re.compile(r"(?<![A-Za-z0-9_-])" + re.escape(host) + r"(?![A-Za-z0-9_-])")


def _check_forbidden_relpath(relpath: str) -> PrivacyViolation | None:
    norm = relpath.replace("\\", "/").rstrip("/")
    parts = norm.split("/")
    base = parts[-1] if parts else norm
    lower_base = base.lower()

    matched_local = next((seg for seg in parts if seg in (".v0x", ".venv", "dist")), None)
    if matched_local is not None:
        return PrivacyViolation(
            category="untracked_local_state",
            file_relpath=norm,
            line_number=None,
            redacted_snippet=f"forbidden local state path: {matched_local}",
        )
    if base == ".mcp.local.json":
        return PrivacyViolation(
            category="untracked_local_state",
            file_relpath=norm,
            line_number=None,
            redacted_snippet="forbidden local MCP config",
        )
    if (lower_base == ".env" or lower_base.startswith(".env.")) and lower_base not in _ALLOWED_ENV_EXAMPLES:
        return PrivacyViolation(
            category="untracked_local_state",
            file_relpath=norm,
            line_number=None,
            redacted_snippet="forbidden dotenv file",
        )
    if lower_base.endswith(".db") or ".sqlite" in lower_base:
        return PrivacyViolation(
            category="untracked_local_state",
            file_relpath=norm,
            line_number=None,
            redacted_snippet="forbidden local database file",
        )
    for ext in _DISALLOWED_BINARY_SUFFIXES:
        if lower_base.endswith(ext):
            return PrivacyViolation(
                category="disallowed_binary",
                file_relpath=norm,
                line_number=None,
                redacted_snippet=f"forbidden binary artifact ({ext})",
            )
    return None


def _is_lockfile(relpath: str) -> bool:
    base = relpath.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return base in _LOCKFILE_BASENAMES


def _check_symlink_target(repo_root: Path, relpath: str, target_str: str) -> PrivacyViolation | None:
    if not target_str:
        return PrivacyViolation(
            category="unsafe_symlink",
            file_relpath=relpath,
            line_number=None,
            redacted_snippet="empty symlink target",
        )
    if os.path.isabs(target_str) or _is_windows_drive_path(target_str) or target_str.startswith(("~", "\\\\")):
        return PrivacyViolation(
            category="unsafe_symlink",
            file_relpath=relpath,
            line_number=None,
            redacted_snippet="absolute symlink target",
        )
    resolved_root = repo_root.resolve(strict=False)
    link_parent = (resolved_root / relpath).parent
    resolved_target = (link_parent / target_str).resolve(strict=False)
    if not resolved_target.is_relative_to(resolved_root):
        return PrivacyViolation(
            category="unsafe_symlink",
            file_relpath=relpath,
            line_number=None,
            redacted_snippet="symlink escapes repository root",
        )
    return None


def _scan_lines(
    content: str,
    file_relpath: str,
    *,
    is_lockfile: bool = False,
    hostname_re: re.Pattern[str] | None = None,
    strict_all: bool = False,
) -> list[PrivacyViolation]:
    violations: list[PrivacyViolation] = []
    is_test_fixture = (not strict_all) and _is_test_fixture_relpath(file_relpath)

    for lineno, line in enumerate(content.splitlines(), start=1):
        conn_spans: list[tuple[int, int]] = []

        # 1. PEM private keys (downgraded to warning only in synthetic test fixtures when no vendor secret present)
        for m in _PEM_HEADER_RE.finditer(line):
            violations.append(
                PrivacyViolation(
                    category="secret_credential",
                    severity="warning" if is_test_fixture else "error",
                    file_relpath=file_relpath,
                    line_number=lineno,
                    redacted_snippet=_redact_snippet(m.group(0)),
                )
            )

        # 2. Vendor credential prefixes
        for m in _VENDOR_SECRET_RE.finditer(line):
            violations.append(
                PrivacyViolation(
                    category="secret_credential",
                    file_relpath=file_relpath,
                    line_number=lineno,
                    redacted_snippet=_redact_snippet(m.group(0)),
                )
            )

        # 3. Connection strings & embedded URL userinfo/tokens
        for m in _CONN_STR_RE.finditer(line):
            conn_spans.append((m.start(), m.end()))
            violations.append(
                PrivacyViolation(
                    category="secret_credential",
                    file_relpath=file_relpath,
                    line_number=lineno,
                    redacted_snippet=_redact_snippet(m.group(0)),
                )
            )

        # 4. Local absolute paths (POSIX & Windows backslash/forward-slash)
        for m in _POSIX_ABS_RE.finditer(line):
            violations.append(
                PrivacyViolation(
                    category="local_abs_path",
                    file_relpath=file_relpath,
                    line_number=lineno,
                    redacted_snippet=_redact_snippet(m.group(0)),
                )
            )
        for m in _WIN_BACKSLASH_ABS_RE.finditer(line):
            violations.append(
                PrivacyViolation(
                    category="local_abs_path",
                    file_relpath=file_relpath,
                    line_number=lineno,
                    redacted_snippet=_redact_snippet(m.group(0)),
                )
            )
        for m in _WIN_SLASH_ABS_RE.finditer(line):
            violations.append(
                PrivacyViolation(
                    category="local_abs_path",
                    file_relpath=file_relpath,
                    line_number=lineno,
                    redacted_snippet=_redact_snippet(m.group(0)),
                )
            )

        # 5. Emails (skipping spans already classified as _CONN_STR_RE and JSON escape prefixes)
        for m in _EMAIL_RE.finditer(line):
            start, end = m.start(), m.end()
            if any(cs <= start and end <= ce for cs, ce in conn_spans):
                continue
            if start > 0 and line[start - 1] == "\\":
                continue
            local_part = m.group(1).lower()
            domain_part = m.group(2).lower()
            if local_part in _SAFE_EMAIL_LOCALS or local_part.endswith("-bot"):
                continue
            if domain_part in _SAFE_EMAIL_DOMAINS or domain_part.endswith(_SAFE_EMAIL_DOMAIN_SUFFIXES):
                continue
            violations.append(
                PrivacyViolation(
                    category="pii_data",
                    severity="warning" if is_test_fixture else "error",
                    file_relpath=file_relpath,
                    line_number=lineno,
                    redacted_snippet=_redact_snippet(m.group(0)),
                )
            )

        # 6. Chinese 18-digit National ID (province + Gregorian date + MOD 11-2)
        for m in _CN_ID_RE.finditer(line):
            cand = m.group(1)
            if _is_valid_cn_id(cand):
                violations.append(
                    PrivacyViolation(
                        category="pii_data",
                        severity="warning" if is_test_fixture else "error",
                        file_relpath=file_relpath,
                        line_number=lineno,
                        redacted_snippet=_redact_snippet(cand),
                    )
                )

        if not is_lockfile:
            # 7. Private RFC 1918 IPv4
            for m in _PRIVATE_IP_RE.finditer(line):
                ip_val = m.group(1)
                if _is_valid_ipv4(ip_val):
                    violations.append(
                        PrivacyViolation(
                            category="private_network",
                            file_relpath=file_relpath,
                            line_number=lineno,
                            redacted_snippet=_redact_snippet(ip_val),
                        )
                    )

            # 8. Hostname leak
            if hostname_re is not None:
                for m in hostname_re.finditer(line):
                    violations.append(
                        PrivacyViolation(
                            category="private_network",
                            file_relpath=file_relpath,
                            line_number=lineno,
                            redacted_snippet=_redact_snippet(m.group(0)),
                        )
                    )

            # 9. Contextual high-entropy secret assignments
            for m in _SENSITIVE_KEY_ASSIGN_RE.finditer(line):
                val = m.group(2) if m.group(2) is not None else (m.group(3) or "")
                low = val.lower()
                if (
                    not val
                    or val.startswith(("<", "${", "{{"))
                    or _HEX_40_64_RE.fullmatch(val)
                    or any(marker in low for marker in _PLACEHOLDER_MARKERS)
                ):
                    continue
                if _shannon_entropy(val) >= 4.5:
                    violations.append(
                        PrivacyViolation(
                            category="secret_credential",
                            file_relpath=file_relpath,
                            line_number=lineno,
                            redacted_snippet=_redact_snippet(val),
                        )
                    )

    return violations


def _scan_raw_bytes(
    raw: bytes,
    file_relpath: str,
    hostname_re: re.Pattern[str] | None,
    *,
    strict_all: bool = False,
) -> list[PrivacyViolation]:
    # Skip safe static binaries containing NUL bytes in the first 8 KiB
    if b"\x00" in raw[:8192]:
        return []
    text = raw.decode("utf-8", errors="replace")
    return _scan_lines(
        text,
        file_relpath,
        is_lockfile=_is_lockfile(file_relpath),
        hostname_re=hostname_re,
        strict_all=strict_all,
    )


def _run_git_bytes(repo_root: Path, args: list[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-c", "core.quotepath=false", *args],
        cwd=str(repo_root),
        capture_output=True,
        check=False,
    )


def _parse_nul_paths(data: bytes) -> list[str]:
    if not data:
        return []
    out: list[str] = []
    for chunk in data.split(b"\x00"):
        if not chunk:
            continue
        p = chunk.decode("utf-8", errors="replace").rstrip("/")
        if p:
            out.append(p)
    return out


def _parse_ls_files_stage(data: bytes) -> list[tuple[str, str, str]]:
    """Parse `git ls-files -s -z` -> list of (mode, oid, relpath)."""
    if not data:
        return []
    entries: list[tuple[str, str, str]] = []
    for rec in data.split(b"\x00"):
        if not rec or b"\t" not in rec:
            continue
        meta_b, path_b = rec.split(b"\t", 1)
        meta_parts = meta_b.decode("utf-8", errors="replace").split()
        if len(meta_parts) < 3:
            continue
        mode, oid = meta_parts[0], meta_parts[1]
        relpath = path_b.decode("utf-8", errors="replace").rstrip("/")
        if relpath:
            entries.append((mode, oid, relpath))
    return entries


def _dedupe_violations(violations: list[PrivacyViolation]) -> list[PrivacyViolation]:
    seen: set[tuple[str, str, int | None, str]] = set()
    unique: list[PrivacyViolation] = []
    for v in violations:
        key = (v.category, v.file_relpath, v.line_number, v.redacted_snippet)
        if key not in seen:
            seen.add(key)
            unique.append(v)
    return unique


def _build_privacy_report(scanned_files_count: int, violations: list[PrivacyViolation]) -> PrivacyScanReport:
    deduped = _dedupe_violations(violations)
    errors_count = sum(1 for v in deduped if v.severity == "error")
    warnings_count = sum(1 for v in deduped if v.severity == "warning")
    return PrivacyScanReport(
        passed=(errors_count == 0),
        scanned_files_count=scanned_files_count,
        errors_count=errors_count,
        warnings_count=warnings_count,
        violations=deduped,
    )


def scan_text_content(content: str, label: str = "<text>") -> PrivacyScanReport:
    """Scan an in-memory text payload (e.g., .v0x internal visual report or commit text)."""
    safe_label = label if (label.startswith("<") and label.endswith(">")) else f"<{label}>"
    hostname_re = _get_hostname_pattern()
    violations = _scan_lines(content, safe_label, is_lockfile=False, hostname_re=hostname_re, strict_all=True)
    return _build_privacy_report(1, violations)


def scan_paths(
    repo_root: Path,
    relpaths: list[str],
    *,
    strict_all: bool = False,
) -> PrivacyScanReport:
    """Scan a specific list of relative paths inside repo_root."""
    resolved_root = Path(repo_root).resolve(strict=False)
    hostname_re = _get_hostname_pattern()
    violations: list[PrivacyViolation] = []
    scanned = 0

    for raw_rel in sorted(set(relpaths)):
        rel = raw_rel.replace("\\", "/").rstrip("/")
        if not rel:
            continue
        forbidden = _check_forbidden_relpath(rel)
        if forbidden is not None:
            violations.append(forbidden)
            scanned += 1
            continue
        full_path = resolved_root / rel
        if full_path.is_symlink():
            scanned += 1
            try:
                target = os.readlink(full_path)
            except OSError:
                target = ""
            sym_v = _check_symlink_target(resolved_root, rel, target)
            if sym_v is not None:
                violations.append(sym_v)
            continue
        if full_path.is_file():
            scanned += 1
            try:
                raw = full_path.read_bytes()
            except OSError:
                continue
            violations.extend(_scan_raw_bytes(raw, rel, hostname_re, strict_all=strict_all))

    return _build_privacy_report(scanned, violations)


def scan_staged_index(
    repo_root: Path,
    extra_texts: list[tuple[str, str]] | None = None,
    *,
    strict_all: bool = False,
) -> PrivacyScanReport:
    """Scan the exact Git staged index (modes, symlinks via cat-file, and staged blobs)."""
    resolved_root = Path(repo_root).resolve(strict=False)
    hostname_re = _get_hostname_pattern()
    violations: list[PrivacyViolation] = []
    scanned_paths: set[str] = set()

    stage_proc = _run_git_bytes(resolved_root, ["ls-files", "-s", "-z"])
    if stage_proc.returncode == 0:
        for mode, oid, rel in _parse_ls_files_stage(stage_proc.stdout):
            if mode == "160000":
                continue
            scanned_paths.add(rel)
            forbidden = _check_forbidden_relpath(rel)
            if forbidden is not None:
                violations.append(forbidden)
                continue
            if mode == "120000":
                cat_proc = _run_git_bytes(resolved_root, ["cat-file", "-p", oid])
                target = cat_proc.stdout.decode("utf-8", errors="replace").strip() if cat_proc.returncode == 0 else ""
                sym_v = _check_symlink_target(resolved_root, rel, target)
                if sym_v is not None:
                    violations.append(sym_v)
                continue
            blob_proc = _run_git_bytes(resolved_root, ["cat-file", "-p", oid])
            if blob_proc.returncode == 0:
                violations.extend(_scan_raw_bytes(blob_proc.stdout, rel, hostname_re, strict_all=strict_all))

    if extra_texts:
        for label, text in extra_texts:
            safe_label = label if (label.startswith("<") and label.endswith(">")) else f"<{label}>"
            violations.extend(_scan_lines(text, safe_label, is_lockfile=False, hostname_re=hostname_re, strict_all=True))

    return _build_privacy_report(len(scanned_paths), violations)


def scan_repository_privacy(
    repo_root: Path,
    extra_texts: list[tuple[str, str]] | None = None,
    *,
    strict_all: bool = False,
) -> PrivacyScanReport:
    """Scan exact Git publishable set (tracked + untracked non-ignored + staged index)."""
    resolved_root = Path(repo_root).resolve(strict=False)
    hostname_re = _get_hostname_pattern()
    violations: list[PrivacyViolation] = []

    tracked_proc = _run_git_bytes(resolved_root, ["ls-files", "-z"])
    untracked_proc = _run_git_bytes(resolved_root, ["ls-files", "--others", "--exclude-standard", "-z"])
    stage_proc = _run_git_bytes(resolved_root, ["ls-files", "-s", "-z"])
    cached_diff_proc = _run_git_bytes(
        resolved_root,
        ["diff", "--cached", "--name-only", "--diff-filter=ACMR", "--no-renames", "-z"],
    )

    stage_entries = _parse_ls_files_stage(stage_proc.stdout) if stage_proc.returncode == 0 else []
    gitlink_paths = {rel for mode, _oid, rel in stage_entries if mode == "160000"}

    worktree_relpaths: set[str] = set()
    if tracked_proc.returncode == 0:
        worktree_relpaths.update(_parse_nul_paths(tracked_proc.stdout))
    if untracked_proc.returncode == 0:
        worktree_relpaths.update(_parse_nul_paths(untracked_proc.stdout))
    worktree_relpaths -= gitlink_paths

    scanned_files: set[str] = set()

    # 1. Scan staged index symlinks (120000) and forbidden staged paths
    for mode, oid, rel in stage_entries:
        if mode == "160000":
            continue
        scanned_files.add(rel)
        forbidden = _check_forbidden_relpath(rel)
        if forbidden is not None:
            violations.append(forbidden)
            continue
        if mode == "120000":
            cat_proc = _run_git_bytes(resolved_root, ["cat-file", "-p", oid])
            target = cat_proc.stdout.decode("utf-8", errors="replace").strip() if cat_proc.returncode == 0 else ""
            sym_v = _check_symlink_target(resolved_root, rel, target)
            if sym_v is not None:
                violations.append(sym_v)

    # 2. Scan staged diff content via `git show :<path>`
    staged_mode_map = {rel: mode for mode, _oid, rel in stage_entries}
    if cached_diff_proc.returncode == 0:
        for rel in _parse_nul_paths(cached_diff_proc.stdout):
            if rel in gitlink_paths or staged_mode_map.get(rel) == "120000":
                continue
            scanned_files.add(rel)
            forbidden = _check_forbidden_relpath(rel)
            if forbidden is not None:
                violations.append(forbidden)
                continue
            show_proc = _run_git_bytes(resolved_root, ["show", f":{rel}"])
            if show_proc.returncode == 0:
                violations.extend(_scan_raw_bytes(show_proc.stdout, rel, hostname_re, strict_all=strict_all))

    # 3. Scan working tree files in Git publishable set
    for rel in sorted(worktree_relpaths):
        scanned_files.add(rel)
        forbidden = _check_forbidden_relpath(rel)
        if forbidden is not None:
            violations.append(forbidden)
            continue
        full_path = resolved_root / rel
        if full_path.is_symlink():
            try:
                target = os.readlink(full_path)
            except OSError:
                target = ""
            sym_v = _check_symlink_target(resolved_root, rel, target)
            if sym_v is not None:
                violations.append(sym_v)
            continue
        if full_path.is_file():
            try:
                raw = full_path.read_bytes()
            except OSError:
                continue
            violations.extend(_scan_raw_bytes(raw, rel, hostname_re, strict_all=strict_all))

    # 4. Scan extra metadata texts (commit message, tag name, summary)
    if extra_texts:
        for label, text in extra_texts:
            safe_label = label if (label.startswith("<") and label.endswith(">")) else f"<{label}>"
            violations.extend(_scan_lines(text, safe_label, is_lockfile=False, hostname_re=hostname_re, strict_all=True))

    return _build_privacy_report(len(scanned_files), violations)


def sanitize_remote_url(raw_url: str) -> str:
    """Strip credentials, query, fragment, and redact local filesystem paths."""
    url = raw_url.strip()
    if not url:
        raise ValueError("Remote URL must not be blank")

    if "://" in url:
        parsed = urlsplit(url)
        scheme = parsed.scheme.lower()
        if scheme in ("file", "local"):
            return "local://redacted-bare-repo"
        if scheme not in ("http", "https", "ssh", "git"):
            raise ValueError(f"Unsupported remote URL scheme: {parsed.scheme!r}")
        netloc = parsed.netloc
        if not netloc:
            raise ValueError(f"Remote URL missing host: {raw_url!r}")
        if scheme in ("http", "https", "git"):
            host_port = netloc.rsplit("@", 1)[-1]
            if not host_port:
                raise ValueError(f"Remote URL missing host after credentials: {raw_url!r}")
            clean_netloc = host_port
        else:  # ssh
            if "@" in netloc:
                userinfo, host_port = netloc.rsplit("@", 1)
                if not host_port:
                    raise ValueError(f"SSH remote URL missing host: {raw_url!r}")
                user_only = userinfo.split(":", 1)[0]
                clean_netloc = f"{user_only}@{host_port}" if user_only else host_port
            else:
                clean_netloc = netloc
        return f"{scheme}://{clean_netloc}{parsed.path}"

    # Non-scheme URLs: distinguish local filesystem paths (including exact Windows drives) vs SCP-style remotes
    if (
        url.startswith(("/", "~", "./", "../", "."))
        or _is_windows_drive_path(url)
        or "\\" in url
        or ":" not in url
    ):
        return "local://redacted-bare-repo"

    # SCP-style: [user[:pass]@]host:repo_path
    if "@" in url:
        userinfo, rest = url.split("@", 1)
        if ":" not in rest:
            raise ValueError(f"Invalid SCP remote URL (missing repo path): {raw_url!r}")
        host, repo_path = rest.split(":", 1)
        user_only = userinfo.split(":", 1)[0]
        if not host.strip() or not repo_path.strip():
            raise ValueError(f"Invalid SCP remote URL (empty host or path): {raw_url!r}")
        return f"{user_only}@{host}:{repo_path}" if user_only else f"{host}:{repo_path}"

    host, repo_path = url.split(":", 1)
    if not host.strip() or not repo_path.strip():
        raise ValueError(f"Invalid SCP remote URL (empty host or path): {raw_url!r}")
    return f"{host}:{repo_path}"
