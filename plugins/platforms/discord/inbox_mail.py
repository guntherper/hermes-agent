"""Dynamische Gmail-triageknoppen voor Discord #inbox.

De cron-agent verzint labels uit de mailinhoud en stopt ze in een
parseerbaar ```inbox-acties```-blok. Deze laag leest dat blok, bouwt
1–4 inhoudelijke knoppen (plus altijd ``Iets anders``), bewaart state
en voert een klik uit. Geen gesloten catalogus van knopnamen.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from uuid import uuid4
from zoneinfo import ZoneInfo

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

logger = logging.getLogger(__name__)

_BRUSSELS = ZoneInfo("Europe/Brussels")
GMAIL_TIMEOUT_SECONDS = 45
CLICK_FAIL_NL = "Dat is mislukt. Typ in #inbox wat je wilt."
DEFAULT_CLOCK = (8, 0)


def _default_hermes_home() -> Path:
    # Inbox-mail cron + gateway draaien op het default-profiel. Een geremapte
    # HOME (subprofiel) mag de state niet verplaatsen — dus Path.home(), niet
    # get_hermes_home().
    return Path.home() / ".hermes"


def _inbox_mail_state_dir() -> Path:
    override = os.environ.get("INBOX_MAIL_STATE_DIR")
    if override:
        return Path(override)
    return _default_hermes_home() / "cron" / "state" / "inbox-mail"


def _gmail_api_script() -> Path:
    return (
        _default_hermes_home()
        / "skills"
        / "productivity"
        / "google-workspace"
        / "scripts"
        / "google_api.py"
    )


STATE_DIR = _inbox_mail_state_dir()
GAPI = _gmail_api_script()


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


def _safe_filename(gmail_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", gmail_id)


def _action_path(gmail_id: str) -> Path:
    return _actions_dir() / f"{_safe_filename(gmail_id)}.json"


def _atomic_write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".json.tmp-{uuid4().hex[:8]}")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def save_action_state(payload: Dict[str, Any]) -> Path:
    gmail_id = str(payload.get("gmail_id") or "").strip()
    if not gmail_id:
        raise ValueError("gmail_id ontbreekt")
    path = _action_path(gmail_id)
    existing = load_action_state(gmail_id)
    stored = dict(payload)
    stored["gmail_id"] = gmail_id
    if existing:
        # Herpost van dezelfde mail mag clicks niet opnieuw klikbaar maken:
        # unie van consumed_codes, en velden die clicks nodig hebben behouden
        # als het nieuwe blok ze weglaat.
        merged = dict(existing)
        old_codes = _consumed_codes(existing)
        new_codes = _consumed_codes(stored)
        merged.update(stored)
        merged["consumed_codes"] = list(dict.fromkeys([*old_codes, *new_codes]))
        stored = merged
    stored.setdefault("saved_at", datetime.now(_BRUSSELS).isoformat())
    _atomic_write_json(path, stored)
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


def _run_json_process(cmd: List[str], timeout: int, timeout_label: str) -> Any:
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, check=False, timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{timeout_label}-timeout na {timeout}s") from exc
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


def _default_gmail_runner(argv: List[str]) -> Any:
    return _run_json_process(
        ["python3", str(GAPI), *argv],
        GMAIL_TIMEOUT_SECONDS,
        "gmail",
    )


def _find_actie(payload: Dict[str, Any], code: str) -> Optional[Dict[str, Any]]:
    wanted = str(code or "")
    used_codes = {OTHER_CODE}
    for idx, actie in enumerate(payload.get("acties") or []):
        if not isinstance(actie, dict):
            continue
        label = _clip_label(actie.get("label") or "")
        if not label:
            continue
        cde = _sanitize_code(actie.get("code") or "", f"a{idx}")
        if cde in used_codes:
            cde = f"{cde}{idx}"
        used_codes.add(cde)
        if cde == wanted:
            return actie
        if len(used_codes) - 1 >= MAX_CONTENT_BUTTONS:
            break
    return None


def next_morning_8(now: datetime) -> datetime:
    """Volgende 08:00 Europe/Brussels (vandaag als het nog geen 8u is)."""
    eight = now.replace(hour=8, minute=0, second=0, microsecond=0)
    if now < eight:
        return eight
    return eight + timedelta(days=1)


REMIND_MENU_CODE = "remindmenu"
EIGEN_VALUE = "eigen"
EIGEN_LABEL = "Eigen tijd…"
REMIND_MENU_PLACEHOLDER = "Herinner wanneer?"
STATS_FILENAME = "reminder_stats.json"
MIN_RECORDS_FOR_LEARNED_ORDER = 3
LEARNED_MIN_COUNT = 2
STALE_DAYS = 45
FREQ_WINDOW_DAYS = 30
MAX_SELECT_OPTIONS = 25

SEED_OPTIONS: List[Dict[str, Any]] = [
    {"label": "Morgen 08:00 (default)", "value": "morgen-08"},
    {"label": "Over 2 uur", "value": "over2u"},
    {"label": "Vanavond 20:00", "value": "vanavond-20"},
    {"label": "Volgende week maandag 08:00", "value": "weekma-08"},
]
SEED_VALUES = {s["value"] for s in SEED_OPTIONS}


def _stats_path() -> Path:
    return STATE_DIR / STATS_FILENAME


def load_reminder_stats() -> Dict[str, Any]:
    path = _stats_path()
    if not path.exists():
        return {"keuzes": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"keuzes": []}
    if not isinstance(data, dict):
        return {"keuzes": []}
    keuzes = data.get("keuzes")
    if not isinstance(keuzes, list):
        return {"keuzes": []}
    clean: List[Dict[str, Any]] = []
    for item in keuzes:
        if isinstance(item, dict) and item.get("patroon"):
            clean.append(item)
    return {"keuzes": clean}


def _parse_stats_at(raw: Any, now: datetime) -> Optional[datetime]:
    text = str(raw or "")
    if not text:
        return None
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        tz = now.tzinfo or _BRUSSELS
        stamp = stamp.replace(tzinfo=tz)
    return stamp


def _keuze_stamp(item: Dict[str, Any], now: datetime) -> Optional[datetime]:
    return _parse_stats_at(item.get("at"), now)


def append_reminder_choice(patroon: str, now: datetime) -> None:
    code = str(patroon or "").strip()
    if not code:
        return
    stats = load_reminder_stats()
    stats["keuzes"].append({"patroon": code, "at": now.isoformat()})
    _atomic_write_json(_stats_path(), stats)


def _round_minutes_to_quarter(minute: int) -> Tuple[int, int]:
    """Geeft (uur-delta, afgeronde minuut 00/15/30/45)."""
    quarter, rem = divmod(int(minute), 15)
    if rem >= 8:
        quarter += 1
    if quarter >= 4:
        return 1, 0
    return 0, quarter * 15


def _parse_eigen_pattern(patroon: str) -> Optional[Tuple[Optional[int], int, int]]:
    """eigen:<HH>, eigen:<HH>:<MM> of eigen:<DD>-<HH>:<MM> → (dag|None, uur, min)."""
    raw = str(patroon or "")
    if not raw.startswith("eigen:"):
        return None
    rest = raw[len("eigen:") :]
    day_match = re.fullmatch(r"(\d{2})-(\d{2}):(\d{2})", rest)
    if day_match:
        day, hour, minute = (
            int(day_match.group(1)),
            int(day_match.group(2)),
            int(day_match.group(3)),
        )
        if not (1 <= day <= 31 and 0 <= hour <= 23 and 0 <= minute <= 59):
            return None
        return day, hour, minute
    hm = re.fullmatch(r"(\d{2}):(\d{2})", rest)
    if hm:
        hour, minute = int(hm.group(1)), int(hm.group(2))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            return None
        return None, hour, minute
    hour_only = re.fullmatch(r"(\d{2})", rest)
    if hour_only:
        hour = int(hour_only.group(1))
        if not 0 <= hour <= 23:
            return None
        return None, hour, 0
    return None


def _eigen_menu_label(hour: int, minute: int) -> str:
    clock = f"{hour:02d}:{minute:02d}"
    if 5 <= hour <= 11:
        prefix = "Ochtend"
    elif 12 <= hour <= 17:
        prefix = "Middag"
    elif 18 <= hour <= 23:
        prefix = "Avond"
    else:
        prefix = "Nacht"
    return f"{prefix} {clock}"


def _label_for_pattern(patroon: str) -> str:
    for seed in SEED_OPTIONS:
        if seed["value"] == patroon:
            return str(seed["label"])
    parsed = _parse_eigen_pattern(patroon)
    if parsed:
        day, hour, minute = parsed
        label = _eigen_menu_label(hour, minute)
        if day is not None:
            label = f"{label} ({day}e)"
        return label[:100]
    return patroon


def build_remind_menu_options(
    now: datetime,
    stats: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Koud: exact de 5 seeds. Warm: data-gedreven, Eigen tijd altijd laatst."""
    data = stats if isinstance(stats, dict) else load_reminder_stats()
    keuzes = [k for k in (data.get("keuzes") or []) if isinstance(k, dict) and k.get("patroon")]

    last_at: Dict[str, datetime] = {}
    total_count: Dict[str, int] = {}
    window_count: Dict[str, int] = {}
    window_start = now - timedelta(days=FREQ_WINDOW_DAYS)
    stale_before = now - timedelta(days=STALE_DAYS)

    for item in keuzes:
        patroon = str(item.get("patroon") or "")
        if not patroon or patroon == EIGEN_VALUE:
            continue
        stamp = _keuze_stamp(item, now)
        total_count[patroon] = total_count.get(patroon, 0) + 1
        if stamp is not None:
            prev = last_at.get(patroon)
            if prev is None or stamp > prev:
                last_at[patroon] = stamp
            if stamp >= window_start:
                window_count[patroon] = window_count.get(patroon, 0) + 1

    def _is_stale(patroon: str) -> bool:
        latest = last_at.get(patroon)
        if latest is None:
            return False
        return latest <= stale_before

    candidates: List[str] = []
    for seed in SEED_OPTIONS:
        value = str(seed["value"])
        if not _is_stale(value):
            candidates.append(value)
    for patroon, count in total_count.items():
        if patroon in SEED_VALUES or patroon == EIGEN_VALUE:
            continue
        if count < LEARNED_MIN_COUNT:
            continue
        if _is_stale(patroon):
            continue
        if _parse_eigen_pattern(patroon) is None:
            # Ongeldig/onbekend patroon (bv. eigen:25) hoort niet in het menu.
            continue
        if patroon not in candidates:
            candidates.append(patroon)

    use_seed_order = len(keuzes) < MIN_RECORDS_FOR_LEARNED_ORDER
    if use_seed_order:
        ordered = list(candidates)
    else:
        def _sort_key(patroon: str) -> Tuple[int, float, str]:
            latest = last_at.get(patroon)
            recent_ts = latest.timestamp() if latest is not None else float("-inf")
            return (-window_count.get(patroon, 0), -recent_ts, patroon)

        ordered = sorted(candidates, key=_sort_key)

    max_content = MAX_SELECT_OPTIONS - 1
    ordered = ordered[:max_content]

    # Geen default op de eerste optie: Discord stuurt geen klik als die al
    # gekozen staat. De bovenste tijdsoptie was daardoor dood.
    opts: List[Dict[str, Any]] = [
        {"label": _label_for_pattern(patroon), "value": patroon} for patroon in ordered
    ]
    opts.append({"label": EIGEN_LABEL, "value": EIGEN_VALUE})
    return opts


