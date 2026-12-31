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


def _delta_num(value: float) -> str:
    """Короткое число без лишних нулей: 1, 2.5, 5000."""
    if abs(value - round(value)) < 1e-9:
        return str(int(round(value)))
    return f"{value:g}"


_DELTA_FIELDS = (
    "population",
    "budget",
    "army_infantry",
    "stability",
    "happiness",
    "war_support",
)
_previous_country_stats: dict[str, dict[str, Any]] = {}


def _country_stats_key(country_or_name: Any) -> str:
    if isinstance(country_or_name, str):
        name = country_or_name
    else:
        name = safe_get(country_or_name, "name")
    return str(name or "").strip().casefold()


def _stats_snapshot(country: dict[str, Any]) -> dict[str, Any]:
    return {field: safe_get(country, field) for field in _DELTA_FIELDS}


def remember_country_stats(country: dict[str, Any]) -> None:
    """Запомнить показатели, опубликованные в последней карточке страны."""
    key = _country_stats_key(country)
    if key:
        _previous_country_stats[key] = _stats_snapshot(country)


def seed_previous_country_stats(country: dict[str, Any]) -> None:
    """Зафиксировать стартовые показатели для первой карточки после рестарта."""
    key = _country_stats_key(country)
    if key and key not in _previous_country_stats:
        _previous_country_stats[key] = _stats_snapshot(country)


def get_previous_country_stats(country_or_name: Any) -> dict[str, Any] | None:
    key = _country_stats_key(country_or_name)
    if not key:
        return None
    snapshot = _previous_country_stats.get(key)
    return dict(snapshot) if snapshot else None


def _delta_label(old: Any, new: Any) -> str:
    """Динамика в формате (+1/+1%), (-2/-3%). Нет previous — пустая строка."""
    if old is None or new is None:
        return ""
    try:
        old_f = float(old)
        new_f = float(new)
    except (TypeError, ValueError):
        return ""
    diff = new_f - old_f
    if abs(diff) < 0.001:
        return ""
    if old_f == 0:
        return ""
    pct_exact = diff / abs(old_f) * 100
    pct_int = int(round(pct_exact))
    if pct_int == 0:
        pct_abs = abs(pct_exact)
        pct_text = "<0.1" if pct_abs < 0.05 else f"{pct_abs:.1f}"
    else:
        pct_text = str(abs(pct_int))
    sign = "+" if diff > 0 else "-"
    return f" ({sign}{_delta_num(abs(diff))}/{sign}{pct_text}%)"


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


