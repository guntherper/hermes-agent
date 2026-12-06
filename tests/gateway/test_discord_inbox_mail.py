"""Dynamische knoppen voor Gmail-triage in Discord #inbox.

Geen vaste catalogus: knoppen komen uit het parseerbare actieblok van
deze mail. Een ruis-dispositie mag niet dezelfde knoppen krijgen als de
camera-mail. ``Iets anders`` staat er altijd bij.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace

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


def test_unknown_custom_id_does_not_mutate(tmp_path, monkeypatch):
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    result = handle_click("inboxmail:nope:stuur", gmail_runner=lambda argv: {})
    assert result["ok"] is False
    assert result["mutated"] is False


def test_click_custom_with_concept_shows_body_in_code_block(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    body = (
        "Notitie voor dossier 2001533990 (aanvraag G31533990, "
        "zonnepanelen Rietstraat Lummen):\n\n"
        "Dit gaat om een volledig nieuwe installatie, niet om een "
        "wijziging van PVZ091734 of G20047831.\n\n"
        "In te voegen via mijn.fluvius.be/groenestroom — bevestig eerst of dit klopt."
    )
    payload = {
        "gmail_id": "1a05c562dc15d82c",
        "concept": {
            "to": "gunther.persoons@gmail.com",
            "subject": "Fwd: Groene Energie RIETSTRAAT 3560 LUMMEN",
            "body": body,
        },
        "acties": [
            {
                "code": "nieuwe-installatie",
                "label": "Notitie klaarzetten: volledig nieuwe installatie",
                "kind": "custom",
            }
        ],
    }
    mod.save_action_state(payload)
    calls = []
    result = handle_click(
        "inboxmail:1a05c562dc15d82c:nieuwe-installatie",
        gmail_runner=lambda argv: calls.append(argv) or {},
    )
    assert result["ok"] is True
    assert result["mutated"] is False
    assert calls == []
    assert body in result["message_nl"]
    assert "```" in result["message_nl"]
    assert not result["message_nl"].lower().startswith("ok,")


def test_click_custom_without_concept_shows_error_not_ok(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    payload = {
        "gmail_id": "c0ffee01deadbeef",
        "acties": [
            {
                "code": "note",
                "label": "Notitie klaarzetten: iets",
                "kind": "custom",
            }
        ],
    }
    mod.save_action_state(payload)
    result = handle_click(
        "inboxmail:c0ffee01deadbeef:note",
        gmail_runner=lambda argv: (_ for _ in ()).throw(AssertionError(argv)),
    )
    assert result["ok"] is False
    assert result["mutated"] is False
    assert "Ok," not in result["message_nl"]
    assert "geen concepttekst" in result["message_nl"].lower()


def test_click_drive_kind_uploads_and_shows_bare_url(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    payload = {
        "gmail_id": "drive01deadbeef",
        "acties": [
            {
                "code": "drive",
                "label": "Factuur opslaan in Drive",
                "kind": "drive",
                "datum": "2026-09-06",
                "leverancier": "Art-Craft",
                "nummer": "26070865",
                "omschrijving": "TCL-55MQLED75K",
            }
        ],
    }
    mod.save_action_state(payload)
    seen = []

    def runner(pl, actie):
        seen.append((pl["gmail_id"], actie["nummer"]))
        return {
            "pad": "Gezin/Administratie/2026/Facturen/2026-09-06_Art-Craft_26070865_TCL-55MQLED75K.pdf",
            "webViewLink": "https://drive.google.com/file/d/abc/view",
        }

    result = handle_click(
        "inboxmail:drive01deadbeef:drive",
        gmail_runner=lambda argv: (_ for _ in ()).throw(AssertionError(argv)),
        drive_runner=runner,
    )
    assert result["ok"] is True
    assert result["mutated"] is True
    assert seen == [("drive01deadbeef", "26070865")]
    assert "https://drive.google.com/file/d/abc/view" in result["message_nl"]
    assert "```" not in result["message_nl"]
    again = handle_click(
        "inboxmail:drive01deadbeef:drive",
        drive_runner=lambda *_: (_ for _ in ()).throw(AssertionError("tweede klik")),
    )
    assert again["ok"] is False
    assert "al uitgevoerd" in again["message_nl"].lower()


def test_click_drive_code_works_even_if_kind_is_custom(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    payload = {
        "gmail_id": "drive02deadbeef",
        "acties": [
            {"code": "drive", "label": "Factuur opslaan in Drive", "kind": "custom"}
        ],
    }
    mod.save_action_state(payload)
    result = handle_click(
        "inboxmail:drive02deadbeef:drive",
        drive_runner=lambda *_: {
            "pad": "Gezin/Administratie/2026/Facturen/x.pdf",
            "webViewLink": "https://drive.google.com/file/d/xyz/view",
        },
    )
    assert result["ok"] is True
    assert result["mutated"] is True
    assert "geen concepttekst" not in result["message_nl"].lower()


def test_prepare_delivery_keeps_consumed_send_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    mod.prepare_delivery(CAMERA_TEXT)
    first = handle_click(
        "inboxmail:1a053f8ded6c3796:stuur",
        gmail_runner=lambda argv: {"status": "sent"},
    )
    assert first["ok"] is True
    # Herpost van dezelfde mail: het blok heeft geen consumed_codes.
    mod.prepare_delivery(CAMERA_TEXT)
    again = handle_click(
        "inboxmail:1a053f8ded6c3796:stuur",
        gmail_runner=lambda argv: (_ for _ in ()).throw(AssertionError("send opnieuw")),
    )
    assert again["ok"] is False
    assert again["mutated"] is False
    assert "al uitgevoerd" in again["message_nl"].lower()


def test_save_keeps_concept_when_reposted_without_it(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    payload = parse_action_blocks(CAMERA_TEXT)[0]
    mod.save_action_state(payload)
    mod.save_action_state(
        {
            "gmail_id": payload["gmail_id"],
            "acties": payload["acties"],
        }
    )
    saved = mod.load_action_state(payload["gmail_id"])
    assert saved is not None
    assert saved["concept"]["to"] == "diether@ecoprotect.be"


def test_click_drive_error_does_not_consume(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    payload = {
        "gmail_id": "drive03deadbeef",
        "acties": [
            {"code": "drive", "label": "Factuur opslaan in Drive", "kind": "drive"}
        ],
    }
    mod.save_action_state(payload)
    result = handle_click(
        "inboxmail:drive03deadbeef:drive",
        drive_runner=lambda *_: (_ for _ in ()).throw(RuntimeError("drive down")),
    )
    assert result["ok"] is False
    assert result["mutated"] is False
    retry = handle_click(
        "inboxmail:drive03deadbeef:drive",
        drive_runner=lambda *_: {
            "pad": "Gezin/Administratie/x.pdf",
            "webViewLink": "https://drive.google.com/file/d/ok/view",
        },
    )
    assert retry["ok"] is True
    assert retry["mutated"] is True


def test_click_drive_timeout_does_not_consume(tmp_path, monkeypatch):
    import subprocess as sp

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    payload = {
        "gmail_id": "drive04deadbeef",
        "acties": [
            {"code": "drive", "label": "Factuur opslaan in Drive", "kind": "drive"}
        ],
    }
    mod.save_action_state(payload)

    def _run(*args, **kwargs):
        raise sp.TimeoutExpired(cmd="drive", timeout=kwargs.get("timeout") or 1)

    monkeypatch.setattr(mod.subprocess, "run", _run)
    result = handle_click("inboxmail:drive04deadbeef:drive")
    assert result["ok"] is False
    assert result["mutated"] is False
    saved = mod.load_action_state("drive04deadbeef")
    assert "drive" not in ((saved or {}).get("consumed_codes") or [])


def test_click_drive_without_pad_or_link_does_not_consume(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    payload = {
        "gmail_id": "drive05deadbeef",
        "acties": [
            {"code": "drive", "label": "Factuur opslaan in Drive", "kind": "drive"}
        ],
    }
    mod.save_action_state(payload)
    result = handle_click(
        "inboxmail:drive05deadbeef:drive",
        drive_runner=lambda *_: {},
    )
    assert result["ok"] is False
    assert result["mutated"] is False
    retry = handle_click(
        "inboxmail:drive05deadbeef:drive",
        drive_runner=lambda *_: {"pad": "Gezin/Administratie/y.pdf"},
    )
    assert retry["ok"] is True
    assert retry["mutated"] is True
    assert "Gezin/Administratie/y.pdf" in retry["message_nl"]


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
    from plugins.platforms.discord.adapter import InboxMailView
    from plugins.platforms.discord.adapter_component_auth import _component_check_auth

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


def test_remind_click_opens_menu_without_saving(tmp_path, monkeypatch):
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    payload = parse_action_blocks(CAMERA_TEXT)[0]
    payload["acties"][1]["when"] = "ochtend"
    mod.save_action_state(payload)
    now = datetime(2026, 8, 30, 22, 10, tzinfo=ZoneInfo("Europe/Brussels"))
    result = handle_click(
        "inboxmail:1a053f8ded6c3796:herinner",
        gmail_runner=lambda argv: (_ for _ in ()).throw(AssertionError(argv)),
        now=now,
    )
    assert result["ok"] is True
    assert result["mutated"] is False
    assert result.get("show_remind_menu") is True
    components = result.get("components") or []
    assert len(components) == 2
    buttons = components[0]["components"]
    assert all(b["type"] == 2 for b in buttons)
    select_row = components[1]["components"]
    assert len(select_row) == 1
    select = select_row[0]
    assert select["type"] == 3
    assert select["custom_id"] == "inboxmail:1a053f8ded6c3796:remindmenu"
    assert [(o["label"], o["value"]) for o in select["options"]] == _COLD_MENU
    assert not any(o.get("default") for o in select["options"])
    assert not (tmp_path / "inbox-mail" / "reminders" / "1a053f8ded6c3796.json").exists()


def test_remind_choice_morgen_08_saves_and_acks(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    payload = parse_action_blocks(CAMERA_TEXT)[0]
    mod.save_action_state(payload)
    now = datetime(2026, 8, 30, 22, 10, tzinfo=_BZ)
    result = mod.handle_remind_choice("1a053f8ded6c3796", "morgen-08", now=now)
    assert result["ok"] is True
    assert result["mutated"] is False
    assert "Morgen 08:00" in result["message_nl"]
    assert "camera" in result["message_nl"].lower()
    assert "Zeg stop als het niet moet." in result["message_nl"]
    saved = json.loads((tmp_path / "inbox-mail" / "reminders" / "1a053f8ded6c3796.json").read_text())
    assert saved["due"].startswith("2026-08-31T08:00:00")
    assert saved["onderwerp"] == "Fwd: camera's"
    stats = json.loads((tmp_path / "inbox-mail" / "reminder_stats.json").read_text())
    assert stats["keuzes"][-1]["patroon"] == "morgen-08"


def test_remind_explicit_30m_stays_relative(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 8, 30, 22, 10, tzinfo=_BZ)
    due, fallback = mod.parse_eigen_tijd("30m", now)
    assert fallback is False
    assert due.strftime("%H:%M") == "22:40"
    assert due.date() == now.date()


def test_list_due_reminders_only_past(tmp_path, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    now = datetime(2026, 8, 31, 8, 1, tzinfo=ZoneInfo("Europe/Brussels"))
    mod._save_reminder(
        "due1",
        datetime(2026, 8, 31, 8, 0, tzinfo=ZoneInfo("Europe/Brussels")),
        "Herinner",
        onderwerp="A",
    )
    mod._save_reminder(
        "later1",
        datetime(2026, 8, 31, 9, 0, tzinfo=ZoneInfo("Europe/Brussels")),
        "Herinner",
        onderwerp="B",
    )
    due = mod.list_due_reminders(now)
    assert [d["gmail_id"] for d in due] == ["due1"]
    mod.mark_reminder_fired("due1")
    assert mod.list_due_reminders(now) == []


# ── Zelflerend «Herinner later»-menu ─────────────────────────────────────────

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

_BZ = ZoneInfo("Europe/Brussels")
_COLD_MENU = [
    ("Morgen 08:00 (default)", "morgen-08"),
    ("Over 2 uur", "over2u"),
    ("Vanavond 20:00", "vanavond-20"),
    ("Volgende week maandag 08:00", "weekma-08"),
    ("Eigen tijd…", "eigen"),
]


def _inbox_mod(tmp_path, monkeypatch):
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    return mod


def _pairs(opts):
    return [(o["label"], o["value"]) for o in opts]


def _keuze(patroon: str, at: datetime) -> dict:
    return {"patroon": patroon, "at": at.isoformat()}


def test_remind_menu_cold_start_is_exact_five_seeds(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 8, 31, 10, 0, tzinfo=_BZ)
    opts = mod.build_remind_menu_options(now)
    assert _pairs(opts) == _COLD_MENU
    assert not any(o.get("default") for o in opts)


def _dump_stats(mod, keuzes):
    folder = mod.STATE_DIR
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "reminder_stats.json").write_text(
        json.dumps({"keuzes": keuzes}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def test_remind_menu_under_three_records_keeps_seed_order(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 8, 31, 10, 0, tzinfo=_BZ)
    _dump_stats(
        mod,
        [
            _keuze("over2u", now - timedelta(hours=2)),
            _keuze("over2u", now - timedelta(hours=1)),
        ],
    )
    opts = mod.build_remind_menu_options(now)
    assert _pairs(opts) == _COLD_MENU


def test_remind_menu_one_eigen_does_not_add_option(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 8, 31, 10, 0, tzinfo=_BZ)
    _dump_stats(mod, [_keuze("eigen:07", now - timedelta(days=1))])
    opts = mod.build_remind_menu_options(now)
    assert "eigen:07" not in [o["value"] for o in opts]
    assert _pairs(opts)[-1] == ("Eigen tijd…", "eigen")


def test_remind_menu_learned_option_after_two_same_eigen(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 8, 31, 10, 0, tzinfo=_BZ)
    _dump_stats(
        mod,
        [
            _keuze("eigen:07", now - timedelta(days=2)),
            _keuze("eigen:07", now - timedelta(days=1)),
        ],
    )
    opts = mod.build_remind_menu_options(now)
    values = [o["value"] for o in opts]
    assert "eigen:07" in values
    assert opts[-1]["value"] == "eigen"
    learned = next(o for o in opts if o["value"] == "eigen:07")
    assert learned["label"] == "Ochtend 07:00"


def test_remind_menu_eigen_label_uses_time_of_day_prefix(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 8, 31, 10, 0, tzinfo=_BZ)
    _dump_stats(
        mod,
        [
            _keuze("eigen:21:30", now - timedelta(days=2)),
            _keuze("eigen:21:30", now - timedelta(days=1)),
            _keuze("eigen:00:15", now - timedelta(days=2)),
            _keuze("eigen:00:15", now - timedelta(days=1)),
            _keuze("eigen:15:00", now - timedelta(days=2)),
            _keuze("eigen:15:00", now - timedelta(hours=1)),
        ],
    )
    by_value = {o["value"]: o["label"] for o in mod.build_remind_menu_options(now)}
    assert by_value["eigen:21:30"] == "Avond 21:30"
    assert by_value["eigen:00:15"] == "Nacht 00:15"
    assert by_value["eigen:15:00"] == "Middag 15:00"


def test_remind_menu_stale_pattern_drops_but_eigen_stays(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 8, 31, 10, 0, tzinfo=_BZ)
    stale = now - timedelta(days=46)
    fresh = now - timedelta(days=1)
    _dump_stats(
        mod,
        [
            _keuze("morgen-08", stale),
            _keuze("over2u", stale),
            _keuze("vanavond-20", fresh),
            _keuze("weekma-08", stale),
            _keuze("eigen:21:30", stale),
            _keuze("eigen:21:30", stale),
        ],
    )
    opts = mod.build_remind_menu_options(now)
    values = [o["value"] for o in opts]
    assert "morgen-08" not in values
    assert "over2u" not in values
    assert "weekma-08" not in values
    assert "eigen:21:30" not in values
    assert "vanavond-20" in values
    assert values[-1] == "eigen"
    # Onderliggende stats blijven bewaard.
    saved = json.loads((mod.STATE_DIR / "reminder_stats.json").read_text(encoding="utf-8"))
    assert len(saved["keuzes"]) == 6


def test_remind_menu_never_chosen_seeds_stay(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 8, 31, 10, 0, tzinfo=_BZ)
    _dump_stats(
        mod,
        [
            _keuze("over2u", now - timedelta(days=1)),
            _keuze("over2u", now - timedelta(hours=2)),
            _keuze("over2u", now - timedelta(hours=1)),
        ],
    )
    values = [o["value"] for o in mod.build_remind_menu_options(now)]
    assert "morgen-08" in values
    assert "vanavond-20" in values
    assert "weekma-08" in values
    assert values[-1] == "eigen"


def test_remind_menu_frequency_wins_slot_one(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 8, 31, 10, 0, tzinfo=_BZ)
    _dump_stats(
        mod,
        [
            _keuze("over2u", now - timedelta(days=2)),
            _keuze("over2u", now - timedelta(days=1)),
            _keuze("over2u", now - timedelta(hours=3)),
            _keuze("morgen-08", now - timedelta(hours=1)),
        ],
    )
    opts = mod.build_remind_menu_options(now)
    assert opts[0]["value"] == "over2u"
    assert opts[-1]["value"] == "eigen"


def test_remind_menu_tie_breaks_on_most_recent_then_alpha(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 8, 31, 10, 0, tzinfo=_BZ)
    _dump_stats(
        mod,
        [
            _keuze("vanavond-20", now - timedelta(hours=5)),
            _keuze("over2u", now - timedelta(hours=1)),
            _keuze("morgen-08", now - timedelta(hours=2)),
        ],
    )
    # Ieder 1× in 30 dagen → tie op count; meest recente (over2u) wint slot 1.
    opts = mod.build_remind_menu_options(now)
    assert opts[0]["value"] == "over2u"
    # Rest: count gelijk, daarna recentheid, daarna alfabetisch.
    rest = [o["value"] for o in opts[1:-1]]
    assert "eigen" not in rest
    assert opts[-1]["value"] == "eigen"


def test_remind_menu_corrupt_stats_falls_back_to_seeds(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    folder = mod.STATE_DIR
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "reminder_stats.json").write_text("{niet json", encoding="utf-8")
    now = datetime(2026, 8, 31, 10, 0, tzinfo=_BZ)
    opts = mod.build_remind_menu_options(now)
    assert _pairs(opts) == _COLD_MENU


def test_remind_menu_old_records_outside_30d_do_not_win_frequency(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 8, 31, 10, 0, tzinfo=_BZ)
    _dump_stats(
        mod,
        [
            _keuze("morgen-08", now - timedelta(days=31)),
            _keuze("morgen-08", now - timedelta(days=32)),
            _keuze("morgen-08", now - timedelta(days=33)),
            _keuze("over2u", now - timedelta(days=1)),
            _keuze("over2u", now - timedelta(hours=2)),
        ],
    )
    opts = mod.build_remind_menu_options(now)
    assert opts[0]["value"] == "over2u"
    assert opts[-1]["value"] == "eigen"


def test_parse_eigen_halfuur_and_clock_and_vrijdag(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 8, 31, 10, 10, tzinfo=_BZ)  # maandag
    half, fb = mod.parse_eigen_tijd("over een halfuur", now)
    assert fb is False
    assert half == now + timedelta(minutes=30)

    clock, fb = mod.parse_eigen_tijd("20:45", now)
    assert fb is False
    assert clock.strftime("%Y-%m-%d %H:%M") == "2026-08-31 20:45"

    vr, fb = mod.parse_eigen_tijd("vrijdag 9u", now)
    assert fb is False
    assert vr.strftime("%Y-%m-%d %H:%M") == "2026-09-04 09:00"


def test_parse_eigen_onzin_falls_back_to_next_morning(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 8, 30, 22, 10, tzinfo=_BZ)
    due, fb = mod.parse_eigen_tijd("blablabla", now)
    assert fb is True
    assert due.strftime("%Y-%m-%d %H:%M") == "2026-08-31 08:00"


def test_remind_choice_onzin_mentions_default_in_ack(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    payload = parse_action_blocks(CAMERA_TEXT)[0]
    mod.save_action_state(payload)
    now = datetime(2026, 8, 30, 22, 10, tzinfo=_BZ)
    result = mod.handle_remind_choice(
        "1a053f8ded6c3796",
        "eigen",
        now=now,
        eigen_tekst="asdfgh",
    )
    assert "begreep" in result["message_nl"].lower() or "standaard" in result["message_nl"].lower()
    assert "Morgen 08:00" in result["message_nl"]
    assert "Zeg stop als het niet moet." in result["message_nl"]
    stats = json.loads((tmp_path / "inbox-mail" / "reminder_stats.json").read_text())
    assert stats["keuzes"][-1]["patroon"] == "morgen-08"


def test_remind_choice_over2u_and_vanavond_and_weekma(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    payload = parse_action_blocks(CAMERA_TEXT)[0]
    mod.save_action_state(payload)
    now = datetime(2026, 8, 31, 10, 0, tzinfo=_BZ)  # maandag
    over = mod.handle_remind_choice("1a053f8ded6c3796", "over2u", now=now)
    assert over["readback"]["due"].startswith("2026-08-31T12:00:00")

    avond = mod.handle_remind_choice("1a053f8ded6c3796", "vanavond-20", now=now)
    assert avond["readback"]["due"].startswith("2026-08-31T20:00:00")

    week = mod.handle_remind_choice("1a053f8ded6c3796", "weekma-08", now=now)
    # volgende ISO-week maandag = 7 sept
    assert week["readback"]["due"].startswith("2026-09-07T08:00:00")


def test_remind_choice_logs_rounded_eigen_pattern(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    payload = parse_action_blocks(CAMERA_TEXT)[0]
    mod.save_action_state(payload)
    now = datetime(2026, 8, 31, 10, 0, tzinfo=_BZ)
    result = mod.handle_remind_choice(
        "1a053f8ded6c3796",
        "eigen",
        now=now,
        eigen_tekst="07:07",
    )
    assert result["ok"] is True
    stats = json.loads((tmp_path / "inbox-mail" / "reminder_stats.json").read_text())
    assert stats["keuzes"][-1]["patroon"] == "eigen:07"


def test_learned_eigen_due_is_next_occurrence(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    payload = parse_action_blocks(CAMERA_TEXT)[0]
    mod.save_action_state(payload)
    now = datetime(2026, 8, 31, 10, 0, tzinfo=_BZ)
    result = mod.handle_remind_choice("1a053f8ded6c3796", "eigen:07", now=now)
    assert result["readback"]["due"].startswith("2026-09-01T07:00:00")


def _fake_inbox_interaction(
    custom_id,
    *,
    user_id=11111,
    values=None,
    modal_value=None,
    interaction_id=None,
    message_id=None,
):
    data = {"custom_id": custom_id}
    if values is not None:
        data["values"] = values
    if modal_value is not None:
        data["components"] = [
            {
                "type": 1,
                "components": [{"type": 4, "custom_id": "tijd", "value": modal_value}],
            }
        ]

    class Resp:
        def __init__(self):
            self.done = False
            self.calls = []

        def is_done(self):
            return self.done

        async def send_message(self, text, **kwargs):
            self.done = True
            self.calls.append(("send_message", text, kwargs))

        async def edit_message(self, **kwargs):
            self.done = True
            self.calls.append(("edit_message", kwargs))

        async def send_modal(self, modal):
            self.done = True
            self.calls.append(("send_modal", modal))

        async def defer(self, **kwargs):
            self.done = True
            self.calls.append(("defer", kwargs))

    class Followup:
        def __init__(self):
            self.calls = []

        async def send(self, text, **kwargs):
            self.calls.append(("followup.send", text, kwargs))

    interaction = SimpleNamespace(
        user=SimpleNamespace(id=user_id, roles=[]),
        data=data,
        response=Resp(),
        followup=Followup(),
        id=interaction_id,
        message=SimpleNamespace(id=message_id) if message_id is not None else None,
    )
    return interaction


def _visible_inbox_posts(*interactions):
    posts = []
    for interaction in interactions:
        posts.extend(
            [c for c in interaction.response.calls if c[0] == "send_message"]
        )
        followup = getattr(interaction, "followup", None)
        if followup is not None:
            posts.extend(getattr(followup, "calls", []) or [])
    return posts


@pytest.fixture(autouse=True)
def _reset_inbox_mail_seen_clicks():
    from plugins.platforms.discord import adapter as discord_adapter

    discord_adapter._INBOX_MAIL_SEEN_INTERACTIONS.clear()
    discord_adapter._INBOX_MAIL_INFLIGHT.clear()
    yield
    discord_adapter._INBOX_MAIL_SEEN_INTERACTIONS.clear()
    discord_adapter._INBOX_MAIL_INFLIGHT.clear()


def test_dispatch_remind_click_edits_message_with_select(tmp_path, monkeypatch):
    import asyncio

    from plugins.platforms.discord.adapter import _dispatch_inbox_mail_click
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    mod.save_action_state(parse_action_blocks(CAMERA_TEXT)[0])
    interaction = _fake_inbox_interaction("inboxmail:1a053f8ded6c3796:herinner")
    asyncio.run(
        _dispatch_inbox_mail_click(interaction, "inboxmail:1a053f8ded6c3796:herinner", {"11111"}, set())
    )
    kinds = [c[0] for c in interaction.response.calls]
    assert "edit_message" in kinds
    assert "send_message" not in kinds
    assert not (tmp_path / "inbox-mail" / "reminders" / "1a053f8ded6c3796.json").exists()
    view = interaction.response.calls[0][1].get("view")
    assert view is not None
    assert view.timeout is None
    child_ids = [getattr(ch, "custom_id", "") for ch in view.children]
    assert "inboxmail:1a053f8ded6c3796:remindmenu" in child_ids


def test_dispatch_remind_select_saves_and_acks(tmp_path, monkeypatch):
    import asyncio

    from plugins.platforms.discord.adapter import _dispatch_inbox_mail_click
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    mod.save_action_state(parse_action_blocks(CAMERA_TEXT)[0])
    cid = "inboxmail:1a053f8ded6c3796:remindmenu"
    interaction = _fake_inbox_interaction(cid, values=["morgen-08"])
    asyncio.run(_dispatch_inbox_mail_click(interaction, cid, {"11111"}, set()))
    kinds = [c[0] for c in interaction.response.calls]
    assert kinds == ["send_message"]
    text = interaction.response.calls[0][1]
    assert "08:00" in text
    assert "Zeg stop als het niet moet." in text
    assert (tmp_path / "inbox-mail" / "reminders" / "1a053f8ded6c3796.json").exists()


def test_dispatch_eigen_select_sends_modal(tmp_path, monkeypatch):
    import asyncio

    from plugins.platforms.discord.adapter import _dispatch_inbox_mail_click
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    mod.save_action_state(parse_action_blocks(CAMERA_TEXT)[0])
    cid = "inboxmail:1a053f8ded6c3796:remindmenu"
    interaction = _fake_inbox_interaction(cid, values=["eigen"])
    asyncio.run(_dispatch_inbox_mail_click(interaction, cid, {"11111"}, set()))
    assert interaction.response.calls[0][0] == "send_modal"
    modal = interaction.response.calls[0][1]
    assert getattr(modal, "custom_id", "") == "inboxmail:1a053f8ded6c3796:eigen"


def test_dispatch_eigen_modal_submit_parses_time(tmp_path, monkeypatch):
    import asyncio

    from plugins.platforms.discord.adapter import _dispatch_inbox_mail_click
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    mod.save_action_state(parse_action_blocks(CAMERA_TEXT)[0])
    cid = "inboxmail:1a053f8ded6c3796:eigen"
    interaction = _fake_inbox_interaction(cid, modal_value="20:45")
    asyncio.run(_dispatch_inbox_mail_click(interaction, cid, {"11111"}, set()))
    text = interaction.response.calls[0][1]
    assert "20:45" in text
    assert "Zeg stop als het niet moet." in text
    stats = json.loads((tmp_path / "inbox-mail" / "reminder_stats.json").read_text())
    assert stats["keuzes"][-1]["patroon"] == "eigen:20:45"


def test_inbox_mail_view_select_is_own_row_when_requested(tmp_path, monkeypatch):
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    from plugins.platforms.discord.adapter import InboxMailView

    payload = parse_action_blocks(CAMERA_TEXT)[0]
    view = InboxMailView(
        payload,
        allowed_user_ids={"11111"},
        allowed_role_ids=set(),
        include_remind_menu=True,
    )
    assert view.timeout is None
    selects = [c for c in view.children if getattr(c, "type", None) and int(c.type) == 3]
    if not selects:
        selects = [c for c in view.children if c.__class__.__name__ == "Select"]
    assert len(selects) == 1
    assert getattr(selects[0], "row", None) == 1


def test_dispatch_eigen_select_modal_fail_sends_ephemeral_error(tmp_path, monkeypatch):
    import asyncio

    from plugins.platforms.discord.adapter import _dispatch_inbox_mail_click
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    mod.save_action_state(parse_action_blocks(CAMERA_TEXT)[0])

    async def _fail_modal(interaction, gmail_id):
        return False

    monkeypatch.setattr(
        "plugins.platforms.discord.adapter._send_inbox_mail_eigen_modal",
        _fail_modal,
    )
    cid = "inboxmail:1a053f8ded6c3796:remindmenu"
    interaction = _fake_inbox_interaction(cid, values=["eigen"])
    handled = asyncio.run(_dispatch_inbox_mail_click(interaction, cid, {"11111"}, set()))
    assert handled is True
    kinds = [c[0] for c in interaction.response.calls]
    assert "send_modal" not in kinds
    assert kinds == ["send_message"]
    text = interaction.response.calls[0][1]
    assert text == "Dat is mislukt. Typ in #inbox wat je wilt."
    kwargs = interaction.response.calls[0][2]
    assert kwargs.get("ephemeral") is True


def test_dispatch_custom_click_one_visible_reply_across_interaction_ids(
    tmp_path, monkeypatch
):
    """Eén knopklik mag geen twee kanaalberichten posten, ook niet als
    Discord twee interactie-id's stuurt (client-retry / dubbelvuur)."""
    import asyncio

    from plugins.platforms.discord.adapter import _dispatch_inbox_mail_click
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    mod.save_action_state(parse_action_blocks(CAMERA_TEXT)[0])
    cid = "inboxmail:1a053f8ded6c3796:camera"
    first = _fake_inbox_interaction(cid, interaction_id="111", message_id="999")
    second = _fake_inbox_interaction(cid, interaction_id="222", message_id="999")
    asyncio.run(_dispatch_inbox_mail_click(first, cid, {"11111"}, set()))
    asyncio.run(_dispatch_inbox_mail_click(second, cid, {"11111"}, set()))
    posts = _visible_inbox_posts(first, second)
    assert len(posts) == 1
    assert "camera" in posts[0][1].lower() or "opties" in posts[0][1].lower()


