from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from src import mof_schedule_guard as G


ROOT = Path(__file__).resolve().parent.parent


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class TestMofScheduleGuard(unittest.TestCase):
    def test_fresh_mof_heartbeat_skips_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write(
                root / "data/heartbeat/2026-12.csv",
                "checked_at,source,status,content_hash,source_updated,record_count,raw_path\n"
                "2026-12-03T01:00:00Z,mof,unchanged,abc,令和8年11月20日,15245,\n"
                "2026-12-03T02:30:00Z,ofac_sdn,unchanged,def,date,90258,\n",
            )
            now = datetime(2026, 12, 3, 4, 0, 0, tzinfo=timezone.utc)
            res = G.evaluate(root, now=now)
            self.assertFalse(res["due"])
            self.assertEqual(res["reason"], "fresh_heartbeat")
            self.assertEqual(res["last_checked_at"], "2026-12-03T01:00:00Z")
            self.assertEqual(res["age_minutes"], 180.0)

    def test_stale_mof_heartbeat_triggers_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write(
                root / "data/heartbeat/2026-12.csv",
                "checked_at,source,status,content_hash,source_updated,record_count,raw_path\n"
                "2026-12-02T03:38:44Z,mof,unchanged,abc,令和8年11月20日,15245,\n",
            )
            now = datetime(2026, 12, 2, 8, 8, 44, tzinfo=timezone.utc)
            res = G.evaluate(root, now=now)
            self.assertTrue(res["due"])
            self.assertEqual(res["reason"], "stale_heartbeat")
            self.assertEqual(res["age_minutes"], 270.0)

    def test_falls_back_to_previous_month_heartbeat_when_current_month_has_only_ofac(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write(
                root / "data/heartbeat/2026-11.csv",
                "checked_at,source,status,content_hash,source_updated,record_count,raw_path\n"
                "2026-11-30T23:00:00Z,mof,unchanged,abc,令和8年11月20日,15245,\n",
            )
            _write(
                root / "data/heartbeat/2026-12.csv",
                "checked_at,source,status,content_hash,source_updated,record_count,raw_path\n"
                "2026-12-01T00:30:00Z,ofac_sdn,unchanged,def,date,90258,\n",
            )
            now = datetime(2026, 12, 1, 1, 0, 0, tzinfo=timezone.utc)
            res = G.evaluate(root, now=now)
            self.assertFalse(res["due"])
            self.assertEqual(res["last_checked_at"], "2026-11-30T23:00:00Z")
            self.assertEqual(res["age_minutes"], 120.0)

    def test_recent_failure_evidence_rate_limits_retries(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write(
                root / "data/heartbeat/2026-12.csv",
                "checked_at,source,status,content_hash,source_updated,record_count,raw_path\n"
                "2026-12-02T00:00:00Z,mof,unchanged,abc,令和8年11月20日,15245,\n",
            )
            _write(
                root / "data/monitoring/mof_failure.json",
                json.dumps({"outcome": "failure", "source": "mof", "finished_at": "2026-12-03T02:00:00Z"}),
            )
            fresh_now = datetime(2026, 12, 3, 4, 0, 0, tzinfo=timezone.utc)
            res_fresh = G.evaluate(root, now=fresh_now)
            self.assertFalse(res_fresh["due"])
            self.assertEqual(res_fresh["reason"], "fresh_failure")

            stale_now = datetime(2026, 12, 3, 6, 30, 0, tzinfo=timezone.utc)
            res_stale = G.evaluate(root, now=stale_now)
            self.assertTrue(res_stale["due"])
            self.assertEqual(res_stale["reason"], "stale_failure")

    def test_missing_or_corrupt_files_fail_safe_due(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write(root / "data/monitoring/mof_failure.json", "{not-json")
            res = G.evaluate(root, now=datetime(2026, 12, 3, 4, 0, 0, tzinfo=timezone.utc))
            self.assertTrue(res["due"])
            self.assertEqual(res["reason"], "no_valid_mof_check_recorded")
            self.assertIsNone(res["age_minutes"])

    def test_future_timestamp_cannot_suppress_due_check(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write(
                root / "data/heartbeat/2026-12.csv",
                "checked_at,source,status,content_hash,source_updated,record_count,raw_path\n"
                "2026-12-02T00:00:00Z,mof,unchanged,abc,令和8年11月20日,15245,\n"
                "2026-12-04T00:00:00Z,mof,unchanged,abc,令和8年11月20日,15245,\n",
            )
            now = datetime(2026, 12, 3, 4, 0, 0, tzinfo=timezone.utc)
            res = G.evaluate(root, now=now)
            self.assertTrue(res["due"])
            self.assertEqual(res["last_checked_at"], "2026-12-02T00:00:00Z")

    def test_rejects_naive_now_and_non_positive_threshold(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with self.assertRaises(ValueError):
                G.evaluate(root, now=datetime(2026, 12, 3, 4, 0, 0))
            with self.assertRaises(ValueError):
                G.evaluate(root, max_age_minutes=0, now=datetime(2026, 12, 3, 4, 0, 0, tzinfo=timezone.utc))

    def test_cli_writes_github_output(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            gh_out = root / "gh_output.txt"
            _write(
                root / "data/heartbeat/2026-12.csv",
                "checked_at,source,status,content_hash,source_updated,record_count,raw_path\n"
                "2020-01-01T00:00:00Z,mof,unchanged,abc,令和2年1月1日,100,\n",
            )
            with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(gh_out)}):
                rc = G.main(["--root", str(root), "--write-github-output"])
            self.assertEqual(rc, 0)
            output = gh_out.read_text(encoding="utf-8")
            self.assertIn("due=true\n", output)
            self.assertIn("last_checked_at=2020-01-01T00:00:00Z\n", output)

    def test_watch_jp_workflow_wires_lock_free_fallback_guard(self):
        text = (ROOT / ".github/workflows/watch-jp.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_run:", text)
        self.assertIn("workflows: [watch-ofac]", text)
        self.assertIn("permissions:\n  contents: read", text)
        self.assertIn("  check_due:", text)
        self.assertIn("  watch:", text)
        self.assertIn("    needs: check_due", text)
        self.assertIn("    if: needs.check_due.outputs.due == 'true'", text)
        self.assertIn("    permissions:\n      contents: write", text)
        self.assertIn(
            "    concurrency:\n"
            "      group: sanctions-watch-commit\n"
            "      cancel-in-progress: false\n"
            "      queue: max",
            text,
        )
        self.assertEqual(text.count("python3 -m src.mof_schedule_guard --write-github-output"), 2)
        self.assertIn("sources: mof", text)


if __name__ == "__main__":
    unittest.main()
