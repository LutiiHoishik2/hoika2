"""
Userbot на Telethon для чтения истории тем супергруппы.
Импортирует историю сообщений из настроенных тем в pending_news.
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Optional

from telethon import TelegramClient, events
from telethon.errors import SessionPasswordNeededError
from telethon.sessions import StringSession

from bot.config import (
    TG_API_ID,
    TG_API_HASH,
    TARGET_CHAT_ID,
    NEWS_TOPIC_ID,
    ANKETA_TOPIC_ID,
    TOPIC_WARS,
    log,
)

# Поддержка обоих форматов имён переменных: TG_API_ID / TELEGRAM_API_ID
_API_ID = int(os.getenv("TELEGRAM_API_ID", "") or os.getenv("TG_API_ID", "") or "0")
_API_HASH = os.getenv("TELEGRAM_API_HASH", "") or os.getenv("TG_API_HASH", "")
_TG_SESSION = os.getenv("TG_SESSION", "")

logger = logging.getLogger("warlord_userbot")

# Темы, из которых userbot читает историю в pending_news
# Только новости, анкеты и войны — карточки стран/группировок не импортируются
USERBOT_TOPICS = {
    NEWS_TOPIC_ID: "новости стран",     # 65881 - новости стран
    ANKETA_TOPIC_ID: "анкеты",           # 65885 - анкеты
    TOPIC_WARS: "войны стран",           # 83064 - войны стран
}


async def _telethon_sender_fields(message) -> dict[str, object]:
    """Извлечь источник сообщения Telethon в формате полей sender_*."""
    sender_id: int | None = None
    sender_chat_id: int | None = None
    sender_chat_username: str | None = None

    from_id = getattr(message, "from_id", None)
    is_channel = False
    try:
        from telethon.tl.types import PeerChannel, PeerUser

        if isinstance(from_id, PeerChannel):
            is_channel = True
            ch_id = int(getattr(from_id, "channel_id", 0) or 0)
            if ch_id > 0:
                sender_chat_id = int(f"-100{ch_id}")
        elif isinstance(from_id, PeerUser):
            sender_id = int(getattr(from_id, "user_id", 0) or 0) or None
    except Exception:  # noqa: BLE001
        pass

    if sender_id is None and not is_channel:
        sid = getattr(message, "sender_id", None)
        if sid is not None:
            try:
                sender_id = int(sid)
            except (TypeError, ValueError):
                pass

    sender = getattr(message, "sender", None)
    if sender is None:
        try:
            sender = await message.get_sender()
        except Exception:  # noqa: BLE001
            sender = None
    if sender is not None:
        cls_name = sender.__class__.__name__
        if cls_name == "Channel":
            is_channel = True
            if sender_chat_id is None:
                try:
                    cid = int(getattr(sender, "id", 0) or 0)
                    if cid > 0:
                        sender_chat_id = int(f"-100{cid}")
                except (TypeError, ValueError):
                    pass
        username = getattr(sender, "username", None)
        if username and (is_channel or cls_name == "Channel"):
            sender_chat_username = str(username).lstrip("@").lower()

    return {
        "sender_id": sender_id,
        "sender_chat_id": sender_chat_id,
        "sender_chat_username": sender_chat_username,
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
                    from bot.db import save_pending_news, set_import_state
                    sender_fields: dict[str, object] = {}
                    trusted = True
                    if NEWS_TOPIC_ID and int(thread_id) == int(NEWS_TOPIC_ID):
                        sender_fields = await _telethon_sender_fields(event.message)
                        from bot.news_sources import is_trusted_news_source
                        trusted = is_trusted_news_source(**sender_fields)
                    if trusted:
                        save_pending_news(
                            country_name=None,
                            content=text,
                            message_id=event.message.id,
                            chat_id=TARGET_CHAT_ID,
                            thread_id=thread_id,
                            sender_id=sender_fields.get("sender_id"),
                            sender_chat_id=sender_fields.get("sender_chat_id"),
                            sender_chat_username=sender_fields.get("sender_chat_username"),
                        )
                    else:
                        logger.warning(
                            "Userbot: новость msg %s пропущена — недоверенный источник (%s)",
                            event.message.id,
                            sender_fields,
                        )
                    msg_date = getattr(event.message, "date", None)
                    iso_date = None
                    if msg_date is not None:
                        try:
                            iso_date = msg_date.astimezone(timezone.utc).isoformat(timespec="seconds")
                        except Exception:
                            iso_date = str(msg_date)
                    try:
                        set_import_state(thread_id, int(event.message.id), iso_date)
                    except Exception:
                        logger.debug("Userbot: не удалось обновить import_state для темы %s", thread_id)
                    logger.info(
                        "Userbot: сохранено новое сообщение из темы '%s' (msg %s)",
                        USERBOT_TOPICS[thread_id],
                        event.message.id,
                    )

        await self.client.run_until_disconnected()

    async def _import_topic_history(
        self,
        topic_id: int,
        topic_name: str,
        *,
        reset: bool = False,
    ) -> dict[str, int | str]:
        """Импортирует только новые сообщения темы (инкрементально).

        Прогресс хранится в import_state.last_message_id. Обычный запуск
        продолжает с последнего обработанного message_id; reset=True
        сбрасывает прогресс (только после явного подтверждения админа).
        """
        stats: dict[str, int | str] = {
            "topic_id": topic_id,
            "topic_name": topic_name,
            "imported": 0,
            "new": 0,
            "skipped": 0,
            "duplicates": 0,
            "last_message_id": 0,
        }
        if self.client is None:
            return stats

        from bot.db import (
            get_import_state,
            reset_import_state,
            save_pending_news_ex,
            set_import_state,
        )

        if reset:
            reset_import_state(topic_id)
        state = get_import_state(topic_id)
        last_id = int(state.get("last_message_id") or 0)
        last_date = state.get("last_message_date")
        stats["last_message_id"] = last_id

        logger.info(
            "Userbot: импорт истории темы '%s' (topic_id=%s, after_id=%s)...",
            topic_name,
            topic_id,
            last_id,
        )
        new_count = 0
        duplicate_count = 0
        skipped_before_wipe = 0
        seen_max_id = last_id
        seen_max_date = last_date
        processed_since_flush = 0

        # Дата вайпа — сообщения старше неё не импортируются
        wiper_date = None
        try:
            from bot.config import WIPE_DATE
            wiper_date = datetime.fromisoformat(WIPE_DATE).replace(tzinfo=timezone.utc)
        except Exception:
            pass

        def flush_state() -> None:
            nonlocal processed_since_flush
            if seen_max_id > last_id:
                set_import_state(topic_id, seen_max_id, seen_max_date)
                processed_since_flush = 0

        try:
            entity = await self.client.get_entity(TARGET_CHAT_ID)

            # min_id + reverse: только сообщения новее last_id, от старых к новым,
            # чтобы прогресс можно было безопасно фиксировать по ходу импорта.
            async for message in self.client.iter_messages(
                entity,
                reply_to=topic_id,  # фильтр по теме
                min_id=last_id,
                reverse=True,
            ):
                msg_id = int(getattr(message, "id", 0) or 0)
                if msg_id <= last_id:
                    continue
                text = message.message or ""
                msg_date = getattr(message, "date", None)

                if text.strip():
                    if wiper_date and msg_date is not None and msg_date < wiper_date:
                        skipped_before_wipe += 1
                    else:
                        sender_fields: dict[str, object] = {}
                        trusted = True
                        if NEWS_TOPIC_ID and int(topic_id) == int(NEWS_TOPIC_ID):
                            sender_fields = await _telethon_sender_fields(message)
                            from bot.news_sources import is_trusted_news_source
                            trusted = is_trusted_news_source(**sender_fields)
                        if not trusted:
                            logger.info(
                                "Userbot: новость msg %s пропущена — недоверенный источник (%s)",
                                msg_id,
                                sender_fields,
                            )
                        else:
                            _, created = save_pending_news_ex(
                                country_name=None,
                                content=text,
                                message_id=msg_id,
                                chat_id=TARGET_CHAT_ID,
                                thread_id=topic_id,
                                sender_id=sender_fields.get("sender_id"),
                                sender_chat_id=sender_fields.get("sender_chat_id"),
                                sender_chat_username=sender_fields.get("sender_chat_username"),
                            )
                            if created:
                                new_count += 1
                            else:
                                duplicate_count += 1

                # Сообщение обработано (сохранено/уже есть/до вайпа/пустое) — двигаем прогресс
                if msg_id > seen_max_id:
                    seen_max_id = msg_id
                    if msg_date is not None:
                        try:
                            seen_max_date = msg_date.astimezone(timezone.utc).isoformat(timespec="seconds")
                        except Exception:
                            seen_max_date = str(msg_date)
                processed_since_flush += 1
                if processed_since_flush >= 25:
                    flush_state()
        except Exception as e:  # noqa: BLE001
            logger.exception("Userbot: ошибка импорта истории темы %s: %s", topic_name, e)
        finally:
            try:
                flush_state()
            except Exception as e:  # noqa: BLE001
                logger.exception("Userbot: не удалось сохранить import_state темы %s: %s", topic_name, e)

        stats.update({
            "imported": new_count,
            "new": new_count,
            "skipped": skipped_before_wipe,
            "duplicates": duplicate_count,
            "last_message_id": seen_max_id,
        })
        logger.info(
            "Userbot: импорт темы '%s' завершён: новых: %s, пропущено (уже есть): %s, "
            "до вайпа: %s, last_id: %s",
            topic_name,
            new_count,
            duplicate_count,
            skipped_before_wipe,
            seen_max_id,
        )
        return stats

    async def stop(self) -> None:
        if self.client:
            await self.client.disconnect()
            logger.info("Userbot остановлен")


# Глобальный экземпляр
userbot: WarLordUserbot | None = WarLordUserbot()
