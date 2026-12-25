"""
FSM редактирования статистики и объектов страны (раздел 2).
Админ выбирает страну → поле/тип → значение.
callback_data использует country_id (число), а не имя — иначе Telegram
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
from .db import (
    safe_get,
    get_active_countries,
    get_country_by_id,
    update_country_field,
    update_country_field_by_id,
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


# =====================================================================
# Клавиатуры (callback_data использует ID страны — число, кратко и без кириллицы)
# =====================================================================

def countries_keyboard(countries: list[dict], prefix: str) -> InlineKeyboardMarkup:
    rows = []
    for c in countries[:20]:
        cid = c["id"]
        name = safe_get(c, "name") or "?"
        rows.append([InlineKeyboardButton(text=name, callback_data=f"{prefix}:{cid}")])
    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="edit:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


FIELD_KEYBOARD = InlineKeyboardMarkup(
    inline_keyboard=[
        [InlineKeyboardButton(text="👥 Население", callback_data="ef:population")],
        [InlineKeyboardButton(text="💰 Бюджет", callback_data="ef:budget")],
        [InlineKeyboardButton(text="🪖 Армия (пехота)", callback_data="ef:army_infantry")],
        [InlineKeyboardButton(text="📉 Стабильность", callback_data="ef:stability")],
        [InlineKeyboardButton(text="⭐ Поддержка войны", callback_data="ef:war_support")],
        [InlineKeyboardButton(text="😊 Счастье", callback_data="ef:happiness")],
        [InlineKeyboardButton(text="🏛 Налоги", callback_data="ef:tax_level")],
        [InlineKeyboardButton(text="👑 Правитель", callback_data="ef:ruler")],
        [InlineKeyboardButton(text="🏛 Партия", callback_data="ef:party")],
        [InlineKeyboardButton(text="👁 Идеология", callback_data="ef:ideology")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="edit:cancel")],
    ]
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

FIELD_LABELS = {
    "population": "👥 Население",
    "budget": "💰 Бюджет",
    "army_infantry": "🪖 Армия (пехота)",
    "stability": "📉 Стабильность",
    "war_support": "⭐ Поддержка войны",
    "happiness": "😊 Счастье",
    "tax_level": "🏛 Налоги",
    "ruler": "👑 Правитель",
    "party": "🏛 Партия",
    "ideology": "👁 Идеология",
}


NUMERIC_FIELDS = {"population", "budget", "army_infantry", "stability", "war_support", "happiness"}


def adjust_keyboard(field: str, current_value: Any) -> InlineKeyboardMarkup:
    """Клавиатура с кнопками +/− для числовых полей."""
    rows = [
        [
            InlineKeyboardButton(text="➕ +1", callback_data=f"adj:+1:{field}"),
            InlineKeyboardButton(text="➖ −1", callback_data=f"adj:-1:{field}"),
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


# =====================================================================
# Редактирование статистики (раздел 2.2)
# =====================================================================

@router.message(Command("editstat"))
@router.callback_query(F.data == "admin:edit_stat")
async def edit_start(event, state: FSMContext) -> None:
    """Начать редактирование: выбрать страну."""
    from aiogram.types import Message as MsgType, CallbackQuery as CBType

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
        f"<b>✏️ Страна: {country['name']}</b>\nВыберите поле для изменения:",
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

    if field in NUMERIC_FIELDS:
        data = await state.get_data()
        cid = safe_get(data, "country_id", 0)
        country = get_country_by_id(cid)
        current = safe_get(country, field, 0) if country else 0
        await cb.message.edit_text(
            f"<b>✏️ {label}</b>\nТекущее значение: {current}\nВыберите изменение:",
            reply_markup=adjust_keyboard(field, current),
            parse_mode=ParseMode.HTML,
        )
        await state.set_state(EditStates.adjust_value)
    else:
        await cb.message.edit_text(
            f"<b>✏️ {label}</b>\nВведите новое значение:",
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
            f"<b>✏️ Страна: {html_escape(country['name'])}</b>\nВыберите поле для изменения:",
            reply_markup=FIELD_KEYBOARD,
            parse_mode=ParseMode.HTML,
        )
        await state.set_state(EditStates.choose_field)
        await cb.answer()
        return

    field = parts[2]
    label = FIELD_LABELS.get(field, field)

    if action == "manual":
        await state.update_data(field=field)
        await cb.message.edit_text(
            f"<b>✏️ {label}</b>\nВведите новое значение:",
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
    if field in ("population", "army_infantry"):
        current_num = int(current_num)
    new_value = current_num + delta
    if isinstance(new_value, float) and new_value.is_integer():
        new_value = int(new_value)

    ok, msg = update_country_field_by_id(cid, field, str(new_value), admin_id=cb.from_user.id)
    await state.update_data(field=field)
    await state.set_state(EditStates.adjust_value)

    if ok:
        await cb.message.edit_text(
            f"<b>{label}</b>\nБыло: {current}\nСтало: <b>{new_value}</b>\n{html_escape(msg)}\n\n"
            f"Можно продолжить изменять или выбрать другое поле:",
            reply_markup=adjust_keyboard(field, new_value),
            parse_mode=ParseMode.HTML,
        )
    else:
        await cb.message.edit_text(
            f"❌ {html_escape(msg)}\n\n<b>{label}</b>\nТекущее значение: {current}\nВыберите изменение:",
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
        await message.answer(
            f"❌ {html_escape(msg)}\nВведите значение ещё раз:",
            parse_mode=ParseMode.HTML,
        )
        return

    if field in NUMERIC_FIELDS:
        await state.set_state(EditStates.adjust_value)
        await state.update_data(field=field)
        await message.answer(
            f"✅ <b>{label}</b>: <b>{value}</b>\n{html_escape(msg)}\n\nВыберите изменение:",
            reply_markup=adjust_keyboard(field, value),
            parse_mode=ParseMode.HTML,
        )
    else:
        await state.set_state(EditStates.choose_field)
        await state.update_data(field=field)
        await message.answer(
            f"✅ <b>{label}</b>: <b>{html_escape(value)}</b>\n{html_escape(msg)}\n\n"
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
    await cb.message.edit_text(
        f"<b>➕ Страна: {country['name']}</b>\nВыберите тип объекта:",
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
    await cb.message.edit_text(
        f"<b>➕ Тип: {entity_type}</b>\nВведите название объекта:",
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
    entity_name = message.text.strip()

    country = get_country_by_id(cid)
    ok, msg = add_entity(country["name"], entity_type, entity_name, admin_id=message.from_user.id)
    await state.clear()
    await message.answer(f"{'✅' if ok else '❌'} {msg}")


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
    await cb.message.edit_text(
        f"<b>➖ Страна: {country['name']}</b>\nВыберите тип объекта:",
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
        f"<b>➖ Тип: {entity_type}</b>\nВведите название объекта для удаления:",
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
    entity_name = message.text.strip()

    country = get_country_by_id(cid)
    ok, msg = remove_entity(country["name"], entity_type, entity_name, admin_id=message.from_user.id)
    await state.clear()
    await message.answer(f"{'✅' if ok else '❌'} {msg}")
