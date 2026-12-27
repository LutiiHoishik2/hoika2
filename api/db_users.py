"""
Функции для работы с пользователями и сессиями.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timezone
from typing import Any, Optional

from bot.config import DATABASE_PATH


def _connect():
    import sqlite3
    from bot.config import DATABASE_PATH

    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _hash_password(password: str) -> str:
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


def _generate_token() -> str:
    return secrets.token_urlsafe(32)


def get_user_by_telegram_id(telegram_id: int):
    conn = _connect()
    try:
        cur = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,))
        return cur.fetchone()
    finally:
        conn.close()


def get_user_by_id(user_id: int):
    conn = _connect()
    try:
        cur = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,))
        return cur.fetchone()
    finally:
        conn.close()


def create_user(
    telegram_id: int,
    telegram_username: str,
    password_hash: str,
    country_name: str,
) -> int:
    conn = _connect()
    try:
        cur = conn.execute(
            """INSERT INTO users (telegram_id, telegram_username, password_hash, role, country_name, is_confirmed, created_at)
               VALUES (?, ?, ?, 'player', ?, 0, ?)""",
            (telegram_id, telegram_username, password_hash, country_name, _now_iso()),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def confirm_user(user_id: int, country_name: str) -> None:
    conn = _connect()
    try:
        conn.execute(
            "UPDATE users SET is_confirmed = 1, country_name = ? WHERE id = ?",
            (country_name, user_id),
        )
        conn.commit()
    finally:
        conn.close()


def reject_user(user_id: int) -> None:
    conn = _connect()
    try:
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        conn.commit()
    finally:
        conn.close()


def get_all_users():
    conn = _connect()
    try:
        cur = conn.execute(
            "SELECT id, telegram_id, telegram_username, role, country_name, faction_name, entity_type, is_confirmed, created_at FROM users ORDER BY id"
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def get_pending_requests():
    conn = _connect()
    try:
        cur = conn.execute("SELECT * FROM registration_requests WHERE status = 'pending' ORDER BY created_at")
        return cur.fetchall()
    finally:
        conn.close()


def approve_request(request_id: int, admin_id: int, country_name: str = None) -> tuple[str, str]:
    """Возвращает (country_name, telegram_id) при успехе."""
    conn = _connect()
    try:
        cur = conn.execute(
            "SELECT telegram_id, telegram_username, country_name FROM registration_requests WHERE id = ? AND status = 'pending'",
            (request_id,),
        )
        row = cur.fetchone()
        if not row:
            raise ValueError("Заявка не найдена")
        final_country = country_name or row["country_name"]
        # Обновляем пользователя
        if row["telegram_id"] is not None:
            conn.execute(
                "UPDATE users SET is_confirmed = 1, country_name = ? WHERE telegram_id = ?",
                (final_country, row["telegram_id"]),
            )
        elif row["telegram_username"]:
            conn.execute(
                "UPDATE users SET is_confirmed = 1, country_name = ? WHERE telegram_username = ?",
                (final_country, row["telegram_username"]),
            )
        # Обновляем владельца страны только если есть telegram_id
        if row["telegram_id"] is not None:
            conn.execute(
                "UPDATE countries SET owner_telegram_id = ?, updated_at = ? WHERE name = ?",
                (row["telegram_id"], _now_iso(), final_country),
            )
        conn.execute("UPDATE registration_requests SET status = 'approved' WHERE id = ?", (request_id,))
        conn.commit()
        return final_country, row["telegram_id"]
    finally:
        conn.close()


def reject_request(request_id: int) -> None:
    conn = _connect()
    try:
        cur = conn.execute("SELECT telegram_id FROM registration_requests WHERE id = ? AND status = 'pending'", (request_id,))
        row = cur.fetchone()
        if row:
            conn.execute("DELETE FROM users WHERE telegram_id = ? AND is_confirmed = 0", (row["telegram_id"],))
        conn.execute("UPDATE registration_requests SET status = 'rejected' WHERE id = ?", (request_id,))
        conn.commit()
    finally:
        conn.close()


def create_session(user_id: int, token: str) -> None:
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO sessions (user_id, token, expires_at, created_at) VALUES (?, ?, ?, ?)",
            (
                user_id,
                token,
                (datetime.now(timezone.utc) + __import__("datetime").timedelta(hours=24)).isoformat(timespec="seconds"),
                _now_iso(),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def get_session(token: str):
    conn = _connect()
    try:
        cur = conn.execute(
            "SELECT s.*, u.* FROM sessions s JOIN users u ON s.user_id = u.id WHERE s.token = ? AND s.expires_at > ?",
            (token, _now_iso()),
        )
        return cur.fetchone()
    finally:
        conn.close()


def delete_session(token: str) -> None:
    conn = _connect()
    try:
        conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
        conn.commit()
    finally:
        conn.close()


def set_admin(telegram_id: int) -> bool:
    conn = _connect()
    try:
        cur = conn.execute("UPDATE users SET role = 'admin' WHERE telegram_id = ?", (telegram_id,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def ban_user(user_id: int) -> None:
    conn = _connect()
    try:
        conn.execute("UPDATE users SET is_confirmed = 0 WHERE id = ?", (user_id,))
        conn.commit()
    finally:
        conn.close()


# =====================================================================
# Функции для работы со странами
# =====================================================================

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
    """Обновить поле страны."""
    conn = _connect()
    try:
        cur = conn.execute(
            f"UPDATE countries SET {field} = ?, updated_at = ? WHERE name = ?",
            (value, _now_iso(), country_name)
        )
        conn.commit()
        return cur.rowcount > 0, f"Поле {field} обновлено на {value}"
    except Exception as e:
        return False, str(e)
    finally:
        conn.close()


def get_country_by_name(country_name: str) -> dict | None:
    """Возвращает страну по имени."""
    conn = _connect()
    try:
        cur = conn.execute("SELECT * FROM countries WHERE name = ?", (country_name,))
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


# =====================================================================
# Функции для работы с группировками (фракциями)
# =====================================================================

def get_active_factions() -> list[dict]:
    """Возвращает все активные группировки."""
    conn = _connect()
    try:
        cur = conn.execute("SELECT * FROM factions WHERE status = 'active' ORDER BY name")
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def get_faction_by_name(faction_name: str) -> dict | None:
    """Возвращает группировку по имени."""
    conn = _connect()
    try:
        cur = conn.execute("SELECT * FROM factions WHERE name = ?", (faction_name,))
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_faction_by_id(faction_id: int) -> dict | None:
    """Возвращает группировку по ID."""
    conn = _connect()
    try:
        cur = conn.execute("SELECT * FROM factions WHERE id = ?", (faction_id,))
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_faction_for_user(user: dict) -> dict | None:
    """Найти группировку пользователя по faction_name или owner_telegram_id."""
    faction_name = str(user.get("faction_name") or "").strip()
    if faction_name:
        faction = get_faction_by_name(faction_name)
        if faction:
            return faction
    telegram_id = user.get("telegram_id")
    if telegram_id is None:
        return None
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM factions WHERE owner_telegram_id = ? "
            "ORDER BY CASE WHEN status = 'active' THEN 0 ELSE 1 END, id LIMIT 1",
            (telegram_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


import sqlite3  # noqa: E402
