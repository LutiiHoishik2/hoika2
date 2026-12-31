"""
core/faction_recruit.py
Набор войск у группировок (блок 3).

Прирост считается в Python без населения:
  - листовки/агитация: +1 солдат;
  - призыв/набор добровольцев: +2 солдата;
  - каждый тип не чаще 1 раза в 24 часа;
  - всего не больше +3 солдат в сутки (UTC).
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from bot.config import DATABASE_PATH

RECRUIT_TYPES: dict[str, dict[str, Any]] = {
    "leaflets": {
        "label": "Листовки / агитация",
        "delta": 1,
        "patterns": (r"листовк", r"агитац", r"пропаган", r"плакат"),
    },
    "volunteers": {
        "label": "Призыв / набор добровольцев",
        "delta": 2,
        "patterns": (r"добровольц", r"призыв", r"набор", r"рекрут", r"пополн", r"набрал"),
    },
}
RECRUIT_COOLDOWN_HOURS = 24
RECRUIT_DAILY_LIMIT = 3


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def ensure_table(conn: sqlite3.Connection | None = None) -> None:
    own = conn is None
    if conn is None:
        conn = _connect()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS faction_recruit_state (
                faction_id INTEGER NOT NULL,
                recruit_type TEXT NOT NULL,
                last_at TEXT,
                day TEXT,
                day_total INTEGER DEFAULT 0,
                PRIMARY KEY (faction_id, recruit_type)
            )
            """
        )
        conn.commit()
    finally:
        if own:
            conn.close()


def detect_recruit_type(text: str, event: dict[str, Any] | None = None) -> str:
    """Определить тип набора по явному полю или тексту события."""
    ev = event or {}
    raw = str(ev.get("recruit_type") or ev.get("type") or "").strip().lower()
    if raw in RECRUIT_TYPES:
        return raw
    if raw in ("листовки", "агитация", "leaflets"):
        return "leaflets"
    if raw in ("призыв", "добровольцы", "volunteers", "recruit"):
        return "volunteers"
    low = str(text or "").lower().replace("ё", "е")
    # Сначала более специфичные «листовки/агитация», иначе добровольцы
    for tkey in ("leaflets", "volunteers"):
        for pat in RECRUIT_TYPES[tkey]["patterns"]:
            if re.search(pat, low):
                return tkey
    return "volunteers"


def _parse_dt(value: Any) -> datetime | None:
    try:
        if not value:
            return None
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:  # noqa: BLE001
        return None


