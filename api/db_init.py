"""
Инициализация таблиц БД для веб-приложения WARLORD RP.
Вызывается при старте API.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from bot.config import DATABASE_PATH

_SQL = [
    # Пользователи (регистрация через анкету)
    """
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        telegram_id INTEGER UNIQUE,
        telegram_username TEXT,
        password_hash TEXT NOT NULL,
        role TEXT DEFAULT 'player',
        country_name TEXT,
        faction_name TEXT,
        entity_type TEXT DEFAULT 'country',
        is_confirmed INTEGER DEFAULT 0,
        created_at TEXT NOT NULL,
        last_login TEXT
    )
    """,
    # Сессии (JWT в куках, просто храним токен)
    """
    CREATE TABLE IF NOT EXISTS sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        token TEXT UNIQUE NOT NULL,
        expires_at TEXT NOT NULL,
        created_at TEXT NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users(id)
    )
    """,
    # Заявки на регистрацию (ожидают подтверждения админом)
    """
    CREATE TABLE IF NOT EXISTS registration_requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        telegram_id INTEGER NOT NULL,
        telegram_username TEXT,
        country_name TEXT NOT NULL,
        entity_type TEXT DEFAULT 'country',
        created_at TEXT NOT NULL,
        status TEXT DEFAULT 'pending'
    )
    """,
    # Кастомные топы
    """
    CREATE TABLE IF NOT EXISTS top_tables (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        field TEXT NOT NULL,
        order_type TEXT DEFAULT 'desc',
        entity_type TEXT DEFAULT 'country',
        created_at TEXT NOT NULL
    )
    """,
    # Страны
    """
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
        settlements_json TEXT DEFAULT '[]',
        industry_json TEXT DEFAULT '{"factory": 2, "military_factory": 1}',
        num_factories INTEGER DEFAULT 2,
        num_military_factories INTEGER DEFAULT 1,
        research_json TEXT DEFAULT '[]',
        resources_json TEXT DEFAULT '[]',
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
        last_summary_key TEXT DEFAULT '',
        last_summary_news_ids TEXT DEFAULT '',
        last_summary_text TEXT DEFAULT '',
        manual_override_json TEXT DEFAULT '{}',
        manual_override_until TEXT DEFAULT '',
        created_at TEXT,
        updated_at TEXT
    )
    """,
    # Фракции (группировки)
    """
    CREATE TABLE IF NOT EXISTS factions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        strength INTEGER DEFAULT 0,
        budget INTEGER DEFAULT 0,
        status TEXT DEFAULT 'active',
        owner_telegram_id INTEGER,
        description TEXT DEFAULT '',
        commander TEXT DEFAULT '',
        base TEXT DEFAULT '',
        dependency TEXT DEFAULT '',
        tasks TEXT DEFAULT '',
        base_country TEXT DEFAULT '',
        depends_on_country TEXT DEFAULT '',
        relation_to_country TEXT DEFAULT 'neutral',
        reputation INTEGER DEFAULT 0,
        emblem_file_id TEXT DEFAULT '',
        card_message_id INTEGER,
        created_at TEXT NOT NULL
    )
    """,
    # Очередь новостей на модерацию (бот сохраняет сюда посты из темы новостей)
    """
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
    )
    """,
    # Лог изменений стран и фракций (после обработки событий)
    """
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
    )
    """,
    # Сохранённые сообщения карточек стран (для редактирования в теме, без спама)
    """
    CREATE TABLE IF NOT EXISTS country_cards (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        country_name TEXT NOT NULL UNIQUE,
        message_id INTEGER NOT NULL,
        chat_id INTEGER NOT NULL,
        thread_id INTEGER NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    # Прогресс инкрементального импорта истории userbot по темам
    """
    CREATE TABLE IF NOT EXISTS import_state (
        topic_id INTEGER PRIMARY KEY,
        last_message_id INTEGER NOT NULL DEFAULT 0,
        last_message_date TEXT,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS settings (
        scope TEXT NOT NULL,
        key TEXT NOT NULL,
        value TEXT,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (scope, key)
    )
    """,
    """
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
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS security_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        username TEXT,
        content TEXT NOT NULL,
        reason TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    # ИИ-ассистент Web App: история сообщений пользователя
    """
    CREATE TABLE IF NOT EXISTS chat_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        role TEXT NOT NULL,
        content TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    # ИИ-ассистент Web App: суточный расход токенов/запросов по пользователю
    """
    CREATE TABLE IF NOT EXISTS assistant_usage (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        tokens_in INTEGER DEFAULT 0,
        tokens_out INTEGER DEFAULT 0,
        requests INTEGER DEFAULT 0,
        date TEXT NOT NULL,
        UNIQUE(user_id, date)
    )
    """,
]

