"""
Обработчики команд /start, /help, /admin, /webapp.
Только 3 команды пользователю — всё остальное через кнопки (раздел 4 ТЗ).
"""
from __future__ import annotations

import asyncio

import aiohttp
from aiogram import Router, F
from aiogram.filters import Command
from aiogram.fsm.state import StatesGroup, State
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    Message, CallbackQuery,
    ReplyKeyboardMarkup, KeyboardButton,
    InlineKeyboardMarkup, InlineKeyboardButton,
    WebAppInfo,
)
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter

from .config import (
    ADMIN_ID,
    WEBAPP_URL,
    DEEPSEEK_API_KEY,
    log,
    WIPE_DATE,
    TARGET_CHAT_ID,
    TARGET_TOPIC_ID,
    TOPIC_CARDS_COUNTRIES,
    TOPIC_CARDS_FACTIONS,
)
from .db import (
    get_active_countries,
    get_country_by_id,
    get_card_message,
    save_card_message,
    get_daily_token_stats,
    safe_get,
    _connect,
)
from .cards import (
    build_country_card,
    remember_country_stats,
    get_previous_country_stats,
)
from .assistant import router as assistant_router
from .topics import process_all_topics, reimport_history_after_wipe, router as topics_router
from api.auth import get_registration_requests, approve_registration, reject_request

router = Router(name="warlord_start")


# =====================================================================
# Reply-клавиатура /start (раздел 4.1)
# =====================================================================

START_KEYBOARD = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📊 Анализ страны"), KeyboardButton(text="🌐 Веб-сайт")],
        [KeyboardButton(text="⚙️ Настройки"), KeyboardButton(text="ℹ️ Помощь")],
    ],
    resize_keyboard=True,
    input_field_placeholder="Выберите действие",
)


@router.message(Command("start"))
async def cmd_start(message: Message) -> None:
    await message.answer(
        "🤖 <b>Warlord RP Bot</b>\n\n"
        "Я — ассистент по WARLORD RP.\n"
        "Используйте кнопки ниже или команды /help, /admin.",
        reply_markup=START_KEYBOARD,
        parse_mode=ParseMode.HTML,
    )


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    webapp_link = WEBAPP_URL if WEBAPP_URL else "не настроен"
    ai_status = "✅ доступен" if DEEPSEEK_API_KEY else "❌ не настроен"
    await message.answer(
        "ℹ️ <b>Помощь по WARLORD RP</b>\n\n"
        "<b>Команды:</b>\n"
        "/start — главное меню с кнопками\n"
        "/help — эта справка\n"
        "/admin — панель администратора (только админ)\n"
        "/webapp — ссылка на веб-сайт со статистикой\n"
        "/ai — ассистент WARLORD RP\n\n"
        "<b>Кнопки reply-клавиатуры:</b>\n"
        "• 📊 Анализ страны — краткая карточка страны\n"
        "• 🌐 Веб-сайт — полная статистика в браузере\n"
        "• ⚙️ Настройки — быстрые настройки\n"
        "• ℹ️ Помощь — эта справка\n\n"
        f"🤖 Ассистент: {ai_status}\n"
        f"🌐 Веб-сайт: {webapp_link}",
        parse_mode=ParseMode.HTML,
    )


@router.message(Command("webapp"))
async def cmd_webapp(message: Message) -> None:
    """Ссылка на веб-сайт со статистикой."""
    if not WEBAPP_URL:
        await message.answer(
            "⚠️ Веб-сайт не настроен. Задайте WEBAPP_URL в .env",
            parse_mode=ParseMode.HTML
        )
        return
    await message.answer(
        f"🌐 <b>Веб-сайт WARLORD RP</b>\n\n"
        f"Открыть в браузере: {WEBAPP_URL}\n\n"
        f"API стран: {WEBAPP_URL}/api/countries\n"
        f"API статистики: {WEBAPP_URL}/api/stats",
        parse_mode=ParseMode.HTML,
    )


@router.message(F.text == "🌐 Веб-сайт")
async def web_site_button(message: Message) -> None:
    if not WEBAPP_URL:
        await message.answer("⚠️ Веб-сайт не настроен.", parse_mode=ParseMode.HTML)
        return
    await message.answer(
        f"🌐 <b>Веб-сайт WARLORD RP</b>\n\n"
        f"{WEBAPP_URL}\n\n"
        f"API стран: {WEBAPP_URL}/api/countries\n"
        f"API статистики: {WEBAPP_URL}/api/stats",
        parse_mode=ParseMode.HTML,
    )


