"""
Отправка уведомлений в бота (aiogram).
Взаимодействие с bot/main.py через импорт объекта бота.
"""
from __future__ import annotations

from typing import Optional

from bot.config import ADMIN_ID


def notify_admin_new_request(
    bot, telegram_id: int, telegram_username: str, country_name: str, request_id: int
) -> None:
    """Отправить админу уведомление о новой заявке на регистрацию."""
    text = (
        f"🆕 <b>Новая заявка на регистрацию</b>\n\n"
        f"👤 @{telegram_username} (ID: {telegram_id})\n"
        f"🏴 Страна: {country_name}\n"
        f"🕐 Время: только что\n\n"
        f"Заявка №{request_id}"
    )
    try:
        import asyncio

        # bot.send_message — это корутина aiogram. Вызываем через create_task если уже в ивентелループ,
        # иначе просто создаём задачу.
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                asyncio.create_task(bot.send_message(ADMIN_ID, text, parse_mode="HTML"))
            else:
                asyncio.run(bot.send_message(ADMIN_ID, text, parse_mode="HTML"))
        except RuntimeError:
            asyncio.run(bot.send_message(ADMIN_ID, text, parse_mode="HTML"))
    except Exception:
        # Не должно падать приложение из-за уведомления
        pass


def notify_user_approved(bot, telegram_id: int, country_name: str) -> None:
    """Сообщить пользователю, что его заявка одобрена."""
    text = (
        f"✅ <b>Заявка одобрена!</b>\n\n"
        f"Страна <b>{country_name}</b> привязана к вашему аккаунту.\n"
        f"Теперь вы можете управлять ей через веб-карточку."
    )
    try:
        import asyncio

        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                asyncio.create_task(bot.send_message(telegram_id, text, parse_mode="HTML"))
            else:
                asyncio.run(bot.send_message(telegram_id, text, parse_mode="HTML"))
        except RuntimeError:
            asyncio.run(bot.send_message(telegram_id, text, parse_mode="HTML"))
    except Exception:
        pass


def reject_user_notify(bot, telegram_id: int, country_name: str) -> None:
    """Сообщить пользователю, что заявка отклонена."""
    text = (
        f"❌ <b>Заявка отклонена</b>\n\n"
        f"Страна <b>{country_name}</b> не одобрена админом.\n"
        f"Вы можете подать новую заявку."
    )
    try:
        import asyncio

        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                asyncio.create_task(bot.send_message(telegram_id, text, parse_mode="HTML"))
            else:
                asyncio.run(bot.send_message(telegram_id, text, parse_mode="HTML"))
        except RuntimeError:
            asyncio.run(bot.send_message(telegram_id, text, parse_mode="HTML"))
    except Exception:
        pass


def notify_admin_login(bot, telegram_id: int, telegram_username: str) -> None:
    """Уведомить всех админов о входе админа в панель."""
    text = (
        f"🔐 <b>Вход в админ-панель</b>\n\n"
        f"👤 @{telegram_username} (ID: {telegram_id})\n"
        f"⏰ Время: только что"
    )
    try:
        import asyncio

        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                asyncio.create_task(bot.send_message(ADMIN_ID, text, parse_mode="HTML"))
            else:
                asyncio.run(bot.send_message(ADMIN_ID, text, parse_mode="HTML"))
        except RuntimeError:
            asyncio.run(bot.send_message(ADMIN_ID, text, parse_mode="HTML"))
    except Exception:
        pass
