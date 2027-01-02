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

# Block 1: сверху — только компактная навигация по разделам.
ADMIN_KEYBOARD = InlineKeyboardMarkup(
    inline_keyboard=[
        [InlineKeyboardButton(text="🏴 Страны", callback_data="admin:sec:countries"),
         InlineKeyboardButton(text="🏴 Группировки", callback_data="admin:sec:factions")],
        [InlineKeyboardButton(text="👥 Пользователи", callback_data="admin:sec:users"),
         InlineKeyboardButton(text="🔬 Исследования", callback_data="admin:sec:research")],
        [InlineKeyboardButton(text="🏆 Топы", callback_data="admin:sec:tops"),
         InlineKeyboardButton(text="🧾 Логи", callback_data="admin:sec:logs")],
        [InlineKeyboardButton(text="⚙️ Настройки", callback_data="admin:sec:settings")],
        [InlineKeyboardButton(text="📰 Проверить все новости", callback_data="admin:check_all_news")],
        [InlineKeyboardButton(text="❌ Закрыть", callback_data="admin:close")],
    ]
)


def _admin_nav_back() -> list[InlineKeyboardButton]:
    return [
        InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:menu"),
        InlineKeyboardButton(text="❌ Закрыть", callback_data="admin:close"),
    ]


def _admin_section_view(section: str) -> tuple[str, InlineKeyboardMarkup]:
    """Меню конкретного раздела админ-панели (Block 1)."""
    section = str(section or "").strip().lower()

    def _b(text: str, data: str) -> InlineKeyboardButton:
        return InlineKeyboardButton(text=text, callback_data=data)

    if section == "countries":
        title = "🏴 Страны"
        rows = [
            [_b("📋 Список стран", "admin:list"), _b("✏️ Редактировать", "admin:edit_stat")],
            [_b("🗑 Анрег страны", "admin:anreg"), _b("🔀 Объединить", "admin:merge")],
            [_b("📝 Переименовать", "admin:rename"), _b("🔄 Статус", "admin:status")],
            [_b("🃏 Опубликовать карточки", "admin:publish_cards")],
        ]
    elif section == "factions":
        title = "🏴 Группировки"
        rows = [
            [_b("📋 Список группировок", "admin:factions:list"), _b("✏️ Редактировать", "admin:edit_faction")],
            [_b("🗑 Анрег группировки", "admin:factions:anreg")],
            [_b("🃏 Опубликовать карточки", "admin:publish_faction_cards")],
        ]
    elif section == "users":
        title = "👥 Пользователи"
        rows = [
            [_b("📋 Список пользователей", "admin:users:list"), _b("📥 Заявки", "admin:reg_requests")],
            [_b("🎭 Роли", "admin:users:roles"), _b("🚫 Бан / разбан", "admin:users:ban")],
        ]
    elif section == "research":
        title = "🔬 Исследования"
        rows = [
            [_b("⏳ Активные", "admin:research:active"), _b("⏩ Завершить сейчас", "admin:research:finish")],
            [_b("🌳 Дерево", "admin:research:tree"), _b("🔒 Секретные", "admin:research:secret")],
        ]
    elif section == "tops":
        title = "🏆 Топы"
        rows = [
            [_b("📋 Список топов", "admin:tops:list"), _b("➕ Создать", "admin:tops:create")],
            [_b("✏️ Редактировать", "admin:tops:edit"), _b("🗑 Удалить", "admin:tops:delete")],
        ]
    elif section == "logs":
        title = "🧾 Логи"
        rows = [
            [_b("🔐 Security", "admin:logs:security"), _b("💥 Errors", "admin:logs:error")],
            [_b("📝 Changes", "admin:logs:changes")],
            [_b("📰 Проверить все новости", "admin:check_all_news")],
        ]
    else:
        return _admin_settings_view()
    rows.append(_admin_nav_back())
    return f"<b>{title}</b>\nВыберите действие:", InlineKeyboardMarkup(inline_keyboard=rows)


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
                InlineKeyboardButton(text="🔄 Обработать темы", callback_data="admin:process_topics"),
                InlineKeyboardButton(text="▶️ Запустить цикл", callback_data="admin:process"),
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


# =====================================================================
# Block 1: разделы админ-панели (страны/группировки/пользователи/
# исследования/топы/логи/настройки)
# =====================================================================

