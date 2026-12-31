"""Тести вибору локальної моделі без розпізнавання аудіо."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import processing as p


class RecognitionTests(unittest.TestCase):
    def test_model_preference_and_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            turbo, small = Path(tmp) / "turbo", Path(tmp) / "small"
            with turbo.open("wb") as f:
                f.truncate(550_000_000)
            with small.open("wb") as f:
                f.truncate(180_000_000)
            with patch.object(p, "MODEL", turbo), patch.object(p, "SMALL_MODEL", small):
                self.assertEqual(p._active_model(), (turbo, "large-v3-turbo"))
                self.assertEqual(p._active_model("turbo"), (turbo, "large-v3-turbo"))
                self.assertEqual(p._active_model("small"), (small, "small"))
                turbo.unlink()
                self.assertEqual(p._active_model("turbo"), (small, "small"))
                small.unlink()
                self.assertIsNone(p._active_model())
                with self.assertRaisesRegex(RuntimeError, "Невідома"):
                    p._active_model("unknown")

    def test_process_forwards_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name in ("mic.wav", "remote.wav"):
                (folder / name).touch()
            with patch.object(p, "ready", return_value=True), \
                 patch.object(p, "_transcribe", return_value=[]) as transcribe:
                p.process(folder, lambda _: None, recognition_model="small")
            self.assertEqual([call.kwargs["recognition_model"] for call in transcribe.call_args_list],
                             ["small", "small"])

    def test_small_default_when_turbo_incomplete(self):
        with tempfile.TemporaryDirectory() as tmp:
            turbo, small = Path(tmp) / "turbo", Path(tmp) / "small"
            turbo.write_bytes(b"partial")
            with small.open("wb") as f:
                f.truncate(2_000_000)
            with patch.object(p, "MODEL", turbo), patch.object(p, "SMALL_MODEL", small):
                self.assertEqual(p._active_model(), (small, "small"))


if __name__ == "__main__":
    unittest.main()
