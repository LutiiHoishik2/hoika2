"""
core/population.py
Population formulas for WARLORD RP country statistics.
Strictly follows the approved formulas. No approximations.
"""

from __future__ import annotations

import json
import math
import random
from typing import Any

from .military import clamp_army, mobilization_limit_percent


SETTLEMENT_CAPACITY: dict[str, int] = {
    "столица": 200,
    "город": 120,
    "пгт": 90,
    "посёлок": 70,
    "село": 50,
    "деревня": 30,
}
START_SETTLEMENTS: list[dict[str, str]] = [
    {"type": "столица", "name": "Столица"},
    {"type": "пгт", "name": "ПГТ 1"},
    {"type": "пгт", "name": "ПГТ 2"},
]
START_CAPACITY: int = 380


def parse_settlements(value: Any) -> list[Any]:
    """Нормализовать settlements_json (строка/список/объект) в список НП."""
    if value is None:
        return []
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return []
        try:
            value = json.loads(raw)
        except (TypeError, ValueError):
            return []
    if isinstance(value, dict):
        for key in ("objects", "settlements", "items"):
            if isinstance(value.get(key), list):
                return list(value[key])
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return []


def _settlement_kind(value: Any) -> str:
    if isinstance(value, dict):
        sources = [
            str(value.get("type") or value.get("kind") or "").strip().lower(),
            str(value.get("name") or "").strip().lower(),
        ]
    else:
        sources = [str(value or "").strip().lower()]
    for raw in sources:
        if not raw:
            continue
        if "столиц" in raw or raw in ("capital", "столица"):
            return "столица"
        if "пгт" in raw or ("посёл" in raw and "городск" in raw) or ("посел" in raw and "городск" in raw):
            return "пгт"
        if "деревн" in raw or raw in ("derevnya", "derevnia"):
            return "деревня"
        if "посёл" in raw or "посел" in raw or raw in ("poselok", "settlement"):
            return "посёлок"
        if "село" in raw or raw in ("selo", "village"):
            return "село"
        if "город" in raw or raw in ("city", "town", "мегаполис"):
            return "город"
    return ""


def settlement_capacity(value: Any) -> int:
    """Вместимость одного НП по правилам; неизвестный НП считаем посёлком (70)."""
    kind = _settlement_kind(value)
    return SETTLEMENT_CAPACITY.get(kind, SETTLEMENT_CAPACITY["посёлок"])


def calculate_capacity_from_settlements(value: Any) -> int:
    """Сумма вместимости НП; если НП нет — стартовый набор (столица + 2 ПГТ = 380)."""
    items = parse_settlements(value)
    if not items:
        return START_CAPACITY
    return sum(settlement_capacity(item) for item in items)


def start_settlements_json() -> str:
    return json.dumps(START_SETTLEMENTS, ensure_ascii=False)


def calculate_delta_pop(
    act: int,
    life_level_delta: int,
    mood: int,
    event_pop: int,
) -> int:
    """
    Delta_Pop = Act (-2..+3) + LS (-2..+3) + Mood (-3..+2) + Ev (-3..+2).
    Hard limit: max(-10, min(10, Delta_Pop)).
    """
    delta_pop = act + life_level_delta + mood + event_pop
    return max(-10, min(10, delta_pop))


ACTIVE_COUNTRY_STATUS = "active"


def _clamp_int(value: Any, low: int, high: int) -> int:
    try:
        num = int(round(float(value)))
    except (TypeError, ValueError):
        num = 0
    return max(low, min(high, num))


def is_population_active(data: dict[str, Any]) -> bool:
    """Рост населения идёт только у активных стран; inactive/afk — заморозка."""
    status = str(data.get("status") or ACTIVE_COUNTRY_STATUS).strip().lower()
    return status == ACTIVE_COUNTRY_STATUS


def population_growth_components(data: dict[str, Any]) -> dict[str, int]:
    """Компоненты Delta_Pop из имеющихся показателей страны.

    Act (-2..+3): активность (active = +1, иначе 0);
    LS (-2..+3): дельта уровня жизни по стабильности;
    Mood (-3..+2): настроение по счастью/поддержке правительства;
    Ev (-3..+2): эффект события (поле event_pop, по умолчанию 0).
    """
    act = 1 if is_population_active(data) else 0

    stability = float(data.get("stability", 70) or 0)
    if stability >= 80:
        life_level_delta = 2
    elif stability >= 60:
        life_level_delta = 1
    elif stability >= 40:
        life_level_delta = 0
    elif stability >= 25:
        life_level_delta = -1
    else:
        life_level_delta = -2

    happiness = float(data.get("happiness", data.get("support_gov", 50)) or 0)
    if happiness >= 80:
        mood = 2
    elif happiness >= 60:
        mood = 1
    elif happiness >= 40:
        mood = 0
    elif happiness >= 20:
        mood = -1
    else:
        mood = -2

    return {
        "act": _clamp_int(act, -2, 3),
        "life_level_delta": _clamp_int(life_level_delta, -2, 3),
        "mood": _clamp_int(mood, -3, 2),
        "event_pop": _clamp_int(data.get("event_pop", 0), -3, 2),
    }