class AdminTopStates(StatesGroup):
    create = State()
    edit = State()


def _admin_now_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


def _admin_log_change(
    conn,
    entity: str,
    target: str,
    field: str,
    old_value,
    new_value,
    reason: str,
    admin_id: int | None,
) -> None:
    """Точечная запись в changes_log для новых действий админ-панели."""
    try:
        conn.execute(
            "INSERT INTO changes_log (country_name, content, event_type, field, old_value, new_value, "
            "reason, entity, admin_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                target,
                f"[{reason}] admin_id={admin_id}: {field} {old_value} -> {new_value}",
                reason,
                field,
                str(old_value),
                str(new_value),
                reason,
                entity,
                admin_id,
                _admin_now_iso(),
            ),
        )
    except Exception:  # noqa: BLE001
        pass


async def _admin_edit_or_answer(cb: CallbackQuery, text: str, kb: InlineKeyboardMarkup | None = None) -> None:
    try:
        await cb.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    except Exception:  # noqa: BLE001
        await cb.message.answer(text, reply_markup=kb, parse_mode=ParseMode.HTML)


@router.callback_query(F.data.startswith("admin:sec:"))
async def admin_section(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    section = cb.data.split(":", 2)[2]
    text, kb = _admin_section_view(section)
    await _admin_edit_or_answer(cb, text, kb)
    await cb.answer()


# --- Группировки ---

@router.callback_query(F.data == "admin:factions:list")
async def admin_factions_list(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    from html import escape as hesc
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, name, commander, strength, budget, status, base_country, base FROM factions ORDER BY name"
        ).fetchall()
    finally:
        conn.close()
    lines = ["<b>🏴 Список группировок</b>", ""]
    if not rows:
        lines.append("Группировок нет.")
    for r in rows[:60]:
        d = dict(r)
        cmd = d.get("commander") or "—"
        base = d.get("base_country") or d.get("base") or "—"
        lines.append(
            f"• #{d['id']} <b>{hesc(str(d.get('name') or '?'))}</b> — {hesc(str(cmd))}, "
            f"{d.get('strength') or 0} чел., база: {hesc(str(base))}, статус: {hesc(str(d.get('status') or '—'))}"
        )
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="⬅️ К разделу", callback_data="admin:sec:factions"),
        InlineKeyboardButton(text="❌ Закрыть", callback_data="admin:close"),
    ]])
    await _admin_edit_or_answer(cb, "\n".join(lines), kb)
    await cb.answer()


@router.callback_query(F.data == "admin:factions:anreg")
async def admin_factions_anreg_list(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, name, status FROM factions WHERE COALESCE(status, '') NOT IN ('invalid', 'deleted') ORDER BY name"
        ).fetchall()
    finally:
        conn.close()
    rows_kb = [
        [InlineKeyboardButton(text=f"🗑 {dict(r)['name']}", callback_data=f"admin:factions:anreg:{dict(r)['id']}")]
        for r in rows[:40]
    ]
    rows_kb.append([InlineKeyboardButton(text="⬅️ К разделу", callback_data="admin:sec:factions")])
    text = "<b>🗑 Анрег группировки</b>\nВыберите группировку (будет помечена status='invalid' и скрыта):"
    if not rows:
        text = "<b>🗑 Анрег группировки</b>\nАктивных группировок нет."
    await _admin_edit_or_answer(cb, text, InlineKeyboardMarkup(inline_keyboard=rows_kb))
    await cb.answer()