# =====================================================================
# Админ-панель /admin — инлайн-кнопки (раздел 4.2)
# =====================================================================

ADMIN_KEYBOARD = InlineKeyboardMarkup(
    inline_keyboard=[
        [InlineKeyboardButton(text="✏️ Изменить поле", callback_data="admin:edit_stat"),
         InlineKeyboardButton(text="➕ Добавить объект", callback_data="admin:add_entity")],
        [InlineKeyboardButton(text="➖ Удалить объект", callback_data="admin:remove_entity"),
         InlineKeyboardButton(text="🗑 Анрег страны", callback_data="admin:anreg")],
        [InlineKeyboardButton(text="🔀 Объединить страны", callback_data="admin:merge"),
         InlineKeyboardButton(text="📝 Переименовать страну", callback_data="admin:rename")],
        [InlineKeyboardButton(text="🔄 Сменить статус", callback_data="admin:status"),
         InlineKeyboardButton(text="📋 Список стран", callback_data="admin:list")],
        [InlineKeyboardButton(text="📥 Заявки на регистрацию", callback_data="admin:reg_requests"),
         InlineKeyboardButton(text="🔄 Обработать все темы сейчас", callback_data="admin:process_topics")],
        [InlineKeyboardButton(text="📥 Переимпорт истории с даты вайпа", callback_data="admin:reimport_history_confirm"),
         InlineKeyboardButton(text="🃏 Выложить все карточки", callback_data="admin:publish_cards")],
        [InlineKeyboardButton(text="🃏 Выложить карточки группировок", callback_data="admin:publish_faction_cards"),
         InlineKeyboardButton(text="❌ Закрыть", callback_data="admin:close")],
    ]
)


@router.message(Command("admin"))
async def cmd_admin(message: Message) -> None:
    if message.from_user.id != ADMIN_ID:
        await message.answer("❌ Доступ только для администратора.")
        return
    await message.answer(
        "<b>⚙️ Админ-панель WARLORD RP</b>\nВыберите действие:",
        reply_markup=ADMIN_KEYBOARD,
        parse_mode=ParseMode.HTML,
    )


@router.callback_query(F.data == "admin:close")
async def admin_close(cb: CallbackQuery) -> None:
    await cb.message.edit_text("❌ Панель закрыта.")
    await cb.answer()


