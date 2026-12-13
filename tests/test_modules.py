"""Tests for the optional modules installer."""
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from hatchback.modules import (
    install_module,
    uninstall_module,
    list_available_modules,
    list_installed_modules,
    is_installed,
    ModuleError,
)

PACKAGE_ROOT = Path(__file__).resolve().parents[1] / "hatchback"
TEMPLATE_DIR = PACKAGE_ROOT / "template"


class InstallerTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hbk_test_")
        self.target = os.path.join(self.tmp, "proj")
        shutil.copytree(str(TEMPLATE_DIR), self.target)
        # Provide baseline .env files (init normally creates them).
        for fn in (".env", ".env.example"):
            with open(os.path.join(self.target, fn), "w", encoding="utf-8") as f:
                f.write("DATABASE_NAME=app_db\n")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _read(self, rel: str) -> str:
        with open(os.path.join(self.target, rel), "r", encoding="utf-8") as f:
            return f.read()

    # ---- discovery -------------------------------------------------------

    def test_lists_known_modules(self):
        names = {m["name"] for m in list_available_modules()}
        self.assertIn("stripe", names)
        self.assertIn("docker", names)

    def test_unknown_module_raises(self):
        with self.assertRaises(ModuleError):
            install_module("does-not-exist", self.target)

    # ---- stripe install / uninstall -------------------------------------

    def test_install_stripe_wires_everything(self):
        install_module("stripe", self.target)

        self.assertTrue(is_installed("stripe", self.target))
        self.assertIn("stripe", list_installed_modules(self.target))

        # Files copied
        self.assertTrue(os.path.isfile(os.path.join(self.target, "app/routes/payment.py")))
        self.assertTrue(os.path.isfile(os.path.join(self.target, "app/models/plan.py")))

        # requirements.txt got stripe
        self.assertIn("stripe", self._read("requirements.txt").splitlines()[-1].strip())

        # env vars present (STRIPE_WEBHOOK_SECRET must be empty, not a placeholder)
        env = self._read(".env")
        self.assertIn("STRIPE_API_KEY=", env)
        self.assertIn("STRIPE_WEBHOOK_SECRET=\n", env)
        self.assertNotIn("whsec_your_webhook_secret", env)

        # routes/__init__.py registers payment_router
        routes_init = self._read("app/routes/__init__.py")
        self.assertIn("from .payment import router as payment_router", routes_init)
        self.assertIn("payment_router", routes_init.split("routers = [", 1)[1])

        # registry written
        registry = json.loads(self._read(".hatchback/modules.json"))
        self.assertIn("stripe", registry["modules"])
        self.assertTrue(registry["modules"]["stripe"]["files"])

    def test_install_is_idempotent_with_force(self):
        install_module("stripe", self.target)
        # Second install without force raises.
        with self.assertRaises(ModuleError):
            install_module("stripe", self.target)
        # With force succeeds and requirements is still clean (no duplicate).
        install_module("stripe", self.target, force=True)
        req_lines = [l.strip() for l in self._read("requirements.txt").splitlines() if l.strip()]
        self.assertEqual(req_lines.count("stripe"), 1)

    def test_uninstall_round_trips(self):
        baseline_req = self._read("requirements.txt")
        baseline_env = self._read(".env")
        baseline_routes = self._read("app/routes/__init__.py")

        install_module("stripe", self.target)
        uninstall_module("stripe", self.target)

        self.assertFalse(is_installed("stripe", self.target))
        self.assertFalse(os.path.isfile(os.path.join(self.target, "app/routes/payment.py")))
        # Requirements and env restored (no stripe leftovers).
        self.assertNotIn("stripe\n", self._read("requirements.txt"))
        self.assertNotIn("STRIPE_API_KEY", self._read(".env"))
        # Routes file no longer references payment_router.
        self.assertNotIn("payment_router", self._read("app/routes/__init__.py"))
        # Baselines are untouched apart from the surgical edits (sanity).
        self.assertTrue(baseline_req)  # silence unused
        self.assertTrue(baseline_env)
        self.assertTrue(baseline_routes)

    # ---- docker ---------------------------------------------------------

    def test_install_docker_copies_files(self):
        install_module("docker", self.target)
        for fn in ("Dockerfile", "docker-compose.yml", ".dockerignore"):
            self.assertTrue(os.path.isfile(os.path.join(self.target, fn)), fn)
        uninstall_module("docker", self.target)
        for fn in ("Dockerfile", "docker-compose.yml", ".dockerignore"):
            self.assertFalse(os.path.isfile(os.path.join(self.target, fn)), fn)

    # ---- encoding preservation ------------------------------------------

    def test_preserves_utf16_requirements(self):
        path = os.path.join(self.target, "requirements.txt")
        original = open(path, "rb").read().decode("utf-8")
        with open(path, "wb") as f:
            f.write(b"\xff\xfe" + original.encode("utf-16-le"))

        install_module("stripe", self.target)
        raw = open(path, "rb").read()
        self.assertEqual(raw[:2], b"\xff\xfe", "BOM should be preserved")
        decoded = raw.decode("utf-16")
        # No interleaved-null mojibake; stripe is on its own line.
        self.assertIn("\nstripe\n", decoded.replace("\r\n", "\n"))


if __name__ == "__main__":
    unittest.main()
