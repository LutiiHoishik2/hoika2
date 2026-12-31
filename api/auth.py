"""
Аутентификация и регистрация пользователей (раздел 3 ТЗ).
Регистрация через Telegram ID / @username, пароль, привязка к стране.
Подтверждение через админа в боте.
Пароли хранятся через bcrypt. Сессии — JWT-подобные токены в httpOnly cookie.
"""
from __future__ import annotations

import asyncio
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from fastapi import HTTPException, status

from bot.config import DATABASE_PATH, ADMIN_ID
from aiogram import Bot

try:
    from bcrypt import hashpw, gensalt, checkpw

    def _hash_password(password: str) -> str:
        return hashpw(password.encode("utf-8"), gensalt()).decode("utf-8")

    def _verify_password(password: str, hashed: str) -> bool:
        return checkpw(password.encode("utf-8"), hashed.encode("utf-8"))
except ImportError:  # fallback, если bcrypt не установлен
    import hashlib

    def _hash_password(password: str) -> str:
        return hashlib.sha256(password.encode("utf-8")).hexdigest()

    def _verify_password(password: str, hashed: str) -> bool:
        return hashlib.sha256(password.encode("utf-8")).hexdigest() == hashed


def _generate_token() -> str:
    return secrets.token_urlsafe(32)


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# =====================================================================
# Сессии: TTL 24 часа + продление при активности (sliding expiration)
# =====================================================================

SESSION_TTL = timedelta(hours=24)
SESSION_TTL_SECONDS = 24 * 60 * 60
_SESSION_LEGACY_TOLERANCE = timedelta(minutes=5)


def _session_expiry_iso(now: Optional[datetime] = None) -> str:
    """Срок действия сессии: now + 24 часа (ISO UTC)."""
    base = now or datetime.now(timezone.utc)
    return (base + SESSION_TTL).isoformat(timespec="seconds")


def _parse_iso_dt(value: Any) -> Optional[datetime]:
    """Безопасно разобрать ISO-время из БД в aware UTC datetime."""
    if not value:
        return None
    try:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


# =====================================================================
# Инициализация таблиц пользователей
# =====================================================================

