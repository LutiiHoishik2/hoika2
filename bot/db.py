"""
Функции для работы с базой данных WARLORD RP.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Optional


def _connect() -> sqlite3.Connection:
    from bot.config import DATABASE_PATH
    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ensure_settings_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS settings (
            scope TEXT NOT NULL,
            key TEXT NOT NULL,
            value TEXT,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (scope, key)
        )
        """
    )


DEFAULT_USER_SETTINGS = {"notifications": "1", "language": "ru"}
DEFAULT_ADMIN_SETTINGS = {"admin_notifications": "1", "auto_publish_cards": "1"}


def get_settings(scope: str) -> dict[str, str]:
    """Все настройки области scope (user:<tg_id> или admin)."""
    conn = _connect()
    try:
        _ensure_settings_table(conn)
        rows = conn.execute(
            "SELECT key, value FROM settings WHERE scope = ?", (scope,)
        ).fetchall()
        return {str(r["key"]): ("" if r["value"] is None else str(r["value"])) for r in rows}
    finally:
        conn.close()


def set_setting(scope: str, key: str, value: str) -> None:
    conn = _connect()
    try:
        _ensure_settings_table(conn)
        conn.execute(
            "INSERT INTO settings (scope, key, value, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(scope, key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (scope, key, str(value), _now_iso()),
        )
        conn.commit()
    finally:
        conn.close()


def get_user_settings(telegram_id: int) -> dict[str, str]:
    result = dict(DEFAULT_USER_SETTINGS)
    result.update(get_settings(f"user:{int(telegram_id)}"))
    return result


def set_user_setting(telegram_id: int, key: str, value: str) -> None:
    set_setting(f"user:{int(telegram_id)}", key, str(value))


def get_admin_settings() -> dict[str, str]:
    result = dict(DEFAULT_ADMIN_SETTINGS)
    result.update(get_settings("admin"))
    return result


def set_admin_setting(key: str, value: str) -> None:
    set_setting("admin", key, str(value))


