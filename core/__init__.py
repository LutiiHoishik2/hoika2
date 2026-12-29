"""
core/__init__.py
Ядро WARLORD RP — бизнес-логика расчёта статистики стран.
"""

from .db_manager import CountryDB
from .economy import (
    apply_economy_tick,
    apply_bankruptcy,
    check_afk_budget_limit,
    calculate_income_bonus,
    calculate_stability_income_bonus,
    calculate_factory_income,
    calculate_port_income,
    calculate_daily_income,
    calculate_daily_expense,
    apply_tick_income,
    apply_tick_expense,
)
from .population import (
    apply_population_tick,
    apply_mobilization,
    apply_cataclysm,
    calculate_delta_pop,
    calculate_capacity,
)
from .military import (
    apply_stability_change,
    get_tech_ratio,
    get_tech_ratio_bonus,
    weekly_production,
    check_rvah_limit,
)
from .events import (
    apply_event,
    calculate_specop_chance,
    resolve_specop,
    calculate_colonization_limit,
    can_build,
    spend_budget,
    can_research,
    EVENT_DELTAS,
    MAX_BUILD_SLOTS,
    MAX_NP_SLOTS,
    MAX_RES_SLOTS,
)

__all__ = [
    "CountryDB",
    "apply_economy_tick",
    "apply_bankruptcy",
    "check_afk_budget_limit",
    "calculate_income_bonus",
    "calculate_stability_income_bonus",
    "calculate_factory_income",
    "calculate_port_income",
    "calculate_daily_income",
    "calculate_daily_expense",
    "apply_tick_income",
    "apply_tick_expense",
    "apply_population_tick",
    "apply_mobilization",
    "apply_cataclysm",
    "calculate_delta_pop",
    "calculate_capacity",
    "apply_stability_change",
    "get_tech_ratio",
    "get_tech_ratio_bonus",
    "weekly_production",
    "check_rvah_limit",
    "apply_event",
    "calculate_specop_chance",
    "resolve_specop",
    "calculate_colonization_limit",
    "can_build",
    "spend_budget",
    "can_research",
    "EVENT_DELTAS",
    "MAX_BUILD_SLOTS",
    "MAX_NP_SLOTS",
    "MAX_RES_SLOTS",
]
