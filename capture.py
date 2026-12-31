"""Запис двох доріжок через PulseAudio (зокрема PipeWire-Pulse)."""
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import wave


def _pactl(*args: str) -> str:
    try:
        return subprocess.run(
            ["pactl", *args], capture_output=True, text=True, check=True,
            timeout=5,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("Не вдалося отримати джерела звуку через pactl.") from exc


def sources() -> list[str]:
    """Назви доступних джерел, включно з моніторами виходу."""
    return [line.split()[1] for line in _pactl("list", "short", "sources").splitlines()
            if len(line.split()) >= 2]


class Recorder:
    """Окремі mono PCM WAV доріжки 16 кГц. Пауза вилучається з запису."""

    def __init__(self, folder: Path, mic: str = "", remote: str = ""):
        self.folder = Path(folder)
        self.mic = mic
        self.remote = remote
        self._state = "idle"
        self._temp = None
        self._procs = []
        self._logs = []
        self._segments = []

    def start(self):
        if self._state != "idle":
            raise RuntimeError("Запис уже розпочато.")
        self.folder.mkdir(parents=True, exist_ok=True)
        if any((self.folder / name).exists() for name in ("mic.wav", "remote.wav")):
            raise RuntimeError("Файли запису вже існують.")
        if not self.mic:
            self.mic = _pactl("get-default-source")
        if not self.remote:
            self.remote = _pactl("get-default-sink") + ".monitor"
        if not self.mic or self.remote == ".monitor":
            raise RuntimeError("Не вдалося визначити джерела звуку.")
        self._temp = Path(tempfile.mkdtemp(prefix=".capture-", dir=self.folder))
        try:
            self._begin_segment()
            self._state = "recording"
        except Exception:
            self._cleanup()
            raise

    def _begin_segment(self):
        index = len(self._segments)
        paths = [self._temp / f"{index}-{name}.wav" for name in ("mic", "remote")]
        try:
            for source, path in zip((self.mic, self.remote), paths):
                log = tempfile.TemporaryFile()
                self._logs.append(log)
                proc = subprocess.Popen(
                    ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                     "-f", "pulse", "-i", source, "-ac", "1", "-ar", "16000",
                     "-c:a", "pcm_s16le", str(path)],
                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log,
                )
                self._procs.append(proc)
            time.sleep(0.2)
            self.check()
            self._segments.append(paths)
        except Exception as exc:
            self._end_segment()
            if isinstance(exc, OSError):
                raise RuntimeError("Не вдалося запустити ffmpeg.") from exc
            raise

    def check(self):
        """Піднімає помилку, якщо один із процесів завершився завчасно."""
        for proc, log in zip(self._procs, self._logs):
            if proc.poll() is not None:
                log.seek(0)
                detail = log.read().decode(errors="replace").strip()
                raise RuntimeError("Процес запису несподівано завершився." +
                                   (f" {detail}" if detail else ""))

    def _end_segment(self):
        # Signal both streams before waiting so the pause boundary stays close.
        for proc in self._procs:
            if proc.poll() is None:
                try:
                    proc.send_signal(signal.SIGINT)
                except ProcessLookupError:
                    pass
        for proc in self._procs:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            if proc.stdin:
                proc.stdin.close()
        self._procs.clear()
        for log in self._logs:
            log.close()
        self._logs.clear()

    def pause(self):
        if self._state != "recording":
            raise RuntimeError("Запис не виконується.")
        try:
            self.check()
        finally:
            self._end_segment()
            self._state = "paused"

    def resume(self):
        if self._state != "paused":
            raise RuntimeError("Запис не на паузі.")
        self._begin_segment()
        self._state = "recording"

    def stop(self):
        if self._state == "idle":
            return
        error = None
        if self._state == "recording":
            try:
                self.check()
            except RuntimeError as exc:
                error = exc
            finally:
                self._end_segment()
        try:
            for index, name in enumerate(("mic.wav", "remote.wav")):
                target = self._temp / name
                with wave.open(str(target), "wb") as output:
                    output.setnchannels(1)
                    output.setsampwidth(2)
                    output.setframerate(16000)
                    for paths in self._segments:
                        with wave.open(str(paths[index]), "rb") as part:
                            if (part.getnchannels(), part.getsampwidth(), part.getframerate()) != (1, 2, 16000):
                                raise RuntimeError("Некоректний формат запису.")
                            while data := part.readframes(65536):
                                output.writeframesraw(data)
            for name in ("mic.wav", "remote.wav"):
                (self._temp / name).replace(self.folder / name)
        except Exception as exc:
            # Keep all segments for recovery if reading or writing fails.
            location = self._temp
            self._temp = None
            self._segments.clear()
            self._state = "idle"
            raise RuntimeError(f"Не вдалося зібрати запис. Частини збережено в {location}.") from exc
        else:
            self._cleanup()
            self._state = "idle"
        if error:
            raise error

    def _cleanup(self):
        self._end_segment()
        if self._temp:
            shutil.rmtree(self._temp, ignore_errors=True)
        self._temp = None
        self._segments.clear()
