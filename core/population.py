"""
core/population.py
Population formulas for WARLORD RP country statistics.
Strictly follows the approved formulas. No approximations.
"""

from __future__ import annotations

import math
import random
from typing import Any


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
    Mobilization available if PV >= 30 and PP >= 30.
    Max percent: PV/PP >= 80 -> 40%, >=60 -> 30%, >=40 -> 20%, >=20 -> 10%, else 0%.
    MaxMob = floor(population * Percent_mob).
    N = min(request, MaxMob).
    population -= N, soldiers += N. Limit: soldiers <= population.
    """
    if support_war < 30 or support_gov < 30:
        return data

    if support_war >= 80 and support_gov >= 80:
        percent_mob = 0.40
    elif support_war >= 60 and support_gov >= 60:
        percent_mob = 0.30
    elif support_war >= 40 and support_gov >= 40:
        percent_mob = 0.20
    elif support_war >= 20 and support_gov >= 20:
        percent_mob = 0.10
    else:
        percent_mob = 0.0

    max_mob = math.floor(data.get("population", 0) * percent_mob)
    n = min(request, max_mob)
    n = max(n, 0)

    data["population"] = max(0, data.get("population", 0) - n)
    data["soldiers"] = data.get("soldiers", data.get("army_infantry", 0)) + n

    # soldiers cannot exceed population
    if data["soldiers"] > data["population"]:
        overflow = data["soldiers"] - data["population"]
        data["soldiers"] -= overflow
        data["population"] += overflow
        n -= overflow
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
