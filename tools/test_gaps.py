"""Tests for the days not kept (history.py gaps and gap-notes).

Standard library only. Run with: python3 -I tools/test_gaps.py
"""

from __future__ import annotations

import gzip
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location("history", Path(__file__).resolve().parent / "history.py")
assert _spec and _spec.loader
history = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(history)


def delta(days: Path, start: str, end: str, report: bool = True) -> None:
    folder = days / end[:4]
    folder.mkdir(parents=True, exist_ok=True)
    body = {"format": history.FORMAT, "format_version": history.VERSION, "from_date": start,
            "to_date": end, "head": {}, "upserts": [], "removed": []}
    with gzip.open(folder / f"{end}.delta.json.gz", "wt", encoding="utf-8") as f:
        json.dump(body, f)
    if report:
        (folder / f"{end}.md").write_text(
            f"# Changes between {start} and {end}\n\n- Old snapshot: {start}\n", encoding="utf-8")


def snapshot(days: Path) -> dict[str, bytes]:
    return {str(p.relative_to(days)): p.read_bytes() for p in sorted(days.rglob("*")) if p.is_file()}


class Gaps(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.days = Path(self.tmp.name) / "days"
        self.days.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_no_gap(self) -> None:
        delta(self.days, "2026-11-23", "2026-11-24")
        delta(self.days, "2026-11-24", "2026-11-25")
        self.assertEqual(history.gaps(self.days), [])

    def test_one_day(self) -> None:
        delta(self.days, "2026-11-30", "2026-12-01")
        delta(self.days, "2026-12-01", "2026-12-03")
        self.assertEqual(history.gaps(self.days), [(["2026-12-02"], "2026-12-01", "2026-12-03")])

    def test_three_days(self) -> None:
        delta(self.days, "2026-12-04", "2026-12-08")
        self.assertEqual(history.gaps(self.days),
                         [(["2026-12-05", "2026-12-06", "2026-12-07"], "2026-12-04", "2026-12-08")])

    def test_month_end(self) -> None:
        delta(self.days, "2026-11-28", "2026-11-29")
        delta(self.days, "2026-11-29", "2026-12-02")
        self.assertEqual(history.gaps(self.days),
                         [(["2026-11-30", "2026-12-01"], "2026-11-29", "2026-12-02")])

    def test_year_end(self) -> None:
        delta(self.days, "2026-12-30", "2027-01-02")
        self.assertEqual(history.gaps(self.days),
                         [(["2026-12-31", "2027-01-01"], "2026-12-30", "2027-01-02")])
        history.gap_notes(self.days)
        note = (self.days / "2026" / "2026-12-31.md").read_text(encoding="utf-8")
        self.assertIn("(../2027/2027-01-02.md)", note)
        report = (self.days / "2027" / "2027-01-02.md").read_text(encoding="utf-8")
        self.assertIn("[2026-12-31.md](../2026/2026-12-31.md)", report)
        self.assertIn("[2027-01-01.md](2027-01-01.md)", report)

    def test_notes_twice_change_nothing(self) -> None:
        delta(self.days, "2026-12-01", "2026-12-03")
        delta(self.days, "2026-12-03", "2026-12-06")
        history.gap_notes(self.days)
        first = snapshot(self.days)
        self.assertIn("2026/2026-12-02.md", first)
        self.assertIn("2026/2026-12-05.md", first)
        self.assertEqual(history.gap_notes(self.days), [])
        self.assertEqual(snapshot(self.days), first)

    def test_existing_note_kept(self) -> None:
        delta(self.days, "2026-12-01", "2026-12-03")
        note = self.days / "2026" / "2026-12-02.md"
        note.write_text("# Written by hand\n", encoding="utf-8")
        history.gap_notes(self.days)
        self.assertEqual(note.read_text(encoding="utf-8"), "# Written by hand\n")

    def test_flag_under_title_once(self) -> None:
        delta(self.days, "2026-12-01", "2026-12-03")
        history.gap_notes(self.days)
        history.gap_notes(self.days)
        lines = (self.days / "2026" / "2026-12-03.md").read_text(encoding="utf-8").split("\n")
        self.assertEqual(lines[0], "# Changes between 2026-12-01 and 2026-12-03")
        self.assertEqual(lines[1], "")
        self.assertEqual(lines[2], "> No copy was kept on 2026-12-02. This report compares "
                         "2026-12-01 with 2026-12-03 and holds the net difference between them; "
                         "a change made and undone in between does not appear. "
                         "See [2026-12-02.md](2026-12-02.md).")
        self.assertEqual(lines[3], "")
        self.assertEqual(lines[4], "- Old snapshot: 2026-12-01")
        self.assertEqual(sum(1 for line in lines if line.startswith("> No copy was kept")), 1)

    def test_deltas_untouched_and_missing_report_ok(self) -> None:
        delta(self.days, "2026-12-01", "2026-12-03", report=False)
        before = (self.days / "2026" / "2026-12-03.delta.json.gz").read_bytes()
        history.gap_notes(self.days)
        self.assertEqual((self.days / "2026" / "2026-12-03.delta.json.gz").read_bytes(), before)
        self.assertTrue((self.days / "2026" / "2026-12-02.md").exists())


class Names(unittest.TestCase):
    def test_names_match_the_deltas(self) -> None:
        days = Path(__file__).resolve().parent.parent / "days"
        read = []
        for p in sorted(days.glob("*/*.delta.json.gz")):
            d = history.load(p)
            read.append((str(d["from_date"]), str(d["to_date"])))
        self.assertTrue(read)
        self.assertEqual(history.spans(days), sorted(read, key=lambda s: s[1]))


if __name__ == "__main__":
    unittest.main()
