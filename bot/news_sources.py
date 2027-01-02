"""
bot/news_sources.py
Проверка доверенных источников новостей.

Новости учитываются только если источник доверенный:
- пользователь из списка NEWS_TRUSTED_USER_IDS (через запятую) или ADMIN_ID;
- канал из списка NEWS_TRUSTED_CHANNELS (ссылки/@username/ID через запятую);
- канал, указанный в анкете страны (countries.channel_link).
"""
from __future__ import annotations

import re
from typing import Any

_NUMERIC_RE = re.compile(r"^-?\d+$")
_USERNAME_RE = re.compile(r"^[a-z0-9_]{3,}$")


def normalize_channel_ref(value: Any) -> str:
    """Нормализовать ссылку/username/ID канала в единый ключ.

    Возвращает:
    - username без @ (нижний регистр) для публичных каналов;
    - строку числового chat_id (например, -1002446986804) для приватных/числовых;
    - пустую строку, если распознать канал не удалось.
    """
    raw = str(value or "").strip()
    if not raw:
        return ""
    raw = raw.strip("<>()[]{}\"'«»„“”‘’.,;")
    if not raw:
        return ""
    low = raw.lower()

    # Ссылки t.me / telegram.me / telegram.dog (в т.ч. с /s/ и ссылкой на пост)
    m = re.search(
        r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.(?:me|dog))/(?:s/)?(.+)",
        low,
    )
    if m:
        parts = [p for p in m.group(1).strip("/").split("/") if p and p != "s"]
        if not parts:
            return ""
        if parts[0] == "c" and len(parts) >= 2 and parts[1].isdigit():
            return f"-100{parts[1]}"
        if parts[0] == "joinchat":
            return ""
        candidate = parts[0].lstrip("@")
        return candidate if _USERNAME_RE.match(candidate) else ""

    low = raw.lstrip("@").lower()
    if _NUMERIC_RE.match(low):
        return low
    if _USERNAME_RE.match(low):
        return low
    return ""


def _parse_user_ids(raw: str) -> set[int]:
    ids: set[int] = set()
    for part in re.split(r"[\s,;]+", str(raw or "")):
        part = part.strip()
        if _NUMERIC_RE.match(part):
            try:
                ids.add(int(part))
            except (TypeError, ValueError):
                pass
    return ids


def _parse_channels(raw: str) -> set[str]:
    channels: set[str] = set()
    for part in re.split(r"[\s,;]+", str(raw or "")):
        ref = normalize_channel_ref(part)
        if ref:
            channels.add(ref)
    return channels


def trusted_user_ids() -> set[int]:
    from .config import ADMIN_ID, NEWS_TRUSTED_USER_IDS_RAW

    ids = _parse_user_ids(NEWS_TRUSTED_USER_IDS_RAW)
    try:
        if int(ADMIN_ID or 0) > 0:
            ids.add(int(ADMIN_ID))
    except (TypeError, ValueError):
        pass
    return ids


def trusted_channels() -> set[str]:
    """Каналы из env + каналы из анкет активных стран."""
    from .config import NEWS_TRUSTED_CHANNELS_RAW

    channels = _parse_channels(NEWS_TRUSTED_CHANNELS_RAW)
    try:
        from .db import get_active_countries, safe_get

        for c in get_active_countries():
            ref = normalize_channel_ref(safe_get(c, "channel_link"))
            if ref:
                channels.add(ref)
    except Exception:  # noqa: BLE001
        pass
    return channels


def is_trusted_news_source(
    sender_id: Any = None,
    sender_chat_id: Any = None,
    sender_chat_username: Any = None,
) -> bool:
    """True, если источник новости доверенный (пользователь или канал)."""
    if sender_id is not None:
        try:
            if int(sender_id) in trusted_user_ids():
                return True
        except (TypeError, ValueError):
            pass

    channels = trusted_channels()
    if sender_chat_username:
        ref = normalize_channel_ref(sender_chat_username)
        if ref and ref in channels:
            return True
    if sender_chat_id is not None:
        try:
            cid = str(int(sender_chat_id))
        except (TypeError, ValueError):
            cid = str(sender_chat_id).strip()
        if cid and cid in channels:
            return True
        if cid.startswith("-100") and cid[4:] in channels:
            return True
    return False


def is_untrusted_news_source(
    sender_id: Any = None,
    sender_chat_id: Any = None,
    sender_chat_username: Any = None,
) -> bool:
    """True, только если источник ЯВНО указан и не входит в доверенные.

    Записи без метаданных источника (sender_id/sender_chat_id/username = NULL)
    — это старый импорт истории из темы новостей; их нельзя молча терять.
    """
    has_sender = (
        sender_id is not None
        or sender_chat_id is not None
        or bool(str(sender_chat_username or "").strip())
    )
    if not has_sender:
        return False
    return not is_trusted_news_source(sender_id, sender_chat_id, sender_chat_username)


def telegram_sender_fields(message: Any) -> dict[str, Any]:
    """Достать поля источника из aiogram Message."""
    from_user = getattr(message, "from_user", None)
    sender_chat = getattr(message, "sender_chat", None)
    return {
        "sender_id": getattr(from_user, "id", None) if from_user is not None else None,
        "sender_chat_id": getattr(sender_chat, "id", None) if sender_chat is not None else None,
        "sender_chat_username": getattr(sender_chat, "username", None) if sender_chat is not None else None,
    }
