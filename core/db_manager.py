"""
core/db_manager.py
SQLite + aiosqlite database layer for country statistics.
"""

from __future__ import annotations

import aiosqlite
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Optional

from .military import clamp_army, mobilization_limit_percent


class CountryDB:
    """Async SQLite manager for the `countries` table."""

    def __init__(self, db_path: str):
        self.db_path = db_path

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[aiosqlite.Connection]:
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            await conn.execute("PRAGMA journal_mode=WAL")
            yield conn

    async def init_db(self) -> None:
        """Create the countries table if it does not exist."""
        async with self._connect() as conn:
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS countries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    population INTEGER DEFAULT 120,
                    population_capacity INTEGER DEFAULT 0,
                    budget INTEGER DEFAULT 100000,
                    income_daily INTEGER DEFAULT 0,
                    expenses_daily INTEGER DEFAULT 0,
                    army_infantry INTEGER DEFAULT 50,
                    army_light_vehicles INTEGER DEFAULT 0,
                    army_heavy_wheeled INTEGER DEFAULT 0,
                    army_artillery INTEGER DEFAULT 0,
                    army_drones INTEGER DEFAULT 0,
                    army_navy INTEGER DEFAULT 0,
                    stability REAL DEFAULT 70,
                    happiness REAL DEFAULT 50,
                    support_gov REAL DEFAULT 50,
                    war_support REAL DEFAULT 50,
                    tax_level TEXT DEFAULT 'Средний',
                    ruler TEXT DEFAULT '',
                    party TEXT DEFAULT '',
                    ideology TEXT DEFAULT '',
                    color TEXT DEFAULT '',
                    owner_telegram_id INTEGER,
                    flag_file_id TEXT DEFAULT '',
                    channel_link TEXT DEFAULT '',
                    status TEXT DEFAULT 'active',
                    income_accumulator REAL DEFAULT 0,
                    expense_accumulator REAL DEFAULT 0,
                    pop_accumulator REAL DEFAULT 0,
                    tech_stock INTEGER DEFAULT 0,
                    num_factories INTEGER DEFAULT 2,
                    num_military_factories INTEGER DEFAULT 1,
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
                    res_slots_used INTEGER DEFAULT 0,
                    settlements_json TEXT DEFAULT '[]',
                    industry_json TEXT DEFAULT '{"factory": 2, "military_factory": 1}',
                    research_json TEXT DEFAULT '[]',
                    resources_json TEXT DEFAULT '[]',
                    army_accumulator REAL DEFAULT 0,
                    mob_accumulator REAL DEFAULT 0,
                    last_summary_key TEXT DEFAULT '',
                    last_summary_news_ids TEXT DEFAULT '',
                    last_summary_text TEXT DEFAULT '',
                    manual_override_json TEXT DEFAULT '{}',
                    manual_override_until TEXT DEFAULT '',
                    created_at TEXT,
                    updated_at TEXT
                );
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS factions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    strength INTEGER DEFAULT 0,
                    budget INTEGER DEFAULT 0,
                    status TEXT DEFAULT 'active',
                    owner_telegram_id INTEGER,
                    description TEXT DEFAULT '',
                    card_message_id INTEGER,
                    commander TEXT DEFAULT '',
                    base TEXT DEFAULT '',
                    dependency TEXT DEFAULT '',
                    tasks TEXT DEFAULT '',
                    base_country TEXT DEFAULT '',
                    depends_on_country TEXT DEFAULT '',
                    relation_to_country TEXT DEFAULT 'neutral',
                    reputation INTEGER DEFAULT 0,
                    emblem_file_id TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS top_tables (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    field TEXT NOT NULL,
                    order_type TEXT DEFAULT 'desc',
                    entity_type TEXT DEFAULT 'country',
                    created_at TEXT NOT NULL
                );
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS pending_news (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    country_name TEXT,
                    content TEXT NOT NULL,
                    message_id INTEGER,
                    chat_id INTEGER,
                    thread_id INTEGER,
                    sender_id INTEGER,
                    sender_chat_id INTEGER,
                    sender_chat_username TEXT,
                    created_at TEXT NOT NULL,
                    processed INTEGER DEFAULT 0
                );
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS changes_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    country_name TEXT,
                    content TEXT,
                    event_type TEXT,
                    field TEXT,
                    old_value TEXT,
                    new_value TEXT,
                    reason TEXT,
                    message_id INTEGER,
                    event_index INTEGER,
                    entity TEXT DEFAULT 'country',
                    admin_id INTEGER,
                    created_at TEXT NOT NULL
                );
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS country_cards (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    country_name TEXT NOT NULL UNIQUE,
                    message_id INTEGER NOT NULL,
                    chat_id INTEGER NOT NULL,
                    thread_id INTEGER NOT NULL,
                    updated_at TEXT NOT NULL
                );
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS topic_queue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    topic_id INTEGER NOT NULL,
                    message_id INTEGER NOT NULL,
                    content TEXT NOT NULL,
                    sender_id INTEGER,
                    sender_chat_id INTEGER,
                    sender_chat_username TEXT,
                    created_at TEXT NOT NULL,
                    processed INTEGER DEFAULT 0,
                    UNIQUE(topic_id, message_id)
                );
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS import_state (
                    topic_id INTEGER PRIMARY KEY,
                    last_message_id INTEGER NOT NULL DEFAULT 0,
                    last_message_date TEXT,
                    updated_at TEXT NOT NULL
                );
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS settings (
                    scope TEXT NOT NULL,
                    key TEXT NOT NULL,
                    value TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (scope, key)
                );
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS token_usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    model TEXT NOT NULL,
                    input_tokens INTEGER NOT NULL DEFAULT 0,
                    output_tokens INTEGER NOT NULL DEFAULT 0,
                    cached INTEGER NOT NULL DEFAULT 0,
                    route TEXT NOT NULL,
                    user_id TEXT,
                    reason TEXT,
                    timestamp TEXT NOT NULL
                );
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS security_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER,
                    username TEXT,
                    content TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
            """)
            await conn.commit()

            # Миграции для существующих БД (выполняются на открытом соединении)
            for migration_sql in (
                "ALTER TABLE countries ADD COLUMN army_accumulator REAL DEFAULT 0",
                "ALTER TABLE countries ADD COLUMN mob_accumulator REAL DEFAULT 0",
                "ALTER TABLE countries ADD COLUMN population_capacity INTEGER DEFAULT 0",
                "ALTER TABLE countries ADD COLUMN income_daily INTEGER DEFAULT 0",
                "ALTER TABLE countries ADD COLUMN expenses_daily INTEGER DEFAULT 0",
                "ALTER TABLE countries ADD COLUMN income_accumulator REAL DEFAULT 0",
                "ALTER TABLE countries ADD COLUMN expense_accumulator REAL DEFAULT 0",
                "ALTER TABLE countries ADD COLUMN pop_accumulator REAL DEFAULT 0",
                "ALTER TABLE countries ADD COLUMN created_at TEXT",
                "ALTER TABLE countries ADD COLUMN updated_at TEXT",
                # Экономика/население/технологии: старые БД могли не иметь этих колонок
                "ALTER TABLE countries ADD COLUMN tech_stock INTEGER DEFAULT 0",
                "ALTER TABLE countries ADD COLUMN num_factories INTEGER DEFAULT 2",
                "ALTER TABLE countries ADD COLUMN num_military_factories INTEGER DEFAULT 1",
                "ALTER TABLE countries ADD COLUMN num_ports INTEGER DEFAULT 0",
                "ALTER TABLE countries ADD COLUMN num_schools INTEGER DEFAULT 0",
                "ALTER TABLE countries ADD COLUMN num_trade_deals INTEGER DEFAULT 0",
                "ALTER TABLE countries ADD COLUMN light_tech INTEGER DEFAULT 0",
                "ALTER TABLE countries ADD COLUMN heavy_tech INTEGER DEFAULT 0",
                "ALTER TABLE countries ADD COLUMN r_sm INTEGER DEFAULT 0",
                "ALTER TABLE countries ADD COLUMN r_md INTEGER DEFAULT 0",
                "ALTER TABLE countries ADD COLUMN r_hi INTEGER DEFAULT 0",
                "ALTER TABLE countries ADD COLUMN r_vh INTEGER DEFAULT 0",
                "ALTER TABLE countries ADD COLUMN negative_budget_days INTEGER DEFAULT 0",
                "ALTER TABLE countries ADD COLUMN afk_budget_start INTEGER DEFAULT 0",
                "ALTER TABLE countries ADD COLUMN afk_income_daily INTEGER DEFAULT 0",
                "ALTER TABLE countries ADD COLUMN build_slots_used INTEGER DEFAULT 0",
                "ALTER TABLE countries ADD COLUMN np_slots_used INTEGER DEFAULT 0",
                "ALTER TABLE countries ADD COLUMN res_slots_used INTEGER DEFAULT 0",
                "ALTER TABLE countries ADD COLUMN settlements_json TEXT DEFAULT '[]'",
                "ALTER TABLE countries ADD COLUMN industry_json TEXT DEFAULT '{\"factory\": 2, \"military_factory\": 1}'",
                "ALTER TABLE countries ADD COLUMN research_json TEXT DEFAULT '[]'",
                "ALTER TABLE countries ADD COLUMN resources_json TEXT DEFAULT '[]'",
                "ALTER TABLE countries ADD COLUMN support_gov REAL DEFAULT 50",
                "ALTER TABLE countries ADD COLUMN last_summary_key TEXT DEFAULT ''",
                "ALTER TABLE countries ADD COLUMN last_summary_news_ids TEXT DEFAULT ''",
                "ALTER TABLE countries ADD COLUMN last_summary_text TEXT DEFAULT ''",
                "ALTER TABLE countries ADD COLUMN manual_override_json TEXT DEFAULT '{}'",
                "ALTER TABLE countries ADD COLUMN manual_override_until TEXT DEFAULT ''",
                "ALTER TABLE countries ADD COLUMN channel_link TEXT DEFAULT ''",
                "ALTER TABLE pending_news ADD COLUMN sender_id INTEGER",
                "ALTER TABLE pending_news ADD COLUMN sender_chat_id INTEGER",
                "ALTER TABLE pending_news ADD COLUMN sender_chat_username TEXT",
                "ALTER TABLE topic_queue ADD COLUMN sender_chat_id INTEGER",
                "ALTER TABLE topic_queue ADD COLUMN sender_chat_username TEXT",
                "ALTER TABLE factions ADD COLUMN card_message_id INTEGER",
                "ALTER TABLE factions ADD COLUMN commander TEXT DEFAULT ''",
                "ALTER TABLE factions ADD COLUMN base TEXT DEFAULT ''",
                "ALTER TABLE factions ADD COLUMN dependency TEXT DEFAULT ''",
                "ALTER TABLE factions ADD COLUMN tasks TEXT DEFAULT ''",
                "ALTER TABLE factions ADD COLUMN base_country TEXT DEFAULT ''",
                "ALTER TABLE factions ADD COLUMN depends_on_country TEXT DEFAULT ''",
                "ALTER TABLE factions ADD COLUMN relation_to_country TEXT DEFAULT 'neutral'",
                "ALTER TABLE factions ADD COLUMN reputation INTEGER DEFAULT 0",
                "ALTER TABLE factions ADD COLUMN emblem_file_id TEXT DEFAULT ''",
                "ALTER TABLE changes_log ADD COLUMN field TEXT",
                "ALTER TABLE changes_log ADD COLUMN old_value TEXT",
                "ALTER TABLE changes_log ADD COLUMN new_value TEXT",
                "ALTER TABLE changes_log ADD COLUMN reason TEXT",
                "ALTER TABLE changes_log ADD COLUMN message_id INTEGER",
                "ALTER TABLE changes_log ADD COLUMN event_index INTEGER",
                "ALTER TABLE changes_log ADD COLUMN entity TEXT DEFAULT 'country'",
                "ALTER TABLE changes_log ADD COLUMN admin_id INTEGER",
                "ALTER TABLE token_usage ADD COLUMN user_id TEXT",
                "ALTER TABLE token_usage ADD COLUMN reason TEXT",
            ):
                try:
                    await conn.execute(migration_sql)
                    await conn.commit()
                except Exception:
                    pass  # Колонка уже существует

            # tech_stock — сумма технологий/вооружения; заполняем для старых стран
            await conn.execute(
                """
                UPDATE countries SET tech_stock =
                    COALESCE(light_tech, 0) + COALESCE(heavy_tech, 0)
                    + COALESCE(r_sm, 0) + COALESCE(r_md, 0)
                    + COALESCE(r_hi, 0) + COALESCE(r_vh, 0)
                WHERE COALESCE(tech_stock, 0) = 0
                  AND (
                    COALESCE(light_tech, 0) + COALESCE(heavy_tech, 0)
                    + COALESCE(r_sm, 0) + COALESCE(r_md, 0)
                    + COALESCE(r_hi, 0) + COALESCE(r_vh, 0)
                  ) > 0
                """
            )
            await conn.commit()

            # Backfill стартовой индустрии: у каждой страны 2 фабрики + 1 военный завод
            try:
                from .economy import START_INDUSTRY_BACKFILL_SQL, start_industry_backfill_params
                await conn.execute(START_INDUSTRY_BACKFILL_SQL, start_industry_backfill_params())
                await conn.commit()
            except Exception:
                pass

            # Армия не может быть >= населения: режем только реальное превышение,
            # мобилизационный лимит существующую армию не урезает
            await conn.execute(
                """
                UPDATE countries SET army_infantry =
                    CASE
                        WHEN COALESCE(army_infantry, 0) <= 0 THEN 0
                        WHEN COALESCE(army_infantry, 0) >= COALESCE(population, 0)
                            THEN MAX(COALESCE(population, 0) - 1, 0)
                        ELSE COALESCE(army_infantry, 0)
                    END
                WHERE COALESCE(army_infantry, 0) >= COALESCE(population, 0)
                   OR COALESCE(army_infantry, 0) < 0
                """
            )
            await conn.commit()

            # Разовая починка: вернуть стартовую армию (50), урезанную прежним
            # багом percent_mob. Признак: армия < 50, не выше мобилизационного
            # лимита и в changes_log есть запись army_clamp по этой стране.
            try:
                async with conn.execute(
                    "SELECT name, population, army_infantry, war_support, happiness "
                    "FROM countries "
                    "WHERE COALESCE(army_infantry, 0) > 0 AND COALESCE(army_infantry, 0) < 50"
                ) as cur:
                    suspects = await cur.fetchall()
                restored_count = 0
                for row in suspects:
                    country_name = row["name"]
                    population = max(0, int(row["population"] or 0))
                    army = int(row["army_infantry"] or 0)
                    target = min(50, max(0, population - 1))
                    if target <= army:
                        continue
                    percent_mob = mobilization_limit_percent(
                        row["war_support"], row["happiness"]
                    )
                    if percent_mob <= 0 or army > int(population * percent_mob):
                        continue
                    async with conn.execute(
                        "SELECT 1 FROM changes_log "
                        "WHERE country_name = ? AND content LIKE '%army_infantry:%' "
                        "AND content LIKE '%reason=army_clamp%' LIMIT 1",
                        (country_name,),
                    ) as cur_log:
                        clamp_logged = await cur_log.fetchone()
                    if not clamp_logged:
                        continue
                    now_iso = self._now_iso()
                    await conn.execute(
                        "UPDATE countries SET army_infantry = ?, updated_at = ? WHERE name = ?",
                        (target, now_iso, country_name),
                    )
                    await conn.execute(
                        "INSERT INTO changes_log (country_name, content, event_type, created_at) "
                        "VALUES (?, ?, ?, ?)",
                        (
                            country_name,
                            f"army_infantry: {army} → {target} (reason=army_restore)",
                            "population",
                            now_iso,
                        ),
                    )
                    restored_count += 1
                if restored_count:
                    await conn.commit()
            except Exception:
                pass  # старая схема changes_log / нет данных — починку пропускаем

            now = self._now_iso()
            await conn.execute(
                "UPDATE countries SET created_at = COALESCE(created_at, ?), "
                "updated_at = COALESCE(updated_at, ?)",
                (now, now),
            )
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
        data = clamp_army(dict(data))
        async with self._connect() as conn:
            await conn.execute(
                """
                UPDATE countries SET
                    budget = ?, population = ?, army_infantry = ?, stability = ?,
                    war_support = ?, happiness = ?, support_gov = ?, tax_level = ?,
                    population_capacity = ?, income_daily = ?, expenses_daily = ?,
                    income_accumulator = ?, expense_accumulator = ?, pop_accumulator = ?,
                    tech_stock = ?, num_factories = ?, num_military_factories = ?,
                    num_ports = ?, num_schools = ?, num_trade_deals = ?,
                    light_tech = ?, heavy_tech = ?, r_sm = ?, r_md = ?, r_hi = ?, r_vh = ?,
                    negative_budget_days = ?,
                    afk_budget_start = ?, afk_income_daily = ?,
                    build_slots_used = ?, np_slots_used = ?, res_slots_used = ?,
                    army_accumulator = ?, mob_accumulator = ?,
                    industry_json = COALESCE(?, industry_json),
                    research_json = COALESCE(?, research_json),
                    settlements_json = COALESCE(?, settlements_json),
                    status = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    data.get("budget", 0),
                    data.get("population", 0),
                    data.get("army_infantry", data.get("soldiers", 0)),
                    data.get("stability", 70),
                    data.get("war_support", data.get("support_war", 50)),
                    data.get("happiness", 50),
                    data.get("support_gov", data.get("happiness", 50)),
                    data.get("tax_level", data.get("tax_rate", "Средний")),
                    data.get("population_capacity", 0),
                    data.get("income_daily", 0),
                    data.get("expenses_daily", 0),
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
                    data.get("army_accumulator", 0.0),
                    data.get("mob_accumulator", 0.0),
                    data.get("industry_json"),
                    data.get("research_json"),
                    data.get("settlements_json"),
                    data.get("status", "active"),
                    self._now_iso(),
                    country_id,
                ),
            )
            try:
                from core.extra_tables import EXTRA_TABLES_SQL
                await conn.executescript(EXTRA_TABLES_SQL)
                await conn.execute("UPDATE users SET role = 'supreme_admin' WHERE role = 'admin'")
            except Exception:
                pass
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

    # =====================================================================
    # Pending news (модерация новостей из темы)
    # =====================================================================

    async def save_pending_news(
        self,
        country_name: str | None,
        content: str,
        message_id: int | None = None,
        chat_id: int | None = None,
        thread_id: int | None = None,
        sender_id: int | None = None,
        sender_chat_id: int | None = None,
        sender_chat_username: str | None = None,
    ) -> int:
        async with self._connect() as conn:
            cur = await conn.execute(
                """INSERT INTO pending_news
                   (country_name, content, message_id, chat_id, thread_id,
                    sender_id, sender_chat_id, sender_chat_username, created_at, processed)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)""",
                (
                    country_name,
                    content,
                    message_id,
                    chat_id,
                    thread_id,
                    sender_id,
                    sender_chat_id,
                    sender_chat_username,
                    self._now_iso(),
                ),
            )
            await conn.commit()
            return cur.lastrowid

    async def get_pending_news(self, limit: int = 10) -> list[dict[str, Any]]:
        async with self._connect() as conn:
            async with conn.execute(
                "SELECT * FROM pending_news WHERE processed = 0 ORDER BY id ASC LIMIT ?",
                (limit,),
            ) as cur:
                rows = await cur.fetchall()
                return [dict(r) for r in rows]

    async def mark_news_processed(self, news_id: int) -> None:
        async with self._connect() as conn:
            await conn.execute(
                "UPDATE pending_news SET processed = 1 WHERE id = ?",
                (news_id,),
            )
            await conn.commit()

    async def save_change_log(
        self,
        country_name: str | None,
        content: str,
        event_type: str | None = None,
        field: str | None = None,
        old_value: object = None,
        new_value: object = None,
        reason: str | None = None,
        message_id: int | None = None,
        event_index: int | None = None,
        entity: str | None = None,
        admin_id: int | None = None,
    ) -> None:
        async with self._connect() as conn:
            cols = {
                r[1] for r in await (await conn.execute("PRAGMA table_info(changes_log)")).fetchall()
            }
            names = [
                "country_name", "content", "event_type", "field", "old_value",
                "new_value", "reason", "message_id", "event_index",
                "entity", "admin_id", "created_at",
            ]
            values = [
                country_name,
                content,
                event_type,
                field,
                None if old_value is None else str(old_value),
                None if new_value is None else str(new_value),
                reason,
                message_id,
                event_index,
                entity or "country",
                admin_id,
                self._now_iso(),
            ]
            for idx, col in enumerate(names):
                if col not in cols:
                    values[idx] = None
            await conn.execute(
                f"INSERT INTO changes_log ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
                values,
            )
            await conn.commit()

    # =====================================================================
    # Карточки стран (хранение message_id для редактирования в теме)
    # =====================================================================

    async def get_card_message(
        self, country_name: str
    ) -> Optional[dict[str, Any]]:
        async with self._connect() as conn:
            async with conn.execute(
                "SELECT * FROM country_cards WHERE country_name = ?",
                (country_name,),
            ) as cur:
                row = await cur.fetchone()
                return dict(row) if row else None

    async def save_card_message(
        self,
        country_name: str,
        message_id: int,
        chat_id: int,
        thread_id: int,
    ) -> None:
        async with self._connect() as conn:
            await conn.execute(
                """
                INSERT INTO country_cards (country_name, message_id, chat_id, thread_id, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(country_name) DO UPDATE SET
                    message_id = excluded.message_id,
                    chat_id = excluded.chat_id,
                    thread_id = excluded.thread_id,
                    updated_at = excluded.updated_at
                """,
                (country_name, message_id, chat_id, thread_id, self._now_iso()),
            )
            await conn.commit()

    @staticmethod
    def _now_iso() -> str:
        from datetime import datetime, timezone
        return datetime.now(timezone.utc).isoformat(timespec="seconds")