@router.callback_query(F.data == "admin:process")
async def admin_process(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.") 
        return
    await cb.answer("Запускаю цикл обновления...")
    sched = getattr(cb.message.bot, "_scheduler", None)
    if sched:
        await sched.run_cycle()
        await cb.message.answer("✅ Цикл обновления завершён.")
    else:
        await cb.message.answer("⚠️ Планировщик не инициализирован.")


@router.callback_query(F.data == "admin:process_topics")
async def admin_process_topics(cb: CallbackQuery) -> None:
    """Кнопка админ-панели: ручная обработка всех тем сейчас."""
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    await cb.answer("Запускаю обработку всех тем...")
    bot = cb.message.bot
    try:
        result = await process_all_topics(bot)

        app = result["applications"]
        text = (
            "<b>✅ Обработка всех тем завершена</b>\n\n"
            f"<b>Обработано сообщений:</b> {result['processed_messages']}\n"
            f"<b>Обновлено стран:</b> {result['updated_countries']}\n\n"
            "<b>Анкеты:</b>\n"
            f"• Принято: {app['принято']}\n"
            f"• Отклонено: {app['отклонено']}\n"
            f"• Неизвестно: {app['неизвестно']}\n"
            f"• Ошибок: {app['ошибок']}"
        )
        try:
            await cb.message.edit_text(text, parse_mode=ParseMode.HTML)
        except Exception:
            await cb.message.answer(text, parse_mode=ParseMode.HTML)
    except Exception as e:  # noqa: BLE001
        log.exception("Ошибка обработки тем через кнопку: %s", e)
        await cb.answer(f"❌ Ошибка: {e}", show_alert=True)


@router.callback_query(F.data == "admin:publish_cards")
async def admin_publish_cards(cb: CallbackQuery) -> None:
    """Кнопка админ-панели: выложить все карточки стран в тему."""
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    await cb.answer("Выкладываю карточки стран...")
    bot = cb.message.bot
    try:
        countries = get_active_countries()
        if not countries:
            await cb.message.edit_text(
                "❌ Активных стран не найдено.", parse_mode=ParseMode.HTML
            )
            return

        from .news import summarize_country_news

        published = 0
        errors = 0
        for c in countries:
            name = safe_get(c, "name")
            cid = c["id"]
            if not name:
                continue
            try:
                summary = await summarize_country_news(name)
                prev = get_previous_country_stats(name)
                card_text = build_country_card(c, prev=prev, summary=summary)
                card = get_card_message(name)
                updated = False
                if card:
                    for attempt in range(2):
                        try:
                            await bot.edit_message_text(
                                chat_id=TARGET_CHAT_ID,
                                message_id=card["message_id"],
                                text=card_text,
                                parse_mode=ParseMode.HTML,
                            )
                            updated = True
                            break
                        except TelegramRetryAfter as retry_err:
                            if attempt == 0:
                                wait = float(getattr(retry_err, "retry_after", 3)) + 0.5
                                log.warning(
                                    "Flood control при обновлении карточки страны %s — повтор через %.1f с",
                                    name,
                                    wait,
                                )
                                await asyncio.sleep(wait)
                                continue
                            log.warning(
                                "Не удалось обновить карточку страны %s (flood control): %s",
                                name,
                                retry_err,
                            )
                        except TelegramBadRequest as edit_err:
                            if "message is not modified" in str(edit_err).lower():
                                updated = True
                            else:
                                log.warning(
                                    "Не удалось обновить карточку страны %s (message_id=%s), публикую новую: %s",
                                    name,
                                    card["message_id"],
                                    edit_err,
                                )
                            break
                if not updated:
                    msg = await bot.send_message(
                        TARGET_CHAT_ID,
                        card_text,
                        parse_mode=ParseMode.HTML,
                        message_thread_id=TOPIC_CARDS_COUNTRIES,
                    )
                    save_card_message(
                        country_name=name,
                        message_id=msg.message_id,
                        chat_id=TARGET_CHAT_ID,
                        thread_id=TOPIC_CARDS_COUNTRIES,
                    )
                remember_country_stats(c)
                published += 1
                await asyncio.sleep(1.05)
            except Exception as e:  # noqa: BLE001
                log.exception("Не удалось опубликовать карточку страны %s: %s", name, e)
                errors += 1

        text = (
            "<b>✅ Карточки стран опубликованы</b>\n\n"
            f"<b>Опубликовано:</b> {published}\n"
            f"<b>Ошибок:</b> {errors}"
        )
        try:
            await cb.message.edit_text(text, parse_mode=ParseMode.HTML)
        except Exception:
            await cb.message.answer(text, parse_mode=ParseMode.HTML)
    except Exception as e:  # noqa: BLE001
        log.exception("Ошибка публикации карточек: %s", e)
        await cb.answer(f"❌ Ошибка: {e}", show_alert=True)


@router.callback_query(F.data == "admin:publish_faction_cards")
async def admin_publish_faction_cards(cb: CallbackQuery) -> None:
    """Кнопка админ-панели: выложить все карточки группировок в тему."""
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    await cb.answer("Выкладываю карточки группировок...")
    bot = cb.message.bot
    try:
        conn = _connect()
        try:
            factions = conn.execute("SELECT * FROM factions WHERE status = 'active' ORDER BY name").fetchall()
        finally:
            conn.close()

        if not factions:
            await cb.message.edit_text(
                "❌ Активных группировок не найдено.", parse_mode=ParseMode.HTML
            )
            return

        published = 0
        errors = 0
        for f in factions:
            name = f["name"] if f["name"] else ""
            fid = f["id"]
            if not name:
                continue
            try:
                # Формируем текст карточки группировки
                card_text = (
                    f"<b>🏛 ГРУППИРОВКА: {name}</b>\n"
                    f"Сила: {f['strength'] if f['strength'] else 0}\n"
                    f"Бюджет: {f['budget'] if f['budget'] else 0}\n"
                    f"Статус: {f['status'] if f['status'] else 'active'}\n"
                    f"Описание: {f['description'] if f['description'] else '—'}"
                )
                card_message_id = f["card_message_id"] if "card_message_id" in f.keys() and f["card_message_id"] else None
                if card_message_id:
                    updated = False
                    try:
                        await bot.edit_message_text(
                            chat_id=TARGET_CHAT_ID,
                            message_id=card_message_id,
                            text=card_text,
                            parse_mode=ParseMode.HTML,
                        )
                        updated = True
                    except TelegramBadRequest as edit_err:
                        if "message is not modified" in str(edit_err).lower():
                            updated = True
                        else:
                            log.warning(
                                "Не удалось обновить карточку группировки %s (message_id=%s), публикую новую: %s",
                                name,
                                card_message_id,
                                edit_err,
                            )
                    if not updated:
                        msg = await bot.send_message(
                            TARGET_CHAT_ID,
                            card_text,
                            parse_mode=ParseMode.HTML,
                            message_thread_id=TOPIC_CARDS_FACTIONS,
                        )
                        conn2 = _connect()
                        try:
                            conn2.execute(
                                "UPDATE factions SET card_message_id = ? WHERE id = ?",
                                (msg.message_id, fid),
                            )
                            conn2.commit()
                        finally:
                            conn2.close()
                else:
                    msg = await bot.send_message(
                        TARGET_CHAT_ID,
                        card_text,
                        parse_mode=ParseMode.HTML,
                        message_thread_id=TOPIC_CARDS_FACTIONS,
                    )
                    conn2 = _connect()
                    try:
                        conn2.execute(
                            "UPDATE factions SET card_message_id = ? WHERE id = ?",
                            (msg.message_id, fid),
                        )
                        conn2.commit()
                    finally:
                        conn2.close()
                published += 1
            except Exception as e:  # noqa: BLE001
                log.exception("Не удалось опубликовать карточку группировки %s: %s", name, e)
                errors += 1

        text = (
            "<b>✅ Карточки группировок опубликованы</b>\n\n"
            f"<b>Опубликовано:</b> {published}\n"
            f"<b>Ошибок:</b> {errors}"
        )
        try:
            await cb.message.edit_text(text, parse_mode=ParseMode.HTML)
        except Exception:
            await cb.message.answer(text, parse_mode=ParseMode.HTML)
    except Exception as e:  # noqa: BLE001
        log.exception("Ошибка публикации карточек группировок: %s", e)
        await cb.answer(f"❌ Ошибка: {e}", show_alert=True)


@router.callback_query(F.data == "admin:reimport_history_confirm")
async def admin_reimport_history_confirm(cb: CallbackQuery) -> None:
    """Подтверждение перед сбросом last_id и переимпортом с даты вайпа."""
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    text = (
        "<b>⚠️ Переимпорт истории после вайпа</b>\n\n"
        "Будут очищены <code>topic_queue</code>, <code>pending_news</code> и сброшен "
        "<code>last_message_id</code> для всех тем.\n"
        f"История будет импортирована заново только с даты вайпа: <b>{WIPE_DATE}</b>.\n\n"
        "Подтвердите действие:"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(
                text=f"✅ Подтвердить переимпорт с {WIPE_DATE}",
                callback_data="admin:reimport_history",
            )],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="admin:close")],
        ]
    )
    try:
        await cb.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    except Exception:
        await cb.message.answer(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    await cb.answer()


@router.callback_query(F.data == "admin:reimport_history")
async def admin_reimport_history(cb: CallbackQuery) -> None:
    """Кнопка админ-панели: переимпорт истории с даты вайпа (15 декабря)."""
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    await cb.answer("Переимпортирую историю с даты вайпа...")
    try:
        result = await reimport_history_after_wipe()
        text = (
            "<b>✅ Переимпорт истории завершён</b>\n\n"
            f"<b>Очищено topic_queue:</b> {result.get('cleared_queue', 0)}\n"
            f"<b>Очищено pending_news:</b> {result.get('cleared_pending', 0)}\n"
            f"<b>Новых:</b> {result.get('imported', 0)}\n"
            f"<b>Пропущено (уже есть):</b> {result.get('duplicates', 0)}\n"
            f"<b>Пропущено до вайпа:</b> {result.get('skipped', 0)}\n"
            f"<b>В pending_news после импорта:</b> {result.get('pending_after_import', result.get('pending_news', 'н/д'))}\n\n"
            f"<i>Дата вайпа: {WIPE_DATE}</i>\n"
            "Сообщения до этой даты не импортируются."
        )
        if not result.get("success", True):
            text += f"\n\n⚠️ Причина: {result.get('reason', 'неизвестно')}"
        try:
            await cb.message.edit_text(text, parse_mode=ParseMode.HTML)
        except Exception:
            await cb.message.answer(text, parse_mode=ParseMode.HTML)
    except Exception as e:  # noqa: BLE001
        log.exception("Ошибка переимпорта истории: %s", e)
        await cb.answer(f"❌ Ошибка: {e}", show_alert=True)


@router.callback_query(F.data == "admin:tokens")
async def admin_tokens(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    try:
        stats = get_daily_token_stats() or []
    except Exception as e:
        await cb.message.answer(f"⚠️ Не удалось получить статистику токенов: {e}")
        await cb.answer()
        return
    if not stats:
        text = "📊 <b>Отчёт по токенам за сегодня</b>\n\nПока нет запросов к ИИ."
    else:
        lines = ["📊 <b>Отчёт по токенам за сегодня</b>", ""]
        for row in stats:
            lines.append(
                f"• <b>{row.get('model', '?')}</b>: "
                f"вход {row.get('total_input', 0)}, выход {row.get('total_output', 0)}, "
                f"кэш-хитов {row.get('total_cached', 0)}, вызовов {row.get('total_calls', 0)}"
            )
        text = "\n".join(lines)
    try:
        await cb.message.edit_text(text, parse_mode=ParseMode.HTML)
    except Exception:
        await cb.message.answer(text, parse_mode=ParseMode.HTML)
    await cb.answer()


# =====================================================================
# Админ: заявки на регистрацию (раздел 4.2)
# =====================================================================

@router.callback_query(F.data == "admin:reg_requests")
async def admin_reg_requests(cb: CallbackQuery) -> None:
    from html import escape as html_escape

    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    requests = get_registration_requests()
    if not requests:
        text = "<b>📥 Заявок на регистрацию нет.</b>"
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="❌ Закрыть", callback_data="admin:close")],
            ]
        )
        await cb.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
        await cb.answer()
        return

    lines = ["<b>📥 Заявки на регистрацию:</b>"]
    kb_rows = []
    for req in requests[:20]:
        tg_id = req["telegram_id"]
        tg_user = req["telegram_username"]
        raw_country = req["country_name"] or "—"
        country = html_escape(raw_country)
        who_parts = []
        if tg_id:
            who_parts.append(f"ID: <code>{tg_id}</code>")
        if tg_user:
            who_parts.append(f"@{html_escape(tg_user)}")
        who = " | ".join(who_parts) or "—"
        lines.append(f"• {who} | страна: <b>{country}</b>")
        kb_rows.append([
            InlineKeyboardButton(
                text=f"✅ Принять: {raw_country}",
                callback_data=f"reg:approve:{req['id']}",
            ),
            InlineKeyboardButton(
                text="❌ Отклонить",
                callback_data=f"reg:reject:{req['id']}",
            ),
        ])

    text = "\n".join(lines)
    kb_rows.append([InlineKeyboardButton(text="❌ Закрыть", callback_data="admin:close")])
    kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)

    await cb.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    await cb.answer()


