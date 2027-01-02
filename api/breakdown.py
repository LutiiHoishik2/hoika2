"""
api/breakdown.py
Пояснения к показателям страны (без изменения схемы БД).
Формулы считает Python (core.economy, core.military, core.population).
"""
from __future__ import annotations

import math
import sqlite3
from typing import Any

from core.economy import (
    resolve_tax_rate,
    calculate_income_bonus,
    calculate_stability_income_bonus,
    calculate_factory_income,
    calculate_base_factory_income,
    calculate_port_income,
    calculate_daily_income,
    calculate_daily_expense,
)
from core.military import volunteer_growth
from core.population import calculate_delta_pop, population_growth_components

TICKS_PER_DAY = 12


def _int(value: Any, default: int = 0) -> int:
    try:
        if value is None:
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _mobilization_percent(war_support: float, support_gov: float) -> float:
    """Мобилизационный лимит в процентах (40/30/20/10/0)."""
    ws = _float(war_support)
    sg = _float(support_gov)
    if ws >= 80 and sg >= 80:
        return 40.0
    if ws >= 60 and sg >= 60:
        return 30.0
    if ws >= 40 and sg >= 40:
        return 20.0
    if ws >= 20 and sg >= 20:
        return 10.0
    return 0.0


def _last_army_clamp_reason(country_name: str) -> str | None:
    """Последняя запись changes_log о army_clamp для страны (если была)."""
    try:
        from bot.config import DATABASE_PATH
        conn = sqlite3.connect(DATABASE_PATH)
        try:
            row = conn.execute(
                "SELECT content FROM changes_log "
                "WHERE country_name = ? AND ("
                "COALESCE(content, '') LIKE '%army_clamp%' OR "
                "COALESCE(event_type, '') LIKE '%army_clamp%'"
                ") ORDER BY id DESC LIMIT 1",
                (country_name,),
            ).fetchone()
            return str(row[0]) if row and row[0] else None
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return None


def _population_breakdown(country: dict[str, Any]) -> dict[str, Any]:
    population = max(0, _int(country.get("population")))
    # Block 4: вместимость = сумма НП по settlements_json (пусто → 380), не сохранённое значение
    try:
        from core.population import country_capacity
        capacity = int(country_capacity(country) or 380)
    except Exception:  # noqa: BLE001
        capacity = 380
    status = str(country.get("status") or "active").strip().lower()
    components = population_growth_components(country)
    act = int(components.get("act", 0))
    ls = int(components.get("life_level_delta", 0))
    mood = int(components.get("mood", 0))
    ev = int(components.get("event_pop", 0))
    raw_delta = int(calculate_delta_pop(act, ls, mood, ev))
    accumulator = round(_float(country.get("pop_accumulator")), 4)

    if status != "active":
        delta_pop = 0
        note = f"Рост заморожен: статус «{status}» (рост идёт только у active)."
    elif capacity > 0 and population >= capacity:
        delta_pop = min(0, raw_delta)
        note = (
            f"Упёрлись в вместимость: население {population} из {capacity}; "
            f"положительный рост ограничен (Delta_Pop={delta_pop:+d}/сутки)."
        )
    else:
        delta_pop = raw_delta if raw_delta != 0 else 1
        note = (
            f"Рост {delta_pop:+d}/сутки: Delta_Pop = Act {act:+d} + LS {ls:+d} "
            f"+ Mood {mood:+d} + Ev {ev:+d} = {raw_delta:+d} (клип −10..+10); "
            f"pop_accumulator={accumulator:.2f}."
        )

    return {
        "current": population,
        "capacity": capacity,
        "status": status,
        "act": act,
        "life_level_delta": ls,
        "mood": mood,
        "event_pop": ev,
        "raw_delta_pop": raw_delta,
        "delta_pop": delta_pop,
        "pop_accumulator": accumulator,
        "ticks_per_day": TICKS_PER_DAY,
        "note": note,
        "why": note,
    }