def init_db() -> None:
    """Создаёт таблицы, если их нет. Добавляет owner_telegram_id в countries."""
    conn = sqlite3.connect(DATABASE_PATH)
    conn.execute("PRAGMA journal_mode=WAL")
    try:
        cur = conn.cursor()
        for sql in _SQL:
            cur.execute(sql)

        # Добавляем owner_telegram_id в countries, если ещё нет
        cols = [r[1] for r in cur.execute("PRAGMA table_info(countries)").fetchall()]
        if "owner_telegram_id" not in cols:
            cur.execute("ALTER TABLE countries ADD COLUMN owner_telegram_id INTEGER")

        # Миграция top_tables: добираем order_type, если таблица была создана без него
        top_cols = [r[1] for r in cur.execute("PRAGMA table_info(top_tables)").fetchall()]
        if top_cols and "order_type" not in top_cols:
            cur.execute("ALTER TABLE top_tables ADD COLUMN order_type TEXT DEFAULT 'desc'")
        if top_cols and "entity_type" not in top_cols:
            cur.execute("ALTER TABLE top_tables ADD COLUMN entity_type TEXT DEFAULT 'country'")

        # Миграции: поля карточек группировок, структурированный changes_log, метаданные token_usage
        for table, col_ddls in (
            (
                "factions",
                (
                    "card_message_id INTEGER",
                    "commander TEXT DEFAULT ''",
                    "base TEXT DEFAULT ''",
                    "dependency TEXT DEFAULT ''",
                    "tasks TEXT DEFAULT ''",
                    "base_country TEXT DEFAULT ''",
                    "depends_on_country TEXT DEFAULT ''",
                    "relation_to_country TEXT DEFAULT 'neutral'",
                    "reputation INTEGER DEFAULT 0",
                    "emblem_file_id TEXT DEFAULT ''",
                ),
            ),
            (
                "changes_log",
                (
                    "field TEXT",
                    "old_value TEXT",
                    "new_value TEXT",
                    "reason TEXT",
                    "message_id INTEGER",
                    "event_index INTEGER",
                    "entity TEXT DEFAULT 'country'",
                    "admin_id INTEGER",
                ),
            ),
            (
                "token_usage",
                (
                    "user_id TEXT",
                    "reason TEXT",
                ),
            ),
            (
                "pending_news",
                (
                    "sender_id INTEGER",
                    "sender_chat_id INTEGER",
                    "sender_chat_username TEXT",
                ),
            ),
            (
                "topic_queue",
                (
                    "sender_chat_id INTEGER",
                    "sender_chat_username TEXT",
                ),
            ),
        ):
            table_cols = {r[1] for r in cur.execute(f"PRAGMA table_info({table})").fetchall()}
            if not table_cols:
                continue
            for ddl in col_ddls:
                col_name = ddl.split()[0]
                if col_name not in table_cols:
                    try:
                        cur.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")
                    except sqlite3.OperationalError:
                        pass

        # Миграция: дорисовать недостающие колонки countries (защита от устаревшей схемы БД после вайпа)
        expected_country_cols = {
            "id": "INTEGER PRIMARY KEY AUTOINCREMENT",
            "name": "TEXT NOT NULL",
            "population": "INTEGER DEFAULT 120",
            "population_capacity": "INTEGER DEFAULT 0",
            "budget": "INTEGER DEFAULT 100000",
            "income_daily": "INTEGER DEFAULT 0",
            "expenses_daily": "INTEGER DEFAULT 0",
            "army_infantry": "INTEGER DEFAULT 50",
            "army_light_vehicles": "INTEGER DEFAULT 0",
            "army_heavy_wheeled": "INTEGER DEFAULT 0",
            "army_artillery": "INTEGER DEFAULT 0",
            "army_drones": "INTEGER DEFAULT 0",
            "army_navy": "INTEGER DEFAULT 0",
            "stability": "REAL DEFAULT 70",
            "happiness": "REAL DEFAULT 50",
            "war_support": "REAL DEFAULT 50",
            "tax_level": "TEXT DEFAULT 'Средний'",
            "ruler": "TEXT DEFAULT ''",
            "party": "TEXT DEFAULT ''",
            "ideology": "TEXT DEFAULT ''",
            "color": "TEXT DEFAULT ''",
            "owner_telegram_id": "INTEGER",
            "flag_file_id": "TEXT DEFAULT ''",
            "channel_link": "TEXT DEFAULT ''",
            "status": "TEXT DEFAULT 'active'",
            "ruler_user_id": "INTEGER",
            "army_accumulator": "REAL DEFAULT 0",
            "mob_accumulator": "REAL DEFAULT 0",
            "income_accumulator": "REAL DEFAULT 0",
            "expense_accumulator": "REAL DEFAULT 0",
            "pop_accumulator": "REAL DEFAULT 0",
            "tech_stock": "INTEGER DEFAULT 0",
            "num_factories": "INTEGER DEFAULT 2",
            "num_military_factories": "INTEGER DEFAULT 1",
            "num_ports": "INTEGER DEFAULT 0",
            "num_schools": "INTEGER DEFAULT 0",
            "num_trade_deals": "INTEGER DEFAULT 0",
            "light_tech": "INTEGER DEFAULT 0",
            "heavy_tech": "INTEGER DEFAULT 0",
            "r_sm": "INTEGER DEFAULT 0",
            "r_md": "INTEGER DEFAULT 0",
            "r_hi": "INTEGER DEFAULT 0",
            "r_vh": "INTEGER DEFAULT 0",
            "negative_budget_days": "INTEGER DEFAULT 0",
            "afk_budget_start": "INTEGER DEFAULT 0",
            "afk_income_daily": "INTEGER DEFAULT 0",
            "build_slots_used": "INTEGER DEFAULT 0",
            "np_slots_used": "INTEGER DEFAULT 0",
            "res_slots_used": "INTEGER DEFAULT 0",
            "settlements_json": "TEXT DEFAULT '[]'",
            "industry_json": "TEXT DEFAULT '{\"factory\": 2, \"military_factory\": 1}'",
            "research_json": "TEXT DEFAULT '[]'",
            "resources_json": "TEXT DEFAULT '[]'",
            "support_gov": "REAL DEFAULT 50",
            "last_summary_key": "TEXT DEFAULT ''",
            "last_summary_news_ids": "TEXT DEFAULT ''",
            "last_summary_text": "TEXT DEFAULT ''",
            "manual_override_json": "TEXT DEFAULT '{}'",
            "manual_override_until": "TEXT DEFAULT ''",
            "created_at": "TEXT",
            "updated_at": "TEXT",
        }
        cols_set = {r[1] for r in cur.execute("PRAGMA table_info(countries)").fetchall()}
        for col, ddl in expected_country_cols.items():
            if col not in cols_set:
                try:
                    cur.execute(f"ALTER TABLE countries ADD COLUMN {col} {ddl}")
                except sqlite3.OperationalError:
                    pass

        cur.execute(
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

        # Backfill стартовой индустрии: 2 фабрики + 1 военный завод у каждой страны
        try:
            from core.economy import backfill_start_industry_sync
            backfill_start_industry_sync(conn)
        except Exception:
            pass

        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        cur.execute(
            "UPDATE countries SET created_at = COALESCE(created_at, ?), "
            "updated_at = COALESCE(updated_at, ?)",
            (now, now),
        )

        # Миграция: делаем telegram_id nullable в users (для регистрации по @username без Telegram ID)
        cols_users = [r[1] for r in cur.execute("PRAGMA table_info(users)").fetchall()]
        if "faction_name" not in cols_users:
            cur.execute("ALTER TABLE users ADD COLUMN faction_name TEXT")
            cols_users.append("faction_name")
        if "entity_type" not in cols_users:
            cur.execute("ALTER TABLE users ADD COLUMN entity_type TEXT DEFAULT 'country'")
            cols_users.append("entity_type")
        if "telegram_id" in cols_users:
            # Проверяем, есть ли NOT NULL ограничение (через попытку вставки NULL)
            try:
                cur.execute("INSERT INTO users (telegram_id) VALUES (NULL)")
                cur.execute("DELETE FROM users WHERE telegram_id IS NULL")
            except sqlite3.IntegrityError:
                # Нужно пересоздать таблицу без NOT NULL на telegram_id
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS users_new (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        telegram_id INTEGER UNIQUE,
                        telegram_username TEXT,
                        password_hash TEXT NOT NULL,
                        role TEXT DEFAULT 'player',
                        country_name TEXT,
                        faction_name TEXT,
                        entity_type TEXT DEFAULT 'country',
                        is_confirmed INTEGER DEFAULT 0,
                        created_at TEXT NOT NULL,
                        last_login TEXT
                    )
                """)
                cur.execute("""
                    INSERT INTO users_new (id, telegram_id, telegram_username, password_hash, role, country_name, faction_name, entity_type, is_confirmed, created_at, last_login)
                    SELECT id, telegram_id, telegram_username, password_hash, role, country_name, faction_name, entity_type, is_confirmed, created_at, last_login FROM users
                """)
                cur.execute("DROP TABLE users")
                cur.execute("ALTER TABLE users_new RENAME TO users")
                conn.commit()

        # Миграция: делаем telegram_id nullable в registration_requests
        cols_req = [r[1] for r in cur.execute("PRAGMA table_info(registration_requests)").fetchall()]
        if "entity_type" not in cols_req:
            cur.execute("ALTER TABLE registration_requests ADD COLUMN entity_type TEXT DEFAULT 'country'")
            cols_req.append("entity_type")
        try:
            from core.extra_tables import EXTRA_TABLES_SQL
            for stmt in EXTRA_TABLES_SQL.split(";"):
                if stmt.strip():
                    cur.execute(stmt)
        except Exception:
            pass
        try:
            cur.execute("UPDATE users SET role = 'supreme_admin' WHERE role = 'admin'")
        except Exception:
            pass
        if "telegram_id" in cols_req:
            try:
                cur.execute("INSERT INTO registration_requests (telegram_id) VALUES (NULL)")
                cur.execute("DELETE FROM registration_requests WHERE telegram_id IS NULL")
            except sqlite3.IntegrityError:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS registration_requests_new (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        telegram_id INTEGER,
                        telegram_username TEXT,
                        country_name TEXT NOT NULL,
                        entity_type TEXT DEFAULT 'country',
                        created_at TEXT NOT NULL,
                        status TEXT DEFAULT 'pending'
                    )
                """)
                cur.execute("""
                    INSERT INTO registration_requests_new (id, telegram_id, telegram_username, country_name, entity_type, created_at, status)
                    SELECT id, telegram_id, telegram_username, country_name, entity_type, created_at, status FROM registration_requests
                """)
                cur.execute("DROP TABLE registration_requests")
                cur.execute("ALTER TABLE registration_requests_new RENAME TO registration_requests")
                conn.commit()
    finally:
        conn.close()