@router.callback_query(F.data.startswith("admin:factions:anreg:"))
async def admin_faction_anreg_do(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    try:
        fid = int(cb.data.rsplit(":", 1)[1])
    except (TypeError, ValueError):
        await cb.answer("Некорректный id")
        return
    conn = _connect()
    try:
        row = conn.execute("SELECT id, name, status, owner_telegram_id FROM factions WHERE id = ?", (fid,)).fetchone()
        if not row:
            conn.close()
            await cb.answer("Группировка не найдена", show_alert=True)
            return
        d = dict(row)
        conn.execute("UPDATE factions SET status = 'invalid' WHERE id = ?", (fid,))
        _admin_log_change(conn, "faction", d["name"], "status", d.get("status"), "invalid", "admin_faction_anreg", cb.from_user.id)
        conn.commit()
    finally:
        conn.close()
    await _admin_edit_or_answer(
        cb,
        f"🗑 <b>Группировка {d['name']}</b> помечена как invalid (скрыта из списков).",
        InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ К разделу", callback_data="admin:sec:factions")]]),
    )
    await cb.answer("Анрегнуто")


# --- Пользователи ---

def _admin_users_rows(limit: int = 50) -> list[dict]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, telegram_id, telegram_username, role, country_name, faction_name, is_confirmed "
            "FROM users ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


@router.callback_query(F.data == "admin:users:list")
async def admin_users_list(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    from html import escape as hesc
    rows = _admin_users_rows()
    lines = ["<b>👥 Пользователи</b>", ""]
    if not rows:
        lines.append("Пользователей нет.")
    for u in rows[:40]:
        who = hesc(str(u.get("telegram_username") or "—"))
        ent = u.get("faction_name") or u.get("country_name") or "—"
        lines.append(
            f"• #{u['id']} tg:{u.get('telegram_id') or '—'} @{who} — роль: {hesc(str(u.get('role') or 'player'))}, "
            f"{hesc(str(ent))}, {'подтверждён' if u.get('is_confirmed') else 'забанен/не подтверждён'}"
        )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎭 Роли", callback_data="admin:users:roles"),
         InlineKeyboardButton(text="🚫 Бан / разбан", callback_data="admin:users:ban")],
        [InlineKeyboardButton(text="⬅️ К разделу", callback_data="admin:sec:users"),
         InlineKeyboardButton(text="❌ Закрыть", callback_data="admin:close")],
    ])
    await _admin_edit_or_answer(cb, "\n".join(lines), kb)
    await cb.answer()


