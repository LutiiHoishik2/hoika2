"""
bot/topics.py
Обработка сообщений из тем супергруппы (анкеты, новости, карточки).

Бот сохраняет входящие сообщения из настроенных тем в очередь topic_queue,
а админ может вручную запустить обработку через команду /обработать
или кнопку в админ-панели.

Для анкет: ИИ проверяет, написано ли "принято" / "отклонено".
При "принято" — страна добавляется в БД.
Для новостей: извлекается событие и обновляется карточка страны.
"""
from __future__ import annotations

import json
import logging
from typing import Any
from aiogram import Router, F, Bot
from aiogram.types import Message
from aiogram.enums import ParseMode
import aiohttp

from .config import (
    TARGET_CHAT_ID,
    TOPIC_APPLICATIONS,
    TOPIC_NEWS_COUNTRIES,
    TOPIC_CARDS_COUNTRIES,
    TOPIC_CARDS_FACTIONS,
    TOPIC_WARS,
    DEEPSEEK_API_KEY,
    DEEPSEEK_BASE_URL,
    DEEPSEEK_MODEL,
    ADMIN_ID,
    log,
)
from .db import (
    save_topic_message,
    get_unprocessed_by_topic,
    mark_topic_message_processed,
    save_change_log,
    get_country_by_name,
    clear_topic_queue,
    clear_pending_news,
)
from api.db_countries import create_country
from .news import process_pending_news
from .userbot import userbot, USERBOT_TOPICS

router = Router(name="warlord_topics")

# ---------------------------------------------------------------------------
# ХЭНДЛЕРЫ: сохраняем сообщения из тем в очередь topic_queue
# ---------------------------------------------------------------------------

_TOPIC_IDS = {
    TOPIC_APPLICATIONS: "анкеты",
    TOPIC_NEWS_COUNTRIES: "новости стран",
    TOPIC_CARDS_COUNTRIES: "карточки стран",
    TOPIC_CARDS_FACTIONS: "карточки группировок",
    TOPIC_WARS: "войны стран",
}


@router.message(F.chat.id == TARGET_CHAT_ID)
async def handle_any_topic(message: Message) -> None:
    """Ловит любое сообщение из целевой супергруппы и сохраняет в очередь,
    если оно принадлежит одной из настроенных тем."""
    thread_id = message.message_thread_id
    if not thread_id or thread_id not in _TOPIC_IDS:
        return

    topic_name = _TOPIC_IDS[thread_id]
    text = message.text or message.caption or ""
    if not text.strip():
        return

    queue_id = save_topic_message(
        topic_id=thread_id,
        message_id=message.message_id,
        content=text,
        sender_id=message.from_user.id if message.from_user else None,
    )
    log.info(
        "Сообщение из темы '%s' (topic_id=%s) сохранено в очередь id=%s",
        topic_name,
        thread_id,
        queue_id,
    )


# ---------------------------------------------------------------------------
# ИИ: проверка анкеты (принято / отклонено)
# ---------------------------------------------------------------------------

APPLICATION_CHECK_PROMPT = """Ты — модератор заявок на регистрацию страны в игре Warlord RP.

Прочитай текст заявки и определи:
1. Статус: "принято" или "отклонено" или "неизвестно"
2. Если статус "принято" — извлеки название страны (country_name) и правителя (ruler, если есть)

Верни ТОЛЬКО валидный JSON без markdown-обёртки, без текста до и после.

Примеры:
Вход: "Заявка на регистрацию страны Россия принята. Правитель: Путин."
Выход: {{"status":"принято","country_name":"Россия","ruler":"Путин"}}

Вход: "Заявка Германии отклонена, недостаточно данных."
Выход: {{"status":"отклонено","country_name":"Германия","ruler":null}}

Вход: "Привет, хотим зарегистрировать Францию"
Выход: {{"status":"неизвестно","country_name":null,"ruler":null}}

Текст заявки: {text}

JSON:"""


