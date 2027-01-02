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
    get_country_by_name,
    get_active_factions,
    get_faction_by_id,
    get_factions_for_country,
    get_card_message,
    save_card_message,
    get_daily_token_stats,
    get_user_settings,
    set_user_setting,
    get_admin_settings,
    set_admin_setting,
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
from api.auth import (
    get_registration_requests,
    get_registration_request,
    approve_registration,
    reject_request,
)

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


def _start_webapp_keyboard() -> InlineKeyboardMarkup | None:
    """Инлайн-кнопки WebApp: сайт, заявки, стройка.
    Кнопки-дубли набора/мобилизации удалены — действия идут через посты в теме новостей."""
    if not WEBAPP_URL:
        return None
    base = WEBAPP_URL.rstrip("/")

    def _btn(text: str, hash_path: str) -> InlineKeyboardButton:
        url = f"{base}/{hash_path}" if hash_path else base
        try:
            return InlineKeyboardButton(text=text, web_app=WebAppInfo(url=url))
        except Exception:  # noqa: BLE001
            return InlineKeyboardButton(text=text, url=url)

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_btn("🌐 Открыть сайт", "")],
            [
                _btn("🔫 Заявка на технику/оружие", "#weapon-request"),
                _btn("🏗 Построить / купить", "#buildings"),
            ],
        ]
    )


@router.message(Command("start"))
async def cmd_start(message: Message) -> None:
    await message.answer(
        "🤖 <b>Warlord RP Bot</b>\n\n"
        "Я — ассистент по WARLORD RP.\n"
        "Используйте кнопки ниже или команды /help, /admin.\n\n"
        "🌐 Через сайт можно подать заявку на технику/оружие и построить объект "
        "в населённом пункте. Набор и мобилизация выполняются через посты в теме новостей.",
        reply_markup=START_KEYBOARD,
        parse_mode=ParseMode.HTML,
    )
    kb = _start_webapp_keyboard()
    if kb is not None:
        try:
            await message.answer(
                "📱 <b>Быстрые действия (WebApp):</b>",
                reply_markup=kb,
                parse_mode=ParseMode.HTML,
            )
        except Exception:  # noqa: BLE001 — если WebApp недоступен, не падаем
            try:
                await message.answer(
                    f"🌐 Сайт: {WEBAPP_URL}\n"
                    f"🔫 Заявки: {WEBAPP_URL}/#weapon-request\n"
                    f"🏗 Стройка: {WEBAPP_URL}/#buildings",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:  # noqa: BLE001
                pass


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
        [InlineKeyboardButton(text="🏛 Группировки (редактировать)", callback_data="admin:edit_faction")],
        [InlineKeyboardButton(text="➖ Удалить объект", callback_data="admin:remove_entity"),
         InlineKeyboardButton(text="🗑 Анрег страны", callback_data="admin:anreg")],
        [InlineKeyboardButton(text="🔀 Объединить страны", callback_data="admin:merge"),
         InlineKeyboardButton(text="📝 Переименовать страну", callback_data="admin:rename")],
        [InlineKeyboardButton(text="🔄 Сменить статус", callback_data="admin:status"),
         InlineKeyboardButton(text="📋 Список стран", callback_data="admin:list")],
        [InlineKeyboardButton(text="📥 Заявки на регистрацию", callback_data="admin:reg_requests"),
         InlineKeyboardButton(text="🔄 Обработать все темы сейчас", callback_data="admin:process_topics")],
        [InlineKeyboardButton(text="🔍 Проверить все новости", callback_data="admin:check_all_news")],
        [InlineKeyboardButton(text="📥 Переимпорт истории с даты вайпа", callback_data="admin:reimport_history_confirm"),
         InlineKeyboardButton(text="🃏 Выложить все карточки", callback_data="admin:publish_cards")],
        [InlineKeyboardButton(text="🃏 Выложить карточки группировок", callback_data="admin:publish_faction_cards")],
        [InlineKeyboardButton(text="⚙️ Настройки бота", callback_data="admin:settings"),
         InlineKeyboardButton(text="📊 Отчёт по токенам", callback_data="admin:tokens")],
        [InlineKeyboardButton(text="❌ Закрыть", callback_data="admin:close")],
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


def _admin_menu_text() -> str:
    return "<b>⚙️ Админ-панель WARLORD RP</b>\nВыберите действие:"


def _admin_settings_view() -> tuple[str, InlineKeyboardMarkup]:
    settings = get_admin_settings()
    notify = "включены" if settings.get("admin_notifications", "1") == "1" else "выключены"
    auto = "включена" if settings.get("auto_publish_cards", "1") == "1" else "выключена"
    text = (
        "<b>⚙️ Настройки бота</b>\n\n"
        f"🔔 Уведомления админу: <b>{notify}</b>\n"
        f"🃏 Авто-публикация карточек: <b>{auto}</b>\n\n"
        "Настройки применяются сразу и действуют на планировщик и уведомления."
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(
                text=f"🔔 Уведомления админу: {notify}",
                callback_data="admin:settings:toggle_notify",
            )],
            [InlineKeyboardButton(
                text=f"🃏 Авто-публикация карточек: {auto}",
                callback_data="admin:settings:toggle_autopublish",
            )],
            [
                InlineKeyboardButton(text="📊 Отчёт по токенам", callback_data="admin:tokens"),
                InlineKeyboardButton(text="🔗 Привязки", callback_data="admin:binds"),
            ],
            [
                InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:menu"),
                InlineKeyboardButton(text="❌ Закрыть", callback_data="admin:close"),
            ],
        ]
    )
    return text, kb


