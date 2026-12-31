"""
core/weapon_requests.py
Заявки игроков на технику/оружие с вердиктом куратора войны (блок 9).

- Типы: vehicle (техника), weapon (вооружение/ракеты/ОМ/химия/био), firearm (автоматы/пистолеты).
- Проверки правил механики №3 выполняются в Python: запрещённые классы отклоняются
  при подаче; превышение жёстких лимитов помечается «абуз», но решение остаётся
  за куратором (war_curator / supreme_admin).
- Статусы: pending / approved / rejected / rework / banned / info_requested.
- Доработки: та же база названия со степенью версии (², ³...), история версий.
- Одобренная заявка пишется в реестр страны (industry_json -> weapon_registry).
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any

from bot.config import DATABASE_PATH

STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"
STATUS_REWORK = "rework"
STATUS_BANNED = "banned"
STATUS_INFO = "info_requested"

REVIEW_STATUSES = {
    "approve": STATUS_APPROVED,
    "approved": STATUS_APPROVED,
    "reject": STATUS_REJECTED,
    "rejected": STATUS_REJECTED,
    "rework": STATUS_REWORK,
    "needs_rework": STATUS_REWORK,
    "ban": STATUS_BANNED,
    "banned": STATUS_BANNED,
    "info": STATUS_INFO,
    "info_requested": STATUS_INFO,
    "request_info": STATUS_INFO,
}
COMMENT_REQUIRED_STATUSES = {STATUS_REWORK, STATUS_REJECTED, STATUS_BANNED, STATUS_INFO}

REQUEST_TYPES = ("vehicle", "weapon", "firearm")

TYPE_LABELS = {
    "vehicle": "Техника",
    "weapon": "Вооружение",
    "firearm": "Автоматы/пистолеты",
}

# Обязательные поля по типам (ключи формы)
REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "vehicle": (
        "title", "speed_forward", "speed_backward", "passability",
        "armament_type", "armament_caliber", "armor_type", "armor_mm",
        "features", "real_analog",
    ),
    "weapon": (
        "title", "weapon_type", "speed", "range", "launch_type",
        "warhead", "features", "real_analog",
    ),
    "firearm": (
        "title", "caliber", "range", "real_analog", "features",
    ),
}

# Дополнительные обязательные поля для ОМ/химического/биологического
WMD_KEYWORDS = ("хим", "биолог", "ом", "массового поражения", "ахов", "токсин", "яд")

SUPERSCRIPT = {"1": "¹", "2": "²", "3": "³", "4": "⁴", "5": "⁵", "6": "⁶", "7": "⁷", "8": "⁸", "9": "⁹", "0": "⁰"}


def version_suffix(version: int) -> str:
    if version <= 1:
        return ""
    return "".join(SUPERSCRIPT.get(ch, ch) for ch in str(version))


def versioned_title(base_title: str, version: int) -> str:
    suffix = version_suffix(version)
    return f"{base_title}{suffix}" if suffix else base_title


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_json(value: Any, default: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    try:
        out = json.loads(str(value or ""))
        return out if out is not None else default
    except (TypeError, ValueError):
        return default


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    m = re.search(r"-?\d+(?:[.,]\d+)?", str(value).replace(",", "."))
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


def _extract_squares(text: str) -> float | None:
    """Извлечь дальность в квадратах из строки ('3 квадрата', '1 кв.')."""
    low = str(text or "").lower().replace("ё", "е")
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:квадрат|кв\.?|клет)", low)
    if m:
        return float(m.group(1).replace(",", "."))
    return None


def validate_request(request_type: str, fields: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Вернуть (ошибки_валидации, abuse_flags).

    Ошибки — пустые обязательные поля и запрещённые классы (заявка не принимается).
    Abuse-флаги — превышение жёстких лимитов (заявка принимается с пометкой).
    """
    errors: list[str] = []
    abuse: list[str] = []
    rtype = str(request_type or "").strip().lower()
    if rtype not in REQUEST_TYPES:
        return [f"Неизвестный тип заявки: {request_type}"], abuse

    for key in REQUIRED_FIELDS[rtype]:
        val = fields.get(key)
        if val is None or str(val).strip() == "":
            errors.append(f"Поле «{key}» обязательно и не может быть пустым")

    # Дополнительные поля для ОМ/химии/био
    if rtype == "weapon":
        blob = " ".join(str(fields.get(k) or "") for k in ("weapon_type", "warhead", "features", "title")).lower()
        if any(k in blob for k in WMD_KEYWORDS):
            for key in ("substance", "contact_effect"):
                if not str(fields.get(key) or "").strip():
                    errors.append(f"Для ОМ/химического/биологического оружия обязательно поле «{key}»")

    # Запрещённые классы (механика №3 / №8) — не принимаются
    try:
        from core.research import is_forbidden_text

        text_blob = " ".join(str(v) for v in fields.values() if isinstance(v, (str, int, float)))
        if is_forbidden_text(text_blob):
            errors.append("Заявка содержит запрещённый класс (танки/БМП/РСЗО/самолёты/космос/лазеры/плазма/ядерное/роботы)")
    except Exception:  # noqa: BLE001
        pass

    # Проверки лимитов
    if rtype == "vehicle":
        caliber = _to_float(fields.get("armament_caliber"))
        if caliber is not None and caliber > 14.5:
            abuse.append(f"Калибр вооружения техники {caliber:g} мм превышает лимит 14.5 мм (механика №3)")
        armor = _to_float(fields.get("armor_mm"))
        if armor is not None and armor > 14:
            abuse.append(f"Броня {armor:g} мм превышает лимит 14 мм для лёгкой бронетехники/БРДМ")
        speed_f = _to_float(fields.get("speed_forward"))
        speed_b = _to_float(fields.get("speed_backward"))
        if speed_f is not None and speed_f > 200:
            abuse.append(f"Скорость вперёд {speed_f:g} км/ч выглядит завышенной для разрешённой техники")
        if speed_b is not None and speed_b > 100:
            abuse.append(f"Скорость назад {speed_b:g} км/ч выглядит завышенной")

    if rtype == "firearm":
        caliber = _to_float(fields.get("caliber"))
        if caliber is not None and caliber > 14.5:
            abuse.append(f"Калибр {caliber:g} мм превышает лимит стрелкового оружия 14.5 мм")

    if rtype == "weapon":
        # Ракеты: дальность (квадраты) и БЧ (кг)
        range_sq = fields.get("range_squares")
        if range_sq in (None, ""):
            range_sq = _extract_squares(str(fields.get("range") or ""))
        range_sq = _to_float(range_sq)
        warhead = _to_float(fields.get("warhead_kg"))
        if warhead is None:
            # пытаемся извлечь кг из поля warhead
            wm = re.search(r"(\d+(?:[.,]\d+)?)\s*кг", str(fields.get("warhead") or "").lower())
            if wm:
                warhead = float(wm.group(1).replace(",", "."))
        wtype = str(fields.get("weapon_type") or "").lower()
        is_missile = any(k in wtype for k in ("ракет", "missile")) or range_sq is not None
        if is_missile:
            # Жёсткие потолки классов
            if range_sq is not None and range_sq > 6 and "всей карт" not in str(fields.get("range") or "").lower():
                abuse.append(f"Дальность {range_sq:g} кв. превышает 6 квадратов (кроме класса «вся карта»)")
            if warhead is not None and warhead > 2000:
                abuse.append(f"Боевая часть {warhead:g} кг превышает максимум 2000 кг")
            # Классовые лимиты, если указан класс
            cls = str(fields.get("missile_class") or "").strip().lower()
            class_limits = {
                "small": (1, 100), "малая": (1, 100),
                "medium": (3, 350), "средняя": (3, 350),
                "high": (6, 750), "высокая": (6, 750),
                "vh": (99, 2000), "очень высокая": (99, 2000),
            }
            if cls in class_limits:
                max_sq, max_wh = class_limits[cls]
                if range_sq is not None and range_sq > max_sq:
                    abuse.append(f"Дальность {range_sq:g} кв. превышает лимит класса {cls}: {max_sq}")
                if warhead is not None and warhead > max_wh:
                    abuse.append(f"БЧ {warhead:g} кг превышает лимит класса {cls}: {max_wh} кг")
        # Орудийные калибры в поле weapon
        caliber = _to_float(fields.get("caliber"))
        if caliber is not None and caliber > 105 and not any(k in wtype for k in ("ракет", "missile", "бомб", "хим", "био")):
            abuse.append(f"Калибр {caliber:g} мм превышает разрешённые для артиллерии 105 мм")

    return errors, abuse