# Maanden (Belgische schrijfwijze + afkortingen) voor datumvormen zoals «1/10».
_MAANDEN = {
    "januari": 1, "jan": 1, "feb": 2, "februari": 2, "maart": 3, "mrt": 3,
    "april": 4, "apr": 4, "mei": 5, "juni": 6, "jun": 6, "juli": 7,
    "jul": 7, "augustus": 8, "aug": 8, "september": 9, "sep": 9,
    "oktober": 10, "okt": 10, "november": 11, "nov": 11, "december": 12,
    "dec": 12,
}
_MAANDEN_NL = [
    "januari", "februari", "maart", "april", "mei", "juni",
    "juli", "augustus", "september", "oktober", "november", "december",
]

# Ordinalen voor «eerste zaterdag van volgende maand»-vormen.
_ORDINALEN = {
    "eerste": 1, "1e": 1, "1ste": 1,
    "tweede": 2, "2e": 2, "2de": 2,
    "derde": 3, "3e": 3, "3de": 3,
    "vierde": 4, "4e": 4, "4de": 4,
    "vijfde": 5, "5e": 5, "5de": 5,
    "laatste": -1,
}

_WEEKDAYS = {
    "maandag": 0,
    "ma": 0,
    "dinsdag": 1,
    "di": 1,
    "woensdag": 2,
    "woe": 2,
    "wo": 2,
    "donderdag": 3,
    "do": 3,
    "vrijdag": 4,
    "vr": 4,
    "zaterdag": 5,
    "zat": 5,
    "za": 5,
    "zondag": 6,
    "zo": 6,
}


