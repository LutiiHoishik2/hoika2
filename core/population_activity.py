"""
core/population_activity.py
Население стран и активность (блок 4).

Активность = одобренные РП-посты и сводки в новостях страны за последние 24 часа
(pending_news.processed = 1). Расчёт в Python:
  - есть посты: +1 (1 пост), +2 (2 поста), +3 (3 и больше);
  - 1-е сутки без постов: -1; 2-е сутки подряд и дальше: -2.
Суточная дельта применяется один раз в календарные сутки (UTC) и не повторяется
при каждом запуске scheduler (каждые 2 часа) и после перезапуска.
Состояние хранится в таблице population_activity_state.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from bot.config import DATABASE_PATH

TICKS_PER_DAY = 12


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def today_key(now: datetime | None = None) -> str:
    return (now or _now_utc()).strftime("%Y-%m-%d")


def ensure_table(conn: sqlite3.Connection | None = None) -> None:
    own = conn is None
    if conn is None:
        conn = _connect()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS population_activity_state (
                country_name TEXT PRIMARY KEY,
                day TEXT NOT NULL,
                posts_count INTEGER DEFAULT 0,
                activity_delta INTEGER DEFAULT 0,
                zero_streak INTEGER DEFAULT 0,
                ticks_applied INTEGER DEFAULT 0,
                daily_delta INTEGER DEFAULT 0,
                reason TEXT DEFAULT '',
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.commit()
    finally:
        if own:
            conn.close()


def count_country_posts_24h(country_name: str, now: datetime | None = None) -> int:
    """Посчитать одобренные РП-посты/сводки страны за последние 24 часа."""
    if not country_name:
        return 0
    moment = now or _now_utc()
    since = (moment.timestamp() - 24 * 3600)
    since_iso = datetime.fromtimestamp(since, tz=timezone.utc).isoformat(timespec="seconds")
    conn = _connect()
    try:
        try:
            row = conn.execute(
                """SELECT COUNT(*) AS cnt FROM pending_news
                   WHERE processed = 1 AND lower(country_name) = lower(?)
                     AND created_at >= ?""",
                (country_name, since_iso),
            ).fetchone()
            return int(row["cnt"] or 0) if row else 0
        except sqlite3.OperationalError:
            return 0
    finally:
        conn.close()


def activity_delta_for_posts(posts_count: int, zero_streak: int) -> tuple[int, int]:
    """Вернуть (activity_delta, new_zero_streak) по числу постов за 24ч."""
    posts = max(0, int(posts_count or 0))
    if posts >= 3:
        return 3, 0
    if posts == 2:
        return 2, 0
    if posts == 1:
        return 1, 0
    streak = max(0, int(zero_streak or 0)) + 1
    if streak <= 1:
        return -1, streak
    return -2, streak


def activity_reason(posts_count: int, delta: int) -> str:
    posts = max(0, int(posts_count or 0))
    if posts > 0:
        return f"активность: постов за 24ч — {posts} (+{delta})"
    if delta <= -2:
        return f"нет постов 2-е сутки подряд ({delta})"
    return f"нет постов 1-е сутки ({delta})"


def get_state(country_name: str) -> dict[str, Any] | None:
    ensure_table()
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM population_activity_state WHERE country_name = ?",
            (country_name,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def ensure_daily_state(
    country_name: str,
    now: datetime | None = None,
    posts_count: int | None = None,
) -> dict[str, Any]:
    """Получить/пересчитать состояние активности на текущие сутки (UTC).

    При смене суток: считает посты за 24ч, вычисляет дельту и серию нулевых дней,
    сбрасывает ticks_applied. В течение суток возвращает сохранённое состояние.
    """
    ensure_table()
    moment = now or _now_utc()
    day = today_key(moment)
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM population_activity_state WHERE country_name = ?",
            (country_name,),
        ).fetchone()
        if row and str(row["day"]) == day:
            return dict(row)
        prev_streak = int(row["zero_streak"]) if row else 0
        if prev_streak and row and str(row["day"]) == day:
            prev_streak = int(row["zero_streak"] or 0)
        if row is None:
            prev_streak = 0
        posts = int(posts_count) if posts_count is not None else count_country_posts_24h(country_name, moment)
        delta, streak = activity_delta_for_posts(posts, prev_streak)
        reason = activity_reason(posts, delta)
        conn.execute(
            """INSERT INTO population_activity_state
               (country_name, day, posts_count, activity_delta, zero_streak,
                ticks_applied, daily_delta, reason, updated_at)
               VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)
               ON CONFLICT(country_name) DO UPDATE SET
                 day = excluded.day,
                 posts_count = excluded.posts_count,
                 activity_delta = excluded.activity_delta,
                 zero_streak = excluded.zero_streak,
                 ticks_applied = 0,
                 daily_delta = excluded.daily_delta,
                 reason = excluded.reason,
                 updated_at = excluded.updated_at""",
            (
                country_name,
                day,
                posts,
                delta,
                streak,
                delta,
                reason,
                moment.isoformat(timespec="seconds"),
            ),
        )
        conn.commit()
        out = conn.execute(
            "SELECT * FROM population_activity_state WHERE country_name = ?",
            (country_name,),
        ).fetchone()
        return dict(out) if out else {
            "country_name": country_name,
            "day": day,
            "posts_count": posts,
            "activity_delta": delta,
            "zero_streak": streak,
            "ticks_applied": 0,
            "daily_delta": delta,
            "reason": reason,
        }
    finally:
        conn.close()


def consume_tick(country_name: str, day: str) -> int | None:
    """Увеличить счётчик тиков за сутки. Возвращает номер тика (1..12) или None,
    если суточный лимит тиков уже исчерпан (защита от повторного начисления)."""
    ensure_table()
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT ticks_applied, day FROM population_activity_state WHERE country_name = ?",
            (country_name,),
        ).fetchone()
        if not row or str(row["day"]) != day:
            return None
        ticks = int(row["ticks_applied"] or 0)
        if ticks >= TICKS_PER_DAY:
            return None
        ticks += 1
        conn.execute(
            "UPDATE population_activity_state SET ticks_applied = ?, updated_at = ? WHERE country_name = ?",
            (ticks, _now_utc().isoformat(timespec="seconds"), country_name),
        )
        conn.commit()
        return ticks
    finally:
        conn.close()


def update_daily_delta(country_name: str, day: str, daily_delta: int, reason: str = "") -> None:
    ensure_table()
    conn = _connect()
    try:
        conn.execute(
            """UPDATE population_activity_state
               SET daily_delta = ?, reason = COALESCE(NULLIF(?, ''), reason), updated_at = ?
               WHERE country_name = ? AND day = ?""",
            (int(daily_delta), reason, _now_utc().isoformat(timespec="seconds"), country_name, day),
        )
        conn.commit()
    finally:
        conn.close()


def get_daily_activity(country_name: str) -> dict[str, Any] | None:
    """Последнее сохранённое состояние активности для карточки/API."""
    try:
        ensure_table()
        conn = _connect()
        try:
            row = conn.execute(
                "SELECT * FROM population_activity_state WHERE country_name = ?",
                (country_name,),
            ).fetchone()
            if not row:
                return None
            d = dict(row)
            d["reason_text"] = d.get("reason") or activity_reason(
                int(d.get("posts_count") or 0), int(d.get("activity_delta") or 0)
            )
            return d
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return None
