"""Automate migration of pre-0.4.0 Hatchback projects to post-quantum auth."""

from __future__ import annotations

import filecmp
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

from rich import box
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table

from .. import __version__
from ..modules.installer import _read_text, _write_text
from ..utils import console, get_venv_executable
from ._pq_template_hashes import (
    KNOWN_HISTORICAL_TEMPLATE_HASHES,
    sha256_normalized,
)

MIN_SECRET_KEY_LENGTH = 32
INSECURE_SECRET_KEY_PLACEHOLDERS = {
    "<generate-with-secrets-token-urlsafe>",
    "your_secret_key",
    "your-secret-key",
    "your_secret_key_here",
    "your-secret-key-here",
    "changeme",
    "change_me",
    "change-me",
    "changeme_in_production",
    "change_me_in_production",
    "change-me-in-production",
    "secret",
    "secret_key",
    "secret-key",
    "supersecret",
    "super-secret-key",
    "super_secret_key",
    "default",
    "placeholder",
    "replace_me",
    "replace-me",
    "replace_with_a_real_secret_key_here",
    "change_this_to_a_strong_secret_key_in_production",
}

SECURITY_FILES: tuple[str, ...] = (
    "app/security/__init__.py",
    "app/security/keys.py",
    "app/security/tokens.py",
)

CORE_MERGE_FILES: tuple[tuple[str, bool], ...] = (
    ("app/config/settings.py", True),
    ("app/config/database.py", False),
    ("app/services/auth.py", False),
    ("app/main.py", False),
    ("app/dependencies.py", False),
    ("app/schemas/user.py", False),
    ("app/routes/auth.py", False),
    ("app/routes/tenant.py", False),
    ("app/services/tenant.py", False),
    ("app/repositories/tenant.py", False),
    ("app/repositories/base.py", False),
)

OPTIONAL_STRIPE_FILES: tuple[str, ...] = (
    "app/services/payment.py",
    "app/routes/payment.py",
    "app/repositories/payment.py",
    "app/repositories/subscription.py",
)

TEST_MERGE_FILES: tuple[str, ...] = (
    "tests/conftest.py",
    "tests/test_pq_auth.py",
    "tests/test_security.py",
    "tests/test_tenants.py",
    "tests/test_auth_recovery.py",
    "tests/test_users.py",
)

IGNORE_ENTRIES: tuple[str, ...] = (
    ".env",
    ".env.*",
    "!.env.example",
    "keys/",
    "pq_private*.json",
    "*.key",
    ".hatchback-backup/",
)

IGNORE_HEADER = "# Post-quantum auth secrets & backups (added by hbk migrate-post-quantum)"

SCAN_SKIP_DIRS = {
    ".git",
    "venv",
    ".venv",
    "env",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".hatchback-backup",
    "node_modules",
}

PQ_ALGORITHMS = frozenset({"EdDSA+ML-DSA-65", "ML-DSA-65"})


@dataclass
class StepResult:
    """Outcome summary for one of the 13 migration steps."""

    number: int
    name: str
    status: str  # automated | partial | manual | skipped | failed
    details: str


@dataclass
class MigrationConfig:
    """Configuration flags controlling `hbk migrate-post-quantum`."""

    project_dir: Path
    yes: bool = False
    dry_run: bool = False
    phase: Optional[str] = None
    key_format: Optional[str] = None
    skip_git: bool = False
    skip_pip_upgrade: bool = False
    skip_install: bool = False
    skip_tests: bool = False
    skip_verify: bool = False


@dataclass
class MigrationReport:
    """Structured result returned by `run_migration`."""

    steps: list[StepResult] = field(default_factory=list)
    exit_code: int = 0
    manual_merge_files: list[str] = field(default_factory=list)
    backup_dir: Optional[Path] = None
    phase: str = "b"
    key_format: Optional[str] = None
    env_cutover_state: str = "none"


class BackupManager:
    """Lazily creates a timestamped backup directory on first file mutation."""

    def __init__(self, project_dir: Path, *, dry_run: bool = False) -> None:
        self.project_dir = project_dir
        self.dry_run = dry_run
        self._backup_dir: Optional[Path] = None
        self._backed_up: set[Path] = set()

    @property
    def backup_dir(self) -> Optional[Path]:
        return self._backup_dir

    def _ensure_dir(self) -> Path:
        if self._backup_dir is None:
            base = self.project_dir / ".hatchback-backup"
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            candidate = base / stamp
            suffix = 1
            while candidate.exists():
                candidate = base / f"{stamp}-{suffix}"
                suffix += 1
            candidate.mkdir(parents=True, exist_ok=True)
            self._backup_dir = candidate
        return self._backup_dir

    def backup_file(self, path: Path) -> Optional[Path]:
        """Back up `path` before modifying or replacing it."""
        if self.dry_run or not path.is_file():
            return None
        resolved = path.resolve()
        if resolved in self._backed_up:
            return None
        rel = path.relative_to(self.project_dir)
        dest = self._ensure_dir() / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
        if path.name == ".env" or path.name.startswith(".env."):
            try:
                os.chmod(dest, 0o600)
            except OSError:
                pass
        self._backed_up.add(resolved)
        return dest


def _package_dir() -> Path:
    return Path(__file__).resolve().parents[1]


def _template_dir() -> Path:
    return _package_dir() / "template"


def _optional_templates_dir() -> Path:
    return _package_dir() / "optional_templates"


def _validate_project_dir(project_dir: Path) -> Optional[str]:
    if not project_dir.is_dir():
        return f"Project directory does not exist: {project_dir}"
    if not (project_dir / "app").is_dir():
        return (
            f"'{project_dir}' does not appear to be a Hatchback project "
            "(missing 'app/' directory)."
        )
    if not (
        (project_dir / "app" / "main.py").is_file()
        or (project_dir / "requirements.txt").is_file()
    ):
        return (
            f"'{project_dir}' is missing both 'app/main.py' and 'requirements.txt'. "
            "Run from a Hatchback project root or pass --project-dir."
        )
    return None


def _resolve_project_python(project_dir: Path) -> str:
    venv_py = get_venv_executable("python", str(project_dir))
    if venv_py != "python" and Path(venv_py).is_file():
        return venv_py
    return sys.executable


