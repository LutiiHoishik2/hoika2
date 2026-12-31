"""
core/economy.py
All economic formulas for WARLORD RP country statistics.
Strictly follows the approved formulas. No approximations.
"""

from __future__ import annotations

import math
from typing import Any

from .military import clamp_army, mark_army_reduction


FACTORY_INCOME_TABLE: list[int] = [500, 450, 400, 350, 300, 250, 200, 150, 100, 50]
# Базовый доход 1000 ВР — это две стартовые фабрики (2-я и последующие
# дополнительные фабрики дают убывающий доход из хвоста таблицы).
EXTRA_FACTORY_INCOME_TABLE: list[int] = [400, 350, 300, 250, 200, 150, 100, 50]

TICKS_PER_DAY = 12

TAX_LEVEL_RATES: dict[str, float] = {
    "низкий": 0.5, "низкая": 0.5, "low": 0.5,
    "средний": 1.0, "средняя": 1.0, "medium": 1.0,
    "высокий": 1.5, "высокая": 1.5, "high": 1.5,
}


START_NUM_FACTORIES = 2
START_NUM_MIL_FACTORIES = 1
START_INDUSTRY_JSON = '{"factory": 2, "military_factory": 1}'


def start_industry_json() -> str:
    """Стартовый набор индустрии новой страны: 2 фабрики + 1 военный завод."""
    return START_INDUSTRY_JSON


START_INDUSTRY_BACKFILL_SQL = """
UPDATE countries
SET num_factories = ?, num_military_factories = ?, industry_json = ?
WHERE COALESCE(num_factories, 0) <= 0
  AND COALESCE(num_military_factories, 0) <= 0
  AND (industry_json IS NULL OR TRIM(industry_json) IN ('', '[]', '{}', 'null'))
"""


def start_industry_backfill_params() -> tuple[int, int, str]:
    """Параметры для backfill стартовой индустрии (2 фабрики + 1 военный завод)."""
    return START_NUM_FACTORIES, START_NUM_MIL_FACTORIES, start_industry_json()


def backfill_start_industry_sync(conn: Any) -> int:
    """Проставить стартовую индустрию существующим странам без неё (sync sqlite3)."""
    try:
        cur = conn.execute(START_INDUSTRY_BACKFILL_SQL, start_industry_backfill_params())
        return int(cur.rowcount or 0)
    except Exception:  # noqa: BLE001
        return 0


def resolve_tax_rate(data: dict[str, Any]) -> float:
    """Числовая налоговая ставка из tax_rate или текстового tax_level."""
    raw_rate = data.get("tax_rate")
    if raw_rate is not None:
        try:
            return float(raw_rate)
        except (TypeError, ValueError):
            pass
    level = str(data.get("tax_level") or "").strip().lower()
    if level in TAX_LEVEL_RATES:
        return TAX_LEVEL_RATES[level]
    if level.startswith("низ"):
        return 0.5
    if level.startswith("выс"):
        return 1.5
    if level.startswith("сред"):
        return 1.0
    try:
        return float(level.replace(",", "."))
    except (TypeError, ValueError):
        return 1.0


