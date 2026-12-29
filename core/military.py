"""
core/military.py
Army, stability, and technology formulas for WARLORD RP.
Strictly follows the approved formulas. No approximations.
"""

from __future__ import annotations

import math
from typing import Any


def mobilization_limit_percent(
    support_war: float | int,
    support_gov: float | int,
) -> float:
    """Максимальная доля армии от населения по ПВ/ПП (40/30/20/10/0%)."""
    ws = float(support_war or 0)
    sg = float(support_gov or 0)
    if ws >= 80 and sg >= 80:
        return 0.40
    if ws >= 60 and sg >= 60:
        return 0.30
    if ws >= 40 and sg >= 40:
        return 0.20
    if ws >= 20 and sg >= 20:
        return 0.10
    return 0.0


def volunteer_growth(
    stability: float | int,
    happiness: float | int,
    war_support: float | int,
    support_gov: float | int,
    budget: float | int,
    negative_budget_days: int,
) -> float:
    """Суточная ставка добровольцев (дробная, 0..+1) или отрицательный процент
    дезертирства за сутки (-5 при стабильности <25, -20 при минусе бюджета >=3 дней).

    Рост намеренно редкий: планировщик копит дробную ставку в army_accumulator
    (по /12 за тик) и переводит в солдат только целые единицы.
    """
    stab = float(stability if stability is not None else 0)
    happy = float(happiness if happiness is not None else 0)
    war = float(war_support if war_support is not None else 0)
    gov = float(support_gov if support_gov is not None else 0)
    budget_val = float(budget if budget is not None else 0)
    neg_days = int(negative_budget_days or 0)

    if budget_val < 0 and neg_days <= 0:
        neg_days = 1
    if neg_days >= 3:
        return -20.0
    if stab < 25:
        return -5.0

    # Отрицательный бюджет: добровольцев нет
    if budget_val < 0 or neg_days >= 1:
        return 0.0
    # Низкая поддержка войны/правительства: добровольцев нет
    if war < 20 or gov < 20:
        return 0.0

    if stab >= 80:
        if happy >= 70:
            if war >= 80 and gov >= 80:
                rate = 1.0   # верхняя граница: не больше +1/сутки
            else:
                rate = 0.5   # +1 раз в 2 суток
        else:
            rate = 0.25      # +1 раз в 4 суток
    elif stab >= 60:
        rate = 0.25          # +1 раз в 3–5 суток (в среднем раз в 4 суток)
    else:
        rate = 0.0           # стабильность 25–59: прироста нет
    return max(0.0, min(1.0, rate))


def mark_army_reduction(data: dict[str, Any], reason: str) -> None:
    """Запомнить причину уменьшения армии для changes_log."""
    reasons = data.get("_army_reduction_reasons")
    if not isinstance(reasons, list):
        reasons = []
    if reason not in reasons:
        reasons.append(reason)
    data["_army_reduction_reasons"] = reasons
    data["_army_reduction_reason"] = "+".join(reasons)


def clamp_army(
    data: dict[str, Any],
    support_war: float | int | None = None,
    support_gov: float | int | None = None,
) -> dict[str, Any]:
    """Ограничить армию только при реальном превышении: soldiers <= population - 1.

    Мобилизационный лимит (40/30/20/10/0%) применяется только к приросту N
    при мобилизации, а не к уже существующей армии. Параметры support_*
    оставлены для обратной совместимости вызовов.
    """
    population = max(0, int(data.get("population", 0) or 0))
    soldiers = max(
        0, int(data.get("soldiers", data.get("army_infantry", 0)) or 0)
    )
    max_by_pop = max(0, population - 1)
    clamped = soldiers if soldiers <= max_by_pop else max_by_pop
    if clamped < soldiers:
        data["_army_clamped"] = True
        mark_army_reduction(data, "army_clamp")
    data["soldiers"] = clamped
    data["army_infantry"] = clamped
    return data


def apply_stability_change(
    data: dict[str, Any],
    delta_st: float,
    *,
    apply_rebellion: bool = True,
) -> dict[str, Any]:
    """
    new_stability = min(100, max(0, current_stability + Delta_ST)).
    If new_stability < 25: soldiers_to_rebels = floor(soldiers * 0.2), soldiers -= rebels.
    If 25 <= new_stability <= 49: factory income penalty applied by caller (income_factories * 0.5).
    apply_rebellion=False — только пересчитать стабильность/флаг штрафа (дезертирство
    применяет планировщик по суточной формуле).
    """
    data["stability"] = min(100, max(0, data.get("stability", 70) + delta_st))

    if data["stability"] < 25:
        if apply_rebellion:
            soldiers = max(
                0, int(data.get("soldiers", data.get("army_infantry", 0)) or 0)
            )
            rebels = math.floor(soldiers * 0.2)
            new_soldiers = max(0, soldiers - rebels)
            data["soldiers"] = new_soldiers
            data["army_infantry"] = new_soldiers
            if new_soldiers < soldiers:
                mark_army_reduction(data, "desertion")
        data["stability_penalty_active"] = False  # critical stability handled via rebels/desertion
    elif 25 <= data["stability"] <= 49:
        data["stability_penalty_active"] = True  # caller halves factory income
    else:
        data["stability_penalty_active"] = False

    if "population" in data:
        data = clamp_army(data)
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