def build_country_card(
    country: dict[str, Any],
    prev: dict[str, Any] | None = None,
    summary: str | None = None,
    activity: dict[str, Any] | None = None,
) -> str:
    """
    Собрать полную карточку страны с разделами.
    prev — предыдущие значения для расчёта динамики.
    summary — краткий пересказ последних новостей (если не передан, берётся из country["summary"]).
    """
    name = _esc(safe_get(country, "name") or "?")
    ruler = _esc(safe_get(country, "ruler") or "—")
    ideology = _esc(safe_get(country, "ideology") or "—")

    # Статистика с динамикой
    pop = int(safe_get(country, "population") or 0)
    pop_prev = int(safe_get(prev, "population") or 0) if prev else None
    pop_dyn = _delta_label(pop_prev, pop)

    cap = int(safe_get(country, "population_capacity") or 0)
    if cap <= 0:
        try:
            from .growth import calculate_capacity
            cap = int(calculate_capacity(country) or 0)
        except Exception:  # noqa: BLE001
            cap = 0
        if cap <= 0:
            cap = 380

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

    support_gov_raw = safe_get(country, "support_gov")
    support_gov = float(support_gov_raw if support_gov_raw is not None else happiness)
    support_gov_prev_raw = safe_get(prev, "support_gov") if prev else None
    support_gov_prev = (
        float(support_gov_prev_raw if support_gov_prev_raw is not None else happiness_prev)
        if prev else None
    )
    support_gov_dyn = _delta_label(support_gov_prev, support_gov)

    # Учёт вооружения/ракет и содержания военных заводов
    light_tech = int(safe_get(country, "light_tech") or safe_get(country, "army_light_vehicles") or 0)
    heavy_tech = int(safe_get(country, "heavy_tech") or safe_get(country, "army_heavy_wheeled") or 0)
    r_sm = int(safe_get(country, "r_sm") or 0)
    r_md = int(safe_get(country, "r_md") or 0)
    r_hi = int(safe_get(country, "r_hi") or 0)
    r_vh = int(safe_get(country, "r_vh") or 0)
    num_mil_factories = int(safe_get(country, "num_military_factories") or 0)

    # Блок 4: активность (одобренные посты/сводки за 24ч) и суточная дельта
    activity_line = ""
    try:
        if activity is None:
            from core.population_activity import get_daily_activity

            activity = get_daily_activity(str(safe_get(country, "name") or ""))
        if activity:
            act_delta = int(activity.get("daily_delta") if activity.get("daily_delta") is not None else activity.get("activity_delta") or 0)
            posts = int(activity.get("posts_count") or 0)
            reason = _esc(str(activity.get("reason_text") or activity.get("reason") or ""))
            sign = "+" if act_delta > 0 else ""
            activity_line = (
                f"\n📈 Активность 24ч: постов <b>{posts}</b>, "
                f"дельта населения за сутки <b>{sign}{act_delta}</b>"
                + (f"\n   └ {reason}" if reason else "")
            )
    except Exception:  # noqa: BLE001
        activity_line = ""

    # Итоги за 2 часа (краткий пересказ последних новостей)
    summary_value = summary if summary is not None else safe_get(country, "summary")
    if not summary_value:
        summary_value = safe_get(country, "last_summary_text")
    summary_text = _esc(str(summary_value).strip() if summary_value else "нет новых новостей")
    summary_block = f"\n<b>📝 Итоги:</b> {summary_text}"

    # Блок 10: где что построено (из industry_json.settlement_buildings)
    buildings_block = _buildings_card_block(country)

    lines = [
        f"<b>🏴 {name}</b>",
        f"<b>━━━━━━━━━━━━━━━━━━━━━━</b>",
        f"<i>Правитель:</i> {ruler} | <i>Идеология:</i> {ideology}",
        "<blockquote>"
        f"👥 Население: <b>{_fmt_int(pop)}{pop_dyn} / {_fmt_int(cap)}</b>"
        f"{activity_line}\n"
        f"💰 Бюджет: <b>{_fmt_money(budget)}</b> ₽{budget_dyn}\n"
        f"💸 Доход: +{_fmt_money(income)} ₽ | Расход: -{_fmt_money(expenses)} ₽ /день\n"
        f"🪖 Армия: <b>{_fmt_int(army)}{army_dyn}</b>\n"
        f"🚙 Техника: <b>{_fmt_int(light_tech)}/({_fmt_int(heavy_tech)} тяж.)</b>\n"
        f"🚀 Ракеты: м. {_fmt_int(r_sm)} / с. {_fmt_int(r_md)} / в. {_fmt_int(r_hi)} / о.в. {_fmt_int(r_vh)}\n"
        f"🏭 Военные заводы: <b>{_fmt_int(num_mil_factories)}</b> (содержание {_fmt_money(num_mil_factories * 100)} ₽/день)\n"
        f"🛡 Стабильность: <b>{_fmt_pct(stability)}%{stability_dyn}</b>\n"
        f"😊 Счастье: <b>{_fmt_pct(happiness)}%{happiness_dyn}</b>\n"
        f"⚔️ Поддержка войны: <b>{_fmt_pct(war_support)}%{war_support_dyn}</b>\n"
        f"🏛 Поддержка правительства: <b>{_fmt_pct(support_gov)}%{support_gov_dyn}</b>"
        "</blockquote>",
    ]
    if buildings_block:
        lines.append(buildings_block)
    lines.extend([
        f"<b>━━━━━━━━━━━━━━━━━━━━━━</b>",
        summary_block,
    ])

    return "\n".join(lines)


