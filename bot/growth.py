"""
Формула роста населения (раздел 6 ТЗ).
Только для активных стран. Минимум +1/день, максимум +50/день.
"""
from __future__ import annotations

import json
from typing import Any

from .config import (
    POPULATION_GROWTH_RATE,
    POPULATION_GROWTH_MIN,
    POPULATION_GROWTH_MAX,
    POPULATION_STAGNATION_DAYS,
    INFRA_CITY,
    INFRA_PGT,
    INFRA_SETTLEMENT,
    INFRA_VILLAGE,
    INFRA_HOSPITAL,
    INFRA_SCHOOL,
    FROZEN_STATUSES,
)
from .db import safe_get


def _json_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    try:
        return json.loads(value)
    except Exception:
        return []


def _infra_capacity(country: dict[str, Any]) -> int:
    """Считать вместимость от инфраструктуры: НП + здания."""
    total = 0
    settlements = _json_list(safe_get(country, "settlements_json"))
    for s in settlements:
        name = str(safe_get(s, "name", "") if isinstance(s, dict) else s).lower()
        if "город" in name or "столица" in name or "мегаполис" in name:
            total += INFRA_CITY
        elif "пгт" in name:
            total += INFRA_PGT
        elif "посёл" in name:
            total += INFRA_SETTLEMENT
        elif "село" in name:
            total += INFRA_VILLAGE
        elif "деревн" in name:
            total += INFRA_VILLAGE
        else:
            total += INFRA_SETTLEMENT

    industry = _json_list(safe_get(country, "industry_json"))
    for ind in industry:
        name = str(safe_get(ind, "name", "") if isinstance(ind, dict) else ind).lower()
        if "больниц" in name:
            total += INFRA_HOSPITAL
        elif "школ" in name or "университет" in name:
            total += INFRA_SCHOOL

    return total


def calculate_capacity(country: dict[str, Any]) -> int:
    """
    population_capacity = сумма вместимости только НП (без зависимости от населения).
    Столица 200, город 120, ПГТ 90, посёлок 70, село 50, деревня 30.
    Если settlements_json пуст — стартовый набор: столица + 2 ПГТ = 380.
    """
    from core.population import calculate_capacity_from_settlements

    return calculate_capacity_from_settlements(safe_get(country, "settlements_json"))


def calculate_growth(country: dict[str, Any]) -> int:
    """
    Формула роста населения:
    growth_cap = capacity - population
    if growth_cap <= 0: growth = 0
    else:
        raw = growth_cap * 0.02
        growth = max(1, int(raw))   # минимум +1
        growth = min(growth, 50)    # максимум +50/день
    Только для active. Для inactive/afk/neutral — рост 0.
    """
    status = str(safe_get(country, "status") or "active")
    if status in ("inactive", "afk", "neutral", "anreg", "unreg", "data_error", "not_accepted"):
        return 0

    pop = int(safe_get(country, "population") or 0)
    capacity = calculate_capacity(country)
    growth_cap = capacity - pop
    if growth_cap <= 0:
        return 0

    raw = growth_cap * POPULATION_GROWTH_RATE
    growth = max(POPULATION_GROWTH_MIN, int(raw))
    growth = min(growth, POPULATION_GROWTH_MAX)
    return growth


def should_warn_stagnation(country: dict[str, Any], stagnant_days: int) -> bool:
    """True если активная страна не растёт stagnant_days дней подряд."""
    status = str(safe_get(country, "status") or "active")
    if status != "active":
        return False
    return stagnant_days >= POPULATION_STAGNATION_DAYS