@router.callback_query(F.data == "admin:users:roles")
async def admin_users_roles(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    rows = _admin_users_rows(30)
    kb_rows = []
    for u in rows[:25]:
        name = u.get("telegram_username") or u.get("country_name") or u.get("faction_name") or f"id{u['id']}"
        kb_rows.append([InlineKeyboardButton(
            text=f"🎭 {name} — {u.get('role') or 'player'}",
            callback_data=f"admin:users:role:{u['id']}",
        )])
    kb_rows.append([InlineKeyboardButton(text="⬅️ К разделу", callback_data="admin:sec:users")])
    await _admin_edit_or_answer(
        cb,
        "<b>🎭 Роли пользователей</b>\nНажмите на пользователя, чтобы сменить роль по кругу: player → war_curator → moderator → supreme_admin.",
        InlineKeyboardMarkup(inline_keyboard=kb_rows),
    )
    await cb.answer()


@router.callback_query(F.data.startswith("admin:users:role:"))
async def admin_users_role_cycle(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    try:
        uid = int(cb.data.rsplit(":", 1)[1])
    except (TypeError, ValueError):
        await cb.answer("Некорректный id")
        return
    from core.roles import normalize_role
    cycle = ["player", "war_curator", "moderator", "supreme_admin"]
    conn = _connect()
    try:
        row = conn.execute("SELECT id, telegram_id, role FROM users WHERE id = ?", (uid,)).fetchone()
        if not row:
            conn.close()
            await cb.answer("Пользователь не найден", show_alert=True)
            return
        old_role = normalize_role(row["role"])
        new_role = cycle[(cycle.index(old_role) + 1) % len(cycle)] if old_role in cycle else "war_curator"
        conn.execute("UPDATE users SET role = ? WHERE id = ?", (new_role, uid))
        _admin_log_change(conn, "user", str(row["telegram_id"] or uid), "role", old_role, new_role, "admin_role_set", cb.from_user.id)
        conn.commit()
    finally:
        conn.close()
    await cb.answer(f"Роль: {old_role} → {new_role}")
    await admin_users_roles(cb)


@router.callback_query(F.data == "admin:users:ban")
async def admin_users_ban_list(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    rows = _admin_users_rows(30)
    kb_rows = []
    for u in rows[:25]:
        name = u.get("telegram_username") or u.get("country_name") or f"id{u['id']}"
        state = "✅ активен" if u.get("is_confirmed") else "🚫 забанен"
        kb_rows.append([InlineKeyboardButton(
            text=f"{state}: {name}",
            callback_data=f"admin:users:ban:{u['id']}",
        )])
    kb_rows.append([InlineKeyboardButton(text="⬅️ К разделу", callback_data="admin:sec:users")])
    await _admin_edit_or_answer(
        cb,
        "<b>🚫 Бан / разбан</b>\nНажмите на пользователя, чтобы переключить доступ (is_confirmed).",
        InlineKeyboardMarkup(inline_keyboard=kb_rows),
    )
    await cb.answer()


@router.callback_query(F.data.startswith("admin:users:ban:"))
async def admin_users_ban_toggle(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    try:
        uid = int(cb.data.rsplit(":", 1)[1])
    except (TypeError, ValueError):
        await cb.answer("Некорректный id")
        return
    conn = _connect()
    try:
        row = conn.execute("SELECT id, telegram_id, is_confirmed FROM users WHERE id = ?", (uid,)).fetchone()
        if not row:
            conn.close()
            await cb.answer("Пользователь не найден", show_alert=True)
            return
        new_val = 0 if int(row["is_confirmed"] or 0) else 1
        conn.execute("UPDATE users SET is_confirmed = ? WHERE id = ?", (new_val, uid))
        _admin_log_change(conn, "user", str(row["telegram_id"] or uid), "is_confirmed", row["is_confirmed"], new_val, "admin_user_ban", cb.from_user.id)
        conn.commit()
    finally:
        conn.close()
    await cb.answer("Пользователь разбанен" if new_val else "Пользователь забанен")
    await admin_users_ban_list(cb)


# --- Исследования ---

def _admin_research_rows() -> list[dict]:
    """Страны с активными исследованиями (research_json)."""
    from core.research import normalize_state
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, name, budget, research_json FROM countries WHERE COALESCE(research_json, '') NOT IN ('', '{}', 'null')"
        ).fetchall()
    finally:
        conn.close()
    result = []
    for r in rows:
        d = dict(r)
        try:
            state = normalize_state(d.get("research_json"))
        except Exception:  # noqa: BLE001
            continue
        active = [a for a in (state.get("active") or []) if isinstance(a, dict) and a.get("tech_id")]
        if active:
            result.append({"id": d["id"], "name": d["name"], "budget": d.get("budget") or 0, "active": active})
    return result


@router.callback_query(F.data == "admin:research:active")
async def admin_research_active(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    from html import escape as hesc
    data = _admin_research_rows()
    lines = ["<b>⏳ Активные исследования</b>", ""]
    if not data:
        lines.append("Активных исследований нет.")
    for c in data[:30]:
        for a in c["active"]:
            lines.append(
                f"• <b>{hesc(str(c['name']))}</b>: {hesc(str(a.get('name') or a.get('tech_id')))} "
                f"(id: {hesc(str(a.get('tech_id')))}, стоимость: {a.get('cost', '—')}, до: {hesc(str(a.get('ends_at') or '—'))[:16]})"
            )
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="⬅️ К разделу", callback_data="admin:sec:research"),
        InlineKeyboardButton(text="❌ Закрыть", callback_data="admin:close"),
    ]])
    await _admin_edit_or_answer(cb, "\n".join(lines), kb)
    await cb.answer()


@router.callback_query(F.data == "admin:research:finish")
async def admin_research_finish_list(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    data = _admin_research_rows()
    kb_rows = []
    for c in data[:15]:
        for a in c["active"][:2]:
            tech_id = str(a.get("tech_id"))
            title = f"{c['name']}: {a.get('name') or tech_id}"
            kb_rows.append([
                InlineKeyboardButton(text=f"⏩ {title} (без денег)", callback_data=f"admin:res:fin:{c['id']}:{tech_id}:0"),
                InlineKeyboardButton(text="⏩ +списать", callback_data=f"admin:res:fin:{c['id']}:{tech_id}:1"),
            ])
    kb_rows.append([InlineKeyboardButton(text="⬅️ К разделу", callback_data="admin:sec:research")])
    text = "<b>⏩ Завершить сейчас</b>\nВыберите исследование. «Без денег» — стоимость не списывается; «+списать» — списать стоимость с бюджета страны."
    if not data:
        text = "<b>⏩ Завершить сейчас</b>\nАктивных исследований нет."
    await _admin_edit_or_answer(cb, text, InlineKeyboardMarkup(inline_keyboard=kb_rows))
    await cb.answer()


@router.callback_query(F.data.startswith("admin:res:fin:"))
async def admin_research_finish_do(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    try:
        _, _, _, cid_s, tech_id, pay_s = cb.data.split(":", 5)
        cid = int(cid_s)
        deduct = pay_s == "1"
    except (TypeError, ValueError):
        await cb.answer("Некорректные данные")
        return
    conn = _connect()
    try:
        row = conn.execute("SELECT name FROM countries WHERE id = ?", (cid,)).fetchone()
    finally:
        conn.close()
    if not row:
        await cb.answer("Страна не найдена", show_alert=True)
        await admin_research_finish_list(cb)
        return
    country_name = row["name"]
    try:
        from api.research_service import complete_research_admin
        ok, msg, _data = complete_research_admin(
            country_name, tech_id, deduct_cost=deduct, actor_id=cb.from_user.id
        )
    except Exception as exc:  # noqa: BLE001
        ok, msg = False, f"Ошибка: {exc}"
    await _admin_edit_or_answer(
        cb,
        ("✅ " if ok else "❌ ") + str(msg),
        InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="⬅️ К завершению", callback_data="admin:research:finish"),
            InlineKeyboardButton(text="❌ Закрыть", callback_data="admin:close"),
        ]]),
    )
    await cb.answer("Готово" if ok else "Ошибка")


