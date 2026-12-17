"""
bot/userbot.py
Userbot на Telethon для чтения истории тем супергруппы (Вариант А из ТЗ).

Проблема: Bot API не позволяет читать старые сообщения — бот видит только новые.
Решение: отдельный пользовательский аккаунт Telegram (userbot) читает историю тем
и сохраняет сообщения в таблицу pending_news, откуда основной бот их обрабатывает.

Требует: отдельный аккаунт Telegram, API_ID и API_HASH (my.telegram.org).
Переменные окружения: TG_API_ID, TG_API_HASH, SESSION_NAME, TARGET_CHAT_ID,
TARGET_TOPIC_ID, ANKETA_TOPIC_ID, TOPIC_CARDS_COUNTRIES, TOPIC_CARDS_FACTIONS, TOPIC_WARS.
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Optional

try:
    from telethon import TelegramClient, events
    from telethon.errors import SessionPasswordNeededError
    from telethon.sessions import StringSession
    _TELETHON_AVAILABLE = True
except ImportError:  # telethon не установлен — userbot недоступен
    _TELETHON_AVAILABLE = False
    TelegramClient = None  # type: ignore

from bot.config import (
    TG_API_ID,
    TG_API_HASH,
    SESSION_NAME,
    TARGET_CHAT_ID,
    TARGET_TOPIC_ID,
    ANKETA_TOPIC_ID,
    TOPIC_CARDS_COUNTRIES,
    TOPIC_CARDS_FACTIONS,
    TOPIC_WARS,
    WIPE_DATE,
    log,
)
from bot.db import save_pending_news

logger = logging.getLogger("warlord_userbot")

# Темы, из которых userbot читает историю
USERBOT_TOPICS = {
    TARGET_TOPIC_ID: "новости стран",
    ANKETA_TOPIC_ID: "анкеты",
    TOPIC_CARDS_COUNTRIES: "карточки стран",
    TOPIC_CARDS_FACTIONS: "карточки группировок",
    TOPIC_WARS: "войны стран",
}


class WarLordUserbot:
    def __init__(self) -> None:
        self.client: Optional[TelegramClient] = None

        if not _TELETHON_AVAILABLE:
            logger.warning("Telethon не установлен — userbot недоступен. Установите: pip install telethon")
            return

        api_id = TG_API_ID
        api_hash = TG_API_HASH
        session = SESSION_NAME or "warlord_userbot"

        if not api_id or not api_hash:
            logger.warning(
                "TG_API_ID / TG_API_HASH не заданы — userbot не запустится. "
                "Получите их на https://my.telegram.org"
            )
            return

        # Строка сессии (TG_SESSION_STRING) имеет приоритет над файлом сессии:
        # в контейнере нет интерактивного ввода, поэтому логин по телефону невозможен.
        session_string = os.getenv("TG_SESSION_STRING", "").strip()
        if session_string:
            session = StringSession(session_string)
        self.client = TelegramClient(session, int(api_id), api_hash)

    async def start(self) -> None:
        """Запускает userbot и читает историю настроенных тем."""
        if self.client is None:
            logger.info("Userbot не настроен (клиент None) — пропускаем запуск")
            return

        # connect() вместо start(): start() просит телефон через input() и падает с EOFError
        await self.client.connect()
        if not await self.client.is_user_authorized():
            logger.error(
                "Userbot не авторизован: задайте TG_SESSION_STRING (StringSession) "
                "или положите файл сессии %s.session в том. Userbot не запущен.",
                SESSION_NAME,
            )
            await self.client.disconnect()
            return
        logger.info("Userbot запущен")

        # Читаем историю всех настроенных тем
        for topic_id, topic_name in USERBOT_TOPICS.items():
            if not topic_id:
                continue
            await self._import_topic_history(topic_id, topic_name)

        # Подписываемся на новые сообщения в этих темах
        @self.client.on(events.NewMessage(chats=TARGET_CHAT_ID))
        async def handler(event):
            thread_id = getattr(event.message, "reply_to_msg_id", None)
            # Для супергрупп с темами thread_id хранится в message.reply_to_msg_id
            # или в message.message_thread_id (зависит от версии Telethon)
            msg_thread_id = getattr(event.message, "message_thread_id", None)
            if msg_thread_id and msg_thread_id in USERBOT_TOPICS:
                text = event.message.message or event.message.message or ""
                if text.strip():
                    save_pending_news(
                        country_name=None,
                        content=text,
                        message_id=event.message.id,
                        chat_id=TARGET_CHAT_ID,
                        thread_id=msg_thread_id,
                    )
                    logger.info(
                        "Userbot: сохранено новое сообщение из темы %s (msg %s)",
                        USERBOT_TOPICS[msg_thread_id],
                        event.message.id,
                    )

        await self.client.run_until_disconnected()

    async def _import_topic_history(self, topic_id: int, topic_name: str) -> None:
        """Импортирует историю сообщений из указанной темы."""
        if self.client is None:
            return

        logger.info("Userbot: импорт истории темы '%s' (topic_id=%s)...", topic_name, topic_id)
        imported = 0
        skipped = 0

        # Дата вайпа — сообщения старше неё не импортируются
        wiper_date = datetime.fromisoformat(WIPE_DATE).replace(tzinfo=timezone.utc)

        try:
            # Получаем супергруппу по chat_id
            entity = await self.client.get_entity(TARGET_CHAT_ID)

            async for message in self.client.iter_messages(
                entity,
                reply_to=topic_id,  # фильтр по теме
            ):
                text = message.message or ""
                if not text.strip():
                    continue

                # Пропускаем сообщения до даты вайпа
                if message.date < wiper_date:
                    skipped += 1
                    continue

                save_pending_news(
                    country_name=None,
                    content=text,
                    message_id=message.id,
                    chat_id=TARGET_CHAT_ID,
                    thread_id=topic_id,
                )
                imported += 1

                # Лог каждые 50 сообщений
                if imported % 50 == 0:
                    logger.info("Userbot: импортировано %s сообщений из темы '%s'...", imported, topic_name)

        except Exception as e:  # noqa: BLE001
            logger.exception("Userbot: ошибка импорта истории темы %s: %s", topic_name, e)

        logger.info(
            "Userbot: импорт темы '%s' завершён, импортировано: %s, пропущено (до вайпа): %s",
            topic_name,
            imported,
            skipped,
        )

    async def stop(self) -> None:
        if self.client:
            await self.client.disconnect()
            logger.info("Userbot остановлен")


# Глобальный экземпляр
userbot: WarLordUserbot | None = WarLordUserbot()