def _buildings_card_block(country: dict[str, Any]) -> str:
    """Собрать компактный блок построек по населённым пунктам для карточки страны."""
    import json as _json

    try:
        raw = safe_get(country, "industry_json")
        if isinstance(raw, dict):
            industry = raw
        else:
            industry = _json.loads(str(raw or "{}"))
        sb = industry.get("settlement_buildings") if isinstance(industry, dict) else None
        if not isinstance(sb, dict) or not sb:
            return ""
        from core.building_limits import BUILDING_CATALOG

        lines = ["<b>🏗 Постройки по пунктам:</b>"]
        # Строящиеся населённые пункты и трассы (правила [7])
        for stl in (industry.get("settlement_construction") or [])[:4]:
            if isinstance(stl, dict) and stl.get("name"):
                lines.append(f"• 🏗 Новый НП: {_esc(str(stl.get('name')))} (стройка)")
        for road in (industry.get("road_construction") or [])[:2]:
            if isinstance(road, dict) and road.get("name"):
                lines.append(f"• 🛣 Трасса: {_esc(str(road.get('name')))} (стройка)")
        shown = 0
        for settlement, entry in sb.items():
            if shown >= 8:
                lines.append("…")
                break
            if not isinstance(entry, dict):
                continue
            counts: dict[str, int] = {}
            building_now: list[str] = []
            for b in entry.get("buildings") or []:
                if not isinstance(b, dict):
                    continue
                btype = str(b.get("type") or "")
                label = (BUILDING_CATALOG.get(btype) or {}).get("name") or btype
                if b.get("status") == "building":
                    building_now.append(label)
                else:
                    counts[label] = counts.get(label, 0) + 1
            parts = [f"{lbl} ×{n}" if n > 1 else lbl for lbl, n in sorted(counts.items())]
            if building_now:
                parts.append("🏗 " + ", ".join(sorted(set(building_now))))
            if parts:
                lines.append(f"• {_esc(str(settlement))}: {_esc(', '.join(parts))}")
                shown += 1
        return "\n".join(lines) if len(lines) > 1 else ""
    except Exception:  # noqa: BLE001
        return ""


def build_country_card_short(country: dict[str, Any], prev: dict[str, Any] | None = None) -> str:
    """Краткая карточка — только ключевые показатели."""
    name = _esc(safe_get(country, "name") or "?")

    status = str(safe_get(country, "status") or "active")
    banner = _status_banner(status)

    pop = int(safe_get(country, "population") or 0)
    cap = int(safe_get(country, "population_capacity") or 0)
    if cap <= 0:
        try:
            from .growth import calculate_capacity
            cap = int(calculate_capacity(country) or 0)
        except Exception:  # noqa: BLE001
            cap = 0
        if cap <= 0:
            cap = 380
    budget = float(safe_get(country, "budget") or 0)
    income = float(safe_get(country, "income_daily") or 0)
    expenses = float(safe_get(country, "expenses_daily") or 0)
    army = int(safe_get(country, "army_infantry") or 0)
    stability = float(safe_get(country, "stability") or 70)
    happiness = float(safe_get(country, "happiness") or 50)
    war_support = float(safe_get(country, "war_support") or 50)
    tax_level = _esc(safe_get(country, "tax_level") or "Средний")

    pop_dyn = _delta_label(int(safe_get(prev, "population") or 0) if prev else None, pop)
    budget_dyn = _delta_label(float(safe_get(prev, "budget") or 0) if prev else None, budget)
    army_dyn = _delta_label(
        int(safe_get(prev, "army_infantry") or 0) if prev else None, army
    )
    stability_dyn = _delta_label(
        float(safe_get(prev, "stability") or 70) if prev else None, stability
    )
    happiness_dyn = _delta_label(
        float(safe_get(prev, "happiness") or 50) if prev else None, happiness
    )
    war_support_dyn = _delta_label(
        float(safe_get(prev, "war_support") or 50) if prev else None, war_support
    )

    lines = [
        f"<b>🏴 {name}</b>",
        f"<i>Статус:</i> {status} | <i>Налоги:</i> {tax_level or 'Средний'}",
        *([banner] if banner else []),
        "",
        "<b>📊 КЛЮЧЕВЫЕ ПОКАЗАТЕЛИ</b>",
        f"Население: {_fmt_int(pop)}{pop_dyn} / {_fmt_int(cap)}",
        f"Казна: {_fmt_money(budget)} ₽{budget_dyn}",
        f"Доход: +{_fmt_money(income)} ₽ | Расход: -{_fmt_money(expenses)} ₽ /день",
        f"Стабильность: {_fmt_pct(stability)}%{stability_dyn} | Счастье: {_fmt_pct(happiness)}%{happiness_dyn} | Поддержка: {_fmt_pct(war_support)}%{war_support_dyn}",
        "",
        "<b>⚔️ АРМИЯ</b>",
        f"Пехота: {_fmt_int(army)}{army_dyn}",
    ]
    return "\n".join(lines)


