"""
core/extra_tables.py
Дополнительные таблицы Warlord RP (блоки 4, 9, 10, 6).

Вызывается из всех точек инициализации БД: core/db_manager.py, bot/db.py, api/db_init.py.
Схема стран/группировок не меняется — состояние построек в industry_json,
исследований в research_json, роли в users.role.
"""
from __future__ import annotations

import sqlite3

EXTRA_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS population_activity_state (
    country_name TEXT PRIMARY KEY,
    day TEXT NOT NULL,
    posts_count INTEGER DEFAULT 0,
    activity_delta INTEGER DEFAULT 0,
    zero_streak INTEGER DEFAULT 0,
    ticks_applied INTEGER DEFAULT 0,
    daily_delta INTEGER DEFAULT 0,
    reason TEXT DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS faction_recruit_state (
    faction_id INTEGER NOT NULL,
    recruit_type TEXT NOT NULL,
    last_at TEXT,
    day TEXT,
    day_total INTEGER DEFAULT 0,
    PRIMARY KEY (faction_id, recruit_type)
);

CREATE TABLE IF NOT EXISTS weapon_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    country_name TEXT NOT NULL,
    faction_name TEXT,
    owner_telegram_id INTEGER,
    tech_id TEXT,
    research_name TEXT,
    request_type TEXT NOT NULL,
    title TEXT NOT NULL,
    base_title TEXT,
    version INTEGER DEFAULT 1,
    attempt INTEGER DEFAULT 1,
    status TEXT DEFAULT 'pending',
    fields_json TEXT DEFAULT '{}',
    abuse_flags_json TEXT DEFAULT '[]',
    version_history_json TEXT DEFAULT '[]',
    comments_json TEXT DEFAULT '[]',
    reviewer_telegram_id INTEGER,
    reviewer_name TEXT,
    decision_comment TEXT,
    secret INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS admin_building_limits (
    settlement_type TEXT NOT NULL,
    building_type TEXT NOT NULL,
    limit_value INTEGER NOT NULL,
    updated_by INTEGER,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (settlement_type, building_type)
);

CREATE TABLE IF NOT EXISTS research_curator_notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    country_name TEXT NOT NULL,
    tech_id TEXT NOT NULL,
    event TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(country_name, tech_id, event)
);

CREATE TABLE IF NOT EXISTS faction_buildings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    faction_id INTEGER NOT NULL,
    building_type TEXT NOT NULL,
    base_name TEXT DEFAULT '',
    status TEXT DEFAULT 'building',
    price INTEGER DEFAULT 0,
    uid TEXT,
    started_at TEXT,
    ends_at TEXT,
    built_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS error_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    context TEXT,
    message TEXT,
    created_at TEXT
);
"""


def ensure_extra_tables(conn: sqlite3.Connection) -> None:
    """Создать дополнительные таблицы (идемпотентно)."""
    try:
        conn.executescript(EXTRA_TABLES_SQL)
        conn.commit()
    except Exception:  # noqa: BLE001
        try:
            for stmt in EXTRA_TABLES_SQL.split(";"):
                if stmt.strip():
                    conn.execute(stmt)
            conn.commit()
        except Exception:  # noqa: BLE001
            pass


def init_extra_tables(db_path: str | None = None) -> None:
    """Открыть соединение и создать дополнительные таблицы."""
    if not db_path:
        from bot.config import DATABASE_PATH
        db_path = DATABASE_PATH
    conn = sqlite3.connect(db_path)
    try:
        ensure_extra_tables(conn)
    finally:
        conn.close()
