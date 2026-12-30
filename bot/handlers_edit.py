"""
FSM редактирования статистики и объектов страны (раздел 2),
а также редактирования полей группировок.
Админ выбирает страну → поле/тип → значение.
callback_data использует ID (число), а не имя — иначе Telegram
отвергает кириллицу (BUTTON_DATA_INVALID, лимит 64 байта).
"""
from __future__ import annotations

from typing import Any
from html import escape as html_escape

from aiogram import Router, F, Bot
from aiogram.filters import Command
from aiogram.fsm.state import StatesGroup, State
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    Message, CallbackQuery,
    InlineKeyboardMarkup, InlineKeyboardButton,
)
from aiogram.enums import ParseMode

from .config import ADMIN_ID, ALL_EDITABLE_FIELDS
from .admin_fields import (
    ALLOWED_FACTION_FIELDS,
    explain_country_field,
    explain_faction_field,
)
from .db import (
    safe_get,
    get_active_countries,
    get_country_by_id,
    get_all_factions,
    get_faction_by_id,
    update_country_field_by_id,
    update_faction_field_by_id,
    add_entity,
    remove_entity,
)

router = Router(name="warlord_edit")


class EditStates(StatesGroup):
    choose_country = State()
    choose_field = State()
    enter_value = State()
    adjust_value = State()


class AddEntityStates(StatesGroup):
    choose_country = State()
    choose_type = State()
    enter_name = State()


class RemoveEntityStates(StatesGroup):
    choose_country = State()
    choose_type = State()
    enter_name = State()


class FactionEditStates(StatesGroup):
    choose_faction = State()
    choose_field = State()
    enter_value = State()


# =====================================================================
# Клавиатуры (callback_data использует ID — число, кратко и без кириллицы)
# =====================================================================

def countries_keyboard(countries: list[dict], prefix: str) -> InlineKeyboardMarkup:
    rows = []
    for c in countries[:20]:
        cid = c["id"]
        name = safe_get(c, "name") or "?"
        rows.append([InlineKeyboardButton(text=name, callback_data=f"{prefix}:{cid}")])
    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="edit:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def factions_keyboard(factions: list[dict], prefix: str = "fs") -> InlineKeyboardMarkup:
    rows = []
    for f in factions[:20]:
        fid = f["id"]
        name = safe_get(f, "name") or "?"
        rows.append([InlineKeyboardButton(text=name, callback_data=f"{prefix}:{fid}")])
    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="edit:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


FIELD_LABELS = {
    "population": "👥 Население",
    "population_capacity": "🏘 Вместимость населения",
    "budget": "💰 Бюджет",
    "income_daily": "📈 Доход в день",
    "expenses_daily": "📉 Расход в день",
    "army_infantry": "🪖 Армия (пехота)",
    "stability": "📉 Стабильность",
    "war_support": "⭐ Поддержка войны",
    "happiness": "😊 Счастье",
    "support_gov": "🏛 Поддержка правительства",
    "tax_level": "🏛 Налоги",
    "ruler": "👑 Правитель",
    "party": "🏛 Партия",
    "ideology": "👁 Идеология",
    "color": "🎨 Цвет",
    "status": "📌 Статус",
    "flag_file_id": "🏁 Флаг (file_id/URL)",
    "settlements_json": "🏘 Населённые пункты (JSON)",
    "industry_json": "🏭 Промышленность (JSON)",
    "research_json": "🔬 Исследования (JSON)",
    "resources_json": "💎 Ресурсы (JSON)",
}

NUMERIC_FIELDS = {
    "population", "population_capacity", "budget", "income_daily",
    "expenses_daily", "army_infantry", "stability", "war_support",
    "happiness", "support_gov",
}

FIELD_KEYBOARD = InlineKeyboardMarkup(
    inline_keyboard=[
        [InlineKeyboardButton(text=FIELD_LABELS.get(f, f), callback_data=f"ef:{f}")]
        for f in ALL_EDITABLE_FIELDS
    ] + [[InlineKeyboardButton(text="❌ Отмена", callback_data="edit:cancel")]]
)

