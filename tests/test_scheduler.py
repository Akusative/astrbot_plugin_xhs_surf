from __future__ import annotations

import datetime as dt
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import scheduler


class SchedulerTests(unittest.TestCase):
    def test_parse_and_window(self):
        self.assertEqual((9, 5), scheduler.parse_hhmm("09:05"))
        self.assertTrue(scheduler.in_window(dt.datetime(2026, 8, 20, 12), "09:00", "23:00"))
        self.assertFalse(scheduler.in_window(dt.datetime(2026, 8, 20, 8), "09:00", "23:00"))

    def test_cross_midnight(self):
        self.assertTrue(scheduler.in_window(dt.datetime(2026, 8, 21, 1), "22:00", "02:00"))
        self.assertFalse(scheduler.in_window(dt.datetime(2026, 8, 21, 3), "22:00", "02:00"))
        self.assertEqual(
            dt.date(2026, 8, 20),
            scheduler.service_day(dt.datetime(2026, 8, 21, 1), "22:00", "02:00"),
        )

    def test_equal_means_all_day_and_slots_are_stable(self):
        day = dt.date(2026, 8, 20)
        first = scheduler.build_daily_slots("p:PrivateMessage:1", day, "00:00", "00:00", 4)
        second = scheduler.build_daily_slots("p:PrivateMessage:1", day, "00:00", "00:00", 4)
        self.assertEqual(first, second)
        self.assertEqual(4, len(first))
        begin, finish = scheduler.window_bounds(day, "00:00", "00:00")
        self.assertTrue(all(begin.timestamp() <= value < finish.timestamp() for value in first))

    def test_invalid_time(self):
        with self.assertRaises(ValueError):
            scheduler.parse_hhmm("25:00")


if __name__ == "__main__":
    unittest.main()
