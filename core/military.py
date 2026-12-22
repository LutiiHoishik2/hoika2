"""
core/military.py
Army, stability, and technology formulas for WARLORD RP.
Strictly follows the approved formulas. No approximations.
"""

from __future__ import annotations

import math
from typing import Any


def apply_stability_change(
    data: dict[str, Any],
    delta_st: float,
) -> dict[str, Any]:
    """
    new_stability = min(100, max(0, current_stability + Delta_ST)).
    If new_stability < 25: soldiers_to_rebels = floor(soldiers * 0.2), soldiers -= rebels.
    If 25 <= new_stability <= 49: factory income penalty applied by caller (income_factories * 0.5).
    """
    data["stability"] = min(100, max(0, data.get("stability", 70) + delta_st))

    if data["stability"] < 25:
        soldiers = data.get("soldiers", data.get("army_infantry", 0))
        rebels = math.floor(soldiers * 0.2)
        data["soldiers"] = max(0, soldiers - rebels)
        data["stability_penalty_active"] = False  # critical stability handled via rebels
    elif 25 <= data["stability"] <= 49:
        data["stability_penalty_active"] = True  # caller halves factory income
    else:
        data["stability_penalty_active"] = False

    return data


def get_tech_ratio(
    tech_stock: int,
    soldiers: int,
) -> float:
    """
    Tech_Ratio = tech_stock / (soldiers * 10). If soldiers > 0.
    """
    if soldiers <= 0:
        return 0.0
    return tech_stock / (soldiers * 10)


def get_tech_ratio_bonus(tech_stock: int, soldiers: int) -> float:
    """
    Returns combat efficiency multiplier based on Tech_Ratio:
      > 1.0: +10% (1.10)
      0.5-1.0: normal (1.00)
      0.2-0.5: -10% (0.90)
      < 0.2: -25% (0.75)
    """
    ratio = get_tech_ratio(tech_stock, soldiers)
    if ratio > 1.0:
        return 1.10
    elif ratio >= 0.5:
        return 1.00
    elif ratio >= 0.2:
        return 0.90
    else:
        return 0.75


def weekly_production(num_military_factories: int) -> dict[str, int]:
    """
    Prod_Light = num_military_factories * 5
    Prod_Mortar = num_military_factories * 10
    Prod_Small = num_military_factories * 50
    """
    return {
        "light_tech": num_military_factories * 5,
        "mortar": num_military_factories * 10,
        "small_arms": num_military_factories * 50,
    }


def check_rvah_limit(r_vh: int) -> bool:
    """
    Missiles of very high distance: max 20 units.
    Returns True if within limit.
    """
    return r_vh <= 20
