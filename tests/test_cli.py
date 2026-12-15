"""Tests for Hatchback CLI commands and optional templates."""
import argparse
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from hatchback.commands.test import handle_test

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_handle_test_propagates_nonzero_returncode():
    fake_result = subprocess.CompletedProcess(args=["pytest"], returncode=5)
    with patch("hatchback.commands.test.get_venv_executable", return_value="pytest"), patch(
        "hatchback.commands.test.subprocess.run", return_value=fake_result
    ):
        with pytest.raises(SystemExit) as excinfo:
            handle_test(argparse.Namespace())
        assert excinfo.value.code == 5


def test_handle_test_propagates_called_process_error_returncode():
    err = subprocess.CalledProcessError(returncode=2, cmd=["pytest"])
    with patch("hatchback.commands.test.get_venv_executable", return_value="pytest"), patch(
        "hatchback.commands.test.subprocess.run", side_effect=err
    ):
        with pytest.raises(SystemExit) as excinfo:
            handle_test(argparse.Namespace())
        assert excinfo.value.code == 2


def test_handle_test_succeeds_on_zero_returncode():
    fake_result = subprocess.CompletedProcess(args=["pytest"], returncode=0)
    with patch("hatchback.commands.test.get_venv_executable", return_value="pytest"), patch(
        "hatchback.commands.test.subprocess.run", return_value=fake_result
    ):
        # Should return cleanly without raising SystemExit
        handle_test(argparse.Namespace())


def test_docker_healthcheck_uses_python_urllib_without_curl():
    dockerfile = (
        REPO_ROOT / "hatchback" / "optional_templates" / "docker" / "Dockerfile"
    ).read_text(encoding="utf-8")
    assert "HEALTHCHECK" in dockerfile
    assert "urllib.request" in dockerfile
    assert "/health" in dockerfile
    assert "curl" not in dockerfile


def test_handle_init_generates_secret_key_at_least_32_chars(tmp_path, monkeypatch):
    from hatchback.commands.init import handle_init

    monkeypatch.chdir(tmp_path)
    args = argparse.Namespace(
        project_name="myapp",
        install=False,
        no_install=True,
        use_uv=False,
        docker=False,
        no_docker=True,
        stripe=False,
        no_stripe=True,
    )
    with patch("hatchback.commands.init.play_intro"), patch(
        "hatchback.commands.init.Prompt.ask", return_value="app_db"
    ):
        handle_init(args)

    env_text = (tmp_path / "myapp" / ".env").read_text(encoding="utf-8")
    secret_lines = [line for line in env_text.splitlines() if line.startswith("SECRET_KEY=")]
    assert len(secret_lines) == 1
    secret_value = secret_lines[0].split("=", 1)[1].strip()
    assert len(secret_value) >= 32


def test_scaffold_resource_generates_async_files(tmp_path, monkeypatch):
    import shutil
    from hatchback.commands.make import scaffold_resource

    proj_dir = tmp_path / "proj"
    shutil.copytree(REPO_ROOT / "hatchback" / "template", proj_dir)
    monkeypatch.chdir(proj_dir)

    scaffold_resource("widget")

    repo_text = (proj_dir / "app" / "repositories" / "widget.py").read_text(encoding="utf-8")
    service_text = (proj_dir / "app" / "services" / "widget.py").read_text(encoding="utf-8")
    route_text = (proj_dir / "app" / "routes" / "widget.py").read_text(encoding="utf-8")
    test_text = (proj_dir / "tests" / "test_widgets.py").read_text(encoding="utf-8")

    for text in (repo_text, service_text, route_text):
        assert "AsyncSession" in text
        assert "from sqlalchemy.orm import Session" not in text
        assert "db.query(" not in text

    assert "async def get(" in service_text
    assert "await self.repo.get_by_id" in service_text
    assert "async def read_all(" in route_text
    assert "await service.get_all" in route_text
    assert "@pytest.mark.asyncio" in test_text
    assert "await client.get" in test_text