def init_db() -> None:
    """Создаёт таблицу стран, если её нет."""
    conn = _connect()
    try:
        conn.executescript("""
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
            ruler_user_id INTEGER,
            army_accumulator REAL DEFAULT 0,
            mob_accumulator REAL DEFAULT 0,
            settlements_json TEXT DEFAULT '[]',
            tech_stock INTEGER DEFAULT 0,
            num_factories INTEGER DEFAULT 2,
            num_military_factories INTEGER DEFAULT 1,
            industry_json TEXT DEFAULT '{"factory": 2, "military_factory": 1}',
            research_json TEXT DEFAULT '[]',
            resources_json TEXT DEFAULT '[]',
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
        );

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
            created_at TEXT NOT NULL,
            card_message_id INTEGER
        );

        CREATE TABLE IF NOT EXISTS top_tables (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            field TEXT NOT NULL,
            order_type TEXT DEFAULT 'desc',
            entity_type TEXT DEFAULT 'country',
            created_at TEXT NOT NULL
        );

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

        CREATE TABLE IF NOT EXISTS country_cards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            country_name TEXT NOT NULL UNIQUE,
            message_id INTEGER NOT NULL,
            chat_id INTEGER NOT NULL,
            thread_id INTEGER NOT NULL,
            updated_at TEXT NOT NULL
        );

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

        CREATE TABLE IF NOT EXISTS import_state (
            topic_id INTEGER PRIMARY KEY,
            last_message_id INTEGER NOT NULL DEFAULT 0,
            last_message_date TEXT,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS settings (
            scope TEXT NOT NULL,
            key TEXT NOT NULL,
            value TEXT,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (scope, key)
        );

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

        CREATE TABLE IF NOT EXISTS security_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            username TEXT,
            content TEXT NOT NULL,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """)
        conn.commit()
    finally:
        conn.close()

    # Миграция: добавить ruler_user_id если колонки нет (для существующих БД)
    try:
        conn = _connect()
        try:
            conn.execute("ALTER TABLE countries ADD COLUMN ruler_user_id INTEGER")
            conn.commit()
        except sqlite3.OperationalError:
            pass  # Колонка уже существует
    finally:
        conn.close()

    # Миграция: добавить army_accumulator и mob_accumulator если нет
    try:
        conn = _connect()
        try:
            conn.execute("ALTER TABLE countries ADD COLUMN army_accumulator REAL DEFAULT 0")
            conn.commit()
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("ALTER TABLE countries ADD COLUMN mob_accumulator REAL DEFAULT 0")
            conn.commit()
        except sqlite3.OperationalError:
            pass
    finally:
        conn.close()

    # Миграция: поля карточки группировки и служебные колонки логов/токенов
    try:
        conn = _connect()
        for ddl in (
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
            "ALTER TABLE top_tables ADD COLUMN order_type TEXT DEFAULT 'desc'",
            "ALTER TABLE top_tables ADD COLUMN entity_type TEXT DEFAULT 'country'",
            "ALTER TABLE pending_news ADD COLUMN sender_id INTEGER",
            "ALTER TABLE pending_news ADD COLUMN sender_chat_id INTEGER",
            "ALTER TABLE pending_news ADD COLUMN sender_chat_username TEXT",
            "ALTER TABLE topic_queue ADD COLUMN sender_chat_id INTEGER",
            "ALTER TABLE topic_queue ADD COLUMN sender_chat_username TEXT",
            "ALTER TABLE countries ADD COLUMN channel_link TEXT DEFAULT ''",
        ):
            try:
                conn.execute(ddl)
                conn.commit()
            except sqlite3.OperationalError:
                pass
    finally:
        conn.close()

    # Миграция: даты создания/обновления страны
    try:
        conn = _connect()
        now = _now_iso()
        for ddl in (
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
        ):
            try:
                conn.execute(ddl)
                conn.commit()
            except sqlite3.OperationalError:
                pass
        conn.execute(
            "UPDATE countries SET created_at = COALESCE(created_at, ?), "
            "updated_at = COALESCE(updated_at, ?)",
            (now, now),
        )
        conn.execute(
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
        try:
            from core.economy import backfill_start_industry_sync
            backfill_start_industry_sync(conn)
        except Exception:
            pass
        try:
            from core.extra_tables import ensure_extra_tables
            ensure_extra_tables(conn)
        except Exception:
            pass
        try:
            conn.execute("UPDATE users SET role = 'supreme_admin' WHERE role = 'admin'")
        except Exception:
            pass
        conn.commit()
    finally:
        conn.close()


def get_active_countries() -> list[dict]:
    """Возвращает все активные страны."""
    conn = _connect()
    try:
        cur = conn.execute("SELECT * FROM countries WHERE status = 'active' ORDER BY name")
        return cur.fetchall()
    finally:
        conn.close()


def get_country_by_id(cid: int) -> dict | None:
    """Возвращает страну по ID."""
    conn = _connect()
    try:
        cur = conn.execute("SELECT * FROM countries WHERE id = ?", (cid,))
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_country_by_name(name: str) -> dict | None:
    """Возвращает страну по названию."""
    conn = _connect()
    try:
        cur = conn.execute("SELECT * FROM countries WHERE name = ?", (name,))
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_all_factions() -> list[dict]:
    """Вернуть все группировки (включая неактивные) для админ-панели."""
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM factions WHERE COALESCE(status, '') != 'invalid' ORDER BY name"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def update_faction_field_by_id(faction_id: int, field: str, value: Any, admin_id: int | None = None) -> tuple[bool, str]:
    """Обновить поле группировки с валидацией и записью changes_log (entity=faction)."""
    from .admin_fields import ALLOWED_FACTION_FIELDS, validate_faction_field

    if field not in ALLOWED_FACTION_FIELDS:
        return False, f"Поле '{field}' не разрешено для группировки."
    conn = _connect()
    try:
        row_obj = conn.execute("SELECT * FROM factions WHERE id = ?", (faction_id,)).fetchone()
        if not row_obj:
            return False, "Группировка не найдена"
        row = dict(row_obj)
        old_value = row.get(field)
        ok, normalized, err = validate_faction_field(field, value, row)
        if not ok:
            return False, err

        updates: dict[str, Any] = {field: normalized}
        # Синхронизируем устаревшие колонки base/dependency с новыми полями
        if field == "base_country" and "base" in row:
            updates["base"] = normalized
        if field == "depends_on_country" and "dependency" in row:
            updates["dependency"] = normalized
        if field == "commander" and "owner" in row and not row.get("owner"):
            updates["owner"] = normalized

        set_sql = ", ".join(f"{col} = ?" for col in updates)
        conn.execute(
            f"UPDATE factions SET {set_sql} WHERE id = ?",
            (*updates.values(), faction_id),
        )
        if str(old_value) != str(normalized):
            cols = {r[1] for r in conn.execute("PRAGMA table_info(changes_log)").fetchall()}
            names = [
                "country_name", "content", "event_type", "field", "old_value",
                "new_value", "reason", "entity", "admin_id", "created_at",
            ]
            values: list[Any] = [
                row.get("name") or str(faction_id),
                f"faction: {row.get('name') or faction_id}: {field}: {old_value} → {normalized} "
                f"(reason=manual_edit, admin_id={admin_id})",
                "manual_edit",
                field,
                None if old_value is None else str(old_value),
                None if normalized is None else str(normalized),
                "manual_edit",
                "faction",
                admin_id,
                _now_iso(),
            ]
            for idx, col in enumerate(names):
                if col not in cols:
                    values[idx] = None
            conn.execute(
                f"INSERT INTO changes_log ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
                values,
            )
        conn.commit()
        return True, f"{field} обновлён: {old_value} → {normalized}"
    except Exception as e:
        return False, str(e)
    finally:
        conn.close()


def get_active_factions() -> list[dict]:
    """Все активные группировки (для выбора при подтверждении заявок/анализе)."""
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM factions WHERE status = 'active' ORDER BY name"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_faction_by_id(faction_id: int) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM factions WHERE id = ?", (faction_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_faction_by_name(name: str) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM factions WHERE name = ?", (name,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_factions_for_country(country_name: str) -> list[dict]:
    """Активные группировки, связанные с территорией страны (по описанию/названию)."""
    conn = _connect()
    try:
        like = f"%{country_name}%"
        rows = conn.execute(
            "SELECT * FROM factions WHERE status = 'active' "
            "AND (description LIKE ? OR name LIKE ?) ORDER BY name",
            (like, like),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _set_manual_override(
    conn: sqlite3.Connection,
    row: dict[str, Any],
    field: str,
    value: Any,
) -> None:
    """Запомнить ручную правку поля (чтобы авто-пересчёт не затёр её сразу)."""
    try:
        overrides = json.loads(row.get("manual_override_json") or "{}")
        if not isinstance(overrides, dict):
            overrides = {}
    except (TypeError, ValueError):
        overrides = {}
    overrides[field] = value
    until = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat(timespec="seconds")
    conn.execute(
        "UPDATE countries SET manual_override_json = ?, manual_override_until = ? WHERE id = ?",
        (json.dumps(overrides, ensure_ascii=False), until, row.get("id")),
    )


def _write_manual_country_log(
    conn: sqlite3.Connection,
    country_name: str,
    field: str,
    old_value: Any,
    new_value: Any,
    admin_id: int | None,
) -> None:
    """Записать ручную правку страны в changes_log (entity=country, reason=manual_edit)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(changes_log)").fetchall()}
    names = [
        "country_name", "content", "event_type", "field", "old_value",
        "new_value", "reason", "entity", "admin_id", "created_at",
    ]
    values: list[Any] = [
        country_name,
        f"{field}: {old_value} → {new_value} (reason=manual_edit, admin_id={admin_id})",
        "manual_edit",
        field,
        None if old_value is None else str(old_value),
        None if new_value is None else str(new_value),
        "manual_edit",
        "country",
        admin_id,
        _now_iso(),
    ]
    for idx, col in enumerate(names):
        if col not in cols:
            values[idx] = None
    conn.execute(
        f"INSERT INTO changes_log ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
        values,
    )


def update_country_field(country_name: str, field: str, value: Any, admin_id: int | None = None) -> tuple[bool, str]:
    """Обновить поле страны по имени (с валидацией и changes_log для ручных правок)."""
    conn = _connect()
    try:
        row = conn.execute("SELECT id FROM countries WHERE name = ?", (country_name,)).fetchone()
        if not row:
            return False, f"Страна '{country_name}' не найдена"
        cid = int(row["id"])
    finally:
        conn.close()
    if not cid:
        return False, f"Страна '{country_name}' не найдена"
    return update_country_field_by_id(cid, field, value, admin_id=admin_id)


def _log_capacity_change(
    conn,
    country_name: str,
    old_cap: int,
    new_cap: int,
    reason: str = "capacity_change",
    detail: str = "",
) -> None:
    """Block 4: запись changes_log reason=capacity_change при стройке/сносе НП."""
    try:
        conn.execute(
            "INSERT INTO changes_log (country_name, content, event_type, field, old_value, new_value, "
            "reason, entity, created_at) VALUES (?, ?, 'capacity_change', 'population_capacity', ?, ?, ?, 'country', ?)",
            (
                country_name,
                f"population_capacity: {old_cap} → {new_cap} (reason={reason}"
                + (f", object={detail}" if detail else "") + ")",
                str(old_cap),
                str(new_cap),
                reason,
                _now_iso(),
            ),
        )
    except Exception:  # noqa: BLE001
        pass


def update_country_field_by_id(cid: int, field: str, value: Any, admin_id: int | None = None) -> tuple[bool, str]:
    """Обновить поле страны по ID.
    При admin_id (ручная правка админа): валидация, manual_override и changes_log(manual_edit)."""
    from .admin_fields import ALLOWED_COUNTRY_FIELDS, validate_country_field

    if field not in ALLOWED_COUNTRY_FIELDS:
        return False, f"Поле '{field}' не разрешено для редактирования."
    conn = _connect()
    try:
        row_obj = conn.execute("SELECT * FROM countries WHERE id = ?", (cid,)).fetchone()
        if not row_obj:
            return False, "Страна не найдена"
        row = dict(row_obj)
        old_value = row.get(field)
        manual = admin_id is not None
        if manual:
            ok, normalized, err = validate_country_field(field, value, row)
            if not ok:
                return False, err
        else:
            normalized = value
        conn.execute(
            f"UPDATE countries SET {field} = ?, updated_at = ? WHERE id = ?",
            (normalized, _now_iso(), cid),
        )
        if field == "settlements_json":
            try:
                from core.population import calculate_capacity_from_settlements

                old_cap = int(calculate_capacity_from_settlements(row.get("settlements_json")) or 380)
                new_cap = int(calculate_capacity_from_settlements(normalized) or 380)
                conn.execute(
                    "UPDATE countries SET population_capacity = ?, updated_at = ? WHERE id = ?",
                    (new_cap, _now_iso(), cid),
                )
                if new_cap != old_cap:
                    _log_capacity_change(conn, row.get("name") or "", old_cap, new_cap, "capacity_change")
            except Exception:  # noqa: BLE001
                pass
        if manual:
            _set_manual_override(conn, row, field, normalized)
            _write_manual_country_log(conn, row.get("name") or "", field, old_value, normalized, admin_id)
        conn.commit()
        return True, f"{field} обновлён: {old_value} → {normalized}"
    except Exception as e:
        return False, str(e)
    finally:
        conn.close()


_ENTITY_FIELD_MAP = {
    "settlement": "settlements_json",
    "поселение": "settlements_json",
    "населённый пункт": "settlements_json",
    "населенный пункт": "settlements_json",
    "industry": "industry_json",
    "промышленность": "industry_json",
    "research": "research_json",
    "исследование": "research_json",
    "resource": "resources_json",
    "ресурс": "resources_json",
}


def _entity_field_name(entity_type: str) -> str | None:
    return _ENTITY_FIELD_MAP.get(str(entity_type or "").strip().lower())


def _parse_entity_list(raw: Any) -> list:
    try:
        data = json.loads(raw) if isinstance(raw, str) else (raw or [])
        return data if isinstance(data, list) else []
    except (TypeError, ValueError):
        return []


def _entity_matches(entry: Any, entity_name: str) -> bool:
    target = str(entity_name or "").strip().casefold()
    if isinstance(entry, dict):
        return str(entry.get("name") or entry.get("title") or "").strip().casefold() == target
    return str(entry or "").strip().casefold() == target


def _build_settlement(entity_name: str) -> dict[str, str]:
    from core.population import SETTLEMENT_CAPACITY

    name = str(entity_name or "").strip()
    parts = name.replace(":", " ", 1).split(None, 1)
    if len(parts) == 2 and parts[0].casefold() in SETTLEMENT_CAPACITY:
        return {"type": parts[0].casefold(), "name": parts[1].strip()}
    return {"type": "посёлок", "name": name}


def add_entity(country_name: str, entity_type: str, entity_name: str, admin_id: int | None = None) -> tuple[bool, str]:
    """Добавить объект (населённый пункт, промышленность, исследование, ресурс) стране."""
    field = _entity_field_name(entity_type)
    if not field:
        return False, f"Неизвестный тип объекта: {entity_type}"
    entity_name = str(entity_name or "").strip()
    if not entity_name:
        return False, "Нужно название объекта"
    conn = _connect()
    try:
        row_obj = conn.execute("SELECT * FROM countries WHERE name = ?", (country_name,)).fetchone()
        if not row_obj:
            return False, f"Страна '{country_name}' не найдена"
        row = dict(row_obj)
        items = _parse_entity_list(row.get(field))
        if any(_entity_matches(e, entity_name) for e in items):
            return False, f"Объект '{entity_name}' уже есть"
        item: Any = _build_settlement(entity_name) if field == "settlements_json" else {"name": entity_name}
        items.append(item)
        new_value = json.dumps(items, ensure_ascii=False)
        conn.execute(
            f"UPDATE countries SET {field} = ?, updated_at = ? WHERE id = ?",
            (new_value, _now_iso(), row["id"]),
        )
        if field == "settlements_json":
            try:
                from core.population import calculate_capacity_from_settlements

                old_cap = int(calculate_capacity_from_settlements(row.get(field)) or 380)
                new_cap = int(calculate_capacity_from_settlements(new_value) or 380)
                conn.execute(
                    "UPDATE countries SET population_capacity = ? WHERE id = ?",
                    (new_cap, row["id"]),
                )
                if new_cap != old_cap:
                    _log_capacity_change(conn, country_name, old_cap, new_cap, "capacity_change", entity_name)
            except Exception:  # noqa: BLE001
                pass
        if admin_id is not None:
            _set_manual_override(conn, row, field, new_value)
            _write_manual_country_log(
                conn, country_name, field, row.get(field), new_value, admin_id
            )
        conn.commit()
        return True, f"Объект '{entity_name}' типа '{entity_type}' добавлен стране {country_name}"
    except Exception as e:
        return False, str(e)
    finally:
        conn.close()


def remove_entity(country_name: str, entity_type: str, entity_name: str, admin_id: int | None = None) -> tuple[bool, str]:
    """Удалить объект страны."""
    field = _entity_field_name(entity_type)
    if not field:
        return False, f"Неизвестный тип объекта: {entity_type}"
    entity_name = str(entity_name or "").strip()
    if not entity_name:
        return False, "Нужно название объекта"
    conn = _connect()
    try:
        row_obj = conn.execute("SELECT * FROM countries WHERE name = ?", (country_name,)).fetchone()
        if not row_obj:
            return False, f"Страна '{country_name}' не найдена"
        row = dict(row_obj)
        items = _parse_entity_list(row.get(field))
        kept = [e for e in items if not _entity_matches(e, entity_name)]
        if len(kept) == len(items):
            return False, f"Объект '{entity_name}' не найден"
        new_value = json.dumps(kept, ensure_ascii=False)
        conn.execute(
            f"UPDATE countries SET {field} = ?, updated_at = ? WHERE id = ?",
            (new_value, _now_iso(), row["id"]),
        )
        if field == "settlements_json":
            try:
                from core.population import calculate_capacity_from_settlements

                old_cap = int(calculate_capacity_from_settlements(row.get(field)) or 380)
                new_cap = int(calculate_capacity_from_settlements(new_value) or 380)
                conn.execute(
                    "UPDATE countries SET population_capacity = ? WHERE id = ?",
                    (new_cap, row["id"]),
                )
                if new_cap != old_cap:
                    _log_capacity_change(conn, country_name, old_cap, new_cap, "capacity_change", entity_name)
            except Exception:  # noqa: BLE001
                pass
        if admin_id is not None:
            _set_manual_override(conn, row, field, new_value)
            _write_manual_country_log(
                conn, country_name, field, row.get(field), new_value, admin_id
            )
        conn.commit()
        return True, f"Объект '{entity_name}' типа '{entity_type}' удалён из страны {country_name}"
    except Exception as e:
        return False, str(e)
    finally:
        conn.close()


def anreg_country(country_name: str) -> tuple[bool, str]:
    """Анрег страны - полное удаление из БД."""
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM countries WHERE name = ?", (country_name,))
        conn.commit()
        if cur.rowcount == 0:
            return False, f"Страна '{country_name}' не найдена"
        return True, f"Страна '{country_name}' анрегнута и удалена из БД"
    except Exception as e:
        return False, str(e)
    finally:
        conn.close()


def log_error(context: str, message: str) -> None:
    """Записать ошибку в лог."""
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO error_log (context, message, created_at) VALUES (?, ?, ?)",
            (context, message, _now_iso()),
        )
        conn.commit()
    except Exception:
        pass  # Если таблицы ещё нет, просто игнорируем
    finally:
        conn.close()


def safe_get(row: sqlite3.Row | None, key: str, default: Any = None) -> Any:
    """Безопасное получение значения из sqlite3.Row/dict с поддержкой .get()-like семантики."""
    if row is None:
        return default
    try:
        val = row[key]
    except (KeyError, IndexError, TypeError):
        return default
    return val if val is not None else default


# =====================================================================
# Pending news (модерация новостей из темы)
# =====================================================================

def save_pending_news_ex(
    country_name: str | None,
    content: str,
    message_id: int | None = None,
    chat_id: int | None = None,
    thread_id: int | None = None,
    sender_id: int | None = None,
    sender_chat_id: int | None = None,
    sender_chat_username: str | None = None,
) -> tuple[int, bool]:
    """Сохранить новость в pending_news.
    Возвращает (id, created): created=False, если запись с тем же
    (chat_id, thread_id, message_id) уже существует."""
    conn = _connect()
    try:
        if message_id is not None and thread_id is not None:
            existing = conn.execute(
                """SELECT id FROM pending_news
                   WHERE message_id = ? AND thread_id = ?
                     AND COALESCE(chat_id, 0) = COALESCE(?, 0)
                   ORDER BY id DESC LIMIT 1""",
                (message_id, thread_id, chat_id),
            ).fetchone()
            if existing:
                return int(existing["id"]), False
        cur = conn.execute(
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
                _now_iso(),
            ),
        )
        conn.commit()
        return int(cur.lastrowid), True
    finally:
        conn.close()


def save_pending_news(
    country_name: str | None,
    content: str,
    message_id: int | None = None,
    chat_id: int | None = None,
    thread_id: int | None = None,
    sender_id: int | None = None,
    sender_chat_id: int | None = None,
    sender_chat_username: str | None = None,
) -> int:
    """Сохранить необработанную новость в pending_news. Вернуть ID записи.
    Дубликаты с тем же (chat_id, thread_id, message_id) не создаются."""
    return save_pending_news_ex(
        country_name=country_name,
        content=content,
        message_id=message_id,
        chat_id=chat_id,
        thread_id=thread_id,
        sender_id=sender_id,
        sender_chat_id=sender_chat_id,
        sender_chat_username=sender_chat_username,
    )[0]


def get_import_state(topic_id: int) -> dict[str, Any]:
    """Вернуть последний импортированный message_id/дату для темы."""
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT last_message_id, last_message_date FROM import_state WHERE topic_id = ?",
            (topic_id,),
        ).fetchone()
        if not row:
            return {"last_message_id": 0, "last_message_date": None}
        return {
            "last_message_id": int(row["last_message_id"] or 0),
            "last_message_date": row["last_message_date"],
        }
    finally:
        conn.close()


def set_import_state(
    topic_id: int,
    last_message_id: int,
    last_message_date: str | None = None,
) -> None:
    """Сохранить прогресс импорта темы (message_id не уменьшается)."""
    if not topic_id:
        return
    conn = _connect()
    try:
        now = _now_iso()
        row = conn.execute(
            "SELECT last_message_id, last_message_date FROM import_state WHERE topic_id = ?",
            (topic_id,),
        ).fetchone()
        new_id = int(last_message_id or 0)
        if row is None:
            conn.execute(
                """INSERT INTO import_state
                   (topic_id, last_message_id, last_message_date, updated_at)
                   VALUES (?, ?, ?, ?)""",
                (topic_id, new_id, last_message_date, now),
            )
        else:
            cur_id = int(row["last_message_id"] or 0)
            final_id = max(cur_id, new_id)
            final_date = last_message_date if new_id >= cur_id and last_message_date else row["last_message_date"]
            conn.execute(
                """UPDATE import_state
                   SET last_message_id = ?, last_message_date = ?, updated_at = ?
                   WHERE topic_id = ?""",
                (final_id, final_date, now, topic_id),
            )
        conn.commit()
    finally:
        conn.close()


def reset_import_state(topic_id: int | None = None) -> int:
    """Сбросить прогресс импорта (всех тем или одной). Вернуть число удалённых строк."""
    conn = _connect()
    try:
        if topic_id is None:
            cur = conn.execute("DELETE FROM import_state")
        else:
            cur = conn.execute("DELETE FROM import_state WHERE topic_id = ?", (topic_id,))
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def get_pending_news(
    limit: int = 10,
    thread_id: int | None = None,
    exclude_ids: set[int] | list[int] | None = None,
) -> list[dict]:
    """Получить необработанные новости (по limit штук).
    Если передан thread_id — только из указанной темы.
    exclude_ids — id, которые временно пропустить (например, «застрявшие» с ошибкой)."""
    conn = _connect()
    try:
        sql = "SELECT * FROM pending_news WHERE processed = 0"
        params: list[Any] = []
        if thread_id is not None:
            sql += " AND thread_id = ?"
            params.append(thread_id)
        if exclude_ids:
            ex = sorted({int(x) for x in exclude_ids})
            sql += f" AND id NOT IN ({','.join('?' for _ in ex)})"
            params.extend(ex)
        sql += " ORDER BY id ASC LIMIT ?"
        params.append(limit)
        cur = conn.execute(sql, params)
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def get_country_summary_cache(country_name: str) -> dict[str, Any]:
    """Сохранённый кэш «📝 Итоги» страны (ключ, id новостей, текст)."""
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT last_summary_key, last_summary_news_ids, last_summary_text "
            "FROM countries WHERE name = ?",
            (country_name,),
        ).fetchone()
        return dict(row) if row else {}
    finally:
        conn.close()


def save_country_summary_cache(
    country_name: str,
    key: str,
    news_ids: list | None,
    text: str,
) -> None:
    """Сохранить кэш «📝 Итоги» страны в БД (переживает рестарт)."""
    ids_raw = ",".join(str(i) for i in (news_ids or []) if i is not None)
    conn = _connect()
    try:
        conn.execute(
            "UPDATE countries SET last_summary_key = ?, last_summary_news_ids = ?, "
            "last_summary_text = ? WHERE name = ?",
            (str(key or ""), ids_raw, str(text or ""), country_name),
        )
        conn.commit()
    finally:
        conn.close()


def get_recent_country_news(
    country_name: str,
    limit: int = 3,
    thread_id: int | None = None,
) -> list[dict]:
    """Последние новости страны из pending_news (для краткого пересказа в карточке).

    Учитывает записи, где country_name не заполнен (импорт userbot), но страна
    упоминается в тексте новости (с падежами/алиасами).
    """
    if not country_name or not str(country_name).strip():
        return []
    if thread_id is None:
        from bot.config import NEWS_TOPIC_ID

        thread_id = NEWS_TOPIC_ID
    scan_limit = max(limit * 100, 5000)
    conn = _connect()
    try:
        if thread_id:
            cur = conn.execute(
                "SELECT id, country_name, content, created_at, processed FROM pending_news "
                "WHERE thread_id = ? AND content IS NOT NULL AND TRIM(content) != '' "
                "ORDER BY id DESC LIMIT ?",
                (thread_id, scan_limit),
            )
        else:
            cur = conn.execute(
                "SELECT id, country_name, content, created_at, processed FROM pending_news "
                "WHERE content IS NOT NULL AND TRIM(content) != '' "
                "ORDER BY id DESC LIMIT ?",
                (scan_limit,),
            )
        rows = cur.fetchall()
    finally:
        conn.close()

    from .news import (
        _country_news_subject_match,
        _find_country_by_name_or_alias,
    )

    target = str(country_name).strip()
    target_cf = target.casefold()
    result: list[dict] = []
    for row in rows:
        item = dict(row)
        assigned = str(item.get("country_name") or "").strip()
        content = str(item.get("content") or "")
        matched = False
        if assigned:
            matched = assigned == target or assigned.casefold() == target_cf
            if not matched:
                try:
                    matched = _find_country_by_name_or_alias(assigned) == target
                except Exception:  # noqa: BLE001
                    matched = False
            if not matched:
                # Новость закреплена за другой страной: включаем только если
                # целевая страна — главный субъект новости (а не вскользь).
                try:
                    matched = bool(_country_news_subject_match(content, target))
                except Exception:  # noqa: BLE001
                    matched = False
        else:
            try:
                matched = bool(_country_news_subject_match(content, target))
            except Exception:  # noqa: BLE001
                matched = False
        if matched:
            result.append(item)
            if len(result) >= limit:
                break
    return result


def get_recent_faction_news(
    faction_name: str,
    limit: int = 3,
    thread_id: int | None = None,
) -> list[dict]:
    """Последние новости группировки из pending_news по имени/алиасу."""
    if not faction_name or not str(faction_name).strip():
        return []
    if thread_id is None:
        from bot.config import NEWS_TOPIC_ID

        thread_id = NEWS_TOPIC_ID
    scan_limit = max(limit * 100, 5000)
    conn = _connect()
    try:
        if thread_id:
            cur = conn.execute(
                "SELECT id, country_name, content, created_at, processed FROM pending_news "
                "WHERE thread_id = ? AND content IS NOT NULL AND TRIM(content) != '' "
                "ORDER BY id DESC LIMIT ?",
                (thread_id, scan_limit),
            )
        else:
            cur = conn.execute(
                "SELECT id, country_name, content, created_at, processed FROM pending_news "
                "WHERE content IS NOT NULL AND TRIM(content) != '' "
                "ORDER BY id DESC LIMIT ?",
                (scan_limit,),
            )
        rows = cur.fetchall()
    finally:
        conn.close()

    from .news import _faction_mentioned_in_text

    target = str(faction_name).strip()
    result: list[dict] = []
    for row in rows:
        item = dict(row)
        content = str(item.get("content") or "")
        if _faction_mentioned_in_text(content, target):
            result.append(item)
            if len(result) >= limit:
                break
    return result


def mark_news_processed(news_id: int) -> None:
    """Пометить новость (и её дубликаты по message_id+thread_id) как обработанную."""
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT message_id, thread_id, chat_id FROM pending_news WHERE id = ?",
            (news_id,),
        ).fetchone()
        if row and row["message_id"] is not None and row["thread_id"] is not None:
            conn.execute(
                """UPDATE pending_news SET processed = 1
                   WHERE message_id = ? AND thread_id = ?
                     AND COALESCE(chat_id, 0) = COALESCE(?, 0)""",
                (row["message_id"], row["thread_id"], row["chat_id"]),
            )
        else:
            conn.execute(
                "UPDATE pending_news SET processed = 1 WHERE id = ?",
                (news_id,),
            )
        conn.commit()
    finally:
        conn.close()


def set_news_processed(news_id: int, processed: int) -> None:
    """Точечно выставить processed конкретной новости (для сброса processed=0 при ошибке)."""
    conn = _connect()
    try:
        conn.execute(
            "UPDATE pending_news SET processed = ? WHERE id = ?",
            (1 if processed else 0, news_id),
        )
        conn.commit()
    finally:
        conn.close()


def get_pending_news_by_topic_null_country(topic_id: int, limit: int = 100) -> list[dict]:
    """Получить необработанные новости из темы без страны (от userbot импорта)."""
    conn = _connect()
    try:
        cur = conn.execute(
            "SELECT * FROM pending_news WHERE processed = 0 AND thread_id = ? AND country_name IS NULL ORDER BY id ASC LIMIT ?",
            (topic_id, limit),
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def save_change_log(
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
    """Записать событие в changes_log (в т.ч. структурированные field/old/new/reason, message_id/event_index)."""
    conn = _connect()
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(changes_log)").fetchall()}
        names = [
            "country_name", "content", "event_type", "field", "old_value",
            "new_value", "reason", "message_id", "event_index",
            "entity", "admin_id", "created_at",
        ]
        values: list[Any] = [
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
            _now_iso(),
        ]
        for idx, col in enumerate(names):
            if col not in cols:
                values[idx] = None
        placeholders = ", ".join("?" for _ in names)
        conn.execute(
            f"INSERT INTO changes_log ({', '.join(names)}) VALUES ({placeholders})",
            values,
        )
        conn.commit()
    finally:
        conn.close()


# =====================================================================
# Карточки стран (хранение message_id для редактирования в теме)
# =====================================================================

def get_card_message(country_name: str) -> dict | None:
    """Вернуть сохранённое сообщение карточки страны (или None)."""
    conn = _connect()
    try:
        cur = conn.execute(
            "SELECT * FROM country_cards WHERE country_name = ?",
            (country_name,),
        )
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def save_card_message(
    country_name: str,
    message_id: int,
    chat_id: int,
    thread_id: int,
) -> None:
    """Создать или обновить запись о сообщении карточки страны."""
    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO country_cards (country_name, message_id, chat_id, thread_id, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(country_name) DO UPDATE SET
                message_id = excluded.message_id,
                chat_id = excluded.chat_id,
                thread_id = excluded.thread_id,
                updated_at = excluded.updated_at
            """,
            (country_name, message_id, chat_id, thread_id, _now_iso()),
        )
        conn.commit()
    finally:
        conn.close()


# =====================================================================
# Очередь сообщений из тем супергруппы (ручная обработка админом)
# =====================================================================

def save_topic_message(
    topic_id: int,
    message_id: int,
    content: str,
    sender_id: int | None = None,
    sender_chat_id: int | None = None,
    sender_chat_username: str | None = None,
) -> int:
    """Сохранить сообщение из темы в очередь на обработку. Вернуть ID записи."""
    conn = _connect()
    try:
        cur = conn.execute(
            """INSERT OR IGNORE INTO topic_queue
               (topic_id, message_id, content, sender_id, sender_chat_id,
                sender_chat_username, created_at, processed)
               VALUES (?, ?, ?, ?, ?, ?, ?, 0)""",
            (
                topic_id,
                message_id,
                content,
                sender_id,
                sender_chat_id,
                sender_chat_username,
                _now_iso(),
            ),
        )
        conn.commit()
        return cur.lastrowid or 0
    finally:
        conn.close()


def get_unprocessed_topic_messages(limit: int = 50) -> list[dict]:
    """Получить необработанные сообщения из очереди тем."""
    conn = _connect()
    try:
        cur = conn.execute(
            "SELECT * FROM topic_queue WHERE processed = 0 ORDER BY id ASC LIMIT ?",
            (limit,),
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def get_unprocessed_by_topic(topic_id: int, limit: int = 50) -> list[dict]:
    """Получить необработанные сообщения конкретной темы."""
    conn = _connect()
    try:
        cur = conn.execute(
            "SELECT * FROM topic_queue WHERE topic_id = ? AND processed = 0 ORDER BY id ASC LIMIT ?",
            (topic_id, limit),
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def mark_topic_message_processed(queue_id: int) -> None:
    """Пометить сообщение из очереди как обработанное."""
    conn = _connect()
    try:
        conn.execute(
            "UPDATE topic_queue SET processed = 1 WHERE id = ?",
            (queue_id,),
        )
        conn.commit()
    finally:
        conn.close()


def clear_topic_queue() -> int:
    """Очистить всю очередь topic_queue. Вернуть число удалённых записей."""
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM topic_queue")
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def clear_pending_news() -> int:
    """Очистить всю таблицу pending_news. Вернуть число удалённых записей."""
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM pending_news")
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def count_topic_queue() -> int:
    """Вернуть число записей в topic_queue."""
    conn = _connect()
    try:
        cur = conn.execute("SELECT COUNT(*) FROM topic_queue")
        return cur.fetchone()[0]
    finally:
        conn.close()


def count_pending_news() -> int:
    """Вернуть число записей в pending_news."""
    conn = _connect()
    try:
        cur = conn.execute("SELECT COUNT(*) FROM pending_news")
        return cur.fetchone()[0]
    finally:
        conn.close()


def save_token_usage(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cached: int,
    route: str,
    user_id: object = None,
    reason: str | None = None,
) -> None:
    """Записать использование токенов в token_usage (с user_id/reason при наличии колонок)."""
    conn = _connect()
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(token_usage)").fetchall()}
        if {"user_id", "reason"}.issubset(cols):
            conn.execute(
                """INSERT INTO token_usage
                   (model, input_tokens, output_tokens, cached, route, user_id, reason, timestamp)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    model,
                    input_tokens,
                    output_tokens,
                    1 if cached else 0,
                    route,
                    None if user_id is None else str(user_id),
                    reason,
                    _now_iso(),
                ),
            )
        else:
            conn.execute(
                """INSERT INTO token_usage (model, input_tokens, output_tokens, cached, route, timestamp)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (model, input_tokens, output_tokens, 1 if cached else 0, route, _now_iso()),
            )
        conn.commit()
    finally:
        conn.close()


def get_daily_token_stats() -> dict:
    """Вернуть статистику токенов за сегодня."""
    conn = _connect()
    try:
        cur = conn.execute(
            """SELECT model,
                   SUM(input_tokens) as total_input,
                   SUM(output_tokens) as total_output,
                   SUM(cached) as total_cached,
                   COUNT(*) as total_calls
               FROM token_usage
               WHERE date(timestamp) = date('now')
               GROUP BY model"""
        )
        rows = cur.fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def save_security_log(user_id: int, username: str | None, content: str, reason: str) -> None:
    """Записать инцидент безопасности (джейлбрейк/оффтоп) в security_log."""
    conn = _connect()
    try:
        conn.execute(
            """INSERT INTO security_log (user_id, username, content, reason, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (user_id, username, content, reason, _now_iso()),
        )
        conn.commit()
    finally:
        conn.close()
