"""
core/db_manager.py
SQLite + aiosqlite database layer for country statistics.
"""

from __future__ import annotations

import aiosqlite
from typing import Any, Optional


class CountryDB:
    """Async SQLite manager for the `countries` table."""

    def __init__(self, db_path: str):
        self.db_path = db_path

    def _connect(self) -> aiosqlite.Connection:
        return aiosqlite.connect(self.db_path)

    async def init_db(self) -> None:
        """Create the countries table if it does not exist."""
        async with self._connect() as conn:
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS countries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    population INTEGER DEFAULT 0,
                    population_capacity INTEGER DEFAULT 0,
                    budget INTEGER DEFAULT 0,
                    income_daily INTEGER DEFAULT 0,
                    expenses_daily INTEGER DEFAULT 0,
                    army_infantry INTEGER DEFAULT 0,
                    army_light_vehicles INTEGER DEFAULT 0,
                    army_heavy_wheeled INTEGER DEFAULT 0,
                    army_artillery INTEGER DEFAULT 0,
                    army_drones INTEGER DEFAULT 0,
                    army_navy INTEGER DEFAULT 0,
                    stability REAL DEFAULT 70,
                    happiness REAL DEFAULT 50,
                    war_support REAL DEFAULT 50,
                    tax_level TEXT DEFAULT 'Средний',
                    ruler TEXT DEFAULT '',
                    party TEXT DEFAULT '',
                    ideology TEXT DEFAULT '',
                    color TEXT DEFAULT '',
                    owner_telegram_id INTEGER,
                    flag_file_id TEXT DEFAULT '',
                    status TEXT DEFAULT 'active',
                    income_accumulator REAL DEFAULT 0,
                    expense_accumulator REAL DEFAULT 0,
                    pop_accumulator REAL DEFAULT 0,
                    tech_stock INTEGER DEFAULT 0,
                    num_factories INTEGER DEFAULT 0,
                    num_military_factories INTEGER DEFAULT 0,
                    num_ports INTEGER DEFAULT 0,
                    num_schools INTEGER DEFAULT 0,
                    num_trade_deals INTEGER DEFAULT 0,
                    light_tech INTEGER DEFAULT 0,
                    heavy_tech INTEGER DEFAULT 0,
                    r_sm INTEGER DEFAULT 0,
                    r_md INTEGER DEFAULT 0,
                    r_hi INTEGER DEFAULT 0,
                    r_vh INTEGER DEFAULT 0,
                    negative_budget_days INTEGER DEFAULT 0,
                    afk_budget_start INTEGER DEFAULT 0,
                    afk_income_daily INTEGER DEFAULT 0,
                    build_slots_used INTEGER DEFAULT 0,
                    np_slots_used INTEGER DEFAULT 0,
                    res_slots_used INTEGER DEFAULT 0
                )
            """)
            await conn.commit()

    async def get_country(self, country_id: int) -> Optional[dict[str, Any]]:
        async with self._connect() as conn:
            async with conn.execute(
                "SELECT * FROM countries WHERE id = ?", (country_id,)
            ) as cur:
                row = await cur.fetchone()
                return dict(row) if row else None

    async def get_country_by_name(self, name: str) -> Optional[dict[str, Any]]:
        async with self._connect() as conn:
            async with conn.execute(
                "SELECT * FROM countries WHERE name = ?", (name,)
            ) as cur:
                row = await cur.fetchone()
                return dict(row) if row else None

    async def save_country(self, country_id: int, data: dict[str, Any]) -> None:
        async with self._connect() as conn:
            await conn.execute(
                """
                UPDATE countries SET
                    budget = ?, population = ?, soldiers = ?, stability = ?,
                    support_war = ?, support_gov = ?, happiness = ?, life_level = ?,
                    tax_rate = ?,
                    income_accumulator = ?, expense_accumulator = ?, pop_accumulator = ?,
                    tech_stock = ?, num_factories = ?, num_military_factories = ?,
                    num_ports = ?, num_schools = ?, num_trade_deals = ?,
                    light_tech = ?, heavy_tech = ?, r_sm = ?, r_md = ?, r_hi = ?, r_vh = ?,
                    negative_budget_days = ?,
                    afk_budget_start = ?, afk_income_daily = ?,
                    build_slots_used = ?, np_slots_used = ?, res_slots_used = ?,
                    status = ?
                WHERE id = ?
                """,
                (
                    data.get("budget", 0),
                    data.get("population", 0),
                    data.get("soldiers", 0),
                    data.get("stability", 70),
                    data.get("support_war", 50),
                    data.get("support_gov", 50),
                    data.get("happiness", 50),
                    data.get("life_level", 50),
                    data.get("tax_rate", 1.0),
                    data.get("income_accumulator", 0),
                    data.get("expense_accumulator", 0),
                    data.get("pop_accumulator", 0),
                    data.get("tech_stock", 0),
                    data.get("num_factories", 0),
                    data.get("num_military_factories", 0),
                    data.get("num_ports", 0),
                    data.get("num_schools", 0),
                    data.get("num_trade_deals", 0),
                    data.get("light_tech", 0),
                    data.get("heavy_tech", 0),
                    data.get("r_sm", 0),
                    data.get("r_md", 0),
                    data.get("r_hi", 0),
                    data.get("r_vh", 0),
                    data.get("negative_budget_days", 0),
                    data.get("afk_budget_start", 0),
                    data.get("afk_income_daily", 0),
                    data.get("build_slots_used", 0),
                    data.get("np_slots_used", 0),
                    data.get("res_slots_used", 0),
                    data.get("status", "active"),
                    country_id,
                ),
            )
            await conn.commit()

    async def get_all_countries(self) -> list[dict[str, Any]]:
        async with self._connect() as conn:
            async with conn.execute(
                "SELECT * FROM countries ORDER BY name"
            ) as cur:
                rows = await cur.fetchall()
                return [dict(r) for r in rows]

    async def delete_country(self, country_id: int) -> bool:
        async with self._connect() as conn:
            cur = await conn.execute(
                "DELETE FROM countries WHERE id = ?", (country_id,)
            )
            await conn.commit()
            return cur.rowcount > 0