FACTION_FIELD_LABELS = {
    "strength": "👥 Численность",
    "budget": "💰 Бюджет",
    "commander": "🎖 Командир",
    "depends_on_country": "🔗 Зависимость от страны",
    "base_country": "🏠 Страна базирования",
    "relation_to_country": "🤝 Отношение к стране (ally/neutral/hostile)",
    "tasks": "🎯 Задачи",
    "reputation": "⭐ Репутация",
    "status": "📌 Статус",
    "emblem_file_id": "🏴 Эмблема (file_id/URL)",
}

FACTION_FIELD_KEYBOARD = InlineKeyboardMarkup(
    inline_keyboard=[
        [InlineKeyboardButton(text=FACTION_FIELD_LABELS.get(f, f), callback_data=f"ff:{f}")]
        for f in ALLOWED_FACTION_FIELDS
    ] + [[InlineKeyboardButton(text="⬅️ К списку группировок", callback_data="admin:edit_faction")],
         [InlineKeyboardButton(text="❌ Отмена", callback_data="edit:cancel")]]
)

ENTITY_TYPE_KEYBOARD = InlineKeyboardMarkup(
    inline_keyboard=[
        [InlineKeyboardButton(text="🏘 Населённый пункт", callback_data="et:settlement")],
        [InlineKeyboardButton(text="🏭 Промышленность", callback_data="et:industry")],
        [InlineKeyboardButton(text="🔬 Исследование", callback_data="et:research")],
        [InlineKeyboardButton(text="💎 Ресурс", callback_data="et:resource")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="edit:cancel")],
    ]
)


