"""Generic installer for Hatchback optional modules.

A module lives under `hatchback/optional_templates/<name>/` and declares its
wiring in a `module.json` manifest. Files outside `module.json` are copied
verbatim into the target project. The installer:
  * copies files into the target project (preserving structure)
  * appends pip requirements to requirements.txt
  * appends env vars to .env and .env.example
  * registers routes in app/routes/__init__.py
  * registers models / repositories / services in their __init__.py
  * records the install in `.hatchback/modules.json` (project-local registry)

Uninstall reverses everything using the same manifest, deletes the copied
files and removes the entry from the local registry.

`module.json` schema (all fields optional except `name`):
{
  "name": "stripe",
  "description": "...",
  "version": "1.0.0",
  "requirements": ["stripe"],
  "env_vars": {"KEY": "placeholder", ...},
  "routes": [{"module": "payment", "router_var": "payment_router"}],
  "models": [{"module": "plan", "class": "Plan"}],
  "repositories": [{"module": "plan", "class": "PlanRepository"}],
  "services": [{"module": "billing", "class": "BillingService"}],
  "files": [...]            # optional override of files to copy/track
  "post_install_message": "..."
}
"""
from __future__ import annotations

import json
import os
import re
import shutil
from typing import Iterable

REGISTRY_DIR = ".hatchback"
REGISTRY_FILE = "modules.json"
MANIFEST_FILE = "module.json"


class ModuleError(Exception):
    pass


def _read_text(path: str) -> tuple[str, str]:
    """Read a text file, preserving its original encoding.

    Returns (content, encoding) where encoding is one of:
    'utf-8-sig', 'utf-16', 'utf-16-le', 'utf-16-be', 'utf-8'.
    Detects BOM-based encodings; falls back to utf-8 with latin-1 as last resort.
    """
    with open(path, "rb") as f:
        raw = f.read()
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig"), "utf-8-sig"
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16"), "utf-16"
    # Heuristic: BOM-less UTF-16 LE (common from PowerShell `>` redirects on older versions)
    if len(raw) >= 2 and raw[1] == 0 and raw[0] != 0:
        try:
            return raw.decode("utf-16-le"), "utf-16-le"
        except UnicodeDecodeError:
            pass
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return raw.decode("latin-1"), "latin-1"


def _write_text(path: str, content: str, encoding: str) -> None:
    with open(path, "w", encoding=encoding, newline="") as f:
        f.write(content)


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------

def _package_root() -> str:
    # this file: hatchback/modules/installer.py -> hatchback/
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _optional_templates_root() -> str:
    return os.path.join(_package_root(), "optional_templates")


def _module_src(name: str) -> str:
    return os.path.join(_optional_templates_root(), name)


def load_manifest(name: str) -> dict:
    manifest_path = os.path.join(_module_src(name), MANIFEST_FILE)
    if not os.path.isfile(manifest_path):
        raise ModuleError(f"Module '{name}' has no {MANIFEST_FILE}.")
    with open(manifest_path, "r", encoding="utf-8") as f:
        return json.load(f)


def list_available_modules() -> list[dict]:
    """Return manifests for every module under optional_templates/."""
    root = _optional_templates_root()
    if not os.path.isdir(root):
        return []
    result = []
    for name in sorted(os.listdir(root)):
        src = os.path.join(root, name)
        if not os.path.isdir(src):
            continue
        try:
            manifest = load_manifest(name)
        except ModuleError:
            continue
        manifest.setdefault("name", name)
        result.append(manifest)
    return result


# ---------------------------------------------------------------------------
# Project-side registry
# ---------------------------------------------------------------------------

def _registry_path(target_dir: str) -> str:
    return os.path.join(target_dir, REGISTRY_DIR, REGISTRY_FILE)


def _load_registry(target_dir: str) -> dict:
    path = _registry_path(target_dir)
    if not os.path.isfile(path):
        return {"modules": {}}
    with open(path, "r", encoding="utf-8") as f:
        try:
            data = json.load(f)
        except json.JSONDecodeError:
            return {"modules": {}}
    data.setdefault("modules", {})
    return data


def _save_registry(target_dir: str, data: dict) -> None:
    os.makedirs(os.path.join(target_dir, REGISTRY_DIR), exist_ok=True)
    path = _registry_path(target_dir)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.write("\n")


def list_installed_modules(target_dir: str) -> list[str]:
    return sorted(_load_registry(target_dir)["modules"].keys())


def is_installed(name: str, target_dir: str) -> bool:
    return name in _load_registry(target_dir)["modules"]


# ---------------------------------------------------------------------------
# File operations
# ---------------------------------------------------------------------------

def _iter_module_files(name: str) -> list[str]:
    """Return module file paths relative to the module root (excluding manifest)."""
    src = _module_src(name)
    files: list[str] = []
    for root, _dirs, filenames in os.walk(src):
        for fn in filenames:
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, src)
            if rel == MANIFEST_FILE:
                continue
            files.append(rel.replace(os.sep, "/"))
    return sorted(files)