def _budget_breakdown(country: dict[str, Any]) -> dict[str, Any]:
    population = max(0, _int(country.get("population")))
    stability = _float(country.get("stability"), 70.0)
    num_schools = max(0, _int(country.get("num_schools")))
    num_factories = max(0, _int(country.get("num_factories")))
    num_ports = max(0, _int(country.get("num_ports")))
    num_trade_deals = max(0, _int(country.get("num_trade_deals")))

    tax_rate = resolve_tax_rate(country)
    bonus = calculate_income_bonus(num_schools, stability)
    stability_bonus = calculate_stability_income_bonus(stability)
    factory_raw = calculate_factory_income(num_factories, bonus)
    base_raw = math.floor(calculate_base_factory_income(num_factories) * (1 + bonus))
    stability_penalty = 25 <= stability <= 49
    factory_income = math.floor(factory_raw * 0.5) if stability_penalty else factory_raw
    base_income = math.floor(base_raw * 0.5) if stability_penalty else base_raw
    extra_factory_income = max(0, factory_income - base_income)
    port_income = calculate_port_income(num_ports, bonus)
    taxes = math.floor(population * (3 + tax_rate))
    trade_income = num_trade_deals * 250
    income_daily = calculate_daily_income(
        population,
        tax_rate,
        factory_income,
        port_income,
        num_trade_deals,
        stability_bonus=stability_bonus,
    )

    soldiers = max(0, _int(country.get("army_infantry")))
    light_tech_raw = country.get("light_tech")
    if light_tech_raw is None:
        light_tech_raw = country.get("army_light_vehicles")
    heavy_tech_raw = country.get("heavy_tech")
    if heavy_tech_raw is None:
        heavy_tech_raw = country.get("army_heavy_wheeled")
    light_tech = max(0, _int(light_tech_raw))
    heavy_tech = max(0, _int(heavy_tech_raw))
    r_sm = max(0, _int(country.get("r_sm")))
    r_md = max(0, _int(country.get("r_md")))
    r_hi = max(0, _int(country.get("r_hi")))
    r_vh = max(0, _int(country.get("r_vh")))
    num_military_factories = max(0, _int(country.get("num_military_factories")))

    expenses_breakdown = {
        "soldiers": soldiers * 5,
        "light_tech": light_tech * 20,
        "heavy_tech": heavy_tech * 50,
        "rockets": r_sm *15 + r_md * 30 + r_hi * 50 + r_vh * 75,
        "military_factories": 0,
    }
    expenses_daily = calculate_daily_expense(
        soldiers, light_tech, heavy_tech, r_sm, r_md, r_hi, r_vh, num_military_factories
    )
    income_breakdown = {
        "base": base_income,
        "taxes": taxes,
        "factories": extra_factory_income,
        "ports": port_income,
        "trade": trade_income,
    }
    net_daily = income_daily - expenses_daily
    if net_daily > 0:
        note = f"Профицит: доходы больше расходов на {net_daily:,} ₽/сутки."
    elif net_daily < 0:
        note = (
            f"Дефицит: расходы больше доходов на {abs(net_daily):,} ₽/сутки. "
            "При отрицательном бюджете более 3 суток — банкротство (стабильность ≤25, "
            "армия −50%, население −10%)."
        )
    else:
        note = "Баланс: доходы равны расходам."
    if stability_penalty:
        note += " Стабильность 25–49: доход фабрик уменьшен вдвое."
    if num_factories > 10:
        note += " Свыше 10 фабрик дополнительный доход не дают."

    return {
        "current": _int(country.get("budget")),
        "income_daily": income_daily,
        "expenses_daily": expenses_daily,
        "net_daily": net_daily,
        "tax_rate": tax_rate,
        "income_bonus": round(bonus + stability_bonus, 4),
        "num_schools": num_schools,
        "num_factories": num_factories,
        "num_military_factories": num_military_factories,
        "num_ports": num_ports,
        "num_trade_deals": num_trade_deals,
        "stability_penalty": stability_penalty,
        "breakdown": {
            "income": income_breakdown,
            "expenses": expenses_breakdown,
        },
        "income_breakdown": income_breakdown,
        "expenses_breakdown": expenses_breakdown,
        "rockets_detail": {
            "r_sm": r_sm * 15,
            "r_md": r_md * 30,
            "r_hi": r_hi * 50,
            "r_vh": r_vh * 75,
        },
        "note": note,
        "why": note,
    }