def test_dispatch_custom_click_does_not_followup_after_send_error(
    tmp_path, monkeypatch
):
    """send_message dat na een geslaagde POST toch except gooit mag geen
    tweede zichtbaar bericht via followup.send plaatsen."""
    import asyncio

    from plugins.platforms.discord.adapter import _dispatch_inbox_mail_click
    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    mod.save_action_state(parse_action_blocks(CAMERA_TEXT)[0])
    cid = "inboxmail:1a053f8ded6c3796:camera"
    interaction = _fake_inbox_interaction(cid, interaction_id="333", message_id="888")

    class Followup:
        def __init__(self):
            self.calls = []

        async def send(self, text, **kwargs):
            self.calls.append(("followup.send", text, kwargs))

    orig_send = interaction.response.send_message

    async def boom(text, **kwargs):
        await orig_send(text, **kwargs)
        raise RuntimeError("callback parse failed after POST")

    interaction.response.send_message = boom
    interaction.followup = Followup()
    asyncio.run(_dispatch_inbox_mail_click(interaction, cid, {"11111"}, set()))
    posts = _visible_inbox_posts(interaction)
    assert len(posts) == 1
    assert posts[0][0] == "send_message"


def test_reminder_path_sanitizes_gmail_id_traversal(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 8, 31, 10, 0, tzinfo=_BZ)
    due = now + timedelta(hours=1)
    evil = "../escape"
    path = mod._save_reminder(evil, due, "x")
    reminders = (tmp_path / "inbox-mail" / "reminders").resolve()
    assert path.resolve().parent == reminders
    assert not (tmp_path / "inbox-mail" / "escape.json").exists()
    assert path.exists()
    mod.mark_reminder_fired(evil)
    assert not path.exists()