async def check_application_with_ai(text: str) -> dict[str, Any]:
    """Отправляет текст анкеты в ИИ и возвращает вердикт принято/отклонено."""
    if not DEEPSEEK_API_KEY:
        return {"status": "неизвестно", "country_name": None, "ruler": None}

    headers = {
        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": DEEPSEEK_MODEL,
        "messages": [
            {"role": "system", "content": "Ты модератор заявок Warlord RP. Отвечай только JSON."},
            {"role": "user", "content": APPLICATION_CHECK_PROMPT.format(text=text)},
        ],
        "temperature": 0.1,
        "max_tokens": 300,
    }

    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{DEEPSEEK_BASE_URL}/chat/completions",
                headers=headers,
                json=payload,
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                if resp.status != 200:
                    log.error("AI application check error %s: %s", resp.status, await resp.text())
                    return {"status": "неизвестно", "country_name": None, "ruler": None}
                data = await resp.json()
                raw = data["choices"][0]["message"]["content"].strip()
                if raw.startswith("```json"):
                    raw = raw[7:]
                if raw.startswith("```"):
                    raw = raw[3:]
                if raw.endswith("```"):
                    raw = raw[:-3]
                raw = raw.strip()
                return json.loads(raw)
    except Exception as e:
        log.exception("Ошибка ИИ-проверки анкеты: %s", e)
        return {"status": "неизвестно", "country_name": None, "ruler": None}


# ---------------------------------------------------------------------------
# ОБРАБОТКА АНКЕТ
# ---------------------------------------------------------------------------

def check_application_fallback(text: str) -> dict[str, Any]:
    """Fallback-проверка анкеты по ключевым словам, если LLM вернул 'неизвестно'."""
    import re

    text_lower = text.lower()

    # Ключевые слова принятия
    accepted_keywords = ["принят", "одобрен", "утвержден", "утверждён", "заявка одобрена", "заявка принята"]
    # Ключевые слова отклонения
    rejected_keywords = ["отклонен", "отклонён", "отказ", "не принят", "не одобрен", "заявка отклонена"]

    is_accepted = any(k in text_lower for k in accepted_keywords)
    is_rejected = any(k in text_lower for k in rejected_keywords)

    if is_accepted and not is_rejected:
        # Пытаемся извлечь название страны
        country_match = re.search(r"страна\s+([^\s:,;.!?]+)", text_lower)
        ruler_match = re.search(r"правитель\s*[:]\s*([^\s:,;.!?]+)", text_lower)
        return {
            "status": "принято",
            "country_name": country_match.group(1).strip().title() if country_match else None,
            "ruler": ruler_match.group(1).strip() if ruler_match else None,
        }
    if is_rejected and not is_accepted:
        country_match = re.search(r"страна\s+([^\s:,;.!?]+)", text_lower)
        return {
            "status": "отклонено",
            "country_name": country_match.group(1).strip().title() if country_match else None,
            "ruler": None,
        }

    return {"status": "неизвестно", "country_name": None, "ruler": None}


async def process_applications(bot: Bot) -> dict[str, int]:
    """Обрабатывает необработанные сообщения из темы анкет.
    ИИ определяет принято/отклонено. При принятии — создаёт страну в БД.
    Возвращает статистику: {принято, отклонено, неизвестно, ошибок}."""
    stats = {"принято": 0, "отклонено": 0, "неизвестно": 0, "ошибок": 0}
    items = get_unprocessed_by_topic(TOPIC_APPLICATIONS, limit=100)

    for item in items:
        qid = item["id"]
        text = item["content"]
        try:
            verdict = await check_application_with_ai(text)
            status = verdict.get("status", "неизвестно")
            country_name = verdict.get("country_name")
            ruler = verdict.get("ruler")

            # Fallback: если LLM не определил статус, пробуем ключевые слова
            if status == "неизвестно":
                fallback = check_application_fallback(text)
                if fallback.get("status") != "неизвестно":
                    log.info("Fallback распознал анкету: %s", fallback)
                    status = fallback["status"]
                    country_name = fallback.get("country_name")
                    ruler = fallback.get("ruler")

            if status == "принято" and country_name:
                # Проверяем, не существует ли уже такая страна
                existing = get_country_by_name(country_name)
                if existing:
                    log.warning("Страна '%s' уже существует в БД, пропускаем", country_name)
                    mark_topic_message_processed(qid)
                    stats["неизвестно"] += 1
                    continue

                ok, msg = create_country(
                    {
                        "name": country_name,
                        "status": "active",
                        "ruler": ruler or "",
                    },
                    admin_id=ADMIN_ID,
                )
                if ok:
                    save_change_log(
                        country_name=country_name,
                        content=f"Страна создана из анкеты (тема анкет). {msg}",
                        event_type="country_created_from_application",
                    )
                    log.info("Анкета принята: страна '%s' создана (%s)", country_name, msg)
                    stats["принято"] += 1
                else:
                    log.error("Не удалось создать страну '%s': %s", country_name, msg)
                    stats["ошибок"] += 1
            elif status == "отклонено":
                log.info("Анкета отклонена ИИ: %s", text[:100])
                stats["отклонено"] += 1
            else:
                log.info("Анкета: статус不明 (%s), пропускаем: %s", status, text[:100])
                stats["неизвестно"] += 1

            mark_topic_message_processed(qid)
        except Exception as e:  # noqa: BLE001
            log.exception("Ошибка обработки анкеты id=%s: %s", qid, e)
            mark_topic_message_processed(qid)
            stats["ошибок"] += 1

    return stats


