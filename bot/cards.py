"""
Формирование карточек стран (полная версия с разделами).
"""
from __future__ import annotations

from typing import Any


def safe_get(obj: Any, key: str, default: Any = None) -> Any:
    """Безопасное получение значения из объекта с поддержкой dict-like и attribute доступа."""
    try:
        return obj[key]
    except (KeyError, IndexError, TypeError):
        try:
            return getattr(obj, key, default)
        except (AttributeError, TypeError):
            return default


def _esc(value: Any) -> str:
    if value is None:
        return ""
    return str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _fmt_int(value: Any) -> str:
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return "0"


def _fmt_money(value: Any) -> str:
    try:
        return f"{float(value):,.0f}"
    except (TypeError, ValueError):
        return "0"


def _fmt_pct(value: Any) -> str:
    try:
        return f"{float(value):.1f}"
    except (TypeError, ValueError):
        return "0.0"


def _delta_label(old: Any, new: Any) -> str:
    """Динамика: (+7), (-150), (+2%). Нет изменений — пустая строка."""
    try:
        old_f = float(old or 0)
        new_f = float(new or 0)
    except (TypeError, ValueError):
        return ""
    diff = new_f - old_f
    if abs(diff) < 0.001:
        return ""
    if diff > 0:
        return f" (+{diff:g})"
    return f" ({diff:g})"


def _status_banner(status: str | None) -> str:
    """Пометка в шапке, если статус не active."""
    if status == "active" or status is None:
        return ""
    banners = {
        "inactive": "⚠️ Статус: неактивна",
        "afk": "🧊 Статус: АФК (заморожена)",
        "neutral": "🌀 Статус: нейтрал",
        "not_accepted": "📋 Статус: анкета не принята",
        "not_registered": "📋 Статус: не зарегистрирована",
        "anreg": "🗑 Статус: анрегнута",
        "unreg": "🗑 Статус: не зарегистрирована",
        "data_error": "❌ Статус: ошибка данных",
    }
    return banners.get(status, f"⚠️ Статус: {status}")


def build_country_card(country: dict[str, Any], prev: dict[str, Any] | None = None) -> str:
    """
    Собрать полную карточку страны с разделами.
    prev — предыдущие значения для расчёта динамики (из prev_* колонок).
    """
    name = _esc(safe_get(country, "name") or "?")
    flag = safe_get(country, "flag_file_id")
    flag_line = f"🏁 {_esc(flag)}" if flag else "🏳️ Плашка «отсутствует»"

    ruler = _esc(safe_get(country, "ruler") or "—")
    party = _esc(safe_get(country, "party") or "—")
    ideology = _esc(safe_get(country, "ideology") or "—")
    color = _esc(safe_get(country, "color") or "—")
    tax_level = _esc(safe_get(country, "tax_level") or "—")

    status = str(safe_get(country, "status") or "active")
    banner = _status_banner(status)

    # Статистика с динамикой
    pop = int(safe_get(country, "population") or 0)
    pop_prev = int(safe_get(prev, "population") or 0) if prev else None
    pop_dyn = _delta_label(pop_prev, pop)

    cap = int(safe_get(country, "population_capacity") or 0)

    budget = float(safe_get(country, "budget") or 0)
    budget_prev = float(safe_get(prev, "budget") or 0) if prev else None
    budget_dyn = _delta_label(budget_prev, budget)

    income = float(safe_get(country, "income_daily") or 0)
    expenses = float(safe_get(country, "expenses_daily") or 0)

    army = int(safe_get(country, "army_infantry") or 0)
    army_prev = int(safe_get(prev, "army_infantry") or 0) if prev else None
    army_dyn = _delta_label(army_prev, army)

    stability = float(safe_get(country, "stability") or 70)
    stability_prev = float(safe_get(prev, "stability") or 70) if prev else None
    stability_dyn = _delta_label(stability_prev, stability)

    happiness = float(safe_get(country, "happiness") or 50)
    happiness_prev = float(safe_get(prev, "happiness") or 50) if prev else None
    happiness_dyn = _delta_label(happiness_prev, happiness)

    war_support = float(safe_get(country, "war_support") or 50)
    war_support_prev = float(safe_get(prev, "war_support") or 50) if prev else None
    war_support_dyn = _delta_label(war_support_prev, war_support)

    # Итоги за 2 часа
    summary = _esc(safe_get(country, "summary") or "")
    summary_block = ""
    if summary:
        summary_block = f"\n📝 Итоги за 2 часа:\n• {summary}"

    lines = [
        flag_line,
        f"🏴 ГОСУДАРСТВО: {name}",
        f"👑 Правитель: {ruler}",
        f"🏛 Партия: {party} | 👁 Идеология: {ideology}",
        f"🎨 Цвет: {color} | 🏛 Налоги: {tax_level}",
        f"{banner}" if banner else "",
        "",
        "📊 СТАТИСТИКА:",
        f"👥 Население: {_fmt_int(pop)}{pop_dyn} / {_fmt_int(cap)}",
        f"💰 Казна: {_fmt_money(budget)} ₽{budget_dyn}",
        f"📈 Доход/день: +{_fmt_money(income)} ₽",
        f"📉 Расходы/день: -{_fmt_money(expenses)} ₽",
        f"🪖 Армия: {_fmt_int(army)}{army_dyn}",
        f"🛡 Стабильность: {_fmt_pct(stability)}%{stability_dyn}",
        f"😊 Счастье: {_fmt_pct(happiness)}%{happiness_dyn}",
        f"⭐ Поддержка войны: {_fmt_pct(war_support)}%{war_support_dyn}",
    ]
    if summary_block:
        lines.append(summary_block)
    lines.append("")
    lines.append(f"{banner}" if banner else "⚠️ Статус: активна")

    return "\n".join(lines)