# =====================================================================
# Состояния FSM для новых операций админа
# =====================================================================

class MergeStates(StatesGroup):
    choose_country1 = State()
    choose_country2 = State()
    choose_name = State()
    enter_name = State()


class RenameStates(StatesGroup):
    choose_country = State()
    enter_name = State()


class StatusStates(StatesGroup):
    choose_country = State()
    choose_status = State()


STATUS_KEYBOARD = InlineKeyboardMarkup(
    inline_keyboard=[
        [InlineKeyboardButton(text="✅ Активный", callback_data="status:set:active")],
        [InlineKeyboardButton(text="⏸ Неактивный", callback_data="status:set:inactive")],
        [InlineKeyboardButton(text="😴 АФК", callback_data="status:set:afk")],
        [InlineKeyboardButton(text="🆕 Не принят", callback_data="status:set:not_accepted")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="admin:close")],
    ]
)


# =====================================================================
# Админ: объединить страны (раздел 7)
# =====================================================================

@router.callback_query(F.data == "admin:merge")
async def admin_merge_countries(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    countries = get_active_countries()
    if len(countries) < 2:
        await cb.message.edit_text("❌ Нужно минимум 2 активные страны для объединения.")
        await cb.answer()
        return
    kb_rows = []
    for c in countries[:30]:
        cid = c["id"]
        name = safe_get(c, "name") or "?"
        kb_rows.append([InlineKeyboardButton(text=name, callback_data=f"merge:country1:{cid}")])
    kb_rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="admin:close")])
    kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)
    await cb.message.edit_text(
        "<b>🔀 Объединение стран</b>\n\n"
        "Шаг 1 из 2: Выберите первую страну (которую объединяют):",
        reply_markup=kb,
        parse_mode=ParseMode.HTML,
    )
    await state.set_state(MergeStates.choose_country1)
    await cb.answer()


