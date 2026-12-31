"""
bot/admin_fields.py
Валидация и пояснения «почему так» для ручного редактирования стран и группировок.
Формулы и пороги — из rules.txt и core/*.py (Python считает, LLM не участвует).
"""
from __future__ import annotations

import json
from typing import Any

from core.military import mobilization_limit_percent
from core.population import (
    SETTLEMENT_CAPACITY,
    calculate_capacity_from_settlements,
    parse_settlements,
)

ALLOWED_COUNTRY_FIELDS: tuple[str, ...] = (
    "population",
    "population_capacity",
    "budget",
    "income_daily",
    "expenses_daily",
    "army_infantry",
    "stability",
    "happiness",
    "war_support",
    "support_gov",
    "tax_level",
    "ruler",
    "party",
    "ideology",
    "color",
    "status",
    "flag_file_id",
    "settlements_json",
    "industry_json",
    "research_json",
    "resources_json",
)

ALLOWED_COUNTRY_STATUSES: tuple[str, ...] = (
    "active", "inactive", "afk", "neutral", "data_error",
    "not_accepted", "anreg", "unreg", "not_registered",
)
ALLOWED_FACTION_STATUSES: tuple[str, ...] = (
    "active", "inactive", "afk", "neutral", "anreg", "disbanded",
)
ALLOWED_FACTION_FIELDS: tuple[str, ...] = (
    "strength",
    "budget",
    "commander",
    "depends_on_country",
    "base_country",
    "relation_to_country",
    "tasks",
    "reputation",
    "status",
    "emblem_file_id",
)
ALLOWED_RELATIONS: tuple[str, ...] = ("ally", "neutral", "hostile")

_ALLOWED_TAX_VALUES = (0.5, 1.0, 1.5, 2.0)
_TAX_ALIASES = {
    "низкий": 0.5, "низкая": 0.5, "low": 0.5,
    "средний": 1.0, "средняя": 1.0, "medium": 1.0,
    "высокий": 1.5, "высокая": 1.5, "high": 1.5,
    "повышенный": 1.5, "чрезмерный": 2.0,
}
_FORBIDDEN_COLORS = {
    "gray", "grey", "серый", "серая", "серое",
    "white", "белый", "белая", "белое",
    "black", "чёрный", "черный", "чёрная", "черная",
    "ocean", "океан", "океанский", "океанический",
    "#808080", "#ffffff", "#000000", "#000080", "#808000",
}
_NUMERIC_FLOAT_FIELDS = {
    "budget", "income_daily", "expenses_daily",
    "stability", "happiness", "war_support", "support_gov",
}
_PERCENT_FIELDS = {"stability", "happiness", "war_support", "support_gov"}
_JSON_LIST_FIELDS = {
    "settlements_json", "industry_json", "research_json", "resources_json",
}
_STRING_FIELDS = {"ruler", "party", "ideology", "color", "flag_file_id"}


def _fmt_num(value: Any) -> str:
    try:
        f = float(value)
        if abs(f - round(f)) < 1e-9:
            return str(int(round(f)))
        return f"{f:g}"
    except (TypeError, ValueError):
        return str(value)


def _parse_json_list(field: str, raw: Any) -> tuple[bool, list, str]:
    if isinstance(raw, list):
        data = raw
    else:
        text = str(raw or "").strip()
        if not text:
            data = []
        else:
            try:
                data = json.loads(text)
            except (TypeError, ValueError):
                return False, [], f"{field}: нужен корректный JSON-массив"
    if not isinstance(data, list):
        return False, [], f"{field}: ожидается JSON-массив"
    return True, data, ""


