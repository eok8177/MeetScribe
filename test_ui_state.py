import tempfile
import unittest
from pathlib import Path
from ui_state import SessionClock, meeting_folders


class ClockTests(unittest.TestCase):
    def test_pause_resume(self):
        t = [0.0]
        clock = SessionClock(lambda: t[0])
        clock.start()
        t[0] = 61
        self.assertEqual(clock.display(), "01:01")
        clock.pause()
        t[0] = 100
        self.assertEqual(clock.display(), "01:01")
        clock.resume()
        t[0] = 3699
        self.assertEqual(clock.display(), "01:01:00")
        clock.reset()
        self.assertEqual(clock.display(), "00:00")

    def test_invalid_transitions(self):
        clock = SessionClock()
        for action in (clock.pause, clock.resume):
            with self.assertRaises(ValueError):
                action()

    def test_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "2026").mkdir()
            (root / "2025").mkdir()
            (root / ".temp").mkdir()
            (root / "file").touch()
            self.assertEqual([p.name for p in meeting_folders(root)], ["2026", "2025"])
            self.assertEqual(meeting_folders(root / "missing"), [])


if __name__ == "__main__":
    unittest.main()
