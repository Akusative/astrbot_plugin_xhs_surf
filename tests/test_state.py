from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from state import SurfStateStore


class StateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "state.json"
        self.store = SurfStateStore(self.path)
        self.umo = "p:PrivateMessage:1"

    def tearDown(self):
        self.temp.cleanup()

    def test_schedule_claim_finish_and_reload(self):
        self.store.ensure_day(self.umo, "2026-08-20", [100.0, 200.0])
        claimed = self.store.claim_due_slot(self.umo, 105.0, grace_seconds=10)
        self.assertEqual(100.0, claimed)
        self.store.finish_slot(self.umo, claimed, "skip")
        self.assertEqual((1, 0), self.store.counts(self.umo))
        self.assertEqual(200.0, self.store.next_slot(self.umo))
        self.assertEqual((1, 0), SurfStateStore(self.path).counts(self.umo))

    def test_expired_slot_is_not_replayed(self):
        self.store.ensure_day(self.umo, "2026-08-20", [100.0])
        self.assertIsNone(self.store.claim_due_slot(self.umo, 1000.0, grace_seconds=10))
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual("missed", data["targets"][self.umo]["day"]["slots"][0]["status"])

    def test_delivery_counts_and_deduplicates(self):
        self.store.ensure_day(self.umo, "2026-08-20", [])
        item = {"id": "n1", "url": "https://www.xiaohongshu.com/explore/n1", "title": "一条"}
        self.store.record_delivery(
            self.umo,
            item,
            {"core_summary": "重点"},
            "分享文字",
            history_written=True,
        )
        self.assertEqual((0, 1), self.store.counts(self.umo))
        self.assertIn("n1", self.store.seen_keys(self.umo))
        self.assertEqual("一条", self.store.recent_shares(self.umo, 1)[0]["title"])

    def test_corrupt_state_fails_closed(self):
        self.path.write_text("not json", encoding="utf-8")
        broken = SurfStateStore(self.path)
        self.assertFalse(broken.healthy)
        with self.assertRaises(Exception):
            broken.save()

    def test_seen_retention_expires_old_entries(self):
        self.store.target(self.umo)["seen"] = [
            {"id": "old", "url": "https://x/old", "ts": 1},
            {"id": "new", "url": "https://x/new", "ts": 9_999_999_999},
        ]
        self.assertNotIn("old", self.store.seen_keys(self.umo, retention_days=1))
        self.assertIn("new", self.store.seen_keys(self.umo, retention_days=1))
        self.assertIn("old", self.store.seen_keys(self.umo, retention_days=0))


if __name__ == "__main__":
    unittest.main()
