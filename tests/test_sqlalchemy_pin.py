"""Tests for the SQLAlchemy >=2.0,<2.1 pin across templates, setup.py, and CLI commands."""

from __future__ import annotations

import ast
import json
from argparse import Namespace
from pathlib import Path

import pytest

from hatchback.commands import migrate_post_quantum as mpq
from hatchback.commands.upgrade import handle_upgrade

REPO_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_DIR = REPO_ROOT / "hatchback" / "template"
FIXTURE_PATH = REPO_ROOT / "tests" / "fixtures" / "v0_3_0_snapshot.json"


def _create_v0_3_0_project(root: Path) -> Path:
    snap = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    for rel, content in snap["core"].items():
        dst = root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(content, encoding="utf-8")
    env_text = snap["core"][".env.example"].replace(
        "SECRET_KEY=your_secret_key",
        "SECRET_KEY=test-secret-key-at-least-32-characters-long",
    )
    (root / ".env").write_text(env_text, encoding="utf-8")
    (root / ".gitignore").write_text("__pycache__/\n*.pyc\nvenv/\n", encoding="utf-8")
    return root


def _extract_setup_install_requires() -> list[str]:
    tree = ast.parse((REPO_ROOT / "setup.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "setup"
        ):
            for kw in node.keywords:
                if kw.arg == "install_requires" and isinstance(kw.value, ast.List):
                    return [
                        elt.value
                        for elt in kw.value.elts
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                    ]
    raise AssertionError("install_requires not found in setup.py")


def test_template_requirements_and_pyproject_pin_sqlalchemy():
    req_lines = [
        line.strip()
        for line in (TEMPLATE_DIR / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert "sqlalchemy>=2.0,<2.1" in req_lines
    assert "sqlalchemy" not in req_lines
    assert "sqlalchemy-utils" in req_lines

    pyproj_text = (TEMPLATE_DIR / "pyproject.toml").read_text(encoding="utf-8")
    assert '"sqlalchemy>=2.0,<2.1",' in pyproj_text
    assert '"sqlalchemy",' not in pyproj_text
    assert '"sqlalchemy-utils",' in pyproj_text


def test_setup_py_install_requires_pins_sqlalchemy():
    deps = _extract_setup_install_requires()
    assert "sqlalchemy>=2.0,<2.1" in deps
    assert "sqlacodegen" in deps
    assert "psycopg2-binary" in deps


def test_migrate_post_quantum_pins_unpinned_sqlalchemy_and_is_idempotent(tmp_path):
    proj = _create_v0_3_0_project(tmp_path / "proj_mig")
    assert "sqlalchemy\n" in (proj / "requirements.txt").read_text(encoding="utf-8")

    # Dry-run writes nothing
    dry_report = mpq.run_migration(
        mpq.MigrationConfig(
            project_dir=proj,
            yes=True,
            dry_run=True,
            phase="a",
            skip_git=True,
            skip_pip_upgrade=True,
        )
    )
    assert dry_report.exit_code == 0
    assert dry_report.backup_dir is None
    assert "sqlalchemy\n" in (proj / "requirements.txt").read_text(encoding="utf-8")
    step4_dry = next(s for s in dry_report.steps if s.number == 4)
    assert "sqlalchemy>=2.0,<2.1" in step4_dry.details

    # Real run pins requirements.txt and upgrades pyproject.toml
    report = mpq.run_migration(
        mpq.MigrationConfig(
            project_dir=proj,
            yes=True,
            phase="a",
            skip_git=True,
            skip_pip_upgrade=True,
            skip_install=True,
            skip_tests=True,
            skip_verify=True,
        )
    )
    assert report.exit_code == 0
    assert report.backup_dir is not None
    assert "sqlalchemy\n" in (report.backup_dir / "requirements.txt").read_text(encoding="utf-8")

    req_lines = (proj / "requirements.txt").read_text(encoding="utf-8").splitlines()
    assert "sqlalchemy>=2.0,<2.1" in req_lines
    assert "sqlalchemy" not in req_lines
    assert "sqlalchemy-utils" in req_lines
    assert "cryptography>=48.0.0" in req_lines

    pyproj_text = (proj / "pyproject.toml").read_text(encoding="utf-8")
    assert '"sqlalchemy>=2.0,<2.1",' in pyproj_text

    # Second run is strictly idempotent (no new backup dir)
    req_before = (proj / "requirements.txt").read_bytes()
    pyproj_before = (proj / "pyproject.toml").read_bytes()
    report2 = mpq.run_migration(
        mpq.MigrationConfig(
            project_dir=proj,
            yes=True,
            phase="a",
            skip_git=True,
            skip_pip_upgrade=True,
            skip_install=True,
            skip_tests=True,
            skip_verify=True,
        )
    )
    assert report2.exit_code == 0
    assert report2.backup_dir is None
    assert (proj / "requirements.txt").read_bytes() == req_before
    assert (proj / "pyproject.toml").read_bytes() == pyproj_before


@pytest.mark.parametrize(
    ("raw_line", "expected_line", "should_change"),
    [
        ("sqlalchemy", "sqlalchemy>=2.0,<2.1", True),
        ("SQLAlchemy", "sqlalchemy>=2.0,<2.1", True),
        ("sqlalchemy>=2.0", "sqlalchemy>=2.0,<2.1", True),
        ("sqlalchemy>=2.0.0", "sqlalchemy>=2.0,<2.1", True),
        ("sqlalchemy>=2.0,<3", "sqlalchemy>=2.0,<2.1", True),
        ("sqlalchemy~=2.0", "sqlalchemy>=2.0,<2.1", True),
        ("sqlalchemy==2.*", "sqlalchemy>=2.0,<2.1", True),
        ("sqlalchemy  # orm", "sqlalchemy>=2.0,<2.1  # orm", True),
        ("sqlalchemy==2.0.30", "sqlalchemy==2.0.30", False),
        ("sqlalchemy==2.0.*", "sqlalchemy==2.0.*", False),
        ("sqlalchemy<2.1", "sqlalchemy<2.1", False),
        ("sqlalchemy>=2.0,<2.1", "sqlalchemy>=2.0,<2.1", False),
        ("sqlalchemy>=2.0.29,<2.1", "sqlalchemy>=2.0.29,<2.1", False),
        ("sqlalchemy~=2.0.30", "sqlalchemy~=2.0.30", False),
        ("sqlalchemy<=2.0.99", "sqlalchemy<=2.0.99", False),
        ("sqlalchemy>=2.1", "sqlalchemy>=2.1", False),
        ("sqlalchemy-utils", "sqlalchemy-utils", False),
    ],
)
def test_update_requirements_txt_sqlalchemy_specifier_matrix(
    tmp_path, raw_line, expected_line, should_change
):
    proj = tmp_path / "proj"
    proj.mkdir()
    req_path = proj / "requirements.txt"
    req_path.write_text(f"fastapi\n{raw_line}\ncryptography>=48.0.0\n", encoding="utf-8")

    backup = mpq.BackupManager(proj)
    msg = mpq._update_requirements_txt(req_path, backup, dry_run=False, project_dir=proj)
    lines = req_path.read_text(encoding="utf-8").splitlines()
    assert lines[1] == expected_line
    if should_change:
        assert "pinned sqlalchemy>=2.0,<2.1" in msg
        assert backup.backup_dir is not None
    else:
        assert msg == "requirements.txt already migrated"
        assert backup.backup_dir is None


def test_update_pyproject_toml_custom_pins_sqlalchemy_and_preserves_constrained(tmp_path):
    proj = tmp_path / "proj_custom"
    proj.mkdir()
    pyproj = proj / "pyproject.toml"
    pyproj.write_text(
        '[project]\nname = "custom-app"\ndependencies = [\n'
        '    "fastapi",\n    "SQLAlchemy>=2.0",\n    "sqlalchemy-utils",\n]\n',
        encoding="utf-8",
    )
    backup = mpq.BackupManager(proj)
    msg = mpq._update_pyproject_toml(pyproj, backup, dry_run=False, project_dir=proj)
    assert "pinned sqlalchemy>=2.0,<2.1" in msg
    updated = pyproj.read_text(encoding="utf-8")
    assert '    "sqlalchemy>=2.0,<2.1",\n' in updated
    assert '    "sqlalchemy-utils",\n' in updated

    # Already constrained custom pyproject.toml is untouched
    proj_pinned = tmp_path / "proj_pinned"
    proj_pinned.mkdir()
    pyproj_pinned = proj_pinned / "pyproject.toml"
    original = (
        '[project]\nname = "custom-app"\ndependencies = [\n'
        '    "sqlalchemy==2.0.30",\n    "sqlalchemy-utils",\n]\n'
    )
    pyproj_pinned.write_text(original, encoding="utf-8")
    backup_pinned = mpq.BackupManager(proj_pinned)
    msg_pinned = mpq._update_pyproject_toml(
        pyproj_pinned, backup_pinned, dry_run=False, project_dir=proj_pinned
    )
    assert msg_pinned == "pyproject.toml left untouched (custom)"
    assert pyproj_pinned.read_text(encoding="utf-8") == original
    assert backup_pinned.backup_dir is None


@pytest.mark.parametrize("variant", ["asyncpg", "sqlalchemy_asyncio", "database_py"])
def test_migrate_skips_pinning_for_async_sqlalchemy_projects(tmp_path, variant):
    proj = tmp_path / f"proj_{variant}"
    (proj / "app" / "config").mkdir(parents=True)
    req_lines = ["fastapi", "sqlalchemy", "cryptography>=48.0.0"]
    if variant == "asyncpg":
        req_lines.append("asyncpg")
    elif variant == "sqlalchemy_asyncio":
        req_lines[1] = "sqlalchemy[asyncio]"
    elif variant == "database_py":
        (proj / "app" / "config" / "database.py").write_text(
            "from sqlalchemy.ext.asyncio import create_async_engine\n"
            'URL = "postgresql+asyncpg://postgres:postgres@localhost/db"\n',
            encoding="utf-8",
        )

    req_path = proj / "requirements.txt"
    req_before = "\n".join(req_lines) + "\n"
    req_path.write_text(req_before, encoding="utf-8")

    pyproj_path = proj / "pyproject.toml"
    pyproj_before = (
        '[project]\nname = "async-app"\ndependencies = [\n'
        '    "fastapi",\n    "sqlalchemy",\n]\n'
    )
    pyproj_path.write_text(pyproj_before, encoding="utf-8")

    backup = mpq.BackupManager(proj)
    req_msg = mpq._update_requirements_txt(req_path, backup, dry_run=False, project_dir=proj)
    py_msg = mpq._update_pyproject_toml(pyproj_path, backup, dry_run=False, project_dir=proj)
    assert req_msg == "requirements.txt already migrated"
    assert py_msg == "pyproject.toml left untouched (custom)"
    assert req_path.read_text(encoding="utf-8") == req_before
    assert pyproj_path.read_text(encoding="utf-8") == pyproj_before
    assert backup.backup_dir is None


def test_v0_4_1_style_project_upgrades_pyproject_and_requirements_without_conflicts(tmp_path):
    proj = tmp_path / "proj_v041"
    (proj / "app").mkdir(parents=True)
    # Use the historical v0.4.0/v0.4.1 pyproject.toml (unpinned "sqlalchemy")
    pyproj_v041 = (TEMPLATE_DIR / "pyproject.toml").read_text(encoding="utf-8").replace(
        '"sqlalchemy>=2.0,<2.1",', '"sqlalchemy",'
    )
    (proj / "pyproject.toml").write_text(pyproj_v041, encoding="utf-8")
    req_v041 = (TEMPLATE_DIR / "requirements.txt").read_text(encoding="utf-8").replace(
        "sqlalchemy>=2.0,<2.1", "sqlalchemy"
    )
    (proj / "requirements.txt").write_text(req_v041, encoding="utf-8")

    backup = mpq.BackupManager(proj)
    req_msg = mpq._update_requirements_txt(
        proj / "requirements.txt", backup, dry_run=False, project_dir=proj
    )
    py_msg = mpq._update_pyproject_toml(
        proj / "pyproject.toml", backup, dry_run=False, project_dir=proj
    )
    assert "pinned sqlalchemy>=2.0,<2.1" in req_msg
    assert py_msg == "pyproject.toml upgraded from template"
    assert not (proj / "pyproject.toml.hatchback-new").exists()
    assert "sqlalchemy>=2.0,<2.1" in (proj / "requirements.txt").read_text(encoding="utf-8")
    assert '"sqlalchemy>=2.0,<2.1",' in (proj / "pyproject.toml").read_text(encoding="utf-8")


def test_hbk_upgrade_warns_on_unpinned_sqlalchemy_without_modifying_files(
    tmp_path, monkeypatch, capsys
):
    proj = tmp_path / "proj_upg"
    (proj / "app").mkdir(parents=True)
    req_path = proj / "requirements.txt"
    req_before = "fastapi\nsqlalchemy\nsqlalchemy-utils\n"
    req_path.write_text(req_before, encoding="utf-8")

    monkeypatch.chdir(proj)
    handle_upgrade(Namespace())
    out = capsys.readouterr().out
    assert "sqlalchemy>=2.0,<2.1" in out
    assert "Warning:" in out
    assert req_path.read_text(encoding="utf-8") == req_before

    # No warning when pinned
    req_path.write_text("fastapi\nsqlalchemy>=2.0,<2.1\nsqlalchemy-utils\n", encoding="utf-8")
    handle_upgrade(Namespace())
    out_pinned = capsys.readouterr().out
    assert "Warning:" not in out_pinned

    # No warning for asyncpg projects
    req_path.write_text("fastapi\nsqlalchemy\nasyncpg\n", encoding="utf-8")
    handle_upgrade(Namespace())
    out_async = capsys.readouterr().out
    assert "Warning:" not in out_async
