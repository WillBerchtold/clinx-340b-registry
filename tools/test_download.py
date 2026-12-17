"""Tests for the download of the full copy (history.py fetch).

Standard library only. Run with: python3 -I tools/test_download.py
"""

from __future__ import annotations

import importlib.util
import io
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from unittest import mock

_spec = importlib.util.spec_from_file_location("history", Path(__file__).resolve().parent / "history.py")
assert _spec and _spec.loader
history = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(history)

URL = "https://example.org/base.json.gz"


def refusal(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(URL, code, "no", None, None)  # type: ignore[arg-type]


class Answer(io.BytesIO):
    def __enter__(self) -> "Answer":
        return self


class Fetch(unittest.TestCase):
    def run_fetch(self, outcomes: list[Any]) -> tuple[list[Any], list[float], bytes | None, Exception | None]:
        asked: list[Any] = []
        waits: list[float] = []

        def fake(url: str, timeout: float) -> Answer:
            asked.append(timeout)
            outcome = outcomes.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return Answer(outcome)

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "base.json.gz"
            error: Exception | None = None
            with mock.patch.object(urllib.request, "urlopen", fake), \
                    mock.patch.object(history.time, "sleep", waits.append):
                try:
                    history.fetch(URL, dest)
                except SystemExit as e:
                    error = e
            return asked, waits, dest.read_bytes() if dest.exists() and error is None else None, error

    def test_no_answer_and_a_5xx_are_tried_again_then_succeed(self) -> None:
        asked, waits, body, error = self.run_fetch([TimeoutError("slow"), refusal(503), b"copy"])
        self.assertIsNone(error)
        self.assertEqual(body, b"copy")
        self.assertEqual(len(asked), 3)
        self.assertEqual(len(waits), 2)
        self.assertTrue(all(t == history.NO_ANSWER_SECONDS for t in asked))

    def test_three_failures_stop_with_a_plain_message(self) -> None:
        asked, _, _, error = self.run_fetch([refusal(502), refusal(502), refusal(502)])
        self.assertEqual(len(asked), 3)
        self.assertIn("502", str(error))

    def test_a_refusal_is_asked_only_once(self) -> None:
        for code in (401, 403, 429, 404):
            with self.subTest(code=code):
                asked, waits, _, error = self.run_fetch([refusal(code), b"never used"])
                self.assertEqual(len(asked), 1)
                self.assertEqual(waits, [])
                self.assertIn(str(code), str(error))


if __name__ == "__main__":
    unittest.main()