@router.callback_query(F.data == "admin:menu")
async def admin_menu(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    try:
        await cb.message.edit_text(_admin_menu_text(), reply_markup=ADMIN_KEYBOARD, parse_mode=ParseMode.HTML)
    except Exception:
        await cb.message.answer(_admin_menu_text(), reply_markup=ADMIN_KEYBOARD, parse_mode=ParseMode.HTML)
    await cb.answer()


@router.callback_query(F.data == "admin:settings")
async def admin_settings(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    text, kb = _admin_settings_view()
    try:
        await cb.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    except Exception:
        await cb.message.answer(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    await cb.answer()


@router.callback_query(F.data == "admin:settings:toggle_notify")
async def admin_settings_toggle_notify(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    current = get_admin_settings().get("admin_notifications", "1")
    set_admin_setting("admin_notifications", "0" if current == "1" else "1")
    text, kb = _admin_settings_view()
    try:
        await cb.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    except Exception:
        await cb.message.answer(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    await cb.answer("Сохранено")


@router.callback_query(F.data == "admin:settings:toggle_autopublish")
async def admin_settings_toggle_autopublish(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    current = get_admin_settings().get("auto_publish_cards", "1")
    set_admin_setting("auto_publish_cards", "0" if current == "1" else "1")
    text, kb = _admin_settings_view()
    try:
        await cb.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    except Exception:
        await cb.message.answer(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    await cb.answer("Сохранено")


@router.callback_query(F.data == "admin:binds")
async def admin_binds(cb: CallbackQuery) -> None:
    from html import escape as html_escape

    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    lines = ["<b>🔗 Привязки игроков</b>", ""]
    conn = _connect()
    try:
        users = conn.execute(
            "SELECT telegram_id, telegram_username, country_name, faction_name, is_confirmed "
            "FROM users WHERE COALESCE(country_name, '') != '' OR COALESCE(faction_name, '') != '' "
            "ORDER BY id LIMIT 30"
        ).fetchall()
        countries = conn.execute(
            "SELECT name, owner_telegram_id FROM countries WHERE owner_telegram_id IS NOT NULL ORDER BY name LIMIT 30"
        ).fetchall()
        factions = conn.execute(
            "SELECT name, owner_telegram_id FROM factions WHERE owner_telegram_id IS NOT NULL ORDER BY name LIMIT 30"
        ).fetchall()
    finally:
        conn.close()

    lines.append("<b>Пользователи:</b>")
    if users:
        for u in users:
            who = (
                f"@{html_escape(str(u['telegram_username']))}"
                if u["telegram_username"]
                else f"ID {u['telegram_id']}"
            )
            if u["faction_name"]:
                binding = f"🏛 {html_escape(str(u['faction_name']))}"
            else:
                binding = f"🏴 {html_escape(str(u['country_name'] or '—'))}"
            status = "✅" if u["is_confirmed"] else "⏳"
            lines.append(f"• {who} → {binding} {status}")
    else:
        lines.append("• нет")
    lines.append("")
    lines.append("<b>Владельцы стран:</b>")
    lines.extend(
        [f"• {html_escape(str(c['name']))} → ID {c['owner_telegram_id']}" for c in countries]
        or ["• нет"]
    )
    lines.append("")
    lines.append("<b>Владельцы группировок:</b>")
    lines.extend(
        [f"• {html_escape(str(f['name']))} → ID {f['owner_telegram_id']}" for f in factions]
        or ["• нет"]
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:settings"),
                InlineKeyboardButton(text="❌ Закрыть", callback_data="admin:close"),
            ]
        ]
    )
    try:
        await cb.message.edit_text("\n".join(lines), reply_markup=kb, parse_mode=ParseMode.HTML)
    except Exception:
        await cb.message.answer("\n".join(lines), reply_markup=kb, parse_mode=ParseMode.HTML)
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


@router.callback_query(F.data == "admin:check_all_news")
async def admin_check_all_news(cb: CallbackQuery) -> None:
    """Block 4: ручная проверка ВСЕХ неприменённых новостей (тема 65881)."""
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    await cb.answer("Проверяю все новости темы...")
    from .news import check_all_news

    bot = cb.message.bot
    status_msg = None
    try:
        status_msg = await cb.message.answer("🔄 Проверка новостей темы 65881...")
    except Exception:  # noqa: BLE001
        status_msg = None

    async def _progress(stats: dict) -> None:
        if status_msg is None:
            return
        try:
            await status_msg.edit_text(
                f"🔄 Проверка новостей: проверено {stats.get('checked', 0)}/{stats.get('total', 0)}, "
                f"применено событий {stats.get('events_applied', 0)}, "
                f"other {stats.get('other_skipped', 0)}, ошибок {stats.get('errors', 0)}..."
            )
        except Exception:  # noqa: BLE001
            pass

    try:
        stats = await check_all_news(bot, progress_cb=_progress)
        if not stats.get("total"):
            text = "✅ Новостей для проверки нет"
        else:
            text = (
                "✅ <b>Проверка новостей завершена</b>\n\n"
                f"Проверено: {stats.get('checked', 0)} из {stats.get('total', 0)}\n"
                f"Применено событий: {stats.get('events_applied', 0)} "
                f"(стран обновлено: {stats.get('updated_countries', 0)})\n"
                f"Пропущено (other): {stats.get('other_skipped', 0)}\n"
                f"Дублей событий пропущено: {stats.get('skipped', 0)}\n"
                f"Ошибок: {stats.get('errors', 0)}"
            )
        if status_msg is not None:
            try:
                await status_msg.edit_text(text, parse_mode=ParseMode.HTML)
            except Exception:  # noqa: BLE001
                await cb.message.answer(text, parse_mode=ParseMode.HTML)
        else:
            await cb.message.answer(text, parse_mode=ParseMode.HTML)
    except Exception as e:  # noqa: BLE001
        log.exception("Ошибка проверки всех новостей: %s", e)
        await cb.answer(f"❌ Ошибка: {e}", show_alert=True)


@router.callback_query(
    F.data.startswith("recruit")
    | F.data.startswith("faction_recruit")
    | F.data.startswith("faction:recruit")
    | F.data.startswith("faction-recruit")
    | F.data.startswith("mobiliz")
    | F.data.startswith("call_up")
    | F.data.startswith("admin:recruit")
    | F.data.startswith("admin:mobiliz")
    | F.data.startswith("admin:call_up")
)
async def old_duplicate_action_cb(cb: CallbackQuery) -> None:
    """Block 3: старые кнопки-дубли (набор/мобилизация) — только ответ, без изменения БД."""
    await cb.answer("Это действие выполняется через пост в теме новостей", show_alert=True)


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
        "Будут очищены <code>topic_queue</code> и <code>pending_news</code> для тем "
        "<b>анкет (65885)</b> и <b>войн (83064)</b>, сброшен их <code>last_message_id</code>.\n"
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
        entity_type = (req.get("entity_type") or "country") if isinstance(req, dict) else "country"
        entity_label = "группировка" if entity_type == "faction" else "страна"
        who_parts = []
        if tg_id:
            who_parts.append(f"ID: <code>{tg_id}</code>")
        if tg_user:
            who_parts.append(f"@{html_escape(tg_user)}")
        who = " | ".join(who_parts) or "—"
        lines.append(f"• {who} | {entity_label}: <b>{country}</b>")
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
    req = get_registration_request(request_id)
    if not req:
        await cb.answer("❌ Заявка не найдена.", show_alert=True)
        return
    entity_type = str(req.get("entity_type") or "country").strip().lower()
    kb_rows = []
    if entity_type == "faction":
        factions = get_active_factions()
        if not factions:
            await cb.answer("❌ Активных группировок не найдено.", show_alert=True)
            return
        for f in factions[:20]:
            fid = f["id"]
            name = f["name"] or "?"
            kb_rows.append([
                InlineKeyboardButton(
                    text=name,
                    callback_data=f"reg:fconfirm:{request_id}:{fid}",
                )
            ])
        prompt = "Выберите группировку для прикрепления пользователя:"
    else:
        countries = get_active_countries()
        if not countries:
            await cb.answer("❌ Активных стран не найдено.", show_alert=True)
            return
        for c in countries[:20]:
            cid = c["id"]
            name = safe_get(c, "name") or "?"
            kb_rows.append([
                InlineKeyboardButton(
                    text=name,
                    callback_data=f"reg:confirm:{request_id}:{cid}",
                )
            ])
        prompt = "Выберите страну для прикрепления пользователя:"
    kb_rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="admin:reg_requests")])
    kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)

    await cb.message.edit_text(
        "<b>✅ Подтвердить регистрацию</b>\n\n" + prompt,
        reply_markup=kb,
        parse_mode=ParseMode.HTML,
    )
    await cb.answer()


@router.callback_query(F.data.startswith("reg:fconfirm:"))
async def admin_reg_fconfirm(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.")
        return
    parts = cb.data.split(":")
    request_id = int(parts[2])
    faction_id = int(parts[3])
    faction = get_faction_by_id(faction_id)
    if not faction:
        await cb.answer("❌ Группировка не найдена.", show_alert=True)
        return
    try:
        result = approve_registration(request_id, cb.from_user.id, faction["name"])
    except Exception as e:
        await cb.answer(f"❌ Ошибка: {e}", show_alert=True)
        return
    if result.get("ok"):
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="⬅️ К заявкам", callback_data="admin:reg_requests")]]
        )
        await cb.message.edit_text(
            "✅ Регистрация одобрена!\n"
            f"Пользователь прикреплен к группировке: <b>{result.get('faction_name') or faction['name']}</b>",
            reply_markup=kb,
            parse_mode=ParseMode.HTML,
        )
        await cb.answer("✅ Принято")
    else:
        await cb.answer(f"❌ {safe_get(result, 'message', 'Ошибка')}", show_alert=True)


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