def build_country_card_short(country: dict[str, Any], prev: dict[str, Any] | None = None) -> str:
    """Краткая карточка — только ключевые показатели."""
    name = _esc(safe_get(country, "name") or "?")
    flag = safe_get(country, "flag_file_id")
    flag_line = f"🏁 {_esc(flag)}" if flag else "🏳️ Плашка «отсутствует»"

    status = str(safe_get(country, "status") or "active")
    banner = _status_banner(status)

    pop = int(safe_get(country, "population") or 0)
    cap = int(safe_get(country, "population_capacity") or 0)
    budget = float(safe_get(country, "budget") or 0)
    income = float(safe_get(country, "income_daily") or 0)
    expenses = float(safe_get(country, "expenses_daily") or 0)
    army = int(safe_get(country, "army_infantry") or 0)
    stability = float(safe_get(country, "stability") or 70)
    happiness = float(safe_get(country, "happiness") or 50)
    war_support = float(safe_get(country, "war_support") or 50)

    pop_dyn = _delta_label(int(safe_get(prev, "population") or 0) if prev else None, pop)
    budget_dyn = _delta_label(float(safe_get(prev, "budget") or 0) if prev else None, budget)

    lines = [
        f"{flag_line} <b>ГОСУДАРСТВО: {name}</b>",
        f"<i>Статус:</i> {status} | <i>Налоги:</i> {tax_level or 'Средний'}",
        f"{banner}" if banner else "",
        "",
        "<b>📊 КЛЮЧЕВЫЕ ПОКАЗАТЕЛИ</b>",
        f"Население: {_fmt_int(pop)}{pop_dyn} / {_fmt_int(cap)}",
        f"Казна: {_fmt_money(budget)} ₽{budget_dyn}",
        f"Доход: +{_fmt_money(income)} ₽ | Расход: -{_fmt_money(expenses)} ₽ /день",
        f"Стабильность: {_fmt_pct(stability)}%{stability_dyn} | Счастье: {_fmt_pct(happiness)}%{happiness_dyn} | Поддержка: {_fmt_pct(war_support)}%{war_support_dyn}",
        "",
        "<b>⚔️ АРМИЯ</b>",
        f"Пехота: {_fmt_int(army)}{army_dyn}",
        "",
        f"{banner}" if banner else "⚠️ Статус: активна",
    ]
    return "\n".join(lines)


def build_top_list(title: str, countries: list[dict], field: str, fmt_func) -> str:
    """Собрать список топа стран."""
    lines = [f"<b>{title}</b>", ""]
    for i, c in enumerate(countries[:10], 1):
        flag = "🏁" if safe_get(c, "flag_file_id") else "🏳️"
        val = fmt_func(safe_get(c, field))
        lines.append(f"{i}. {flag} <b>{_esc(safe_get(c, 'name') or '?')}</b> — {val}")
    return "\n".join(lines)


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0
