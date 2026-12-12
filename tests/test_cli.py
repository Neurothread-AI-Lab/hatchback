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
