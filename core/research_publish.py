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
from datetime import datetime, timezone
from typing import Any

from aiogram.enums import ParseMode

from core.research import get_tech
from core.tech_specs import spec_lines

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
    spec_text = ""
    try:
        from core.tech_specs import spec_short_summary

        spec_text = spec_short_summary(str(tech.get("id") or ""), tech, max_lines=10)
    except Exception:  # noqa: BLE001
        spec_text = ""
    parts: list[str] = []
    if desc:
        parts.append(html.escape(desc))
    if spec_text:
        parts.append(html.escape(spec_text))
    elif stats:
        parts.append(html.escape("; ".join(stats[:3])))
    text = " ".join(parts)
    if len(text) > 700:
        text = text[:697].rstrip() + "..."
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
    details = _short_details(tech)
    text = (
        f"✅ <b>Страна {country}</b> завершила исследование <b>{name}</b> "
        f"(<i>{branch}, {level}</i>). ✅ Исследовано."
    )
    if details:
        text += f"\n{details}"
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


# ---------------------------------------------------------------------------
# Block 7: уведомления кураторам войны (war_curator) в ЛС
# ---------------------------------------------------------------------------
def build_curator_research_text(
    country_name: str,
    tech: dict[str, Any],
    event: str,
    ends_at: str | None = None,
) -> str:
    """Текст уведомления куратору войны о старте/завершении исследования."""
    country = html.escape(str(country_name or ""))
    name = html.escape(str(tech.get("name") or tech.get("id") or ""))
    branch = html.escape(str(tech.get("branch_name") or tech.get("branch") or ""))
    level = html.escape(str(tech.get("level_name") or tech.get("level") or ""))
    cost = int(tech.get("cost") or 0)
    hours = int(tech.get("hours") or 0)
    secret = bool(tech.get("secret"))
    spec_text = ""
    try:
        lines = spec_lines(str(tech.get("id") or ""), tech)
        spec_text = html.escape("; ".join(
            ln for ln in lines if not ln.startswith("Описание:") and not ln.startswith("Черновые")
        ))
    except Exception:  # noqa: BLE001
        spec_text = ""
    if event == "finish":
        head = f"✅ <b>Исследование завершено:</b> {name}"
    else:
        head = f"🔬 <b>Начато исследование:</b> {name}"
    lines_out = [
        head,
        f"🏴 Страна: <b>{country}</b>",
        f"🔬 Исследование: <b>{name}</b> (<i>{branch}, {level}</i>)",
        f"💰 Стоимость: <b>{cost}</b> ВР",
        f"⏱ Срок: <b>{hours}</b> ч" + (f", завершение: {html.escape(str(ends_at))}" if ends_at else ""),
    ]
    if secret:
        lines_out.append("🔒 <b>СЕКРЕТНО, НЕ ПУБЛИКОВАТЬ</b>")
    if spec_text:
        lines_out.append(f"📋 <b>Характеристики:</b> {spec_text}")
    if tech.get("id"):
        lines_out.append(f"<code>tech_id={html.escape(str(tech.get('id')))}</code>")
    return "\n".join(lines_out)


async def notify_research_curators(
    bot: Any,
    country_name: str,
    tech_id: str,
    event: str = "start",
    ends_at: str | None = None,
    actor_id: int | None = None,
) -> int:
    """Отправить уведомление всем war_curator в ЛС. Без падений и без дублей.

    Возвращает число успешно отправленных сообщений. Отметка о доставке-попытке
    хранится в research_curator_notifications (country, tech_id, event), поэтому
    перезапуск scheduler не приводит к повторной рассылке.
    """
    try:
        from core.research import get_tech

        tech = get_tech(tech_id) or {"id": tech_id, "name": tech_id, "cost": 0, "hours": 0}
    except Exception as e:  # noqa: BLE001
        log.warning("Уведомление кураторов %s: не удалось получить исследование: %s", tech_id, e)
        return 0
    try:
        from api.auth import get_users_by_role

        curators = get_users_by_role("war_curator")
    except Exception as e:  # noqa: BLE001
        log.warning("Уведомление кураторов %s: не удалось получить список кураторов: %s", tech_id, e)
        return 0
    if not curators:
        return 0

    # Дедупликация (перезапуск scheduler / повтор вызова)
    try:
        from bot.db import _connect as _db_connect

        conn = _db_connect()
        try:
            cur = conn.execute(
                """INSERT OR IGNORE INTO research_curator_notifications
                   (country_name, tech_id, event, created_at) VALUES (?, ?, ?, ?)""",
                (
                    country_name,
                    tech_id,
                    event,
                    datetime.now(timezone.utc).isoformat(timespec="seconds"),
                ),
            )
            conn.commit()
            if cur.rowcount == 0:
                return 0
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        log.debug("Дедупликация уведомлений кураторов недоступна: %s", e)

    text = build_curator_research_text(country_name, tech, event, ends_at=ends_at)
    # Собственный бот или временный (если передан None)
    own_bot = bot
    created = False
    if own_bot is None:
        try:
            from core.research_publish import get_runtime_bot

            own_bot = get_runtime_bot()
        except Exception:  # noqa: BLE001
            own_bot = None
    if own_bot is None:
        try:
            own_bot = _bot_from_token()
            created = own_bot is not None
        except Exception as e:  # noqa: BLE001
            log.warning("Уведомление кураторов %s: нет доступного бота: %s", tech_id, e)
            return 0
    sent = 0
    try:
        for user in curators:
            tg_id = user.get("telegram_id")
            if not tg_id:
                continue
            try:
                await own_bot.send_message(
                    chat_id=int(tg_id),
                    text=text,
                    parse_mode=ParseMode.HTML,
                )
                sent += 1
            except Exception as e:  # noqa: BLE001
                log.warning(
                    "Не удалось отправить уведомление куратору %s (tg=%s) по %s: %s",
                    user.get("id"), tg_id, tech_id, e,
                )
    finally:
        if created:
            try:
                await _close_temp_bot(own_bot, True)
            except Exception:  # noqa: BLE001
                pass
    return sent