# ---------------------------------------------------------------------------
# ОБРАБОТКА НОВОСТЕЙ (создание карточек стран)
# ---------------------------------------------------------------------------

async def process_news_from_queue(bot: Bot) -> int:
    """Переносит необработанные новости из темы новостей в pending_news,
    откуда их подхватит process_pending_news (извлечение событий + карточки стран)."""
    from .db import get_active_countries, safe_get, save_pending_news

    items = get_unprocessed_by_topic(TOPIC_NEWS_COUNTRIES, limit=50)
    processed = 0
    for item in items:
        qid = item["id"]
        text = item["content"]
        try:
            # Пробуем определить страну по названию в тексте
            countries = get_active_countries()
            country_name = None
            for c in countries:
                cn = safe_get(c, "name")
                if cn and cn in text:
                    country_name = cn
                    break

            save_pending_news(
                country_name=country_name,
                content=text,
                message_id=item["message_id"],
                chat_id=item.get("chat_id") or TARGET_CHAT_ID,
                thread_id=item.get("thread_id") or TOPIC_NEWS_COUNTRIES,
            )
            mark_topic_message_processed(qid)
            processed += 1
        except Exception as e:  # noqa: BLE001
            log.exception("Ошибка переноса новости из очереди id=%s: %s", qid, e)
            mark_topic_message_processed(qid)

    return processed


# ---------------------------------------------------------------------------
# ОБЩАЯ ОБРАБОТКА ВСЕХ ТЕМ (вызывается админ-командой)
# ---------------------------------------------------------------------------

NEWS_TOPICS = {
    TOPIC_NEWS_COUNTRIES,
    TOPIC_CARDS_COUNTRIES,
    TOPIC_CARDS_FACTIONS,
    TOPIC_WARS,
}


async def process_all_topics(bot: Bot) -> dict[str, Any]:
    """Запускает обработку всех тем: анкеты + новости (карточки стран).
    Собирает сообщения из topic_queue по всем настроенным темам,
    обрабатывает батчами по 10-15 через LLM, применяет события к БД.
    Возвращает сводную статистику: processed_messages, updated_countries,
    applications_stats."""
    from .db import (
        get_unprocessed_by_topic,
        save_pending_news,
        mark_topic_message_processed,
        get_active_countries,
        safe_get,
    )

    total_processed = 0
    total_updated = 0
    app_stats = {"принято": 0, "отклонено": 0, "неизвестно": 0, "ошибок": 0}

    # 1. Обрабатываем анкеты (тема анкет) — ИИ проверяет принято/отклонено
    if TOPIC_APPLICATIONS:
        app_stats = await process_applications(bot)
        total_processed += sum(app_stats.values())

    # 2. Собираем все необработанные сообщения из новостных тем в pending_news
    for topic_id in NEWS_TOPICS:
        if not topic_id:
            continue
        items = get_unprocessed_by_topic(topic_id, limit=200)
        for item in items:
            qid = item["id"]
            text = item["content"]
            try:
                # Определяем страну по названию в тексте
                countries = get_active_countries()
                country_name = None
                for c in countries:
                    cn = safe_get(c, "name")
                    if cn and cn in text:
                        country_name = cn
                        break

                save_pending_news(
                    country_name=country_name,
                    content=text,
                    message_id=item["message_id"],
                    chat_id=item.get("chat_id") or TARGET_CHAT_ID,
                    thread_id=item.get("thread_id") or topic_id,
                )
                mark_topic_message_processed(qid)
                total_processed += 1
            except Exception as e:  # noqa: BLE001
                log.exception("Ошибка переноса новости из очереди id=%s: %s", qid, e)
                mark_topic_message_processed(qid)

    # 3. Обрабатываем pending_news батчами по 15 через LLM
    batch_size = 15
    while True:
        try:
            processed, updated = await process_pending_news(bot, batch_size=batch_size)
        except Exception as e:  # noqa: BLE001
            log.exception("Ошибка батчевой обработки pending_news: %s", e)
            break
        if processed == 0:
            break
        total_processed += processed
        total_updated += updated
        # Если пришло меньше batch_size — остатков больше нет
        if processed < batch_size:
            break

    return {
        "processed_messages": total_processed,
        "updated_countries": total_updated,
        "applications": app_stats,
    }