@router.callback_query(F.data == "admin:research:tree")
async def admin_research_tree(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    from html import escape as hesc
    try:
        from core.research import get_catalog
        catalog = get_catalog()
        branches = catalog.get("branches") or []
        nodes = catalog.get("nodes") or {}
        node_list = list(nodes.values()) if isinstance(nodes, dict) else list(nodes)
        counts: dict[str, int] = {}
        for n in node_list:
            if isinstance(n, dict):
                b = str(n.get("branch") or "other")
                counts[b] = counts.get(b, 0) + 1
        lines = [f"<b>🌳 Дерево исследований</b>\nВсего технологий: {len(node_list)}", ""]
        for b in branches:
            if isinstance(b, dict):
                bid = str(b.get("id") or "")
                lines.append(f"{b.get('icon') or '•'} <b>{hesc(str(b.get('name') or bid))}</b> — {counts.get(bid, 0)} техн.")
        if not branches:
            lines.append("Справочник исследований пуст или недоступен.")
    except Exception as exc:  # noqa: BLE001
        lines = [f"❌ Не удалось загрузить дерево: {hesc(str(exc))}"]
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔒 Секретные", callback_data="admin:research:secret"),
        InlineKeyboardButton(text="⬅️ К разделу", callback_data="admin:sec:research"),
    ]])
    await _admin_edit_or_answer(cb, "\n".join(lines), kb)
    await cb.answer()


@router.callback_query(F.data == "admin:research:secret")
async def admin_research_secret(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    from html import escape as hesc
    lines = ["<b>🔒 Секретные исследования</b>", ""]
    try:
        from core.research import get_catalog
        catalog = get_catalog()
        nodes = catalog.get("nodes") or {}
        node_list = list(nodes.values()) if isinstance(nodes, dict) else list(nodes)
        secret_nodes = [n for n in node_list if isinstance(n, dict) and (n.get("secret") or n.get("branch") == "secret")]
        for n in secret_nodes[:40]:
            lines.append(
                f"• <b>{hesc(str(n.get('name') or n.get('id')))}</b> ({hesc(str(n.get('id')))}) — "
                f"{n.get('cost', '—')} ₽, {n.get('hours', '—')} ч"
            )
        if not secret_nodes:
            lines.append("Секретных исследований нет.")
    except Exception as exc:  # noqa: BLE001
        lines = [f"❌ Не удалось загрузить секретные исследования: {hesc(str(exc))}"]
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🌳 Дерево", callback_data="admin:research:tree"),
        InlineKeyboardButton(text="⬅️ К разделу", callback_data="admin:sec:research"),
    ]])
    await _admin_edit_or_answer(cb, "\n".join(lines), kb)
    await cb.answer()


# --- Топы ---

