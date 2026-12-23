"""Capture what your speakers play (the other person on Zoom/Meet/Teams) and split it
into utterances using a simple energy-based voice activity detector (no GPU, no torch)."""
import io
import threading
import time
import wave
from typing import Callable

import numpy as np

TARGET_RATE = 16000  # speech-to-text works best on 16 kHz mono


def _open_loopback():
    """Open a WASAPI loopback stream on the default speakers (Windows only)."""
    import pyaudiowpatch as pyaudio

    pa = pyaudio.PyAudio()
    wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
    speakers = pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
    if not speakers.get("isLoopbackDevice"):
        for loopback in pa.get_loopback_device_info_generator():
            if speakers["name"] in loopback["name"]:
                speakers = loopback
                break
        else:
            pa.terminate()
            raise RuntimeError("No loopback device found for your default speakers.")

    rate = int(speakers["defaultSampleRate"])
    channels = max(1, int(speakers["maxInputChannels"]))
    frames = int(rate * 0.03)  # 30 ms blocks
    stream = pa.open(
        format=pyaudio.paInt16,
        channels=channels,
        rate=rate,
        input=True,
        input_device_index=speakers["index"],
        frames_per_buffer=frames,
    )
    return pa, stream, rate, channels, frames


def _to_mono_16k(raw: bytes, rate: int, channels: int) -> np.ndarray:
    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    if rate != TARGET_RATE and len(samples):
        new_len = int(len(samples) * TARGET_RATE / rate)
        samples = np.interp(
            np.linspace(0, len(samples) - 1, new_len), np.arange(len(samples)), samples
        )
    return samples


def to_wav_bytes(samples: np.ndarray, rate: int = TARGET_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(np.clip(samples, -32768, 32767).astype(np.int16).tobytes())
    return buf.getvalue()


class LoopbackListener:
    """Background thread: records speaker output and calls `on_utterance(wav_bytes)`
    each time someone finishes speaking (silence longer than `silence_seconds`)."""

    def __init__(
        self,
        on_utterance: Callable[[bytes], None],
        on_level: Callable[[float], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        silence_seconds: float = 1.0,
        min_speech_seconds: float = 0.8,
        max_utterance_seconds: float = 45.0,
    ):
        self.on_utterance = on_utterance
        self.on_level = on_level
        self.on_error = on_error
        self.silence_seconds = silence_seconds
        self.min_speech_seconds = min_speech_seconds
        self.max_utterance_seconds = max_utterance_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _run(self) -> None:
        try:
            pa, stream, rate, channels, frames = _open_loopback()
        except Exception as e:  # noqa: BLE001
            if self.on_error:
                self.on_error(f"Could not capture system audio: {e}")
            return

        block_seconds = frames / rate
        noise_floor = 120.0       # adapts to background noise
        speech: list[np.ndarray] = []
        speaking = False
        silent_for = 0.0
        speech_time = 0.0
        last_level_emit = 0.0
        peak = 0.0

        try:
            while not self._stop.is_set():
                # WASAPI loopback delivers NO data while nothing is playing, so a blocking
                # read would wait forever and the pause after a question would never be
                # noticed. Poll instead, and treat "no data" as a block of silence.
                if stream.get_read_available() < frames:
                    time.sleep(block_seconds)
                    block = np.zeros(0, dtype=np.float32)
                    rms = 0.0
                else:
                    raw = stream.read(frames, exception_on_overflow=False)
                    block = _to_mono_16k(raw, rate, channels)
                    rms = float(np.sqrt(np.mean(block ** 2))) if len(block) else 0.0
                threshold = max(300.0, noise_floor * 3.0)
                is_voice = rms > threshold

                if not is_voice:
                    noise_floor = 0.95 * noise_floor + 0.05 * rms

                peak = max(peak, rms)
                now = time.monotonic()
                if self.on_level and now - last_level_emit > 0.1:
                    self.on_level(min(1.0, peak / 3000.0))  # loudest since last update
                    last_level_emit, peak = now, 0.0

                if is_voice:
                    speaking = True
                    silent_for = 0.0
                    speech_time += block_seconds
                    speech.append(block)
                elif speaking:
                    silent_for += block_seconds
                    speech.append(block)  # keep short pauses inside a sentence

                total = len(speech) * block_seconds
                if speaking and (silent_for >= self.silence_seconds or total >= self.max_utterance_seconds):
                    if speech_time >= self.min_speech_seconds:
                        self.on_utterance(to_wav_bytes(np.concatenate(speech)))
                    speech, speaking, silent_for, speech_time = [], False, 0.0, 0.0
        except Exception as e:  # noqa: BLE001
            if self.on_error:
                self.on_error(f"Audio capture stopped: {e}")
        finally:
            try:
                stream.stop_stream()
                stream.close()
            finally:
                pa.terminate()