@router.callback_query(MergeStates.choose_country1, F.data.startswith("merge:country1:"))
async def admin_merge_country1(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    cid1 = int(cb.data.split(":")[2])
    await state.update_data(country1_id=cid1)
    c1 = get_country_by_id(cid1)
    countries = [c for c in get_active_countries() if c["id"] != cid1]
    if not countries:
        await cb.answer("❌ Нет второй страны для объединения.", show_alert=True)
        return
    kb_rows = []
    for c in countries[:30]:
        cid2 = c["id"]
        name = safe_get(c, "name") or "?"
        kb_rows.append([InlineKeyboardButton(text=name, callback_data=f"merge:country2:{cid2}")])
    kb_rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="admin:close")])
    kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)
    await cb.message.edit_text(
        f"<b>🔀 Объединение стран</b>\n\n"
        f"Первая страна: <b>{safe_get(c1, 'name', '?')}</b>\n\n"
        f"Шаг 2 из 2: Выберите вторую страну (в которую объединяют):",
        reply_markup=kb,
        parse_mode=ParseMode.HTML,
    )
    await state.set_state(MergeStates.choose_country2)
    await cb.answer()


@router.callback_query(MergeStates.choose_country2, F.data.startswith("merge:country2:"))
async def admin_merge_country2(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    cid2 = int(cb.data.split(":")[2])
    data = await state.get_data()
    cid1 = data["country1_id"]
    if cid1 == cid2:
        await cb.answer("❌ Нельзя объединить страну с самой собой.", show_alert=True)
        return
    c1 = get_country_by_id(cid1)
    c2 = get_country_by_id(cid2)
    await state.update_data(country2_id=cid2)
    kb_rows = [
        [InlineKeyboardButton(text="📝 Ввести новое название", callback_data="merge:rename")],
        [InlineKeyboardButton(text=f"🏷 Оставить: {safe_get(c2, 'name', '?')}", callback_data="merge:keep")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="admin:close")],
    ]
    kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)
    await cb.message.edit_text(
        f"<b>🔀 Объединение стран</b>\n\n"
        f"Страна 1: <b>{safe_get(c1, 'name', '?')}</b> (удаляется)\n"
        f"Страна 2: <b>{safe_get(c2, 'name', '?')}</b> (остаётся)\n\n"
        f"Выберите название для объединённой страны:",
        reply_markup=kb,
        parse_mode=ParseMode.HTML,
    )
    await state.set_state(MergeStates.choose_name)
    await cb.answer()