def build_faction_card(
    faction: dict[str, Any],
    summary: str | None = None,
) -> str:
    """Полная карточка группировки (отдельный шаблон, без плашки флага)."""
    name = _esc(safe_get(faction, "name") or "?")
    commander = _esc(safe_get(faction, "commander") or safe_get(faction, "owner") or "—")
    dependency = _esc(
        safe_get(faction, "depends_on_country") or safe_get(faction, "dependency") or "—"
    )
    base = _esc(safe_get(faction, "base_country") or safe_get(faction, "base") or "—")
    strength = _int(safe_get(faction, "strength"))
    budget = _float(safe_get(faction, "budget"))
    tasks = _esc(safe_get(faction, "tasks") or "Не назначены")
    relation_labels = {"ally": "Союзник", "neutral": "Нейтрально", "hostile": "Враждебно"}
    relation_raw = str(safe_get(faction, "relation_to_country") or "neutral").strip().lower()
    relation = relation_labels.get(relation_raw, relation_raw)
    reputation = _int(safe_get(faction, "reputation"))
    status_raw = str(safe_get(faction, "status") or "active")
    status_labels = {
        "active": "Активна",
        "inactive": "Неактивна",
        "afk": "АФК",
        "neutral": "Нейтральна",
        "anreg": "Анрегнута",
        "disbanded": "Расформирована",
    }
    status = status_labels.get(status_raw, status_raw)

    summary_value = summary if summary is not None else safe_get(faction, "summary")
    summary_text = _esc(str(summary_value).strip() if summary_value else "нет новых новостей")

    # Блок 1: только существующие поля. Население/счастье/поддержка войны
    # у группировки не показываются и не начисляются.
    leader = _esc(
        safe_get(faction, "leader")
        or safe_get(faction, "commander")
        or safe_get(faction, "owner_name")
        or "—"
    )
    stability_raw = safe_get(faction, "stability")
    territories = (
        safe_get(faction, "territories")
        or safe_get(faction, "territory")
        or safe_get(faction, "regions")
    )
    tech_light = _int(safe_get(faction, "light_tech") or safe_get(faction, "army_light_vehicles"))
    tech_heavy = _int(safe_get(faction, "heavy_tech") or safe_get(faction, "army_heavy_wheeled"))
    registry = (
        safe_get(faction, "tech_registry")
        or safe_get(faction, "registry_json")
        or safe_get(faction, "equipment_json")
    )
    research_raw = safe_get(faction, "research_json")

    extra_lines: list[str] = []
    if stability_raw not in (None, ""):
        try:
            extra_lines.append(f"🛡 Стабильность: <b>{_fmt_pct(float(stability_raw))}%</b>")
        except (TypeError, ValueError):
            extra_lines.append(f"🛡 Стабильность: <b>{_esc(str(stability_raw))}</b>")
    if tech_light or tech_heavy:
        extra_lines.append(f"🚙 Техника: <b>{_fmt_int(tech_light)}</b> лёгкой / <b>{_fmt_int(tech_heavy)}</b> тяжёлой")
    if registry:
        reg_text = str(registry)
        if len(reg_text) > 300:
            reg_text = reg_text[:297] + "..."
        extra_lines.append(f"📒 Реестр: {_esc(reg_text)}")
    if research_raw:
        try:
            import json as _json

            rstate = research_raw if isinstance(research_raw, dict) else _json.loads(str(research_raw))
            completed = rstate.get("completed") if isinstance(rstate, dict) else None
            active = rstate.get("active") if isinstance(rstate, dict) else None
            done_n = len(completed or [])
            active_n = len(active or [])
            if done_n or active_n:
                extra_lines.append(f"🔬 Исследования: завершено <b>{done_n}</b>, в процессе <b>{active_n}</b>")
        except Exception:  # noqa: BLE001
            extra_lines.append("🔬 Исследования: есть данные")
    if territories:
        t_text = str(territories)
        if len(t_text) > 200:
            t_text = t_text[:197] + "..."
        extra_lines.append(f"🗺 Территории: {_esc(t_text)}")
    # Объекты базы группировки (военные постройки, блок 10)
    buildings = safe_get(faction, "buildings")
    if isinstance(buildings, list) and buildings:
        built_names: list[str] = []
        building_names: list[str] = []
        for b in buildings:
            if not isinstance(b, dict):
                continue
            btype = str(b.get("building_type") or b.get("name") or "объект")
            label = btype
            try:
                from core.building_limits import BUILDING_CATALOG

                label = BUILDING_CATALOG.get(btype, {}).get("name") or btype
            except Exception:  # noqa: BLE001
                pass
            base_tag = str(b.get("base_name") or "").strip()
            if b.get("status") == "building":
                building_names.append(f"{label}" + (f" ({base_tag})" if base_tag else ""))
            else:
                built_names.append(label)
        if built_names:
            extra_lines.append("🏗 Объекты базы: " + _esc(", ".join(built_names[:12])))
        if building_names:
            extra_lines.append("🚧 Строится: " + _esc(", ".join(building_names[:8])))

    description = _esc(str(safe_get(faction, "description") or "").strip())

    block_lines = [
        f"🪖 Армия (численность): <b>{_fmt_int(strength)}</b>",
        f"💰 Бюджет: <b>{_fmt_money(budget)}</b> ₽",
    ]
    block_lines.extend(extra_lines)
    block_lines.extend([
        f"🤝 Отношение к стране: <b>{_esc(relation)}</b>",
        f"⭐ Репутация: <b>{_fmt_int(reputation)}</b>",
        f"🎯 Задачи: {tasks}",
        f"📌 Статус: <b>{_esc(status)}</b>",
    ])

    lines = [
        f"<b>🏛 {name}</b>",
        "<b>━━━━━━━━━━━━━━━━━━━━━━</b>",
        f"<i>Лидер/командир:</i> <b>{leader if leader != '—' else commander}</b>",
        f"<i>Зависимость:</i> {dependency}",
        f"<i>База/территория:</i> {base}",
        "<b>━━━━━━━━━━━━━━━━━━━━━━</b>",
        "<blockquote>" + "\n".join(block_lines) + "</blockquote>",
    ]
    if description:
        lines.append(f"📄 {description[:400]}")
    lines.extend([
        "<b>━━━━━━━━━━━━━━━━━━━━━━</b>",
        f"<b>📝 Итоги:</b> {summary_text}",
    ])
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