def create_request(
    *,
    country_name: str | None,
    faction_name: str | None,
    owner_telegram_id: int | None,
    tech_id: str | None,
    research_name: str | None,
    request_type: str,
    title: str,
    fields: dict[str, Any],
    secret: bool = False,
) -> dict[str, Any]:
    """Создать заявку. Возвращает {ok, id?, errors?, abuse?}."""
    rtype = str(request_type or "").strip().lower()
    title = str(title or fields.get("title") or "").strip()
    fields = dict(fields or {})
    fields["title"] = title
    errors, abuse = validate_request(rtype, fields)
    if errors:
        return {"ok": False, "errors": errors, "abuse": abuse}
    now = _now()
    conn = _connect()
    try:
        cur = conn.execute(
            """INSERT INTO weapon_requests
               (country_name, faction_name, owner_telegram_id, tech_id, research_name,
                request_type, title, base_title, version, attempt, status, fields_json,
                abuse_flags_json, version_history_json, comments_json, secret,
                created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 1, ?, ?, ?, '[]', '[]', ?, ?, ?)""",
            (
                country_name,
                faction_name,
                owner_telegram_id,
                tech_id,
                research_name,
                rtype,
                title,
                title,
                STATUS_PENDING,
                json.dumps(fields, ensure_ascii=False),
                json.dumps(abuse, ensure_ascii=False),
                1 if secret else 0,
                now,
                now,
            ),
        )
        conn.commit()
        rid = cur.lastrowid
        return {"ok": True, "id": rid, "abuse": abuse, "status": STATUS_PENDING}
    finally:
        conn.close()


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["fields"] = _parse_json(d.pop("fields_json", "{}"), {})
    d["abuse_flags"] = _parse_json(d.pop("abuse_flags_json", "[]"), [])
    d["version_history"] = _parse_json(d.pop("version_history_json", "[]"), [])
    d["comments"] = _parse_json(d.pop("comments_json", "[]"), [])
    d["secret"] = bool(d.get("secret"))
    return d