def recruit_faction(
    faction_id: int,
    faction_name: str,
    recruit_type: str = "volunteers",
    source: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Выполнить набор. Возвращает dict(ok, delta, message, reason, type_label,
    old_strength, new_strength, posts=None)."""
    rtype = detect_recruit_type("", {"recruit_type": recruit_type})
    info = RECRUIT_TYPES[rtype]
    delta_base = int(info["delta"])
    label = str(info["label"])
    moment = now or _now_utc()
    day = moment.strftime("%Y-%m-%d")
    ensure_table()
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT id, name, strength FROM factions WHERE id = ?", (faction_id,)).fetchone()
        if not row:
            conn.rollback()
            return {
                "ok": False, "delta": 0, "recruit_type": rtype, "type_label": label,
                "reason": "not_found", "message": "Группировка не найдена",
                "old_strength": 0, "new_strength": 0,
            }
        old_strength = int(row["strength"] or 0)
        MAX_STRENGTH = 100_000
        # Проверка кулдауна 24ч на тип
        st = conn.execute(
            "SELECT * FROM faction_recruit_state WHERE faction_id = ? AND recruit_type = ?",
            (faction_id, rtype),
        ).fetchone()
        last_at = _parse_dt(st["last_at"]) if st else None
        if last_at is not None and moment - last_at < timedelta(hours=RECRUIT_COOLDOWN_HOURS):
            remaining = timedelta(hours=RECRUIT_COOLDOWN_HOURS) - (moment - last_at)
            hours = int(remaining.total_seconds() // 3600)
            minutes = int((remaining.total_seconds() % 3600) // 60)
            conn.rollback()
            return {
                "ok": False, "delta": 0, "recruit_type": rtype, "type_label": label,
                "reason": "cooldown",
                "message": (
                    f"{label}: повтор невозможен раньше 24 ч "
                    f"(осталось {hours} ч {minutes} мин)"
                ),
                "old_strength": old_strength, "new_strength": old_strength,
            }
        # Дневной лимит +3
        day_used = 0
        if st and str(st["day"] or "") == day:
            day_used = int(st["day_total"] or 0)
        else:
            # Суммируем уже начисленное за сегодня по обоим типам
            rows = conn.execute(
                "SELECT recruit_type, day, day_total FROM faction_recruit_state WHERE faction_id = ?",
                (faction_id,),
            ).fetchall()
            # day_total хранит общий дневной счётчик для каждого типа; берём максимум
            day_used = max(
                (int(r["day_total"] or 0) for r in rows if str(r["day"] or "") == day),
                default=0,
            )
        allowed = max(0, min(delta_base, RECRUIT_DAILY_LIMIT - day_used))
        if allowed <= 0:
            conn.rollback()
            return {
                "ok": False, "delta": 0, "recruit_type": rtype, "type_label": label,
                "reason": "daily_limit",
                "message": (
                    f"Дневной лимит набора {RECRUIT_DAILY_LIMIT} солдата уже достигнут "
                    f"(сегодня +{day_used})"
                ),
                "old_strength": old_strength, "new_strength": old_strength,
            }
        if old_strength >= MAX_STRENGTH:
            conn.rollback()
            return {
                "ok": False, "delta": 0, "recruit_type": rtype, "type_label": label,
                "reason": "max_strength", "message": "Достигнут лимит численности",
                "old_strength": old_strength, "new_strength": old_strength,
            }
        applied = min(allowed, MAX_STRENGTH - old_strength)
        new_strength = old_strength + applied
        new_day_total = day_used + applied
        conn.execute("UPDATE factions SET strength = ? WHERE id = ?", (new_strength, faction_id))
        # Обновляем оба типа, чтобы дневной счётчик был согласован
        for tkey in RECRUIT_TYPES:
            trow = conn.execute(
                "SELECT * FROM faction_recruit_state WHERE faction_id = ? AND recruit_type = ?",
                (faction_id, tkey),
            ).fetchone()
            t_last = st["last_at"] if (tkey == rtype and st) else (trow["last_at"] if trow else None)
            if tkey == rtype:
                t_last = moment.isoformat(timespec="seconds")
            conn.execute(
                """INSERT INTO faction_recruit_state
                   (faction_id, recruit_type, last_at, day, day_total)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(faction_id, recruit_type) DO UPDATE SET
                     last_at = excluded.last_at,
                     day = excluded.day,
                     day_total = excluded.day_total""",
                (faction_id, tkey, t_last, day, new_day_total),
            )
        conn.commit()
    finally:
        conn.close()

    message = f"{label}: +{applied} солдат (было {old_strength}, стало {new_strength})"
    # Лог changes_log reason=faction_recruit
    try:
        from bot.db import save_change_log

        save_change_log(
            country_name=None,
            content=(
                f"[faction_recruit] {faction_name}: type={rtype} ({label}), "
                f"+{applied}, strength {old_strength} → {new_strength}"
                + (f", source={source}" if source else "")
            ),
            event_type="faction_recruit",
            field="strength",
            old_value=old_strength,
            new_value=new_strength,
            reason="faction_recruit",
        )
    except Exception:  # noqa: BLE001
        pass
    return {
        "ok": True,
        "delta": applied,
        "recruit_type": rtype,
        "type_label": label,
        "reason": "applied",
        "message": message,
        "old_strength": old_strength,
        "new_strength": new_strength,
    }


def list_recruit_options(faction_id: int) -> list[dict[str, Any]]:
    """Доступность типов набора для интерфейса (кулдаун/дневной лимит)."""
    moment = _now_utc()
    day = moment.strftime("%Y-%m-%d")
    ensure_table()
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM faction_recruit_state WHERE faction_id = ?", (faction_id,)
        ).fetchall()
        by_type = {str(r["recruit_type"]): dict(r) for r in rows}
    finally:
        conn.close()
    day_used = max(
        (int(r.get("day_total") or 0) for r in by_type.values() if str(r.get("day") or "") == day),
        default=0,
    )
    out: list[dict[str, Any]] = []
    for tkey, info in RECRUIT_TYPES.items():
        st = by_type.get(tkey)
        last_at = _parse_dt(st.get("last_at")) if st else None
        cooldown_left = 0
        if last_at is not None:
            remain = timedelta(hours=RECRUIT_COOLDOWN_HOURS) - (moment - last_at)
            cooldown_left = max(0, int(remain.total_seconds()))
        available = cooldown_left <= 0 and (RECRUIT_DAILY_LIMIT - day_used) > 0
        out.append({
            "type": tkey,
            "label": info["label"],
            "delta": int(info["delta"]),
            "available": available,
            "cooldown_seconds": cooldown_left,
            "reason": (
                "" if available else (
                    f"повтор раньше 24 ч (осталось {cooldown_left // 3600} ч {(cooldown_left % 3600) // 60} мин)"
                    if cooldown_left > 0 else f"дневной лимит +{RECRUIT_DAILY_LIMIT} достигнут"
                )
            ),
        })
    return out
