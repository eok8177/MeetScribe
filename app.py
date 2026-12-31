#!/usr/bin/env python3
"""MeetScribe desktop recorder."""
import os
import shutil
import sys
import json
import time
import threading
import wave
from pathlib import Path
from datetime import datetime

from PySide6.QtCore import QObject, Signal, Slot, QTimer, QSettings, Qt, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QIcon, QPixmap, QPainter, QColor
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QComboBox, QListWidget, QListWidgetItem, QMessageBox,
    QSystemTrayIcon, QMenu, QGroupBox, QTabBar, QPlainTextEdit,
)
import capture
import processing
from ui_state import SessionClock, meeting_folders

def ensure_codex_path():
    """Desktop launchers often omit user CLI directories from PATH."""
    if shutil.which("codex"):
        return
    home = Path.home()
    candidates = [home / ".local/bin", home / ".npm-global/bin", Path("/usr/local/bin"),
                  Path("/usr/lib/chatgpt/resources")]
    candidates.extend(sorted((home / ".nvm/versions/node").glob("*/bin"), reverse=True))
    for directory in candidates:
        if os.access(directory / "codex", os.X_OK) and (directory / "codex").is_file():
            os.environ["PATH"] = os.environ.get("PATH", "") + os.pathsep + str(directory)
            return


ensure_codex_path()

ROOT = Path(os.environ.get("MEETSCRIBE_HOME", Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "meetscribe" / "meetings")).expanduser()


class WorkerSignals(QObject):
    progress = Signal(str, str)
    done = Signal(str, str)
    silence = Signal(object, object)


class Processor:
    def __init__(self, folder, language, backend, recognition_model):
        self.folder = folder
        self.language = language
        self.backend = backend
        self.recognition_model = recognition_model
        self.signals = WorkerSignals()

    def run(self):
        try:
            processing.process(self.folder, progress=lambda text: self.signals.progress.emit(str(self.folder), text), language=self.language, backend=self.backend, recognition_model=self.recognition_model)
        except Exception as exc:
            self.signals.done.emit(str(self.folder), str(exc) or type(exc).__name__)
        else:
            self.signals.done.emit(str(self.folder), "")


def remote_silent(path, cancelled):
    """Return True only for a complete, nonempty PCM WAV containing only zeros."""
    try:
        with wave.open(str(path), "rb") as audio:
            if audio.getcomptype() != "NONE" or audio.getsampwidth() != 2:
                return None
            expected = audio.getnframes() * audio.getnchannels() * audio.getsampwidth()
            if not expected:
                return None
            read = 0
            while not cancelled.is_set():
                chunk = audio.readframes(131072)
                if not chunk:
                    return True if read == expected else None
                read += len(chunk)
                if chunk.strip(b"\0"):
                    return False
    except (OSError, EOFError, ValueError, wave.Error):
        pass
    return None


def check_remote_async(key, cancel, signals):
    result = remote_silent(Path(key[0]), cancel)
    if not cancel.is_set():
        try:
            signals.silence.emit(key, result)
        except RuntimeError:
            pass  # Window was closed during the scan.


