"""
core/events.py
Events, special operations, colonization, and building/research limits for WARLORD RP.
Strictly follows the approved formulas. No approximations.
"""

from __future__ import annotations

import math
import random
from typing import Any


# ---------------------------------------------------------------------------
# Event delta table
# ---------------------------------------------------------------------------
EVENT_DELTAS: dict[str, dict[str, int | tuple[int, int]]] = {
    "victory": {
        "pop_range": (1, 2),
        "st": 5,
        "pv": 2,
        "pp": 2,
    },
    "defeat": {
        "pop_range": (-2, -1),
        "st": -5,
        "pv": -3,
        "pp": -2,
    },
    "terror": {
        "pop_range": (-3, -1),
        "st": -15,
        "pv": 0,
        "pp": -5,
    },
    "famine": {
        "pop_range": (-2, -1),
        "st": -10,
        "pv": -2,
        "pp": -5,
    },
    "refugees": {
        "pop_range": (1, 2),
        "st": 0,
        "pv": 0,
        "pp": 0,
    },
    "social_object": {
        "pop_range": (0, 0),
        "st": 5,
        "pv": 0,
        "pp": 1,
    },
    "holiday": {
        "pop_range": (0, 0),
        "st": 5,
        "pv": 1,
        "pp": 2,
    },
    "high_tax": {
        "pop_range": (0, 0),
        "st": -5,
        "pv": -1,
        "pp": -2,
    },
    "colonize": {
        "pop_range": (0, 0),
        "st": 5,
        "pv": 0,
        "pp": 1,
    },
}


def apply_event(
    data: dict[str, Any],
    event_type: str,
) -> dict[str, Any]:
    """
    Apply an automatic event to country data.
    Modifies population, stability, support_war (PV), support_gov (PP).
    """
    if event_type not in EVENT_DELTAS:
        return data

    evt = EVENT_DELTAS[event_type]

    pop_lo, pop_hi = evt["pop_range"]
    delta_pop = random.randint(pop_lo, pop_hi) if pop_lo <= pop_hi else 0
    delta_st = evt["st"]
    delta_pv = evt["pv"]
    delta_pp = evt["pp"]

    data["population"] = max(0, data.get("population", 0) + delta_pop)
    data["stability"] = min(100, max(0, data.get("stability", 70) + delta_st))
    war_support = data.get("support_war", data.get("war_support", 50))
    support_gov = data.get("support_gov", data.get("happiness", 50))
    data["support_war"] = min(100, max(0, war_support + delta_pv))
    data["war_support"] = data["support_war"]
    data["support_gov"] = min(100, max(0, support_gov + delta_pp))
    data["happiness"] = data["support_gov"]

    # Critical stability rebels
    if data["stability"] < 25:
        soldiers = data.get("soldiers", data.get("army_infantry", 0))
        rebels = math.floor(soldiers * 0.2)
        data["soldiers"] = max(0, soldiers - rebels)
        data["army_infantry"] = data["soldiers"]

    return data


# ---------------------------------------------------------------------------
# Special operations
# ---------------------------------------------------------------------------
def calculate_specop_chance(
    reconnaissance: bool = False,
    agentura: bool = False,
    specnaz: bool = False,
    guard: bool = False,
    emergency_mode: bool = False,
) -> int:
    """
    Chance = 50 + P_mod
    P_mod = (+15 recon, +10 agentura, +10 specnaz, -20 guard, -15 emergency mode)
    """
    mod = 0
    if reconnaissance:
        mod += 15
    if agentura:
        mod += 10
    if specnaz:
        mod += 10
    if guard:
        mod -= 20
    if emergency_mode:
        mod -= 15
    return 50 + mod


def resolve_specop(
    chance: int,
) -> str:
    """
    Roll = random(1, 100).
    <= 30: Fail (group lost).
    31-60: Partial success (50% losses, task partially completed).
    61-100: Full success.
    """
    roll = random.randint(1, 100)
    if roll <= 30:
        return "fail"
    elif roll <= 60:
        return "partial"
    else:
        return "full"


# ---------------------------------------------------------------------------
# Colonization
# ---------------------------------------------------------------------------
def calculate_colonization_limit(area: int) -> int:
    """
    T_max = max(1, 10 - floor(Area / 5)).
    """
    return max(1, 10 - math.floor(area / 5))


# ---------------------------------------------------------------------------
# Building and research limits
# ---------------------------------------------------------------------------
MAX_BUILD_SLOTS = 3
MAX_NP_SLOTS = 2
MAX_RES_SLOTS = 2


def can_build(
    build_slots_used: int,
    np_slots_used: int,
    is_building: bool,
    cost: int,
    budget: int,
) -> tuple[bool, str]:
    """
    Check if a building can be started.
    Returns (ok, message).
    """
    if is_building:
        if build_slots_used >= MAX_BUILD_SLOTS:
            return False, f"Build slots limit ({MAX_BUILD_SLOTS}) reached."
    else:
        if np_slots_used >= MAX_NP_SLOTS:
            return False, f"NP/road slots limit ({MAX_NP_SLOTS}) reached."

    if budget < cost:
        return False, f"Not enough budget: need {cost}, have {budget}."

    return True, "OK"


def spend_budget(
    budget: int,
    cost: int,
) -> tuple[bool, int]:
    """
    Spend budget at construction start. Money is not returned.
    Returns (ok, new_budget).
    """
    if budget < cost:
        return False, budget
    return True, budget - cost


def can_research(
    res_slots_used: int,
) -> tuple[bool, str]:
    """
    Check if research can be started.
    Returns (ok, message).
    """
    if res_slots_used >= MAX_RES_SLOTS:
        return False, f"Research slots limit ({MAX_RES_SLOTS}) reached."
    return True, "OK"
