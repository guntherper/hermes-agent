"""Streaming PCM sink for Discord voice (48 kHz stereo s16le).

Turns provider PCM chunks (typically 24 kHz mono int16) into Discord-native
20 ms frames and feeds them to ``VoiceClient.play`` or the continuous mixer
without overlapping sentences.
"""

from __future__ import annotations

import array
import threading
from dataclasses import dataclass
from typing import Any, Optional, Tuple

from gateway.platforms.base import AudioFormat, StreamingTTSHandle

try:
    import discord
    _AudioSource = discord.AudioSource
except Exception:  # pragma: no cover - test doubles without discord.py
    class _AudioSource:  # type: ignore[no-redef]
        def cleanup(self) -> None:
            pass


DISCORD_RATE = 48000
DISCORD_CHANNELS = 2
DISCORD_WIDTH = 2
FRAME_MS = 20
SAMPLES_PER_FRAME = DISCORD_RATE * FRAME_MS // 1000  # 960
FRAME_SIZE = SAMPLES_PER_FRAME * DISCORD_CHANNELS * DISCORD_WIDTH  # 3840
SILENCE_FRAME = b"\x00" * FRAME_SIZE


def _repeat_frames(pcm: bytes, width: int, channels: int, factor: int) -> bytes:
    """Integer upsample by repeating each interleaved frame ``factor`` times."""
    if factor <= 1 or not pcm:
        return pcm
    frame = width * channels
    if frame <= 0 or len(pcm) % frame:
        return pcm
    out = bytearray()
    for i in range(0, len(pcm), frame):
        sample = pcm[i:i + frame]
        out.extend(sample * factor)
    return bytes(out)


def pcm_to_discord(
    pcm: bytes,
    fmt: AudioFormat,
    ratecv_state: Any = None,
) -> Tuple[bytes, Any]:
    """Convert a PCM chunk to 48 kHz stereo s16le. Keeps ``ratecv`` state.

    ``audioop`` is used for width conversion, non-s16 stereo packing, and
    non-integer resampling. Integer 24→48 kHz and s16 mono→stereo stay
    in pure Python (audioop.tostereo is gone in 3.13).
    """
    import audioop

    if not pcm:
        return b"", ratecv_state
    width = int(getattr(fmt, "sample_width", None) or DISCORD_WIDTH)
    channels = int(getattr(fmt, "channels", None) or 1)
    rate = int(getattr(fmt, "sample_rate", None) or DISCORD_RATE)

    if width != DISCORD_WIDTH:
        pcm = audioop.lin2lin(pcm, width, DISCORD_WIDTH)
        width = DISCORD_WIDTH
    if channels == 1:
        if width == 2:
            mono = array.array("h")
            mono.frombytes(pcm)
            stereo = array.array("h")
            stereo.extend(s for sample in mono for s in (sample, sample))
            pcm = stereo.tobytes()
        else:
            pcm = audioop.tostereo(pcm, width, 1, 1)
        channels = DISCORD_CHANNELS
    elif channels != DISCORD_CHANNELS:
        pcm = audioop.tomono(pcm, width, 0.5, 0.5)
        pcm = audioop.tostereo(pcm, width, 1, 1)
        channels = DISCORD_CHANNELS
    if rate != DISCORD_RATE and rate > 0:
        if DISCORD_RATE % rate == 0:
            pcm = _repeat_frames(pcm, width, channels, DISCORD_RATE // rate)
        else:
            pcm, ratecv_state = audioop.ratecv(
                pcm, width, channels, rate, DISCORD_RATE, ratecv_state,
            )
    return pcm, ratecv_state


class StreamingPCMSource(_AudioSource):
    """discord.py AudioSource that plays queued PCM without overlapping clips."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buf = bytearray()
        self._finished = False
        self._aborted = False
        self._drained = threading.Event()
        self._ratecv_state: Any = None

    @property
    def aborted(self) -> bool:
        return self._aborted

    def write_pcm(self, pcm: bytes, fmt: AudioFormat) -> None:
        """Append provider PCM after converting to Discord's frame format."""
        converted, self._ratecv_state = pcm_to_discord(pcm, fmt, self._ratecv_state)
        self.write(converted)

    def write(self, pcm_discord: bytes) -> None:
        with self._lock:
            if self._aborted or self._finished:
                return
            if pcm_discord:
                self._buf.extend(pcm_discord)

    def mark_finished(self) -> None:
        with self._lock:
            self._finished = True
            if self._aborted or not self._buf:
                self._drained.set()

    def abort(self) -> None:
        with self._lock:
            self._aborted = True
            self._finished = True
            self._buf.clear()
            self._drained.set()

    def is_opus(self) -> bool:
        return False

    def read(self) -> bytes:
        with self._lock:
            if self._aborted:
                return b""
            if len(self._buf) >= FRAME_SIZE:
                frame = bytes(self._buf[:FRAME_SIZE])
                del self._buf[:FRAME_SIZE]
                return frame
            if self._finished:
                if self._buf:
                    pad = FRAME_SIZE - len(self._buf)
                    frame = bytes(self._buf) + b"\x00" * pad
                    self._buf.clear()
                    return frame
                self._drained.set()
                return b""
            return SILENCE_FRAME

    def cleanup(self) -> None:
        # discord.py calls this when the player stops. Do not treat cleanup as
        # abort: finish() may still be draining the last frames.
        pass

    def wait_drained(self, timeout: float) -> bool:
        return self._drained.wait(timeout)


@dataclass
class DiscordStreamingTTSHandle(StreamingTTSHandle):
    """StreamingTTSHandle with Discord voice-session state."""

    guild_id: int = 0
    source: Optional[StreamingPCMSource] = None
    voice_client: Any = None
    receiver: Any = None
    mixer: Any = None
    closed: bool = False