def init_auth_tables() -> None:
    """Создает таблицы users, sessions, registration_requests если их нет."""
    conn = _connect()
    try:
        conn.executescript("""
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
        );

        CREATE TABLE IF NOT EXISTS sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            token TEXT UNIQUE NOT NULL,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS registration_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_id INTEGER,
            telegram_username TEXT,
            country_name TEXT NOT NULL,
            entity_type TEXT DEFAULT 'country',
            created_at TEXT NOT NULL,
            status TEXT DEFAULT 'pending'
        );

        CREATE TABLE IF NOT EXISTS top_tables (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            field TEXT NOT NULL,
            order_type TEXT DEFAULT 'desc',
            entity_type TEXT DEFAULT 'country',
            created_at TEXT NOT NULL
        );
        """)
        # Миграции для существующих БД
        users_cols = {r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
        if "faction_name" not in users_cols:
            conn.execute("ALTER TABLE users ADD COLUMN faction_name TEXT")
        if "entity_type" not in users_cols:
            conn.execute("ALTER TABLE users ADD COLUMN entity_type TEXT DEFAULT 'country'")
        req_cols = {r[1] for r in conn.execute("PRAGMA table_info(registration_requests)").fetchall()}
        if "entity_type" not in req_cols:
            conn.execute("ALTER TABLE registration_requests ADD COLUMN entity_type TEXT DEFAULT 'country'")
        top_cols = {r[1] for r in conn.execute("PRAGMA table_info(top_tables)").fetchall()}
        if top_cols and "entity_type" not in top_cols:
            conn.execute("ALTER TABLE top_tables ADD COLUMN entity_type TEXT DEFAULT 'country'")
        try:
            from core.roles import ROLE_SUPREME

            conn.execute(
                "UPDATE users SET role = ? WHERE role = 'admin'",
                (ROLE_SUPREME,),
            )
        except Exception:  # noqa: BLE001
            pass
        try:
            from core.extra_tables import ensure_extra_tables

            ensure_extra_tables(conn)
        except Exception:  # noqa: BLE001
            pass
        conn.commit()
    finally:
        conn.close()


# =====================================================================
# Регистрация (раздел 3.1)
# =====================================================================

def _parse_login(login: str) -> tuple[Optional[int], Optional[str]]:
    """Разбирает login: если только цифры — telegram_id, иначе — username."""
    login = login.strip()
    if login.startswith("@"):
        login = login[1:]
    if login.isdigit():
        return int(login), None
    return None, login


def register_user(
    login: str,
    password: str,
    country_name: str,
    entity_type: str = "country",
) -> dict[str, Any]:
    """Регистрирует пользователя. Создает заявку на подтверждение.

    entity_type: 'country' — привязка к стране, 'faction' — к группировке.
    Для группировки country_name содержит выбранное название группировки.
    """
    telegram_id, telegram_username = _parse_login(login)
    entity_type = "faction" if str(entity_type or "").strip().lower() == "faction" else "country"
    entity_name = str(country_name or "").strip()

    conn = _connect()
    try:
        cur = conn.cursor()

        # Проверяем дубликат по telegram_id или username
        if telegram_id is not None:
            existing = cur.execute(
                "SELECT id FROM users WHERE telegram_id = ?", (telegram_id,)
            ).fetchone()
            if existing:
                raise ValueError("Этот Telegram ID уже зарегистрирован")
        if telegram_username:
            existing = cur.execute(
                "SELECT id FROM users WHERE telegram_username = ?", (telegram_username,)
            ).fetchone()
            if existing:
                raise ValueError("Этот @username уже занят")

        if entity_type == "faction":
            faction = cur.execute(
                "SELECT id, name, owner_telegram_id FROM factions WHERE name = ? AND status = 'active'",
                (entity_name,),
            ).fetchone()
            if not faction:
                raise ValueError("Группировка не найдена")
            if faction["owner_telegram_id"] is not None:
                raise ValueError("Эта группировка уже принадлежит другому игроку")
            user_country: Optional[str] = None
            user_faction: Optional[str] = entity_name
        else:
            # Проверяем, что страна не занята другим владельцем
            country = cur.execute(
                "SELECT owner_telegram_id FROM countries WHERE name = ?", (entity_name,)
            ).fetchone()
            if not country:
                raise ValueError("Страна не найдена")
            if country["owner_telegram_id"] is not None:
                raise ValueError("Эта страна уже принадлежит другому игроку")
            user_country = entity_name
            user_faction = None

        # Проверяем, нет ли уже заявки от этого пользователя
        if telegram_id is not None:
            existing_req = cur.execute(
                "SELECT id FROM registration_requests WHERE telegram_id = ? AND status = 'pending'",
                (telegram_id,),
            ).fetchone()
            if existing_req:
                raise ValueError("У вас уже есть необработанная заявка")

        password_hash = _hash_password(password)
        now = _now_iso()

        # Создаем пользователя (неподтвержденный)
        try:
            cur.execute(
                """INSERT INTO users
                   (telegram_id, telegram_username, password_hash, role, country_name, faction_name, entity_type, is_confirmed, created_at)
                   VALUES (?, ?, ?, 'player', ?, ?, ?, 0, ?)""",
                (telegram_id, telegram_username, password_hash, user_country, user_faction, entity_type, now)
            )
            user_id = cur.lastrowid

            # Создаем заявку на регистрацию (country_name — выбранная страна/группировка)
            cur.execute(
                """INSERT INTO registration_requests
                   (telegram_id, telegram_username, country_name, entity_type, created_at, status)
                   VALUES (?, ?, ?, ?, ?, 'pending')""",
                (telegram_id, telegram_username, entity_name, entity_type, now)
            )
            conn.commit()
        except Exception as e:
            raise ValueError(f"Ошибка базы данных: {str(e)}")

        conn.commit()

        return {
            "user_id": user_id,
            "telegram_id": telegram_id,
            "telegram_username": telegram_username,
            "country_name": user_country,
            "faction_name": user_faction,
            "entity_type": entity_type,
            "entity_name": entity_name,
            "status": "pending",
            "message": "Заявка отправлена. Ожидайте подтверждения админа.",
        }
    finally:
        conn.close()


# =====================================================================
# Логин (раздел 3.4)
# =====================================================================

def login_user(login: str, password: str) -> dict[str, Any]:
    """Вход пользователя по login (telegram_id или @username) и паролю."""
    telegram_id, telegram_username = _parse_login(login)

    conn = _connect()
    try:
        if telegram_id is not None:
            cur = conn.execute(
                "SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)
            )
        else:
            cur = conn.execute(
                "SELECT * FROM users WHERE telegram_username = ?", (telegram_username,)
            )
        user = cur.fetchone()
        if not user:
            raise ValueError("Пользователь не найден")

        if not _verify_password(password, user["password_hash"]):
            raise ValueError("Неверный пароль")

        if not user["is_confirmed"]:
            raise ValueError("Заявка на регистрацию еще не подтверждена админом")

        # Обновляем время входа
        conn.execute(
            "UPDATE users SET last_login = ? WHERE id = ?",
            (_now_iso(), user["id"])
        )
        conn.commit()

        # Создаем сессию
        token = _generate_token()
        expires_at = _session_expiry_iso()
        conn.execute(
            """INSERT INTO sessions (user_id, token, expires_at, created_at)
               VALUES (?, ?, ?, ?)""",
            (user["id"], token, expires_at, _now_iso())
        )
        conn.commit()

        return {
            "user_id": user["id"],
            "telegram_id": user["telegram_id"],
            "telegram_username": user["telegram_username"],
            "role": user["role"],
            "country_name": user["country_name"],
            "faction_name": user["faction_name"] if "faction_name" in user.keys() else None,
            "is_confirmed": user["is_confirmed"],
            "token": token,
        }
    finally:
        conn.close()


def admin_login(password: str) -> dict[str, Any]:
    """Вход администратора по паролю из .env (WARLORD_ADMIN_PASSWORD)."""
    from bot.config import WARLORD_ADMIN_PASSWORD

    if password != WARLORD_ADMIN_PASSWORD:
        raise ValueError("Неверный пароль администратора")

    conn = _connect()
    try:
        # Создаём или находим пользователя-админа в таблице users
        cur = conn.execute(
            "SELECT id, telegram_id, telegram_username FROM users WHERE telegram_id = ?",
            (ADMIN_ID,)
        )
        admin = cur.fetchone()
        from core.roles import ROLE_SUPREME

        if not admin:
            cur.execute(
                """INSERT INTO users (telegram_id, telegram_username, password_hash, role, country_name, is_confirmed, created_at)
                   VALUES (?, 'admin', ?, ?, '', 1, ?)""",
                (ADMIN_ID, _hash_password(WARLORD_ADMIN_PASSWORD), ROLE_SUPREME, _now_iso())
            )
            admin_id = cur.lastrowid
        else:
            # Админ по паролю из .env — верховный администратор
            cur.execute(
                "UPDATE users SET role = ?, is_confirmed = 1 WHERE id = ?",
                (ROLE_SUPREME, admin["id"])
            )
            admin_id = admin["id"]
        conn.commit()
    finally:
        conn.close()

    token = _generate_token()
    expires_at = _session_expiry_iso()

    # Создаём сессию для пользователя-админа
    conn = _connect()
    try:
        conn.execute(
            """INSERT INTO sessions (user_id, token, expires_at, created_at)
               VALUES (?, ?, ?, ?)""",
            (admin_id, token, expires_at, _now_iso())
        )
        conn.commit()
    finally:
        conn.close()

    from core.roles import ROLE_SUPREME

    return {
        "role": ROLE_SUPREME,
        "telegram_id": ADMIN_ID,
        "token": token,
        "expires_at": expires_at,
    }


def verify_session(token: str) -> Optional[dict[str, Any]]:
    """Проверяет сессию по токену и продлевает её на 24 часа (sliding)."""
    if not token:
        return None
    now = datetime.now(timezone.utc)
    conn = _connect()
    try:
        cur = conn.execute(
            """SELECT s.id AS session_row_id,
                      s.expires_at AS session_expires_at,
                      s.created_at AS session_created_at,
                      u.*
               FROM sessions s
               JOIN users u ON s.user_id = u.id
               WHERE s.token = ?""",
            (token,)
        )
        row = cur.fetchone()
        if not row:
            return None

        expires_at = _parse_iso_dt(row["session_expires_at"])
        created_at = _parse_iso_dt(row["session_created_at"])

        valid = expires_at is not None and expires_at > now
        # Старые сессии с 7-дневным сроком: действуют, только если
        # последняя активность (created_at) была менее 24 часов назад.
        if valid and expires_at > now + SESSION_TTL + _SESSION_LEGACY_TOLERANCE:
            valid = created_at is not None and created_at >= now - SESSION_TTL

        if not valid:
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
            conn.commit()
            return None

        new_expires_at = _session_expiry_iso(now)
        conn.execute(
            "UPDATE sessions SET expires_at = ? WHERE token = ?",
            (new_expires_at, token),
        )
        conn.commit()

        user = dict(row)
        try:
            from core.roles import normalize_role

            user["role"] = normalize_role(user.get("role"))
        except Exception:  # noqa: BLE001
            pass
        user["session_expires_at"] = new_expires_at
        return user
    finally:
        conn.close()


def logout_user(token: str) -> None:
    """Удаляет сессию."""
    conn = _connect()
    try:
        conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
        conn.commit()
    finally:
        conn.close()


# =====================================================================
# Админ: проверка прав
# =====================================================================

def is_admin(user: dict) -> bool:
    try:
        from core.roles import is_admin_user

        return is_admin_user(user)
    except Exception:  # noqa: BLE001
        return user.get("role") in ("admin", "supreme_admin", "war_curator", "moderator")


def make_admin(telegram_id: int, role: str = "supreme_admin") -> bool:
    """Назначить роль администратора. Допустимые роли — core.roles.ADMIN_ROLES."""
    from core.roles import ADMIN_ROLES, normalize_role

    norm = normalize_role(role)
    if norm not in ADMIN_ROLES:
        return False
    conn = _connect()
    try:
        cur = conn.execute(
            "UPDATE users SET role = ? WHERE telegram_id = ?",
            (norm, telegram_id)
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def set_user_role_by_id(user_id: int, role: str) -> bool:
    """Сменить роль пользователя по id (users.id). Player допустим (снятие роли)."""
    from core.roles import ROLE_PLAYER, normalize_role

    raw = str(role or "").strip().lower()
    norm = ROLE_PLAYER if raw in ("player", "none", "remove", "") else normalize_role(raw)
    conn = _connect()
    try:
        cur = conn.execute("UPDATE users SET role = ? WHERE id = ?", (norm, user_id))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def count_supreme_admins(exclude_user_id: int | None = None) -> int:
    from core.roles import ROLE_SUPREME

    conn = _connect()
    try:
        if exclude_user_id is None:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM users WHERE role IN (?, 'admin')",
                (ROLE_SUPREME,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM users WHERE role IN (?, 'admin') AND id != ?",
                (ROLE_SUPREME, exclude_user_id),
            ).fetchone()
        return int(row["cnt"] or 0) if row else 0
    finally:
        conn.close()


def get_user_by_telegram_id(telegram_id: int) -> dict[str, Any] | None:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        try:
            from core.roles import normalize_role

            d["role"] = normalize_role(d.get("role"))
        except Exception:  # noqa: BLE001
            pass
        return d
    finally:
        conn.close()


def get_users_by_role(role: str) -> list[dict[str, Any]]:
    from core.roles import ROLE_SUPREME, normalize_role

    norm = normalize_role(role)
    conn = _connect()
    try:
        if norm == ROLE_SUPREME:
            rows = conn.execute(
                "SELECT id, telegram_id, telegram_username, role, is_confirmed FROM users "
                "WHERE role IN (?, 'admin') AND telegram_id IS NOT NULL",
                (ROLE_SUPREME,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, telegram_id, telegram_username, role, is_confirmed FROM users "
                "WHERE role = ? AND telegram_id IS NOT NULL",
                (norm,),
            ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_all_users() -> list[dict]:
    conn = _connect()
    try:
        cur = conn.execute(
            "SELECT id, telegram_id, telegram_username, role, country_name, faction_name, entity_type, is_confirmed, created_at FROM users ORDER BY id"
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def get_registration_requests() -> list[dict]:
    conn = _connect()
    try:
        cur = conn.execute(
            "SELECT * FROM registration_requests WHERE status = 'pending' ORDER BY created_at"
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def get_registration_request(request_id: int) -> Optional[dict]:
    """Вернуть заявку на регистрацию по id (для выбора страны/группировки)."""
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM registration_requests WHERE id = ?",
            (request_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def approve_registration(request_id: int, admin_id: int, country_name: str = None, bot: Bot | None = None) -> dict[str, Any]:
    """Подтверждает регистрацию: привязывает страну или группировку к пользователю."""
    conn = _connect()
    try:
        cur = conn.execute(
            "SELECT * FROM registration_requests WHERE id = ? AND status = 'pending'",
            (request_id,)
        )
        req = cur.fetchone()
        if not req:
            raise ValueError("Заявка не найдена или уже обработана")

        req_keys = req.keys()
        entity_type = (
            str(req["entity_type"]).strip().lower()
            if "entity_type" in req_keys and req["entity_type"]
            else "country"
        )
        # Используем выбранную сущность из заявки, если админ не выбрал другую
        final_name = country_name or req["country_name"]

        # Находим пользователя: по telegram_id или по telegram_username
        user_row = None
        if req["telegram_id"] is not None:
            user_row = conn.execute(
                "SELECT * FROM users WHERE telegram_id = ?",
                (req["telegram_id"],)
            ).fetchone()
        elif req["telegram_username"]:
            user_row = conn.execute(
                "SELECT * FROM users WHERE telegram_username = ?",
                (req["telegram_username"],)
            ).fetchone()

        if not user_row:
            raise ValueError("Пользователь не найден")

        if entity_type == "faction":
            faction_row = conn.execute(
                "SELECT id, name, owner_telegram_id FROM factions WHERE name = ? AND status = 'active'",
                (final_name,),
            ).fetchone()
            if not faction_row:
                raise ValueError(f"Группировка '{final_name}' не найдена в базе группировок")
            if faction_row["owner_telegram_id"] is not None and (
                req["telegram_id"] is None or faction_row["owner_telegram_id"] != req["telegram_id"]
            ):
                raise ValueError(f"Группировка '{final_name}' уже принадлежит другому игроку")

            cur.execute(
                "UPDATE users SET is_confirmed = 1, country_name = NULL, faction_name = ?, entity_type = 'faction' WHERE id = ?",
                (final_name, user_row["id"]),
            )
            if req["telegram_id"] is not None:
                cur.execute(
                    "UPDATE factions SET owner_telegram_id = ? WHERE name = ?",
                    (req["telegram_id"], final_name),
                )
            cur.execute(
                "UPDATE registration_requests SET status = 'approved' WHERE id = ?",
                (request_id,),
            )
            conn.commit()
            if bot and req["telegram_id"]:
                try:
                    from bot.db import get_user_settings
                    if get_user_settings(req["telegram_id"]).get("notifications", "1") == "1":
                        asyncio.create_task(bot.send_message(
                            req["telegram_id"],
                            f"✅ Ваша регистрация одобрена! Группировка: {final_name}"
                        ))
                except Exception:
                    pass
            return {"ok": True, "faction_name": final_name, "entity_type": "faction"}

        # Проверяем, что страна существует
        country_row = conn.execute(
            "SELECT id, name, owner_telegram_id FROM countries WHERE name = ?",
            (final_name,)
        ).fetchone()
        if not country_row:
            raise ValueError(f"Страна '{final_name}' не найдена в базе стран")
        if country_row["owner_telegram_id"] is not None:
            raise ValueError(f"Страна '{final_name}' уже принадлежит другому игроку")

        # Привязываем страну к пользователю
        cur.execute(
            "UPDATE users SET is_confirmed = 1, country_name = ?, faction_name = NULL, entity_type = 'country' WHERE id = ?",
            (final_name, user_row["id"])
        )
        # Привязываем владельца к стране (если есть telegram_id)
        if req["telegram_id"] is not None:
            cur.execute(
                "UPDATE countries SET owner_telegram_id = ?, updated_at = ? WHERE name = ?",
                (req["telegram_id"], _now_iso(), final_name)
            )
        # Помечаем заявку как одобренную
        cur.execute(
            "UPDATE registration_requests SET status = 'approved' WHERE id = ?",
            (request_id,)
        )
        conn.commit()

        # Уведомляем пользователя
        if bot and req["telegram_id"]:
            try:
                from bot.db import get_user_settings
                if get_user_settings(req["telegram_id"]).get("notifications", "1") == "1":
                    asyncio.create_task(bot.send_message(
                        req["telegram_id"],
                        f"✅ Ваша регистрация одобрена! Страна: {final_name}"
                    ))
            except Exception:
                pass  # Не критично, если не удалось отправить

        return {"ok": True, "country_name": final_name, "entity_type": "country"}
    finally:
        conn.close()


def reject_registration(request_id: int) -> dict[str, Any]:
    """Отклоняет заявку на регистрацию."""
    conn = _connect()
    try:
        cur = conn.execute(
            "SELECT * FROM registration_requests WHERE id = ? AND status = 'pending'",
            (request_id,)
        )
        req = cur.fetchone()
        if not req:
            raise ValueError("Заявка не найдена или уже обработана")

        # Удаляем пользователя, если был создан
        if req["telegram_id"] is not None:
            cur.execute(
                "DELETE FROM users WHERE telegram_id = ? AND is_confirmed = 0",
                (req["telegram_id"],)
            )
        elif req["telegram_username"]:
            cur.execute(
                "DELETE FROM users WHERE telegram_username = ? AND is_confirmed = 0",
                (req["telegram_username"],)
            )
        cur.execute(
            "UPDATE registration_requests SET status = 'rejected' WHERE id = ?",
            (request_id,)
        )
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def reject_request(request_id: int) -> dict[str, Any]:
    """Alias для reject_registration (совместимость с bot handlers)."""
    return reject_registration(request_id)


# Инициализируем таблицы при импорте
init_auth_tables()