def _army_breakdown(country: dict[str, Any], war_support: float, support_gov: float) -> dict[str, Any]:
    population = max(0, _int(country.get("population")))
    army = max(0, _int(country.get("army_infantry")))
    max_by_pop = max(0, population - 1)
    free_pop = max(0, population - army - 1)
    limit_percent = _mobilization_percent(war_support, support_gov)
    clamp_active = army > max_by_pop
    clamp_reason = None
    if clamp_active:
        clamp_reason = (
            f"army_clamp: армия ограничена населением − 1 "
            f"(максимум {max_by_pop}, текущая {army})."
        )
    else:
        clamp_reason = _last_army_clamp_reason(str(country.get("name") or ""))

    stability = _float(country.get("stability"), 70.0)
    happiness = _float(country.get("happiness"), support_gov)
    budget = _float(country.get("budget"), 0.0)
    neg_days = _int(country.get("negative_budget_days"))
    status = str(country.get("status") or "active").strip().lower()
    army_cap = int(population * 0.40) if population > 0 else 0
    if status != "active":
        volunteer_rate = 0.0
        volunteers_per_day = 0.0
        volunteer_note = (
            f"Рост армии заморожен: статус «{status}» (добровольцы и дезертирство "
            "идут только у active)."
        )
    else:
        volunteer_rate = volunteer_growth(
            stability, happiness, war_support, support_gov, budget, neg_days
        )
        over_cap = population > 0 and army > army_cap
        if over_cap and volunteer_rate >= 0:
            volunteer_rate = -1.0
        volunteers_per_day = round(max(0.0, volunteer_rate), 2)

        if volunteer_rate < 0:
            volunteer_note = f"Дезертирство: {abs(volunteer_rate):.0f}%/сутки."
        else:
            volunteer_note = (
                f"Добровольцы: {volunteer_rate:.2f}/сутки (накопитель {volunteer_rate:.2f}/12 за тик); "
                f"лимит доли армии 40% населения (сейчас {army}/{population or 0}, максимум {army_cap})."
            )
    note = (
        f"Лимит мобилизации: {limit_percent:.0f}% (ПВ {war_support:.0f}%, ПП {support_gov:.0f}%; "
        f"пороги 80/60/40/20%). {volunteer_note} "
        f"Свободно населения: {free_pop}."
    )
    if clamp_active:
        note += " Сейчас действует ограничение армии по населению (population − 1)."

    return {
        "current": army,
        "population": population,
        "max_by_population": max_by_pop,
        "free_population": free_pop,
        "mobilization_limit_percent": limit_percent,
        "volunteers_per_day": volunteers_per_day,
        "army_share_percent": round(100.0 * army / population, 1) if population > 0 else 0.0,
        "army_cap_40_percent": army_cap,
        "army_accumulator": round(_float(country.get("army_accumulator")), 4),
        "clamped": clamp_active,
        "clamp_reason": clamp_reason,
        "note": note,
        "why": note,
    }


def _stability_breakdown(country: dict[str, Any]) -> dict[str, Any]:
    current = _float(country.get("stability"), 70.0)
    thresholds = [
        {
            "threshold": 80,
            "rule": "≥ 80",
            "effect": "Бонус к доходу +10%, уровень жизни (LS) +2.",
        },
        {
            "threshold": 60,
            "rule": "60–79",
            "effect": "Уровень жизни (LS) +1, без штрафов.",
        },
        {
            "threshold": 50,
            "rule": "50–59",
            "effect": "Обычный режим: без бонусов и штрафов.",
        },
        {
            "threshold": 25,
            "rule": "25–49",
            "effect": "Доход фабрик ×0.5, уровень жизни (LS) −1.",
        },
        {
            "threshold": 0,
            "rule": "< 25",
            "effect": "20% армии дезертирует; при банкротстве стабильность ≤25.",
        },
    ]
    if current >= 80:
        active_effect = "Бонус к доходу +10%, LS +2."
    elif current >= 60:
        active_effect = "LS +1, без штрафов."
    elif current >= 50:
        active_effect = "Обычный режим: без бонусов и штрафов."
    elif current >= 25:
        active_effect = "Доход фабрик уменьшен вдвое (×0.5), LS −1."
    else:
        active_effect = "20% армии дезертирует; критический порог."
    note = f"Текущая стабильность {current:.1f}%: {active_effect} Пороги: 80 / 60 / 50 / 25."
    return {
        "current": current,
        "thresholds": thresholds,
        "active_effect": active_effect,
        "note": note,
        "why": note,
    }


