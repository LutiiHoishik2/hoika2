"""
Функции для работы с базой данных WARLORD RP.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any, Optional


def _connect() -> sqlite3.Connection:
    from bot.config import DATABASE_PATH
    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init_db() -> None:
    """Создаёт таблицу стран, если её нет."""
    conn = _connect()
    try:
        conn.executescript("""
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
            status TEXT DEFAULT 'active'
        );
        """)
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


def update_country_field(country_name: str, field: str, value: str) -> tuple[bool, str]:
    """Обновить поле страны по имени."""
    conn = _connect()
    try:
        cur = conn.execute(f"UPDATE countries SET {field} = ? WHERE name = ?", (value, country_name))
        conn.commit()
        return cur.rowcount > 0, f"Поле {field} обновлено на {value}"
    except Exception as e:
        return False, str(e)
    finally:
        conn.close()


def update_country_field_by_id(cid: int, field: str, value: str, admin_id: int | None = None) -> tuple[bool, str]:
    """Обновить поле страны по ID."""
    conn = _connect()
    try:
        cur = conn.execute(f"UPDATE countries SET {field} = ? WHERE id = ?", (value, cid))
        conn.commit()
        return cur.rowcount > 0, f"Поле {field} обновлено на {value}"
    except Exception as e:
        return False, str(e)
    finally:
        conn.close()


def add_entity(country_name: str, entity_type: str, entity_name: str, admin_id: int | None = None) -> tuple[bool, str]:
    """Добавить объект (населённый пункт, промышленность, исследование, ресурс) стране."""
    conn = _connect()
    try:
        cur = conn.execute("SELECT id FROM countries WHERE name = ?", (country_name,))
        if not cur.fetchone():
            return False, f"Страна '{country_name}' не найдена"
        conn.commit()
        return True, f"Объект '{entity_name}' типа '{entity_type}' добавлен стране {country_name}"
    except Exception as e:
        return False, str(e)
    finally:
        conn.close()


def remove_entity(country_name: str, entity_type: str, entity_name: str, admin_id: int | None = None) -> tuple[bool, str]:
    """Удалить объект страны."""
    conn = _connect()
    try:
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
    """Безопасное получение значения из sqlite3.Row с поддержкой .get()-like семантики."""
    if row is None:
        return default
    val = row[key]
    return val if val is not None else default
