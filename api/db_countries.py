"""
Функции для работы со странами (админские правки).
"""
from __future__ import annotations

import json
from typing import Any

from core.population import (
    calculate_capacity_from_settlements,
    parse_settlements,
    start_settlements_json,
)


def _connect():
    import sqlite3
    from bot.config import DATABASE_PATH

    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def update_country_field(
    country_name: str, field: str, value: str, admin_id: int | None = None
) -> tuple[bool, str]:
    """Точечно обновить одно поле страны."""
    ALLOWED = {
        "population",
        "budget",
        "income_daily",
        "expenses_daily",
        "army_infantry",
        "stability",
        "war_support",
        "happiness",
        "tax_level",
        "ruler",
        "party",
        "ideology",
        "color",
        "flag_file_id",
    }
    if field not in ALLOWED:
        return False, f"Поле '{field}' не разрешено для редактирования."

    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM countries WHERE name = ?", (country_name,)).fetchone()
        if not row:
            return False, f"Страна '{country_name}' не найдена."

        old_value = row[field]

        # Валидация числовых полей
        if field in ("population", "army_infantry"):
            try:
                val = int(value)
                if val < 0:
                    return False, f"{field} не может быть отрицательным"
            except ValueError:
                return False, f"{field} должен быть числом"
        elif field in ("budget", "income_daily", "expenses_daily"):
            try:
                val = float(value)
            except ValueError:
                return False, f"{field} должен быть числом"
        elif field in ("stability", "happiness", "war_support"):
            try:
                val = float(value)
                if not (0 <= val <= 100):
                    return False, f"{field} должен быть в диапазоне 0-100"
            except ValueError:
                return False, f"{field} должен быть числом"

        conn.execute(f"UPDATE countries SET {field} = ?, updated_at = ? WHERE name = ?", (value, _now_iso(), country_name))
        if field in ("population", "army_infantry", "war_support", "happiness"):
            from core.military import clamp_army

            updated_row = dict(
                conn.execute(
                    "SELECT * FROM countries WHERE name = ?", (country_name,)
                ).fetchone()
            )
            clamped_army = int(clamp_army(updated_row).get("army_infantry", 0) or 0)
            if clamped_army != int(updated_row.get("army_infantry") or 0):
                conn.execute(
                    "UPDATE countries SET army_infantry = ?, updated_at = ? WHERE name = ?",
                    (clamped_army, _now_iso(), country_name),
                )
        conn.commit()
        return True, f"{field} обновлён: {old_value} → {value}"
    finally:
        conn.close()


def get_all_countries() -> list[dict]:
    """Вернуть все страны (включая неактивные) для админ-панели."""
    conn = _connect()
    try:
        cur = conn.execute("SELECT * FROM countries ORDER BY name")
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def delete_country(country_name: str) -> tuple[bool, str]:
    """Удалить страну из БД."""
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM countries WHERE name = ?", (country_name,))
        conn.commit()
        if cur.rowcount == 0:
            return False, f"Страна '{country_name}' не найдена"
        return True, f"Страна '{country_name}' удалена"
    finally:
        conn.close()


def anreg_country(
    country_name: str, admin_id: int | None = None, admin_username: str | None = None
) -> tuple[bool, str]:
    """Анрег страны (обнуление показателей, не удаление из БД)."""
    conn = _connect()
    try:
        conn.execute(
            "UPDATE countries SET status = 'anreg', population = 0, budget = 0, "
            "income_daily = 0, expenses_daily = 0, army_infantry = 0, "
            "army_light_vehicles = 0, army_heavy_wheeled = 0, army_artillery = 0, "
            "army_drones = 0, army_navy = 0, stability = 0, happiness = 0, "
            "war_support = 0, updated_at = ? WHERE name = ?",
            (_now_iso(), country_name),
        )
        conn.commit()
        return True, f"Страна '{country_name}' анрегнута"
    finally:
        conn.close()