def _copy_files(name: str, target_dir: str) -> list[str]:
    """Copy all module files into target_dir. Returns the list of copied rel paths."""
    src_root = _module_src(name)
    copied: list[str] = []
    for rel in _iter_module_files(name):
        src = os.path.join(src_root, rel)
        dst = os.path.join(target_dir, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        copied.append(rel)
    return copied


# ---------------------------------------------------------------------------
# Requirements / env wiring
# ---------------------------------------------------------------------------

def _append_requirements(target_dir: str, packages: Iterable[str]) -> None:
    path = os.path.join(target_dir, "requirements.txt")
    if not os.path.isfile(path):
        return
    content, encoding = _read_text(path)
    existing = {
        line.strip().split("==")[0].split(">=")[0].split("<=")[0]
        for line in content.splitlines() if line.strip() and not line.startswith("#")
    }
    additions = [p for p in packages if p.split("==")[0].split(">=")[0] not in existing]
    if not additions:
        return
    if content and not content.endswith("\n"):
        content += "\n"
    content += "\n".join(additions) + "\n"
    _write_text(path, content, encoding)


def _remove_requirements(target_dir: str, packages: Iterable[str]) -> None:
    path = os.path.join(target_dir, "requirements.txt")
    if not os.path.isfile(path):
        return
    names = {p.split("==")[0].split(">=")[0] for p in packages}
    content, encoding = _read_text(path)
    lines = content.splitlines(keepends=True)
    keep = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            keep.append(line)
            continue
        pkg = stripped.split("==")[0].split(">=")[0].split("<=")[0]
        if pkg in names:
            continue
        keep.append(line)
    _write_text(path, "".join(keep), encoding)


def _append_env(target_dir: str, env_vars: dict) -> None:
    for env_filename in (".env", ".env.example"):
        env_path = os.path.join(target_dir, env_filename)
        if not os.path.isfile(env_path):
            continue
        content, encoding = _read_text(env_path)
        changed = False
        for key, value in env_vars.items():
            if f"{key}=" in content:
                continue
            if content and not content.endswith("\n"):
                content += "\n"
            content += f"{key}={value}\n"
            changed = True
        if changed:
            _write_text(env_path, content, encoding)


def _remove_env(target_dir: str, env_vars: dict) -> None:
    for env_filename in (".env", ".env.example"):
        env_path = os.path.join(target_dir, env_filename)
        if not os.path.isfile(env_path):
            continue
        content, encoding = _read_text(env_path)
        lines = content.splitlines(keepends=True)
        keys = set(env_vars.keys())
        keep = [line for line in lines if line.split("=", 1)[0].strip() not in keys]
        if len(keep) != len(lines):
            _write_text(env_path, "".join(keep), encoding)


# ---------------------------------------------------------------------------
# __init__.py wiring (routes / models / repos / services)
# ---------------------------------------------------------------------------

def _register_routes(target_dir: str, routes: list[dict]) -> None:
    init_path = os.path.join(target_dir, "app", "routes", "__init__.py")
    if not os.path.isfile(init_path):
        return
    content, encoding = _read_text(init_path)
    lines = content.splitlines()

    for entry in routes:
        module = entry["module"]
        var = entry["router_var"]
        import_line = f"from .{module} import router as {var}"
        if import_line in content:
            continue
        last_import_idx = -1
        for i, line in enumerate(lines):
            if line.startswith("from .") and "import router" in line:
                last_import_idx = i
        if last_import_idx >= 0:
            lines.insert(last_import_idx + 1, import_line)
        else:
            lines.insert(0, import_line)

    # Update the routers = [...] list.
    var_names = [r["router_var"] for r in routes]
    new_lines = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("routers = [") and stripped.endswith("]"):
            inside = stripped[len("routers = ["):-1].strip()
            items = [s.strip() for s in inside.split(",") if s.strip()]
            for var in var_names:
                if var not in items:
                    items.append(var)
            line = f"routers = [{', '.join(items)}]"
        new_lines.append(line)
    _write_text(init_path, "\n".join(new_lines) + "\n", encoding)


def _unregister_routes(target_dir: str, routes: list[dict]) -> None:
    init_path = os.path.join(target_dir, "app", "routes", "__init__.py")
    if not os.path.isfile(init_path):
        return
    content, encoding = _read_text(init_path)
    for entry in routes:
        module = entry["module"]
        var = entry["router_var"]
        import_line = f"from .{module} import router as {var}\n"
        content = content.replace(import_line, "")
        content = content.replace(f"{var}, ", "")
        content = content.replace(f", {var}", "")
        content = content.replace(var, "")
    _write_text(init_path, content, encoding)


def _register_init(init_path: str, imports: list[str], all_entries: list[str]) -> None:
    if not os.path.isfile(init_path):
        return
    content, encoding = _read_text(init_path)

    for imp in imports:
        if imp in content:
            continue
        if content and not content.endswith("\n"):
            content += "\n"
        all_idx = content.find("__all__")
        if all_idx >= 0:
            content = content[:all_idx] + imp + "\n" + content[all_idx:]
        else:
            content += imp + "\n"

    if "__all__" in content:
        match = re.search(r"__all__\s*=\s*\[([^\]]*)\]", content)
        if match:
            existing_raw = match.group(1)
            existing_items = [s.strip().strip('"').strip("'") for s in existing_raw.split(",") if s.strip()]
            for entry in all_entries:
                if entry not in existing_items:
                    existing_items.append(entry)
            new_all = ", ".join(f'"{e}"' for e in existing_items)
            content = content[: match.start()] + f"__all__ = [{new_all}]" + content[match.end():]

    _write_text(init_path, content, encoding)


def _unregister_init(init_path: str, imports: list[str], all_entries: list[str]) -> None:
    if not os.path.isfile(init_path):
        return
    content, encoding = _read_text(init_path)

    for imp in imports:
        content = content.replace(imp + "\n", "")
        content = content.replace(imp, "")

    if "__all__" in content:
        match = re.search(r"__all__\s*=\s*\[([^\]]*)\]", content)
        if match:
            existing_raw = match.group(1)
            existing_items = [s.strip().strip('"').strip("'") for s in existing_raw.split(",") if s.strip()]
            remaining = [e for e in existing_items if e not in all_entries]
            new_all = ", ".join(f'"{e}"' for e in remaining)
            content = content[: match.start()] + f"__all__ = [{new_all}]" + content[match.end():]

    _write_text(init_path, content, encoding)


def _register_modeloid(target_dir: str, kind: str, entries: list[dict]) -> None:
    """kind: 'models' | 'repositories' | 'services'."""
    if not entries:
        return
    init_path = os.path.join(target_dir, "app", kind, "__init__.py")
    imports = [f"from .{e['module']} import {e['class']}" for e in entries]
    classes = [e["class"] for e in entries]
    _register_init(init_path, imports, classes)


def _unregister_modeloid(target_dir: str, kind: str, entries: list[dict]) -> None:
    if not entries:
        return
    init_path = os.path.join(target_dir, "app", kind, "__init__.py")
    imports = [f"from .{e['module']} import {e['class']}" for e in entries]
    classes = [e["class"] for e in entries]
    _unregister_init(init_path, imports, classes)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def install_module(name: str, target_dir: str, *, force: bool = False) -> dict:
    """Install module `name` into `target_dir`. Returns the loaded manifest."""
    if not os.path.isdir(_module_src(name)):
        raise ModuleError(f"Unknown module '{name}'.")
    manifest = load_manifest(name)

    if is_installed(name, target_dir) and not force:
        raise ModuleError(f"Module '{name}' is already installed.")

    copied = _copy_files(name, target_dir)
    _append_requirements(target_dir, manifest.get("requirements", []))
    _append_env(target_dir, manifest.get("env_vars", {}))
    _register_routes(target_dir, manifest.get("routes", []))
    _register_modeloid(target_dir, "models", manifest.get("models", []))
    _register_modeloid(target_dir, "repositories", manifest.get("repositories", []))
    _register_modeloid(target_dir, "services", manifest.get("services", []))

    registry = _load_registry(target_dir)
    registry["modules"][name] = {
        "version": manifest.get("version", "0.0.0"),
        "files": copied,
    }
    _save_registry(target_dir, registry)
    return manifest


def uninstall_module(name: str, target_dir: str) -> dict:
    """Uninstall module `name` from `target_dir`. Returns the loaded manifest."""
    registry = _load_registry(target_dir)
    if name not in registry["modules"]:
        raise ModuleError(f"Module '{name}' is not installed in this project.")

    try:
        manifest = load_manifest(name)
    except ModuleError:
        manifest = {"name": name}

    tracked_files = registry["modules"][name].get("files", [])

    _unregister_routes(target_dir, manifest.get("routes", []))
    _unregister_modeloid(target_dir, "models", manifest.get("models", []))
    _unregister_modeloid(target_dir, "repositories", manifest.get("repositories", []))
    _unregister_modeloid(target_dir, "services", manifest.get("services", []))
    _remove_requirements(target_dir, manifest.get("requirements", []))
    _remove_env(target_dir, manifest.get("env_vars", {}))

    # Delete tracked files + prune empty parent dirs.
    for rel in tracked_files:
        path = os.path.join(target_dir, rel)
        if os.path.isfile(path):
            os.remove(path)
        parent = os.path.dirname(path)
        while parent and os.path.isdir(parent) and parent.startswith(target_dir):
            try:
                if not os.listdir(parent):
                    os.rmdir(parent)
                    parent = os.path.dirname(parent)
                else:
                    break
            except OSError:
                break

    del registry["modules"][name]
    _save_registry(target_dir, registry)
    return manifest
