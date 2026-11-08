"""Tests for ~/.hermes/scripts/gemini_live_stt.py (loaded by path, not as a package)."""

from __future__ import annotations

import importlib.util
import json
import logging
from pathlib import Path

import numpy as np
import pytest

from hermes_constants import get_hermes_home


def _helper_path() -> Path:
    candidates = [
        get_hermes_home() / "scripts" / "gemini_live_stt.py",
        Path("/home/gunther/.hermes/scripts/gemini_live_stt.py"),
    ]
    for path in candidates:
        if path.is_file():
            return path
    raise FileNotFoundError("gemini_live_stt.py not found in Hermes scripts/")


def _load_helper():
    path = _helper_path()
    spec = importlib.util.spec_from_file_location("gemini_live_stt_under_test", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def helper():
    return _load_helper()


def test_pcm48_stereo_0_3s_downsamples_to_16k_mono_length_div6(helper):
    """0.3 s of 48 kHz stereo s16le (multiple of 3 frames) → 16 kHz mono, length /6."""
    n_frames = int(48000 * 0.3)  # 14400, divisible by 3
    assert n_frames % 3 == 0
    pcm = np.zeros((n_frames, 2), dtype=np.int16)
    pcm[:, 0] = 1200
    pcm[:, 1] = -400
    leftover = bytearray()
    out = helper.pcm48_stereo_s16le_to_16k_mono(pcm.tobytes(), leftover)
    assert len(out) == len(pcm.tobytes()) // 6
    mono = np.frombuffer(out, dtype=np.int16)
    assert mono.dtype == np.int16
    assert mono.size == n_frames // 3
    assert leftover == bytearray()


def test_pcm48_leftover_incomplete_frames_carry_to_next_call(helper):
    """Incomplete stereo frames stay in leftover and land in the next call."""
    # One stereo frame = 4 bytes. Three frames → one 16 kHz mono sample (2 bytes).
    two_frames = np.array([[1000, 2000], [1000, 2000]], dtype=np.int16).tobytes()
    leftover = bytearray()
    first = helper.pcm48_stereo_s16le_to_16k_mono(two_frames, leftover)
    assert first == b""
    assert len(leftover) == 8

    one_frame = np.array([[1000, 2000]], dtype=np.int16).tobytes()
    second = helper.pcm48_stereo_s16le_to_16k_mono(one_frame, leftover)
    assert len(second) == 2
    assert leftover == bytearray()
    mono = np.frombuffer(second, dtype=np.int16)
    assert mono.dtype == np.int16
    assert mono.size == 1


def test_merge_transcript_prefix_replace_and_append_with_space(helper):
    merge = helper._merge_transcript
    assert merge("", "hallo") == "hallo"
    assert merge("hallo", "hallo wereld") == "hallo wereld"
    assert merge("hallo", "daar") == "hallo daar"


def test_helper_logger_name_matches_gateway_filter(helper):
    """Helper logs must hit gateway.log (hermes_plugins / plugins.platforms)."""
    from hermes_logging import COMPONENT_PREFIXES

    prefixes = COMPONENT_PREFIXES["gateway"]
    assert any(helper.logger.name.startswith(p) for p in prefixes)
    assert "gemini_live_stt" not in helper.logger.name.split(".")[0]


def test_try_build_bridge_missing_key_returns_none_and_warns(helper, monkeypatch, caplog):
    """No process env and no load_env key → None, with gemini-live: warning."""
    import logging

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(helper, "discord_live_stt_enabled", lambda config=None: True)
    monkeypatch.setattr("hermes_cli.config.load_env", lambda: {})
    with caplog.at_level(logging.WARNING):
        result = helper.try_build_bridge()
    assert result is None
    assert any(
        "gemini-live:" in rec.getMessage() and "GEMINI_API_KEY" in rec.getMessage()
        for rec in caplog.records
    )


def test_try_build_bridge_uses_load_env_when_os_environ_empty(helper, monkeypatch):
    """File STT uses env_passthrough; live must also accept load_env()."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(helper, "discord_live_stt_enabled", lambda config=None: True)
    monkeypatch.setattr(
        "hermes_cli.config.load_env",
        lambda: {"GEMINI_API_KEY": "test-live-key-from-dotenv"},
    )
    result = helper.try_build_bridge()
    assert result is not None
    assert result._api_key == "test-live-key-from-dotenv"


def _nl_config(language: str = "nl") -> dict:
    return {"stt": {"providers": {"gemini": {"language": language}}}}


def test_live_language_from_stt_config_nl_is_list_with_nl_nl_and_en_us(helper):
    """Configured `nl` must bias live STT to Dutch and English, never solo auto."""
    codes = helper.live_language_from_stt_config(_nl_config("nl"))
    assert isinstance(codes, list)
    assert "nl-NL" in codes
    assert "en-US" in codes
    assert "de-DE" not in codes
    assert "de" not in codes
    assert codes[0] == "nl-NL"


def test_live_language_from_stt_config_never_empty_auto_detect(helper):
    """Empty languageCodes triggers auto-detect (picked German). Always send a list."""
    codes = helper.live_language_from_stt_config({"stt": {}})
    assert isinstance(codes, list)
    assert codes, "empty languageCodes is solo auto-detect"
    assert "nl-NL" in codes
    assert "en-US" in codes


def test_live_language_from_stt_config_comma_nl_en(helper):
    codes = helper.live_language_from_stt_config(_nl_config("nl,en"))
    assert isinstance(codes, list)
    assert "nl-NL" in codes
    assert "en-US" in codes
    assert len([c for c in codes if c in {"nl-NL", "en-US"}]) == 2


def test_live_language_from_stt_config_nl_be_maps_to_nl_nl_not_nl_be(helper):
    codes = helper.live_language_from_stt_config(_nl_config("nl-BE"))
    assert "nl-NL" in codes
    assert "nl-BE" not in codes
    assert "en-US" in codes


def test_user_live_session_language_codes_is_flat_list(helper):
    """Setup must send languageCodes: [nl-NL, en-US], not a nested list."""
    sess = helper.UserLiveSession("k", language=["nl-NL", "en-US"])
    codes = getattr(sess, "_language_codes", None)
    if codes is None:
        raw = getattr(sess, "_language")
        codes = [raw]
    assert codes == ["nl-NL", "en-US"]
    assert all(isinstance(c, str) for c in codes)


def test_gemini_live_bridge_passes_config_language_codes(helper, monkeypatch):
    monkeypatch.setattr(
        helper,
        "live_language_from_stt_config",
        lambda config=None: ["nl-NL", "en-US"],
    )
    monkeypatch.setattr(helper, "discord_live_stt_enabled", lambda config=None: True)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    bridge = helper.try_build_bridge()
    assert bridge is not None
    codes = getattr(bridge, "_language_codes", None)
    if codes is None:
        codes = getattr(bridge, "_language")
        if isinstance(codes, str):
            codes = [codes]
    assert "nl-NL" in codes
    assert "en-US" in codes
    sess = bridge._session(1, 2)
    sess_codes = getattr(sess, "_language_codes", None)
    if sess_codes is None:
        raw = getattr(sess, "_language")
        sess_codes = [raw]
    assert sess_codes == ["nl-NL", "en-US"]
    assert all(isinstance(c, str) for c in sess_codes)


def test_transcribe_script_language_codes_nl_and_en_us():
    """File STT must send language_codes [nl-NL, en-US] via jq --argjson, not auto."""
    import json
    import os
    import subprocess

    script = Path("/home/gunther/.hermes/scripts/gemini_transcribe.sh")
    assert script.is_file()
    env = os.environ.copy()
    env.pop("GEMINI_API_KEY", None)
    proc = subprocess.run(
        [str(script), "--language-codes", "nl"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    codes = json.loads(proc.stdout.strip())
    assert isinstance(codes, list)
    assert "nl-NL" in codes
    assert "en-US" in codes
    assert codes, "empty language_codes is solo auto-detect"
    text = script.read_text(encoding="utf-8")
    assert "--argjson" in text
    assert 'language_codes\\":[\\"$LANG_HINT\\"]' not in text


class _FakeLiveWS:
    """Minimal websocket: drain incoming JSON strings, record sends."""

    def __init__(self, incoming=None):
        self._incoming = list(incoming or [])
        self.sent = []

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._incoming:
            raise StopAsyncIteration
        return self._incoming.pop(0)

    async def send(self, data):
        self.sent.append(data)

    async def close(self):
        pass


def _transcription_raw(text: str, finished=None) -> str:
    body = {"text": text}
    if finished is not None:
        body["finished"] = finished
    return json.dumps({"serverContent": {"inputTranscription": body}})


async def _session_after_recv(helper, messages):
    sess = helper.UserLiveSession("k")
    ws = _FakeLiveWS(messages)
    sess._ws = ws
    await sess._recv_loop()
    return sess, ws


@pytest.mark.asyncio
async def test_finalize_keeps_text_queued_before_stream_end(helper):
    """Finished text that arrived while speaking must survive finalize()."""
    sess, ws = await _session_after_recv(
        helper, [_transcription_raw("hallo wereld", finished=True)]
    )
    text = await sess.finalize(timeout=0.05)
    assert text == "hallo wereld"
    assert any("audioStreamEnd" in s for s in ws.sent)


@pytest.mark.asyncio
async def test_finalize_final_overwrites_interim(helper):
    """Interim must not stick around once a finished transcript arrives."""
    sess, _ws = await _session_after_recv(
        helper,
        [
            _transcription_raw("hmm", finished=False),
            _transcription_raw("hallo daar", finished=True),
        ],
    )
    text = await sess.finalize(timeout=0.05)
    assert text == "hallo daar"
    assert "hmm" not in text


@pytest.mark.asyncio
async def test_finalize_timeout_returns_earlier_text_not_empty(helper, caplog):
    """No second final after stream-end: keep during-speech text, not \"\"."""
    sess, _ws = await _session_after_recv(
        helper, [_transcription_raw("tijdens spreken", finished=False)]
    )
    with caplog.at_level(logging.INFO):
        text = await sess.finalize(timeout=0.05)
    assert text == "tijdens spreken"
    assert any(
        "gemini-live:" in rec.getMessage()
        and "during speech" in rec.getMessage().lower()
        for rec in caplog.records
    )


@pytest.mark.asyncio
async def test_finalize_true_empty_returns_empty(helper, caplog):
    """Connected but no audio of meaning → \"\" so the adapter can file-fallback."""
    sess = helper.UserLiveSession("k")
    sess._ws = _FakeLiveWS()
    with caplog.at_level(logging.WARNING):
        text = await sess.finalize(timeout=0.05)
    assert text == ""
    assert any(
        "gemini-live:" in rec.getMessage() and "empty" in rec.getMessage().lower()
        for rec in caplog.records
    )


@pytest.mark.asyncio
async def test_finalize_dead_connect_keeps_during_speech_text(helper):
    """A dead websocket after text arrived must still return that text."""
    sess, _ws = await _session_after_recv(
        helper, [_transcription_raw("nog tekst", finished=True)]
    )
    sess._ws = None
    text = await sess.finalize(timeout=0.05)
    assert text == "nog tekst"
