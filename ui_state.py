"""UI-independent recording clock and history helpers."""
import time
from pathlib import Path


class SessionClock:
    def __init__(self, now=time.monotonic):
        self.now = now
        self.reset()

    def reset(self):
        self.state = "idle"
        self.elapsed = 0.0
        self.since = None

    def start(self):
        if self.state != "idle":
            raise ValueError("Already started")
        self.elapsed = 0.0
        self.since = self.now()
        self.state = "recording"

    def pause(self):
        if self.state != "recording":
            raise ValueError("Not recording")
        self.elapsed += self.now() - self.since
        self.since = None
        self.state = "paused"

    def resume(self):
        if self.state != "paused":
            raise ValueError("Not paused")
        self.since = self.now()
        self.state = "recording"

    def display(self):
        seconds = int(self.elapsed + (self.now() - self.since if self.since is not None else 0))
        hours, rem = divmod(seconds, 3600)
        minutes, seconds = divmod(rem, 60)
        return f"{hours:02}:{minutes:02}:{seconds:02}" if hours else f"{minutes:02}:{seconds:02}"


def meeting_folders(root: Path):
    if not root.exists():
        return []
    return sorted((p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")), reverse=True)