def adjust_keyboard(field: str, current_value: Any) -> InlineKeyboardMarkup:
    """Клавиатура с кнопками +/− для числовых полей."""
    step_small = 1
    rows = [
        [
            InlineKeyboardButton(text=f"➕ +{step_small}", callback_data=f"adj:+1:{field}"),
            InlineKeyboardButton(text=f"➖ −{step_small}", callback_data=f"adj:-1:{field}"),
        ],
        [
            InlineKeyboardButton(text="➕ +10", callback_data=f"adj:+10:{field}"),
            InlineKeyboardButton(text="➖ −10", callback_data=f"adj:-10:{field}"),
        ],
        [
            InlineKeyboardButton(text="➕ +100", callback_data=f"adj:+100:{field}"),
            InlineKeyboardButton(text="➖ −100", callback_data=f"adj:-100:{field}"),
        ],
        [
            InlineKeyboardButton(text="⌨️ Ввести вручную", callback_data=f"adj:manual:{field}"),
            InlineKeyboardButton(text="⬅️ К полям", callback_data="adj:back"),
        ],
        [
            InlineKeyboardButton(text="❌ Отмена", callback_data="edit:cancel"),
        ],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _refresh_country_card(bot: Bot | None, country_name: str) -> None:
    """Обновить карточку страны в теме карточек (если доступен бот)."""
    if bot is None:
        return
    try:
        from .news import _publish_country_card_update

        await _publish_country_card_update(bot, country_name)
    except Exception:  # noqa: BLE001
        pass


async def _refresh_faction_card(bot: Bot | None, faction_name: str) -> None:
    """Обновить карточку группировки в теме 172865 (если доступен бот)."""
    if bot is None:
        return
    try:
        from .news import _publish_faction_card_update

        await _publish_faction_card_update(bot, faction_name)
    except Exception:  # noqa: BLE001
        pass


def _bot_of(obj: Any) -> Bot | None:
    bot = getattr(obj, "bot", None)
    if bot is not None:
        return bot
    msg = getattr(obj, "message", None)
    return getattr(msg, "bot", None)


def _current_value_text(value: Any) -> str:
    if value is None or value == "":
        return "—"
    text = str(value)
    return html_escape(text if len(text) <= 300 else text[:300] + "…")


# =====================================================================
# Редактирование статистики страны (раздел 2.2)
# =====================================================================

@router.message(Command("editstat"))
@router.callback_query(F.data == "admin:edit_stat")
async def edit_start(event, state: FSMContext) -> None:
    """Начать редактирование: выбрать страну."""
    from aiogram.types import CallbackQuery as CBType

    user_id = event.from_user.id if hasattr(event, "from_user") else event.message.from_user.id
    if user_id != ADMIN_ID:
        if isinstance(event, CBType):
            await event.answer("❌ Только для админа.", show_alert=True)
        else:
            await event.answer("❌ Только для администратора.")
        return

    countries = get_active_countries()
    if not countries:
        text = "❌ Активных стран не найдено."
        if isinstance(event, CBType):
            await event.message.edit_text(text)
        else:
            await event.answer(text)
        await state.clear()
        return

    text = "<b>✏️ Редактирование статистики</b>\nВыберите страну:"
    kb = countries_keyboard(countries, "ec")

    if isinstance(event, CBType):
        await event.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    else:
        await event.answer(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    await state.set_state(EditStates.choose_country)
    if isinstance(event, CBType):
        await event.answer()


@router.callback_query(EditStates.choose_country, F.data.startswith("ec:"))
async def edit_choose_country(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    cid = int(cb.data.split(":", 1)[1])
    await state.update_data(country_id=cid)
    country = get_country_by_id(cid)
    if not country:
        await cb.message.edit_text("❌ Страна не найдена.")
        await cb.answer()
        return
    await cb.message.edit_text(
        f"<b>✏️ Страна: {html_escape(str(country['name']))}</b>\nВыберите поле для изменения:",
        reply_markup=FIELD_KEYBOARD,
        parse_mode=ParseMode.HTML,
    )
    await state.set_state(EditStates.choose_field)
    await cb.answer()


@router.callback_query(EditStates.choose_field, F.data.startswith("ef:"))
async def edit_choose_field(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    field = cb.data.split(":", 1)[1]
    await state.update_data(field=field)
    label = FIELD_LABELS.get(field, field)
    data = await state.get_data()
    cid = safe_get(data, "country_id", 0)
    country = get_country_by_id(cid)
    current = safe_get(country, field, None) if country else None
    explain = explain_country_field(country or {}, field)

    if field in NUMERIC_FIELDS:
        current_num = current if current is not None else 0
        await cb.message.edit_text(
            f"<b>✏️ {label}</b>\n"
            f"Текущее значение: <b>{_current_value_text(current)}</b>\n\n"
            f"<i>Почему так:</i> {html_escape(explain)}\n\n"
            f"Выберите изменение (или введите вручную):",
            reply_markup=adjust_keyboard(field, current_num),
            parse_mode=ParseMode.HTML,
        )
        await state.set_state(EditStates.adjust_value)
    else:
        await cb.message.edit_text(
            f"<b>✏️ {label}</b>\n"
            f"Текущее значение: <b>{_current_value_text(current)}</b>\n\n"
            f"<i>Почему так:</i> {html_escape(explain)}\n\n"
            f"Введите новое значение:",
            parse_mode=ParseMode.HTML,
        )
        await state.set_state(EditStates.enter_value)
    await cb.answer()


@router.callback_query(EditStates.adjust_value, F.data.startswith("adj:"))
async def edit_adjust_value(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    parts = cb.data.split(":")
    action = parts[1]

    data = await state.get_data()
    cid = data["country_id"]
    country = get_country_by_id(cid)
    if not country:
        await cb.message.edit_text("❌ Страна не найдена.")
        await state.clear()
        await cb.answer()
        return

    if action == "back":
        await cb.message.edit_text(
            f"<b>✏️ Страна: {html_escape(str(country['name']))}</b>\nВыберите поле для изменения:",
            reply_markup=FIELD_KEYBOARD,
            parse_mode=ParseMode.HTML,
        )
        await state.set_state(EditStates.choose_field)
        await cb.answer()
        return

    field = parts[2]
    label = FIELD_LABELS.get(field, field)
    explain = explain_country_field(country, field)

    if action == "manual":
        await state.update_data(field=field)
        await cb.message.edit_text(
            f"<b>✏️ {label}</b>\nТекущее значение: {_current_value_text(safe_get(country, field))}\n\n"
            f"<i>Почему так:</i> {html_escape(explain)}\n\n"
            f"Введите новое значение:",
            parse_mode=ParseMode.HTML,
        )
        await state.set_state(EditStates.enter_value)
        await cb.answer()
        return

    delta = int(action)
    current = safe_get(country, field, 0)
    try:
        current_num = float(current)
    except (ValueError, TypeError):
        current_num = 0.0
    if field in ("population", "population_capacity", "army_infantry"):
        current_num = int(current_num)
    new_value = current_num + delta
    if isinstance(new_value, float) and new_value.is_integer():
        new_value = int(new_value)

    ok, msg = update_country_field_by_id(cid, field, new_value, admin_id=cb.from_user.id)
    await state.update_data(field=field)
    await state.set_state(EditStates.adjust_value)

    if ok:
        await _refresh_country_card(_bot_of(cb), str(country.get("name") or ""))
        updated_country = get_country_by_id(cid) or country
        await cb.message.edit_text(
            f"<b>{label}</b>\nБыло: {_current_value_text(current)}\n"
            f"Стало: <b>{_current_value_text(new_value)}</b>\n"
            f"{html_escape(msg)}\n\n"
            f"<i>Почему так:</i> {html_escape(explain_country_field(updated_country, field))}\n\n"
            f"Можно продолжить изменять или выбрать другое поле:",
            reply_markup=adjust_keyboard(field, new_value),
            parse_mode=ParseMode.HTML,
        )
    else:
        await cb.message.edit_text(
            f"❌ {html_escape(msg)}\n\n<b>{label}</b>\n"
            f"Текущее значение: {_current_value_text(current)}\n"
            f"<i>Почему так:</i> {html_escape(explain)}\n\n"
            f"Выберите изменение:",
            reply_markup=adjust_keyboard(field, current),
            parse_mode=ParseMode.HTML,
        )
    await cb.answer(f"{'+' if delta > 0 else ''}{delta} → {new_value}" if ok else "Ошибка")


@router.message(EditStates.enter_value)
async def edit_enter_value(message: Message, state: FSMContext) -> None:
    if message.from_user.id != ADMIN_ID:
        return
    data = await state.get_data()
    cid = data["country_id"]
    field = data["field"]
    value = (message.text or "").strip()
    label = FIELD_LABELS.get(field, field)

    ok, msg = update_country_field_by_id(cid, field, value, admin_id=message.from_user.id)
    if not ok:
        country = get_country_by_id(cid)
        explain = explain_country_field(country or {}, field)
        await message.answer(
            f"❌ {html_escape(msg)}\n\n<i>Почему так:</i> {html_escape(explain)}\n"
            f"Введите значение ещё раз:",
            parse_mode=ParseMode.HTML,
        )
        return

    country = get_country_by_id(cid)
    if country:
        await _refresh_country_card(message.bot, str(country.get("name") or ""))
    explain = explain_country_field(country or {}, field)

    if field in NUMERIC_FIELDS:
        await state.set_state(EditStates.adjust_value)
        await state.update_data(field=field)
        await message.answer(
            f"✅ <b>{label}</b>: <b>{html_escape(value)}</b>\n{html_escape(msg)}\n\n"
            f"<i>Почему так:</i> {html_escape(explain)}\n\nВыберите изменение:",
            reply_markup=adjust_keyboard(field, value),
            parse_mode=ParseMode.HTML,
        )
    else:
        await state.set_state(EditStates.choose_field)
        await state.update_data(field=field)
        await message.answer(
            f"✅ <b>{label}</b>: <b>{html_escape(value)}</b>\n{html_escape(msg)}\n\n"
            f"<i>Почему так:</i> {html_escape(explain)}\n\n"
            f"Выберите поле для изменения:",
            reply_markup=FIELD_KEYBOARD,
            parse_mode=ParseMode.HTML,
        )


@router.callback_query(F.data == "edit:cancel")
async def edit_cancel(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await cb.message.edit_text("❌ Редактирование отменено.")
    await cb.answer()


# =====================================================================
# Редактирование группировок (любое поле)
# =====================================================================

@router.callback_query(F.data == "admin:edit_faction")
async def edit_faction_start(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    factions = get_all_factions()
    if not factions:
        await cb.message.edit_text("❌ Группировок не найдено.")
        await cb.answer()
        return
    await cb.message.edit_text(
        "<b>🏛 Редактирование группировки</b>\nВыберите группировку:",
        reply_markup=factions_keyboard(factions),
        parse_mode=ParseMode.HTML,
    )
    await state.set_state(FactionEditStates.choose_faction)
    await cb.answer()


@router.callback_query(FactionEditStates.choose_faction, F.data.startswith("fs:"))
async def edit_faction_choose(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    fid = int(cb.data.split(":", 1)[1])
    faction = get_faction_by_id(fid)
    if not faction:
        await cb.message.edit_text("❌ Группировка не найдена.")
        await cb.answer()
        return
    await state.update_data(faction_id=fid)
    await cb.message.edit_text(
        f"<b>🏛 Группировка: {html_escape(str(faction['name']))}</b>\n"
        f"Выберите поле для изменения:",
        reply_markup=FACTION_FIELD_KEYBOARD,
        parse_mode=ParseMode.HTML,
    )
    await state.set_state(FactionEditStates.choose_field)
    await cb.answer()


@router.callback_query(FactionEditStates.choose_field, F.data.startswith("ff:"))
async def edit_faction_choose_field(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    field = cb.data.split(":", 1)[1]
    data = await state.get_data()
    fid = safe_get(data, "faction_id", 0)
    faction = get_faction_by_id(fid)
    if not faction:
        await cb.message.edit_text("❌ Группировка не найдена.")
        await cb.answer()
        return
    await state.update_data(field=field)
    label = FACTION_FIELD_LABELS.get(field, field)
    current = safe_get(faction, field, None)
    explain = explain_faction_field(faction, field)
    await cb.message.edit_text(
        f"<b>✏️ {label}</b>\n"
        f"Текущее значение: <b>{_current_value_text(current)}</b>\n\n"
        f"<i>Почему так:</i> {html_escape(explain)}\n\n"
        f"Введите новое значение:",
        parse_mode=ParseMode.HTML,
    )
    await state.set_state(FactionEditStates.enter_value)
    await cb.answer()


@router.message(FactionEditStates.enter_value)
async def edit_faction_enter_value(message: Message, state: FSMContext) -> None:
    if message.from_user.id != ADMIN_ID:
        return
    data = await state.get_data()
    fid = data["faction_id"]
    field = data["field"]
    value = (message.text or "").strip()
    label = FACTION_FIELD_LABELS.get(field, field)

    ok, msg = update_faction_field_by_id(fid, field, value, admin_id=message.from_user.id)
    if not ok:
        faction = get_faction_by_id(fid)
        explain = explain_faction_field(faction or {}, field)
        await message.answer(
            f"❌ {html_escape(msg)}\n\n<i>Почему так:</i> {html_escape(explain)}\n"
            f"Введите значение ещё раз:",
            parse_mode=ParseMode.HTML,
        )
        return

    faction = get_faction_by_id(fid)
    if faction:
        await _refresh_faction_card(message.bot, str(faction.get("name") or ""))
    explain = explain_faction_field(faction or {}, field)
    await state.set_state(FactionEditStates.choose_field)
    await message.answer(
        f"✅ <b>{label}</b>: <b>{html_escape(value)}</b>\n{html_escape(msg)}\n\n"
        f"<i>Почему так:</i> {html_escape(explain)}\n\n"
        f"Выберите поле для изменения:",
        reply_markup=FACTION_FIELD_KEYBOARD,
        parse_mode=ParseMode.HTML,
    )


# =====================================================================
# Добавить объект (раздел 2.3)
# =====================================================================

@router.callback_query(F.data == "admin:add_entity")
async def add_entity_start(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    countries = get_active_countries()
    if not countries:
        await cb.message.edit_text("❌ Активных стран не найдено.")
        await cb.answer()
        return
    await cb.message.edit_text(
        "<b>➕ Добавить объект</b>\nВыберите страну:",
        reply_markup=countries_keyboard(countries, "ac"),
        parse_mode=ParseMode.HTML,
    )
    await state.set_state(AddEntityStates.choose_country)
    await cb.answer()


@router.callback_query(AddEntityStates.choose_country, F.data.startswith("ac:"))
async def add_entity_choose_country(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    cid = int(cb.data.split(":", 1)[1])
    await state.update_data(country_id=cid)
    country = get_country_by_id(cid)
    if not country:
        await cb.message.edit_text("❌ Страна не найдена.")
        await cb.answer()
        return
    await cb.message.edit_text(
        f"<b>➕ Страна: {html_escape(str(country['name']))}</b>\nВыберите тип объекта:",
        reply_markup=ENTITY_TYPE_KEYBOARD,
        parse_mode=ParseMode.HTML,
    )
    await state.set_state(AddEntityStates.choose_type)
    await cb.answer()


@router.callback_query(AddEntityStates.choose_type, F.data.startswith("et:"))
async def add_entity_choose_type(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    entity_type = cb.data.split(":", 1)[1]
    await state.update_data(entity_type=entity_type)
    hint = (
        "Для населённого пункта можно указать тип: «столица Москва», «город Тула», "
        "«пгт Северный», «посёлок Лесной», «село Речное», «деревня Малая». "
        "Без типа — посёлок."
        if entity_type == "settlement"
        else "Введите название объекта:"
    )
    await cb.message.edit_text(
        f"<b>➕ Тип: {html_escape(entity_type)}</b>\n{hint}",
        parse_mode=ParseMode.HTML,
    )
    await state.set_state(AddEntityStates.enter_name)
    await cb.answer()


@router.message(AddEntityStates.enter_name)
async def add_entity_enter_name(message: Message, state: FSMContext) -> None:
    if message.from_user.id != ADMIN_ID:
        return
    data = await state.get_data()
    cid = data["country_id"]
    entity_type = data["entity_type"]
    entity_name = (message.text or "").strip()

    country = get_country_by_id(cid)
    if not country:
        await state.clear()
        await message.answer("❌ Страна не найдена.")
        return
    ok, msg = add_entity(str(country["name"]), entity_type, entity_name, admin_id=message.from_user.id)
    await state.clear()
    if ok:
        await _refresh_country_card(message.bot, str(country["name"]))
    await message.answer(f"{'✅' if ok else '❌'} {html_escape(msg)}", parse_mode=ParseMode.HTML)


# =====================================================================
# Удалить объект (раздел 2.4)
# =====================================================================

@router.callback_query(F.data == "admin:remove_entity")
async def remove_entity_start(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    countries = get_active_countries()
    if not countries:
        await cb.message.edit_text("❌ Активных стран не найдено.")
        await cb.answer()
        return
    await cb.message.edit_text(
        "<b>➖ Удалить объект</b>\nВыберите страну:",
        reply_markup=countries_keyboard(countries, "rc"),
        parse_mode=ParseMode.HTML,
    )
    await state.set_state(RemoveEntityStates.choose_country)
    await cb.answer()


@router.callback_query(RemoveEntityStates.choose_country, F.data.startswith("rc:"))
async def remove_entity_choose_country(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    cid = int(cb.data.split(":", 1)[1])
    await state.update_data(country_id=cid)
    country = get_country_by_id(cid)
    if not country:
        await cb.message.edit_text("❌ Страна не найдена.")
        await cb.answer()
        return
    await cb.message.edit_text(
        f"<b>➖ Страна: {html_escape(str(country['name']))}</b>\nВыберите тип объекта:",
        reply_markup=ENTITY_TYPE_KEYBOARD,
        parse_mode=ParseMode.HTML,
    )
    await state.set_state(RemoveEntityStates.choose_type)
    await cb.answer()


@router.callback_query(RemoveEntityStates.choose_type, F.data.startswith("et:"))
async def remove_entity_choose_type(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    entity_type = cb.data.split(":", 1)[1]
    await state.update_data(entity_type=entity_type)
    await cb.message.edit_text(
        f"<b>➖ Тип: {html_escape(entity_type)}</b>\nВведите название объекта для удаления:",
        parse_mode=ParseMode.HTML,
    )
    await state.set_state(RemoveEntityStates.enter_name)
    await cb.answer()


@router.message(RemoveEntityStates.enter_name)
async def remove_entity_enter_name(message: Message, state: FSMContext) -> None:
    if message.from_user.id != ADMIN_ID:
        return
    data = await state.get_data()
    cid = data["country_id"]
    entity_type = data["entity_type"]
    entity_name = (message.text or "").strip()

    country = get_country_by_id(cid)
    if not country:
        await state.clear()
        await message.answer("❌ Страна не найдена.")
        return
    ok, msg = remove_entity(str(country["name"]), entity_type, entity_name, admin_id=message.from_user.id)
    await state.clear()
    if ok:
        await _refresh_country_card(message.bot, str(country["name"]))
    await message.answer(f"{'✅' if ok else '❌'} {html_escape(msg)}", parse_mode=ParseMode.HTML)