def test_remind_choice_logs_stats_io_failure(tmp_path, monkeypatch, caplog):
    import logging

    mod = _inbox_mod(tmp_path, monkeypatch)
    payload = parse_action_blocks(CAMERA_TEXT)[0]
    mod.save_action_state(payload)
    now = datetime(2026, 8, 30, 22, 10, tzinfo=_BZ)

    def _boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(mod, "append_reminder_choice", _boom)
    with caplog.at_level(logging.ERROR):
        result = mod.handle_remind_choice("1a053f8ded6c3796", "morgen-08", now=now)
    assert result["ok"] is True
    assert (tmp_path / "inbox-mail" / "reminders" / "1a053f8ded6c3796.json").exists()
    assert any(rec.exc_info for rec in caplog.records)


def test_learned_eigen_with_day_label_includes_day(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 8, 31, 10, 0, tzinfo=_BZ)
    _dump_stats(
        mod,
        [
            _keuze("eigen:04-09:00", now - timedelta(days=2)),
            _keuze("eigen:04-09:00", now - timedelta(days=1)),
        ],
    )
    by_value = {o["value"]: o["label"] for o in mod.build_remind_menu_options(now)}
    assert by_value["eigen:04-09:00"] == "Ochtend 09:00 (4e)"
    assert len(by_value["eigen:04-09:00"]) <= 100


