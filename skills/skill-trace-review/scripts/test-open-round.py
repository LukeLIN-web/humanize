#!/usr/bin/env python3
"""Offline tests for which round open_round.py opens a card for, on run directories made here.

Run:  python3 skills/skill-trace-review/scripts/test-open-round.py   (exit 0 = all pass)
"""
import datetime
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("open_round", os.path.join(HERE, "open_round.py"))
open_round = importlib.util.module_from_spec(spec)
spec.loader.exec_module(open_round)


class DueRound(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        (self.state / "cron.log").touch()

    def round(self, day: str, *files: str):
        (self.state / day).mkdir()
        for f in files:
            (self.state / day / f).touch()

    def due(self, today: str) -> str | None:
        return open_round.due_round(str(self.state), datetime.date.fromisoformat(today))[0]

    def test_a_new_round_seven_days_after_the_last_finished_one(self):
        self.assertEqual(self.due("2026-12-20"), "2026-12-20")  # none yet
        self.round("2026-12-21", "card.json", "report.md")
        self.assertIsNone(self.due("2026-12-27"))
        self.assertEqual(self.due("2026-12-28"), "2026-12-28")

    def test_a_cut_off_round_goes_on_the_next_day(self):
        self.round("2026-12-07", "card.json", "report.md")
        self.round("2026-12-14", "card.json")
        self.assertEqual(self.due("2026-12-15"), "2026-12-14")
        (self.state / "2026-12-14" / "report.md").touch()
        self.assertIsNone(self.due("2026-12-16"))

    def test_an_unfinished_round_before_a_finished_one_is_left(self):
        self.round("2026-12-14", "card.json")
        self.round("2026-12-21", "card.json", "report.md")
        self.assertIsNone(self.due("2026-12-22"))

    def test_a_round_started_by_hand_is_at_work_while_files_come_in(self):
        self.round("2026-12-21", "skills.tsv")
        self.assertIsNone(self.due("2026-12-22"))
        os.utime(self.state / "2026-12-21", (0, 0))
        self.assertEqual(self.due("2026-12-22"), "2026-12-21")


if __name__ == "__main__":
    unittest.main()