@router.callback_query(MergeStates.choose_name, F.data == "merge:rename")
async def admin_merge_rename(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    await cb.message.edit_text(
        "<b>🔀 Объединение стран</b>\n\n"
        "Введите новое название для объединённой страны:",
        parse_mode=ParseMode.HTML,
    )
    await state.set_state(MergeStates.enter_name)
    await cb.answer()


@router.callback_query(MergeStates.choose_name, F.data == "merge:keep")
async def admin_merge_keep_name(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    data = await state.get_data()
    cid2 = data["country2_id"]
    c2 = get_country_by_id(cid2)
    await state.update_data(new_name=safe_get(c2, "name", "?"))
    await _do_merge(cb, state)


@router.message(MergeStates.enter_name)
async def admin_merge_enter_name(message: Message, state: FSMContext) -> None:
    if message.from_user.id != ADMIN_ID:
        return
    new_name = message.text.strip()
    if not new_name:
        await message.answer("❌ Название не может быть пустым.", parse_mode=ParseMode.HTML)
        return
    data = await state.get_data()
    cid1 = data["country1_id"]
    cid2 = data["country2_id"]
    from api.db_countries import merge_countries
    try:
        ok, msg = merge_countries(cid1, cid2, new_name, admin_id=message.from_user.id)
        if ok:
            await message.answer(f"✅ {msg}", parse_mode=ParseMode.HTML)
        else:
            await message.answer(f"❌ {msg}", parse_mode=ParseMode.HTML)
    except Exception as e:
        await message.answer(f"❌ Ошибка объединения: {e}", parse_mode=ParseMode.HTML)
    await state.clear()


async def _do_merge(cb: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    cid1 = data["country1_id"]
    cid2 = data["country2_id"]
    new_name = data["new_name"]
    from api.db_countries import merge_countries
    try:
        ok, msg = merge_countries(cid1, cid2, new_name, admin_id=cb.from_user.id)
        if ok:
            await cb.message.edit_text(f"✅ {msg}", parse_mode=ParseMode.HTML)
        else:
            await cb.message.edit_text(f"❌ {msg}", parse_mode=ParseMode.HTML)
    except Exception as e:
        await cb.message.edit_text(f"❌ Ошибка объединения: {e}", parse_mode=ParseMode.HTML)
    await state.clear()


# =====================================================================
# Админ: переименовать страну (раздел 7)
# =====================================================================

@router.callback_query(F.data == "admin:rename")
async def admin_rename_country(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    countries = get_active_countries()
    if not countries:
        await cb.message.edit_text("❌ Активных стран не найдено.")
        await cb.answer()
        return
    kb_rows = []
    for c in countries[:30]:
        cid = c["id"]
        name = safe_get(c, "name") or "?"
        kb_rows.append([InlineKeyboardButton(text=name, callback_data=f"rename:country:{cid}")])
    kb_rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="admin:close")])
    kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)
    await cb.message.edit_text(
        "<b>📝 Переименование страны</b>\n\nВыберите страну:",
        reply_markup=kb,
        parse_mode=ParseMode.HTML,
    )
    await state.set_state(RenameStates.choose_country)
    await cb.answer()