def get_request(request_id: int) -> dict[str, Any] | None:
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM weapon_requests WHERE id = ?", (request_id,)).fetchone()
        return _row_to_dict(row) if row else None
    finally:
        conn.close()


def list_requests(
    status: str | None = None,
    *,
    country_name: str | None = None,
    faction_name: str | None = None,
    owner_telegram_id: int | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    conn = _connect()
    try:
        sql = "SELECT * FROM weapon_requests WHERE 1=1"
        params: list[Any] = []
        if status and status != "all":
            sql += " AND status = ?"
            params.append(status)
        if country_name:
            sql += " AND lower(country_name) = lower(?)"
            params.append(country_name)
        if faction_name:
            sql += " AND lower(faction_name) = lower(?)"
            params.append(faction_name)
        if owner_telegram_id is not None:
            sql += " AND owner_telegram_id = ?"
            params.append(owner_telegram_id)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(sql, params).fetchall()
        return [_row_to_dict(r) for r in rows]
    finally:
        conn.close()


def add_comment(request_id: int, author: str, text: str, status: str | None = None) -> None:
    req = get_request(request_id)
    if not req:
        return
    comments = list(req.get("comments") or [])
    comments.append({"at": _now(), "author": author, "text": text, "status": status or req["status"]})
    conn = _connect()
    try:
        conn.execute(
            "UPDATE weapon_requests SET comments_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(comments, ensure_ascii=False), _now(), request_id),
        )
        conn.commit()
    finally:
        conn.close()


def review_request(
    request_id: int,
    reviewer: dict[str, Any],
    action: str,
    comment: str = "",
) -> dict[str, Any]:
    """Вердикт куратора. Возвращает {ok, message, request?}."""
    new_status = REVIEW_STATUSES.get(str(action or "").strip().lower())
    if not new_status:
        return {"ok": False, "message": f"Неизвестное действие: {action}"}
    comment = str(comment or "").strip()
    if new_status in COMMENT_REQUIRED_STATUSES and not comment:
        return {"ok": False, "message": "Для этого решения обязателен комментарий"}
    req = get_request(request_id)
    if not req:
        return {"ok": False, "message": "Заявка не найдена"}

    reviewer_id = reviewer.get("telegram_id") or reviewer.get("id")
    reviewer_name = reviewer.get("telegram_username") or reviewer.get("name") or str(reviewer_id)

    # История версий/комментариев
    history = list(req.get("version_history") or [])
    comments = list(req.get("comments") or [])
    comments.append({
        "at": _now(),
        "author": reviewer_name,
        "author_id": reviewer_id,
        "action": action,
        "status": new_status,
        "text": comment,
        "version": req.get("version"),
    })

    registry_written = False
    if new_status == STATUS_APPROVED:
        # Записываем характеристики игрока в реестр страны (главнее черновых)
        target_name = req.get("country_name")
        if target_name:
            registry_written = _write_to_country_registry(target_name, req)

    conn = _connect()
    try:
        conn.execute(
            """UPDATE weapon_requests SET
                 status = ?, decision_comment = ?, reviewer_telegram_id = ?,
                 reviewer_name = ?, comments_json = ?, version_history_json = ?,
                 updated_at = ?
               WHERE id = ?""",
            (
                new_status,
                comment,
                reviewer_id,
                reviewer_name,
                json.dumps(comments, ensure_ascii=False),
                json.dumps(history, ensure_ascii=False),
                _now(),
                request_id,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    # changes_log reason=weapon_review
    try:
        from bot.db import save_change_log

        save_change_log(
            country_name=req.get("country_name"),
            content=(
                f"[weapon_review] заявка #{request_id} «{req.get('title')}» "
                f"(v{req.get('version')}, попытка {req.get('attempt')}) → {new_status}; "
                f"решил {reviewer_name} (id={reviewer_id}); комментарий: {comment or '—'}"
            ),
            event_type="weapon_review",
            field="weapon_request",
            old_value=req.get("status"),
            new_value=new_status,
            reason="weapon_review",
            admin_id=reviewer_id,
        )
    except Exception:  # noqa: BLE001
        pass

    updated = get_request(request_id)
    return {
        "ok": True,
        "message": f"Статус заявки #{request_id}: {new_status}",
        "status": new_status,
        "request": updated,
        "registry_written": registry_written,
        "notify_telegram_id": req.get("owner_telegram_id"),
        "country_name": req.get("country_name"),
        "faction_name": req.get("faction_name"),
        "title": req.get("title"),
        "comment": comment,
    }


def resubmit_request(
    request_id: int,
    *,
    owner_telegram_id: int | None,
    fields: dict[str, Any],
    title: str | None = None,
) -> dict[str, Any]:
    """Повторная подача после доработки: версия/попытка растут, статус pending."""
    req = get_request(request_id)
    if not req:
        return {"ok": False, "message": "Заявка не найдена"}
    if owner_telegram_id is not None and req.get("owner_telegram_id") not in (None, owner_telegram_id):
        return {"ok": False, "message": "Это не ваша заявка"}
    rtype = req["request_type"]
    base_title = req.get("base_title") or req.get("title")
    new_fields = dict(req.get("fields") or {})
    new_fields.update(fields or {})
    if title:
        base_title = str(title).strip()
    new_fields["title"] = base_title
    errors, abuse = validate_request(rtype, new_fields)
    if errors:
        return {"ok": False, "errors": errors, "abuse": abuse}

    new_version = int(req.get("version") or 1) + 1
    new_attempt = int(req.get("attempt") or 1) + 1
    new_title = versioned_title(base_title, new_version)
    history = list(req.get("version_history") or [])
    history.append({
        "version": req.get("version"),
        "attempt": req.get("attempt"),
        "title": req.get("title"),
        "fields": req.get("fields"),
        "status": req.get("status"),
        "decision_comment": req.get("decision_comment"),
        "at": req.get("updated_at"),
    })
    comments = list(req.get("comments") or [])
    comments.append({
        "at": _now(),
        "author": "player",
        "text": f"Повторная подача v{new_version}",
        "status": STATUS_PENDING,
        "version": new_version,
    })
    conn = _connect()
    try:
        conn.execute(
            """UPDATE weapon_requests SET
                 title = ?, base_title = ?, version = ?, attempt = ?, status = ?,
                 fields_json = ?, abuse_flags_json = ?, version_history_json = ?,
                 comments_json = ?, decision_comment = NULL, updated_at = ?
               WHERE id = ?""",
            (
                new_title,
                base_title,
                new_version,
                new_attempt,
                STATUS_PENDING,
                json.dumps(new_fields, ensure_ascii=False),
                json.dumps(abuse, ensure_ascii=False),
                json.dumps(history, ensure_ascii=False),
                json.dumps(comments, ensure_ascii=False),
                _now(),
                request_id,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "id": request_id, "version": new_version, "attempt": new_attempt,
            "title": new_title, "abuse": abuse, "status": STATUS_PENDING}


def _write_to_country_registry(country_name: str, req: dict[str, Any]) -> bool:
    """Записать одобренную заявку в industry_json.weapon_registry страны."""
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT id, industry_json FROM countries WHERE name = ?", (country_name,)
        ).fetchone()
        if not row:
            return False
        try:
            industry = json.loads(row["industry_json"] or "{}")
            if not isinstance(industry, dict):
                industry = {}
        except (TypeError, ValueError):
            industry = {}
        registry = industry.get("weapon_registry")
        if not isinstance(registry, list):
            registry = []
        entry = {
            "request_id": req["id"],
            "title": req.get("title"),
            "base_title": req.get("base_title"),
            "version": req.get("version"),
            "type": req.get("request_type"),
            "type_label": TYPE_LABELS.get(req.get("request_type"), req.get("request_type")),
            "fields": req.get("fields"),
            "approved_at": _now(),
            "reviewer": req.get("reviewer_name"),
            "source": "player_request",
        }
        # Не дублируем ту же версию
        if not any(
            isinstance(x, dict) and x.get("request_id") == req["id"] and x.get("version") == req.get("version")
            for x in registry
        ):
            registry.append(entry)
        industry["weapon_registry"] = registry
        conn.execute(
            "UPDATE countries SET industry_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(industry, ensure_ascii=False), _now(), row["id"]),
        )
        conn.commit()
        return True
    except Exception:  # noqa: BLE001
        return False
    finally:
        conn.close()
