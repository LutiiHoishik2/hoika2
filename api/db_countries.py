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


def _write_manual_log(
    conn,
    entity: str,
    entity_name: str,
    field: str,
    old_value: Any,
    new_value: Any,
    admin_id: int | None,
) -> None:
    """Записать ручную правку в changes_log (reason=manual_edit, entity, admin_id)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(changes_log)").fetchall()}
    names = [
        "country_name", "content", "event_type", "field", "old_value",
        "new_value", "reason", "entity", "admin_id", "created_at",
    ]
    values: list[Any] = [
        entity_name,
        f"{entity}: {entity_name}: {field}: {old_value} → {new_value} "
        f"(reason=manual_edit, admin_id={admin_id})",
        "manual_edit",
        field,
        None if old_value is None else str(old_value),
        None if new_value is None else str(new_value),
        "manual_edit",
        entity,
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


def _set_manual_override(conn, row: dict, field: str, value: Any) -> None:
    try:
        overrides = json.loads(row.get("manual_override_json") or "{}")
        if not isinstance(overrides, dict):
            overrides = {}
    except (TypeError, ValueError):
        overrides = {}
    overrides[field] = value
    from datetime import datetime, timedelta, timezone

    until = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat(timespec="seconds")
    conn.execute(
        "UPDATE countries SET manual_override_json = ?, manual_override_until = ? WHERE id = ?",
        (json.dumps(overrides, ensure_ascii=False), until, row.get("id")),
    )


def update_country_field(
    country_name: str, field: str, value: Any, admin_id: int | None = None
) -> tuple[bool, str]:
    """Точечно обновить одно поле страны (валидация + changes_log manual_edit)."""
    from bot.admin_fields import validate_country_field

    conn = _connect()
    try:
        row_obj = conn.execute("SELECT * FROM countries WHERE name = ?", (country_name,)).fetchone()
        if not row_obj:
            return False, f"Страна '{country_name}' не найдена."
        row = dict(row_obj)
        old_value = row.get(field)

        ok, normalized, err = validate_country_field(field, value, row)
        if not ok:
            return False, err

        if field == "settlements_json":
            try:
                old_cap = int(calculate_capacity_from_settlements(row.get("settlements_json")) or 380)
                new_cap = int(calculate_capacity_from_settlements(normalized) or 380)
                conn.execute(
                    "UPDATE countries SET settlements_json = ?, population_capacity = ?, updated_at = ? WHERE id = ?",
                    (normalized, new_cap, _now_iso(), row["id"]),
                )
                if new_cap != old_cap:
                    try:
                        conn.execute(
                            "INSERT INTO changes_log (country_name, content, event_type, field, old_value, "
                            "new_value, reason, entity, admin_id, created_at) VALUES (?, ?, 'capacity_change', "
                            "'population_capacity', ?, ?, 'capacity_change', 'country', ?, ?)",
                            (
                                country_name,
                                f"population_capacity: {old_cap} → {new_cap} (reason=capacity_change, admin_id={admin_id})",
                                str(old_cap),
                                str(new_cap),
                                admin_id,
                                _now_iso(),
                            ),
                        )
                    except Exception:  # noqa: BLE001
                        pass
            except Exception:  # noqa: BLE001
                conn.execute(
                    "UPDATE countries SET settlements_json = ?, updated_at = ? WHERE id = ?",
                    (normalized, _now_iso(), row["id"]),
                )
        else:
            conn.execute(
                f"UPDATE countries SET {field} = ?, updated_at = ? WHERE id = ?",
                (normalized, _now_iso(), row["id"]),
            )

        if str(old_value) != str(normalized):
            _set_manual_override(conn, row, field, normalized)
            _write_manual_log(conn, "country", country_name, field, old_value, normalized, admin_id)
        conn.commit()
        return True, f"{field} обновлён: {old_value} → {normalized}"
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


def update_faction_field(
    faction_id: int, field: str, value: Any, admin_id: int | None = None
) -> tuple[bool, str]:
    """Точечно обновить поле группировки (валидация + changes_log entity=faction)."""
    from bot.admin_fields import validate_faction_field

    conn = _connect()
    try:
        row_obj = conn.execute("SELECT * FROM factions WHERE id = ?", (faction_id,)).fetchone()
        if not row_obj:
            return False, "Группировка не найдена."
        row = dict(row_obj)
        old_value = row.get(field)
        ok, normalized, err = validate_faction_field(field, value, row)
        if not ok:
            return False, err
        updates: dict[str, Any] = {field: normalized}
        if field == "base_country" and "base" in row:
            updates["base"] = normalized
        if field == "depends_on_country" and "dependency" in row:
            updates["dependency"] = normalized
        set_sql = ", ".join(f"{col} = ?" for col in updates)
        conn.execute(
            f"UPDATE factions SET {set_sql} WHERE id = ?",
            (*updates.values(), faction_id),
        )
        if str(old_value) != str(normalized):
            _write_manual_log(
                conn, "faction", row.get("name") or str(faction_id),
                field, old_value, normalized, admin_id,
            )
        conn.commit()
        return True, f"{field} обновлён: {old_value} → {normalized}"
    finally:
        conn.close()


def get_all_countries() -> list[dict]:
    """Вернуть все страны (включая неактивные) для админ-панели.

    Block 4: population_capacity = сумма НП по settlements_json (пусто → 380);
    заодно исправляем устаревшее сохранённое значение (например, 80).
    """
    conn = _connect()
    try:
        cur = conn.execute("SELECT * FROM countries ORDER BY name")
        rows = [dict(r) for r in cur.fetchall()]
        for row in rows:
            try:
                cap = int(calculate_capacity_from_settlements(row.get("settlements_json")) or 380)
            except Exception:  # noqa: BLE001
                cap = 380
            row["population_capacity"] = cap
        # Точечная миграция устаревших значений в БД (без изменения НП)
        try:
            for row in rows:
                conn.execute(
                    "UPDATE countries SET population_capacity = ? WHERE id = ? AND COALESCE(population_capacity, -1) != ?",
                    (row["population_capacity"], row["id"], row["population_capacity"]),
                )
            conn.commit()
        except Exception:  # noqa: BLE001
            pass
        return rows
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
        from core.economy import (
            START_NUM_FACTORIES,
            START_NUM_MIL_FACTORIES,
            start_industry_json,
        )

        # На старте у каждой страны 2 фабрики + 1 военный завод
        try:
            num_factories = max(START_NUM_FACTORIES, int(data.get("num_factories") or START_NUM_FACTORIES))
        except (TypeError, ValueError):
            num_factories = START_NUM_FACTORIES
        try:
            num_military_factories = max(
                START_NUM_MIL_FACTORIES, int(data.get("num_military_factories") or START_NUM_MIL_FACTORIES)
            )
        except (TypeError, ValueError):
            num_military_factories = START_NUM_MIL_FACTORIES
        if data.get("expenses_daily") is None:
            try:
                from core.economy import calculate_daily_expense
                expenses_value = calculate_daily_expense(
                    army_value,
                    int(data.get("army_light_vehicles", 0) or 0),
                    int(data.get("army_heavy_wheeled", 0) or 0),
                    0, 0, 0, 0, 0,
                )
            except Exception:  # noqa: BLE001
                expenses_value = 0
        else:
            try:
                expenses_value = int(data.get("expenses_daily"))
            except (TypeError, ValueError):
                expenses_value = 0
        raw_industry = str(data.get("industry_json") or "").strip()
        industry_value = (
            raw_industry
            if raw_industry and raw_industry not in ("[]", "{}", "null", "None")
            else start_industry_json()
        )
        # Стартовый доход считаем формулой (база 1000 = две стартовые фабрики)
        income_value = data.get("income_daily", 0)
        if not income_value:
            try:
                from core.economy import (
                    calculate_factory_income,
                    calculate_daily_income,
                    calculate_income_bonus,
                    calculate_stability_income_bonus,
                    resolve_tax_rate,
                )
                stability_val = float(data.get("stability", 70) or 70)
                bonus = calculate_income_bonus(int(data.get("num_schools", 0) or 0), stability_val)
                factory_income = calculate_factory_income(num_factories, bonus)
                income_value = calculate_daily_income(
                    pop_value,
                    resolve_tax_rate(data),
                    factory_income,
                    0,
                    0,
                    stability_bonus=calculate_stability_income_bonus(stability_val),
                )
            except Exception:  # noqa: BLE001
                income_value = 0
        try:
            from bot.news_sources import normalize_channel_ref

            channel_ref = normalize_channel_ref(data.get("channel_link"))
        except Exception:  # noqa: BLE001
            channel_ref = str(data.get("channel_link") or "").strip()
        conn.execute(
            """INSERT INTO countries (
                name, status, population, population_capacity, settlements_json, budget,
                income_daily, expenses_daily, army_infantry, army_light_vehicles,
                army_heavy_wheeled, army_artillery, army_drones, army_navy,
                stability, happiness, war_support, tax_level, ruler, party,
                ideology, color, ruler_user_id, flag_file_id, channel_link,
                num_factories, num_military_factories, industry_json,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                data["name"],
                data.get("status", "active"),
                pop_value,
                cap_value,
                settlements_value,
                data.get("budget", 100000),
                income_value,
                expenses_value,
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
                channel_ref,
                num_factories,
                num_military_factories,
                industry_value,
                now,
                now,
            ),
        )
        conn.commit()
        return True, f"Страна '{data['name']}' создана"
    finally:
        conn.close()


