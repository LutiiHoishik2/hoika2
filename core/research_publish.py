"""
core/research_publish.py
Публикация карточек исследований в тему (старт/завершение).
Секретные исследования (secret=true) не публикуются. Ошибки публикации только логируются.
"""
from __future__ import annotations

import html
import logging
from typing import Any

from aiogram.enums import ParseMode

from core.research import get_tech

log = logging.getLogger("warlord.research.publish")

DEFAULT_CHAT_ID = -1002446986804
DEFAULT_TOPIC_ID = 65881


def research_chat_id() -> int:
    try:
        from bot import config
        return int(getattr(config, "TARGET_CHAT_ID", 0) or DEFAULT_CHAT_ID)
    except Exception:  # noqa: BLE001
        return DEFAULT_CHAT_ID


def research_topic_id() -> int:
    """RESEARCH_TOPIC_ID из конфига, иначе тема новостей 65881."""
    try:
        from bot import config
        topic = int(getattr(config, "RESEARCH_TOPIC_ID", 0) or 0)
        if topic > 0:
            return topic
        return int(getattr(config, "NEWS_TOPIC_ID", 0) or DEFAULT_TOPIC_ID)
    except Exception:  # noqa: BLE001
        return DEFAULT_TOPIC_ID


def get_runtime_bot() -> Any:
    """Глобальный экземпляр бота FastAPI (устанавливается в bot.main)."""
    try:
        import api.api as api_mod
        return getattr(api_mod, "bot_instance", None)
    except Exception:  # noqa: BLE001
        return None


def _short_details(tech: dict[str, Any]) -> str:
    desc = str(tech.get("description") or "").strip()
    stats = [str(s).strip() for s in (tech.get("stats") or []) if str(s).strip()]
    parts: list[str] = []
    if desc:
        parts.append(html.escape(desc))
    if stats:
        parts.append(html.escape("; ".join(stats[:3])))
    text = " ".join(parts)
    if len(text) > 400:
        text = text[:397].rstrip() + "..."
    return text


def build_research_start_text(country_name: str, tech: dict[str, Any]) -> str:
    country = html.escape(str(country_name or ""))
    name = html.escape(str(tech.get("name") or ""))
    branch = html.escape(str(tech.get("branch_name") or tech.get("branch") or ""))
    level = html.escape(str(tech.get("level_name") or tech.get("level") or ""))
    details = _short_details(tech)
    text = (
        f"🔬 <b>Страна {country}</b> начала исследование <b>{name}</b> "
        f"(<i>{branch}, {level}</i>). "
        f"Стоимость: <code>{int(tech.get('cost') or 0)}</code> ВР, "
        f"время: <code>{int(tech.get('hours') or 0)}</code> ч."
    )
    if details:
        text += f" {details}."
    return text


def build_research_finish_text(country_name: str, tech: dict[str, Any]) -> str:
    country = html.escape(str(country_name or ""))
    name = html.escape(str(tech.get("name") or ""))
    branch = html.escape(str(tech.get("branch_name") or tech.get("branch") or ""))
    level = html.escape(str(tech.get("level_name") or tech.get("level") or ""))
    details = _short_details(tech)
    text = (
        f"🔬 <b>Страна {country}</b> завершила исследование <b>{name}</b> "
        f"(<i>{branch}, {level}</i>)."
    )
    if details:
        text += f" {details}."
    return text


async def _send_research_card(bot: Any, text: str) -> bool:
    if bot is None:
        bot = get_runtime_bot()
    if bot is None:
        log.debug("Публикация исследования пропущена: бот не запущен")
        return False
    try:
        await bot.send_message(
            chat_id=research_chat_id(),
            text=text,
            parse_mode=ParseMode.HTML,
            message_thread_id=research_topic_id(),
        )
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("Не удалось опубликовать карточку исследования: %s", e)
        return False


async def publish_research_start(bot: Any, country_name: str, tech_id: str) -> bool:
    tech = get_tech(tech_id)
    if not tech or tech.get("secret"):
        return False
    return await _send_research_card(bot, build_research_start_text(country_name, tech))


async def publish_research_finish(bot: Any, country_name: str, tech_id: str) -> bool:
    tech = get_tech(tech_id)
    if not tech or tech.get("secret"):
        return False
    return await _send_research_card(bot, build_research_finish_text(country_name, tech))