ANALYSIS_PAGE_SIZE = 10


def _analysis_page_keyboard(countries: list[dict], page: int) -> InlineKeyboardMarkup:
    total = len(countries)
    pages = max(1, (total + ANALYSIS_PAGE_SIZE - 1) // ANALYSIS_PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    start = page * ANALYSIS_PAGE_SIZE
    chunk = countries[start:start + ANALYSIS_PAGE_SIZE]
    rows: list[list[InlineKeyboardButton]] = []
    for c in chunk:
        name = str(safe_get(c, "name", "?") or "?")
        rows.append([
            InlineKeyboardButton(text=f"📊 {name}", callback_data=f"analysis:view:{c['id']}")
        ])
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️ Назад", callback_data=f"analysis:page:{page - 1}"))
    if page < pages - 1:
        nav.append(InlineKeyboardButton(text="Вперёд ➡️", callback_data=f"analysis:page:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([
        InlineKeyboardButton(text="🏴 Моя страна", callback_data="analysis:my"),
        InlineKeyboardButton(text="❌ Закрыть", callback_data="analysis:close"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _build_country_analysis_text(country: dict) -> str:
    from html import escape as html_escape
    from .news import summarize_country_news

    name = str(safe_get(country, "name", "?") or "?")
    army_inf = int(safe_get(country, "army_infantry", 0) or 0)
    army_total = army_inf
    for field in (
        "army_light_vehicles", "army_heavy_wheeled", "army_artillery",
        "army_drones", "army_navy",
    ):
        try:
            army_total += int(safe_get(country, field, 0) or 0)
        except (TypeError, ValueError):
            pass
    factions = get_factions_for_country(name)
    if factions:
        factions_text = ", ".join(html_escape(str(f.get("name") or "?")) for f in factions[:10])
    else:
        factions_text = "нет данных"
    try:
        summary = await summarize_country_news(name)
    except Exception:
        summary = "нет новых новостей"
    if not summary:
        summary = "нет новых новостей"
    return (
        f"<b>📊 Анализ страны: {html_escape(name)}</b>\n\n"
        f"👥 Население: {int(safe_get(country, 'population', 0) or 0):,}\n"
        f"💰 Бюджет: {int(safe_get(country, 'budget', 0) or 0):,} ₽\n"
        f"⚔️ Армия: {army_total:,} (пехота: {army_inf:,})\n"
        f"🏛 Стабильность: {float(safe_get(country, 'stability', 0) or 0):.1f}%\n"
        f"😊 Счастье: {float(safe_get(country, 'happiness', 0) or 0):.1f}%\n"
        f"🔥 Поддержка войны: {float(safe_get(country, 'war_support', 0) or 0):.1f}%\n"
        f"🛡 Группировки на территории: {factions_text}\n\n"
        f"<b>📝 Итоги:</b> {html_escape(str(summary))}"
    )


@router.message(F.text == "📊 Анализ страны")
async def btn_analyze_country(message: Message) -> None:
    from html import escape as html_escape

    countries = get_active_countries()
    if not countries:
        await message.answer("❌ Активных стран не найдено.", parse_mode=ParseMode.HTML)
        return
    total = len(countries)
    pages = max(1, (total + ANALYSIS_PAGE_SIZE - 1) // ANALYSIS_PAGE_SIZE)
    page = 0
    lines = [
        "<b>📊 Анализ страны</b>",
        "",
        f"Выберите страну (стр. {page + 1}/{pages}, всего {total}):",
    ]
    for idx, c in enumerate(countries[:ANALYSIS_PAGE_SIZE], start=1):
        lines.append(f"{idx}. {html_escape(str(safe_get(c, 'name', '?') or '?'))}")
    kb = _analysis_page_keyboard(countries, page)
    await message.answer("\n".join(lines), reply_markup=kb, parse_mode=ParseMode.HTML)


@router.callback_query(F.data.startswith("analysis:"))
async def analysis_callback(cb: CallbackQuery) -> None:
    from html import escape as html_escape

    data = cb.data or ""
    countries = get_active_countries()
    if data == "analysis:close":
        try:
            await cb.message.edit_text("❌ Анализ закрыт.")
        except Exception:
            pass
        await cb.answer()
        return
    if data == "analysis:my":
        uid = cb.from_user.id
        country = None
        conn = _connect()
        try:
            row = conn.execute(
                "SELECT * FROM countries WHERE owner_telegram_id = ? "
                "ORDER BY CASE WHEN status = 'active' THEN 0 ELSE 1 END, id LIMIT 1",
                (uid,),
            ).fetchone()
            if row:
                country = dict(row)
            else:
                urow = conn.execute(
                    "SELECT country_name FROM users WHERE telegram_id = ?", (uid,)
                ).fetchone()
                if urow and urow["country_name"]:
                    country = get_country_by_name(str(urow["country_name"]))
        except Exception:
            country = None
        finally:
            conn.close()
        if not country:
            await cb.answer("Страна не привязана", show_alert=True)
            return
        text = await _build_country_analysis_text(country)
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ К списку стран", callback_data="analysis:page:0")],
            [InlineKeyboardButton(text="❌ Закрыть", callback_data="analysis:close")],
        ])
        try:
            await cb.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
        except Exception:
            await cb.message.answer(text, reply_markup=kb, parse_mode=ParseMode.HTML)
        await cb.answer()
        return
    if data.startswith("analysis:view:"):
        try:
            cid = int(data.split(":")[2])
        except (ValueError, IndexError):
            await cb.answer("❌ Неверный выбор.", show_alert=True)
            return
        country = get_country_by_id(cid)
        if not country:
            await cb.answer("❌ Страна не найдена.", show_alert=True)
            return
        text = await _build_country_analysis_text(country)
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ К списку стран", callback_data="analysis:page:0")],
            [InlineKeyboardButton(text="🏴 Моя страна", callback_data="analysis:my")],
            [InlineKeyboardButton(text="❌ Закрыть", callback_data="analysis:close")],
        ])
        try:
            await cb.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
        except Exception:
            await cb.message.answer(text, reply_markup=kb, parse_mode=ParseMode.HTML)
        await cb.answer()
        return
    if data.startswith("analysis:page:"):
        if not countries:
            await cb.answer("❌ Активных стран не найдено.", show_alert=True)
            return
        try:
            page = int(data.split(":")[2])
        except (ValueError, IndexError):
            page = 0
        pages = max(1, (len(countries) + ANALYSIS_PAGE_SIZE - 1) // ANALYSIS_PAGE_SIZE)
        page = max(0, min(page, pages - 1))
        start = page * ANALYSIS_PAGE_SIZE
        lines = [
            "<b>📊 Анализ страны</b>",
            "",
            f"Выберите страну (стр. {page + 1}/{pages}, всего {len(countries)}):",
        ]
        for idx, c in enumerate(countries[start:start + ANALYSIS_PAGE_SIZE], start=start + 1):
            lines.append(f"{idx}. {html_escape(str(safe_get(c, 'name', '?') or '?'))}")
        kb = _analysis_page_keyboard(countries, page)
        try:
            await cb.message.edit_text("\n".join(lines), reply_markup=kb, parse_mode=ParseMode.HTML)
        except Exception:
            await cb.message.answer("\n".join(lines), reply_markup=kb, parse_mode=ParseMode.HTML)
        await cb.answer()
        return
    await cb.answer()


def _resolve_user_binding(telegram_id: int) -> dict[str, str | None]:
    """Текущая привязка пользователя: страна и/или группировка."""
    info: dict[str, str | None] = {"country": None, "faction": None, "role": "player"}
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT name FROM countries WHERE owner_telegram_id = ? "
            "ORDER BY CASE WHEN status = 'active' THEN 0 ELSE 1 END, id LIMIT 1",
            (telegram_id,),
        ).fetchone()
        if row:
            info["country"] = str(row["name"])
        frow = conn.execute(
            "SELECT name FROM factions WHERE owner_telegram_id = ? "
            "ORDER BY CASE WHEN status = 'active' THEN 0 ELSE 1 END, id LIMIT 1",
            (telegram_id,),
        ).fetchone()
        if frow:
            info["faction"] = str(frow["name"])
        try:
            urow = conn.execute(
                "SELECT country_name, faction_name, role FROM users WHERE telegram_id = ?",
                (telegram_id,),
            ).fetchone()
        except Exception:
            urow = None
        if urow:
            if not info["country"] and urow["country_name"]:
                info["country"] = str(urow["country_name"])
            if not info["faction"] and "faction_name" in urow.keys() and urow["faction_name"]:
                info["faction"] = str(urow["faction_name"])
            if urow["role"]:
                info["role"] = str(urow["role"])
    except Exception:
        pass
    finally:
        conn.close()
    if telegram_id == ADMIN_ID:
        info["role"] = "admin"
    return info


def _player_settings_view(telegram_id: int) -> tuple[str, InlineKeyboardMarkup]:
    settings = get_user_settings(telegram_id)
    notify_on = settings.get("notifications", "1") == "1"
    lang = settings.get("language", "ru") or "ru"
    binding = _resolve_user_binding(telegram_id)
    if binding.get("faction") and not binding.get("country"):
        bind_text = f"🏛 {binding['faction']}"
    elif binding.get("country"):
        bind_text = f"🏴 {binding['country']}"
    else:
        bind_text = "не привязана"
    text = (
        "<b>⚙️ Настройки игрока</b>\n\n"
        f"Привязка: <b>{bind_text}</b>\n"
        f"🔔 Уведомления: <b>{'включены' if notify_on else 'выключены'}</b>\n"
        f"🌐 Язык: <b>{lang}</b>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="👤 Профиль", callback_data="settings:profile")],
            [InlineKeyboardButton(text="🏴 Страна / Группировка", callback_data="settings:binding")],
            [InlineKeyboardButton(
                text=f"🔔 Уведомления: {'вкл' if notify_on else 'выкл'}",
                callback_data="settings:toggle_notifications",
            )],
            [InlineKeyboardButton(text=f"🌐 Язык: {lang}", callback_data="settings:language")],
            [
                InlineKeyboardButton(text="⬅️ Назад", callback_data="settings:back"),
                InlineKeyboardButton(text="❌ Закрыть", callback_data="settings:close"),
            ],
        ]
    )
    return text, kb


