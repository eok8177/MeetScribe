import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from capture import Recorder, sources


class FakeProcess:
    def __init__(self, args, **kwargs):
        self.path = Path(args[-1])
        self.returncode = None
        self.stdin = None

    def poll(self):
        return self.returncode

    def send_signal(self, sig):
        with wave.open(str(self.path), "wb") as out:
            out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            out.writeframes(b"\x01\x00" * 160)
        self.returncode = 0

    def wait(self, timeout=None):
        return self.returncode


class CaptureTests(unittest.TestCase):
    def test_sources(self):
        with patch("capture._pactl", return_value="1 mic module\n2 sink.monitor module"):
            self.assertEqual(sources(), ["mic", "sink.monitor"])

    @patch("capture.time.sleep")
    @patch("capture.subprocess.Popen", FakeProcess)
    def test_pause_resume(self, _sleep):
        with tempfile.TemporaryDirectory() as folder:
            rec = Recorder(Path(folder), "mic", "sink.monitor")
            rec.start()
            rec.pause()
            rec.resume()
            rec.stop()
            for name in ("mic.wav", "remote.wav"):
                with wave.open(str(Path(folder) / name)) as audio:
                    self.assertEqual(audio.getnframes(), 320)
                    self.assertEqual(audio.getframerate(), 16000)
            self.assertEqual(len(list(Path(folder).iterdir())), 2)

    @patch("capture.time.sleep")
    @patch("capture.subprocess.Popen", FakeProcess)
    def test_unexpected_exit(self, _sleep):
        with tempfile.TemporaryDirectory() as folder:
            rec = Recorder(Path(folder), "mic", "sink.monitor")
            rec.start()
            rec._procs[0].returncode = 1
            with self.assertRaisesRegex(RuntimeError, "несподівано"):
                rec.check()
            # Simulate a finalized file from the failed process.
            proc = rec._procs[0]
            proc.send_signal(None)
            with self.assertRaisesRegex(RuntimeError, "несподівано"):
                rec.stop()

    @patch("capture.time.sleep")
    @patch("capture.subprocess.Popen", FakeProcess)
    def test_merge_failure_preserves_segments(self, _sleep):
        with tempfile.TemporaryDirectory() as folder:
            rec = Recorder(Path(folder), "mic", "sink.monitor")
            rec.start()
            rec.pause()
            with patch("capture.wave.open", side_effect=OSError("disk")):
                with self.assertRaisesRegex(RuntimeError, "Частини збережено"):
                    rec.stop()
            parts = list(Path(folder).glob(".capture-*/*-mic.wav"))
            self.assertEqual(len(parts), 1)
            self.assertTrue(parts[0].exists())

    def test_existing_files_preserved(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "mic.wav"
            path.write_bytes(b"existing")
            with self.assertRaises(RuntimeError):
                Recorder(Path(folder), "mic", "remote").start()
            self.assertEqual(path.read_bytes(), b"existing")


if __name__ == "__main__":
    unittest.main()
