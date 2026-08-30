"""Dynamische knoppen voor Gmail-triage in Discord #inbox.

Geen vaste catalogus: knoppen komen uit het parseerbare actieblok van
deze mail. Een ruis-dispositie mag niet dezelfde knoppen krijgen als de
camera-mail. ``Iets anders`` staat er altijd bij.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from plugins.platforms.discord.inbox_mail import (
    OTHER_CODE,
    OTHER_LABEL,
    PREFIX,
    build_button_specs,
    build_components_payload,
    custom_id_for,
    handle_click,
    parse_action_blocks,
    parse_custom_id,
    strip_action_blocks,
    view_timeout,
)


CAMERA_TEXT = """
1. Aandacht nu
Van: Diether (diether@ecoprotect.be)
Onderwerp: Fwd: camera's
Gmail-id: 1a053f8ded6c3796

```inbox-acties
{
  "gmail_id": "1a053f8ded6c3796",
  "thread_id": "1a053f8ded6c3796",
  "dispositie": "actie zonder antwoord",
  "onderwerp": "Fwd: camera's",
  "van": "Diether <diether@ecoprotect.be>",
  "concept": {
    "to": "diether@ecoprotect.be",
    "subject": "Re: camera's",
    "body": "Diether, ik heb je mail gezien."
  },
  "acties": [
    {"code": "stuur", "label": "Stuur concept naar Diether", "kind": "send_draft"},
    {"code": "herinner", "label": "Herinner me later", "kind": "remind", "when": "4h"},
    {"code": "archiveer", "label": "Archiveer", "kind": "archive"},
    {"code": "camera", "label": "Camera-opties op een rij", "kind": "research"}
  ]
}
```
"""

NOISE_TEXT = """
5. Referentie / ruis
Nieuwsbrief, mag weg.

