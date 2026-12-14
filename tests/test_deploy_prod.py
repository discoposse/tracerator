"""deploy-prod.sh overlay selection and data preservation, without SSH."""

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "deploy-prod.sh"


class DeployProdScriptTests(unittest.TestCase):
    def _bash(self, script, **env):
        base = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": os.environ.get("HOME", "/tmp"),
        }
        base.update(env)
        return subprocess.run(
            ["bash", "-c", script],
            cwd=ROOT,
            env=base,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_script_syntax_and_help(self):
        syntax = subprocess.run(
            ["bash", "-n", str(SCRIPT)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(syntax.returncode, 0, syntax.stderr)
        mode = SCRIPT.stat().st_mode
        self.assertTrue(mode & stat.S_IXUSR)
        help_proc = self._bash(f"bash {SCRIPT} --help")
        self.assertEqual(help_proc.returncode, 0, help_proc.stderr)
        self.assertIn("DEPLOY_COMPOSE_OVERLAY", help_proc.stdout)
        self.assertIn("--clear-data", help_proc.stdout)
        self.assertIn("/opt/tracerator-host", help_proc.stdout)

    def test_clear_data_cannot_bootstrap(self):
        proc = self._bash(f"bash {SCRIPT} --clear-data --bootstrap")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("--clear-data cannot be combined with --bootstrap", proc.stderr)

    def test_explicit_overlay_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            overlay = Path(tmp) / "docker-compose.overlay.yml"
            overlay.write_text("services: {}\n", encoding="utf-8")
            host = Path(tmp) / "empty-host"
            proc = self._bash(
                "source scripts/deploy-prod.sh; resolve_compose_overlay",
                DEPLOY_COMPOSE_OVERLAY=str(overlay),
                DEPLOY_HOST_DIR=str(host),
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), str(overlay))

    def test_missing_explicit_overlay_fails(self):
        proc = self._bash(
            "source scripts/deploy-prod.sh; resolve_compose_overlay",
            DEPLOY_COMPOSE_OVERLAY="/opt/tracerator-host/missing-overlay.yml",
            DEPLOY_HOST_DIR="/opt/tracerator-host-does-not-exist",
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("not a file", proc.stderr)

    def test_autodetect_single_overlay(self):
        with tempfile.TemporaryDirectory() as tmp:
            host = Path(tmp) / "tracerator-host"
            host.mkdir()
            overlay = host / "docker-compose.site.yml"
            overlay.write_text("services: {}\n", encoding="utf-8")
            (host / "notes.txt").write_text("ignore", encoding="utf-8")
            proc = self._bash(
                textwrap.dedent(
                    """
                    source scripts/deploy-prod.sh
                    if ! overlay="$(resolve_compose_overlay)"; then
                      exit 1
                    fi
                    compose_file_args "$overlay"
                    """
                ),
                DEPLOY_HOST_DIR=str(host),
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            proc.stdout.splitlines(),
            ["-f", "docker-compose.prod.yml", "-f", str(overlay)],
        )

    def test_autodetect_multiple_overlays_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            host = Path(tmp) / "tracerator-host"
            host.mkdir()
            (host / "docker-compose.a.yml").write_text("services: {}\n", encoding="utf-8")
            (host / "docker-compose.b.yml").write_text("services: {}\n", encoding="utf-8")
            proc = self._bash(
                "source scripts/deploy-prod.sh; resolve_compose_overlay",
                DEPLOY_HOST_DIR=str(host),
            )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("Set DEPLOY_COMPOSE_OVERLAY", proc.stderr)

    def test_missing_host_dir_means_prod_file_only(self):
        proc = self._bash(
            textwrap.dedent(
                """
                source scripts/deploy-prod.sh
                overlay="$(resolve_compose_overlay)"
                compose_file_args "$overlay"
                """
            ),
            DEPLOY_HOST_DIR="/opt/tracerator-host-does-not-exist",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.splitlines(), ["-f", "docker-compose.prod.yml"])

    def test_prune_keeps_env_and_data_unless_clear_requested(self):
        with tempfile.TemporaryDirectory() as tmp:
            deploy = Path(tmp) / "app"
            deploy.mkdir()
            (deploy / ".env").write_text("HF_TOKEN=local\n", encoding="utf-8")
            (deploy / "artifacts").mkdir()
            (deploy / "artifacts" / "tracerator.db").write_text("db", encoding="utf-8")
            (deploy / "data").mkdir()
            (deploy / "data" / "blob").write_text("blob", encoding="utf-8")
            (deploy / "tracerator-cache").mkdir()
            (deploy / "tracerator-cache" / "keep").write_text("k", encoding="utf-8")
            (deploy / "app.py").write_text("print(1)\n", encoding="utf-8")
            (deploy / ".deployed-revision").write_text("old\n", encoding="utf-8")
            outside = Path(tmp) / "outside.txt"
            outside.write_text("stay", encoding="utf-8")
            proc = self._bash(
                textwrap.dedent(
                    f"""
                    source scripts/deploy-prod.sh
                    prune_deploy_tree {deploy} 0
                    """
                ),
                DEPLOY_DATA_DIR="/var/lib/tracerator-cache",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual((deploy / ".env").read_text(encoding="utf-8"), "HF_TOKEN=local\n")
            self.assertTrue((deploy / "artifacts" / "tracerator.db").is_file())
            self.assertTrue((deploy / "data" / "blob").is_file())
            self.assertTrue((deploy / "tracerator-cache" / "keep").is_file())
            self.assertFalse((deploy / "app.py").exists())
            self.assertFalse((deploy / ".deployed-revision").exists())
            self.assertEqual(outside.read_text(encoding="utf-8"), "stay")

            proc = self._bash(
                textwrap.dedent(
                    f"""
                    source scripts/deploy-prod.sh
                    prune_deploy_tree {deploy} 1
                    """
                ),
                DEPLOY_DATA_DIR="/var/lib/tracerator-cache",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue((deploy / ".env").is_file())
            self.assertFalse((deploy / "artifacts").exists())
            self.assertFalse((deploy / "data").exists())
            self.assertFalse((deploy / "tracerator-cache").exists())
            self.assertEqual(outside.read_text(encoding="utf-8"), "stay")

    def test_post_receive_hook_uses_overlay_and_keeps_volumes(self):
        with tempfile.TemporaryDirectory() as tmp:
            hook = Path(tmp) / "post-receive"
            proc = self._bash(
                textwrap.dedent(
                    f"""
                    source scripts/deploy-prod.sh
                    render_post_receive_hook > {hook}
                    bash -n {hook}
                    """
                ),
                DEPLOY_DIR="/opt/tracerator",
                DEPLOY_BARE="/opt/tracerator.git",
                DEPLOY_HOST_DIR="/opt/tracerator-host",
                DEPLOY_COMPOSE_OVERLAY="/opt/tracerator-host/docker-compose.overlay.yml",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            text = hook.read_text(encoding="utf-8")
        self.assertIn("resolve_compose_overlay", text)
        self.assertIn("docker-compose.prod.yml", text)
        self.assertIn("/opt/tracerator-host/docker-compose.overlay.yml", text)
        self.assertIn("http://127.0.0.1:8008/", text)
        self.assertNotIn("down -v", text)

    def test_relative_overlay_path_is_rejected(self):
        proc = self._bash(
            "source scripts/deploy-prod.sh; assert_safe_path DEPLOY_COMPOSE_OVERLAY 'docker-compose.overlay.yml'"
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("absolute path", proc.stderr)

    def test_prod_compose_persists_artifacts_volume(self):
        text = (ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")
        self.assertIn("tracerator-data:/app/artifacts", text)
        self.assertIn("TRACERATOR_ADMIN_TOKEN:", text)
        self.assertIn('"${TRACERATOR_PUBLISH_PORT:-8008}:8008"', text)


if __name__ == "__main__":
    unittest.main()