def create_faction(data: dict, admin_id: int | None = None) -> tuple[bool, str]:
    """Создать новую группировку (фракцию) со стартовыми значениями.

    Схема factions не меняется: используются только существующие колонки.
    Новых стартовых цифр не вводим: strength=0, budget=0 (как было),
    reputation=0, relation=neutral.
    """
    name = str(data.get("name") or "").strip()
    if not name:
        return False, "Нужно название группировки"
    # Block 3: стоп-лист мусорных группировок (МВД/ФСБ/ФСО/полиция/министерства,
    # «МВО»/«ЧВК»/«ОПГ» без названия и т.п.) — не создавать.
    try:
        from bot.topics import _is_garbage_faction

        if _is_garbage_faction(name):
            return False, "Недопустимое название группировки (стоп-лист: МВД/ФСБ/ФСО/полиция/министерства, «МВО»/«ЧВК»/«ОПГ» без названия)"
    except Exception:  # noqa: BLE001
        pass
    conn = _connect()
    try:
        cur = conn.execute("SELECT id FROM factions WHERE name = ?", (name,))
        if cur.fetchone():
            return False, f"Группировка '{name}' уже существует"

        def _int(key: str, default: int = 0) -> int:
            try:
                return int(float(data.get(key) if data.get(key) is not None else default))
            except (TypeError, ValueError):
                return default

        conn.execute(
            """INSERT INTO factions (
                name, strength, budget, status, owner_telegram_id, description, created_at,
                commander, base, dependency, tasks, base_country, depends_on_country,
                relation_to_country, reputation
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                name,
                max(0, _int("strength", 0)),
                max(0, _int("budget", 0)),
                str(data.get("status") or "active"),
                data.get("owner_telegram_id"),
                str(data.get("description") or ""),
                _now_iso(),
                str(data.get("commander") or data.get("leader") or ""),
                str(data.get("base") or ""),
                str(data.get("dependency") or ""),
                str(data.get("tasks") or ""),
                str(data.get("base_country") or ""),
                str(data.get("depends_on_country") or ""),
                str(data.get("relation_to_country") or "neutral"),
                max(0, _int("reputation", 0)),
            ),
        )
        conn.commit()
        fid = conn.execute("SELECT id FROM factions WHERE name = ?", (name,)).fetchone()["id"]
        return True, f"Группировка '{name}' создана (id={fid})"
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
