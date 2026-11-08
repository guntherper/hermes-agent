"""Discord adapter streaming-TTS: zin-voor-zin PCM in een actieve VC.

Fake voice client, geen live Discord/ffmpeg/TTS. Covers:
- supports alleen met verbonden VC voor die chat
- geen VC → False (hele-file pad)
- begin/write/finish
- abort drop late chunks
- echo-preventie via receiver._paused
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from gateway.config import Platform, PlatformConfig
from gateway.platforms.base import AudioFormat, StreamingTTSHandle


def _make_adapter():
    from plugins.platforms.discord.adapter import DiscordAdapter

    config = PlatformConfig(enabled=True, extra={})
    config.token = "fake-token"
    adapter = object.__new__(DiscordAdapter)
    adapter.platform = Platform.DISCORD
    adapter.config = config
    adapter._client = MagicMock()
    adapter._voice_clients = {}
    adapter._voice_locks = {}
    adapter._voice_text_channels = {}
    adapter._voice_sources = {}
    adapter._voice_timeout_tasks = {}
    adapter._voice_receivers = {}
    adapter._voice_listen_tasks = {}
    adapter._voice_mixers = {}
    adapter._ambient_pcm_cache = None
    adapter._voice_fx_cfg = {
        "enabled": False,
        "lead_silence_ms": 0,
        "speech_gain": 1.0,
    }
    adapter._cancel_voice_timeout = MagicMock()
    adapter._reset_voice_timeout = MagicMock()
    adapter._playback_timeout_seconds = 120
    return adapter


def _connected_vc():
    vc = MagicMock()
    vc.is_connected.return_value = True
    vc.is_playing.return_value = False
    return vc


def _receiver():
    recv = MagicMock()
    recv._paused = False
    recv.pause.side_effect = lambda: setattr(recv, "_paused", True)
    recv.resume.side_effect = lambda: setattr(recv, "_paused", False)
    return recv


def _bind_voice(adapter, *, guild_id=111, chat_id="123"):
    vc = _connected_vc()
    recv = _receiver()
    adapter._voice_clients[guild_id] = vc
    adapter._voice_text_channels[guild_id] = int(chat_id)
    adapter._voice_receivers[guild_id] = recv
    return vc, recv


# ---------------------------------------------------------------------------
# supports_streaming_tts
# ---------------------------------------------------------------------------


class TestSupportsStreamingTts:
    def test_false_without_voice_session(self):
        adapter = _make_adapter()
        assert adapter.supports_streaming_tts("123", AudioFormat()) is False

    def test_false_when_chat_not_bound_to_guild(self):
        adapter = _make_adapter()
        _bind_voice(adapter, guild_id=111, chat_id="123")
        assert adapter.supports_streaming_tts("999", AudioFormat()) is False

    def test_false_when_vc_disconnected(self):
        adapter = _make_adapter()
        vc, _recv = _bind_voice(adapter)
        vc.is_connected.return_value = False
        assert adapter.supports_streaming_tts("123", AudioFormat()) is False

    def test_true_when_vc_connected_for_chat(self):
        adapter = _make_adapter()
        _bind_voice(adapter, guild_id=111, chat_id="123")
        assert adapter.supports_streaming_tts("123", AudioFormat()) is True

    def test_true_when_thread_chat_id_and_guild_vc_active(self):
        """Thread chat_id must resolve to the guild VC, not only the bound parent."""
        adapter = _make_adapter()
        parent_id = "123"
        thread_id = "1542049677556584539"
        guild_id = 111
        _bind_voice(adapter, guild_id=guild_id, chat_id=parent_id)

        thread = MagicMock()
        thread.id = int(thread_id)
        thread.parent_id = int(parent_id)
        thread.guild = MagicMock()
        thread.guild.id = guild_id
        client = adapter._client
        assert client is not None
        client.get_channel.return_value = thread

        assert adapter.supports_streaming_tts(thread_id, AudioFormat()) is True

    def test_false_when_thread_chat_id_without_vc(self):
        adapter = _make_adapter()
        thread_id = "1542049677556584539"
        thread = MagicMock()
        thread.id = int(thread_id)
        thread.parent_id = 123
        thread.guild = MagicMock()
        thread.guild.id = 111
        client = adapter._client
        assert client is not None
        client.get_channel.return_value = thread

        assert adapter.supports_streaming_tts(thread_id, AudioFormat()) is False


# ---------------------------------------------------------------------------
# begin / write / finish
# ---------------------------------------------------------------------------


class TestBeginWriteFinish:
    @pytest.mark.asyncio
    async def test_begin_write_finish_pauses_receiver_and_plays_pcm(self):
        adapter = _make_adapter()
        vc, recv = _bind_voice(adapter)
        captured = {}

        def _play(source, after=None, **_kwargs):
            captured["source"] = source
            captured["after"] = after
            vc.is_playing.return_value = True

        vc.play.side_effect = _play

        fmt = AudioFormat(sample_rate=24000, channels=1, sample_width=2)
        handle = await adapter.begin_streaming_tts("123", fmt)
        assert handle is not None
        assert isinstance(handle, StreamingTTSHandle)
        assert recv._paused is True
        assert "source" in captured
        vc.play.assert_called_once()

        # 40 ms of 24 kHz mono s16 → two 20 ms Discord frames after upsample.
        chunk = b"\x01\x00" * 960  # 960 samples = 40 ms @ 24 kHz
        await adapter.write_streaming_tts(handle, chunk)
        source = captured["source"]
        frame1 = source.read()
        frame2 = source.read()
        assert len(frame1) == 3840
        assert len(frame2) == 3840
        # Sequential frames, not mixed/overlapped: both come from the same
        # buffer in order. Silence would be all zeros; this chunk is not.
        assert frame1 != b"\x00" * 3840
        assert frame2 != b"\x00" * 3840

        vc.is_playing.return_value = False
        await adapter.finish_streaming_tts(handle)
        assert recv._paused is False

        # Idempotent finish
        await adapter.finish_streaming_tts(handle)
        assert recv._paused is False

    @pytest.mark.asyncio
    async def test_begin_returns_none_without_vc(self):
        adapter = _make_adapter()
        handle = await adapter.begin_streaming_tts("123", AudioFormat())
        assert handle is None


# ---------------------------------------------------------------------------
# abort drops late chunks
# ---------------------------------------------------------------------------


class TestAbortDropsLateChunks:
    @pytest.mark.asyncio
    async def test_abort_drops_late_writes_and_resumes_receiver(self):
        adapter = _make_adapter()
        vc, recv = _bind_voice(adapter)
        captured = {}

        def _play(source, after=None, **_kwargs):
            captured["source"] = source

        vc.play.side_effect = _play
        vc.stop = MagicMock()

        fmt = AudioFormat(sample_rate=24000, channels=1, sample_width=2)
        handle = await adapter.begin_streaming_tts("123", fmt)
        assert handle is not None
        assert recv._paused is True

        chunk = b"\x01\x00" * 480
        await adapter.write_streaming_tts(handle, chunk)

        await adapter.abort_streaming_tts(handle, error="test abort")
        assert handle.aborted is True
        assert recv._paused is False

        source = captured["source"]
        # After abort the player must stop; late PCM is dropped.
        late = b"\x7f\x00" * 480
        await adapter.write_streaming_tts(handle, late)
        frame = source.read()
        assert frame == b"" or frame == b"\x00" * 3840 or len(frame) == 0

        # Idempotent abort
        await adapter.abort_streaming_tts(handle, error="again")
        assert handle.aborted is True
        assert recv._paused is False


class TestFinishInterruptedAndWriteErrors:
    @pytest.mark.asyncio
    async def test_write_convert_error_does_not_swallow(self):
        adapter = _make_adapter()
        vc, recv = _bind_voice(adapter)
        vc.play.side_effect = lambda source, after=None, **_k: None
        handle = await adapter.begin_streaming_tts("123", AudioFormat())
        assert handle is not None
        handle.source.write_pcm = MagicMock(side_effect=RuntimeError("bad pcm"))
        with pytest.raises(RuntimeError, match="bad pcm"):
            await adapter.write_streaming_tts(handle, b"\x01\x00")

    @pytest.mark.asyncio
    async def test_finish_interrupted_skips_wait_drained(self):
        adapter = _make_adapter()
        vc, recv = _bind_voice(adapter)
        vc.play.side_effect = lambda source, after=None, **_k: None
        handle = await adapter.begin_streaming_tts("123", AudioFormat())
        assert handle is not None
        waited = {"n": 0}

        def _wait(_timeout):
            waited["n"] += 1
            return True

        handle.source.wait_drained = _wait
        await adapter.finish_streaming_tts(handle, interrupted=True)
        assert waited["n"] == 0

    @pytest.mark.asyncio
    async def test_finish_skips_wait_when_mixer_not_reading(self):
        adapter = _make_adapter()
        vc, recv = _bind_voice(adapter)
        mixer = MagicMock()
        mixer.speech_active = False
        adapter._voice_mixers[111] = mixer
        mixer.play_speech_source = MagicMock()
        handle = await adapter.begin_streaming_tts("123", AudioFormat())
        assert handle is not None
        waited = {"n": 0}
        handle.source.wait_drained = lambda _t: waited.__setitem__("n", waited["n"] + 1) or True
        await adapter.finish_streaming_tts(handle)
        assert waited["n"] == 0
