"""
Функции для применения результатов войны к странам и обновления их карточек.
"""
from __future__ import annotations

from typing import Any

from .db import _connect


def apply_country_damage(
    country_name: str,
    population_loss: int,
) -> dict[str, Any]:
    """Уменьшает население страны на указанное количество."""
    conn = _connect()
    try:
        cur = conn.execute(
            """UPDATE countries
               SET population = MAX(0, population - ?),
                   updated_at = ?
               WHERE name = ?""",
            (population_loss, _now_iso(), country_name),
        )
        conn.commit()
        return {"ok": cur.rowcount > 0, "country": country_name, "loss": population_loss}
    finally:
        conn.close()


def _now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def apply_country_income_change(
    country_name: str,
    income_change: int,
) -> dict[str, Any]:
    """Изменяет бюджет страны на указанную сумму."""
    conn = _connect()
    try:
        cur = conn.execute(
            """UPDATE countries
               SET budget = MAX(0, budget + ?),
                   updated_at = ?
               WHERE name = ?""",
            (income_change, _now_iso(), country_name),
        )
        conn.commit()
        return {"ok": cur.rowcount > 0, "country": country_name, "change": income_change}
    finally:
        conn.close()


def get_country_by_name(country_name: str) -> dict | None:
    """Возвращает данные страны по имени."""
    conn = _connect()
    try:
        cur = conn.execute("SELECT * FROM countries WHERE name = ?", (country_name,))
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_country_by_id(country_id: int) -> dict | None:
    """Возвращает данные страны по ID."""
    conn = _connect()
    try:
        cur = conn.execute("SELECT * FROM countries WHERE id = ?", (country_id,))
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()