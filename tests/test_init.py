"""Tests for hbk init env rendering, PQ keygen invocation, and ignore files."""

from __future__ import annotations

import os
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from hatchback.commands.init import _render_env_file, handle_init

REPO_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_DIR = REPO_ROOT / "hatchback" / "template"
DOCKERIGNORE_PATH = (
    REPO_ROOT / "hatchback" / "optional_templates" / "docker" / ".dockerignore"
)
MANIFEST_PATH = REPO_ROOT / "MANIFEST.in"


def test_render_env_file_handles_commented_secret_key_and_pq_paths():
    env_example = (TEMPLATE_DIR / ".env.example").read_text(encoding="utf-8")

    without_pq = _render_env_file(
        env_example,
        db_name="my_app_db",
        secret_key="super-random-secret-value",
        configure_pq_paths=False,
    )
    assert "DATABASE_NAME=my_app_db\n" in without_pq
    assert "\nSECRET_KEY=super-random-secret-value\n" in without_pq
    assert "# SECRET_KEY=" not in without_pq
    assert "\n# PQ_SIGNING_KEY_PATH=keys/pq_private.json\n" in without_pq
    assert "\n# PQ_PUBLIC_KEY_PATH=keys/pq_public.json\n" in without_pq

    with_pq = _render_env_file(
        env_example,
        db_name="my_app_db",
        secret_key="super-random-secret-value",
        configure_pq_paths=True,
    )
    assert "\nPQ_SIGNING_KEY_PATH=keys/pq_private.json\n" in with_pq
    assert "\nPQ_PUBLIC_KEY_PATH=keys/pq_public.json\n" in with_pq


def test_handle_init_install_runs_venv_python_keygen_and_copies_gitignore(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    calls: list[tuple[list[str], str | None]] = []

    def fake_run(cmd, **kwargs):
        calls.append((list(cmd), kwargs.get("cwd")))
        if cmd[:3] == ["uv", "venv", str(tmp_path / "proj" / "venv")] or (
            len(cmd) >= 3 and cmd[1:3] == ["-m", "venv"]
        ):
            venv_dir = Path(cmd[-1])
            bin_dir = venv_dir / ("Scripts" if os.name == "nt" else "bin")
            bin_dir.mkdir(parents=True, exist_ok=True)
            py_name = "python.exe" if os.name == "nt" else "python"
            (bin_dir / py_name).write_text("", encoding="utf-8")

    args = Namespace(
        project_name="proj",
        install=True,
        no_install=False,
        use_uv=False,
        docker=False,
        no_docker=True,
        stripe=False,
        no_stripe=True,
    )

    with (
        patch("hatchback.commands.init.play_intro"),
        patch("hatchback.commands.init.Prompt.ask", return_value="proj_db"),
        patch("hatchback.commands.init.shutil.which", return_value=None),
        patch("hatchback.commands.init.subprocess.run", side_effect=fake_run),
    ):
        handle_init(args)

    target = tmp_path / "proj"
    assert (target / ".gitignore").is_file()
    gitignore_text = (target / ".gitignore").read_text(encoding="utf-8")
    for entry in (".env", "keys/", "pq_private*.json", "*.key", "venv/", "__pycache__/", "*.db"):
        assert entry in gitignore_text

    env_text = (target / ".env").read_text(encoding="utf-8")
    assert "DATABASE_NAME=proj_db" in env_text
    assert "\nSECRET_KEY=" in env_text
    assert "# SECRET_KEY=" not in env_text
    assert "\nPQ_SIGNING_KEY_PATH=keys/pq_private.json\n" in env_text
    assert "\nPQ_PUBLIC_KEY_PATH=keys/pq_public.json\n" in env_text

    keygen_calls = [
        c for c in calls if c[0][1:] == ["-m", "app.security.keys", "generate", "--out-dir", "keys"]
    ]
    assert len(keygen_calls) == 1
    cmd_args, cwd = keygen_calls[0]
    assert cmd_args[0] != "python"
    assert str(target / "venv") in cmd_args[0]
    assert cwd == str(target)


def test_handle_init_no_install_leaves_pq_paths_commented_and_prints_venv_hint(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    args = Namespace(
        project_name="proj_no_install",
        install=False,
        no_install=True,
        use_uv=False,
        docker=False,
        no_docker=True,
        stripe=False,
        no_stripe=True,
    )

    with (
        patch("hatchback.commands.init.play_intro"),
        patch("hatchback.commands.init.Prompt.ask", return_value="proj_db"),
    ):
        handle_init(args)

    target = tmp_path / "proj_no_install"
    env_text = (target / ".env").read_text(encoding="utf-8")
    assert "\n# PQ_SIGNING_KEY_PATH=keys/pq_private.json\n" in env_text
    assert "\n# PQ_PUBLIC_KEY_PATH=keys/pq_public.json\n" in env_text

    output = capsys.readouterr().out
    assert "venv" in output
    assert "-m app.security.keys generate --out-dir keys" in output


def test_dockerignore_and_manifest_protect_private_keys():
    dockerignore = DOCKERIGNORE_PATH.read_text(encoding="utf-8")
    for pattern in (".env", "keys/", "*.key", "pq_private*.json"):
        assert pattern in dockerignore

    manifest = MANIFEST_PATH.read_text(encoding="utf-8")
    assert "hatchback/template/.gitignore" in manifest