def _happiness_breakdown(country: dict[str, Any]) -> dict[str, Any]:
    current = _float(country.get("happiness"), 50.0)
    components = population_growth_components(country)
    mood = int(components.get("mood", 0))
    thresholds = [
        {"threshold": 80, "rule": "≥ 80", "effect": "Mood +2"},
        {"threshold": 60, "rule": "60–79", "effect": "Mood +1"},
        {"threshold": 40, "rule": "40–59", "effect": "Mood 0"},
        {"threshold": 20, "rule": "20–39", "effect": "Mood −1"},
        {"threshold": 0, "rule": "< 20", "effect": "Mood −2"},
    ]
    note = (
        f"Счастье {current:.1f}% влияет на прирост населения (Mood {mood:+d}) "
        "и используется как поддержка правительства (support_gov) для лимита мобилизации."
    )
    return {
        "current": current,
        "mood": mood,
        "thresholds": thresholds,
        "influences": [
            "Mood в формуле Delta_Pop (пороги 80/60/40/20).",
            "support_gov для мобилизационного лимита (пороги 80/60/40/20).",
        ],
        "note": note,
        "why": note,
    }


def _war_support_breakdown(country: dict[str, Any], support_gov: float) -> dict[str, Any]:
    current = _float(country.get("war_support"), 50.0)
    limit_percent = _mobilization_percent(current, support_gov)
    thresholds = [
        {"threshold": 80, "rule": "≥ 80 (ПВ и ПП)", "effect": "Лимит мобилизации 40%"},
        {"threshold": 60, "rule": "≥ 60 (ПВ и ПП)", "effect": "Лимит мобилизации 30%"},
        {"threshold": 40, "rule": "≥ 40 (ПВ и ПП)", "effect": "Лимит мобилизации 20%"},
        {"threshold": 20, "rule": "≥ 20 (ПВ и ПП)", "effect": "Лимит мобилизации 10%"},
        {"threshold": 0, "rule": "< 20", "effect": "Мобилизация 0%"},
    ]
    note = (
        f"Поддержка войны {current:.1f}% вместе с поддержкой правительства "
        f"({support_gov:.1f}%) даёт лимит мобилизации {limit_percent:.0f}%."
    )
    return {
        "current": current,
        "support_gov": support_gov,
        "mobilization_limit_percent": limit_percent,
        "thresholds": thresholds,
        "influences": [
            "Лимит мобилизации MaxMob = floor(population × Percent_mob).",
            "Пороги 80/60/40/20% одновременно по ПВ и ПП.",
        ],
        "note": note,
        "why": note,
    }


def build_country_breakdown(country: dict[str, Any]) -> dict[str, Any]:
    """Собрать разбивку всех показателей страны для модалки пояснений."""
    country = dict(country or {})
    happiness = _float(country.get("happiness"), 50.0)
    war_support = _float(country.get("war_support"), 50.0)
    population = _population_breakdown(country)
    budget = _budget_breakdown(country)
    army = _army_breakdown(country, war_support, happiness)
    stability = _stability_breakdown(country)
    happiness_info = _happiness_breakdown(country)
    war_support_info = _war_support_breakdown(country, happiness)
    support_gov = {
        "current": happiness,
        "alias_of": "happiness",
        "mobilization_limit_percent": war_support_info["mobilization_limit_percent"],
        "influences": [
            "Используется как поддержка правительства для мобилизационного лимита.",
            "Через Mood влияет на прирост населения.",
        ],
        "note": (
            f"Поддержка правительства = счастье ({happiness:.1f}%); "
            f"вместе с ПВ {war_support:.1f}% лимит мобилизации "
            f"{war_support_info['mobilization_limit_percent']:.0f}%."
        ),
    }
    return {
        "country_name": str(country.get("name") or ""),
        "population": population,
        "budget": budget,
        "army": army,
        "stability": stability,
        "happiness": happiness_info,
        "war_support": war_support_info,
        "support_gov": support_gov,
    }
