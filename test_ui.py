"""Offscreen GUI smoke tests. Never access audio devices."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import tempfile
import time
import threading
import wave
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QSettings
import app


class FakeRecorder:
    def __init__(self, folder, **kwargs):
        self.folder = folder
        self.state = "idle"
    def start(self): self.state = "recording"
    def pause(self): self.state = "paused"
    def resume(self): self.state = "recording"
    def stop(self):
        self.state = "idle"
        for name in ("mic.wav", "remote.wav"):
            (self.folder / name).touch()
    def check(self): pass


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def test_record_pause_and_process(self):
        def fake_process(folder, progress, language, backend, recognition_model):
            progress("Обробка")
            self.assertEqual(language, "ru")
            (folder / "summary.md").write_text("Підсумок", encoding="utf-8")
            (folder / "transcript.md").write_text("Transcript", encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(app, "ROOT", Path(tmp)), \
             patch.object(app, "QSettings", return_value=QSettings(str(Path(tmp) / "settings.ini"), QSettings.Format.IniFormat)), \
             patch.object(app.capture, "sources", return_value=["mic", "speaker.monitor"]), \
             patch.object(app.capture, "Recorder", FakeRecorder), \
             patch.object(app.capture, "_pactl", side_effect=lambda cmd: "mic" if cmd == "get-default-source" else "speaker"), \
             patch.object(app.processing, "process", side_effect=fake_process) as process_mock:
            window = app.Window()
            window.language.setCurrentIndex(window.language.findData("ru"))
            window.backend.setCurrentIndex(window.backend.findData("local"))
            self.assertEqual(window.recognition_model.currentData(), "turbo")
            window.recognition_model.setCurrentIndex(window.recognition_model.findData("small"))
            self.assertEqual(window.settings.value("recognition_model"), "small")
            self.assertTrue(window.start_btn.isEnabled())
            self.assertIsNone(window.recorder)
            window.start()
            self.assertEqual(window.clock.state, "recording")
            self.assertEqual(window.start_btn.text(), "● Запис триває")
            self.assertIn("#b42318", window.start_btn.styleSheet())
            self.assertFalse(window.start_btn.isEnabled())
            window.pause()
            self.assertEqual(window.clock.state, "paused")
            self.assertIn("#956014", window.start_btn.styleSheet())
            window.pause()
            self.assertEqual(window.clock.state, "recording")
            self.assertIn("#b42318", window.start_btn.styleSheet())
            window.stop()
            self.assertIn("#176b62", window.start_btn.styleSheet())
            deadline = time.monotonic() + 5
            while window.jobs and time.monotonic() < deadline:
                self.qt.processEvents()
                time.sleep(.01)
            self.assertFalse(window.jobs)
            self.assertEqual(window.document.tabText(0), "Транскрипт")
            self.assertEqual(window.preview.toPlainText(), "Transcript")
            window.document.setCurrentIndex(1)
            self.assertEqual(window.preview.toPlainText(), "Підсумок")
            self.assertTrue(window.start_btn.isEnabled())
            self.assertIsNone(window.recorder)
            window.language.setCurrentIndex(window.language.findData("uk"))
            window.recognition_model.setCurrentIndex(window.recognition_model.findData("turbo"))
            window.retry()
            deadline = time.monotonic() + 5
            while window.jobs and time.monotonic() < deadline:
                self.qt.processEvents()
                time.sleep(.01)
            self.assertFalse(window.jobs)
            self.assertEqual(process_mock.call_count, 2)
            self.assertEqual(process_mock.call_args.kwargs["language"], "ru")
            self.assertEqual(process_mock.call_args.kwargs["backend"], "local")
            self.assertEqual(process_mock.call_args_list[0].kwargs["recognition_model"], "small")
            self.assertEqual(process_mock.call_args.kwargs["recognition_model"], "turbo")
            window.close()


    def test_concurrent_job_status_and_preview(self):
        gates = {"first": threading.Event(), "second": threading.Event()}

        def fake_process(folder, progress, language, backend, recognition_model):
            name = folder.name
            if name == "first":
                progress("Розпізнаємо mic.wav локально… 42%")
            else:
                progress("Створюємо локальний підсумок…")
            if not gates[name].wait(5):
                raise RuntimeError("Test timeout")
            if name == "second":
                raise RuntimeError("Помилка тесту")
            (folder / "transcript.md").write_text("Транскрипт\n" * 150, encoding="utf-8")
            (folder / "summary.md").write_text("Підсумок", encoding="utf-8")

        def wait_for(predicate):
            deadline = time.monotonic() + 3
            while not predicate() and time.monotonic() < deadline:
                self.qt.processEvents()
                time.sleep(.01)
            self.assertTrue(predicate())

        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(app, "ROOT", Path(tmp)), \
             patch.object(app, "QSettings", return_value=QSettings(str(Path(tmp) / "settings.ini"), QSettings.Format.IniFormat)), \
             patch.object(app.capture, "sources", return_value=[]), \
             patch.object(app.capture, "_pactl", return_value=""), \
             patch.object(app.processing, "process", side_effect=fake_process):
            first, second = Path(tmp) / "first", Path(tmp) / "second"
            first.mkdir()
            second.mkdir()
            window = app.Window()
            try:
                window.process(first)
                window.process(second)
                wait_for(lambda: "42%" in window.job_status[str(first)]["stage"] and
                         "підсумок" in window.job_status[str(second)]["stage"])
                self.assertIn("2", window.status.text())
                labels = [window.history.item(i).text() for i in range(window.history.count())]
                self.assertTrue(any("мікрофон" in text and "42%" in text for text in labels))
                self.assertTrue(any("підсумок" in text for text in labels))
                for i in range(window.history.count()):
                    item = window.history.item(i)
                    if item.data(app.Qt.ItemDataRole.UserRole) == str(first):
                        window.history.setCurrentItem(item)
                self.assertIn("42%", window.preview.toPlainText())
                gates["first"].set()
                wait_for(lambda: str(first) not in window.jobs)
                self.assertIn("1", window.status.text())
                self.assertIn("Транскрипт", window.preview.toPlainText())
                window.document.setCurrentIndex(1)
                self.assertEqual(window.preview.toPlainText(), "Підсумок")
                window.document.setCurrentIndex(0)
                bar = window.preview.verticalScrollBar()
                bar.setValue(bar.maximum() // 2)
                scroll = bar.value()
                window.tick()
                self.qt.processEvents()
                self.assertEqual(bar.value(), scroll)
                gates["second"].set()
                wait_for(lambda: not window.jobs)
                self.assertEqual(bar.value(), scroll)
                self.assertEqual(window.job_status[str(second)]["state"], "failed")
                self.assertIn("Помилка", window.job_label(str(second)))
            finally:
                for gate in gates.values():
                    gate.set()
                wait_for(lambda: not window.jobs)
                window.close()


    def test_remote_silence_note_existing_recordings(self):
        def write_wav(path, samples):
            with wave.open(str(path), "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(16000)
                wav.writeframes(samples)

        def wait_for(predicate):
            deadline = time.monotonic() + 3
            while not predicate() and time.monotonic() < deadline:
                self.qt.processEvents()
                time.sleep(.01)
            self.assertTrue(predicate())

        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(app, "ROOT", Path(tmp)), \
             patch.object(app, "QSettings", return_value=QSettings(str(Path(tmp) / "settings.ini"), QSettings.Format.IniFormat)), \
             patch.object(app.capture, "sources", return_value=[]), \
             patch.object(app.capture, "_pactl", return_value=""):
            silent, audible, invalid = [Path(tmp) / name for name in ("silent", "audible", "invalid")]
            for folder in (silent, audible, invalid):
                folder.mkdir()
            write_wav(silent / "remote.wav", b"\0" * 400000)
            write_wav(audible / "remote.wav", b"\0" * 400000 + b"\x01\0")
            (invalid / "remote.wav").write_bytes(b"invalid")
            window = app.Window()
            try:
                def select(folder):
                    for index in range(window.history.count()):
                        item = window.history.item(index)
                        if item.data(app.Qt.ItemDataRole.UserRole) == str(folder):
                            window.history.setCurrentItem(item)
                            return
                    self.fail("Missing history entry")
                select(silent)
                wait_for(lambda: not window.remote_note.isHidden())
                self.assertIn("монітор", window.remote_note.text())
                select(audible)
                wait_for(lambda: window.remote_key in window.remote_cache)
                self.assertTrue(window.remote_note.isHidden())
                select(invalid)
                wait_for(lambda: window.remote_key in window.remote_cache)
                self.assertTrue(window.remote_note.isHidden())
            finally:
                window.close()

    def test_silence_check_rejects_empty_truncated_and_cancelled(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "remote.wav"
            with wave.open(str(path), "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(16000)
                wav.writeframes(b"\0" * 200)
            cancel = threading.Event()
            cancel.set()
            self.assertIsNone(app.remote_silent(path, cancel))
            path.write_bytes(path.read_bytes()[:-10])
            self.assertIsNone(app.remote_silent(path, threading.Event()))
            with wave.open(str(path), "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(16000)
                wav.writeframes(b"")
            self.assertIsNone(app.remote_silent(path, threading.Event()))


    def test_backend_default_privacy_and_cloud_retry_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(os.environ, {"MEETSCRIBE_OPENAI": "0"}), \
             patch.object(app, "ROOT", Path(tmp)), \
             patch.object(app, "QSettings", return_value=QSettings(str(Path(tmp) / "settings.ini"), QSettings.Format.IniFormat)), \
             patch.object(app.capture, "sources", return_value=[]), \
             patch.object(app.capture, "_pactl", return_value=""):
            folder = Path(tmp) / "old"
            folder.mkdir()
            window = app.Window()
            try:
                self.assertEqual(window.backend.currentData(), "codex")
                self.assertIn("лише транскрипт", window.backend_notice.text())
                with patch.object(window, "process") as process_mock, \
                     patch.object(app.QMessageBox, "question", return_value=app.QMessageBox.StandardButton.No) as question:
                    window.retry()
                    question.assert_called_once()
                    process_mock.assert_not_called()
                    question.return_value = app.QMessageBox.StandardButton.Yes
                    window.retry()
                    process_mock.assert_called_once_with(folder, backend="codex")
                window.backend.setCurrentIndex(window.backend.findData("local"))
                self.assertIn("локально", window.backend_notice.text())
                with patch.object(window, "process") as process_mock, \
                     patch.object(app.QMessageBox, "question") as question:
                    window.retry()
                    question.assert_not_called()
                    process_mock.assert_called_once_with(folder, backend="local")
            finally:
                window.close()

    def test_openai_option_requires_explicit_environment(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(os.environ, {"MEETSCRIBE_OPENAI": "1", "OPENAI_API_KEY": "synthetic"}), \
             patch.object(app, "ROOT", Path(tmp)), \
             patch.object(app, "QSettings", return_value=QSettings(str(Path(tmp) / "settings.ini"), QSettings.Format.IniFormat)), \
             patch.object(app.capture, "sources", return_value=[]), \
             patch.object(app.capture, "_pactl", return_value=""):
            window = app.Window()
            try:
                self.assertEqual(window.backend.currentData(), "openai")
                self.assertIn("OpenAI", window.backend_notice.text())
            finally:
                window.close()


if __name__ == "__main__":
    unittest.main()