def validate_country_field(
    field: str,
    value: Any,
    country: dict[str, Any] | None = None,
) -> tuple[bool, Any, str]:
    """Проверить и нормализовать значение поля страны.
    Возвращает (ok, normalized_value, error_message)."""
    country = dict(country or {})
    if field not in ALLOWED_COUNTRY_FIELDS:
        return False, value, f"Поле '{field}' не разрешено для редактирования."

    if field in ("population", "population_capacity", "army_infantry"):
        try:
            if isinstance(value, bool):
                raise ValueError
            num = int(float(str(value).strip().replace(",", ".")))
        except (TypeError, ValueError):
            return False, value, f"{field} должен быть целым числом"
        if num < 0:
            return False, value, f"{field} не может быть отрицательным"
        pop = country.get("population")
        if field == "army_infantry":
            try:
                pop_num = int(float(pop)) if pop is not None else 0
            except (TypeError, ValueError):
                pop_num = 0
            if pop_num <= 0:
                return False, value, "нельзя иметь армию при населении 0"
            if num > pop_num - 1:
                return False, value, f"армия не может превышать население−1 ({max(0, pop_num - 1)})"
        if field == "population":
            try:
                army = int(float(country.get("army_infantry") or 0))
            except (TypeError, ValueError):
                army = 0
            if num < army:
                return False, value, f"население не может быть меньше армии ({army})"
        return True, num, ""

    if field in _NUMERIC_FLOAT_FIELDS:
        try:
            if isinstance(value, bool):
                raise ValueError
            num = float(str(value).strip().replace(",", "."))
        except (TypeError, ValueError):
            return False, value, f"{field} должен быть числом"
        if field in _PERCENT_FIELDS and not (0 <= num <= 100):
            return False, value, f"{field} должен быть в диапазоне 0–100"
        if field in ("income_daily", "expenses_daily") and num < 0:
            return False, value, f"{field} не может быть отрицательным"
        if field == "budget" and abs(num - round(num)) < 1e-9:
            return True, int(round(num)), ""
        return True, num, ""

    if field == "tax_level":
        raw = str(value or "").strip()
        key = raw.casefold()
        rate: float | None = None
        if key in _TAX_ALIASES:
            rate = _TAX_ALIASES[key]
        else:
            try:
                rate = float(key.replace(",", "."))
            except ValueError:
                rate = None
        if rate is None or not any(abs(rate - allowed) < 1e-9 for allowed in _ALLOWED_TAX_VALUES):
            return False, value, "tax_level должен быть одним из: 0.5, 1.0, 1.5, 2.0"
        for allowed in _ALLOWED_TAX_VALUES:
            if abs(rate - allowed) < 1e-9:
                return True, f"{allowed:.1f}", ""
        return False, value, "tax_level должен быть одним из: 0.5, 1.0, 1.5, 2.0"

    if field == "status":
        status = str(value or "").strip().lower()
        if status not in ALLOWED_COUNTRY_STATUSES:
            return False, value, "статус недопустим: " + ", ".join(ALLOWED_COUNTRY_STATUSES)
        return True, status, ""

    if field == "color":
        color = str(value or "").strip()
        norm = color.casefold()
        if norm in _FORBIDDEN_COLORS:
            return False, value, "цвет не может быть серым, белым, чёрным или цветом океана"
        return True, color, ""

    if field in _STRING_FIELDS:
        return True, str(value if value is not None else "").strip(), ""

    if field == "research_json":
        # Состояние исследований: объект {"active": [...], "completed": [...]} или старый список
        from core.research import normalize_state, serialize_state

        raw_data: Any = value
        if isinstance(value, str):
            text = value.strip()
            if not text:
                raw_data = {}
            else:
                try:
                    raw_data = json.loads(text)
                except (TypeError, ValueError):
                    return False, value, "research_json: нужен корректный JSON-объект или массив"
        if not isinstance(raw_data, (dict, list)):
            return False, value, "research_json: ожидается JSON-объект или массив"
        state = normalize_state(raw_data)
        return True, serialize_state(state), ""

    if field == "industry_json":
        # Промышленность хранится как JSON-объект {"factory": 2, ...} (исторически — список)
        raw_data: Any = value
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return True, "{}", ""
            try:
                raw_data = json.loads(text)
            except (TypeError, ValueError):
                return False, value, "industry_json: нужен корректный JSON-объект"
        if not isinstance(raw_data, (dict, list)):
            return False, value, "industry_json: ожидается JSON-объект"
        return True, json.dumps(raw_data, ensure_ascii=False), ""

    if field == "settlements_json":
        # Принимаем JSON-массив, JSON-обёртку или человекочитаемый текст
        from core.population import parse_settlements_input

        data = parse_settlements_input(value)
        return True, json.dumps(data, ensure_ascii=False), ""

    if field in _JSON_LIST_FIELDS:
        ok, data, err = _parse_json_list(field, value)
        if not ok:
            return False, value, err
        return True, json.dumps(data, ensure_ascii=False), ""

    return True, value, ""