def _admin_tops_list_text() -> tuple[str, InlineKeyboardMarkup]:
    from html import escape as hesc
    from api.db_tops import get_all_tops
    tops = get_all_tops()
    lines = ["<b>🏆 Топы</b>", ""]
    kb_rows = []
    if not tops:
        lines.append("Топов нет.")
    for t in tops[:30]:
        lines.append(
            f"• #{t.get('id')} <b>{hesc(str(t.get('name') or '?'))}</b> — поле: {hesc(str(t.get('field') or '?'))}, "
            f"порядок: {hesc(str(t.get('order_type') or 'desc'))}, тип: {hesc(str(t.get('entity_type') or 'country'))}"
        )
        kb_rows.append([InlineKeyboardButton(text=f"🗑 Удалить #{t.get('id')} {t.get('name')}", callback_data=f"admin:tops:del:{t.get('id')}")])
    kb_rows.append([
        InlineKeyboardButton(text="➕ Создать", callback_data="admin:tops:create"),
        InlineKeyboardButton(text="✏️ Редактировать", callback_data="admin:tops:edit"),
    ])
    kb_rows.append([InlineKeyboardButton(text="⬅️ К разделу", callback_data="admin:sec:tops")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb_rows)


@router.callback_query(F.data == "admin:tops:list")
async def admin_tops_list(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    text, kb = _admin_tops_list_text()
    await _admin_edit_or_answer(cb, text, kb)
    await cb.answer()


@router.callback_query(F.data == "admin:tops:delete")
async def admin_tops_delete_list(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    text, kb = _admin_tops_list_text()
    await _admin_edit_or_answer(cb, text + "\n\nНажмите 🗑 для удаления топа.", kb)
    await cb.answer()


@router.callback_query(F.data.startswith("admin:tops:del:"))
async def admin_tops_delete_do(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    try:
        top_id = int(cb.data.rsplit(":", 1)[1])
    except (TypeError, ValueError):
        await cb.answer("Некорректный id")
        return
    from api.db_tops import delete_top
    ok, msg = delete_top(top_id)
    text, kb = _admin_tops_list_text()
    await _admin_edit_or_answer(cb, ("✅ " if ok else "❌ ") + str(msg) + "\n\n" + text, kb)
    await cb.answer("Готово" if ok else "Ошибка")


@router.callback_query(F.data == "admin:tops:create")
async def admin_tops_create_start(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    await state.set_state(AdminTopStates.create)
    await _admin_edit_or_answer(
        cb,
        "<b>➕ Создать топ</b>\nПришлите одной строкой:\n"
        "<code>Название | поле | порядок | тип</code>\n"
        "Например: <code>Топ по населению | population | desc | country</code>\n"
        "Тип: country или faction; порядок: desc или asc.\n"
        "Доступные поля: population, budget, army_infantry, territory, stability, happiness, strength, reputation.\n"
        "Для отмены: /cancel",
        InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ К топам", callback_data="admin:sec:tops")]]),
    )
    await cb.answer()


@router.callback_query(F.data == "admin:tops:edit")
async def admin_tops_edit_list(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    from api.db_tops import get_all_tops
    tops = get_all_tops()
    kb_rows = [
        [InlineKeyboardButton(
            text=f"✏️ #{t.get('id')} {t.get('name')} ({t.get('field')})",
            callback_data=f"admin:tops:edit:{t.get('id')}",
        )]
        for t in tops[:30]
    ]
    kb_rows.append([InlineKeyboardButton(text="⬅️ К разделу", callback_data="admin:sec:tops")])
    text = "<b>✏️ Редактировать топ</b>\nВыберите топ:" if tops else "<b>✏️ Редактировать топ</b>\nТопов нет."
    await _admin_edit_or_answer(cb, text, InlineKeyboardMarkup(inline_keyboard=kb_rows))
    await cb.answer()


@router.callback_query(F.data.startswith("admin:tops:edit:"))
async def admin_tops_edit_start(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    try:
        top_id = int(cb.data.rsplit(":", 1)[1])
    except (TypeError, ValueError):
        await cb.answer("Некорректный id")
        return
    await state.set_state(AdminTopStates.edit)
    await state.update_data(top_id=top_id)
    await _admin_edit_or_answer(
        cb,
        f"<b>✏️ Редактировать топ #{top_id}</b>\nПришлите новой строкой:\n"
        "<code>Название | поле | порядок | тип</code>\n"
        "Чтобы оставить значение без изменений — поставьте <code>-</code>.\n"
        "Для отмены: /cancel",
        InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ К топам", callback_data="admin:sec:tops")]]),
    )
    await cb.answer()


def _parse_top_input(text: str) -> tuple[str, str, str, str]:
    parts = [p.strip() for p in str(text or "").split("|")]
    while len(parts) < 4:
        parts.append("-")
    return parts[0], parts[1], parts[2], parts[3]


@router.message(AdminTopStates.create)
async def admin_tops_create_input(message: Message, state: FSMContext) -> None:
    if message.from_user.id != ADMIN_ID:
        return
    if (message.text or "").strip() == "/cancel":
        await state.clear()
        await message.answer("❌ Отменено.", reply_markup=ADMIN_KEYBOARD)
        return
    from api.db_tops import allowed_top_fields, create_top
    name, field, order_type, entity_type = _parse_top_input(message.text or "")
    entity = "faction" if entity_type.lower() in ("faction", "factions", "группировка") else "country"
    order_type = "asc" if order_type.lower() == "asc" else "desc"
    if not name or name == "-" or not field or field == "-":
        await message.answer("❌ Нужны название и поле. Пример: Топ по населению | population | desc | country")
        return
    ok, msg = create_top(name, field, order_type, entity_type=entity)
    await state.clear()
    if ok:
        await message.answer(
            f"✅ Топ создан: {name} (id={msg}).\nДоступные поля: {', '.join(allowed_top_fields(entity))}",
            reply_markup=ADMIN_KEYBOARD,
        )
    else:
        await message.answer(f"❌ {msg}\nДоступные поля: {', '.join(allowed_top_fields(entity))}", reply_markup=ADMIN_KEYBOARD)


@router.message(AdminTopStates.edit)
async def admin_tops_edit_input(message: Message, state: FSMContext) -> None:
    if message.from_user.id != ADMIN_ID:
        return
    if (message.text or "").strip() == "/cancel":
        await state.clear()
        await message.answer("❌ Отменено.", reply_markup=ADMIN_KEYBOARD)
        return
    from api.db_tops import edit_top, get_all_tops
    data = await state.get_data()
    top_id = int(data.get("top_id") or 0)
    name, field, order_type, entity_type = _parse_top_input(message.text or "")
    current = next((t for t in get_all_tops() if int(t.get("id") or 0) == top_id), None)
    if not current:
        await state.clear()
        await message.answer("❌ Топ не найден.", reply_markup=ADMIN_KEYBOARD)
        return
    body: dict = {}
    if name and name != "-":
        body["name"] = name
    if field and field != "-":
        body["field"] = field
    if order_type and order_type != "-":
        body["order_type"] = "asc" if order_type.lower() == "asc" else "desc"
    if entity_type and entity_type != "-":
        body["entity_type"] = "faction" if entity_type.lower() in ("faction", "factions", "группировка") else "country"
    ok, msg = edit_top(top_id, body) if body else (False, "Нет полей для обновления")
    await state.clear()
    await message.answer(("✅ " if ok else "❌ ") + str(msg), reply_markup=ADMIN_KEYBOARD)


# --- Логи ---

@router.callback_query(F.data.startswith("admin:logs:"))
async def admin_logs_view(cb: CallbackQuery) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    from html import escape as hesc
    log_type = cb.data.rsplit(":", 1)[1].strip().lower()
    if log_type == "changes":
        sql = (
            "SELECT country_name AS who, content AS body, reason AS tag, created_at FROM changes_log "
            "ORDER BY id DESC LIMIT 20"
        )
        title = "📝 Changes"
    elif log_type == "security":
        sql = (
            "SELECT COALESCE(username, user_id) AS who, content AS body, reason AS tag, created_at FROM security_log "
            "ORDER BY id DESC LIMIT 20"
        )
        title = "🔐 Security"
    else:
        log_type = "error"
        sql = (
            "SELECT context AS who, message AS body, context AS tag, created_at FROM error_log "
            "ORDER BY id DESC LIMIT 20"
        )
        title = "💥 Errors"
    conn = _connect()
    try:
        try:
            rows = conn.execute(sql).fetchall()
        except Exception as exc:  # noqa: BLE001
            rows = []
            err_text = str(exc)
        else:
            err_text = ""
    finally:
        conn.close()
    lines = [f"<b>🧾 Логи: {title}</b>", ""]
    if err_text:
        lines.append(f"❌ Не удалось прочитать лог: {hesc(err_text)}")
    elif not rows:
        lines.append("Записей нет.")
    for r in rows:
        d = dict(r)
        lines.append(
            f"• [{hesc(str(d.get('created_at') or '')[:16])}] <b>{hesc(str(d.get('tag') or ''))}</b> "
            f"{hesc(str(d.get('who') or ''))}: {hesc(str(d.get('body') or '')[:180])}"
        )
    text = "\n".join(lines)
    if len(text) > 3800:
        text = text[:3800] + "\n…"
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔐 Security", callback_data="admin:logs:security"),
        InlineKeyboardButton(text="💥 Errors", callback_data="admin:logs:error"),
        InlineKeyboardButton(text="📝 Changes", callback_data="admin:logs:changes"),
    ], [InlineKeyboardButton(text="⬅️ К разделу", callback_data="admin:sec:logs")]])
    await _admin_edit_or_answer(cb, text, kb)
    await cb.answer()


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
                f"other {stats.get('other_skipped', 0)}, отложено {stats.get('deferred', 0)}, "
                f"ошибок {stats.get('errors', 0)}..."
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
            if stats.get("deferred"):
                text += f"\n⚠️ Отложено (LLM недоступен): {stats.get('deferred', 0)}"
            if stats.get("llm_error"):
                text += f"\nПричина: {stats.get('llm_error')}"
            elif not stats.get("checked"):
                text += "\n⚠️ Новости не проверены: нет активных стран в БД или обработка недоступна."
        if status_msg is not None:
            try:
                await status_msg.edit_text(text, parse_mode=ParseMode.HTML)
            except Exception:  # noqa: BLE001
                await cb.message.answer(text, parse_mode=ParseMode.HTML)
        else:
            await cb.message.answer(text, parse_mode=ParseMode.HTML)
    except Exception as e:  # noqa: BLE001
        log.exception("Ошибка проверки всех новостей: %s", e)
        err_text = f"❌ Ошибка проверки новостей: {type(e).__name__}: {e}"
        if status_msg is not None:
            try:
                await status_msg.edit_text(err_text[:4000])
            except Exception:  # noqa: BLE001
                pass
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
    # Block 2: список группировок по умолчанию НЕ показываем —
    # только по явному запросу (кнопка «Группировки на территории»).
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
        f"🔥 Поддержка войны: {float(safe_get(country, 'war_support', 0) or 0):.1f}%\n\n"
        f"<b>📝 Итоги:</b> {html_escape(str(summary))}"
    )


async def _build_country_factions_text(country: dict) -> str:
    """Block 2: «Группировки на территории» — только по явному запросу."""
    from html import escape as html_escape
    name = str(safe_get(country, "name", "?") or "?")
    try:
        factions = get_factions_for_country(name)
    except Exception:  # noqa: BLE001
        factions = []
    lines = [f"<b>🛡 Группировки на территории: {html_escape(name)}</b>", ""]
    if not factions:
        lines.append("Группировок на территории нет.")
    for f in factions[:20]:
        fname = html_escape(str(f.get("name") or "?"))
        commander = html_escape(str(f.get("commander") or "—"))
        strength = int(f.get("strength") or 0)
        base = html_escape(str(f.get("base_country") or f.get("base") or "—"))
        status = html_escape(str(f.get("status") or "—"))
        lines.append(f"• <b>{fname}</b> — командир: {commander}, численность: {strength}, база: {base}, статус: {status}")
    return "\n".join(lines)


def _analysis_country_keyboard(country_id: int, show_my: bool = True) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="🛡 Группировки на территории", callback_data=f"analysis:factions:{country_id}")],
        [InlineKeyboardButton(text="⬅️ К списку стран", callback_data="analysis:page:0")],
    ]
    if show_my:
        rows.append([InlineKeyboardButton(text="🏴 Моя страна", callback_data="analysis:my")])
    rows.append([InlineKeyboardButton(text="❌ Закрыть", callback_data="analysis:close")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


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
        kb = _analysis_country_keyboard(int(safe_get(country, "id", 0) or 0))
        try:
            await cb.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
        except Exception:
            await cb.message.answer(text, reply_markup=kb, parse_mode=ParseMode.HTML)
        await cb.answer()
        return
    if data.startswith("analysis:factions:"):
        try:
            cid = int(data.split(":")[2])
        except (ValueError, IndexError):
            await cb.answer("❌ Неверный выбор.", show_alert=True)
            return
        country = get_country_by_id(cid)
        if not country:
            await cb.answer("❌ Страна не найдена.", show_alert=True)
            return
        text = await _build_country_factions_text(country)
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Назад к стране", callback_data=f"analysis:view:{cid}")],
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
        kb = _analysis_country_keyboard(cid)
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