def _stability_float(value: Any, default: float = 70.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def calculate_income_bonus(
    num_schools: int,
    stability: float,
) -> float:
    """
    B (для дохода фабрик/портов) = min(0.15, 0.05 * num_schools)
        - (0.50 if 25 <= stability <= 49 else 0)
    Бонус стабильности 80+ (+10% ко всему доходу) считается отдельно:
    calculate_stability_income_bonus().
    """
    stab = _stability_float(stability)
    school_bonus = min(0.15, 0.05 * max(0, int(num_schools or 0)))
    stability_penalty = 0.50 if 25 <= stab <= 49 else 0.0
    return school_bonus - stability_penalty


def calculate_stability_income_bonus(stability: float) -> float:
    """Стабильность 80–100%: +10% ко всему доходу страны."""
    return 0.10 if _stability_float(stability) >= 80 else 0.0


def calculate_base_factory_income(num_factories: int) -> int:
    """Базовый доход от стартовых фабрик: 2 фабрики = 1000 ВР, 1 = 500, 0 = 0."""
    n = max(0, int(num_factories or 0))
    if n >= START_NUM_FACTORIES:
        return 1000
    if n == 1:
        return 500
    return 0


def calculate_extra_factory_income(num_factories: int) -> int:
    """Доход дополнительных фабрик сверх двух стартовых (3-я = 400, ...)."""
    n = max(0, int(num_factories or 0))
    extra_count = max(0, n - START_NUM_FACTORIES)
    extra_sum = 0
    for i in range(extra_count):
        if i < len(EXTRA_FACTORY_INCOME_TABLE):
            extra_sum += EXTRA_FACTORY_INCOME_TABLE[i]
    return extra_sum


def calculate_factory_income(num_factories: int, bonus: float) -> int:
    """
    Доход фабрик = (база 2 стартовых фабрик = 1000 + доп. фабрики 400/350/...)
                   * (1 + B).
    Итого 0 фабрик = 0, 1 = 500, 2 = 1000, 3 = 1400, 4 = 1750 и т.д.
    """
    raw = calculate_base_factory_income(num_factories) + calculate_extra_factory_income(num_factories)
    return math.floor(raw * (1 + bonus))


def calculate_port_income(num_ports: int, bonus: float) -> int:
    """
    P = (num_ports * 300) * (1 + B)
    """
    return math.floor((num_ports * 300) * (1 + bonus))


def calculate_daily_income(
    population: int,
    tax_rate: float,
    factory_income: int,
    port_income: int,
    num_trade_deals: int,
    stability_bonus: float = 0.0,
) -> int:
    """
    Income = (population * (3 + tax_rate) + F_sum + P + num_trade_deals * 250)
             * (1 + stability_bonus)

    F_sum уже включает базовые 1000 ВР за две стартовые фабрики
    (см. calculate_factory_income) — отдельно 1000 не прибавляется.
    """
    total = (
        population * (3 + tax_rate) + factory_income + port_income
        + num_trade_deals * 250
    )
    return math.floor(total * (1 + stability_bonus))


def calculate_daily_expense(
    soldiers: int,
    light_tech: int,
    heavy_tech: int,
    r_sm: int,
    r_md: int,
    r_hi: int,
    r_vh: int,
    num_military_factories: int = 0,
) -> int:
    """
    Expense = soldiers*5 + light_tech*20 + heavy_tech*50
              + r_sm*15 + r_md*30 + r_hi*50 + r_vh*75

    Содержания военных заводов нет (rules.txt, [6] ЭКОНОМИКА).
    Параметр num_military_factories оставлен для обратной совместимости.
    """
    return math.floor(
        soldiers * 5
        + light_tech * 20
        + heavy_tech * 50
        + r_sm * 15
        + r_md * 30
        + r_hi * 50
        + r_vh * 75
    )


def apply_tick_income(
    budget: int,
    income_accumulator: float,
    daily_income: int,
) -> tuple[int, float]:
    """
    tick_income = math.floor(Income / 12).
    Remainder per tick = (Income % 12) / 12 -> added to income_accumulator.
    If accumulator >= 1: add 1 to budget, subtract 1 from accumulator.
    """
    tick_income = math.floor(daily_income / TICKS_PER_DAY)
    remainder_per_tick = (daily_income % TICKS_PER_DAY) / TICKS_PER_DAY
    income_accumulator += remainder_per_tick

    while income_accumulator >= 1.0:
        budget += 1
        income_accumulator -= 1.0

    return budget + tick_income, income_accumulator


def apply_tick_expense(
    budget: int,
    expense_accumulator: float,
    daily_expense: int,
) -> tuple[int, float]:
    """
    tick_expense = math.floor(Expense / 12).
    Remainder per tick = (Expense % 12) / 12 -> added to expense_accumulator.
    If accumulator >= 1: subtract 1 from budget, subtract 1 from accumulator.
    """
    tick_expense = math.floor(daily_expense / TICKS_PER_DAY)
    remainder_per_tick = (daily_expense % TICKS_PER_DAY) / TICKS_PER_DAY
    expense_accumulator += remainder_per_tick

    while expense_accumulator >= 1.0:
        budget -= 1
        expense_accumulator -= 1.0

    return budget - tick_expense, expense_accumulator


def apply_economy_tick(
    data: dict[str, Any],
) -> dict[str, Any]:
    """
    Apply one economy tick (1 of 12 per day) to country data.
    Returns updated data dict.
    """
    stability = data.get("stability", 70)
    bonus = calculate_income_bonus(
        data.get("num_schools", 0),
        stability,
    )

    factory_income = calculate_factory_income(
        data.get("num_factories", 0),
        bonus,
    )
    # Штраф стабильности 25-49: доходы от фабрик пополам
    if data.get("stability_penalty_active"):
        factory_income = math.floor(factory_income * 0.5)
    port_income = calculate_port_income(
        data.get("num_ports", 0),
        bonus,
    )

    daily_income = calculate_daily_income(
        data.get("population", 0),
        resolve_tax_rate(data),
        factory_income,
        port_income,
        data.get("num_trade_deals", 0),
        stability_bonus=calculate_stability_income_bonus(stability),
    )

    soldiers = data.get("soldiers")
    if soldiers is None:
        soldiers = data.get("army_infantry", 0)
    daily_expense = calculate_daily_expense(
        soldiers,
        data.get("light_tech", 0),
        data.get("heavy_tech", 0),
        data.get("r_sm", 0),
        data.get("r_md", 0),
        data.get("r_hi", 0),
        data.get("r_vh", 0),
        int(data.get("num_military_factories", 0) or 0),
    )

    budget, income_acc = apply_tick_income(
        data.get("budget", 0),
        data.get("income_accumulator", 0.0),
        daily_income,
    )
    budget, expense_acc = apply_tick_expense(
        budget,
        data.get("expense_accumulator", 0.0),
        daily_expense,
    )

    data["budget"] = budget
    data["income_daily"] = daily_income
    data["expenses_daily"] = daily_expense
    data["income_accumulator"] = income_acc
    data["expense_accumulator"] = expense_acc
    return data


def apply_bankruptcy(data: dict[str, Any]) -> dict[str, Any]:
    """
    If balance < 0 for more than 3 days:
      stability = min(stability, 25)
      soldiers = floor(soldiers * 0.5)
      population = floor(population * 0.9)
    """
    if data.get("negative_budget_days", 0) > 3:
        data["stability"] = min(data.get("stability", 70), 25)
        raw_soldiers = data.get("soldiers")
        if raw_soldiers is None:
            raw_soldiers = data.get("army_infantry", 0)
        soldiers = max(0, int(raw_soldiers or 0))
        new_soldiers = math.floor(soldiers * 0.5)
        data["soldiers"] = new_soldiers
        data["army_infantry"] = new_soldiers
        if new_soldiers < soldiers:
            mark_army_reduction(data, "bankruptcy")
        data["population"] = math.floor(data.get("population", 0) * 0.9)
        data = clamp_army(data)
        data["negative_budget_days"] = 0
    return data


def check_afk_budget_limit(
    budget: int,
    afk_budget_start: int,
    afk_income_daily: int,
) -> int:
    """
    AFK: Max budget = afk_budget_start + (3 * Income_daily).
    If budget exceeds this, excess is removed (burned).
    """
    max_budget = afk_budget_start + (3 * afk_income_daily)
    if budget > max_budget:
        budget = max_budget
    return budget