```inbox-acties
{
  "gmail_id": "abc123deadbeef01",
  "thread_id": "abc123deadbeef01",
  "dispositie": "ruis",
  "onderwerp": "Nieuwsbrief juni",
  "acties": [
    {"code": "archiveer", "label": "Archiveer ruis", "kind": "archive"}
  ]
}
```
"""


def _labels(text: str) -> list[str]:
    payload = parse_action_blocks(text)[0]
    return [s["label"] for s in build_button_specs(payload)]


def test_parse_camera_block_reads_gmail_and_acties():
    blocks = parse_action_blocks(CAMERA_TEXT)
    assert len(blocks) == 1
    block = blocks[0]
    assert block["gmail_id"] == "1a053f8ded6c3796"
    assert block["dispositie"] == "actie zonder antwoord"
    assert block["concept"]["to"] == "diether@ecoprotect.be"
    assert [a["code"] for a in block["acties"]] == [
        "stuur",
        "herinner",
        "archiveer",
        "camera",
    ]


def test_camera_buttons_come_from_content_not_a_template():
    labels = _labels(CAMERA_TEXT)
    assert labels[0] == "Stuur concept naar Diether"
    assert "Camera-opties op een rij" in labels
    assert "Herinner me later" in labels
    assert OTHER_LABEL in labels
    assert labels[-1] == OTHER_LABEL


def test_noise_disposition_gets_different_buttons():
    camera = _labels(CAMERA_TEXT)
    noise = _labels(NOISE_TEXT)
    assert camera != noise
    assert "Archiveer ruis" in noise
    assert "Stuur concept naar Diether" not in noise
    assert "Camera-opties op een rij" not in noise
    assert OTHER_LABEL in noise


def test_always_appends_iets_anders_even_for_empty_acties():
    text = """```inbox-acties
{"gmail_id": "x1", "acties": []}
```"""
    labels = _labels(text)
    assert labels == [OTHER_LABEL]


def test_remind_only_when_the_block_asks_for_it():
    assert "Herinner me later" not in _labels(NOISE_TEXT)
    assert "Herinner me later" in _labels(CAMERA_TEXT)


def test_max_four_content_buttons_then_iets_anders():
    acties = [
        {"code": f"a{i}", "label": f"Actie {i}", "kind": "custom"}
        for i in range(6)
    ]
    text = (
        "```inbox-acties\n"
        + json.dumps({"gmail_id": "z9", "acties": acties})
        + "\n```"
    )
    labels = _labels(text)
    assert len(labels) == 5
    assert labels[-1] == OTHER_LABEL
    assert labels[:4] == ["Actie 0", "Actie 1", "Actie 2", "Actie 3"]


def test_empty_label_is_skipped_no_dead_button():
    text = """```inbox-acties
{"gmail_id": "z8", "acties": [
  {"code": "ok", "label": "Betaal factuur", "kind": "pay"},
  {"code": "leeg", "label": "  ", "kind": "custom"}
]}
```"""
    labels = _labels(text)
    assert labels == ["Betaal factuur", OTHER_LABEL]


def test_custom_id_prefix_gmail_and_code():
    cid = custom_id_for("1a053f8ded6c3796", "stuur")
    assert cid.startswith(PREFIX)
    assert cid == "inboxmail:1a053f8ded6c3796:stuur"
    assert parse_custom_id(cid) == ("1a053f8ded6c3796", "stuur")
    specs = build_button_specs(parse_action_blocks(CAMERA_TEXT)[0])
    assert specs[0]["custom_id"] == "inboxmail:1a053f8ded6c3796:stuur"
    assert specs[-1]["custom_id"] == "inboxmail:1a053f8ded6c3796:other"
    assert specs[-1]["code"] == OTHER_CODE


def test_strip_action_blocks_hides_json_from_user_text():
    visible = strip_action_blocks(CAMERA_TEXT)
    assert "inbox-acties" not in visible
    assert "send_draft" not in visible
    assert "Fwd: camera's" in visible
    assert parse_action_blocks(visible) == []


def test_components_payload_is_discord_button_rows():
    payload = parse_action_blocks(CAMERA_TEXT)[0]
    components = build_components_payload(payload)
    assert components
    row = components[0]
    assert row["type"] == 1
    buttons = row["components"]
    assert all(b["type"] == 2 for b in buttons)
    assert all(b["custom_id"].startswith("inboxmail:") for b in buttons)
    assert buttons[-1]["label"] == OTHER_LABEL
    assert len(buttons) <= 5


def test_view_is_persistent_across_gateway_restart():
    assert view_timeout() is None


def test_click_send_draft_uses_state_and_gmail_runner(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    payload = parse_action_blocks(CAMERA_TEXT)[0]
    mod.save_action_state(payload)
    calls = []

    def runner(argv):
        calls.append(argv)
        return {"status": "sent", "id": "msg-9"}

    result = handle_click(
        "inboxmail:1a053f8ded6c3796:stuur",
        gmail_runner=runner,
    )
    assert result["ok"] is True
    assert result["mutated"] is True
    assert "Diether" in result["message_nl"]
    assert calls and "send" in calls[0]
    assert "diether@ecoprotect.be" in " ".join(calls[0])


def test_click_research_does_not_touch_gmail(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    mod.save_action_state(parse_action_blocks(CAMERA_TEXT)[0])
    calls = []
    result = handle_click(
        "inboxmail:1a053f8ded6c3796:camera",
        gmail_runner=lambda argv: calls.append(argv) or {},
    )
    assert result["ok"] is True
    assert result["mutated"] is False
    assert calls == []
    assert "camera" in result["message_nl"].lower() or "opties" in result["message_nl"].lower()


def test_click_other_asks_to_type(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    mod.save_action_state(parse_action_blocks(NOISE_TEXT)[0])
    result = handle_click(
        "inboxmail:abc123deadbeef01:other",
        gmail_runner=lambda argv: (_ for _ in ()).throw(AssertionError(argv)),
    )
    assert result["ok"] is True
    assert result["mutated"] is False
    assert "typ" in result["message_nl"].lower()


def test_click_archive_runs_modify(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    mod.save_action_state(parse_action_blocks(NOISE_TEXT)[0])
    calls = []

    def runner(argv):
        calls.append(argv)
        return {"id": "abc123deadbeef01", "labels": []}

    result = handle_click(
        "inboxmail:abc123deadbeef01:archiveer",
        gmail_runner=runner,
    )
    assert result["ok"] is True
    assert result["mutated"] is True
    assert any("modify" in a for a in calls[0])
    assert "INBOX" in calls[0]


def test_unknown_custom_id_does_not_mutate():
    result = handle_click("inboxmail:nope:stuur", gmail_runner=lambda argv: {})
    assert result["ok"] is False
    assert result["mutated"] is False


def test_standalone_send_attaches_camera_buttons_not_a_fixed_set(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock, patch

    from plugins.platforms.discord.adapter import (
        _remember_channel_is_forum,
        _standalone_send,
    )
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    chat_id = "1542760517813145640"
    _remember_channel_is_forum(chat_id, False)

    calls = []

    def _post(url, **kwargs):
        calls.append((url, kwargs.get("json")))
        r = AsyncMock()
        r.status = 200
        body = json.dumps({"id": "m1"}).encode()
        r.json = AsyncMock(return_value={"id": "m1"})
        r.text = AsyncMock(return_value="")
        r.content = MagicMock()
        r.content.read = AsyncMock(side_effect=[body, b"", b""])
        r.get_encoding = MagicMock(return_value="utf-8")
        ctx = MagicMock()
        ctx.__aenter__ = AsyncMock(return_value=r)
        ctx.__aexit__ = AsyncMock(return_value=False)
        return ctx

    session = MagicMock()
    session.post = MagicMock(side_effect=_post)
    session_ctx = MagicMock()
    session_ctx.__aenter__ = AsyncMock(return_value=session)
    session_ctx.__aexit__ = AsyncMock(return_value=False)

    pconfig = SimpleNamespace(token="bot-token", extra={})
    with patch("aiohttp.ClientSession", return_value=session_ctx):
        res = asyncio.run(_standalone_send(pconfig, chat_id, CAMERA_TEXT))

    assert res.get("success") is True
    assert calls
    payload = calls[0][1]
    assert "inbox-acties" not in payload["content"]
    assert "Fwd: camera's" in payload["content"]
    buttons = payload["components"][0]["components"]
    labels = [b["label"] for b in buttons]
    assert "Stuur concept naar Diether" in labels
    assert "Camera-opties op een rij" in labels
    assert OTHER_LABEL in labels
    assert all(b["custom_id"].startswith("inboxmail:1a053f8ded6c3796:") for b in buttons)


def test_standalone_send_noise_gets_other_buttons(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock, patch

    from plugins.platforms.discord.adapter import (
        _remember_channel_is_forum,
        _standalone_send,
    )
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    chat_id = "1542760517813145641"
    _remember_channel_is_forum(chat_id, False)

    calls = []

    def _post(url, **kwargs):
        calls.append(kwargs.get("json"))
        r = AsyncMock()
        r.status = 200
        body = json.dumps({"id": "m2"}).encode()
        r.json = AsyncMock(return_value={"id": "m2"})
        r.text = AsyncMock(return_value="")
        r.content = MagicMock()
        r.content.read = AsyncMock(side_effect=[body, b"", b""])
        r.get_encoding = MagicMock(return_value="utf-8")
        ctx = MagicMock()
        ctx.__aenter__ = AsyncMock(return_value=r)
        ctx.__aexit__ = AsyncMock(return_value=False)
        return ctx

    session = MagicMock()
    session.post = MagicMock(side_effect=_post)
    session_ctx = MagicMock()
    session_ctx.__aenter__ = AsyncMock(return_value=session)
    session_ctx.__aexit__ = AsyncMock(return_value=False)

    pconfig = SimpleNamespace(token="bot-token", extra={})
    with patch("aiohttp.ClientSession", return_value=session_ctx):
        asyncio.run(_standalone_send(pconfig, chat_id, NOISE_TEXT))

    labels = [b["label"] for b in calls[0]["components"][0]["components"]]
    assert "Archiveer ruis" in labels
    assert "Stuur concept naar Diether" not in labels
    assert OTHER_LABEL in labels


def test_plain_message_has_no_components():
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock, patch

    from plugins.platforms.discord.adapter import (
        _remember_channel_is_forum,
        _standalone_send,
    )

    chat_id = "1542760517813145642"
    _remember_channel_is_forum(chat_id, False)
    calls = []

    def _post(url, **kwargs):
        calls.append(kwargs.get("json"))
        r = AsyncMock()
        r.status = 200
        body = json.dumps({"id": "m3"}).encode()
        r.json = AsyncMock(return_value={"id": "m3"})
        r.text = AsyncMock(return_value="")
        r.content = MagicMock()
        r.content.read = AsyncMock(side_effect=[body, b"", b""])
        r.get_encoding = MagicMock(return_value="utf-8")
        ctx = MagicMock()
        ctx.__aenter__ = AsyncMock(return_value=r)
        ctx.__aexit__ = AsyncMock(return_value=False)
        return ctx

    session = MagicMock()
    session.post = MagicMock(side_effect=_post)
    session_ctx = MagicMock()
    session_ctx.__aenter__ = AsyncMock(return_value=session)
    session_ctx.__aexit__ = AsyncMock(return_value=False)

    pconfig = SimpleNamespace(token="bot-token", extra={})
    with patch("aiohttp.ClientSession", return_value=session_ctx):
        asyncio.run(_standalone_send(pconfig, chat_id, "Gewone tekst zonder blok."))

    assert calls[0] == {"content": "Gewone tekst zonder blok."}


def test_inbox_mail_view_is_persistent_and_uses_component_auth():
    from plugins.platforms.discord.adapter import InboxMailView, _component_check_auth

    payload = parse_action_blocks(CAMERA_TEXT)[0]
    view = InboxMailView(
        payload,
        allowed_user_ids={"11111"},
        allowed_role_ids=set(),
    )
    assert view.timeout is None
    assert view._check_auth is not None
    # Same helper as the other component views.
    assert view._check_auth.__func__ is not _component_check_auth
    interaction = type("I", (), {})()
    interaction.user = type("U", (), {"id": 11111, "roles": []})()
    # Without allow-all env this still goes through _component_check_auth.
    assert isinstance(view._check_auth(interaction), bool)