@router.callback_query(RenameStates.choose_country, F.data.startswith("rename:country:"))
async def admin_rename_choose_country(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    cid = int(cb.data.split(":")[2])
    await state.update_data(country_id=cid)
    await cb.message.edit_text(
        "<b>📝 Переименование страны</b>\n\nВведите новое название:",
        parse_mode=ParseMode.HTML,
    )
    await state.set_state(RenameStates.enter_name)
    await cb.answer()


@router.message(RenameStates.enter_name)
async def admin_rename_enter_name(message: Message, state: FSMContext) -> None:
    if message.from_user.id != ADMIN_ID:
        return
    new_name = message.text.strip()
    if not new_name:
        await message.answer("❌ Название не может быть пустым.", parse_mode=ParseMode.HTML)
        return
    data = await state.get_data()
    cid = data["country_id"]
    from api.db_countries import rename_country
    try:
        ok, msg = rename_country(cid, new_name, admin_id=message.from_user.id)
        if ok:
            await message.answer(f"✅ {msg}", parse_mode=ParseMode.HTML)
        else:
            await message.answer(f"❌ {msg}", parse_mode=ParseMode.HTML)
    except Exception as e:
        await message.answer(f"❌ Ошибка переименования: {e}", parse_mode=ParseMode.HTML)
    await state.clear()


# =====================================================================
# Админ: сменить статус страны (раздел 7)
# =====================================================================

@router.callback_query(F.data == "admin:status")
async def admin_status_country(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    countries = get_active_countries()
    if not countries:
        await cb.message.edit_text("❌ Активных стран не найдено.")
        await cb.answer()
        return
    kb_rows = []
    for c in countries[:30]:
        cid = c["id"]
        name = safe_get(c, "name") or "?"
        kb_rows.append([InlineKeyboardButton(text=name, callback_data=f"status:country:{cid}")])
    kb_rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="admin:close")])
    kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)
    await cb.message.edit_text(
        "<b>🔄 Смена статуса страны</b>\n\nВыберите страну:",
        reply_markup=kb,
        parse_mode=ParseMode.HTML,
    )
    await state.set_state(StatusStates.choose_country)
    await cb.answer()


@router.callback_query(StatusStates.choose_country, F.data.startswith("status:country:"))
async def admin_status_choose_country(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    cid = int(cb.data.split(":")[2])
    await state.update_data(country_id=cid)
    await cb.message.edit_text(
        "<b>🔄 Смена статуса страны</b>\n\nВыберите новый статус:",
        reply_markup=STATUS_KEYBOARD,
        parse_mode=ParseMode.HTML,
    )
    await state.set_state(StatusStates.choose_status)
    await cb.answer()


@router.callback_query(StatusStates.choose_status, F.data.startswith("status:set:"))
async def admin_status_set(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    new_status = cb.data.split(":")[2]
    data = await state.get_data()
    cid = data["country_id"]
    from api.db_countries import set_country_status
    try:
        ok, msg = set_country_status(cid, new_status, admin_id=cb.from_user.id)
        if ok:
            await cb.message.edit_text(f"✅ {msg}", parse_mode=ParseMode.HTML)
        else:
            await cb.message.edit_text(f"❌ {msg}", parse_mode=ParseMode.HTML)
    except Exception as e:
        await cb.message.edit_text(f"❌ Ошибка смены статуса: {e}", parse_mode=ParseMode.HTML)
    await state.clear()
    await cb.answer()


@router.callback_query(F.data.startswith("reg:approve:"))
async def admin_reg_approve(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    request_id = int(cb.data.split(":")[2])
    countries = get_active_countries()
    if not countries:
        await cb.answer("❌ Активных стран не найдено.", show_alert=True)
        return

    kb_rows = []
    for c in countries[:20]:
        cid = c["id"]
        name = safe_get(c, "name") or "?"
        kb_rows.append([
            InlineKeyboardButton(
                text=name,
                callback_data=f"reg:confirm:{request_id}:{cid}",
            )
        ])
    kb_rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="admin:reg_requests")])
    kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)

    await cb.message.edit_text(
        "<b>✅ Подтвердить регистрацию</b>\n\n"
        "Выберите страну для прикрепления пользователя:",
        reply_markup=kb,
        parse_mode=ParseMode.HTML,
    )
    await cb.answer()


