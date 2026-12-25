"""
Функции для работы с кастомными топами.
"""
from __future__ import annotations

from typing import Any


def _connect():
    import sqlite3
    from bot.config import DATABASE_PATH

    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


_ALLOWED_TOP_FIELDS = {
    "population",
    "budget",
    "army_infantry",
    "stability",
    "happiness",
    "war_support",
}


def create_top(name: str, field: str, order_type: str) -> tuple[bool, str]:
    if field not in _ALLOWED_TOP_FIELDS:
        return False, f"Поле '{field}' не разрешено для топа"
    if order_type not in ("asc", "desc"):
        order_type = "desc"
    conn = _connect()
    try:
        cur = conn.execute(
            "INSERT INTO top_tables (name, field, order_type, created_at) VALUES (?, ?, ?, ?)",
            (name, field, order_type, _now_iso()),
        )
        conn.commit()
        return True, cur.lastrowid
    finally:
        conn.close()


def edit_top(top_id: int, body: dict) -> tuple[bool, str]:
    conn = _connect()
    try:
        fields = {}
        if "name" in body:
            fields["name"] = body["name"]
        if "field" in body:
            if body["field"] not in _ALLOWED_TOP_FIELDS:
                return False, f"Поле '{body['field']}' не разрешено для топа"
            fields["field"] = body["field"]
        if "order_type" in body:
            if body["order_type"] not in ("asc", "desc"):
                return False, "Порядок сортировки должен быть asc или desc"
            fields["order_type"] = body["order_type"]

        if not fields:
            return False, "Нет полей для обновления"

        sets = ", ".join(f"{k} = ?" for k in fields)
        values = list(fields.values()) + [top_id]
        conn.execute(f"UPDATE top_tables SET {sets} WHERE id = ?", values)
        conn.commit()
        return True, "Топ обновлён"
    finally:
        conn.close()


def delete_top(top_id: int) -> tuple[bool, str]:
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM top_tables WHERE id = ?", (top_id,))
        conn.commit()
        if cur.rowcount == 0:
            return False, "Топ не найден"
        return True, "Топ удалён"
    finally:
        conn.close()


def get_all_tops() -> list:
    conn = _connect()
    try:
        cur = conn.execute("SELECT * FROM top_tables ORDER BY id")
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def get_top_entries(top_id: int, limit: int = 10) -> list:
    conn = _connect()
    try:
        top = conn.execute("SELECT * FROM top_tables WHERE id = ?", (top_id,)).fetchone()
        if not top:
            return []

        field = top["field"]
        order_type = top["order_type"]
        order = "ASC" if order_type == "asc" else "DESC"

        cur = conn.execute(
            f"SELECT name, {field} AS value FROM countries WHERE status = 'active' ORDER BY {field} {order} LIMIT ?",
            (limit,),
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def get_project_stats() -> dict:
    conn = _connect()
    try:
        total = conn.execute("SELECT COUNT(*) FROM countries WHERE status = 'active'").fetchone()[0]
        inactive = conn.execute("SELECT COUNT(*) FROM countries WHERE status = 'inactive'").fetchone()[0]
        afk = conn.execute("SELECT COUNT(*) FROM countries WHERE status = 'afk'").fetchone()[0]
        return {"total": total, "inactive": inactive, "afk": afk}
    finally:
        conn.close()


def _now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds")
