"""Operator clear: anonymous callers are refused, a token wipes stored runs."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import storage
from app import app

ROOT = Path(__file__).resolve().parents[1]


class ClearRunsTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        root = Path(self._tmpdir.name)
        self.db = root / "tracerator.db"
        self.runs = root / "runs"
        self.aiperf = root / "aiperf"
        self.keep = root / "keep.txt"
        self.keep.write_text("leave me", encoding="utf-8")
        self._env = patch.dict(
            os.environ,
            {
                "TRACERATOR_DB": str(self.db),
                "TRACERATOR_RUNS_ROOT": str(self.runs),
                "TRACERATOR_AIPERF_ARTIFACT_ROOT": str(self.aiperf),
                "TRACERATOR_RUN_RETENTION_SECONDS": "0",
            },
        )
        self._env.start()
        self.addCleanup(self._env.stop)
        os.environ.pop("TRACERATOR_ADMIN_TOKEN", None)
        storage.init_db(self.db)
        self.client = app.test_client()

    def _seed(self, name="Pile"):
        run = storage.create_run(
            name=name,
            source="conversation",
            db_path=self.db,
            runs_root=self.runs,
        )
        storage.write_trace_jsonl(
            run["id"],
            [{"timestamp": 1, "input_length": 512, "output_length": 8, "hash_ids": [1]}],
            runs_root=self.runs,
        )
        derived = self.aiperf / "20260101-000000-trace"
        derived.mkdir(parents=True)
        (derived / "analysis.json").write_text("{}", encoding="utf-8")
        return run

    def test_clear_disabled_when_token_unset(self):
        run = self._seed()
        response = self.client.post("/admin/clear")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.get_json()["error"], "admin clear is disabled")
        self.assertIsNotNone(storage.get_run(run["id"], db_path=self.db))
        self.assertTrue((self.runs / run["id"]).is_dir())
        self.assertTrue((self.aiperf / "20260101-000000-trace").is_dir())

    def test_clear_rejects_wrong_or_missing_token(self):
        run = self._seed()
        os.environ["TRACERATOR_ADMIN_TOKEN"] = "correct-token"
        missing = self.client.post("/admin/clear")
        self.assertEqual(missing.status_code, 401)
        self.assertEqual(missing.get_json()["error"], "unauthorized")
        wrong = self.client.post(
            "/admin/clear",
            headers={"Authorization": "Bearer wrong-token"},
        )
        self.assertEqual(wrong.status_code, 401)
        query = self.client.post("/admin/clear?token=correct-token")
        self.assertEqual(query.status_code, 401)
        browser = self.client.get("/admin/clear")
        self.assertEqual(browser.status_code, 404)
        self.assertIsNotNone(storage.get_run(run["id"], db_path=self.db))
        self.assertTrue((self.runs / run["id"] / "trace.jsonl").is_file())
        self.assertTrue(self.keep.is_file())

    def test_clear_with_token_removes_runs_and_derived_artifacts(self):
        run = self._seed()
        cache = Path(self._tmpdir.name) / "cache" / "builtin-trace-cards.json"
        cache.parent.mkdir()
        cache.write_text('{"version":1,"cards":[]}', encoding="utf-8")
        os.environ["TRACERATOR_ADMIN_TOKEN"] = "correct-token"
        response = self.client.post(
            "/admin/clear",
            headers={"Authorization": "Bearer correct-token"},
        )
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["runs_deleted"], 1)
        self.assertGreaterEqual(body["run_dirs_removed"], 1)
        self.assertGreaterEqual(body["derived_dirs_removed"], 1)
        self.assertIsNone(storage.get_run(run["id"], db_path=self.db))
        self.assertFalse((self.runs / run["id"]).exists())
        self.assertEqual(list(self.aiperf.iterdir()), [])
        self.assertEqual(storage.list_runs(query="Pile", db_path=self.db), [])
        self.assertTrue(self.db.is_file())
        self.assertTrue(self.keep.is_file())
        self.assertEqual(cache.read_text(encoding="utf-8"), '{"version":1,"cards":[]}')

        listed = self.client.get("/runs")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.get_json()["runs"], [])

        again = self.client.post(
            "/admin/clear",
            headers={"X-Tracerator-Admin-Token": "correct-token"},
        )
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.get_json()["runs_deleted"], 0)

    def test_clear_refuses_unsafe_or_database_directories(self):
        with self.assertRaises(ValueError):
            storage._assert_safe_clear_dir(Path("/"))
        with self.assertRaises(ValueError):
            storage._assert_safe_clear_dir(Path("/tmp"))
        nested = Path(self._tmpdir.name) / "combined"
        nested.mkdir()
        database = nested / "tracerator.db"
        storage.init_db(database)
        run = storage.create_run(name="Nested", db_path=database, runs_root=nested)
        marker = nested / "marker.txt"
        marker.write_text("keep", encoding="utf-8")
        with self.assertRaises(ValueError):
            storage.clear_stored_runs(
                db_path=database,
                runs_root=nested,
                aiperf_root=self.aiperf,
            )
        self.assertTrue(marker.is_file())
        self.assertTrue(database.is_file())
        self.assertIsNotNone(storage.get_run(run["id"], db_path=database))

    def test_run_list_stays_public(self):
        self._seed(name="Visible")
        os.environ["TRACERATOR_ADMIN_TOKEN"] = "correct-token"
        response = self.client.get("/runs")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["runs"][0]["name"], "Visible")

    def test_retention_on_list_drops_old_runs_only(self):
        old = self._seed(name="Old")
        young = storage.create_run(name="Young", db_path=self.db, runs_root=self.runs)
        with sqlite3.connect(self.db) as conn:
            conn.execute(
                "UPDATE runs SET created_at = ? WHERE id = ?",
                (1000, old["id"]),
            )
        stale = self.aiperf / "stale"
        stale.mkdir()
        os.utime(stale, (1, 1))
        fresh = self.aiperf / "fresh"
        fresh.mkdir()

        os.environ["TRACERATOR_RUN_RETENTION_SECONDS"] = "60"
        response = self.client.get("/runs")
        self.assertEqual(response.status_code, 200)
        names = [row["name"] for row in response.get_json()["runs"]]
        self.assertEqual(names, ["Young"])
        self.assertFalse((self.runs / old["id"]).exists())
        self.assertTrue((self.runs / young["id"]).is_dir())
        self.assertFalse(stale.exists())
        self.assertTrue(fresh.is_dir())

    def _cli(self, *args, extra_env=None):
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": os.environ.get("HOME", "/tmp"),
            "TRACERATOR_DB": str(self.db),
            "TRACERATOR_RUNS_ROOT": str(self.runs),
            "TRACERATOR_AIPERF_ARTIFACT_ROOT": str(self.aiperf),
            "TRACERATOR_RUN_RETENTION_SECONDS": os.environ.get(
                "TRACERATOR_RUN_RETENTION_SECONDS", "0"
            ),
        }
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "clear-runs.py"), *args],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_cli_dry_run_keeps_runs(self):
        run = self._seed()
        proc = self._cli("--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["dry_run"])
        self.assertEqual(payload["runs_deleted"], 1)
        self.assertIsNotNone(storage.get_run(run["id"], db_path=self.db))

    def test_cli_clears_without_admin_token(self):
        run = self._seed()
        self.assertNotIn("TRACERATOR_ADMIN_TOKEN", os.environ)
        proc = self._cli()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["runs_deleted"], 1)
        self.assertFalse(payload["dry_run"])
        self.assertIsNone(storage.get_run(run["id"], db_path=self.db))
        self.assertFalse((self.runs / run["id"]).exists())
        self.assertEqual(list(self.aiperf.iterdir()), [])

    def test_cli_expire_refuses_when_retention_disabled(self):
        run = self._seed()
        proc = self._cli("--expire")
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertIn("Retention is disabled", proc.stderr)
        self.assertIsNotNone(storage.get_run(run["id"], db_path=self.db))


if __name__ == "__main__":
    unittest.main()