def remind_menu_custom_id(gmail_id: str) -> str:
    return custom_id_for(gmail_id, REMIND_MENU_CODE)


def build_remind_menu_row(gmail_id: str, now: datetime) -> Dict[str, Any]:
    options: List[Dict[str, Any]] = []
    for spec in build_remind_menu_options(now):
        options.append({"label": spec["label"], "value": spec["value"]})
    return {
        "type": 1,
        "components": [
            {
                "type": 3,
                "custom_id": remind_menu_custom_id(gmail_id),
                "placeholder": REMIND_MENU_PLACEHOLDER,
                "min_values": 1,
                "max_values": 1,
                "options": options,
            }
        ],
    }


def _parse_clock_fragment(chunk: str) -> Optional[Tuple[int, int]]:
    text = str(chunk or "").strip().lower()
    if not text:
        return None
    match = re.fullmatch(r"(\d{1,2})[:.](\d{2})", text)
    if match:
        hour, minute = int(match.group(1)), int(match.group(2))
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return hour, minute
        return None
    match = re.fullmatch(r"(\d{1,2})u(\d{2})?", text)
    if match:
        hour = int(match.group(1))
        minute = int(match.group(2) or 0)
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return hour, minute
    return None


def _clock_or_default(fragment: Optional[str]) -> Tuple[int, int]:
    clock = _parse_clock_fragment(fragment) if fragment else None
    return clock if clock is not None else DEFAULT_CLOCK


def _text_has_weekday(text: str) -> bool:
    parts = str(text or "").strip().lower().split(None, 1)
    return bool(parts) and parts[0] in _WEEKDAYS


def _text_has_date_anchor(text: str) -> bool:
    """Weekdag óf echte kalenderdatum in de tekst → patroon mag dag-anker krijgen."""
    t = str(text or "").strip().lower()
    if _text_has_weekday(t):
        return True
    if re.fullmatch(r"\d{1,2}\s*[/.\-\s]\s*\d{1,2}(?:\s+.*)?", t):
        return True
    parts = t.split(None, 1)
    return bool(parts) and parts[0] in _MAANDEN