def create_country(data: dict, admin_id: int | None = None) -> tuple[bool, str]:
    """Создать новую страну."""
    name = str(data.get("name") or "").strip()
    if not name:
        return False, "Нужно название страны"
    data = {**data, "name": name}
    conn = _connect()
    try:
        cur = conn.execute("SELECT id FROM countries WHERE name = ?", (data["name"],))
        if cur.fetchone():
            return False, f"Страна '{data['name']}' уже существует"

        try:
            pop_value = int(data.get("population", 120) or 120)
        except (TypeError, ValueError):
            pop_value = 120
        try:
            army_value = int(data.get("army_infantry", 50) or 50)
        except (TypeError, ValueError):
            army_value = 50
        army_value = max(0, min(army_value, 50, max(0, pop_value - 1)))
        settlements_items = parse_settlements(data.get("settlements_json"))
        if not settlements_items:
            settlements_value = start_settlements_json()
        else:
            settlements_value = json.dumps(settlements_items, ensure_ascii=False)
        cap_value = calculate_capacity_from_settlements(settlements_value)

        now = _now_iso()
        conn.execute(
            """INSERT INTO countries (
                name, status, population, population_capacity, settlements_json, budget,
                income_daily, expenses_daily, army_infantry, army_light_vehicles,
                army_heavy_wheeled, army_artillery, army_drones, army_navy,
                stability, happiness, war_support, tax_level, ruler, party,
                ideology, color, ruler_user_id, flag_file_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                data["name"],
                data.get("status", "active"),
                pop_value,
                cap_value,
                settlements_value,
                data.get("budget", 100000),
                data.get("income_daily", 0),
                data.get("expenses_daily", 0),
                army_value,
                data.get("army_light_vehicles", 0),
                data.get("army_heavy_wheeled", 0),
                data.get("army_artillery", 0),
                data.get("army_drones", 0),
                data.get("army_navy", 0),
                data.get("stability", 70),
                data.get("happiness", 50),
                data.get("war_support", 50),
                data.get("tax_level", "Средний"),
                data.get("ruler", ""),
                data.get("party", ""),
                data.get("ideology", ""),
                data.get("color", ""),
                data.get("ruler_user_id"),
                data.get("flag_file_id", ""),
                now,
                now,
            ),
        )
        conn.commit()
        return True, f"Страна '{data['name']}' создана"
    finally:
        conn.close()


def create_faction(data: dict, admin_id: int | None = None) -> tuple[bool, str]:
    """Создать новую группировку (фракцию) со стартовыми значениями."""
    conn = _connect()
    try:
        cur = conn.execute("SELECT id FROM factions WHERE name = ?", (data["name"],))
        if cur.fetchone():
            return False, f"Группировка '{data['name']}' уже существует"

        conn.execute(
            """INSERT INTO factions (
                name, strength, budget, status, owner_telegram_id, description, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                data["name"],
                data.get("strength", 0),
                data.get("budget", 0),
                data.get("status", "active"),
                data.get("owner_telegram_id"),
                data.get("description", ""),
                _now_iso(),
            ),
        )
        conn.commit()
        return True, f"Группировка '{data['name']}' создана"
    finally:
        conn.close()


def _now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_logs(log_type: str) -> list[dict]:
    """Возвращает последние 100 записей из указанной таблицы логов."""
    import sqlite3
    from bot.config import DATABASE_PATH

    ALLOWED = {"security_log", "error_log", "changes_log"}
    if log_type not in ALLOWED:
        return []
    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.execute(
            f"SELECT * FROM {log_type} ORDER BY id DESC LIMIT 100"
        )
        return [dict(r) for r in cur.fetchall()]
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()


def rename_country(country_id: int, new_name: str, admin_id: int | None = None) -> tuple[bool, str]:
    """Переименовать страну по ID."""
    import sqlite3
    from bot.config import DATABASE_PATH

    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    try:
        # Проверяем, что страна существует
        row = conn.execute("SELECT * FROM countries WHERE id = ?", (country_id,)).fetchone()
        if not row:
            return False, f"Страна с ID {country_id} не найдена."

        # Проверяем, что новое название не занято
        existing = conn.execute("SELECT id FROM countries WHERE name = ?", (new_name,)).fetchone()
        if existing and existing["id"] != country_id:
            return False, f"Страна с названием '{new_name}' уже существует."

        old_name = row["name"]
        conn.execute(
            "UPDATE countries SET name = ?, updated_at = ? WHERE id = ?",
            (new_name, _now_iso(), country_id),
        )
        conn.commit()
        return True, f"Страна переименована: {old_name} → {new_name}"
    finally:
        conn.close()


def set_country_status(country_id: int, status: str, admin_id: int | None = None) -> tuple[bool, str]:
    """Сменить статус страны по ID."""
    import sqlite3
    from bot.config import DATABASE_PATH

    ALLOWED_STATUSES = {"active", "inactive", "afk", "neutral", "not_accepted"}
    if status not in ALLOWED_STATUSES:
        return False, f"Статус '{status}' недопустим."

    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT * FROM countries WHERE id = ?", (country_id,)).fetchone()
        if not row:
            return False, f"Страна с ID {country_id} не найдена."

        old_status = row["status"]
        conn.execute(
            "UPDATE countries SET status = ?, updated_at = ? WHERE id = ?",
            (status, _now_iso(), country_id),
        )
        conn.commit()
        return True, f"Статус страны '{row['name']}' изменён: {old_status} → {status}"
    finally:
        conn.close()