@router.message(F.text == "⚙️ Настройки")
async def btn_settings(message: Message) -> None:
    text, kb = _player_settings_view(message.from_user.id)
    await message.answer(text, reply_markup=kb, parse_mode=ParseMode.HTML)


@router.callback_query(F.data == "settings:menu")
async def settings_menu(cb: CallbackQuery) -> None:
    text, kb = _player_settings_view(cb.from_user.id)
    try:
        await cb.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    except Exception:
        await cb.message.answer(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    await cb.answer()


@router.callback_query(F.data == "settings:profile")
async def settings_profile(cb: CallbackQuery) -> None:
    from html import escape as html_escape

    uid = cb.from_user.id
    info = _resolve_user_binding(uid)
    username = cb.from_user.username
    if info.get("faction") and not info.get("country"):
        binding = f"🏛 {html_escape(str(info['faction']))}"
    elif info.get("country"):
        binding = f"🏴 {html_escape(str(info['country']))}"
    else:
        binding = "не привязана"
    text = (
        "<b>👤 Профиль</b>\n\n"
        f"Telegram ID: <code>{uid}</code>\n"
        f"Username: @{html_escape(username) if username else '—'}\n"
        f"Роль: {html_escape(str(info.get('role') or 'player'))}\n"
        f"Привязка: {binding}"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="settings:menu")],
            [InlineKeyboardButton(text="❌ Закрыть", callback_data="settings:close")],
        ]
    )
    try:
        await cb.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    except Exception:
        await cb.message.answer(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    await cb.answer()


@router.callback_query(F.data == "settings:binding")
async def settings_binding(cb: CallbackQuery) -> None:
    from html import escape as html_escape

    info = _resolve_user_binding(cb.from_user.id)
    country = html_escape(str(info["country"])) if info.get("country") else "не привязана"
    faction = html_escape(str(info["faction"])) if info.get("faction") else "не привязана"
    text = (
        "<b>🏴 Страна / Группировка</b>\n\n"
        f"Страна: <b>{country}</b>\n"
        f"Группировка: <b>{faction}</b>\n\n"
        "Изменение привязки выполняет администратор через заявки на регистрацию."
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="settings:menu")],
            [InlineKeyboardButton(text="❌ Закрыть", callback_data="settings:close")],
        ]
    )
    try:
        await cb.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    except Exception:
        await cb.message.answer(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    await cb.answer()


@router.callback_query(F.data == "settings:toggle_notifications")
async def settings_toggle_notifications(cb: CallbackQuery) -> None:
    current = get_user_settings(cb.from_user.id).get("notifications", "1")
    new_value = "0" if current == "1" else "1"
    set_user_setting(cb.from_user.id, "notifications", new_value)
    text, kb = _player_settings_view(cb.from_user.id)
    try:
        await cb.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    except Exception:
        await cb.message.answer(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    await cb.answer("Уведомления включены" if new_value == "1" else "Уведомления выключены")


@router.callback_query(F.data == "settings:language")
async def settings_language(cb: CallbackQuery) -> None:
    set_user_setting(cb.from_user.id, "language", "ru")
    text, kb = _player_settings_view(cb.from_user.id)
    try:
        await cb.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    except Exception:
        await cb.message.answer(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    await cb.answer("Язык: ru")


@router.callback_query(F.data == "settings:back")
async def settings_back(cb: CallbackQuery) -> None:
    try:
        await cb.message.edit_text("🏠 Главное меню")
    except Exception:
        pass
    await cb.message.answer(
        "Используйте кнопки ниже или команды /help, /admin.",
        reply_markup=START_KEYBOARD,
        parse_mode=ParseMode.HTML,
    )
    await cb.answer()


@router.callback_query(F.data == "settings:close")
async def settings_close(cb: CallbackQuery) -> None:
    try:
        await cb.message.edit_text("❌ Настройки закрыты.")
    except Exception:
        pass
    await cb.answer()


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
