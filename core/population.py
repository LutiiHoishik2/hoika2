"""
core/population.py
Population formulas for WARLORD RP country statistics.
Strictly follows the approved formulas. No approximations.
"""

from __future__ import annotations

import math
import random
from typing import Any

from .military import clamp_army, mobilization_limit_percent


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


def apply_population_tick(
    data: dict[str, Any],
    act: int = 0,
    life_level_delta: int = 0,
    mood: int = 0,
    event_pop: int = 0,
    cap_total: int = 200,
) -> dict[str, Any]:
    """
    Apply one population tick (1 of 12 per day) to country data.
    Returns updated data dict.
    """
    delta_pop = calculate_delta_pop(act, life_level_delta, mood, event_pop)

    # Capacity limit: if population > Cap_total, LS -= 1 and Delta_Pop = min(0, Delta_Pop)
    if data.get("population", 0) > cap_total:
        data["life_level"] = data.get("life_level", 50) - 1
        delta_pop = min(0, delta_pop)

    tick_pop = math.floor(delta_pop / 12)
    remainder = delta_pop % 12
    pop_accumulator = data.get("pop_accumulator", 0.0) + remainder

    while pop_accumulator >= 1.0:
        data["population"] = data.get("population", 0) + 1
        pop_accumulator -= 1.0

    while pop_accumulator <= -1.0:
        data["population"] = max(0, data.get("population", 0) - 1)
        pop_accumulator += 1.0

    data["population"] = max(0, data.get("population", 0) + tick_pop)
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