def validate_faction_field(
    field: str,
    value: Any,
    faction: dict[str, Any] | None = None,
) -> tuple[bool, Any, str]:
    """Проверить и нормализовать значение поля группировки."""
    if field not in ALLOWED_FACTION_FIELDS:
        return False, value, f"Поле '{field}' не разрешено для группировки."
    if field in ("strength", "reputation"):
        try:
            if isinstance(value, bool):
                raise ValueError
            num = int(float(str(value).strip().replace(",", ".")))
        except (TypeError, ValueError):
            return False, value, f"{field} должен быть целым числом"
        if field == "strength" and num < 0:
            return False, value, "strength не может быть отрицательным"
        return True, num, ""
    if field == "budget":
        try:
            if isinstance(value, bool):
                raise ValueError
            num = float(str(value).strip().replace(",", "."))
        except (TypeError, ValueError):
            return False, value, "budget должен быть числом"
        if abs(num - round(num)) < 1e-9:
            return True, int(round(num)), ""
        return True, num, ""
    if field == "status":
        status = str(value or "").strip().lower()
        if status not in ALLOWED_FACTION_STATUSES:
            return False, value, "статус недопустим: " + ", ".join(ALLOWED_FACTION_STATUSES)
        return True, status, ""
    if field == "relation_to_country":
        rel = str(value or "").strip().lower()
        if rel not in ALLOWED_RELATIONS:
            return False, value, "relation_to_country должен быть: ally, neutral или hostile"
        return True, rel, ""
    return True, str(value if value is not None else "").strip(), ""


def explain_country_field(country: dict[str, Any], field: str) -> str:
    """Пояснение «почему так» по правилам/константам (без LLM)."""
    c = dict(country or {})
    population = max(0, int(float(c.get("population") or 0)))
    cap = 0
    try:
        cap = int(calculate_capacity_from_settlements(c.get("settlements_json")) or 0)
    except Exception:  # noqa: BLE001
        cap = int(float(c.get("population_capacity") or 0))
    stability = float(c.get("stability") or 0)
    war_support = float(c.get("war_support") or 0)
    support_gov = float(c.get("support_gov") if c.get("support_gov") is not None else (c.get("happiness") or 0))
    tax_level = str(c.get("tax_level") or "Средний")
    cap_desc = ", ".join(f"{k} {v}" for k, v in SETTLEMENT_CAPACITY.items())
    mob_pct = int(round(mobilization_limit_percent(war_support, support_gov) * 100))
    army_cap_by_pop = max(0, population - 1)
    army_cap_by_mob = int(population * mob_pct / 100)

    if field == "population":
        return (
            f"Население {population} / вместимость {cap}. За сутки "
            "Delta_Pop = clamp(Активность+Уровень жизни+Настроение+События, −10..+10); "
            "жёсткий лимит прироста −10..+10 за сутки. Вместимость — сумма НП "
            f"({cap_desc}); при превышении LS = LS − 1. Катаклизмы −3..−10%."
        )
    if field == "population_capacity":
        return (
            f"Вместимость зависит только от населённых пунктов: {cap_desc}. "
            f"Сейчас вместимость {cap} при населении {population}. "
            "При превышении населением вместимости LS = LS − 1."
        )
    if field in ("budget", "income_daily", "expenses_daily"):
        return (
            "Доход в день: база 1000 ВР (две стартовые фабрики) + граждане "
            f"(3 + налог за каждого; ставка сейчас {tax_level}) + доп. фабрики "
            "400/350/300/250/200/150/100/50 (с 3-й) + "
            "порт 300 + торговый договор 250. Множители: школы +5% (макс +15%), "
            "стабильность 80–100% +10%, 25–49% −50%. Расход: солдат 5 ВР, лёгкая "
            "техника 20, БРДМ/тяжёлая колёсная 50, ракеты 15/30/50/75. "
            "При минусе >3 дней — стабильность ниже 25%, сокращение армии, дезертирство."
        )
    if field == "army_infantry":
        return (
            f"Армия не может превышать население−1 (сейчас максимум {army_cap_by_pop}). "
            "Мобилизационный лимит по поддержке войны/правительства: 80/80→40%, "
            "60/60→30%, 40/40→20%, 20/20→10%, иначе 0% "
            f"(сейчас ПВ {war_support:g}, ПП {support_gov:g} → {mob_pct}%, до {army_cap_by_mob} чел.). "
            "Дезертирство при стабильности <25 или минусе бюджета >3 дней подряд."
        )
    if field == "stability":
        return (
            f"Стабильность {stability:g}%. Пороги: 80–100% → +10% к доходу; "
            "25–49% → −50% к доходу; ниже 25% → риск бунтов, сокращение армии и "
            "дезертирство (особенно при минусе бюджета >3 дней)."
        )
    if field == "happiness":
        return (
            f"Счастье {c.get('happiness', 0)}% влияет на настроение (Mood) и рост "
            "населения, добровольцев и поддержку правительства (ПП). Учитывается "
            "в формуле добровольцев вместе со стабильностью и бюджетом."
        )
    if field == "support_gov":
        return (
            f"Поддержка правительства (ПП) {support_gov:g}% используется в лимите "
            "мобилизации (порог 80/60/40/20) и формуле добровольцев/дезертирства. "
            "Если колонка пуста, берётся значение счастья."
        )
    if field == "war_support":
        return (
            f"Поддержка войны (ПВ) {war_support:g}% задаёт мобилизационный лимит "
            f"вместе с ПП: 80/80→40%, 60/60→30%, 40/40→20%, 20/20→10%, иначе 0% "
            f"(сейчас лимит {mob_pct}%)."
        )
    if field == "tax_level":
        return (
            "Ставки налогов: 0.5 (пониженный — рост лояльности, мигранты), "
            "1.0 (средний — базовый режим), 1.5 (повышенный — −5% стабильности в неделю), "
            "2.0 (чрезмерный — забастовки, бунты, бегство). Менять не чаще 1 раза в 3 дня. "
            f"Текущая ставка: {tax_level}."
        )
    if field == "status":
        return (
            "Допустимые статусы: " + ", ".join(ALLOWED_COUNTRY_STATUSES) + ". "
            "active — страна активна и публикуется; inactive/afk — заморожена; "
            "neutral — нейтрал; not_accepted — анкета не принята; data_error — ошибка данных; "
            "anreg/unreg/not_registered — анрег/не зарегистрирована."
        )
    if field == "color":
        return (
            "Цвет страны на карте не может быть серым, белым, чёрным или цветом океана — "
            "выберите другой оттенок."
        )
    if field in _JSON_LIST_FIELDS:
        if field == "settlements_json":
            return (
                f"Населённые пункты (JSON-список). Вместимость: {cap_desc}. "
                f"Сейчас {cap}. Можно добавлять/удалять НП; при изменении вместимость пересчитывается."
            )
        if field == "industry_json":
            return "Промышленность (JSON-список объектов: фабрики/заводы/порты). Влияет на доход и расходы."
        if field == "research_json":
            return (
                "Исследования (JSON-объект: active — активные с tech_id/started_at/ends_at/cost/hours, "
                "completed — список tech_id). Старый формат-список тоже принимается и нормализуется."
            )
        return "Ресурсы страны (JSON-список). Учитывается в экономике и событиях."
    if field == "ruler":
        return "Правитель страны — отображается в карточке и дашборде."
    if field == "party":
        return "Правящая партия — отображается в карточке и дашборде."
    if field == "ideology":
        return "Идеология — отображается в карточке и дашборде."
    if field == "flag_file_id":
        return "Флаг: Telegram file_id или URL изображения для карточки/дашборда."
    return "Ручное изменение поля страны; сохраняется в changes_log с reason=manual_edit."


