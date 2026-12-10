"""Local raw wake detection and echo-cancelled conversation audio, kept in RAM."""
import audioop
import os
from collections import deque
import queue
import select
import subprocess
import threading
import time


def remove_dc(pcm):
    """Remove the I2S microphone's DC offset before measuring or detecting speech."""
    return audioop.bias(pcm, 2, -audioop.avg(pcm, 2)) if pcm else pcm


class AudioHub:
    def __init__(self, source="mirror_voice_mic", threshold=0.5):
        import numpy as np
        import openwakeword
        from openwakeword.model import Model
        self.np = np
        model_path = openwakeword.MODELS["hey_jarvis"]["model_path"].replace(".onnx", ".tflite")
        self.model = Model(wakeword_models=[model_path], inference_framework="tflite")
        self.threshold = threshold
        self.wake = threading.Event()
        self.stopping = threading.Event()
        self.guard = threading.Lock()
        self.active = False
        self.subscriber = None
        self.dropped_chunks = 0
        self.recent = deque(maxlen=20)  # 400 ms; kept only in RAM.
        self.error = None
        self.score = 0
        self.last_chunk = time.monotonic()
        self.last_raw_chunk = self.last_chunk
        self.last_signal = self.last_chunk
        self.rms = 0
        self.raw_rms = 0
        self.raw_signal_seconds = 0
        # PulseAudio's echo canceller can output zeros after its playback clock
        # suspends. Keep the reference clock alive with silence, never a tone.
        try:
            with open('/dev/zero', 'rb') as silence:
                self.keepalive = subprocess.Popen([
                    'paplay', '--raw', '--format=s16le', '--rate=24000',
                    '--channels=1', '--latency-msec=100',
                    '--device=mirror_voice_speaker', '--stream-name=MirrorWakeClock'
                ], stdin=silence, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.capture = subprocess.Popen(["parec", "--raw", "--format=s16le", "--rate=24000", "--channels=1", "--latency-msec=40", "--device=" + source], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            self.filter = subprocess.Popen(["sox", "--buffer", "1024", "-q", "-t", "raw", "-e", "signed-integer", "-b", "16", "-L", "-r", "24000", "-c", "1", "-", "-t", "raw", "-e", "signed-integer", "-b", "16", "-L", "-", "highpass", "80", "gain", "12"], stdin=self.capture.stdout, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
            self.capture.stdout.close()
            self.raw_capture = subprocess.Popen([
                'parec', '--raw', '--format=s16le', '--rate=24000', '--channels=1',
                '--latency-msec=40', '--device=mirror_microphone'
            ], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
            os.set_blocking(self.raw_capture.stdout.fileno(), False)
        except BaseException:
            for name in ('keepalive', 'capture', 'filter', 'raw_capture'):
                process = getattr(self, name, None)
                if process is not None:
                    if process.poll() is None:
                        process.kill()
                    process.wait(timeout=2)
                    if process.stdout:
                        process.stdout.close()
            raise
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def subscribe(self):
        with self.guard:
            if self.subscriber is not None:
                raise RuntimeError("A voice session already owns the microphone stream.")
            result = queue.Queue(maxsize=100)  # Roughly 2s; discard stale audio under pressure.
            self.dropped_chunks = 0
            for chunk in self.recent:
                result.put_nowait(chunk)
            self.subscriber = result
            self.active = True
            self.wake.clear()
            return result

    def unsubscribe(self, subscriber):
        with self.guard:
            if self.subscriber is subscriber:
                self.subscriber = None
                self.active = False
                self.recent.clear()
                self.wake.clear()

    def health_error(self, now=None):
        now = time.monotonic() if now is None else now
        if self.error:
            return self.error
        if not self.thread.is_alive() or now - self.last_chunk > 5:
            return "Wake detector stopped processing microphone audio."
        if now - self.last_raw_chunk > 5:
            return "The wake-word microphone stream stopped."
        if now - self.last_signal > 10 and self.raw_signal_seconds > 1:
            return "The echo-cancellation microphone is returning digital silence."
        if self.keepalive.poll() is not None:
            return "The echo-cancellation reference clock stopped."
        return None

    def _run(self):
        resample_state = None
        frames = bytearray()
        was_active = False
        cooldown = time.monotonic() + 2
        try:
            while not self.stopping.is_set():
                if not select.select([self.filter.stdout], [], [], 3)[0]:
                    raise RuntimeError("The local microphone pipeline stalled.")
                chunk = self.filter.stdout.read(960)
                if not chunk:
                    raise RuntimeError("The local microphone pipeline ended.")
                self.last_chunk = time.monotonic()
                self.rms = audioop.rms(chunk, 2)
                try:
                    raw = os.read(self.raw_capture.stdout.fileno(), 8192)
                except BlockingIOError:
                    raw = b''
                if raw:
                    self.last_raw_chunk = self.last_chunk
                    raw = remove_dc(raw)
                    self.raw_rms = audioop.rms(raw, 2)
                    if self.raw_rms > 80:
                        self.raw_signal_seconds += len(raw) / 48000
                if self.rms:
                    self.last_signal = self.last_chunk
                    self.raw_signal_seconds = 0
                # Quiet rooms can legitimately become all-zero after noise
                # suppression. Recover only with evidence of sound upstream.
                if self.last_chunk - self.last_signal > 10 and self.raw_signal_seconds > 1:
                    raise RuntimeError("The echo-cancellation microphone is returning digital silence.")
                if self.keepalive.poll() is not None:
                    raise RuntimeError("The echo-cancellation reference clock stopped.")
                with self.guard:
                    self.recent.append(chunk)
                    active = self.active
                    target = self.subscriber
                    if target is not None:
                        if target.full():
                            try:
                                target.get_nowait()
                                self.dropped_chunks += 1
                            except queue.Empty:
                                pass
                        target.put_nowait(chunk)
                if active:
                    was_active = True
                    frames.clear()
                    continue
                if was_active:
                    self.model.reset()
                    frames.clear()
                    cooldown = time.monotonic() + 1.5
                    was_active = False
                # Listen upstream of echo cancellation for activation. AEC is
                # optimized for conversations and can suppress distant wake
                # words. Keep using the echo-cancelled stream for the session.
                if not raw:
                    continue
                wake_chunk = audioop.mul(raw, 2, 4)
                converted, resample_state = audioop.ratecv(wake_chunk, 2, 1, 24000, 16000, resample_state)
                frames.extend(converted)
                while len(frames) >= 2560:  # openWakeWord's 80ms / 1280-sample input.
                    frame = bytes(frames[:2560])
                    del frames[:2560]
                    predictions = self.model.predict(self.np.frombuffer(frame, dtype=self.np.int16))
                    self.score = float(next(iter(predictions.values())))
                    if self.score >= self.threshold and time.monotonic() >= cooldown:
                        self.wake.set()
                        cooldown = time.monotonic() + 3
        except Exception as error:
            self.error = str(error)

    def close(self):
        self.stopping.set()
        for process in (self.filter, self.capture, self.keepalive, self.raw_capture):
            if process.poll() is None:
                process.terminate()
        self.thread.join(timeout=3)
        for process in (self.filter, self.capture, self.keepalive, self.raw_capture):
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            if process.stdout:
                process.stdout.close()
