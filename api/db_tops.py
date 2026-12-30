"""
Функции для работы с кастомными топами (стран и группировок).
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


_ALLOWED_COUNTRY_TOP_FIELDS = {
    "population",
    "budget",
    "army_infantry",
    "stability",
    "happiness",
    "war_support",
    "support_gov",
}
# «Топ по статусу» убран: статус — не числовой показатель для рейтинга
_ALLOWED_FACTION_TOP_FIELDS = {
    "strength",
    "budget",
    "reputation",
}
_ALLOWED_TOP_FIELDS_BY_ENTITY = {
    "country": _ALLOWED_COUNTRY_TOP_FIELDS,
    "faction": _ALLOWED_FACTION_TOP_FIELDS,
}
# Обратная совместимость для внешних импортов
_ALLOWED_TOP_FIELDS = _ALLOWED_COUNTRY_TOP_FIELDS


def normalize_entity_type(value: Any) -> str:
    raw = str(value or "country").strip().lower()
    if raw in ("faction", "factions", "group", "группировка", "группировки"):
        return "faction"
    return "country"


def allowed_top_fields(entity_type: Any = "country") -> list[str]:
    entity = normalize_entity_type(entity_type)
    return sorted(_ALLOWED_TOP_FIELDS_BY_ENTITY[entity])


def create_top(
    name: str,
    field: str,
    order_type: str,
    entity_type: str = "country",
) -> tuple[bool, str]:
    entity = normalize_entity_type(entity_type)
    if field not in _ALLOWED_TOP_FIELDS_BY_ENTITY[entity]:
        return False, f"Поле '{field}' не разрешено для топа ({entity})"
    if order_type not in ("asc", "desc"):
        order_type = "desc"
    conn = _connect()
    try:
        cur = conn.execute(
            "INSERT INTO top_tables (name, field, order_type, entity_type, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (name, field, order_type, entity, _now_iso()),
        )
        conn.commit()
        return True, cur.lastrowid
    finally:
        conn.close()


def edit_top(top_id: int, body: dict) -> tuple[bool, str]:
    conn = _connect()
    try:
        current = conn.execute("SELECT * FROM top_tables WHERE id = ?", (top_id,)).fetchone()
        if not current:
            return False, "Топ не найден"

        entity = normalize_entity_type(
            body.get("entity_type") if "entity_type" in body else current["entity_type"]
        )
        field = body.get("field", current["field"])
        if field not in _ALLOWED_TOP_FIELDS_BY_ENTITY[entity]:
            return False, f"Поле '{field}' не разрешено для топа ({entity})"

        fields: dict[str, Any] = {}
        if "name" in body:
            fields["name"] = body["name"]
        if "field" in body:
            fields["field"] = field
        if "order_type" in body:
            if body["order_type"] not in ("asc", "desc"):
                return False, "Порядок сортировки должен быть asc или desc"
            fields["order_type"] = body["order_type"]
        if "entity_type" in body:
            fields["entity_type"] = entity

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


def _purge_forbidden_tops(conn) -> None:
    """Удалить недопустимые топы (в т.ч. старые «топы по статусу»)."""
    rows = conn.execute("SELECT id, field, entity_type FROM top_tables").fetchall()
    for r in rows:
        entity = normalize_entity_type(r["entity_type"])
        if r["field"] not in _ALLOWED_TOP_FIELDS_BY_ENTITY[entity]:
            conn.execute("DELETE FROM top_tables WHERE id = ?", (r["id"],))
    conn.commit()


def get_all_tops(entity_type: str | None = None) -> list:
    conn = _connect()
    try:
        _purge_forbidden_tops(conn)
        if entity_type is None:
            cur = conn.execute("SELECT * FROM top_tables ORDER BY id")
        else:
            entity = normalize_entity_type(entity_type)
            cur = conn.execute(
                "SELECT * FROM top_tables "
                "WHERE COALESCE(entity_type, 'country') = ? ORDER BY id",
                (entity,),
            )
        rows = []
        for r in cur.fetchall():
            item = dict(r)
            item["entity_type"] = normalize_entity_type(item.get("entity_type"))
            if item.get("field") not in _ALLOWED_TOP_FIELDS_BY_ENTITY[item["entity_type"]]:
                continue
            rows.append(item)
        return rows
    finally:
        conn.close()


def get_top_entries(top_id: int, limit: int = 10) -> list:
    conn = _connect()
    try:
        top = conn.execute("SELECT * FROM top_tables WHERE id = ?", (top_id,)).fetchone()
        if not top:
            return []

        entity = normalize_entity_type(top["entity_type"])
        field = top["field"]
        if field not in _ALLOWED_TOP_FIELDS_BY_ENTITY[entity]:
            return []
        order_type = top["order_type"]
        order = "ASC" if order_type == "asc" else "DESC"
        table = "factions" if entity == "faction" else "countries"

        cur = conn.execute(
            f"SELECT name, {field} AS value FROM {table} "
            f"WHERE status = 'active' ORDER BY {field} {order} LIMIT ?",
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