def explain_faction_field(faction: dict[str, Any], field: str) -> str:
    """Пояснение к полю группировки."""
    f = dict(faction or {})
    if field == "strength":
        return f"Численность группировки (сейчас {f.get('strength', 0)}). Не может быть отрицательной."
    if field == "budget":
        return f"Бюджет группировки в ВР (сейчас {f.get('budget', 0)}). Может быть любым числом."
    if field == "status":
        return "Статусы: " + ", ".join(ALLOWED_FACTION_STATUSES) + ". Активные публикуются в топах и карточках."
    if field == "relation_to_country":
        return (
            "Отношение к базовой стране: ally (союзник), neutral (нейтрально), "
            f"hostile (враждебно). Сейчас: {f.get('relation_to_country') or 'neutral'}."
        )
    if field == "commander":
        return "Командир группировки — отображается в карточке."
    if field == "base_country":
        return "Страна базирования группировки (используется в карточке и связях)."
    if field == "depends_on_country":
        return "От какой страны зависит группировка (зависимость)."
    if field == "tasks":
        return "Текущие задачи/цели группировки."
    if field == "reputation":
        return f"Репутация группировки (сейчас {f.get('reputation', 0)}); используется в топах."
    if field == "emblem_file_id":
        return "Эмблема группировки: Telegram file_id или URL."
    return "Ручное изменение поля группировки; сохраняется в changes_log с reason=manual_edit."
