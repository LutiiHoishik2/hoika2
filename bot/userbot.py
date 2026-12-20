"""
Userbot на Telethon для чтения истории тем супергруппы.
Импортирует историю сообщений из настроенных тем в pending_news.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Optional

from telethon import TelegramClient, events
from telethon.errors import SessionPasswordNeededError
from telethon.sessions import StringSession

from bot.config import (
    TG_API_ID,
    TG_API_HASH,
    TARGET_CHAT_ID,
    TARGET_TOPIC_ID,
    ANKETA_TOPIC_ID,
    TOPIC_CARDS_COUNTRIES,
    TOPIC_CARDS_FACTIONS,
    TOPIC_WARS,
    log,
)

# Поддержка обоих форматов имён переменных: TG_API_ID / TELEGRAM_API_ID
_API_ID = int(os.getenv("TELEGRAM_API_ID", "") or os.getenv("TG_API_ID", "") or "0")
_API_HASH = os.getenv("TELEGRAM_API_HASH", "") or os.getenv("TG_API_HASH", "")
_TG_SESSION = os.getenv("TG_SESSION", "")

logger = logging.getLogger("warlord_userbot")

# Темы, из которых userbot читает историю
USERBOT_TOPICS = {
    TARGET_TOPIC_ID: "новости стран",      # 65881 - новости стран
    ANKETA_TOPIC_ID: "анкеты",              # 65885 - анкеты
    TOPIC_CARDS_COUNTRIES: "карточки стран", # 126109 - карточки стран
    TOPIC_CARDS_FACTIONS: "карточки группировок", # 172865 - карточки группировок
    TOPIC_WARS: "войны стран",              # 83064 - войны стран
}


class WarLordUserbot:
    def __init__(self) -> None:
        self.client: Optional[TelegramClient] = None

        if not _API_ID or not _API_HASH:
            logger.warning(
                "TG_API_ID / TG_API_HASH не заданы — userbot не запустится. "
                "Получите их на https://my.telegram.org"
            )
            return

        if not _TG_SESSION:
            logger.warning(
                "TG_SESSION не задан — userbot не запустится. "
                "Создайте строку сессии через Telethon StringSession и положите в переменную TG_SESSION."
            )
            return

        self.client = TelegramClient(StringSession(_TG_SESSION), _API_ID, _API_HASH)

    async def start(self) -> None:
        """Запускает userbot и читает историю настроенных тем."""
        if self.client is None:
            logger.info("Userbot не настроен (клиент None) — пропускаем запуск")
            return

        await self.client.connect()
        if not await self.client.is_user_authorized():
            logger.error("Userbot сессия не авторизована. Проверьте TG_SESSION.")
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
            thread_id = getattr(event.message, "message_thread_id", None)
            if thread_id and thread_id in USERBOT_TOPICS:
                text = event.message.message or ""
                if text.strip():
                    from bot.db import save_pending_news
                    save_pending_news(
                        country_name=None,
                        content=text,
                        message_id=event.message.id,
                        chat_id=TARGET_CHAT_ID,
                        thread_id=thread_id,
                    )
                    logger.info(
                        "Userbot: сохранено новое сообщение из темы '%s' (msg %s)",
                        USERBOT_TOPICS[thread_id],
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
        wiper_date = None
        try:
            from bot.config import WIPE_DATE
            from datetime import datetime, timezone
            wiper_date = datetime.fromisoformat(WIPE_DATE).replace(tzinfo=timezone.utc)
        except Exception:
            pass

        try:
            entity = await self.client.get_entity(TARGET_CHAT_ID)

            async for message in self.client.iter_messages(
                entity,
                reply_to=topic_id,  # фильтр по теме
            ):
                text = message.message or ""
                if not text.strip():
                    continue

                # Пропускаем сообщения до даты вайпа
                if wiper_date and message.date < wiper_date:
                    skipped += 1
                    continue

                from bot.db import save_pending_news
                save_pending_news(
                    country_name=None,
                    content=text,
                    message_id=message.id,
                    chat_id=TARGET_CHAT_ID,
                    thread_id=topic_id,
                )
                imported += 1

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