def merge_countries(
    country1_id: int, country2_id: int, new_name: str, admin_id: int | None = None
) -> tuple[bool, str]:
    """Объединить две страны. Страна 1 удаляется, страна 2 остаётся с новым названием.
    Показатели суммируются, списки объектов объединяются."""
    import sqlite3
    from bot.config import DATABASE_PATH

    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    try:
        c1 = conn.execute("SELECT * FROM countries WHERE id = ?", (country1_id,)).fetchone()
        c2 = conn.execute("SELECT * FROM countries WHERE id = ?", (country2_id,)).fetchone()
        if not c1:
            return False, f"Страна с ID {country1_id} не найдена."
        if not c2:
            return False, f"Страна с ID {country2_id} не найдена."

        # Проверяем, что новое название не занято (кроме страны 2)
        existing = conn.execute("SELECT id FROM countries WHERE name = ? AND id != ?", (new_name, country2_id,)).fetchone()
        if existing:
            return False, f"Страна с названием '{new_name}' уже существует."

        # Суммируем числовые показатели
        def num(val):
            try:
                return float(val) if val else 0
            except (ValueError, TypeError):
                return 0

        merged = {
            "name": new_name,
            "status": c2["status"] or "active",
            "population": num(c1["population"]) + num(c2["population"]),
            "population_capacity": num(c1["population_capacity"]) + num(c2["population_capacity"]),
            "budget": num(c1["budget"]) + num(c2["budget"]),
            "income_daily": num(c1["income_daily"]) + num(c2["income_daily"]),
            "expenses_daily": num(c1["expenses_daily"]) + num(c2["expenses_daily"]),
            "army_infantry": num(c1["army_infantry"]) + num(c2["army_infantry"]),
            "army_light_vehicles": num(c1["army_light_vehicles"]) + num(c2["army_light_vehicles"]),
            "army_heavy_wheeled": num(c1["army_heavy_wheeled"]) + num(c2["army_heavy_wheeled"]),
            "army_artillery": num(c1["army_artillery"]) + num(c2["army_artillery"]),
            "army_drones": num(c1["army_drones"]) + num(c2["army_drones"]),
            "army_navy": num(c1["army_navy"]) + num(c2["army_navy"]),
            "stability": round((num(c1["stability"]) + num(c2["stability"])) / 2, 1),
            "happiness": round((num(c1["happiness"]) + num(c2["happiness"])) / 2, 1),
            "war_support": round((num(c1["war_support"]) + num(c2["war_support"])) / 2, 1),
            "tax_level": c2["tax_level"] or "Средний",
            "ruler": c2["ruler"] or "",
            "party": c2["party"] or "",
            "ideology": c2["ideology"] or "",
            "color": c2["color"] or "",
            "ruler_user_id": c2["ruler_user_id"],
            "flag_file_id": c2["flag_file_id"] or "",
        }

        # Обновляем страну 2
        conn.execute(
            """UPDATE countries SET
                name = ?, status = ?, population = ?, population_capacity = ?,
                budget = ?, income_daily = ?, expenses_daily = ?,
                army_infantry = ?, army_light_vehicles = ?, army_heavy_wheeled = ?,
                army_artillery = ?, army_drones = ?, army_navy = ?,
                stability = ?, happiness = ?, war_support = ?,
                tax_level = ?, ruler = ?, party = ?, ideology = ?,
                color = ?, ruler_user_id = ?, flag_file_id = ?, updated_at = ?
                WHERE id = ?""",
            (
                merged["name"], merged["status"], merged["population"], merged["population_capacity"],
                merged["budget"], merged["income_daily"], merged["expenses_daily"],
                merged["army_infantry"], merged["army_light_vehicles"], merged["army_heavy_wheeled"],
                merged["army_artillery"], merged["army_drones"], merged["army_navy"],
                merged["stability"], merged["happiness"], merged["war_support"],
                merged["tax_level"], merged["ruler"], merged["party"], merged["ideology"],
                merged["color"], merged["ruler_user_id"], merged["flag_file_id"],
                _now_iso(), country2_id,
            ),
        )

        # Удаляем страну 1
        conn.execute("DELETE FROM countries WHERE id = ?", (country1_id,))

        conn.commit()
        return True, f"Страны объединены: {c1['name']} + {c2['name']} → {new_name}"
    finally:
        conn.close()
