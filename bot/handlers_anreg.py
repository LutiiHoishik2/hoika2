"""
FSM анрега страны с подтверждением (раздел 3).
Полное удаление из БД и канала.
callback_data использует country_id (число), а не имя.
"""
from __future__ import annotations

from aiogram import Router, F, Bot
from aiogram.fsm.state import StatesGroup, State
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    Message, CallbackQuery,
    InlineKeyboardMarkup, InlineKeyboardButton,
)
from aiogram.enums import ParseMode

from .config import ADMIN_ID
from .db import get_active_countries, get_country_by_id, anreg_country, log_error, safe_get

router = Router(name="warlord_anreg")


class AnregStates(StatesGroup):
    choose_country = State()
    confirm = State()


CONFIRM_KEYBOARD = InlineKeyboardMarkup(
    inline_keyboard=[
        [InlineKeyboardButton(text="✅ Да, анрегнуть", callback_data="an:confirm")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="an:cancel")],
    ]
)


def countries_keyboard(countries: list[dict]) -> InlineKeyboardMarkup:
    rows = []
    for c in countries[:20]:
        cid = c["id"]
        name = safe_get(c, "name") or "?"
        rows.append([InlineKeyboardButton(text=name, callback_data=f"an:{cid}")])
    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="an:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "admin:anreg")
async def anreg_start(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    countries = get_active_countries()
    if not countries:
        await cb.message.edit_text("❌ Активных стран не найдено.")
        await cb.answer()
        return
    await cb.message.edit_text(
        "<b>🗑 Анрег страны</b>\nВыберите страну для удаления:",
        reply_markup=countries_keyboard(countries),
        parse_mode=ParseMode.HTML,
    )
    await state.set_state(AnregStates.choose_country)
    await cb.answer()


@router.callback_query(AnregStates.choose_country, F.data.startswith("an:"))
async def anreg_choose_country(cb: CallbackQuery, state: FSMContext) -> None:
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
    name = country["name"]
    text = (
        f"<b>⚠️ Анрег страны: {name}</b>\n\n"
        "Это действие:\n"
        "• Удалит карточку из канала.\n"
        "• Удалит все данные страны из БД.\n"
        "• Удалит связанные группировки, новости, изменения.\n"
        "• Отменить нельзя.\n\n"
        "Подтвердите удаление:"
    )
    await cb.message.edit_text(text, reply_markup=CONFIRM_KEYBOARD, parse_mode=ParseMode.HTML)
    await state.set_state(AnregStates.confirm)
    await cb.answer()


@router.callback_query(AnregStates.confirm, F.data == "an:confirm")
async def anreg_confirm(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return
    data = await state.get_data()
    cid = data["country_id"]
    country = get_country_by_id(cid)
    if not country:
        await cb.message.edit_text("❌ Страна не найдена.")
        await state.clear()
        await cb.answer()
        return
    country_name = country["name"]

    try:
        ok, msg = anreg_country(
            country_name,
        )
        if ok:
            await cb.message.edit_text(
                f"🗑 <b>Страна {country_name} анрегнута и удалена.</b>",
                parse_mode=ParseMode.HTML,
            )
        else:
            await cb.message.edit_text(
                f"❌ {msg}",
                parse_mode=ParseMode.HTML,
            )
    except Exception as exc:  # noqa: BLE001
        log_error("handlers_anreg", str(exc))
        await cb.message.edit_text(f"❌ Ошибка: {exc}", parse_mode=ParseMode.HTML)
    await state.clear()
    await cb.answer()


@router.callback_query(AnregStates.confirm, F.data == "an:cancel")
async def anreg_cancel(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await cb.message.edit_text("❌ Анрег отменён.")
    await cb.answer()
