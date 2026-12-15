"""Offline tests for `hbk migrate-post-quantum`."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from hatchback import __version__
from hatchback.commands import migrate_post_quantum as mpq
from hatchback.commands._pq_template_hashes import sha256_normalized

REPO_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_DIR = REPO_ROOT / "hatchback" / "template"
FIXTURE_PATH = REPO_ROOT / "tests" / "fixtures" / "v0_3_0_snapshot.json"


def _load_snapshot() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def _create_v0_3_0_project(
    root: Path,
    *,
    with_git: bool = False,
    with_stripe: bool = False,
    with_docker: bool = False,
    secret_key: str = "your_secret_key",
) -> Path:
    snap = _load_snapshot()
    for rel, content in snap["core"].items():
        dst = root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(content, encoding="utf-8")

    # Simulate an existing .env created by pre-0.4.0 hbk init
    env_text = snap["core"][".env.example"].replace(
        "SECRET_KEY=your_secret_key", f"SECRET_KEY={secret_key}"
    )
    (root / ".env").write_text(env_text, encoding="utf-8")
    (root / ".gitignore").write_text("__pycache__/\n*.pyc\nvenv/\n", encoding="utf-8")

    if with_stripe:
        for rel, content in snap["stripe"].items():
            dst = root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(content, encoding="utf-8")
        with (root / "requirements.txt").open("a", encoding="utf-8") as f:
            f.write("stripe\n")

    if with_docker:
        for rel, content in snap["docker"].items():
            dst = root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(content, encoding="utf-8")

    if with_git:
        subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
        subprocess.run(
            ["git", "config", "user.name", "Test User"],
            cwd=root,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"],
            cwd=root,
            check=True,
            capture_output=True,
        )
        subprocess.run(["git", "add", "."], cwd=root, check=True, capture_output=True)
        subprocess.run(
            ["git", "commit", "-m", "Initial v0.3.0 project"],
            cwd=root,
            check=True,
            capture_output=True,
        )

    return root


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    state: dict[str, bytes] = {}
    for p in sorted(root.rglob("*")):
        if ".git" in p.parts:
            continue
        if p.is_file():
            state[p.relative_to(root).as_posix()] = p.read_bytes()
    return state


def test_cli_registration_version_and_help(capsys):
    from hatchback import cli

    with patch.object(sys, "argv", ["hbk", "--version"]):
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
    assert __version__ in capsys.readouterr().out

    with patch.object(sys, "argv", ["hbk", "--help"]):
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
    help_out = capsys.readouterr().out
    assert "migrate-post-quantum" in help_out
    assert "migrate" in help_out

    with patch.object(sys, "argv", ["hbk", "migrate-post-quantum", "--help"]):
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
    sub_help = capsys.readouterr().out
    for flag in (
        "--project-dir",
        "--yes",
        "--dry-run",
        "--phase",
        "--key-format",
        "--skip-git",
        "--skip-pip-upgrade",
        "--skip-install",
        "--skip-tests",
        "--skip-verify",
    ):
        assert flag in sub_help

    # Existing `hbk migrate` Alembic parser still works without conflict
    with patch("hatchback.cli.handle_migrate") as mock_migrate, patch.object(
        sys, "argv", ["hbk", "migrate", "create", "-m", "init"]
    ):
        cli.main()
        mock_migrate.assert_called_once()
        assert mock_migrate.call_args[0][0].action == "create"
        assert mock_migrate.call_args[0][0].message == "init"


def test_invalid_project_dir_and_python_version_check(tmp_path):
    empty_dir = tmp_path / "not_a_project"
    empty_dir.mkdir()
    report = mpq.run_migration(
        mpq.MigrationConfig(project_dir=empty_dir, yes=True, skip_pip_upgrade=True)
    )
    assert report.exit_code == 1

    proj = _create_v0_3_0_project(tmp_path / "proj")
    ok, msg = mpq._check_python_version(proj, version_info=(3, 9, 18))
    assert not ok
    assert "3.10" in msg

    with patch.object(mpq, "_check_python_version", return_value=(False, "Python >= 3.10 required")):
        report_py = mpq.run_migration(
            mpq.MigrationConfig(project_dir=proj, yes=True, skip_pip_upgrade=True)
        )
        assert report_py.exit_code == 1


def test_dry_run_makes_zero_changes(tmp_path):
    proj = _create_v0_3_0_project(tmp_path / "proj", with_git=True)
    before_files = _snapshot_tree(proj)
    before_branch = subprocess.check_output(
        ["git", "-C", str(proj), "rev-parse", "--abbrev-ref", "HEAD"], text=True
    ).strip()

    report = mpq.run_migration(
        mpq.MigrationConfig(
            project_dir=proj,
            yes=True,
            dry_run=True,
            phase="b",
            key_format="files",
            skip_pip_upgrade=True,
        )
    )
    assert report.exit_code == 0
    assert report.backup_dir is None
    assert _snapshot_tree(proj) == before_files
    assert not (proj / ".hatchback-backup").exists()
    assert not (proj / "keys").exists()
    after_branch = subprocess.check_output(
        ["git", "-C", str(proj), "rev-parse", "--abbrev-ref", "HEAD"], text=True
    ).strip()
    assert after_branch == before_branch
    tags = subprocess.check_output(["git", "-C", str(proj), "tag"], text=True).strip()
    assert tags == ""


def test_full_phase_b_files_migration_and_idempotency(tmp_path, capsys):
    proj = _create_v0_3_0_project(tmp_path / "proj", with_git=True)
    head_before = subprocess.check_output(
        ["git", "-C", str(proj), "rev-parse", "HEAD"], text=True
    ).strip()

    report = mpq.run_migration(
        mpq.MigrationConfig(
            project_dir=proj,
            yes=True,
            phase="b",
            key_format="files",
            skip_pip_upgrade=True,
            skip_install=True,
        )
    )
    out = capsys.readouterr().out
    assert report.exit_code == 0
    assert report.manual_merge_files == []
    assert len(report.steps) == 13
    assert report.backup_dir is not None and report.backup_dir.is_dir()

    # Git tag + branch created, NO commits created
    branch = subprocess.check_output(
        ["git", "-C", str(proj), "rev-parse", "--abbrev-ref", "HEAD"], text=True
    ).strip()
    assert branch == "chore/upgrade-pq-auth"
    tags = subprocess.check_output(["git", "-C", str(proj), "tag"], text=True).splitlines()
    assert "pre-pq-auth-upgrade" in tags
    head_after = subprocess.check_output(
        ["git", "-C", str(proj), "rev-parse", "HEAD"], text=True
    ).strip()
    assert head_after == head_before

    # Core app, security, and test files match current template
    for rel in (
        "app/security/__init__.py",
        "app/security/keys.py",
        "app/security/tokens.py",
        "app/config/settings.py",
        "app/config/database.py",
        "app/services/auth.py",
        "app/main.py",
        "app/dependencies.py",
        "app/schemas/user.py",
        "app/routes/auth.py",
        "app/routes/tenant.py",
        "app/services/tenant.py",
        "app/repositories/tenant.py",
        "app/repositories/base.py",
        "tests/conftest.py",
        "tests/test_pq_auth.py",
        "tests/test_security.py",
    ):
        assert sha256_normalized((proj / rel).read_bytes()) == sha256_normalized(
            (TEMPLATE_DIR / rel).read_bytes()
        ), f"Mismatch in {rel}"

    # Optional Stripe / Docker not created when absent
    assert not (proj / "app" / "services" / "payment.py").exists()
    assert not (proj / "Dockerfile").exists()

    # Dependencies updated
    req_text = (proj / "requirements.txt").read_text(encoding="utf-8")
    assert "python-jose" not in req_text
    assert "cryptography>=48.0.0" in req_text

    # .gitignore updated
    gi_text = (proj / ".gitignore").read_text(encoding="utf-8")
    for entry in ("keys/", "pq_private*.json", "*.key", ".env.*", "!.env.example", ".hatchback-backup/"):
        assert entry in gi_text

    # .env updated without clobbering DATABASE_NAME, backup .env is 0600
    env_text = (proj / ".env").read_text(encoding="utf-8")
    assert "DATABASE_NAME=boilerplate_db" in env_text
    assert "AUTH_TOKEN_ALGORITHM=EdDSA+ML-DSA-65" in env_text
    assert "PQ_SIGNING_KEY_PATH=keys/pq_private.json" in env_text
    assert "PQ_PUBLIC_KEY_PATH=keys/pq_public.json" in env_text
    env_backup = report.backup_dir / ".env"
    assert env_backup.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(env_backup.stat().st_mode) == 0o600

    # Keys generated and private key not echoed to stdout
    priv = proj / "keys" / "pq_private.json"
    pub = proj / "keys" / "pq_public.json"
    assert priv.is_file() and pub.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(priv.stat().st_mode) == 0o600
        assert stat.S_IMODE(pub.stat().st_mode) == 0o644
    priv_json = json.loads(priv.read_text(encoding="utf-8"))
    assert priv_json["ed25519_private_key_b64"] not in out
    assert priv_json["mldsa65_private_seed_b64"] not in out

    # Step 10 (pytest) & Step 13 (production fail-fast) both passed
    step10 = next(s for s in report.steps if s.number == 10)
    step13 = next(s for s in report.steps if s.number == 13)
    assert step10.status == "automated"
    assert step13.status == "automated"

    # Second run: strictly idempotent
    snap_before_2 = _snapshot_tree(proj)
    backup_dirs_before = list((proj / ".hatchback-backup").iterdir())
    report2 = mpq.run_migration(
        mpq.MigrationConfig(
            project_dir=proj,
            yes=True,
            phase="b",
            key_format="files",
            skip_pip_upgrade=True,
            skip_install=True,
        )
    )
    assert report2.exit_code == 0
    assert report2.backup_dir is None
    assert list((proj / ".hatchback-backup").iterdir()) == backup_dirs_before
    assert _snapshot_tree(proj) == snap_before_2


def test_user_modified_files_emit_hatchback_new_and_crlf_safe_match(tmp_path, capsys):
    proj = _create_v0_3_0_project(tmp_path / "proj", with_git=False)

    # Customize app/main.py and app/services/auth.py
    custom_main = (proj / "app" / "main.py").read_text(encoding="utf-8") + "\n# user custom route\n"
    (proj / "app" / "main.py").write_text(custom_main, encoding="utf-8")
    custom_auth = (proj / "app" / "services" / "auth.py").read_text(encoding="utf-8") + "\n# custom claim\n"
    (proj / "app" / "services" / "auth.py").write_text(custom_auth, encoding="utf-8")

    # Convert unmodified app/dependencies.py to CRLF + trailing whitespace -> should STILL auto-replace
    deps_crlf = (
        (proj / "app" / "dependencies.py")
        .read_text(encoding="utf-8")
        .replace("\n", "   \r\n")
    )
    (proj / "app" / "dependencies.py").write_text(deps_crlf, encoding="utf-8")

    report = mpq.run_migration(
        mpq.MigrationConfig(
            project_dir=proj,
            yes=True,
            phase="b",
            key_format="files",
            skip_pip_upgrade=True,
            skip_install=True,
            skip_tests=True,
            skip_verify=True,
        )
    )
    out = capsys.readouterr().out
    assert report.exit_code == 2
    assert set(report.manual_merge_files) == {"app/main.py", "app/services/auth.py"}

    # Customized files untouched
    assert (proj / "app" / "main.py").read_text(encoding="utf-8") == custom_main
    assert (proj / "app" / "services" / "auth.py").read_text(encoding="utf-8") == custom_auth

    # .hatchback-new files written and diff -u guidance printed
    assert (proj / "app" / "main.py.hatchback-new").is_file()
    assert (proj / "app" / "services" / "auth.py.hatchback-new").is_file()
    assert "diff -u app/main.py app/main.py.hatchback-new" in out
    assert "diff -u app/services/auth.py app/services/auth.py.hatchback-new" in out

    # CRLF historical app/dependencies.py was safely upgraded
    assert sha256_normalized((proj / "app" / "dependencies.py").read_bytes()) == sha256_normalized(
        (TEMPLATE_DIR / "app" / "dependencies.py").read_bytes()
    )

    # Re-running keeps custom files untouched and stays idempotent on .hatchback-new
    mtime_main_new = (proj / "app" / "main.py.hatchback-new").stat().st_mtime_ns
    report2 = mpq.run_migration(
        mpq.MigrationConfig(
            project_dir=proj,
            yes=True,
            phase="b",
            key_format="files",
            skip_pip_upgrade=True,
            skip_install=True,
            skip_tests=True,
            skip_verify=True,
        )
    )
    assert report2.exit_code == 2
    assert (proj / "app" / "main.py.hatchback-new").stat().st_mtime_ns == mtime_main_new


def test_key_format_env_never_prints_private_key(tmp_path, capsys):
    proj = _create_v0_3_0_project(tmp_path / "proj", with_git=False)

    report = mpq.run_migration(
        mpq.MigrationConfig(
            project_dir=proj,
            yes=True,
            phase="b",
            key_format="env",
            skip_pip_upgrade=True,
            skip_install=True,
            skip_tests=True,
            skip_verify=True,
        )
    )
    out = capsys.readouterr().out
    assert report.exit_code == 0

    pq_env_file = proj / ".env.pq.generated"
    assert pq_env_file.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(pq_env_file.stat().st_mode) == 0o600

    pq_env_text = pq_env_file.read_text(encoding="utf-8")
    assert "PQ_SIGNING_KEY_B64=" in pq_env_text
    assert "PQ_PUBLIC_KEY_B64=" in pq_env_text

    # Private value must NEVER appear in stdout/stderr
    for line in pq_env_text.splitlines():
        if line.startswith("PQ_SIGNING_KEY_B64="):
            b64_val = line.split("=", 1)[1].strip()
            assert b64_val
            assert b64_val not in out

    # Existing .env should not have PQ_SIGNING_KEY_PATH injected in env mode
    env_text = (proj / ".env").read_text(encoding="utf-8")
    assert "PQ_SIGNING_KEY_PATH=" not in env_text

    # Second run must not overwrite .env.pq.generated
    before = pq_env_text
    mpq.run_migration(
        mpq.MigrationConfig(
            project_dir=proj,
            yes=True,
            phase="b",
            key_format="env",
            skip_pip_upgrade=True,
            skip_install=True,
            skip_tests=True,
            skip_verify=True,
        )
    )
    assert pq_env_file.read_text(encoding="utf-8") == before


def test_phase_a_hs256_secret_check_and_existing_env_preserved(tmp_path, capsys):
    # Case 1: placeholder SECRET_KEY + unsafe CORS_ORIGINS=*
    proj1 = _create_v0_3_0_project(tmp_path / "proj1", secret_key="your_secret_key")
    with (proj1 / ".env").open("a", encoding="utf-8") as f:
        f.write("CORS_ORIGINS=*\n")

    report1 = mpq.run_migration(
        mpq.MigrationConfig(
            project_dir=proj1,
            yes=True,
            phase="a",
            skip_pip_upgrade=True,
            skip_install=True,
            skip_tests=True,
        )
    )
    out1 = capsys.readouterr().out
    assert report1.exit_code == 0
    assert not (proj1 / "keys").exists()
    assert "placeholder" in out1.lower()
    assert "CORS_ORIGINS" in out1
    env1 = (proj1 / ".env").read_text(encoding="utf-8")
    assert "CORS_ORIGINS=*\n" in env1  # never overwritten
    assert "AUTH_TOKEN_ALGORITHM=HS256\n" in env1
    assert "AUTH_ACCEPT_LEGACY_HS256_TOKENS=true\n" in env1
    assert next(s for s in report1.steps if s.number == 9).status == "skipped"
    assert next(s for s in report1.steps if s.number == 13).status == "skipped"

    # Case 2: strong SECRET_KEY -> passes without printing the secret
    strong = "super-strong-prod-secret-value-at-least-40-chars-xyz"
    proj2 = _create_v0_3_0_project(tmp_path / "proj2", secret_key=strong)
    report2 = mpq.run_migration(
        mpq.MigrationConfig(
            project_dir=proj2,
            yes=True,
            phase="a",
            skip_pip_upgrade=True,
            skip_install=True,
            skip_tests=True,
        )
    )
    out2 = capsys.readouterr().out
    assert report2.exit_code == 0
    assert strong not in out2
    assert "SECRET_KEY check passed" in out2


def test_optional_stripe_docker_and_nginx_detection(tmp_path, capsys):
    proj = _create_v0_3_0_project(
        tmp_path / "proj", with_git=False, with_stripe=True, with_docker=True
    )
    nginx_dir = proj / "nginx"
    nginx_dir.mkdir()
    (nginx_dir / "default.conf").write_text(
        "server { listen 80; location / { proxy_pass http://app:8000; } }\n",
        encoding="utf-8",
    )

    report = mpq.run_migration(
        mpq.MigrationConfig(
            project_dir=proj,
            yes=True,
            phase="b",
            key_format="files",
            skip_pip_upgrade=True,
            skip_install=True,
            skip_tests=True,
            skip_verify=True,
        )
    )
    out = capsys.readouterr().out
    assert report.exit_code == 0

    # Stripe files upgraded
    assert "_validate_webhook_secret" in (
        proj / "app" / "services" / "payment.py"
    ).read_text(encoding="utf-8")
    assert "Webhook handler misconfigured" in (
        proj / "app" / "routes" / "payment.py"
    ).read_text(encoding="utf-8")
    assert (proj / ".github" / "skills" / "stripe" / "SKILL.md").is_file()

    # Dockerfile & .dockerignore upgraded
    dockerfile = (proj / "Dockerfile").read_text(encoding="utf-8")
    assert "urllib.request" in dockerfile and "curl" not in dockerfile
    dockerignore = (proj / ".dockerignore").read_text(encoding="utf-8")
    assert "keys/" in dockerignore and "pq_private*.json" in dockerignore

    # Nginx warning emitted
    assert "nginx/default.conf" in out
    assert "large_client_header_buffers" in out


def test_interactive_prompts_and_dirty_git_repo(tmp_path, capsys):
    proj = _create_v0_3_0_project(tmp_path / "proj", with_git=True)
    # Dirty the repo + place a custom app/security/keys.py
    (proj / "notes.txt").write_text("uncommitted work\n", encoding="utf-8")
    (proj / "app" / "security").mkdir(parents=True, exist_ok=True)
    (proj / "app" / "security" / "keys.py").write_text("# custom keys\n", encoding="utf-8")

    prompt_answers = iter(["b", "files"])
    # Confirms: dirty git continue (False), pip upgrade (False), reinstall deps (False), overwrite keys.py (False)
    confirm_answers = iter([False, False, False, False])

    with (
        patch.object(mpq.Prompt, "ask", side_effect=lambda *a, **k: next(prompt_answers)),
        patch.object(mpq.Confirm, "ask", side_effect=lambda *a, **k: next(confirm_answers)),
    ):
        report = mpq.run_migration(
            mpq.MigrationConfig(
                project_dir=proj,
                yes=False,
                skip_tests=True,
                skip_verify=True,
            )
        )

    out = capsys.readouterr().out
    assert report.exit_code == 2
    assert "uncommitted changes" in out.lower()
    assert "app/security/keys.py" in report.manual_merge_files
    assert (proj / "app" / "security" / "keys.py").read_text(encoding="utf-8") == "# custom keys\n"
    assert (proj / "app" / "security" / "keys.py.hatchback-new").is_file()
