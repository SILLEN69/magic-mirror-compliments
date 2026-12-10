"""Local visual telemetry and an owner-only Unix control socket. No API keys."""
import json
import os
from pathlib import Path
import socket
import stat
import threading
import time

enabled = False
_lock = threading.Lock()
_output_closed = False
latest = {"type": "visual", "state": "idle", "active": False, "level": 0}
health = {}


def emit(event):
    global latest, health, _output_closed
    if event.get("type") == "visual":
        latest = dict(event)
    if event.get("type") == "health":
        health = dict(event)
    if enabled and not _output_closed:
        with _lock:
            try:
                print(json.dumps(event, separators=(",", ":")), flush=True)
            except (BrokenPipeError, OSError):
                _output_closed = True


def idle():
    emit({"type": "visual", "state": "idle", "active": False, "level": 0})


class Visual:
    def __init__(self):
        self.ready = False
        self.input_level = self.output_level = 0
        self.input_until = self.output_until = 0
        self.waiting = False
        self.last_tick = 0
        self.state = "connecting"
        self.guard = threading.Lock()
        self.closed = False
        emit({"type": "visual", "state": "connecting", "active": True, "level": 0})

    def connected(self):
        with self.guard:
            self.ready = True
        self.tick(force=True)

    def input(self, rms, now=None):
        now = time.monotonic() if now is None else now
        with self.guard:
            self.input_level = min(1, rms / 2400)
            if rms > 150:
                self.input_until = now + 0.4
                self.waiting = True

    def output(self, rms, now=None):
        now = time.monotonic() if now is None else now
        with self.guard:
            self.output_level = min(1, rms / 5000)
            if rms > 65:
                # Include the short PulseAudio/device playback tail.
                self.output_until = now + 0.22
                self.waiting = False

    def thinking(self):
        with self.guard:
            self.waiting = True

    def tick(self, force=False, now=None):
        now = time.monotonic() if now is None else now
        with self.guard:
            if self.closed:
                return
            if not force and now - self.last_tick < 0.1:
                return
            self.last_tick = now
            if not self.ready:
                state, level = "connecting", 0
            elif now < self.output_until:
                state, level = "speaking", self.output_level
            elif now < self.input_until:
                state, level = "listening", self.input_level
            elif self.waiting:
                state, level = "thinking", 0
            else:
                state, level = "listening", 0
            self.state = state
        emit({"type": "visual", "state": state, "active": True, "level": round(level, 4)})

    def close(self):
        with self.guard:
            self.closed = True
        idle()


class LocalControl:
    """SSH/local testing and control; never bound to a network address."""
    def __init__(self):
        self.path = Path("/run/user") / str(os.getuid()) / "mirror-assistant-control.sock"
        if self.path.exists():
            info = self.path.lstat()
            if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
                raise RuntimeError("Unexpected file at assistant control socket path.")
            self.path.unlink()
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.socket.bind(str(self.path))
        os.chmod(self.path, 0o600)
        self.socket.listen(2)
        self.socket.setblocking(False)

    def poll(self):
        try:
            connection, _ = self.socket.accept()
        except BlockingIOError:
            return None
        with connection:
            connection.settimeout(0.05)
            try:
                request = json.loads(connection.recv(1024))
                action = request.get("action")
                if action not in ("wake", "stop", "status"):
                    action = None
                connection.sendall(json.dumps({"ok": action is not None, **latest, "health": health}).encode())
                return action
            except (OSError, ValueError, AttributeError):
                return None

    def close(self):
        self.socket.close()
        self.path.unlink(missing_ok=True)
