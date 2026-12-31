"""
core/research_publish.py
Публикация карточек исследований в тему (старт/завершение).
Секретные исследования (secret=true, известно всем = false) не публикуются.
Если карточка старта не выложилась (published=false) — при завершении публикуется
новая финальная карточка. Если выложилась — редактируется то же сообщение.
"""
from __future__ import annotations

import html
import logging
from typing import Any

from aiogram.enums import ParseMode

from core.research import get_tech

log = logging.getLogger("warlord.research.publish")

DEFAULT_CHAT_ID = -1002446986804
DEFAULT_TOPIC_ID = 238416
DEFAULT_TOPIC_URL = "https://t.me/c/2446986804/238416"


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


def research_topic_url() -> str:
    """Явная ссылка на тему исследований (RESEARCH_TOPIC_URL или из chat/topic id)."""
    try:
        from bot import config
        url = str(getattr(config, "RESEARCH_TOPIC_URL", "") or "").strip()
        if url:
            return url
        chat_id = int(getattr(config, "TARGET_CHAT_ID", 0) or DEFAULT_CHAT_ID)
        topic = int(getattr(config, "RESEARCH_TOPIC_ID", 0) or DEFAULT_TOPIC_ID)
        chat_part = str(abs(chat_id)).removeprefix("100")
        if chat_part and topic > 0:
            return f"https://t.me/c/{chat_part}/{topic}"
    except Exception:  # noqa: BLE001
        pass
    return DEFAULT_TOPIC_URL


def get_runtime_bot() -> Any:
    """Глобальный экземпляр бота FastAPI (устанавливается в bot.main)."""
    try:
        import api.api as api_mod
        return getattr(api_mod, "bot_instance", None)
    except Exception:  # noqa: BLE001
        return None


def _bot_from_token() -> Any:
    """Отдельный транспортный бот для веб-процесса (без polling).

    Нужен, когда API и бот работают в разных процессах/сервисах.

    Возвращает (bot | None, created: bool).
    """
    try:
        from bot.config import BOT_TOKEN
        token = str(BOT_TOKEN or "").strip()
        if not token:
            log.warning("Публикация исследования: BOT_TOKEN не задан в окружении веб-процесса")
            return None, False
        from aiogram import Bot
        return Bot(token=token), True
    except Exception as e:  # noqa: BLE001
        log.warning("Публикация исследования: не удалось создать транспортного бота: %s", e)
        return None, False


def _acquire_bot(bot: Any) -> tuple[Any, bool]:
    """Вернуть (bot, created). created=True — бота нужно закрыть после отправки."""
    if bot is not None:
        return bot, False
    runtime = get_runtime_bot()
    if runtime is not None:
        return runtime, False
    return _bot_from_token()


async def _close_temp_bot(bot: Any, created: bool) -> None:
    if bot is None or not created:
        return
    try:
        await bot.session.close()
    except Exception:  # noqa: BLE001
        pass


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


def _topic_link_line() -> str:
    url = html.escape(research_topic_url())
    return f'🔗 <b>Тема исследований:</b> <a href="{url}">открыть</a>'


def publish_allowed(tech: dict[str, Any], known_to_all: bool | None = None) -> bool:
    """Секретное исследование публикуется только при known_to_all=True."""
    if not tech.get("secret"):
        return True
    if known_to_all is None:
        known_to_all = bool(tech.get("known_to_all", False))
    return bool(known_to_all)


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
    text += f"\n{_topic_link_line()}"
    return text


def build_research_finish_text(country_name: str, tech: dict[str, Any]) -> str:
    country = html.escape(str(country_name or ""))
    name = html.escape(str(tech.get("name") or ""))
    branch = html.escape(str(tech.get("branch_name") or tech.get("branch") or ""))
    level = html.escape(str(tech.get("level_name") or tech.get("level") or ""))
    text = (
        f"✅ <b>Страна {country}</b> завершила исследование <b>{name}</b> "
        f"(<i>{branch}, {level}</i>). ✅ Исследовано."
    )
    text += f"\n{_topic_link_line()}"
    return text


def _message_id_of(bot_result: Any) -> int | None:
    if bot_result is None:
        return None
    if isinstance(bot_result, dict):
        for key in ("message_id", "id"):
            value = bot_result.get(key)
            if isinstance(value, int):
                return value
        return None
    for attr in ("message_id", "id"):
        value = getattr(bot_result, attr, None)
        if isinstance(value, int):
            return value
    return None


async def _send_research_card(bot: Any, text: str) -> tuple[int | None, bool]:
    bot, created = _acquire_bot(bot)
    if bot is None:
        log.warning("Публикация исследования пропущена: нет доступного бота")
        return None, False
    try:
        msg = await bot.send_message(
            chat_id=research_chat_id(),
            text=text,
            parse_mode=ParseMode.HTML,
            message_thread_id=research_topic_id(),
        )
        message_id = _message_id_of(msg)
        if message_id is None:
            log.warning("Публикация исследования: Telegram не вернул message_id")
            return None, False
        return message_id, True
    except Exception as e:  # noqa: BLE001
        log.warning(
            "Не удалось опубликовать карточку исследования (chat_id=%s, thread=%s): %s",
            research_chat_id(),
            research_topic_id(),
            e,
        )
        return None, False
    finally:
        await _close_temp_bot(bot, created)


async def publish_research_start(
    bot: Any,
    country_name: str,
    tech_id: str,
    known_to_all: bool | None = None,
) -> tuple[int | None, bool]:
    """Опубликовать карточку старта. Возвращает (message_id, published)."""
    tech = get_tech(tech_id)
    if not tech or not publish_allowed(tech, known_to_all):
        return None, False
    return await _send_research_card(bot, build_research_start_text(country_name, tech))


async def publish_research_finish(
    bot: Any,
    country_name: str,
    tech_id: str,
    message_id: int | None = None,
    known_to_all: bool | None = None,
    published: bool | None = None,
) -> tuple[int | None, bool]:
    """Завершить публикацию: редактировать старт (если он был выложен) или
    опубликовать финальную карточку (fallback). Возвращает (message_id, published)."""
    tech = get_tech(tech_id)
    if not tech or not publish_allowed(tech, known_to_all):
        return None, False
    if published is None:
        published = message_id is not None
    if message_id is not None and published:
        bot, created = _acquire_bot(bot)
        if bot is None:
            log.warning("Не удалось отредактировать сообщение исследования: нет доступного бота")
            return None, False
        try:
            await bot.edit_message_text(
                chat_id=research_chat_id(),
                message_id=int(message_id),
                text=build_research_finish_text(country_name, tech),
                parse_mode=ParseMode.HTML,
            )
            return int(message_id), True
        except Exception as e:  # noqa: BLE001
            log.warning(
                "Не удалось отредактировать сообщение исследования %s: %s — публикую новое",
                message_id,
                e,
            )
        finally:
            await _close_temp_bot(bot, created)
    # Старт не выложен или редактирование не удалось — публикуем одно финальное
    return await _send_research_card(bot, build_research_finish_text(country_name, tech))
