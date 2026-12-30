"""
api/research_service.py
Операции с исследованиями страны в БД: дерево, старт, отмена, changes_log.
Формулы и проверки — в core/research.py (Python), LLM не участвует.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from core.research import (
    MAX_RESEARCH_SLOTS,
    add_active_item,
    get_tech,
    normalize_state,
    remove_active_item,
    research_tree_for_country,
    serialize_state,
    validate_start,
)


def _connect() -> sqlite3.Connection:
    from bot.config import DATABASE_PATH

    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _write_research_log(
    conn: sqlite3.Connection,
    country_name: str,
    tech_id: str,
    tech_name: str,
    action: str,
    reason: str,
    old_value: Any,
    new_value: Any,
    admin_id: int | None = None,
    secret: bool = False,
) -> None:
    """Записать старт/отмену исследования в changes_log (country + tech_id)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(changes_log)").fetchall()}
    content = (
        f"[{reason}] {country_name}: {action} tech_id={tech_id} ({tech_name}), "
        f"reason={reason}" + (", secret=true" if secret else "")
    )
    names = [
        "country_name", "content", "event_type", "field", "old_value",
        "new_value", "reason", "entity", "admin_id", "created_at",
    ]
    values: list[Any] = [
        country_name,
        content,
        reason,
        "research_json",
        None if old_value is None else str(old_value),
        None if new_value is None else str(new_value),
        reason,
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


def get_research_tree(country_name: str, include_secret: bool = False) -> dict[str, Any] | None:
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM countries WHERE name = ?", (country_name,)).fetchone()
        if not row:
            return None
        return research_tree_for_country(dict(row), include_secret=include_secret)
    finally:
        conn.close()


def start_research(
    country_name: str,
    tech_id: str,
    actor_id: int | None = None,
    allow_secret: bool = False,
) -> tuple[bool, str, dict[str, Any] | None]:
    """Запустить исследование: проверки, списание бюджета, слотирование, changes_log."""
    tech_id = str(tech_id or "").strip()
    tech = get_tech(tech_id)
    if not tech:
        return False, "Исследование не найдено", None
    if tech.get("secret") and not allow_secret:
        return False, "Исследование не найдено", None
    secret = bool(tech.get("secret"))
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row_obj = conn.execute("SELECT * FROM countries WHERE name = ?", (country_name,)).fetchone()
        if not row_obj:
            conn.rollback()
            return False, f"Страна '{country_name}' не найдена", None
        row = dict(row_obj)
        state = normalize_state(row.get("research_json"))
        ok, err = validate_start(tech_id, state, row, allow_secret=allow_secret)
        if not ok:
            conn.rollback()
            return False, err, None
        active_item = add_active_item(state, tech)
        cost = int(tech["cost"])
        try:
            budget_old = float(row.get("budget") or 0)
        except (TypeError, ValueError):
            budget_old = 0.0
        budget_new = budget_old - cost
        if abs(budget_new - round(budget_new)) < 1e-9:
            budget_new = int(round(budget_new))
        new_json = serialize_state(state)
        slots_used = len(state.get("active") or [])
        try:
            conn.execute(
                "UPDATE countries SET budget = ?, research_json = ?, res_slots_used = ?, updated_at = ? WHERE id = ?",
                (budget_new, new_json, slots_used, _now_iso(), row["id"]),
            )
        except sqlite3.OperationalError:
            conn.execute(
                "UPDATE countries SET budget = ?, research_json = ?, updated_at = ? WHERE id = ?",
                (budget_new, new_json, _now_iso(), row["id"]),
            )
        _write_research_log(
            conn,
            country_name,
            tech_id,
            tech["name"],
            action=f"старт исследования (стоимость {cost}, {tech['hours']} ч)",
            reason="research_start",
            old_value=f"{tech_id}: not_started",
            new_value=f"{tech_id}: in_progress ends_at={active_item['ends_at']}",
            admin_id=actor_id,
            secret=secret,
        )
        conn.commit()
        return True, f"Исследование запущено: {tech['name']}", {
            "budget": budget_new,
            "tech_id": tech_id,
            "started_at": active_item["started_at"],
            "ends_at": active_item["ends_at"],
            "cost": cost,
            "hours": int(tech["hours"]),
            "slots_used": slots_used,
            "slots_max": MAX_RESEARCH_SLOTS,
            "secret": secret,
        }
    except Exception:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        conn.close()


def cancel_research(
    country_name: str,
    tech_id: str,
    actor_id: int | None = None,
    allow_secret: bool = False,
) -> tuple[bool, str, dict[str, Any] | None]:
    """Отменить исследование: прогресс сбрасывается, деньги не возвращаются."""
    tech_id = str(tech_id or "").strip()
    tech = get_tech(tech_id)
    if tech and tech.get("secret") and not allow_secret:
        return False, "Исследование не найдено", None
    tech_name = (tech or {}).get("name") or tech_id
    secret = bool((tech or {}).get("secret"))
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row_obj = conn.execute("SELECT * FROM countries WHERE name = ?", (country_name,)).fetchone()
        if not row_obj:
            conn.rollback()
            return False, f"Страна '{country_name}' не найдена", None
        row = dict(row_obj)
        state = normalize_state(row.get("research_json"))
        ok, err = remove_active_item(state, tech_id)
        if not ok:
            conn.rollback()
            return False, err, None
        new_json = serialize_state(state)
        slots_used = len(state.get("active") or [])
        try:
            conn.execute(
                "UPDATE countries SET research_json = ?, res_slots_used = ?, updated_at = ? WHERE id = ?",
                (new_json, slots_used, _now_iso(), row["id"]),
            )
        except sqlite3.OperationalError:
            conn.execute(
                "UPDATE countries SET research_json = ?, updated_at = ? WHERE id = ?",
                (new_json, _now_iso(), row["id"]),
            )
        _write_research_log(
            conn,
            country_name,
            tech_id,
            tech_name,
            action="отмена исследования (прогресс сброшен, деньги не возвращаются)",
            reason="research_cancel",
            old_value=f"{tech_id}: in_progress",
            new_value=f"{tech_id}: cancelled",
            admin_id=actor_id,
            secret=secret,
        )
        conn.commit()
        return True, f"Исследование отменено: {tech_name}", {
            "budget": row.get("budget", 0),
            "tech_id": tech_id,
            "slots_used": slots_used,
            "slots_max": MAX_RESEARCH_SLOTS,
        }
    except Exception:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        conn.close()


def get_research_json_text(country_name: str) -> str | None:
    """Текущее research_json страны (для отладки/админки)."""
    conn = _connect()
    try:
        row = conn.execute("SELECT research_json FROM countries WHERE name = ?", (country_name,)).fetchone()
        if not row:
            return None
        return str(row["research_json"] or "{}")
    finally:
        conn.close()
