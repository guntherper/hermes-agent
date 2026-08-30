"""Dynamische Gmail-triageknoppen voor Discord #inbox.

De cron-agent verzint labels uit de mailinhoud en stopt ze in een
parseerbaar ```inbox-acties```-blok. Deze laag leest dat blok, bouwt
1–4 inhoudelijke knoppen (plus altijd ``Iets anders``), bewaart state
en voert een klik uit. Geen gesloten catalogus van knopnamen.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

PREFIX = "inboxmail:"
OTHER_CODE = "other"
OTHER_LABEL = "Iets anders"
MAX_CONTENT_BUTTONS = 4
MAX_LABEL = 80
MAX_CUSTOM_ID = 100
BLOCK_RE = re.compile(
    r"```(?:inbox-acties)\s*\n(.*?)```",
    re.DOTALL | re.IGNORECASE,
)
GMAIL_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
CODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")

_BRUSSELS = timezone(timedelta(hours=2))  # fallback; prefer zoneinfo below
try:
    from zoneinfo import ZoneInfo

    _BRUSSELS = ZoneInfo("Europe/Brussels")
except Exception:  # pragma: no cover
    pass


def _hermes_home() -> Path:
    # Inbox-mail cron + gateway draaien op het default-profiel. Een geremapte
    # HOME (subprofiel) mag de state niet verplaatsen.
    override = os.environ.get("INBOX_MAIL_STATE_DIR")
    if override:
        return Path(override)
    return Path("/home/gunther/.hermes/cron/state/inbox-mail")


STATE_DIR = _hermes_home()
GAPI = Path(
    "/home/gunther/.hermes/skills/productivity/google-workspace/scripts/google_api.py"
)


def view_timeout() -> None:
    """Persistent views: None overleeft een gateway-herstart."""
    return None


def custom_id_for(gmail_id: str, code: str) -> str:
    gid = str(gmail_id or "").strip()
    cde = str(code or "").strip() or OTHER_CODE
    cid = f"{PREFIX}{gid}:{cde}"
    if len(cid) > MAX_CUSTOM_ID:
        cid = cid[:MAX_CUSTOM_ID]
    return cid


def parse_custom_id(custom_id: str) -> Optional[Tuple[str, str]]:
    raw = str(custom_id or "")
    if not raw.startswith(PREFIX):
        return None
    rest = raw[len(PREFIX) :]
    if ":" not in rest:
        return None
    gmail_id, code = rest.split(":", 1)
    if not gmail_id or not code:
        return None
    return gmail_id, code


def parse_action_blocks(text: str) -> List[Dict[str, Any]]:
    blocks: List[Dict[str, Any]] = []
    for match in BLOCK_RE.finditer(text or ""):
        raw = match.group(1).strip()
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict):
            continue
        gmail_id = str(data.get("gmail_id") or "").strip()
        if not gmail_id:
            continue
        acties = data.get("acties")
        if acties is None:
            acties = []
        if not isinstance(acties, list):
            continue
        data = dict(data)
        data["gmail_id"] = gmail_id
        data["acties"] = [a for a in acties if isinstance(a, dict)]
        blocks.append(data)
    return blocks


def strip_action_blocks(text: str) -> str:
    stripped = BLOCK_RE.sub("", text or "")
    # Collapse leftover blank runs from the fence removal.
    stripped = re.sub(r"\n{3,}", "\n\n", stripped)
    return stripped.strip()


def _sanitize_code(code: str, fallback: str) -> str:
    cde = re.sub(r"[^A-Za-z0-9_-]", "", str(code or ""))
    if not cde:
        cde = fallback
    return cde[:32]


def _clip_label(label: str) -> str:
    text = " ".join(str(label or "").split())
    if not text:
        return ""
    if len(text) <= MAX_LABEL:
        return text
    return text[: MAX_LABEL - 1].rstrip() + "…"


def build_button_specs(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """1–4 inhoudelijke knoppen uit déze mail, plus altijd Iets anders."""
    gmail_id = str(payload.get("gmail_id") or "").strip()
    specs: List[Dict[str, Any]] = []
    used_codes = {OTHER_CODE}
    for idx, actie in enumerate(payload.get("acties") or []):
        if len(specs) >= MAX_CONTENT_BUTTONS:
            break
        if not isinstance(actie, dict):
            continue
        label = _clip_label(actie.get("label") or "")
        if not label:
            continue
        code = _sanitize_code(actie.get("code") or "", f"a{idx}")
        if code in used_codes:
            code = f"{code}{idx}"
        used_codes.add(code)
        specs.append(
            {
                "code": code,
                "label": label,
                "kind": str(actie.get("kind") or "custom"),
                "custom_id": custom_id_for(gmail_id, code),
                "style": 1 if idx == 0 else 2,
            }
        )
    specs.append(
        {
            "code": OTHER_CODE,
            "label": OTHER_LABEL,
            "kind": "other",
            "custom_id": custom_id_for(gmail_id, OTHER_CODE),
            "style": 2,
        }
    )
    return specs


def build_components_payload(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    specs = build_button_specs(payload)
    row = {
        "type": 1,
        "components": [
            {
                "type": 2,
                "style": int(spec.get("style") or 2),
                "label": spec["label"],
                "custom_id": spec["custom_id"],
            }
            for spec in specs[:5]
        ],
    }
    return [row]


def _actions_dir() -> Path:
    return STATE_DIR / "actions"


def _action_path(gmail_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", gmail_id)
    return _actions_dir() / f"{safe}.json"


def save_action_state(payload: Dict[str, Any]) -> Path:
    gmail_id = str(payload.get("gmail_id") or "").strip()
    if not gmail_id:
        raise ValueError("gmail_id ontbreekt")
    path = _action_path(gmail_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    stored = dict(payload)
    stored["gmail_id"] = gmail_id
    stored.setdefault("saved_at", datetime.now(_BRUSSELS).isoformat())
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(stored, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def load_action_state(gmail_id: str) -> Optional[Dict[str, Any]]:
    path = _action_path(gmail_id)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def load_all_action_states() -> List[Dict[str, Any]]:
    folder = _actions_dir()
    if not folder.exists():
        return []
    out: List[Dict[str, Any]] = []
    for path in sorted(folder.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(data, dict) and data.get("gmail_id"):
            out.append(data)
    return out


def prepare_delivery(text: str) -> Dict[str, Any]:
    """Strip het actieblok en lever knoppen + state voor de eerste mail."""
    blocks = parse_action_blocks(text or "")
    visible = strip_action_blocks(text or "")
    payload = blocks[0] if blocks else None
    components = build_components_payload(payload) if payload else []
    if payload:
        save_action_state(payload)
    return {
        "content": visible or (text or ""),
        "payload": payload,
        "components": components,
        "blocks": blocks,
    }


def _default_gmail_runner(argv: List[str]) -> Any:
    cmd = ["python3", str(GAPI), *argv]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}"
        raise RuntimeError(err)
    raw = (proc.stdout or "").strip()
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"raw": raw}


def _find_actie(payload: Dict[str, Any], code: str) -> Optional[Dict[str, Any]]:
    for actie in payload.get("acties") or []:
        if isinstance(actie, dict) and str(actie.get("code") or "") == code:
            return actie
    return None


def _parse_when(when: str, now: datetime) -> datetime:
    text = (when or "4h").strip().lower()
    match = re.fullmatch(r"(\d+)\s*([mhd])", text)
    if not match:
        return now + timedelta(hours=4)
    amount = int(match.group(1))
    unit = match.group(2)
    if unit == "m":
        return now + timedelta(minutes=amount)
    if unit == "h":
        return now + timedelta(hours=amount)
    return now + timedelta(days=amount)


def _save_reminder(gmail_id: str, due: datetime, label: str) -> Path:
    folder = STATE_DIR / "reminders"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{gmail_id}.json"
    payload = {
        "gmail_id": gmail_id,
        "due": due.isoformat(),
        "label": label,
    }
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def handle_click(
    custom_id: str,
    *,
    gmail_runner: Optional[Callable[[List[str]], Any]] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    parsed = parse_custom_id(custom_id)
    if not parsed:
        return {
            "ok": False,
            "mutated": False,
            "message_nl": "Onbekende knop.",
            "readback": None,
        }
    gmail_id, code = parsed
    payload = load_action_state(gmail_id)
    if not payload:
        return {
            "ok": False,
            "mutated": False,
            "message_nl": "Die mail ken ik niet meer. Typ in #inbox wat je wilt.",
            "readback": None,
        }

    runner = gmail_runner or _default_gmail_runner
    stamp = now or datetime.now(_BRUSSELS)

    if code == OTHER_CODE:
        return {
            "ok": True,
            "mutated": False,
            "message_nl": "Ok. Typ in #inbox wat je wilt dat er gebeurt.",
            "readback": None,
        }

    actie = _find_actie(payload, code)
    kind = str((actie or {}).get("kind") or "custom")
    label = str((actie or {}).get("label") or code)

    if kind in {"send_draft", "send", "reply"}:
        concept = payload.get("concept") or {}
        to = str(concept.get("to") or "").strip()
        subject = str(concept.get("subject") or "").strip()
        body = str(concept.get("body") or "").strip()
        if not to or not body:
            return {
                "ok": False,
                "mutated": False,
                "message_nl": "Er staat geen concept klaar om te versturen.",
                "readback": None,
            }
        argv = ["gmail", "send", "--to", to, "--body", body]
        if subject:
            argv.extend(["--subject", subject])
        readback = runner(argv)
        return {
            "ok": True,
            "mutated": True,
            "message_nl": f"{label}. Verstuurd.",
            "readback": readback,
        }

    if kind == "archive":
        argv = ["gmail", "modify", gmail_id, "--remove-labels", "INBOX"]
        readback = runner(argv)
        return {
            "ok": True,
            "mutated": True,
            "message_nl": "Gearchiveerd.",
            "readback": readback,
        }

    if kind == "remind":
        when = str((actie or {}).get("when") or "4h")
        due = _parse_when(when, stamp)
        _save_reminder(gmail_id, due, label)
        return {
            "ok": True,
            "mutated": False,
            "message_nl": "Ok, ik herinner je later.",
            "readback": {"due": due.isoformat()},
        }

    return {
        "ok": True,
        "mutated": False,
        "message_nl": f"Ok, {label.lower()}.",
        "readback": None,
    }


def is_inboxmail_interaction(custom_id: str) -> bool:
    return bool(parse_custom_id(custom_id))