def make_icon():
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor("#176b62"))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(2, 2, 60, 60, 16, 16)
    p.setBrush(QColor("#ffffff"))
    p.drawRoundedRect(26, 12, 12, 27, 6, 6)
    p.setPen(QColor("#ffffff"))
    from PySide6.QtGui import QPen
    pen = QPen(QColor("#ffffff"), 3)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawArc(20, 20, 24, 26, 180*16, 180*16)
    p.drawLine(32, 46, 32, 52)
    p.drawLine(25, 52, 39, 52)
    p.end()
    return QIcon(pix)


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("MeetScribe — записи зустрічей")
        self.setWindowIcon(make_icon())
        self.resize(900, 650)
        self.settings = QSettings("MeetScribe", "MeetScribe")
        self.clock = SessionClock()
        self.recorder = None
        self.folder = None
        self.recording_backend = None
        self.recording_model = None
        self.jobs = {}
        self.job_status = {}
        self.preview_key = None
        self.preview_scrolls = {}
        self.remote_key = None
        self.remote_cancel = None
        self.remote_cache = {}
        self.audio_signals = WorkerSignals(self)
        self.audio_signals.silence.connect(self.remote_checked)
        self.tray = None
        self._build()
        self._tray()
        self.refresh_sources()
        self.refresh_history()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(1000)
        self.update_controls()
        if not processing.ready():
            self.message.setText("Для транскрипції запустіть setup-model.sh. Запис доступний.")

    def _build(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(14)
        title = QLabel("MeetScribe")
        title.setStyleSheet("font-size: 28px; font-weight: 700; color: #176b62")
        layout.addWidget(title)
        subtitle = QLabel("Запис, транскрипція та підсумки зустрічей")
        layout.addWidget(subtitle)
        audio = QGroupBox("Джерела звуку")
        al = QVBoxLayout(audio)
        self.mic = QComboBox()
        self.remote = QComboBox()
        for label, combo in [("Мікрофон", self.mic), ("Звук співрозмовників (монітор)", self.remote)]:
            row = QHBoxLayout()
            row.addWidget(QLabel(label), 1)
            row.addWidget(combo, 2)
            al.addLayout(row)
        privacy = QLabel("Монітор записує всі звуки вибраного виходу, зокрема сповіщення. Вимкнення мікрофона в застосунку зустрічі не вимикає його для MeetScribe.")
        privacy.setWordWrap(True)
        privacy.setStyleSheet("color: #9b6025")
        al.addWidget(privacy)
        language_row = QHBoxLayout()
        language_row.addWidget(QLabel("Мова транскрипції"), 1)
        self.language = QComboBox()
        for label, code in [("Українська", "uk"), ("Англійська", "en"), ("Російська", "ru"), ("Автовизначення", "auto")]:
            self.language.addItem(label, code)
        preferred = self.settings.value("language", os.environ.get("MEETSCRIBE_LANGUAGE", "uk"))
        self.language.setCurrentIndex(max(0, self.language.findData(preferred)))
        language_row.addWidget(self.language, 2)
        self.recognition_model = QComboBox()
        self.recognition_model.addItem("Whisper · Turbo", "turbo")
        self.recognition_model.addItem("Whisper · Small (швидше)", "small")
        model = self.settings.value("recognition_model", "turbo")
        self.recognition_model.setCurrentIndex(max(0, self.recognition_model.findData(model)))
        self.recognition_model.setToolTip("Модель розпізнавання мовлення")
        self.recognition_model.currentIndexChanged.connect(
            lambda _: self.settings.setValue("recognition_model", self.recognition_model.currentData()))
        language_row.addWidget(self.recognition_model, 2)
        al.addLayout(language_row)
        self.reload = QPushButton("Оновити джерела")
        self.reload.clicked.connect(self.refresh_sources)
        al.addWidget(self.reload, alignment=Qt.AlignmentFlag.AlignRight)
        layout.addWidget(audio)
        backend_row = QHBoxLayout()
        backend_row.addWidget(QLabel("Підсумок"), 1)
        self.backend = QComboBox()
        self.backend.addItem("GPT-6 Luna · low (Codex)", "codex")
        self.backend.addItem("Qwen3 (локально)", "local")
        if os.environ.get("MEETSCRIBE_OPENAI") == "1" and os.environ.get("OPENAI_API_KEY"):
            self.backend.addItem("OpenAI API", "openai")
            default_backend = "openai"
        else:
            default_backend = "codex"
        preferred_backend = self.settings.value("backend", default_backend)
        self.backend.setCurrentIndex(max(0, self.backend.findData(preferred_backend)))
        backend_row.addWidget(self.backend, 2)
        layout.addLayout(backend_row)
        self.backend_notice = QLabel()
        self.backend_notice.setWordWrap(True)
        self.backend.currentIndexChanged.connect(self.update_backend_notice)
        self.update_backend_notice()
        layout.addWidget(self.backend_notice)
        controls = QHBoxLayout()
        self.status = QLabel("Готово · 00:00")
        self.status.setStyleSheet("font-size: 17px; font-weight: 600")
        controls.addWidget(self.status, 1)
        self.start_btn = QPushButton("●  Записати")
        self.pause_btn = QPushButton("Пауза")
        self.stop_btn = QPushButton("Зупинити")
        for btn, fn in [(self.start_btn, self.start), (self.pause_btn, self.pause), (self.stop_btn, self.stop)]:
            controls.addWidget(btn)
            btn.clicked.connect(fn)
        layout.addLayout(controls)
        self.message = QLabel("Записи зберігаються локально.")
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        history = QGroupBox("Історія зустрічей")
        hl = QVBoxLayout(history)
        self.history = QListWidget()
        self.history.currentItemChanged.connect(self.show_result)
        hl.addWidget(self.history, 2)
        self.remote_note = QLabel("На доріжці співрозмовників немає звуку. Перевірте вибраний монітор виходу та чи було чутно зустріч через нього.")
        self.remote_note.setWordWrap(True)
        self.remote_note.setStyleSheet("color: #9b6025; font-weight: 600;")
        self.remote_note.hide()
        hl.addWidget(self.remote_note)
        self.document = QTabBar()
        self.document.setExpanding(False)
        for title, filename in [("Транскрипт", "transcript.md"), ("Підсумок", "summary.md")]:
            index = self.document.addTab(title)
            self.document.setTabData(index, filename)
        self.document.currentChanged.connect(self.show_result)
        hl.addWidget(self.document)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setPlaceholderText("Тут з’явиться транскрипт вибраної зустрічі.")
        hl.addWidget(self.preview, 2)
        buttons = QHBoxLayout()
        self.open_btn = QPushButton("Відкрити папку")
        self.retry_btn = QPushButton("Обробити повторно")
        self.refresh_btn = QPushButton("Оновити")
        self.open_btn.clicked.connect(self.open_folder)
        self.retry_btn.clicked.connect(self.retry)
        self.refresh_btn.clicked.connect(self.refresh_history)
        for btn in (self.open_btn, self.retry_btn, self.refresh_btn):
            buttons.addWidget(btn)
        hl.addLayout(buttons)
        layout.addWidget(history, 1)

    def update_backend_notice(self, *_):
        if self.backend.currentData() == "local":
            text = "Підсумок створюється локально через Qwen3. Аудіо й транскрипт залишаються на комп’ютері."
        elif self.backend.currentData() == "openai":
            text = "До OpenAI API передається лише транскрипт. Аудіо залишається локально. У разі помилки використовується локальний підсумок."
        else:
            text = "Через Codex передається лише транскрипт. Аудіо залишається локально. У разі помилки використовується локальний підсумок."
        self.backend_notice.setText(text)

    def _tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        menu = QMenu(self)
        show = QAction("Показати MeetScribe", self)
        show.triggered.connect(lambda: (self.showNormal(), self.raise_(), self.activateWindow()))
        menu.addAction(show)
        stop = QAction("Зупинити запис", self)
        stop.triggered.connect(self.stop)
        menu.addAction(stop)
        self.tray_stop = stop
        pause = QAction("Пауза / продовжити", self)
        pause.triggered.connect(self.pause)
        menu.addAction(pause)
        self.tray_pause = pause
        quit_action = QAction("Вийти", self)
        quit_action.triggered.connect(self.close)
        menu.addAction(quit_action)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda reason: self.showNormal() if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
        self.tray.show()

    def refresh_sources(self):
        try:
            sources = capture.sources()
            default_mic = capture._pactl("get-default-source")
            default_remote = capture._pactl("get-default-sink") + ".monitor"
        except Exception as exc:
            sources, default_mic, default_remote = [], "", ""
            self.message.setText(f"Не вдалося отримати джерела: {exc}")
        for combo, key, default in [(self.mic, "mic", default_mic), (self.remote, "remote", default_remote)]:
            previous = combo.currentData() or self.settings.value(key, "")
            combo.clear()
            combo.addItem("Виберіть джерело", "")
            for source in sources:
                is_monitor = source.endswith(".monitor")
                if is_monitor != (key == "remote"):
                    continue
                label = source.removesuffix(".monitor")
                for prefix in ("alsa_input.", "alsa_output.", "bluez_input.", "bluez_output."):
                    label = label.removeprefix(prefix)
                combo.addItem(label, source)
                combo.setItemData(combo.count() - 1, source, Qt.ItemDataRole.ToolTipRole)
            idx = combo.findData(previous) if previous else -1
            if idx <= 0:
                idx = combo.findData(default)
            combo.setCurrentIndex(max(0, idx))

    def update_controls(self, *_):
        state = self.clock.state
        self.start_btn.setEnabled(state == "idle")
        label, color = {
            "idle": ("●  Записати", "#176b62"),
            "recording": ("● Запис триває", "#b42318"),
            "paused": ("Ⅱ Запис призупинено", "#956014"),
        }[state]
        self.start_btn.setText(label)
        self.start_btn.setStyleSheet(
            f"QPushButton, QPushButton:disabled {{ background: {color}; color: white;"
            " padding: 9px 16px; border-radius: 6px; }"
        )
        self.pause_btn.setEnabled(state in ("recording", "paused"))
        self.pause_btn.setText("Продовжити" if state == "paused" else "Пауза")
        self.stop_btn.setEnabled(state in ("recording", "paused"))
        for w in (self.mic, self.remote, self.language, self.recognition_model, self.backend, self.reload):
            w.setEnabled(state == "idle")
        if self.tray:
            self.tray_stop.setEnabled(state != "idle")
            self.tray_pause.setEnabled(state != "idle")
        self.update_history_controls()

    def start(self):
        if self.clock.state != "idle":
            return
        mic, remote = self.mic.currentData(), self.remote.currentData()
        if not mic or not remote:
            QMessageBox.warning(self, "Джерело звуку", "Виберіть мікрофон і монітор звуку.")
            return
        folder = ROOT / datetime.now().strftime("%Y-%m-%d_%H-%M-%S_%f")
        try:
            ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
            folder.mkdir(mode=0o700, exist_ok=False)
            language = self.language.currentData()
            backend = self.backend.currentData()
            model = self.recognition_model.currentData()
            (folder / "session.json").write_text(json.dumps({"language": language, "backend": backend,
                                                            "recognition_model": model}), encoding="utf-8")
            rec = capture.Recorder(folder, mic=mic, remote=remote)
            rec.start()
        except Exception as exc:
            QMessageBox.critical(self, "Помилка запису", str(exc))
            return
        self.settings.setValue("language", language)
        self.settings.setValue("backend", backend)
        self.recording_backend = backend
        self.recording_model = model
        self.settings.setValue("mic", mic)
        self.settings.setValue("remote", remote)
        self.folder, self.recorder = folder, rec
        self.clock.start()
        self.message.setText("Запис триває.")
        self.update_controls()
        self.tick()

    def pause(self):
        if not self.recorder:
            return
        try:
            if self.clock.state == "recording":
                self.recorder.pause()
                self.clock.pause()
                self.message.setText("Запис призупинено.")
            elif self.clock.state == "paused":
                self.recorder.resume()
                self.clock.resume()
                self.message.setText("Запис триває.")
        except Exception as exc:
            QMessageBox.warning(self, "Помилка запису", str(exc))
        self.update_controls()
        self.tick()

    def stop(self):
        if not self.recorder:
            return
        folder = self.folder
        backend = self.recording_backend
        model = self.recording_model
        self.recording_backend = None
        self.recording_model = None
        error = ""
        try:
            self.recorder.stop()
        except Exception as exc:
            error = str(exc)
        self.recorder = None
        self.folder = None
        self.clock.reset()
        self.update_controls()
        self.tick()
        self.refresh_history()
        if error or not all((folder / name).is_file() for name in ("mic.wav", "remote.wav")):
            self.message.setText(f"Запис не завершено: {error or 'відсутні аудіодоріжки'}")
            QMessageBox.warning(self, "Помилка запису", self.message.text())
            return
        self.process(folder, backend=backend, recognition_model=model)

    def tick(self):
        state = self.clock.state
        if self.recorder and state == "recording":
            try:
                self.recorder.check()
            except Exception as exc:
                self.stop()
                QMessageBox.warning(self, "Запис перервано", str(exc))
                return
        name = {"idle": "Готово", "recording": "● Запис", "paused": "Пауза"}[state]
        if state == "idle" and self.jobs:
            name = f"Обробка · {len(self.jobs)}"
        self.status.setText(f"{name} · {self.clock.display()}" if state != "idle" else name)
        self.update_job_rows()
        self.update_pending_preview()

    @staticmethod
    def elapsed_text(seconds):
        hours, rem = divmod(max(0, int(seconds)), 3600)
        minutes, seconds = divmod(rem, 60)
        return f"{hours:02}:{minutes:02}:{seconds:02}" if hours else f"{minutes:02}:{seconds:02}"

    def job_label(self, key):
        status = self.job_status.get(key)
        if not status:
            folder = Path(key)
            return "Готово" if (folder / "summary.md").exists() else "Очікує обробки"
        elapsed = status["elapsed"] if status["state"] != "running" else time.monotonic() - status["started"]
        duration = self.elapsed_text(elapsed)
        if status["state"] == "failed":
            return f"Помилка · {duration}"
        if status["state"] == "done":
            return f"Готово · {duration}"
        return f"{status['stage']} · {duration}"

    def row_label(self, key):
        folder = Path(key)
        return f"{folder.name[:10]}  {folder.name[11:19].replace('-', ':')}    ·    {self.job_label(key)}"

    def update_job_rows(self):
        for index in range(self.history.count()):
            item = self.history.item(index)
            key = item.data(Qt.ItemDataRole.UserRole)
            label = self.row_label(key)
            if item.text() != label:
                item.setText(label)

    def refresh_history(self):
        selected = self.selected_folder()
        folders = meeting_folders(ROOT)
        existing = [Path(self.history.item(i).data(Qt.ItemDataRole.UserRole)) for i in range(self.history.count())]
        if existing != folders:
            self.history.blockSignals(True)
            self.history.clear()
            for folder in folders:
                item = QListWidgetItem(self.row_label(str(folder)))
                item.setData(Qt.ItemDataRole.UserRole, str(folder))
                self.history.addItem(item)
                if folder == selected:
                    self.history.setCurrentItem(item)
            if self.history.count() and self.history.currentItem() is None:
                self.history.setCurrentRow(0)
            self.history.blockSignals(False)
            if self.selected_folder() != selected:
                self.show_result()
        else:
            self.update_job_rows()
        self.update_history_controls()

    def selected_folder(self):
        item = self.history.currentItem()
        return Path(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def set_preview_text(self, text):
        if self.preview.toPlainText() != text:
            self.preview.setPlainText(text)

    def pending_text(self, folder):
        key = str(folder)
        status = self.job_status.get(key)
        if status:
            detail = f"\n{status['error']}" if status.get("error") else ""
            return f"Документ ще не готовий.\n{self.job_label(key)}{detail}"
        return "Документ ще не готовий."

    def show_result(self, *_):
        folder = self.selected_folder()
        key = (folder, self.document.tabData(self.document.currentIndex())) if folder else None
        same_document = key == self.preview_key
        scroll = self.preview.verticalScrollBar().value()
        if self.preview_key is not None and not same_document:
            self.preview_scrolls[self.preview_key] = scroll
        self.preview_key = key
        self.check_remote(folder)
        if folder:
            path = folder / self.document.tabData(self.document.currentIndex())
            if path.exists():
                try:
                    self.set_preview_text(path.read_text(encoding="utf-8"))
                except OSError as exc:
                    self.set_preview_text(str(exc))
            else:
                self.set_preview_text(self.pending_text(folder))
        else:
            self.set_preview_text("")
        self.preview.verticalScrollBar().setValue(scroll if same_document else self.preview_scrolls.get(key, 0))
        self.update_history_controls()

    def check_remote(self, folder):
        path = folder / "remote.wav" if folder else None
        key = None
        if path:
            try:
                stat = path.stat()
                if path.is_file():
                    key = (str(path), stat.st_size, stat.st_mtime_ns)
            except OSError:
                pass
        if key == self.remote_key:
            return
        if self.remote_cancel:
            self.remote_cancel.set()
        self.remote_key = key
        self.remote_note.hide()
        if key is None:
            return
        if key in self.remote_cache:
            self.remote_note.setVisible(self.remote_cache[key] is True)
            return
        self.remote_cancel = threading.Event()
        threading.Thread(target=check_remote_async, args=(key, self.remote_cancel, self.audio_signals),
                         daemon=True).start()

    @Slot(object, object)
    def remote_checked(self, key, result):
        if len(self.remote_cache) >= 64:
            self.remote_cache.clear()
        self.remote_cache[key] = result
        if key == self.remote_key:
            self.remote_note.setVisible(result is True)

    def update_pending_preview(self):
        folder = self.selected_folder()
        if folder and not (folder / self.document.tabData(self.document.currentIndex())).exists():
            self.set_preview_text(self.pending_text(folder))
        elif folder and self.preview.toPlainText().startswith("Документ ще не готовий."):
            self.show_result()

    def update_history_controls(self):
        folder = self.selected_folder()
        self.open_btn.setEnabled(bool(folder))
        self.retry_btn.setEnabled(bool(folder and folder != self.folder and str(folder) not in self.jobs
                                       and all((folder / name).is_file() for name in ("mic.wav", "remote.wav"))))

    def open_folder(self):
        folder = self.selected_folder()
        if folder:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def retry(self):
        folder = self.selected_folder()
        if not folder or str(folder) in self.jobs:
            return
        backend = self.backend.currentData()
        if backend in ("codex", "openai"):
            service = "Codex" if backend == "codex" else "OpenAI API"
            answer = QMessageBox.question(
                self, "Передати транскрипт?",
                f"Повторна обробка передасть транскрипт цієї зустрічі до {service}. Аудіо залишиться локально. Продовжити?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.process(folder, backend=backend)

    def process(self, folder, backend=None, recognition_model=None):
        key = str(folder)
        if key in self.jobs:
            return
        import threading
        language = "uk"
        try:
            metadata = json.loads((folder / "session.json").read_text(encoding="utf-8"))
            if metadata.get("language") in ("uk", "en", "ru", "auto"):
                language = metadata["language"]
        except (OSError, ValueError, AttributeError):
            pass
        backend = backend or self.backend.currentData()
        recognition_model = recognition_model or self.recognition_model.currentData()
        worker = Processor(folder, language, backend, recognition_model)
        worker.signals.progress.connect(self.process_progress)
        worker.signals.done.connect(self.process_done)
        thread = threading.Thread(target=worker.run, daemon=False)
        self.jobs[key] = (worker, thread)
        self.job_status[key] = {"state": "running", "started": time.monotonic(),
                                "stage": "Підготовка", "error": ""}
        self.message.setText(f"Обробка зустрічей: {len(self.jobs)}")
        self.refresh_history()
        self.update_pending_preview()
        self.tick()
        thread.start()

    @Slot(str, str)
    def process_progress(self, key, text):
        status = self.job_status.get(key)
        if not status or status["state"] != "running":
            return
        status["stage"] = text.replace("mic.wav", "мікрофон").replace("remote.wav", "співрозмовники")
        self.update_job_rows()
        self.update_pending_preview()

    @Slot(str, str)
    def process_done(self, key, error):
        self.jobs.pop(key, None)
        status = self.job_status.get(key)
        if status:
            status["elapsed"] = time.monotonic() - status["started"]
            status["state"] = "failed" if error else "done"
            status["error"] = error
        if self.jobs:
            self.message.setText(f"Обробка зустрічей: {len(self.jobs)}" + (f" · Помилка: {error}" if error else ""))
        else:
            self.message.setText(f"Помилка обробки: {error}" if error else "Обробку завершено.")
        self.refresh_history()
        if self.selected_folder() and str(self.selected_folder()) == key:
            self.show_result()
        self.update_pending_preview()
        self.check_remote(self.selected_folder())
        self.update_history_controls()
        self.tick()

    def closeEvent(self, event):
        if self.recorder:
            answer = QMessageBox.question(self, "Запис триває", "Зупинити запис і почати обробку?")
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.stop()
        if self.jobs:
            QMessageBox.information(self, "Обробка", "Зачекайте завершення обробки перед виходом.")
            event.ignore()
            return
        if self.remote_cancel:
            self.remote_cancel.set()
        if self.tray:
            self.tray.hide()
        event.accept()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("MeetScribe")
    app.setWindowIcon(make_icon())
    window = Window()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