def test_vrijdag_2353_logs_rounded_saturday_pattern(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    payload = parse_action_blocks(CAMERA_TEXT)[0]
    mod.save_action_state(payload)
    now = datetime(2026, 8, 27, 10, 0, tzinfo=_BZ)  # donderdag
    result = mod.handle_remind_choice(
        "1a053f8ded6c3796",
        "eigen",
        now=now,
        eigen_tekst="vrijdag 23:53",
    )
    due = datetime.fromisoformat(result["readback"]["due"])
    assert due.strftime("%Y-%m-%d %H:%M") == "2026-08-28 23:53"
    stats = json.loads((tmp_path / "inbox-mail" / "reminder_stats.json").read_text())
    assert stats["keuzes"][-1]["patroon"] == "eigen:29-00:00"


def test_save_reminder_race_concurrent_writes(tmp_path, monkeypatch):
    """Twee gelijktijdige saves op hetzelfde gmail_id mogen elkaar niet
    laten crashen op de hernoeming (productiefout 2026-08-31 10:37)."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from plugins.platforms.discord import inbox_mail as mod

    monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-mail")
    monkeypatch.setattr(
        mod, "_reminders_dir", lambda: tmp_path / "inbox-mail" / "reminders"
    )
    now = datetime(2026, 8, 31, 12, 0, tzinfo=ZoneInfo("Europe/Brussels"))
    errors = []

    def save(minute):
        try:
            for _ in range(25):
                mod._save_reminder(
                    "race1",
                    now.replace(minute=minute),
                    "Herinner",
                    onderwerp="Fwd: korting",
                    van="Mobile Vikings",
                )
        except Exception as exc:  # pragma: no cover — alleen bij de bug
            errors.append(exc)

    threads = [threading.Thread(target=save, args=(m,)) for m in (5, 7)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    saved = mod._reminder_path("race1")
    assert saved.exists()
    data = json.loads(saved.read_text())
    assert data["due"].endswith(":07:00+02:00") or data["due"].endswith(":05:00+02:00")
    # Geen achtergebleven rotzooi-tmp-bestanden
    leftovers = list((tmp_path / "inbox-mail" / "reminders").glob("*.tmp*"))
    assert leftovers == []


# ---------------------------------------------------------------------------
# Eigen tijd: datumvormen (dag/maand) in plaats van alleen tijden/weekdagen
# ---------------------------------------------------------------------------


def test_parse_eigen_datum_slash_vorm(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 9, 1, 9, 0, tzinfo=_BZ)
    due, fb = mod.parse_eigen_tijd("1/10", now)
    assert fb is False
    assert due.strftime("%Y-%m-%d %H:%M") == "2026-10-01 08:00"


def test_parse_eigen_datum_streep_en_punt_vorm(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 9, 1, 9, 0, tzinfo=_BZ)
    for tekst in ("1-10", "1.10", "1 10"):
        due, fb = mod.parse_eigen_tijd(tekst, now)
        assert fb is False, tekst
        assert due.strftime("%Y-%m-%d") == "2026-10-01", tekst


def test_parse_eigen_datum_met_uur(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 9, 1, 9, 0, tzinfo=_BZ)
    due, fb = mod.parse_eigen_tijd("1/10 14u30", now)
    assert fb is False
    assert due.strftime("%Y-%m-%d %H:%M") == "2026-10-01 14:30"
    due2, fb2 = mod.parse_eigen_tijd("1 oktober 9u", now)
    assert fb2 is False
    assert due2.strftime("%Y-%m-%d %H:%M") == "2026-10-01 09:00"


def test_parse_eigen_datum_in_verleden_gaat_naar_volgend_jaar(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 9, 1, 9, 0, tzinfo=_BZ)
    due, fb = mod.parse_eigen_tijd("1/8", now)
    assert fb is False
    assert due.strftime("%Y-%m-%d") == "2027-08-01"


def test_parse_eigen_datum_maandnaam(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 9, 1, 9, 0, tzinfo=_BZ)
    due, fb = mod.parse_eigen_tijd("oktober", now)
    assert fb is False
    assert due.strftime("%Y-%m-%d %H:%M") == "2026-10-01 08:00"


def test_parse_eigen_datum_in_deze_maand_komt_dit_jaar(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 9, 1, 9, 0, tzinfo=_BZ)
    due, fb = mod.parse_eigen_tijd("15/9 10u", now)
    assert fb is False
    assert due.strftime("%Y-%m-%d %H:%M") == "2026-09-15 10:00"


def test_parse_eigen_maandnummer_buiten_bereik_valt_terug(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 9, 1, 9, 0, tzinfo=_BZ)
    due, fb = mod.parse_eigen_tijd("1/13", now)
    assert fb is True
    assert due.strftime("%Y-%m-%d %H:%M") == "2026-09-02 08:00"


def test_parse_eigen_dag_buiten_bereik_valt_terug(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 9, 1, 9, 0, tzinfo=_BZ)
    due, fb = mod.parse_eigen_tijd("32/10", now)
    assert fb is True
    assert due.strftime("%Y-%m-%d %H:%M") == "2026-09-02 08:00"


def test_pattern_for_eigen_due_met_weekdag_blijft_werken(tmp_path, monkeypatch):
    """Bestaand gedrag: weekdag én echte datum geven beide een dag-ankerpatroon."""
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 9, 1, 9, 0, tzinfo=_BZ)
    datum, _ = mod.parse_eigen_tijd("1/10 9u", now)
    patroon = mod.pattern_for_eigen_due(datum, with_day=mod._text_has_date_anchor("1/10 9u"))
    parsed = mod._parse_eigen_pattern(patroon)
    assert parsed is not None
    dag, uur, minuut = parsed
    assert dag == 1 and uur == 9 and minuut == 0

    vrijdag, _ = mod.parse_eigen_tijd("vrijdag 9u", now)
    patroon2 = mod.pattern_for_eigen_due(vrijdag, with_day=mod._text_has_date_anchor("vrijdag 9u"))
    week = mod._parse_eigen_pattern(patroon2)
    # Bestaand gedrag: weekdag wordt óók dag-geankerd (volgende vrijdag = 4 sep).
    assert week == (4, 9, 0)


def test_parse_eigen_ordinaal_weekdag(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 9, 1, 9, 0, tzinfo=_BZ)  # dinsdag
    due, fb = mod.parse_eigen_tijd("eerste zaterdag van volgende maand", now)
    assert fb is False
    assert due.strftime("%Y-%m-%d %H:%M") == "2026-10-03 08:00"

    due2, fb2 = mod.parse_eigen_tijd("tweede dinsdag 9u", now)
    assert fb2 is False
    assert due2.strftime("%Y-%m-%d %H:%M") == "2026-09-08 09:00"

    due3, fb3 = mod.parse_eigen_tijd("laatste vrijdag", now)
    assert fb3 is False
    assert due3.strftime("%Y-%m-%d %H:%M") == "2026-09-25 08:00"

    due4, fb4 = mod.parse_eigen_tijd("eerste zaterdag", now)
    assert fb4 is False
    assert due4.strftime("%Y-%m-%d") == "2026-09-05"

    due5, fb5 = mod.parse_eigen_tijd("2e za om 14u", now)
    assert fb5 is False
    assert due5.strftime("%Y-%m-%d %H:%M") == "2026-09-12 14:00"


def test_parse_eigen_van_de_maand_is_deze_maand_niet_vandaag(tmp_path, monkeypatch):
    """«van de maand» en «van deze maand» mogen niet terugvallen op vandaag 08:00."""
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 10, 15, 7, 44, tzinfo=_BZ)
    for tekst in ("laatste zaterdag van de maand", "laatste zaterdag van deze maand"):
        due, fb = mod.parse_eigen_tijd(tekst, now)
        assert fb is False, tekst
        assert due.strftime("%Y-%m-%d %H:%M") == "2026-10-31 08:00", tekst
    met_uur, fb_uur = mod.parse_eigen_tijd("laatste zaterdag van de maand 9u", now)
    assert fb_uur is False
    assert met_uur.strftime("%Y-%m-%d %H:%M") == "2026-10-31 09:00"


def test_parse_eigen_ordinaal_bestaat_niet_gaat_volgende_maand(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    now = datetime(2026, 9, 1, 9, 0, tzinfo=_BZ)
    # September 2026 heeft maar 4 zaterdagen (5,12,19,26) → oktober 31ste.
    due, fb = mod.parse_eigen_tijd("5e zaterdag", now)
    assert fb is False
    assert due.strftime("%Y-%m-%d %H:%M") == "2026-10-31 08:00"


def test_remind_choice_ordinaal_slaat_herinnering_op(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    payload = parse_action_blocks(CAMERA_TEXT)[0]
    mod.save_action_state(payload)
    now = datetime(2026, 9, 1, 9, 0, tzinfo=_BZ)
    result = mod.handle_remind_choice(
        "1a053f8ded6c3796",
        "eigen",
        now=now,
        eigen_tekst="eerste zaterdag van volgende maand",
    )
    assert "begreep" not in result["message_nl"].lower()
    assert "3 oktober" in result["message_nl"].lower()
    saved = json.loads(mod._reminder_path("1a053f8ded6c3796").read_text())
    assert saved["due"].startswith("2026-10-03T08:00")


def test_remind_choice_datumvorm_slaat_herinnering_op(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    payload = parse_action_blocks(CAMERA_TEXT)[0]
    mod.save_action_state(payload)
    now = datetime(2026, 9, 1, 9, 0, tzinfo=_BZ)
    result = mod.handle_remind_choice(
        "1a053f8ded6c3796",
        "eigen",
        now=now,
        eigen_tekst="1/10",
    )
    assert "begreep" not in result["message_nl"].lower()
    assert "1 oktober" in result["message_nl"].lower()
    saved = json.loads(mod._reminder_path("1a053f8ded6c3796").read_text())
    assert saved["due"].startswith("2026-10-01T08:00")


def test_find_actie_matches_sanitized_button_code(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    payload = {
        "gmail_id": "gid1",
        "concept": {"to": "a@b.c", "body": "hallo"},
        "acties": [
            {"code": "stuur concept!", "label": "Stuur", "kind": "send_draft"},
        ],
    }
    mod.save_action_state(payload)
    spec = build_button_specs(payload)[0]
    calls = []
    result = handle_click(spec["custom_id"], gmail_runner=lambda argv: calls.append(argv) or {})
    assert result["ok"] is True
    assert result["mutated"] is True
    assert calls


def test_unknown_code_not_in_saved_state_is_refused(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    payload = parse_action_blocks(CAMERA_TEXT)[0]
    mod.save_action_state(payload)
    result = handle_click(
        "inboxmail:1a053f8ded6c3796:nietbestaand",
        gmail_runner=lambda argv: (_ for _ in ()).throw(AssertionError(argv)),
    )
    assert result["ok"] is False
    assert result["mutated"] is False


def test_custom_copy_hint_comes_from_payload(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    payload = {
        "gmail_id": "gid-hint",
        "concept": {"body": "Plak dit in het dossier."},
        "acties": [
            {
                "code": "note",
                "label": "Notitie klaarzetten",
                "kind": "custom",
                "copy_hint": "Kopieer dit naar het dossier op mijn.fluvius.be:",
            }
        ],
    }
    mod.save_action_state(payload)
    result = handle_click("inboxmail:gid-hint:note", gmail_runner=lambda argv: {})
    assert "fluvius" in result["message_nl"]
    payload2 = {
        "gmail_id": "gid-generic",
        "concept": {"body": "Gewone tekst."},
        "acties": [
            {"code": "note", "label": "Notitie klaarzetten", "kind": "custom"},
        ],
    }
    mod.save_action_state(payload2)
    result2 = handle_click("inboxmail:gid-generic:note", gmail_runner=lambda argv: {})
    assert "fluvius" not in result2["message_nl"].lower()
    assert "Kopieer deze tekst" in result2["message_nl"]


def test_send_second_click_refused_after_restart(tmp_path, monkeypatch):
    import asyncio

    from plugins.platforms.discord import adapter as discord_adapter
    from plugins.platforms.discord.adapter import _dispatch_inbox_mail_click

    mod = _inbox_mod(tmp_path, monkeypatch)
    payload = parse_action_blocks(CAMERA_TEXT)[0]
    mod.save_action_state(payload)
    monkeypatch.setattr(mod, "_default_gmail_runner", lambda argv: {"status": "sent"})
    cid = "inboxmail:1a053f8ded6c3796:stuur"
    first = _fake_inbox_interaction(cid, interaction_id="a", message_id="m1")
    asyncio.run(_dispatch_inbox_mail_click(first, cid, {"11111"}, set()))
    discord_adapter._INBOX_MAIL_SEEN_INTERACTIONS.clear()
    second = _fake_inbox_interaction(cid, interaction_id="b", message_id="m1")
    asyncio.run(_dispatch_inbox_mail_click(second, cid, {"11111"}, set()))
    texts = []
    for ix in (first, second):
        texts.extend([c[1] for c in ix.response.calls if c[0] == "send_message"])
        texts.extend([c[1] for c in ix.followup.calls if c[0] == "followup.send"])
    assert any("Verstuurd" in t or "verstuurd" in t.lower() for t in texts)
    assert any("al" in t.lower() for t in texts[1:])


def test_failed_gmail_click_can_retry_within_ttl(tmp_path, monkeypatch):
    import asyncio

    from plugins.platforms.discord.adapter import _dispatch_inbox_mail_click

    mod = _inbox_mod(tmp_path, monkeypatch)
    payload = parse_action_blocks(CAMERA_TEXT)[0]
    mod.save_action_state(payload)
    cid = "inboxmail:1a053f8ded6c3796:stuur"
    attempts = {"n": 0}

    def runner(argv):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("gmail down")
        return {"status": "sent"}

    monkeypatch.setattr(mod, "_default_gmail_runner", runner)
    first = _fake_inbox_interaction(cid, interaction_id="1", message_id="m")
    asyncio.run(_dispatch_inbox_mail_click(first, cid, {"11111"}, set()))
    second = _fake_inbox_interaction(cid, interaction_id="2", message_id="m")
    asyncio.run(_dispatch_inbox_mail_click(second, cid, {"11111"}, set()))
    assert attempts["n"] == 2


def test_dispatch_defers_before_slow_gmail(tmp_path, monkeypatch):
    import asyncio
    import time as _time

    from plugins.platforms.discord.adapter import _dispatch_inbox_mail_click

    mod = _inbox_mod(tmp_path, monkeypatch)
    payload = parse_action_blocks(CAMERA_TEXT)[0]
    mod.save_action_state(payload)
    order = []

    def runner(argv):
        order.append("gmail")
        _time.sleep(0.02)
        return {"status": "sent"}

    monkeypatch.setattr(mod, "_default_gmail_runner", runner)
    cid = "inboxmail:1a053f8ded6c3796:stuur"
    interaction = _fake_inbox_interaction(cid)
    orig_defer = interaction.response.defer

    async def _defer(**kwargs):
        order.append("defer")
        await orig_defer(**kwargs)

    interaction.response.defer = _defer
    asyncio.run(_dispatch_inbox_mail_click(interaction, cid, {"11111"}, set()))
    assert order[:2] == ["defer", "gmail"]


def test_save_action_state_uses_unique_tmp(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    seen = []
    real_write = type(tmp_path).write_text

    def _track(self, *args, **kwargs):
        seen.append(self.name)
        return real_write(self, *args, **kwargs)

    monkeypatch.setattr(type(tmp_path), "write_text", _track)
    payload = parse_action_blocks(CAMERA_TEXT)[0]
    mod.save_action_state(payload)
    tmp_names = [n for n in seen if ".tmp" in n]
    assert tmp_names
    assert not any(n.endswith(".json.tmp") for n in tmp_names)


def test_gmail_runner_has_timeout(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    captured = {}

    def _run(*args, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", _run)
    mod.GAPI = tmp_path / "google_api.py"
    tmp_path.joinpath("google_api.py").write_text("# stub\n")
    mod._default_gmail_runner(["gmail", "send"])
    assert captured.get("timeout") is not None
    assert captured["timeout"] > 0


def test_drive_runner_has_timeout(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    captured = {}

    def _run(*args, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", _run)
    monkeypatch.setattr(mod, "DRIVE_SCRIPT", tmp_path / "inbox_mail_drive.py")
    tmp_path.joinpath("inbox_mail_drive.py").write_text("# stub\n")
    mod._default_drive_runner({"gmail_id": "gid-drive"}, {})
    assert captured.get("timeout") is not None
    assert captured["timeout"] > 0


def test_inbox_mail_state_dir_uses_home_not_hardcoded(tmp_path, monkeypatch):
    monkeypatch.delenv("INBOX_MAIL_STATE_DIR", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    from plugins.platforms.discord import inbox_mail as mod

    path = mod._inbox_mail_state_dir()
    assert "/home/gunther" not in str(path)
    assert path == tmp_path / ".hermes" / "cron" / "state" / "inbox-mail"
    gapi = mod._gmail_api_script()
    assert "/home/gunther" not in str(gapi)
    drive = mod._drive_script()
    assert "/home/gunther" not in str(drive)
    assert drive == tmp_path / ".hermes" / "scripts" / "inbox_mail_drive.py"


def _schedule_payload():
    return {
        "gmail_id": "ortho01",
        "acties": [
            {
                "code": "ortho-agenda",
                "label": "Afspraak in agenda",
                "kind": "schedule",
                "datum": "2027-01-05T10:40:00+01:00",
                "duur_minuten": 20,
                "titel": "Ortho Dusart",
                "datums": [
                    "2027-01-05T10:40:00+01:00",
                    "2027-01-19T14:00:00+01:00",
                ],
            }
        ],
    }


def test_schedule_click_books_every_date_and_reads_time_back(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    mod.save_action_state(_schedule_payload())
    calls = []

    def runner(event):
        calls.append(event)
        return {
            "id": f"ev-{len(calls)}",
            "start": event["start"],
            "end": event["end"],
            "htmlLink": f"https://calendar.example/{len(calls)}",
        }

    result = handle_click(
        "inboxmail:ortho01:ortho-agenda",
        calendar_runner=runner,
        gmail_runner=lambda argv: (_ for _ in ()).throw(AssertionError(argv)),
    )
    assert result["ok"] is True
    assert result["mutated"] is True
    assert len(calls) == 2
    assert calls[0]["start"].startswith("2027-01-05T10:40")
    assert calls[0]["end"].startswith("2027-01-05T11:00")
    assert calls[1]["start"].startswith("2027-01-19T14:00")
    assert "5 januari 2027, 10:40" in result["message_nl"]
    assert "19 januari 2027, 14:00" in result["message_nl"]
    assert "https://calendar.example/1" in result["message_nl"]
    assert not result["message_nl"].startswith("Ok,")
    again = handle_click("inboxmail:ortho01:ortho-agenda", calendar_runner=runner)
    assert again["ok"] is False
    assert len(calls) == 2


def test_schedule_without_date_does_not_pretend(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    mod.save_action_state({
        "gmail_id": "nodate",
        "acties": [{"code": "boek", "label": "Zet in agenda", "kind": "schedule"}],
    })
    result = handle_click(
        "inboxmail:nodate:boek",
        calendar_runner=lambda event: (_ for _ in ()).throw(AssertionError(event)),
    )
    assert result["ok"] is False
    assert result["mutated"] is False
    assert "Ok," not in result["message_nl"]
    assert "geen datum" in result["message_nl"].lower()


def test_schedule_without_duration_books_nothing(tmp_path, monkeypatch):
    mod = _inbox_mod(tmp_path, monkeypatch)
    mod.save_action_state({
        "gmail_id": "noduur",
        "acties": [{
            "code": "boek",
            "label": "Zet in agenda",
            "kind": "schedule",
            "datum": "2027-01-19T14:00:00+01:00",
        }],
    })
    result = handle_click(
        "inboxmail:noduur:boek",
        calendar_runner=lambda event: (_ for _ in ()).throw(AssertionError(event)),
    )
    assert result["ok"] is False
    assert result["mutated"] is False
    assert "duur" in result["message_nl"].lower()