def apply_population_tick(
    data: dict[str, Any],
    act: int = 0,
    life_level_delta: int = 0,
    mood: int = 0,
    event_pop: int = 0,
    cap_total: int | None = None,
) -> dict[str, Any]:
    """
    Apply one population tick (1 of 12 per day) to country data.
    Delta_Pop = clamp(Act+LS+Mood+Ev, -10..+10); при Delta_Pop == 0 и свободной
    вместимости — минимум +1. Накопитель: pop_accumulator += Delta_Pop / 12,
    при >= 1 — population += 1. Для inactive/afk — заморозка (Delta_Pop = 0).
    """
    data["delta_pop"] = 0
    if not is_population_active(data):
        return data

    population = max(0, int(data.get("population", 0) or 0))
    if cap_total is None:
        cap_total = max(300, population * 3)
    delta_pop = calculate_delta_pop(act, life_level_delta, mood, event_pop)

    free_capacity = cap_total <= 0 or population < cap_total
    if not free_capacity:
        # Вместимость исчерпана: рост не положительный
        delta_pop = min(0, delta_pop)
    elif delta_pop == 0:
        # Свободная вместимость есть — минимальный прирост +1
        delta_pop = 1

    data["delta_pop"] = delta_pop
    eps = 1e-9
    pop_accumulator = float(data.get("pop_accumulator", 0.0) or 0.0) + delta_pop / 12.0

    whole = 0
    if pop_accumulator >= 1.0 - eps:
        whole = int(pop_accumulator + eps)
        pop_accumulator = max(0.0, pop_accumulator - whole)
    elif pop_accumulator <= -1.0 + eps:
        whole = -int(-pop_accumulator + eps)
        pop_accumulator = min(0.0, pop_accumulator - whole)
    if abs(pop_accumulator) < eps:
        pop_accumulator = 0.0
    if whole != 0:
        new_population = max(0, population + whole)
        if whole > 0 and cap_total > 0:
            new_population = min(new_population, cap_total)
        data["population"] = new_population

    data["pop_accumulator"] = pop_accumulator
    return data


def apply_mobilization(
    data: dict[str, Any],
    request: int,
    support_war: int,
    support_gov: int,
) -> dict[str, Any]:
    """
    Max percent: PV/PP >= 80 -> 40%, >=60 -> 30%, >=40 -> 20%, >=20 -> 10%, else 0%.
    MaxMob = floor(population * Percent_mob).
    N = min(request, MaxMob, population - soldiers - 1).
    population -= N, soldiers += N. После расчёта действует clamp_army.
    """
    percent_mob = mobilization_limit_percent(support_war, support_gov)
    population = max(0, int(data.get("population", 0) or 0))
    soldiers = max(0, int(data.get("soldiers", data.get("army_infantry", 0)) or 0))
    max_mob = math.floor(population * percent_mob)
    free_for_mob = max(0, population - soldiers - 1)
    n = max(0, min(int(request or 0), max_mob, free_for_mob))

    data["population"] = population - n
    data["soldiers"] = soldiers + n
    data = clamp_army(data, support_war, support_gov)
    data["army_infantry"] = data["soldiers"]

    return data


def apply_cataclysm(
    data: dict[str, Any],
    quarantine_played: bool = False,
) -> dict[str, Any]:
    """
    Loss = floor(population * random(0.03, 0.10)).
    If quarantine played: Loss = floor(Loss / 2).
    """
    loss = math.floor(data.get("population", 0) * random.uniform(0.03, 0.10))
    if quarantine_played:
        loss = math.floor(loss / 2)
    data["population"] = max(0, data.get("population", 0) - loss)
    return data


def calculate_capacity(
    capital: int = 1,
    pgt: int = 0,
    cities: int = 0,
    villages: int = 0,
    selo: int = 0,
    poselok: int = 0,
) -> int:
    """
    Cap_total = 200 (capital) + PGT*90 + Cities*120 + Villages*30 + Selo*50 + Poselok*70.
    """
    return (
        capital * 200
        + pgt * 90
        + cities * 120
        + villages * 30
        + selo * 50
        + poselok * 70
    )