def _n_weekday_of_month(
    year: int,
    month: int,
    weekday: int,
    n: int,
) -> Optional[int]:
    """Dagnummer van de n-de (of laatste, n=-1) `<weekday>` in de maand."""
    import calendar as _cal

    days_in_month = _cal.monthrange(year, month)[1]
    matching = [d for d in range(1, days_in_month + 1)
                if datetime(year, month, d).weekday() == weekday]
    if not matching:
        return None
    if n == -1:
        return matching[-1]
    if 1 <= n <= len(matching):
        return matching[n - 1]
    return None


def _due_for_ordinaal_weekdag(
    now: datetime,
    ordinaal: int,
    weekday: int,
    hour: int,
    minute: int,
    *,
    start_next_month: bool = False,
) -> datetime:
    """«eerste zaterdag»: deze maand indien nog toekomstig, anders volgende.

    Met ``start_next_month`` («van volgende maand») slaat hij de huidige
    maand over. Bestaat de n-de <weekdag> niet in een maand (bv. 5e
    zaterdag), dan de eerstvolgende maand waarin hij wél bestaat.
    """
    tz = now.tzinfo or _BRUSSELS
    step0 = 1 if start_next_month else 0
    months = []
    for step in range(step0, 16):
        month = now.month + step
        months.append((now.year + (month - 1) // 12, (month - 1) % 12 + 1))
    for year, month in months:
        day = _n_weekday_of_month(year, month, weekday, ordinaal)
        if day is None:
            continue
        candidate = datetime(year, month, day, hour, minute, 0, tzinfo=tz)
        if candidate > now:
            return candidate
    return next_morning_8(now)  # pragma: no cover — 16 maanden vooruit bestaat altijd


def parse_eigen_tijd(text: str, now: datetime) -> Tuple[datetime, bool]:
    """Parse NL-tijd. Onzin → (next_morning_8, True)."""
    raw = " ".join(str(text or "").strip().lower().split())
    if not raw:
        return next_morning_8(now), True

    if re.fullmatch(r"over\s+(een\s+)?half\s*u(?:ur)?", raw):
        return now + timedelta(minutes=30), False

    rel = re.fullmatch(r"over\s+(\d+)\s*(min(?:uten)?|u(?:ur|ren)?|h)", raw)
    if rel:
        amount = int(rel.group(1))
        unit = rel.group(2)
        if unit.startswith("min"):
            return now + timedelta(minutes=amount), False
        return now + timedelta(hours=amount), False

    # --- Ordinalen: «eerste zaterdag van volgende maand», «laatste vrijdag» ---
    # Vóór de kale weekdag-tak, anders wordt «eerste» als onzin genegeerd.
    om = re.fullmatch(
        r"(eerste|tweede|derde|vierde|vijfde|laatste|\d{1,2}\s*e(?:ste)?|"
        r"\d{1,2}\s*ste|de\s+laatste)\s+"
        r"(maandag|dinsdag|woensdag|donderdag|vrijdag|zaterdag|zondag|"
        r"ma|di|woe|wo|do|vr|za|zo)"
        r"(?:\s+(?:van\s+|in\s+)?(?:de\s+|deze\s+)?(volgende\s+)?maand)?"
        r"(?:\s+(?:om\s+)?(\d{1,2}\s*u(?:\d{2})?|\d{1,2}:\d{2}))?",
        raw,
    )
    if om and om.group(1) in _ORDINALEN:
        ordinaal = _ORDINALEN[om.group(1)]
        wd_txt = om.group(2)
        weekday = _WEEKDAYS.get(wd_txt)
        if weekday is not None:
            hour, minute = _clock_or_default(om.group(4))
            due = _due_for_ordinaal_weekdag(
                now, ordinaal, weekday, hour, minute,
                start_next_month=bool(om.group(3)),
            )
            return due, False

    parts = raw.split(None, 1)
    weekday = _WEEKDAYS.get(parts[0])
    if weekday is not None:
        hour, minute = _clock_or_default(parts[1] if len(parts) > 1 else None)
        days_ahead = (weekday - now.weekday()) % 7
        candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if days_ahead == 0 and candidate <= now:
            days_ahead = 7
        if days_ahead:
            candidate = (now + timedelta(days=days_ahead)).replace(
                hour=hour, minute=minute, second=0, microsecond=0
            )
        return candidate, False

    # --- Datumvormen: «1/10», «1-10», «1.10», «1 10», «1 oktober», «oktober» ---
    # Vóór de kale klok-parser: «1.10» is 1 oktober (01:10 niet), en een geldige
    # maandsplit zonder dag is altijd een datum («20.45» is géén datum).
    # Optioneel gevolgd door een uurfragment («9u», «14u30», «14:30»).
    dag_txt = None
    maand = None
    rest = ""
    m = re.fullmatch(r"(\d{1,2})\s*[/.\-\s]\s*(\d{1,2})(?:\s+(.*))?", raw)
    if m and 1 <= int(m.group(2)) <= 12:
        dag_txt, maand, rest = m.group(1), int(m.group(2)), m.group(3) or ""
    else:
        m = re.fullmatch(r"(\d{1,2})\s*[/.\-]?\s*(\w+)\s*(.*)", raw)
        if m and m.group(2) in _MAANDEN:
            dag_txt, maand, rest = m.group(1), _MAANDEN[m.group(2)], m.group(3)
        else:
            m = re.fullmatch(r"(\w+)(?:\s+(.*))?", raw)
            if m and m.group(1) in _MAANDEN:
                maand = _MAANDEN[m.group(1)]
                rest = m.group(2) or ""

    if maand is not None:
        hour, minute = _clock_or_default(rest or None)
        dag = int(dag_txt) if dag_txt is not None else 1
        if 1 <= dag <= 31:
            due = _due_for_exact_date(now, dag, maand, hour, minute)
            return due, False
        return next_morning_8(now), True

    clock = _parse_clock_fragment(raw)
    if clock:
        hour, minute = clock
        candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate <= now:
            candidate += timedelta(days=1)
        return candidate, False

    if re.fullmatch(r"\d+\s*[mhd]", raw) or raw in {"later", "ochtend", "morgen", "ochtend8"}:
        text = (raw or "ochtend").strip().lower()
        if text in {"", "later", "ochtend", "morgen", "ochtend8"}:
            return next_morning_8(now), False
        match = re.fullmatch(r"(\d+)\s*([mhd])", text)
        if not match:
            return next_morning_8(now), False
        amount = int(match.group(1))
        unit = match.group(2)
        if unit == "m":
            return now + timedelta(minutes=amount), False
        if unit == "h":
            return now + timedelta(hours=amount), False
        return now + timedelta(days=amount), False

    return next_morning_8(now), True


def pattern_for_eigen_due(due: datetime, *, with_day: bool = False) -> str:
    extra_hours, rounded_min = _round_minutes_to_quarter(due.minute)
    rounded = due.replace(minute=0, second=0, microsecond=0) + timedelta(
        hours=extra_hours, minutes=rounded_min
    )
    hh = f"{rounded.hour:02d}"
    mm = f"{rounded.minute:02d}"
    if with_day:
        return f"eigen:{rounded.day:02d}-{hh}:{mm}"
    if rounded.minute == 0:
        return f"eigen:{hh}"
    return f"eigen:{hh}:{mm}"


def _due_for_monthday(now: datetime, day: int, hour: int, minute: int) -> datetime:
    tz = now.tzinfo or _BRUSSELS

    def build(year: int, month: int) -> Optional[datetime]:
        try:
            return datetime(year, month, day, hour, minute, 0, tzinfo=tz)
        except ValueError:
            return None

    candidate = build(now.year, now.month)
    if candidate is not None and candidate > now:
        return candidate
    for step in range(1, 14):
        month = now.month + step
        year = now.year + (month - 1) // 12
        month = (month - 1) % 12 + 1
        candidate = build(year, month)
        if candidate is not None and candidate > now:
            return candidate
    return next_morning_8(now)


def _due_for_exact_date(
    now: datetime,
    dag: int,
    maand: int,
    hour: int,
    minute: int,
) -> datetime:
    """Echte kalenderdatum («1/10» = 1 oktober): dit jaar, anders volgend jaar.

    Bestaat de dag niet in die maand (bv. 31/2 — typfout), dan de eerlijke
    fallback in plaats van een gok die een jaar fout kan zitten.
    """
    tz = now.tzinfo or _BRUSSELS
    for year in (now.year, now.year + 1):
        try:
            candidate = datetime(year, maand, dag, hour, minute, 0, tzinfo=tz)
        except ValueError:
            continue
        if candidate > now:
            return candidate
    return next_morning_8(now)


def due_for_pattern(
    patroon: str,
    now: datetime,
    *,
    eigen_tekst: Optional[str] = None,
) -> Tuple[datetime, bool, str]:
    """Geeft (due, gebruikte-fallback, te-loggen patroon)."""
    code = str(patroon or "").strip()
    if code == "morgen-08":
        return next_morning_8(now), False, code
    if code == "over2u":
        return now + timedelta(hours=2), False, code
    if code == "vanavond-20":
        twenty = now.replace(hour=20, minute=0, second=0, microsecond=0)
        if now < twenty:
            return twenty, False, code
        return twenty + timedelta(days=1), False, code
    if code == "weekma-08":
        this_monday = now.date() - timedelta(days=now.weekday())
        next_monday = this_monday + timedelta(days=7)
        due = datetime(
            next_monday.year,
            next_monday.month,
            next_monday.day,
            8,
            0,
            0,
            tzinfo=now.tzinfo or _BRUSSELS,
        )
        return due, False, code

    parsed = _parse_eigen_pattern(code)
    if parsed:
        day, hour, minute = parsed
        if day is None:
            candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if candidate <= now:
                candidate += timedelta(days=1)
            return candidate, False, code
        return _due_for_monthday(now, day, hour, minute), False, code

    if code == EIGEN_VALUE or eigen_tekst is not None:
        due, fallback = parse_eigen_tijd(eigen_tekst or "", now)
        if fallback:
            return due, True, "morgen-08"
        return due, False, pattern_for_eigen_due(
            due, with_day=_text_has_date_anchor(eigen_tekst or "")
        )

    return next_morning_8(now), True, "morgen-08"


def handle_remind_choice(
    gmail_id: str,
    patroon: str,
    *,
    now: Optional[datetime] = None,
    eigen_tekst: Optional[str] = None,
) -> Dict[str, Any]:
    gid = str(gmail_id or "").strip()
    stamp = now or datetime.now(_BRUSSELS)
    payload = load_action_state(gid)
    if not payload:
        return {
            "ok": False,
            "mutated": False,
            "message_nl": "Die mail ken ik niet meer. Typ in #inbox wat je wilt.",
            "readback": None,
        }
    due, fallback, log_patroon = due_for_pattern(patroon, stamp, eigen_tekst=eigen_tekst)
    onderwerp = str(payload.get("onderwerp") or "die mail")
    van = str(payload.get("van") or "")
    label = str(payload.get("onderwerp") or "Herinner later")
    _save_reminder(gid, due, label, onderwerp=onderwerp, van=van)
    try:
        append_reminder_choice(log_patroon, stamp)
    except Exception:
        logger.exception("inbox-mail reminder-stats schrijven mislukt")
    ack = format_reminder_ack(due, stamp, onderwerp)
    if fallback:
        ack = f"Ik begreep de tijd niet, dus {ack}"
    return {
        "ok": True,
        "mutated": False,
        "message_nl": ack,
        "readback": {"due": due.isoformat()},
    }


def format_reminder_ack(due: datetime, now: datetime, onderwerp: str) -> str:
    onderwerp = " ".join(str(onderwerp or "die mail").split()) or "die mail"
    day = due.date()
    today = now.date()
    if day == today:
        when = f"Vandaag {due.strftime('%H:%M')}"
    elif day == today + timedelta(days=1):
        when = f"Morgen {due.strftime('%H:%M')}"
    else:
        when = f"Op {due.day} {_MAANDEN_NL[due.month - 1]} om {due.strftime('%H:%M')}"
    return f"{when} in dit kanaal: {onderwerp}. Zeg stop als het niet moet."


def _reminders_dir() -> Path:
    return STATE_DIR / "reminders"


def _reminder_path(gmail_id: str) -> Path:
    return _reminders_dir() / f"{_safe_filename(gmail_id)}.json"


def _save_reminder(
    gmail_id: str,
    due: datetime,
    label: str,
    *,
    onderwerp: str = "",
    van: str = "",
) -> Path:
    path = _reminder_path(gmail_id)
    payload = {
        "gmail_id": gmail_id,
        "due": due.isoformat(),
        "label": label,
        "onderwerp": onderwerp,
        "van": van,
    }
    _atomic_write_json(path, payload)
    return path


def list_due_reminders(now: datetime) -> List[Dict[str, Any]]:
    folder = _reminders_dir()
    if not folder.exists():
        return []
    due_list: List[Dict[str, Any]] = []
    for path in sorted(folder.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict) or not data.get("gmail_id"):
            continue
        raw_due = str(data.get("due") or "")
        try:
            due = datetime.fromisoformat(raw_due)
        except ValueError:
            continue
        if due.tzinfo is None:
            due = due.replace(tzinfo=_BRUSSELS)
        if now.tzinfo is None:
            stamp = now.replace(tzinfo=_BRUSSELS)
        else:
            stamp = now
        if due <= stamp:
            data = dict(data)
            data["_path"] = str(path)
            due_list.append(data)
    return due_list


def mark_reminder_fired(gmail_id: str) -> None:
    path = _reminder_path(gmail_id)
    if path.exists():
        path.unlink()


def format_reminder_fire(reminder: Dict[str, Any], action: Optional[Dict[str, Any]]) -> str:
    onderwerp = str(
        (action or {}).get("onderwerp")
        or reminder.get("onderwerp")
        or "openstaande mail"
    )
    van = str((action or {}).get("van") or reminder.get("van") or "")
    lines = ["Herinnering mail", "", f"Onderwerp: {onderwerp}"]
    if van:
        lines.append(f"Van: {van}")
    lines.append("Dit stond nog open. Knoppen staan er weer onder — of typ wat je wilt.")
    return "\n".join(lines)


def _result(
    *,
    ok: bool,
    mutated: bool,
    message_nl: str,
    readback: Any = None,
    **extra: Any,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "ok": ok,
        "mutated": mutated,
        "message_nl": message_nl,
        "readback": readback,
    }
    out.update(extra)
    return out


def _consumed_codes(payload: Dict[str, Any]) -> List[str]:
    raw = payload.get("consumed_codes") or []
    if not isinstance(raw, list):
        return []
    return [str(c) for c in raw]


def _mark_consumed(payload: Dict[str, Any], code: str) -> None:
    consumed = _consumed_codes(payload)
    if code not in consumed:
        consumed.append(code)
    payload["consumed_codes"] = consumed
    save_action_state(payload)


DRIVE_TIMEOUT_SECONDS = 90


def _drive_script() -> Path:
    return _default_hermes_home() / "scripts" / "inbox_mail_drive.py"


DRIVE_SCRIPT = _drive_script()


def _is_drive_action(kind: str, code: str) -> bool:
    return kind == "drive" or code == "drive"


def _default_drive_runner(payload: Dict[str, Any], actie: Dict[str, Any]) -> Any:
    gmail_id = str(payload.get("gmail_id") or "").strip()
    cmd = ["python3", str(DRIVE_SCRIPT), "--gmail-id", gmail_id]
    for key in ("datum", "leverancier", "nummer", "omschrijving", "soort"):
        val = str(actie.get(key) or "").strip()
        if val:
            cmd.extend([f"--{key}", val])
    return _run_json_process(cmd, DRIVE_TIMEOUT_SECONDS, "drive")


def _handle_drive_click(
    payload: Dict[str, Any],
    actie: Dict[str, Any],
    code: str,
    drive_runner: Optional[Callable[[Dict[str, Any], Dict[str, Any]], Any]],
) -> Dict[str, Any]:
    runner_drive = drive_runner or _default_drive_runner
    try:
        readback = runner_drive(payload, actie)
    except Exception:
        logger.exception("inbox-mail drive-klik mislukt")
        return _result(ok=False, mutated=False, message_nl=CLICK_FAIL_NL)
    if not isinstance(readback, dict):
        readback = {"raw": readback}
    pad = str(readback.get("pad") or "").strip()
    link = str(readback.get("webViewLink") or "").strip()
    if not pad and not link:
        return _result(
            ok=False,
            mutated=False,
            message_nl="Drive-opslag gaf geen pad terug. Typ in #inbox wat je wilt.",
        )
    _mark_consumed(payload, code)
    lines = ["Opgeslagen in Drive."]
    if pad:
        lines.append(pad)
    if link:
        lines.append(link)
    return _result(
        ok=True,
        mutated=True,
        message_nl="\n".join(lines),
        readback=readback,
    )


def _iso_datetime(value: str) -> datetime:
    text = str(value or "").strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        raise ValueError("tijdzone ontbreekt")
    return parsed


def _nl_stamp(moment: datetime) -> str:
    local = moment.astimezone(_BRUSSELS)
    dagen = ["maandag", "dinsdag", "woensdag", "donderdag", "vrijdag", "zaterdag", "zondag"]
    return (
        f"{dagen[local.weekday()]} {local.day} {_MAANDEN_NL[local.month - 1]} "
        f"{local.year}, {local:%H:%M}"
    )


def _schedule_slots(actie: Dict[str, Any]) -> List[Dict[str, Any]]:
    slots: List[Dict[str, Any]] = []
    raw = actie.get("datums")
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, str) and item.strip():
                slots.append({
                    "datum": item.strip(),
                    "duur_minuten": actie.get("duur_minuten"),
                    "einde": actie.get("einde"),
                })
            elif isinstance(item, dict) and str(item.get("datum") or "").strip():
                slots.append(item)
    datum = str(actie.get("datum") or "").strip()
    if datum and not any(str(slot.get("datum") or "").strip() == datum for slot in slots):
        slots.insert(0, {
            "datum": datum,
            "duur_minuten": actie.get("duur_minuten"),
            "einde": actie.get("einde"),
        })
    return slots


def _slot_end(slot: Dict[str, Any], start: datetime) -> Optional[datetime]:
    einde = str(slot.get("einde") or "").strip()
    if einde:
        return _iso_datetime(einde)
    raw = slot.get("duur_minuten")
    if raw is None or str(raw).strip() == "":
        return None
    minutes = int(raw)
    if minutes <= 0:
        return None
    return start + timedelta(minutes=minutes)


def _start_matches(requested: datetime, got: str) -> bool:
    parsed = _iso_datetime(got)
    want = requested.astimezone(_BRUSSELS).replace(second=0, microsecond=0)
    have = parsed.astimezone(_BRUSSELS).replace(second=0, microsecond=0)
    return want == have


def _default_calendar_runner(event: Dict[str, Any]) -> Any:
    argv = [
        "calendar", "create",
        "--summary", str(event.get("summary") or ""),
        "--start", str(event.get("start") or ""),
        "--end", str(event.get("end") or ""),
    ]
    location = str(event.get("location") or "").strip()
    if location:
        argv.extend(["--location", location])
    description = str(event.get("description") or "").strip()
    if description:
        argv.extend(["--description", description])
    return _run_json_process(
        ["python3", str(GAPI), *argv],
        GMAIL_TIMEOUT_SECONDS,
        "agenda",
    )


def _handle_schedule_click(
    payload: Dict[str, Any],
    actie: Dict[str, Any],
    code: str,
    label: str,
    calendar_runner: Optional[Callable[[Dict[str, Any]], Any]],
) -> Dict[str, Any]:
    slots = _schedule_slots(actie)
    if not slots:
        return _result(
            ok=False,
            mutated=False,
            message_nl="Geen datum in de actie. Niets geboekt.",
        )
    prepared: List[Tuple[datetime, datetime, Dict[str, Any]]] = []
    for slot in slots:
        try:
            start = _iso_datetime(str(slot.get("datum") or ""))
            end = _slot_end(slot, start)
        except (TypeError, ValueError):
            return _result(
                ok=False,
                mutated=False,
                message_nl="De datum in de actie is onleesbaar. Niets geboekt.",
            )
        if end is None or end <= start:
            return _result(
                ok=False,
                mutated=False,
                message_nl="Geen duur bij de datum. Niets geboekt.",
            )
        prepared.append((start, end, slot))

    runner = calendar_runner or _default_calendar_runner
    titel = str(actie.get("titel") or label).strip() or label
    booked: List[Dict[str, Any]] = []
    for start, end, slot in prepared:
        event = {
            "summary": str(slot.get("titel") or titel),
            "start": start.isoformat(),
            "end": end.isoformat(),
            "location": str(slot.get("locatie") or actie.get("locatie") or "").strip(),
            "description": str(slot.get("omschrijving") or actie.get("omschrijving") or "").strip(),
        }
        try:
            readback = runner(event)
        except Exception:
            logger.exception("inbox-mail agenda-klik mislukt")
            if booked:
                _mark_consumed(payload, code)
            return _result(
                ok=False,
                mutated=bool(booked),
                message_nl=CLICK_FAIL_NL,
                readback=booked,
            )
        if not isinstance(readback, dict):
            readback = {}
        event_id = str(readback.get("id") or "").strip()
        got_start = str(readback.get("start") or "").strip()
        if not event_id or not got_start or not _start_matches(start, got_start):
            if booked:
                _mark_consumed(payload, code)
            return _result(
                ok=False,
                mutated=bool(booked),
                message_nl="Agenda gaf de tijd niet terug. Niet als geboekt gemeld.",
                readback=booked,
            )
        booked.append(readback)

    _mark_consumed(payload, code)
    lines = ["In de agenda gezet."]
    for item in booked:
        try:
            lines.append(_nl_stamp(_iso_datetime(str(item.get("start") or ""))))
        except ValueError:
            lines.append(str(item.get("start") or ""))
        link = str(item.get("htmlLink") or "").strip()
        if link:
            lines.append(link)
    return _result(
        ok=True,
        mutated=True,
        message_nl="\n".join(lines),
        readback=booked,
    )


def handle_click(
    custom_id: str,
    *,
    gmail_runner: Optional[Callable[[List[str]], Any]] = None,
    drive_runner: Optional[Callable[[Dict[str, Any], Dict[str, Any]], Any]] = None,
    calendar_runner: Optional[Callable[[Dict[str, Any]], Any]] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    parsed = parse_custom_id(custom_id)
    if not parsed:
        return _result(ok=False, mutated=False, message_nl="Onbekende knop.")
    gmail_id, code = parsed
    payload = load_action_state(gmail_id)
    if not payload:
        return _result(
            ok=False,
            mutated=False,
            message_nl="Die mail ken ik niet meer. Typ in #inbox wat je wilt.",
        )

    runner = gmail_runner or _default_gmail_runner
    stamp = now or datetime.now(_BRUSSELS)

    if code == OTHER_CODE:
        return _result(
            ok=True,
            mutated=False,
            message_nl="Ok. Typ in #inbox wat je wilt dat er gebeurt.",
        )

    actie = _find_actie(payload, code)
    if actie is None:
        return _result(ok=False, mutated=False, message_nl="Onbekende knop.")
    if code in _consumed_codes(payload):
        return _result(ok=False, mutated=False, message_nl="Die actie is al uitgevoerd.")

    kind = str(actie.get("kind") or "custom")
    label = str(actie.get("label") or code)

    if _is_drive_action(kind, code):
        return _handle_drive_click(payload, actie, code, drive_runner)

    if kind in {"send_draft", "send", "reply"}:
        concept = payload.get("concept") or {}
        to = str(concept.get("to") or "").strip()
        subject = str(concept.get("subject") or "").strip()
        body = str(concept.get("body") or "").strip()
        if not to or not body:
            return _result(
                ok=False,
                mutated=False,
                message_nl="Er staat geen concept klaar om te versturen.",
            )
        argv = ["gmail", "send", "--to", to, "--body", body]
        if subject:
            argv.extend(["--subject", subject])
        readback = runner(argv)
        _mark_consumed(payload, code)
        return _result(
            ok=True,
            mutated=True,
            message_nl=f"{label}. Verstuurd.",
            readback=readback,
        )

    if kind == "archive":
        argv = ["gmail", "modify", gmail_id, "--remove-labels", "INBOX"]
        readback = runner(argv)
        _mark_consumed(payload, code)
        return _result(
            ok=True,
            mutated=True,
            message_nl="Gearchiveerd.",
            readback=readback,
        )

    if kind == "remind":
        components = build_components_payload(payload)
        components.append(build_remind_menu_row(gmail_id, stamp))
        return _result(
            ok=True,
            mutated=False,
            message_nl="Kies wanneer je herinnerd wilt worden.",
            show_remind_menu=True,
            components=components,
            payload=payload,
        )

    if kind == "schedule":
        return _handle_schedule_click(payload, actie, code, label, calendar_runner)

    if kind == "custom":
        concept = payload.get("concept") or {}
        body = str(concept.get("body") or "").strip() if isinstance(concept, dict) else ""
        if not body:
            return _result(
                ok=False,
                mutated=False,
                message_nl="Er staat geen concepttekst klaar voor deze actie.",
            )
        hint = str(actie.get("copy_hint") or "").strip() or "Kopieer deze tekst:"
        return _result(
            ok=True,
            mutated=False,
            message_nl=f"{hint}\n```\n{body}\n```",
        )

    return _result(ok=True, mutated=False, message_nl=f"Ok, {label.lower()}.")