def _check_python_version(
    project_dir: Path,
    version_info: Optional[tuple[int, ...]] = None,
) -> tuple[bool, str]:
    info = sys.version_info if version_info is None else version_info
    current_str = f"{info[0]}.{info[1]}.{info[2]}"
    if (info[0], info[1]) < (3, 10):
        return (
            False,
            f"Python >= 3.10 is required for post-quantum auth (found {current_str}).",
        )

    venv_py = _resolve_project_python(project_dir)
    if venv_py != sys.executable:
        try:
            proc = subprocess.run(
                [
                    venv_py,
                    "-c",
                    "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}.{sys.version_info[2]}')",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0:
                parts = proc.stdout.strip().split(".")
                if len(parts) >= 2 and (int(parts[0]), int(parts[1])) < (3, 10):
                    return (
                        False,
                        f"Project virtualenv Python >= 3.10 is required (found {proc.stdout.strip()}).",
                    )
                return True, f"Python {current_str} (venv: {proc.stdout.strip()})"
        except OSError:
            pass
    return True, f"Python {current_str}"


def _write_hatchback_new(
    src: Path,
    dst: Path,
    *,
    dry_run: bool,
) -> bool:
    """Write `<dst>.hatchback-new` if not already up-to-date. Returns True if newly written/updated."""
    new_path = Path(f"{dst}.hatchback-new")
    src_hash = sha256_normalized(src.read_bytes())
    if new_path.is_file() and sha256_normalized(new_path.read_bytes()) == src_hash:
        return False
    if not dry_run:
        new_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, new_path)
    return True


def _safe_merge_file(
    *,
    src: Path,
    dst: Path,
    rel_path: str,
    backup: BackupManager,
    dry_run: bool,
    create_if_missing: bool,
    manual_merge_files: list[str],
    interactive_ask_overwrite: bool = False,
    yes: bool = False,
) -> str:
    """Safely create, replace an unmodified historical template file, or emit .hatchback-new."""
    if not src.is_file():
        return "missing_source"

    src_hash = sha256_normalized(src.read_bytes())

    if not dst.is_file():
        if not create_if_missing:
            return "absent"
        if not dry_run:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        return "created"

    dst_hash = sha256_normalized(dst.read_bytes())
    if dst_hash == src_hash:
        return "unchanged"

    known_hashes = KNOWN_HISTORICAL_TEMPLATE_HASHES.get(rel_path, frozenset())
    if dst_hash in known_hashes:
        backup.backup_file(dst)
        if not dry_run:
            shutil.copy2(src, dst)
        return "replaced"

    if interactive_ask_overwrite and not yes and not dry_run:
        if Confirm.ask(
            f"[yellow]{rel_path} differs from template. Back up and overwrite?[/yellow]",
            default=False,
        ):
            backup.backup_file(dst)
            shutil.copy2(src, dst)
            return "replaced"

    _write_hatchback_new(src, dst, dry_run=dry_run)
    manual_merge_files.append(rel_path)
    return "conflict"


def _is_secret_key_strong(value: Optional[str]) -> tuple[bool, str]:
    """Validate SECRET_KEY strength without ever logging or returning the key."""
    if not isinstance(value, str) or not value.strip():
        return False, "SECRET_KEY is missing or empty."
    cleaned = value.strip()
    if cleaned.lower() in INSECURE_SECRET_KEY_PLACEHOLDERS or (
        cleaned.startswith("<") and cleaned.endswith(">")
    ):
        return False, "SECRET_KEY is still set to a placeholder value."
    if len(cleaned) < MIN_SECRET_KEY_LENGTH:
        return False, f"SECRET_KEY is shorter than {MIN_SECRET_KEY_LENGTH} characters."
    return True, f"SECRET_KEY is configured ({len(cleaned)} chars)."


def _parse_env_keys(content: str) -> tuple[dict[str, str], set[str]]:
    """Return (active_key_values, commented_keys) from .env / .env.example text."""
    active: dict[str, str] = {}
    commented: set[str] = set()
    for raw_line in content.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            after_hash = stripped.lstrip("#").strip()
            match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=", after_hash)
            if match:
                commented.add(match.group(1))
            continue
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", stripped)
        if match:
            active[match.group(1)] = match.group(2).strip()
    return active, commented


def _replace_env_key_lines(
    content: str,
    replacements: dict[str, str],
) -> tuple[str, list[str]]:
    """Replace active key=value lines in .env while preserving comments and ordering."""
    if not replacements:
        return content, []

    lines = content.splitlines()
    new_lines: list[str] = []
    changed: list[str] = []
    for raw_line in lines:
        match = re.match(r"^(\s*)([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$", raw_line)
        if match and not raw_line.lstrip().startswith("#"):
            indent, key, current_val = match.group(1), match.group(2), match.group(3)
            if key in replacements:
                target_val = replacements[key]
                if current_val.strip() != target_val:
                    new_lines.append(f"{indent}{key}={target_val}")
                    if key not in changed:
                        changed.append(key)
                    continue
        new_lines.append(raw_line)

    if not new_lines:
        return "", changed
    trailing = "\n" if content.endswith(("\n", "\r")) or changed else ""
    return "\n".join(new_lines) + trailing, changed


def _step_1_backup(
    config: MigrationConfig,
    report: MigrationReport,
) -> StepResult:
    console.print("[bold cyan]Step 1/13: Backup & Git Safety Check[/bold cyan]")
    console.print(
        "  [dim]Recommended database snapshot (run manually before production cutover):[/dim]"
    )
    console.print(
        '  [cyan]pg_dump -h "$DATABASE_HOSTNAME" -p "$DATABASE_PORT" '
        '-U "$DATABASE_USERNAME" -Fc "$DATABASE_NAME" '
        '> "/tmp/${DATABASE_NAME}_pre_pq_upgrade.dump"[/cyan]'
    )

    git_notes: list[str] = []
    if config.skip_git:
        git_notes.append("git branch/tag skipped (--skip-git)")
    elif shutil.which("git") is None:
        git_notes.append("git not found; skipped branch/tag")
    else:
        inside = subprocess.run(
            ["git", "-C", str(config.project_dir), "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            check=False,
        )
        if inside.returncode != 0 or inside.stdout.strip() != "true":
            git_notes.append("not a git repository; skipped branch/tag")
        else:
            status_proc = subprocess.run(
                ["git", "-C", str(config.project_dir), "status", "--porcelain"],
                capture_output=True,
                text=True,
                check=False,
            )
            has_head = (
                subprocess.run(
                    ["git", "-C", str(config.project_dir), "rev-parse", "--verify", "HEAD"],
                    capture_output=True,
                    text=True,
                    check=False,
                ).returncode
                == 0
            )
            dirty = bool(status_proc.stdout.strip())
            if dirty:
                console.print(
                    "  [yellow]Warning: Git working tree has uncommitted changes.[/yellow]"
                )
            if not has_head:
                git_notes.append("git repo has no commits yet; skipped branch/tag")
            else:
                tag_exists = (
                    subprocess.run(
                        [
                            "git",
                            "-C",
                            str(config.project_dir),
                            "rev-parse",
                            "--verify",
                            "refs/tags/pre-pq-auth-upgrade",
                        ],
                        capture_output=True,
                        check=False,
                    ).returncode
                    == 0
                )
                branch_exists = (
                    subprocess.run(
                        [
                            "git",
                            "-C",
                            str(config.project_dir),
                            "rev-parse",
                            "--verify",
                            "refs/heads/chore/upgrade-pq-auth",
                        ],
                        capture_output=True,
                        check=False,
                    ).returncode
                    == 0
                )
                cur_branch = subprocess.run(
                    [
                        "git",
                        "-C",
                        str(config.project_dir),
                        "rev-parse",
                        "--abbrev-ref",
                        "HEAD",
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                ).stdout.strip()

                if tag_exists and branch_exists:
                    git_notes.append(
                        "git tag 'pre-pq-auth-upgrade' & branch 'chore/upgrade-pq-auth' already exist"
                    )
                elif dirty and config.yes:
                    git_notes.append("dirty working tree in --yes mode; skipped branch/tag")
                elif config.dry_run:
                    git_notes.append(
                        "[dry-run] would create tag 'pre-pq-auth-upgrade' and branch 'chore/upgrade-pq-auth'"
                    )
                else:
                    proceed = True
                    if dirty:
                        proceed = Confirm.ask(
                            "  [yellow]Create tag 'pre-pq-auth-upgrade' and branch "
                            "'chore/upgrade-pq-auth' despite dirty tree?[/yellow]",
                            default=False,
                        )
                    elif not config.yes:
                        proceed = Confirm.ask(
                            "  Create git tag 'pre-pq-auth-upgrade' and checkout branch "
                            "'chore/upgrade-pq-auth'?",
                            default=True,
                        )
                    if proceed:
                        if not tag_exists:
                            subprocess.run(
                                [
                                    "git",
                                    "-C",
                                    str(config.project_dir),
                                    "tag",
                                    "pre-pq-auth-upgrade",
                                ],
                                check=False,
                                capture_output=True,
                            )
                        if not branch_exists:
                            subprocess.run(
                                [
                                    "git",
                                    "-C",
                                    str(config.project_dir),
                                    "checkout",
                                    "-b",
                                    "chore/upgrade-pq-auth",
                                ],
                                check=False,
                                capture_output=True,
                            )
                        elif cur_branch != "chore/upgrade-pq-auth":
                            git_notes.append(
                                "branch 'chore/upgrade-pq-auth' already exists (staying on current branch)"
                            )
                        git_notes.append(
                            "git tag 'pre-pq-auth-upgrade' & branch 'chore/upgrade-pq-auth' ready"
                        )
                    else:
                        git_notes.append("git branch/tag declined by user")

    if config.dry_run:
        env_note = (
            ".env and modified files would be backed up lazily to .hatchback-backup/"
            if (config.project_dir / ".env").is_file()
            else "no .env present; modified files would be backed up lazily to .hatchback-backup/"
        )
    else:
        env_note = (
            ".env and modified files backed up lazily to .hatchback-backup/"
            if (config.project_dir / ".env").is_file()
            else "no .env present; modified files backed up lazily to .hatchback-backup/"
        )
    return StepResult(
        1,
        "Back up (git, .env, pg_dump)",
        "partial",
        f"{'; '.join(git_notes)}; {env_note}; pg_dump command printed",
    )


def _get_installed_hatchback_version() -> Optional[str]:
    """Query the installed `hatchback` distribution version in a fresh subprocess."""
    try:
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import importlib.metadata as m; print(m.version('hatchback'))",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    version = proc.stdout.strip()
    return version or None


def _build_reexec_argv(
    config: MigrationConfig,
    *,
    phase: str,
    key_format: Optional[str],
) -> list[str]:
    """Build argv to re-exec `python -m hatchback migrate-post-quantum` after pip upgrade."""
    argv = [
        sys.executable,
        "-m",
        "hatchback",
        "migrate-post-quantum",
        "--project-dir",
        str(config.project_dir),
        "--phase",
        phase,
        "--skip-pip-upgrade",
        "--skip-git",
    ]
    if key_format:
        argv.extend(["--key-format", key_format])
    if config.yes:
        argv.append("--yes")
    if config.dry_run:
        argv.append("--dry-run")
    if config.skip_install:
        argv.append("--skip-install")
    if config.skip_tests:
        argv.append("--skip-tests")
    if config.skip_verify:
        argv.append("--skip-verify")
    return argv


def _step_3_upgrade_skills(
    config: MigrationConfig,
    backup: BackupManager,
    *,
    phase: str = "b",
    key_format: Optional[str] = None,
) -> StepResult:
    console.print(
        f"[bold cyan]Step 3/13: Hatchback Package (v{__version__}) & Skills Sync[/bold cyan]"
    )
    pip_note = "pip upgrade skipped"
    if not config.skip_pip_upgrade and not config.yes and not config.dry_run:
        if Confirm.ask(
            "  Run 'pip install --upgrade hatchback' before syncing skills?",
            default=False,
        ):
            before_ver = _get_installed_hatchback_version()
            proc = subprocess.run(
                [sys.executable, "-m", "pip", "install", "--upgrade", "hatchback"],
                check=False,
            )
            if proc.returncode == 0:
                after_ver = _get_installed_hatchback_version()
                if before_ver and after_ver and after_ver != before_ver:
                    console.print(
                        f"  [bold green]Hatchback upgraded ({before_ver} -> {after_ver}). "
                        "Restarting command so the updated code and templates are used...[/bold green]"
                    )
                    sys.stdout.flush()
                    sys.stderr.flush()
                    argv = _build_reexec_argv(
                        config, phase=phase, key_format=key_format
                    )
                    os.execv(sys.executable, argv)
                    return StepResult(
                        3,
                        "Hatchback upgrade & skills sync",
                        "automated",
                        f"upgraded hatchback {before_ver} -> {after_ver}; re-execing",
                    )
                pip_note = (
                    "pip upgrade succeeded (already latest)"
                    if before_ver and after_ver
                    else "pip upgrade succeeded"
                )
            else:
                pip_note = f"pip upgrade exited {proc.returncode}"
    else:
        console.print(f"  [dim]Using installed hatchback v{__version__} templates.[/dim]")

    sources: list[Path] = [_template_dir() / ".github" / "skills"]
    stripe_present = (config.project_dir / "app" / "services" / "payment.py").is_file()
    if stripe_present:
        sources.append(_optional_templates_dir() / "stripe" / ".github" / "skills")

    added = 0
    updated = 0
    unchanged = 0
    for src_root in sources:
        if not src_root.is_dir():
            continue
        for src_file in sorted(src_root.rglob("*")):
            if not src_file.is_file() or "__pycache__" in src_file.parts:
                continue
            rel_sub = src_file.relative_to(src_root)
            dst_file = config.project_dir / ".github" / "skills" / rel_sub
            if not dst_file.exists():
                if not config.dry_run:
                    dst_file.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src_file, dst_file)
                added += 1
            elif not filecmp.cmp(src_file, dst_file, shallow=False):
                backup.backup_file(dst_file)
                if not config.dry_run:
                    shutil.copy2(src_file, dst_file)
                updated += 1
            else:
                unchanged += 1

    if config.dry_run:
        detail = f"[dry-run] would sync skills (+{added} ~{updated} ={unchanged}); {pip_note}"
    else:
        detail = f"skills +{added} ~{updated} ={unchanged}; {pip_note}"
    console.print(f"  [green]{detail}[/green]")
    return StepResult(3, "Hatchback upgrade & skills sync", "automated", detail)


SQLALCHEMY_PIN = "sqlalchemy>=2.0,<2.1"

_REQ_SQLALCHEMY_RE = re.compile(
    r"^(\s*)(sqlalchemy(?:\[[^\]]*\])?)(?:(\s*[=<>!~][^#;]*?))?(\s*;[^#]*?)?(\s*#.*)?\s*$",
    re.IGNORECASE,
)
_PYPROJECT_SQLALCHEMY_RE = re.compile(
    r"""^(\s*)(["'])(sqlalchemy(?:\[[^\]]*\])?)(?:(\s*[=<>!~][^"';]*?))?(\s*;[^"']*?)?\s*(\2\s*,?\s*(?:#.*)?)$""",
    re.IGNORECASE,
)


def _parse_major_minor(ver: str) -> tuple[int, int, int]:
    """Return (major, minor, numeric_parts_count) from a PEP 440 version string."""
    cleaned = ver[:-2] if ver.endswith(".*") else ver
    parts = [int(p) for p in cleaned.split(".")]
    major = parts[0]
    minor = parts[1] if len(parts) > 1 else 0
    return major, minor, len(parts)


def _sqlalchemy_spec_allows_2_1(spec_str: str) -> bool:
    """Return True only if a SQLAlchemy version specifier is unconstrained or allows >=2.1."""
    cleaned = spec_str.strip()
    if not cleaned:
        return True

    clauses = [c.strip() for c in cleaned.split(",") if c.strip()]
    if not clauses:
        return True

    for clause in clauses:
        match = re.match(r"^([=<>!~]+)\s*([0-9]+(?:\.[0-9]+)*(?:\.\*)?)$", clause)
        if not match:
            # Unusual syntax (e.g. direct URL / arbitrary equality): leave untouched.
            return False
        op, ver = match.group(1), match.group(2)
        if op in ("==", "==="):
            if ver == "2.*":
                continue
            return False
        if op == "~=":
            maj, min_, nparts = _parse_major_minor(ver)
            if (maj, min_) >= (2, 1) or (maj, min_) < (2, 0):
                return False
            if (maj, min_) == (2, 0) and nparts >= 3:
                return False
            continue
        if op == "<":
            maj, min_, _ = _parse_major_minor(ver)
            if (maj, min_) <= (2, 1):
                return False
            continue
        if op == "<=":
            maj, min_, _ = _parse_major_minor(ver)
            if (maj, min_) < (2, 1):
                return False
            continue
        if op in (">=", ">"):
            maj, min_, _ = _parse_major_minor(ver)
            if (maj, min_) >= (2, 1):
                return False
            continue
        if op == "!=":
            continue
        return False

    return True


def _text_has_async_dep(text: str) -> bool:
    """Return True if dependency text declares asyncpg or sqlalchemy[asyncio]."""
    for raw_line in text.splitlines():
        clean_line = raw_line.split("#", 1)[0]
        if re.search(
            r"(?i)(?:^|[\s\"',])asyncpg(?:\b|\[|[=<>!~])|sqlalchemy\[[^\]]*asyncio[^\]]*\]",
            clean_line,
        ):
            return True
    return False


def _uses_async_sqlalchemy(
    project_dir: Optional[Path],
    req_content: str = "",
    pyproject_content: str = "",
) -> bool:
    """Return True if the project uses async SQLAlchemy or asyncpg."""
    if _text_has_async_dep(req_content) or _text_has_async_dep(pyproject_content):
        return True
    if project_dir is None:
        return False

    req_path = project_dir / "requirements.txt"
    if not req_content and req_path.is_file():
        text, _ = _read_text(str(req_path))
        if _text_has_async_dep(text):
            return True

    pyproj_path = project_dir / "pyproject.toml"
    if not pyproject_content and pyproj_path.is_file():
        text, _ = _read_text(str(pyproj_path))
        if _text_has_async_dep(text):
            return True

    db_path = project_dir / "app" / "config" / "database.py"
    if db_path.is_file():
        db_text, _ = _read_text(str(db_path))
        if re.search(r"(?i)create_async_engine|postgresql\+asyncpg", db_text):
            return True

    return False


def _pin_sqlalchemy_in_requirements_line(line: str) -> tuple[str, bool]:
    """Pin an unconstrained sqlalchemy line in requirements.txt to >=2.0,<2.1."""
    match = _REQ_SQLALCHEMY_RE.match(line)
    if not match:
        return line, False
    indent, pkg, spec, marker, comment = match.groups()
    if "asyncio" in pkg.lower():
        return line, False
    if not _sqlalchemy_spec_allows_2_1(spec or ""):
        return line, False
    extras = pkg[len("sqlalchemy"):]
    new_line = f"{indent}sqlalchemy{extras}>=2.0,<2.1{marker or ''}{comment or ''}"
    return new_line, new_line != line


def _pin_sqlalchemy_in_pyproject_line(line: str) -> tuple[str, bool]:
    """Pin an unconstrained sqlalchemy dependency line in pyproject.toml."""
    match = _PYPROJECT_SQLALCHEMY_RE.match(line)
    if not match:
        return line, False
    indent, quote, pkg, spec, marker, suffix = match.groups()
    if "asyncio" in pkg.lower():
        return line, False
    if not _sqlalchemy_spec_allows_2_1(spec or ""):
        return line, False
    extras = pkg[len("sqlalchemy"):]
    new_line = f"{indent}{quote}sqlalchemy{extras}>=2.0,<2.1{marker or ''}{suffix}"
    return new_line, new_line != line


def has_unpinned_sqlalchemy_in_requirements(project_dir: Path) -> bool:
    """Return True if project requirements.txt has unconstrained sqlalchemy (and is not async)."""
    req_path = project_dir / "requirements.txt"
    if not req_path.is_file():
        return False
    content, _ = _read_text(str(req_path))
    if _uses_async_sqlalchemy(project_dir, req_content=content):
        return False
    return any(_pin_sqlalchemy_in_requirements_line(line)[1] for line in content.splitlines())


def _update_requirements_txt(
    req_path: Path,
    backup: BackupManager,
    *,
    dry_run: bool,
    project_dir: Optional[Path] = None,
) -> str:
    if not req_path.is_file():
        return "requirements.txt not found"
    content, encoding = _read_text(str(req_path))
    proj_dir = project_dir if project_dir is not None else req_path.parent
    is_async = _uses_async_sqlalchemy(proj_dir, req_content=content)
    lines = content.splitlines()
    new_lines: list[str] = []
    replaced = False
    has_crypto = False
    pinned_sqlalchemy = False

    for line in lines:
        stripped = line.strip()
        lower = stripped.lower()
        if lower.startswith("python-jose"):
            if not has_crypto:
                new_lines.append("cryptography>=48.0.0")
                has_crypto = True
            replaced = True
        elif re.match(r"^cryptography([<>=!~].*)?$", lower):
            if not has_crypto:
                new_lines.append("cryptography>=48.0.0" if stripped == "cryptography" else line)
                has_crypto = True
        else:
            if not is_async:
                rewritten, did_pin = _pin_sqlalchemy_in_requirements_line(line)
                if did_pin:
                    pinned_sqlalchemy = True
                new_lines.append(rewritten)
            else:
                new_lines.append(line)

    added_crypto = False
    if not has_crypto:
        new_lines.append("cryptography>=48.0.0")
        added_crypto = True

    updated = "\n".join(new_lines) + ("\n" if new_lines else "")
    if sha256_normalized(updated) == sha256_normalized(content):
        return "requirements.txt already migrated"

    backup.backup_file(req_path)
    if not dry_run:
        _write_text(str(req_path), updated, encoding)

    actions: list[str] = []
    if replaced:
        actions.append("replaced python-jose with cryptography>=48.0.0")
    elif added_crypto or sha256_normalized(updated) != sha256_normalized(content):
        if not pinned_sqlalchemy:
            actions.append("added cryptography>=48.0.0")
    if pinned_sqlalchemy:
        actions.append(f"pinned {SQLALCHEMY_PIN}")
    summary = " and ".join(actions) if actions else "updated requirements.txt"
    return f"would {summary}" if dry_run else summary


def _update_pyproject_toml(
    pyproject_path: Path,
    backup: BackupManager,
    *,
    dry_run: bool,
    project_dir: Optional[Path] = None,
) -> str:
    if not pyproject_path.is_file():
        return "pyproject.toml not present (skipped)"

    tpl_pyproject = _template_dir() / "pyproject.toml"
    cur_bytes = pyproject_path.read_bytes()
    cur_hash = sha256_normalized(cur_bytes)
    if tpl_pyproject.is_file() and cur_hash == sha256_normalized(tpl_pyproject.read_bytes()):
        return "pyproject.toml already up to date"

    proj_dir = project_dir if project_dir is not None else pyproject_path.parent
    content, encoding = _read_text(str(pyproject_path))
    is_async = _uses_async_sqlalchemy(proj_dir, pyproject_content=content)

    if (
        not is_async
        and cur_hash in KNOWN_HISTORICAL_TEMPLATE_HASHES.get("pyproject.toml", frozenset())
    ):
        backup.backup_file(pyproject_path)
        if not dry_run and tpl_pyproject.is_file():
            shutil.copy2(tpl_pyproject, pyproject_path)
            return "pyproject.toml upgraded from template"
        return "pyproject.toml would be upgraded from template"

    has_crypto = bool(re.search(r'["\']cryptography', content))
    updated_lines: list[str] = []
    replaced_jose = False
    pinned_sqlalchemy = False
    for line in content.splitlines():
        if "python-jose" in line.lower():
            if not has_crypto:
                updated_lines.append(
                    re.sub(
                        r"python-jose(\[[^\]]*\])?([<>=!~][^\"',\s]*)?",
                        "cryptography>=48.0.0",
                        line,
                        flags=re.IGNORECASE,
                    )
                )
                has_crypto = True
            replaced_jose = True
        elif not is_async:
            rewritten, did_pin = _pin_sqlalchemy_in_pyproject_line(line)
            if did_pin:
                pinned_sqlalchemy = True
            updated_lines.append(rewritten)
        else:
            updated_lines.append(line)

    updated = "\n".join(updated_lines) + ("\n" if updated_lines else "")
    if sha256_normalized(updated) != sha256_normalized(content):
        backup.backup_file(pyproject_path)
        if not dry_run:
            _write_text(str(pyproject_path), updated, encoding)
        actions: list[str] = []
        if replaced_jose:
            actions.append("replaced python-jose with cryptography>=48.0.0")
        if pinned_sqlalchemy:
            actions.append(f"pinned {SQLALCHEMY_PIN}")
        summary = " and ".join(actions) if actions else "updated"
        return f"pyproject.toml would {summary}" if dry_run else f"pyproject.toml {summary}"

    return "pyproject.toml left untouched (custom)"


def _step_4_dependencies(
    config: MigrationConfig,
    backup: BackupManager,
    report: MigrationReport,
) -> StepResult:
    console.print("[bold cyan]Step 4/13: Dependencies & ML-DSA-65 Check[/bold cyan]")
    req_msg = _update_requirements_txt(
        config.project_dir / "requirements.txt",
        backup,
        dry_run=config.dry_run,
        project_dir=config.project_dir,
    )
    pyproj_msg = _update_pyproject_toml(
        config.project_dir / "pyproject.toml",
        backup,
        dry_run=config.dry_run,
        project_dir=config.project_dir,
    )
    console.print(f"  {req_msg}; {pyproj_msg}")

    py = _resolve_project_python(config.project_dir)
    install_note = "install skipped"
    if not config.skip_install and not config.dry_run:
        do_install = config.yes or Confirm.ask(
            "  Uninstall python-jose and install updated requirements now?",
            default=True,
        )
        if do_install:
            subprocess.run(
                [py, "-m", "pip", "uninstall", "-y", "python-jose"],
                cwd=str(config.project_dir),
                capture_output=True,
                text=True,
                check=False,
            )
            inst = subprocess.run(
                [py, "-m", "pip", "install", "-r", "requirements.txt"],
                cwd=str(config.project_dir),
                capture_output=True,
                text=True,
                check=False,
            )
            if inst.returncode != 0:
                console.print(f"  [bold red]pip install failed:[/bold red] {inst.stderr.strip()}")
                report.exit_code = 1
                return StepResult(
                    4,
                    "Dependencies & cryptography>=48",
                    "failed",
                    f"{req_msg}; pip install failed",
                )
            install_note = "reinstalled requirements"
        else:
            install_note = "install declined by user"

    if config.dry_run:
        return StepResult(
            4,
            "Dependencies & cryptography>=48",
            "automated",
            f"[dry-run] {req_msg}; {pyproj_msg}",
        )

    mldsa_check = subprocess.run(
        [
            py,
            "-c",
            "import cryptography; from cryptography.hazmat.primitives.asymmetric import mldsa; "
            "print(cryptography.__version__)",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if mldsa_check.returncode == 0:
        ver = mldsa_check.stdout.strip()
        console.print(f"  [green]Verified cryptography {ver} with ML-DSA-65 support.[/green]")
        return StepResult(
            4,
            "Dependencies & cryptography>=48",
            "automated",
            f"{req_msg}; {install_note}; mldsa verified ({ver})",
        )

    console.print(
        "  [yellow]Warning: could not import cryptography.hazmat.primitives.asymmetric.mldsa. "
        "Install cryptography>=48.0.0 in your project environment.[/yellow]"
    )
    if not config.skip_install and install_note == "reinstalled requirements":
        report.exit_code = 1
        return StepResult(
            4,
            "Dependencies & cryptography>=48",
            "failed",
            f"{req_msg}; mldsa import failed after install",
        )
    return StepResult(
        4,
        "Dependencies & cryptography>=48",
        "partial",
        f"{req_msg}; {install_note}; verify mldsa manually after pip install",
    )


def _step_5_security_module(
    config: MigrationConfig,
    backup: BackupManager,
    report: MigrationReport,
) -> StepResult:
    console.print("[bold cyan]Step 5/13: Copy app/security/ Module[/bold cyan]")
    tpl = _template_dir()
    counts = {"created": 0, "replaced": 0, "unchanged": 0, "conflict": 0}
    for rel in SECURITY_FILES:
        outcome = _safe_merge_file(
            src=tpl / rel,
            dst=config.project_dir / rel,
            rel_path=rel,
            backup=backup,
            dry_run=config.dry_run,
            create_if_missing=True,
            manual_merge_files=report.manual_merge_files,
            interactive_ask_overwrite=True,
            yes=config.yes,
        )
        if outcome in counts:
            counts[outcome] += 1

    status = "manual" if counts["conflict"] else "automated"
    if config.dry_run:
        detail = (
            f"[dry-run] would create={counts['created']}, replace={counts['replaced']}, "
            f"unchanged={counts['unchanged']}, manual={counts['conflict']}"
        )
    else:
        detail = (
            f"created={counts['created']}, replaced={counts['replaced']}, "
            f"unchanged={counts['unchanged']}, manual={counts['conflict']}"
        )
    console.print(f"  {detail}")
    return StepResult(5, "Copy app/security/ files", status, detail)


def _step_6_merge_app_files(
    config: MigrationConfig,
    backup: BackupManager,
    report: MigrationReport,
) -> StepResult:
    console.print("[bold cyan]Step 6/13: Safe Merge of Application Files[/bold cyan]")
    tpl = _template_dir()
    opt = _optional_templates_dir()
    counts = {"created": 0, "replaced": 0, "unchanged": 0, "conflict": 0, "absent": 0}

    for rel, create_if_missing in CORE_MERGE_FILES:
        outcome = _safe_merge_file(
            src=tpl / rel,
            dst=config.project_dir / rel,
            rel_path=rel,
            backup=backup,
            dry_run=config.dry_run,
            create_if_missing=create_if_missing,
            manual_merge_files=report.manual_merge_files,
        )
        if outcome in counts:
            counts[outcome] += 1

    for rel in OPTIONAL_STRIPE_FILES:
        outcome = _safe_merge_file(
            src=opt / "stripe" / rel,
            dst=config.project_dir / rel,
            rel_path=rel,
            backup=backup,
            dry_run=config.dry_run,
            create_if_missing=False,
            manual_merge_files=report.manual_merge_files,
        )
        if outcome in counts:
            counts[outcome] += 1

    dockerfile_outcome = _safe_merge_file(
        src=opt / "docker" / "Dockerfile",
        dst=config.project_dir / "Dockerfile",
        rel_path="Dockerfile",
        backup=backup,
        dry_run=config.dry_run,
        create_if_missing=False,
        manual_merge_files=report.manual_merge_files,
    )
    if dockerfile_outcome in counts:
        counts[dockerfile_outcome] += 1

    status = "partial" if counts["conflict"] else "automated"
    if config.dry_run:
        detail = (
            f"[dry-run] would create={counts['created']}, replace={counts['replaced']}, "
            f"unchanged={counts['unchanged']}, conflicts={counts['conflict']}"
        )
    else:
        detail = (
            f"created={counts['created']}, replaced={counts['replaced']}, "
            f"unchanged={counts['unchanged']}, conflicts={counts['conflict']}"
        )
    console.print(f"  {detail}")
    return StepResult(6, "Merge core & optional app files", status, detail)


def _update_ignore_file(
    path: Path,
    backup: BackupManager,
    *,
    dry_run: bool,
) -> int:
    if not path.is_file():
        return -1
    content, encoding = _read_text(str(path))
    existing = {line.strip() for line in content.splitlines() if line.strip()}
    missing = [entry for entry in IGNORE_ENTRIES if entry not in existing]
    if not missing:
        return 0

    lines = content.splitlines()
    if lines and lines[-1].strip() != "":
        lines.append("")
    if IGNORE_HEADER not in existing:
        lines.append(IGNORE_HEADER)
    lines.extend(missing)
    updated = "\n".join(lines) + "\n"

    backup.backup_file(path)
    if not dry_run:
        _write_text(str(path), updated, encoding)
    return len(missing)


def _step_7_ignore_files(
    config: MigrationConfig,
    backup: BackupManager,
) -> StepResult:
    console.print("[bold cyan]Step 7/13: Update .gitignore & .dockerignore[/bold cyan]")
    gitignore_path = config.project_dir / ".gitignore"
    if not gitignore_path.is_file():
        tpl_gi = _template_dir() / ".gitignore"
        if not config.dry_run and tpl_gi.is_file():
            shutil.copy2(tpl_gi, gitignore_path)
            _update_ignore_file(gitignore_path, backup, dry_run=config.dry_run)
        gi_msg = (
            "would create .gitignore from template"
            if config.dry_run
            else ".gitignore created from template"
        )
    else:
        added_gi = _update_ignore_file(gitignore_path, backup, dry_run=config.dry_run)
        if added_gi > 0:
            gi_msg = (
                f"would add {added_gi} entries to .gitignore"
                if config.dry_run
                else f".gitignore +{added_gi} entries"
            )
        else:
            gi_msg = ".gitignore already up to date"

    dockerignore_path = config.project_dir / ".dockerignore"
    added_di = _update_ignore_file(dockerignore_path, backup, dry_run=config.dry_run)
    if added_di < 0:
        di_msg = ".dockerignore not present"
    elif added_di == 0:
        di_msg = ".dockerignore already up to date"
    else:
        di_msg = (
            f"would add {added_di} entries to .dockerignore"
            if config.dry_run
            else f".dockerignore +{added_di} entries"
        )

    detail = f"{gi_msg}; {di_msg}"
    console.print(f"  {detail}")
    return StepResult(7, "Update .gitignore / .dockerignore", "automated", detail)


def _step_8_env_files(
    config: MigrationConfig,
    backup: BackupManager,
    phase: str,
    key_format: Optional[str],
    report: MigrationReport,
) -> StepResult:
    console.print("[bold cyan]Step 8/13: Update .env & .env.example[/bold cyan]")
    env_path = config.project_dir / ".env"
    env_example_path = config.project_dir / ".env.example"
    notes: list[str] = []
    step_status = "automated"

    desired_env: list[tuple[str, str]] = [
        ("APP_ENV", "development"),
        ("AUTH_TOKEN_LEEWAY_SECONDS", "30"),
        (
            "CORS_ORIGINS",
            "http://localhost:3000,http://localhost:5173,http://localhost:8000",
        ),
    ]
    if phase == "a":
        desired_env.extend(
            [
                ("AUTH_TOKEN_ALGORITHM", "HS256"),
                ("AUTH_ACCEPT_LEGACY_HS256_TOKENS", "true"),
            ]
        )
    else:
        desired_env.append(("AUTH_TOKEN_ALGORITHM", "EdDSA+ML-DSA-65"))
        if key_format == "files":
            desired_env.extend(
                [
                    ("PQ_SIGNING_KEY_PATH", "keys/pq_private.json"),
                    ("PQ_PUBLIC_KEY_PATH", "keys/pq_public.json"),
                ]
            )

    if env_path.is_file():
        content, encoding = _read_text(str(env_path))
        active, _ = _parse_env_keys(content)

        if "CORS_ORIGINS" in active and (
            "*" in active["CORS_ORIGINS"] or active["CORS_ORIGINS"].lower() == "null"
        ):
            console.print(
                "  [yellow]Warning: .env has CORS_ORIGINS containing '*' or 'null' — "
                "replace with explicit origins before starting the app.[/yellow]"
            )
            notes.append("warned on unsafe CORS_ORIGINS in .env")

        replacements: dict[str, str] = {}
        cutover_noted = False

        if phase == "a":
            report.env_cutover_state = "phase_a"
            if "AUTH_TOKEN_ALGORITHM" in active and active["AUTH_TOKEN_ALGORITHM"] != "HS256":
                cur_alg = active["AUTH_TOKEN_ALGORITHM"]
                console.print(
                    f"  [yellow]Warning: .env already sets AUTH_TOKEN_ALGORITHM={cur_alg} "
                    "(Phase A expects HS256; existing value preserved).[/yellow]"
                )
        else:
            if "AUTH_TOKEN_ALGORITHM" not in active:
                report.env_cutover_state = "added"
            else:
                cur_alg = active["AUTH_TOKEN_ALGORITHM"]
                cur_alg_clean = cur_alg.strip().strip('"').strip("'")
                if cur_alg_clean == "HS256":
                    legacy_val = (
                        active.get("AUTH_ACCEPT_LEGACY_HS256_TOKENS", "")
                        .strip()
                        .strip('"')
                        .strip("'")
                        .lower()
                    )
                    if config.dry_run:
                        replacements["AUTH_TOKEN_ALGORITHM"] = "EdDSA+ML-DSA-65"
                        if "AUTH_ACCEPT_LEGACY_HS256_TOKENS" in active and legacy_val != "false":
                            replacements["AUTH_ACCEPT_LEGACY_HS256_TOKENS"] = "false"
                        report.env_cutover_state = "switched"
                        console.print(
                            "  [cyan][dry-run] Would switch AUTH_TOKEN_ALGORITHM from HS256 "
                            "to EdDSA+ML-DSA-65 in .env (users will have to log in again).[/cyan]"
                        )
                    else:
                        do_switch = config.yes or Confirm.ask(
                            "  Switch AUTH_TOKEN_ALGORITHM from HS256 to EdDSA+ML-DSA-65 in .env? "
                            "users will have to log in again",
                            default=True,
                        )
                        if do_switch:
                            replacements["AUTH_TOKEN_ALGORITHM"] = "EdDSA+ML-DSA-65"
                            if (
                                "AUTH_ACCEPT_LEGACY_HS256_TOKENS" in active
                                and legacy_val != "false"
                            ):
                                replacements["AUTH_ACCEPT_LEGACY_HS256_TOKENS"] = "false"
                            report.env_cutover_state = "switched"
                        else:
                            report.env_cutover_state = "declined"
                            step_status = "partial"
                            cutover_noted = True
                            console.print(
                                "  [yellow]Warning: .env cutover declined — AUTH_TOKEN_ALGORITHM=HS256 "
                                "preserved. Re-run Phase B or update .env manually to cut over.[/yellow]"
                            )
                            notes.append("cutover declined (.env still HS256)")
                elif cur_alg_clean in PQ_ALGORITHMS:
                    report.env_cutover_state = "already_pq"
                else:
                    report.env_cutover_state = "custom_preserved"
                    step_status = "partial"
                    cutover_noted = True
                    console.print(
                        f"  [yellow]Warning: .env sets custom AUTH_TOKEN_ALGORITHM={cur_alg} "
                        "(Phase B expects EdDSA+ML-DSA-65 or ML-DSA-65; existing value preserved).[/yellow]"
                    )
                    notes.append(f"preserved custom AUTH_TOKEN_ALGORITHM={cur_alg}")

        modified_content, changed_keys = _replace_env_key_lines(content, replacements)
        additions = [(k, v) for k, v in desired_env if k not in active]
        if changed_keys or additions:
            lines = modified_content.splitlines()
            if additions:
                if lines and lines[-1].strip() != "":
                    lines.append("")
                header = "# Post-quantum auth settings (added by hbk migrate-post-quantum)"
                if header not in lines:
                    lines.append(header)
                for k, v in additions:
                    lines.append(f"{k}={v}")
            updated = "\n".join(lines) + "\n"
            backup.backup_file(env_path)
            if not config.dry_run:
                _write_text(str(env_path), updated, encoding)

            env_actions: list[str] = []
            if changed_keys:
                verb = "would switch" if config.dry_run else "switched"
                env_actions.append(f"{verb} {', '.join(changed_keys)}")
            if additions:
                env_actions.append(
                    f"would add {len(additions)} var(s)"
                    if config.dry_run
                    else f"+{len(additions)} var(s)"
                )
            notes.append(f".env {'; '.join(env_actions)}")
        elif not cutover_noted:
            notes.append(".env already has required vars")
    else:
        report.env_cutover_state = "no_env" if phase == "b" else "phase_a"
        notes.append(".env not present (skipped)")

    if env_example_path.is_file():
        ex_content, ex_encoding = _read_text(str(env_example_path))
        ex_active, ex_commented = _parse_env_keys(ex_content)
        ex_known = set(ex_active.keys()) | ex_commented

        example_defaults: list[tuple[str, str, bool]] = [
            ("APP_ENV", "development", False),
            ("AUTH_TOKEN_ALGORITHM", "EdDSA+ML-DSA-65", False),
            ("ACCESS_TOKEN_EXPIRE_MINUTES", "30", False),
            ("RESET_TOKEN_EXPIRE_MINUTES", "15", False),
            ("AUTH_TOKEN_ISSUER", "hatchback", False),
            ("AUTH_TOKEN_AUDIENCE", "hatchback-api", False),
            ("AUTH_TOKEN_LEEWAY_SECONDS", "30", False),
            ("PQ_SIGNING_KEY_PATH", "keys/pq_private.json", True),
            ("PQ_PUBLIC_KEY_PATH", "keys/pq_public.json", True),
            ("PQ_VERIFY_KEYS_PATH", "keys/pq_verify_keys.json", True),
            ("PQ_SIGNING_KEY_B64", "", True),
            ("PQ_PUBLIC_KEY_B64", "", True),
            ("PQ_VERIFY_KEYS_B64", "", True),
            ("PQ_KEY_ID", "", True),
            ("ALLOW_EPHEMERAL_PQ_KEYS", "0", True),
            ("AUTH_ACCEPT_LEGACY_HS256_TOKENS", "true", True),
            (
                "CORS_ORIGINS",
                "http://localhost:3000,http://localhost:5173,http://localhost:8000",
                False,
            ),
        ]
        ex_additions = [
            (k, v, commented)
            for k, v, commented in example_defaults
            if k not in ex_known
        ]
        if ex_additions:
            ex_lines = ex_content.splitlines()
            if ex_lines and ex_lines[-1].strip() != "":
                ex_lines.append("")
            ex_lines.append("# Post-quantum auth defaults (added by hbk migrate-post-quantum)")
            for k, v, commented in ex_additions:
                prefix = "# " if commented else ""
                ex_lines.append(f"{prefix}{k}={v}")
            ex_updated = "\n".join(ex_lines) + "\n"
            backup.backup_file(env_example_path)
            if not config.dry_run:
                _write_text(str(env_example_path), ex_updated, ex_encoding)
            notes.append(
                f".env.example would add {len(ex_additions)} var(s)"
                if config.dry_run
                else f".env.example +{len(ex_additions)} var(s)"
            )
        else:
            notes.append(".env.example already up to date")

    detail = "; ".join(notes)
    console.print(f"  {detail}")
    return StepResult(8, "Configure .env & .env.example", step_status, detail)


def _step_9_generate_keys(
    config: MigrationConfig,
    phase: str,
    key_format: Optional[str],
) -> StepResult:
    console.print("[bold cyan]Step 9/13: Generate Post-Quantum Keys[/bold cyan]")
    if phase == "a":
        msg = "Phase A selected (HS256) — PQ key generation skipped until Stage B"
        console.print(f"  [dim]{msg}[/dim]")
        return StepResult(9, "Generate PQ keys", "skipped", msg)

    py = _resolve_project_python(config.project_dir)
    if key_format == "files":
        priv_path = config.project_dir / "keys" / "pq_private.json"
        pub_path = config.project_dir / "keys" / "pq_public.json"
        if priv_path.exists() or pub_path.exists():
            msg = "existing keys/pq_*.json preserved (not overwritten)"
            console.print(f"  [green]{msg}[/green]")
            return StepResult(9, "Generate PQ keys", "automated", msg)

        if config.dry_run:
            msg = "[dry-run] would generate keys/pq_private.json and keys/pq_public.json"
            console.print(f"  {msg}")
            return StepResult(9, "Generate PQ keys", "automated", msg)

        proc = subprocess.run(
            [py, "-m", "app.security.keys", "generate", "--out-dir", "keys"],
            cwd=str(config.project_dir),
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip()
            if "No module named 'cryptography'" in err or "cannot import name 'mldsa'" in err or "mldsa" in err:
                console.print(
                    "  [yellow]Skipped key generation (cryptography>=48.0.0 with ML-DSA-65 not installed yet). "
                    "Run 'python -m app.security.keys generate --out-dir keys' after installing.[/yellow]"
                )
                return StepResult(
                    9,
                    "Generate PQ keys",
                    "partial",
                    "cryptography>=48 missing; run python -m app.security.keys generate --out-dir keys",
                )
            console.print(f"  [bold red]Key generation failed:[/bold red] {err}")
            return StepResult(9, "Generate PQ keys", "failed", err or "key generation failed")

        kid_match = re.search(r"kid=([^\s)]+)", proc.stdout)
        kid_info = f" (kid={kid_match.group(1)})" if kid_match else ""
        msg = f"generated keys/pq_private.json (0600) & keys/pq_public.json (0644){kid_info}"
        console.print(f"  [green]{msg}[/green]")
        return StepResult(9, "Generate PQ keys", "automated", msg)

    # key_format == "env"
    env_pq_path = config.project_dir / ".env.pq.generated"
    env_path = config.project_dir / ".env"
    has_existing_b64 = False
    if env_path.is_file():
        active, _ = _parse_env_keys(_read_text(str(env_path))[0])
        has_existing_b64 = bool(active.get("PQ_SIGNING_KEY_B64", "").strip())

    if env_pq_path.exists() or has_existing_b64:
        msg = "existing PQ env key material preserved (not overwritten)"
        console.print(f"  [green]{msg}[/green]")
        return StepResult(9, "Generate PQ keys", "automated", msg)

    if config.dry_run:
        msg = "[dry-run] would generate base64 PQ keys into .env.pq.generated (mode 0600)"
        console.print(f"  {msg}")
        return StepResult(9, "Generate PQ keys", "automated", msg)

    proc = subprocess.run(
        [py, "-m", "app.security.keys", "generate", "--format", "env"],
        cwd=str(config.project_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()
        if "mldsa" in err or "cryptography" in err:
            console.print(
                "  [yellow]Skipped env key generation (cryptography>=48.0.0 not installed yet). "
                "Run 'python -m app.security.keys generate --format env' after installing.[/yellow]"
            )
            return StepResult(
                9,
                "Generate PQ keys",
                "partial",
                "cryptography>=48 missing; run python -m app.security.keys generate --format env",
            )
        console.print(f"  [bold red]Key generation failed:[/bold red] {err}")
        return StepResult(9, "Generate PQ keys", "failed", "key generation failed")

    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(str(env_pq_path), flags, 0o600)
    try:
        payload = proc.stdout if proc.stdout.endswith("\n") else proc.stdout + "\n"
        os.write(fd, payload.encode("utf-8"))
    finally:
        os.close(fd)
    try:
        os.chmod(env_pq_path, 0o600)
    except OSError:
        pass

    kid_match = re.search(r"^PQ_KEY_ID=(.+)$", proc.stdout, re.MULTILINE)
    kid_info = f" (kid={kid_match.group(1).strip()})" if kid_match else ""
    msg = (
        f"wrote .env.pq.generated (mode 0600){kid_info}; move to your secret manager and delete the file"
    )
    console.print(
        f"  [green]Wrote base64 PQ keys to .env.pq.generated (mode 0600){kid_info}.[/green]\n"
        "  [yellow]Move these variables into your secret manager / deployment environment, "
        "then delete .env.pq.generated.[/yellow]"
    )
    return StepResult(9, "Generate PQ keys", "automated", msg)


def _step_10_tests(
    config: MigrationConfig,
    backup: BackupManager,
    report: MigrationReport,
) -> StepResult:
    console.print("[bold cyan]Step 10/13: Merge Tests & Run pytest[/bold cyan]")
    tpl = _template_dir()
    counts = {"created": 0, "replaced": 0, "unchanged": 0, "conflict": 0}
    for rel in TEST_MERGE_FILES:
        outcome = _safe_merge_file(
            src=tpl / rel,
            dst=config.project_dir / rel,
            rel_path=rel,
            backup=backup,
            dry_run=config.dry_run,
            create_if_missing=True,
            manual_merge_files=report.manual_merge_files,
        )
        if outcome in counts:
            counts[outcome] += 1

    if config.dry_run:
        merge_summary = (
            f"[dry-run] would create={counts['created']}, replace={counts['replaced']}, "
            f"unchanged={counts['unchanged']}, conflicts={counts['conflict']}"
        )
    else:
        merge_summary = (
            f"created={counts['created']}, replaced={counts['replaced']}, "
            f"unchanged={counts['unchanged']}, conflicts={counts['conflict']}"
        )
    console.print(f"  {merge_summary}")

    if config.skip_tests or config.dry_run:
        skip_reason = "pytest skipped (dry-run)" if config.dry_run else "pytest skipped (--skip-tests)"
        status = "partial" if counts["conflict"] else "automated"
        return StepResult(10, "Merge tests & run pytest", status, f"{merge_summary}; {skip_reason}")

    py = _resolve_project_python(config.project_dir)
    test_env = os.environ.copy()
    test_env["APP_ENV"] = "test"
    proc = subprocess.run(
        [py, "-m", "pytest", "-q"],
        cwd=str(config.project_dir),
        env=test_env,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0:
        last_line = (proc.stdout.strip().splitlines() or ["passed"])[-1]
        console.print(f"  [green]pytest passed: {last_line}[/green]")
        status = "partial" if counts["conflict"] else "automated"
        return StepResult(10, "Merge tests & run pytest", status, f"{merge_summary}; {last_line}")

    console.print("  [bold red]Project test suite failed:[/bold red]")
    if proc.stdout.strip():
        console.print(proc.stdout.strip())
    if proc.stderr.strip():
        console.print(proc.stderr.strip())
    report.exit_code = 1
    return StepResult(
        10,
        "Merge tests & run pytest",
        "failed",
        f"{merge_summary}; pytest exited {proc.returncode}",
    )


def _find_nginx_configs(project_dir: Path) -> list[Path]:
    found: list[Path] = []
    for root, dirs, files in os.walk(project_dir):
        dirs[:] = [d for d in dirs if d not in SCAN_SKIP_DIRS]
        rel_root = Path(root).relative_to(project_dir)
        in_nginx_dir = any("nginx" in part.lower() for part in rel_root.parts)
        for fn in files:
            low = fn.lower()
            if (
                low.endswith(".nginx")
                or ("nginx" in low and low.endswith(".conf"))
                or (in_nginx_dir and low.endswith(".conf"))
            ):
                found.append(Path(root) / fn)
    return sorted(found)


def _step_11_clients_proxies(config: MigrationConfig) -> StepResult:
    console.print("[bold cyan]Step 11/13: Clients & Reverse Proxy Guidance[/bold cyan]")
    nginx_files = _find_nginx_configs(config.project_dir)
    nginx_warnings: list[str] = []
    for nf in nginx_files:
        try:
            txt = nf.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "large_client_header_buffers" not in txt:
            rel = nf.relative_to(config.project_dir).as_posix()
            nginx_warnings.append(rel)
            console.print(
                f"  [yellow]Warning: '{rel}' does not configure 'large_client_header_buffers'. "
                "Add 'large_client_header_buffers 4 16k;' for ~5 KB PQ tokens.[/yellow]"
            )

    console.print(
        Panel(
            "• PQ tokens (EdDSA+ML-DSA-65) are ~5.0 KB (~4,994 chars) — NEVER store in browser cookies (4 KB RFC 6265 limit).\n"
            "• Always send tokens in 'Authorization: Bearer <token>'.\n"
            "• Configure reverse proxies/WAFs (Nginx, ALB, Cloudflare, Uvicorn) for 8–16 KB request headers:\n"
            "  Nginx: client_header_buffer_size 8k; large_client_header_buffers 4 16k;",
            title="Client & Proxy Checklist",
            border_style="yellow",
        )
    )
    note = (
        f"checklist printed; nginx warning on: {', '.join(nginx_warnings)}"
        if nginx_warnings
        else "checklist printed (Bearer header only, >=8-16 KB proxy headers)"
    )
    return StepResult(11, "Clients & reverse proxy checks", "manual", note)


def _step_12_rollout_guidance(
    config: MigrationConfig,
    phase: str,
    report: MigrationReport,
) -> StepResult:
    console.print("[bold cyan]Step 12/13: Two-Phase Rollout Plan[/bold cyan]")
    env_path = config.project_dir / ".env"
    secret_val: Optional[str] = os.environ.get("SECRET_KEY")
    if env_path.is_file():
        active, _ = _parse_env_keys(_read_text(str(env_path))[0])
        if "SECRET_KEY" in active:
            secret_val = active["SECRET_KEY"]

    if phase == "a":
        ok, msg = _is_secret_key_strong(secret_val)
        if ok:
            console.print(f"  [green]Phase A SECRET_KEY check passed ({msg}).[/green]")
        else:
            console.print(
                f"  [bold yellow]Warning (Phase A): {msg}[/bold yellow]\n"
                '  Generate a strong SECRET_KEY with: python -c "import secrets; print(secrets.token_urlsafe(48))"'
            )
        console.print(
            Panel(
                "Stage A (Legacy HS256 compatibility) "
                + ("preview (dry-run):\n" if config.dry_run else "active:\n")
                + "• Old HS256 tokens keep working while new logins receive strict HS256 tokens.\n"
                "1. Deploy with AUTH_TOKEN_ALGORITHM=HS256 and AUTH_ACCEPT_LEGACY_HS256_TOKENS=true.\n"
                "2. Wait ~30 minutes + AUTH_TOKEN_LEEWAY_SECONDS for pre-upgrade HS256 tokens to expire.\n"
                "3. Re-run 'hbk migrate-post-quantum --phase b' to cut over to EdDSA+ML-DSA-65 "
                "(or set AUTH_ACCEPT_LEGACY_HS256_TOKENS=false first to verify old tokens return 401).\n"
                "Note: AUTH_ACCEPT_LEGACY_HS256_TOKENS only applies when AUTH_TOKEN_ALGORITHM=HS256.",
                title="Phase A Rollout Guidance",
                border_style="cyan",
            )
        )
        prefix = "[dry-run] " if config.dry_run else ""
        state_word = "would be configured" if config.dry_run else "active"
        return StepResult(
            12,
            "Two-phase rollout guidance",
            "partial",
            f"{prefix}Phase A {state_word}; old HS256 tokens keep working. {msg} Wait ~31m then switch to Phase B",
        )

    if report.env_cutover_state == "declined":
        console.print(
            Panel(
                "Stage B (EdDSA+ML-DSA-65) selected, but .env cutover was declined:\n"
                "• .env still sets AUTH_TOKEN_ALGORITHM=HS256.\n"
                "• Re-run 'hbk migrate-post-quantum --phase b' (or update AUTH_TOKEN_ALGORITHM=EdDSA+ML-DSA-65 "
                "and AUTH_ACCEPT_LEGACY_HS256_TOKENS=false in .env) to complete the cutover.",
                title="Phase B Rollout Guidance",
                border_style="yellow",
            )
        )
        return StepResult(
            12,
            "Two-phase rollout guidance",
            "partial",
            "Phase B .env cutover declined; .env still uses HS256",
        )

    if report.env_cutover_state == "custom_preserved":
        console.print(
            Panel(
                "Stage B (EdDSA+ML-DSA-65) selected, custom AUTH_TOKEN_ALGORITHM preserved:\n"
                "• Your custom AUTH_TOKEN_ALGORITHM in .env was left untouched.\n"
                "• Switch AUTH_TOKEN_ALGORITHM to EdDSA+ML-DSA-65 (or ML-DSA-65) manually when ready to cut over.",
                title="Phase B Rollout Guidance",
                border_style="yellow",
            )
        )
        return StepResult(
            12,
            "Two-phase rollout guidance",
            "partial",
            "Custom AUTH_TOKEN_ALGORITHM preserved in .env; manual cutover required",
        )

    if config.dry_run:
        switch_note = (
            "• .env would be switched from HS256 to EdDSA+ML-DSA-65 (and AUTH_ACCEPT_LEGACY_HS256_TOKENS=false).\n"
            if report.env_cutover_state == "switched"
            else "• .env would be configured for EdDSA+ML-DSA-65.\n"
        )
        console.print(
            Panel(
                "Stage B (EdDSA+ML-DSA-65) cutover preview (dry-run):\n"
                + switch_note
                + "• Once applied, users must log in again; old HS256 tokens will return 401.\n"
                "• SECRET_KEY is NOT required in EdDSA+ML-DSA-65 or ML-DSA-65 modes.\n"
                "• (If zero-relogin transition is required, see the temporary bridge in docs/upgrading/post-quantum-auth.md Step 5.)",
                title="Phase B Rollout Guidance",
                border_style="cyan",
            )
        )
        return StepResult(
            12,
            "Two-phase rollout guidance",
            "manual",
            "[dry-run] Phase B cutover would be applied; users must log in again (old HS256 tokens will return 401)",
        )

    switch_line = (
        "• Cutover applied: .env switched from HS256 to EdDSA+ML-DSA-65 "
        "(AUTH_ACCEPT_LEGACY_HS256_TOKENS=false).\n"
        if report.env_cutover_state == "switched"
        else "• Cutover applied: EdDSA+ML-DSA-65 active.\n"
    )
    console.print(
        Panel(
            "Stage B (EdDSA+ML-DSA-65) cutover applied:\n"
            + switch_line
            + "• Users must log in again; old HS256 tokens now return 401 Unauthorized.\n"
            "• SECRET_KEY is NOT required in EdDSA+ML-DSA-65 or ML-DSA-65 modes.\n"
            "• AUTH_ACCEPT_LEGACY_HS256_TOKENS does NOT apply in PQ mode; remove legacy SECRET_KEY and "
            "AUTH_ACCEPT_LEGACY_HS256_TOKENS after verifying cutover.\n"
            "• (If zero-relogin transition is required, see the temporary bridge in docs/upgrading/post-quantum-auth.md Step 5.)",
            title="Phase B Rollout Guidance",
            border_style="cyan",
        )
    )
    return StepResult(
        12,
        "Two-phase rollout guidance",
        "manual",
        "Phase B cutover applied; users must log in again (old HS256 tokens now return 401)",
    )


def _step_13_verify_production_fail_fast(
    config: MigrationConfig,
    phase: str,
    report: MigrationReport,
) -> StepResult:
    console.print("[bold cyan]Step 13/13: Production Fail-Fast Verification[/bold cyan]")
    manual_cmd = (
        'PYTHONPATH="$PWD" APP_ENV=production AUTH_TOKEN_ALGORITHM=EdDSA+ML-DSA-65 '
        'python -c "from fastapi.testclient import TestClient; from app.main import app; '
        'with TestClient(app): pass"'
    )
    if config.skip_verify or config.dry_run or phase == "a":
        reason = (
            "[dry-run] skipped"
            if config.dry_run
            else ("skipped in Phase A" if phase == "a" else "skipped (--skip-verify)")
        )
        console.print(f"  [dim]{reason}. Manual check: {manual_cmd}[/dim]")
        return StepResult(13, "Verify production fail-fast", "skipped", reason)

    py = _resolve_project_python(config.project_dir)
    scrub_prefixes = ("PQ_",)
    scrub_exact = {
        "ALLOW_EPHEMERAL_PQ_KEYS",
        "SECRET_KEY",
        "ALGORITHM",
        "ENVIRONMENT",
        "FASTAPI_ENV",
        "AUTH_ACCEPT_LEGACY_HS256_TOKENS",
    }
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(scrub_prefixes) and k not in scrub_exact
    }
    clean_env["APP_ENV"] = "production"
    clean_env["AUTH_TOKEN_ALGORITHM"] = "EdDSA+ML-DSA-65"
    clean_env["CORS_ORIGINS"] = "https://example.com"
    existing_pp = clean_env.get("PYTHONPATH", "")
    clean_env["PYTHONPATH"] = (
        f"{config.project_dir}{os.pathsep}{existing_pp}"
        if existing_pp
        else str(config.project_dir)
    )

    snippet = (
        "from fastapi.testclient import TestClient\n"
        "from app.main import app\n"
        "with TestClient(app):\n"
        "    pass\n"
    )
    # Run from an empty temp cwd so load_dotenv() cannot read project_dir/.env.
    with tempfile.TemporaryDirectory() as empty_cwd:
        proc = subprocess.run(
            [py, "-c", snippet],
            cwd=empty_cwd,
            env=clean_env,
            capture_output=True,
            text=True,
            check=False,
        )

    combined = f"{proc.stdout}\n{proc.stderr}"
    if proc.returncode != 0 and (
        "TokenConfigurationError" in combined
        or "Post-quantum signing keys are not configured" in combined
    ):
        console.print(
            "  [green]Verified: production startup fails fast with TokenConfigurationError when PQ keys are absent.[/green]"
        )
        return StepResult(
            13,
            "Verify production fail-fast",
            "automated",
            "exited non-zero with TokenConfigurationError as expected",
        )

    if "ModuleNotFoundError" in combined or "ImportError" in combined:
        console.print(
            f"  [yellow]Skipped verification (missing Python dependencies in {py}). "
            f"Run manually:\n  {manual_cmd}[/yellow]"
        )
        return StepResult(
            13,
            "Verify production fail-fast",
            "skipped",
            "missing Python dependencies; run manual verification command",
        )

    console.print(
        "  [bold red]Error: App did NOT fail fast in production mode without keys![/bold red]"
    )
    if combined.strip():
        console.print(f"  [dim]{combined.strip()}[/dim]")
    report.exit_code = 1
    return StepResult(
        13,
        "Verify production fail-fast",
        "failed",
        "startup did not fail with TokenConfigurationError",
    )


def _render_summary(config: MigrationConfig, report: MigrationReport) -> None:
    title = (
        "Post-Quantum Migration Summary (13 Steps — Dry Run)"
        if config.dry_run
        else "Post-Quantum Migration Summary (13 Steps)"
    )
    table = Table(
        title=title,
        box=box.ROUNDED,
        show_lines=False,
    )
    table.add_column("#", style="bold cyan", justify="right")
    table.add_column("Step", style="bold")
    table.add_column("Status")
    table.add_column("Details / Action Required")

    if config.dry_run:
        status_styles = {
            "automated": "[green]Would do (Auto)[/green]",
            "partial": "[yellow]Would need action[/yellow]",
            "manual": "[cyan]Manual Guidance[/cyan]",
            "skipped": "[dim]Skipped (Dry-run)[/dim]",
            "failed": "[bold red]Failed[/bold red]",
        }
    else:
        status_styles = {
            "automated": "[green]Done (Auto)[/green]",
            "partial": "[yellow]Partial / Needs Action[/yellow]",
            "manual": "[cyan]Manual Guidance[/cyan]",
            "skipped": "[dim]Skipped[/dim]",
            "failed": "[bold red]Failed[/bold red]",
        }

    for step in report.steps:
        table.add_row(
            str(step.number),
            step.name,
            status_styles.get(step.status, step.status),
            step.details,
        )

    console.print("")
    console.print(table)

    if report.manual_merge_files:
        diff_lines = [
            f"• {rel} -> review and merge '{rel}.hatchback-new':\n"
            f"    diff -u {rel} {rel}.hatchback-new"
            for rel in report.manual_merge_files
        ]
        if config.dry_run:
            console.print(
                Panel(
                    "The following files have local modifications and would NOT be overwritten.\n"
                    "New template versions would be written alongside as *.hatchback-new:\n\n"
                    + "\n".join(diff_lines),
                    title="Manual Merge Would Be Required (Dry-run)",
                    border_style="yellow",
                )
            )
        else:
            console.print(
                Panel(
                    "The following files had local modifications and were NOT overwritten.\n"
                    "New template versions were written alongside as *.hatchback-new:\n\n"
                    + "\n".join(diff_lines),
                    title="Manual Merge Required",
                    border_style="yellow",
                )
            )

    if report.backup_dir is not None:
        rel_backup = report.backup_dir.relative_to(config.project_dir)
        console.print(f"[dim]Backups saved under: {rel_backup}[/dim]")

    if config.dry_run:
        console.print(
            "[dim]Dry-run complete: no files, git state, backups, or keys were modified. "
            "Re-run without --dry-run to apply.[/dim]"
        )
    else:
        console.print(
            "[dim]Nothing was committed. Review 'git status' and 'git diff' before committing.[/dim]"
        )


def run_migration(config: MigrationConfig) -> MigrationReport:
    """Execute the 13-step post-quantum migration workflow and return a structured report."""
    report = MigrationReport()

    err = _validate_project_dir(config.project_dir)
    if err:
        console.print(f"[bold red]Error:[/bold red] {err}")
        report.exit_code = 1
        return report

    py_ok, py_msg = _check_python_version(config.project_dir)
    if not py_ok:
        console.print(f"[bold red]Error:[/bold red] {py_msg}")
        report.steps.append(StepResult(2, "Check Python >= 3.10", "failed", py_msg))
        report.exit_code = 1
        return report

    if config.phase is not None:
        phase = config.phase.strip().lower()
    elif config.yes:
        phase = "b"
    else:
        phase = Prompt.ask(
            "[bold green]Target rollout phase ('a' = HS256 legacy compat, 'b' = EdDSA+ML-DSA-65)[/bold green]",
            choices=["a", "b"],
            default="b",
        )
    if phase not in {"a", "b"}:
        console.print(f"[bold red]Error:[/bold red] Invalid phase '{phase}'. Choose 'a' or 'b'.")
        report.exit_code = 1
        return report
    report.phase = phase

    key_format: Optional[str] = None
    if phase == "b":
        if config.key_format is not None:
            key_format = config.key_format.strip().lower()
        elif config.yes:
            key_format = "files"
        else:
            key_format = Prompt.ask(
                "[bold green]Post-quantum key format ('files' = keys/*.json, 'env' = base64 env vars)[/bold green]",
                choices=["files", "env"],
                default="files",
            )
        if key_format not in {"files", "env"}:
            console.print(
                f"[bold red]Error:[/bold red] Invalid key format '{key_format}'. Choose 'files' or 'env'."
            )
            report.exit_code = 1
            return report
    report.key_format = key_format

    console.print(
        Panel(
            f"Project: {config.project_dir}\n"
            f"Phase: {phase.upper()} | Key format: {key_format or 'n/a (Phase A)'} | "
            f"Mode: {'DRY-RUN (no changes)' if config.dry_run else 'APPLY'}",
            title="Hatchback Post-Quantum Migration",
            border_style="magenta",
        )
    )

    backup = BackupManager(config.project_dir, dry_run=config.dry_run)

    # Step 1: Backup
    report.steps.append(_step_1_backup(config, report))

    # Step 2: Python >= 3.10 (already verified above; record in step order)
    console.print(f"[bold cyan]Step 2/13: Python Version Check[/bold cyan]\n  [green]{py_msg}[/green]")
    report.steps.append(StepResult(2, "Check Python >= 3.10", "automated", py_msg))

    # Step 3: Hatchback upgrade & skills sync
    report.steps.append(
        _step_3_upgrade_skills(config, backup, phase=phase, key_format=key_format)
    )

    # Step 4: Dependencies & mldsa check
    report.steps.append(_step_4_dependencies(config, backup, report))

    # Step 5: Copy app/security/
    report.steps.append(_step_5_security_module(config, backup, report))

    # Step 6: Merge core & optional app files
    report.steps.append(_step_6_merge_app_files(config, backup, report))

    # Step 7: .gitignore & .dockerignore
    report.steps.append(_step_7_ignore_files(config, backup))

    # Step 8: .env & .env.example
    report.steps.append(_step_8_env_files(config, backup, phase, key_format, report))

    # Step 9: Generate PQ keys
    step_9 = _step_9_generate_keys(config, phase, key_format)
    if step_9.status == "failed":
        report.exit_code = 1
    report.steps.append(step_9)

    # Step 10: Merge tests & run pytest
    report.steps.append(_step_10_tests(config, backup, report))

    # Step 11: Clients & proxies checklist
    report.steps.append(_step_11_clients_proxies(config))

    # Step 12: Rollout guidance
    report.steps.append(_step_12_rollout_guidance(config, phase, report))

    # Step 13: Production fail-fast verification
    report.steps.append(_step_13_verify_production_fail_fast(config, phase, report))

    report.backup_dir = backup.backup_dir

    if report.exit_code == 0 and report.manual_merge_files:
        report.exit_code = 2

    _render_summary(config, report)
    return report


def handle_migrate_post_quantum(args) -> None:
    """CLI handler for `hbk migrate-post-quantum`."""
    project_dir = Path(args.project_dir).resolve() if getattr(args, "project_dir", None) else Path.cwd()
    config = MigrationConfig(
        project_dir=project_dir,
        yes=bool(getattr(args, "yes", False)),
        dry_run=bool(getattr(args, "dry_run", False)),
        phase=getattr(args, "phase", None),
        key_format=getattr(args, "key_format", None),
        skip_git=bool(getattr(args, "skip_git", False)),
        skip_pip_upgrade=bool(getattr(args, "skip_pip_upgrade", False)),
        skip_install=bool(getattr(args, "skip_install", False)),
        skip_tests=bool(getattr(args, "skip_tests", False)),
        skip_verify=bool(getattr(args, "skip_verify", False)),
    )
    report = run_migration(config)
    if report.exit_code != 0:
        sys.exit(report.exit_code)