async def reimport_history_after_wipe() -> dict[str, int]:
    """Очищает topic_queue и pending_news, затем переимпортирует историю тем
    только с даты вайпа (WIPE_DATE). Возвращает статистику импорта."""
    from .db import count_topic_queue, count_pending_news

    # Очищаем старые записи (до вайпа)
    cleared_queue = clear_topic_queue()
    cleared_pending = clear_pending_news()
    log.info(
        "Переимпорт после вайпа: очищено topic_queue=%s, pending_news=%s",
        cleared_queue,
        cleared_pending,
    )

    # Запускаем импорт через userbot (он уже фильтрует по WIPE_DATE)
    if userbot.client is None:
        log.warning("Userbot не настроен — не удалось переимпортировать историю")
        return {"cleared_queue": cleared_queue, "cleared_pending": cleared_pending, "imported": 0}

    # Импортируем историю для каждой темы
    total_imported = 0
    for topic_id, topic_name in USERBOT_TOPICS.items():
        if not topic_id:
            continue
        try:
            await userbot._import_topic_history(topic_id, topic_name)
        except Exception as e:  # noqa: BLE001
            log.exception("Ошибка переимпорта темы %s: %s", topic_name, e)

    # Считаем, сколько всего в pending_news после импорта
    pending_count = count_pending_news()
    log.info("Переимпорт после вайпа завершён: pending_news=%s", pending_count)

    return {
        "cleared_queue": cleared_queue,
        "cleared_pending": cleared_pending,
        "pending_after_import": pending_count,
    }


# ---------------------------------------------------------------------------
# АДМИН-КОМАНДА: ручной запуск обработки тем
# ---------------------------------------------------------------------------

@router.message(F.text == "/обработать")
async def cmd_process_topics(message: Message, bot: Bot) -> None:
    """Ручной запуск обработки тем: анкеты (ИИ-проверка) + новости (карточки стран)."""
    if message.from_user.id != ADMIN_ID:
        await message.answer("❌ Доступ только для администратора.")
        return

    status_msg = await message.answer(
        "🔄 Запускаю обработку тем...\n"
        "• Анкеты: ИИ-проверка (принято / отклонено)\n"
        "• Новости: извлечение событий и создание карточек стран",
        parse_mode=ParseMode.HTML,
    )

    try:
        result = await process_all_topics(bot)

        app = result["applications"]
        lines = [
            "<b>✅ Обработка всех тем завершена</b>",
            "",
            f"<b>Обработано сообщений:</b> {result['processed_messages']}",
            f"<b>Обновлено стран:</b> {result['updated_countries']}",
            "",
            "<b>Анкеты:</b>",
            f"• Принято: {app['принято']}",
            f"• Отклонено: {app['отклонено']}",
            f"• Неизвестно: {app['неизвестно']}",
            f"• Ошибок: {app['ошибок']}",
        ]

        await status_msg.edit_text(
            "\n".join(lines),
            parse_mode=ParseMode.HTML,
        )
    except Exception as e:  # noqa: BLE001
        log.exception("Ошибка при обработке тем: %s", e)
        await status_msg.edit_text(
            f"❌ Ошибка при обработке тем: {e}",
            parse_mode=ParseMode.HTML,
        )


# ---------------------------------------------------------------------------
# АДМИН-КНОПКА: callback для обработки тем из админ-панели
# ---------------------------------------------------------------------------

async def admin_process_topics_callback(cb, bot: Bot) -> None:
    """Обработка нажатия кнопки 'Обработать темы' в админ-панели."""
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return

    await cb.answer("Запускаю обработку тем...")
    try:
        result = await process_all_topics(bot)

        app = result["applications"]
        text = (
            "<b>✅ Обработка тем завершена</b>\n\n"
            "<b>Анкеты:</b>\n"
            f"• Принято: {app['принято']}\n"
            f"• Отклонено: {app['отклонено']}\n"
            f"• Неизвестно: {app['неизвестно']}\n"
            f"• Ошибок: {app['ошибок']}\n\n"
            f"<b>Новостей из очереди:</b> {result['news_from_queue']}\n"
            f"<b>Из pending_news:</b> {result['pending_news_processed']}"
        )
        try:
            await cb.message.edit_text(text, parse_mode=ParseMode.HTML)
        except Exception:
            await cb.message.answer(text, parse_mode=ParseMode.HTML)
    except Exception as e:  # noqa: BLE001
        log.exception("Ошибка обработки тем через кнопку: %s", e)
        await cb.answer(f"❌ Ошибка: {e}", show_alert=True)