@router.callback_query(F.data.startswith("reg:confirm:"))
async def admin_reg_confirm(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    parts = cb.data.split(":")
    request_id = int(parts[2])
    country_id = int(parts[3])

    country = get_country_by_id(country_id)
    if not country:
        await cb.answer("❌ Страна не найдена.", show_alert=True)
        return

    try:
        result = approve_registration(request_id, cb.from_user.id, country["name"])
    except Exception as e:
        await cb.answer(f"❌ Ошибка: {e}", show_alert=True)
        return
    if result.get("ok"):
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="⬅️ К заявкам", callback_data="admin:reg_requests")]]
        )
        await cb.message.edit_text(
            f"✅ Регистрация одобрена!\n"
            f"Пользователь прикреплен к стране: <b>{result['country_name']}</b>",
            reply_markup=kb,
            parse_mode=ParseMode.HTML,
        )
        await cb.answer("✅ Принято")
    else:
        await cb.answer(f"❌ {safe_get(result, 'message', 'Ошибка')}", show_alert=True)


@router.callback_query(F.data.startswith("reg:reject:"))
async def admin_reg_reject(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    request_id = int(cb.data.split(":")[2])
    try:
        reject_request(request_id)
    except Exception as e:
        await cb.answer(f"❌ Ошибка: {e}", show_alert=True)
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ К заявкам", callback_data="admin:reg_requests")]]
    )
    await cb.message.edit_text("❌ Заявка отклонена.", reply_markup=kb, parse_mode=ParseMode.HTML)
    await cb.answer("Отклонено")


# =====================================================================
# Админ: список стран (раздел 4.2)
# =====================================================================

@router.callback_query(F.data == "admin:list")
async def admin_list_countries(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    countries = get_active_countries()
    if not countries:
        await cb.message.edit_text("❌ Активных стран не найдено.")
        await cb.answer()
        return
    lines = ["<b>📋 Список стран:</b>"]
    for c in countries[:30]:
        lines.append(
            f"• {safe_get(c, 'flag_file_id', '🏳️')} <b>{safe_get(c, 'name', '?')}</b> "
            f"| pop: {safe_get(c, 'population', 0)} | bud: {safe_get(c, 'budget', 0)}"
        )
    text = "\n".join(lines)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="❌ Закрыть", callback_data="admin:close")],
        ]
    )
    await cb.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    await cb.answer()


# =====================================================================
# Reply-кнопки главного меню (раздел 4.1)
# =====================================================================

@router.message(F.text == "📊 Анализ страны")
async def btn_analyze_country(message: Message) -> None:
    countries = get_active_countries()
    if not countries:
        await message.answer("❌ Активных стран не найдено.", parse_mode=ParseMode.HTML)
        return
    c = countries[0]
    await message.answer(
        f"<b>📊 Анализ страны: {safe_get(c, 'name', '?')}</b>\n"
        f"Население: {safe_get(c, 'population', 0)}\n"
        f"Бюджет: {safe_get(c, 'budget', 0)} ₽\n"
        f"Армия: {safe_get(c, 'army_infantry', 0)}\n"
        f"Стабильность: {safe_get(c, 'stability', 0)}%\n"
        f"Счастье: {safe_get(c, 'happiness', 0)}%\n"
        f"Поддержка войны: {safe_get(c, 'war_support', 0)}%",
        parse_mode=ParseMode.HTML,
    )


@router.message(F.text == "⚙️ Настройки")
async def btn_settings(message: Message) -> None:
    await message.answer(
        "<b>⚙️ Настройки</b>\n\n"
        "Настройки пока недоступны через кнопку.\n"
        "Используйте /admin для админ-панели или /help для справки.",
        parse_mode=ParseMode.HTML,
    )


@router.message(F.text == "ℹ️ Помощь")
async def btn_help(message: Message) -> None:
    await cmd_help(message)


# =====================================================================
# Ассистент (раздел 10) - команда /ai и ответы на сообщения
# =====================================================================

class AssistantStates(StatesGroup):
    waiting_message = State()


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    """Выход из любого состояния."""
    current_state = await state.get_state()
    if current_state is None:
        await message.answer("Нет активных действий для отмены.", parse_mode=ParseMode.HTML)
        return
    await state.clear()
    await message.answer(
        "✅ Действие отменено.",
        parse_mode=ParseMode.HTML,
    )
