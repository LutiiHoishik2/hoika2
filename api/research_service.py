"""
api/research_service.py
Операции с исследованиями страны в БД: дерево, старт, отмена, исследование ракет, топливо.
Формулы и проверки — в core.research (Python), LLM не участвует (кроме проверки названий ракет).
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from core.research import (
    MAX_RESEARCH_SLOTS,
    active_slots_used,
    add_active_item,
    get_tech,
    normalize_state,
    remove_active_item,
    research_tree_for_country,
    serialize_state,
    validate_start,
)
from core.rockets import (
    MAX_VH_ROCKETS,
    ROCKET_CLASSES,
    rocket_class_info,
    vh_stock_count,
)

ROCKET_TECH_IDS = tuple(info["tech_id"] for info in ROCKET_CLASSES.values())
FUEL_TECH_IDS = ("ms_fuel_basic", "ms_fuel_adv", "ms_fuel_high")


def _connect() -> sqlite3.Connection:
    from bot.config import DATABASE_PATH

    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _topic_url() -> str:
    try:
        from core.research_publish import research_topic_url
        return research_topic_url()
    except Exception:  # noqa: BLE001
        return "https://t.me/c/2446986804/238416"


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
    cost_deducted: bool | None = None,
) -> None:
    """Записать старт/отмена/ракету в changes_log (country + tech_id)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(changes_log)").fetchall()}
    content = (
        f"[{reason}] {country_name}: {action} tech_id={tech_id} ({tech_name}), "
        f"reason={reason}" + (", secret=true" if secret else "")
    )
    if cost_deducted is not None:
        content += f", deduct_cost={'true' if cost_deducted else 'false'}"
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


def _fetch_country(conn: sqlite3.Connection, country_name: str) -> dict[str, Any] | None:
    row_obj = conn.execute("SELECT * FROM countries WHERE name = ?", (country_name,)).fetchone()
    if not row_obj:
        return None
    return dict(row_obj)


def _save_country_state(
    conn: sqlite3.Connection,
    row: dict[str, Any],
    new_json: str,
    budget_new: Any = None,
) -> None:
    if budget_new is None:
        budget_new = row.get("budget", 0)
    conn.execute(
        "UPDATE countries SET research_json = ?, budget = ?, res_slots_used = ?, updated_at = ? WHERE id = ?",
        (new_json, budget_new, active_slots_used(normalize_state(new_json)), _now_iso(), row["id"]),
    )


def start_research(
    country_name: str,
    tech_id: str,
    actor_id: int | None = None,
    allow_secret: bool = False,
    reason: str | None = None,
) -> tuple[bool, str, dict[str, Any] | None]:
    """Запустить исследование: проверки, списание бюджета, слотирование, changes_log."""
    tech_id = str(tech_id or "").strip()
    tech = get_tech(tech_id)
    if not tech:
        return False, "Исследование не найдено", None
    if tech.get("secret") and not (allow_secret or _secret_allowed_by_country(tech, country_name)):
        return False, "Исследование не найдено", None
    secret = bool(tech.get("secret"))
    if reason is None:
        reason = "secret_research" if secret and not bool(tech.get("known_to_all", False)) else "research_start"
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = _fetch_country(conn, country_name)
        if not row:
            conn.rollback()
            return False, f"Страна '{country_name}' не найдена", None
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
        if budget_old < cost:
            conn.rollback()
            return False, "Недостаточно средств", None
        budget_new = budget_old - cost
        if abs(budget_new - round(budget_new)) < 1e-9:
            budget_new = int(round(budget_new))
        new_json = serialize_state(state)
        slots_used = active_slots_used(state)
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
            reason=reason,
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
            "known_to_all": bool(tech.get("known_to_all", False)),
            "research_topic_url": _topic_url(),
        }
    except Exception:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        conn.close()


def _secret_allowed_by_country(tech: dict[str, Any], country_name: str) -> bool:
    from core.research import is_country_allowed

    return is_country_allowed(tech, country_name)


def cancel_research(
    country_name: str,
    tech_id: str,
    actor_id: int | None = None,
    allow_secret: bool = False,
) -> tuple[bool, str, dict[str, Any] | None]:
    """Отменить исследование: прогресс сбрасывается, деньги не возвращаются."""
    tech_id = str(tech_id or "").strip()
    tech = get_tech(tech_id)
    if tech and tech.get("secret") and not (allow_secret or _secret_allowed_by_country(tech, country_name)):
        return False, "Исследование не найдено", None
    tech_name = (tech or {}).get("name") or tech_id
    secret = bool((tech or {}).get("secret"))
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = _fetch_country(conn, country_name)
        if not row:
            conn.rollback()
            return False, f"Страна '{country_name}' не найдена", None
        state = normalize_state(row.get("research_json"))
        ok, err = remove_active_item(state, tech_id)
        if not ok:
            conn.rollback()
            return False, err, None
        new_json = serialize_state(state)
        slots_used = active_slots_used(state)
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


def set_active_message_id(
    country_name: str,
    tech_id: str,
    message_id: int | None = None,
    published: bool = True,
    topic_url: str | None = None,
) -> bool:
    """Сохранить публикацию карточки (message_id/published/topic_url) в research_json."""
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = _fetch_country(conn, country_name)
        if not row:
            conn.rollback()
            return False
        state = normalize_state(row.get("research_json"))
        url = topic_url or _topic_url()
        found = False
        for item in state["active"]:
            if str(item.get("tech_id") or "").strip() == tech_id:
                if message_id is not None:
                    item["message_id"] = int(message_id)
                item["published"] = bool(published)
                item["topic_url"] = url
                found = True
                break
        if not found:
            for item in state.get("unlocked") or []:
                if isinstance(item, dict) and str(item.get("tech_id") or "").strip() == tech_id:
                    if message_id is not None:
                        item["message_id"] = int(message_id)
                    item["published"] = bool(published)
                    item["topic_url"] = url
                    found = True
                    break
        if not found:
            conn.rollback()
            return False
        new_json = serialize_state(state)
        _save_country_state(conn, row, new_json)
        conn.commit()
        return True
    except Exception:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        conn.close()


def list_rockets(country_name: str, include_secret: bool = True) -> list[dict[str, Any]]:
    conn = _connect()
    try:
        row = _fetch_country(conn, country_name)
        if not row:
            return []
        state = normalize_state(row.get("research_json"))
        rockets = [r for r in (state.get("custom_rockets") or []) if isinstance(r, dict)]
        out: list[dict[str, Any]] = []
        for r in rockets:
            secret = bool(r.get("secret"))
            if secret and not include_secret:
                continue
            out.append(dict(r))
        return out
    finally:
        conn.close()


def get_country_rockets(country_name: str, include_secret: bool = True) -> list[dict[str, Any]]:
    return list_rockets(country_name, include_secret=include_secret)


async def create_rocket(
    country_name: str,
    name: str,
    cls: str,
    secret: bool = False,
    known_to_all: bool = False,
    actor_id: int | None = None,
    allow_secret: bool = False,
) -> tuple[bool, str, dict[str, Any] | None]:
    """Создать именную ракету: проверка имени (LLM), лимит vh ≤20, бюджет, требования, слоты."""
    from bot.ai import check_rocket_name

    cls = str(cls or "").strip().lower()
    info = rocket_class_info(cls)
    if not info:
        return False, "Неверный класс ракеты (small/medium/high/vh)", None
    if secret and info["level"] not in ("special", "strategic"):
        return False, "Секретность допустима только для special/strategic", None
    ok, err = await check_rocket_name(str(name or ""))
    if not ok:
        return False, err or "Недопустимое название", None
    if secret and not allow_secret:
        return False, "Секретные ракеты доступны только админу/владельцу", None
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = _fetch_country(conn, country_name)
        if not row:
            conn.rollback()
            return False, f"Страна '{country_name}' не найдена", None
        state = normalize_state(row.get("research_json"))
        # требования по выбранному классу (база исследования класса)
        class_ok, class_err = validate_start(info["tech_id"], state, row, allow_secret=False)
        if not class_ok:
            conn.rollback()
            return False, class_err, None
        rockets = [r for r in (state.get("custom_rockets") or []) if isinstance(r, dict)]
        if vh_stock_count(rockets, row) + 1 > MAX_VH_ROCKETS:
            conn.rollback()
            return False, f"Лимит {MAX_VH_ROCKETS} ракет very high в запасе", None
        record = _new_rocket_record(info, str(name).strip(), secret, known_to_all)
        state.setdefault("custom_rockets", []).append(record)
        cost = int(record["cost"])
        try:
            budget_old = float(row.get("budget") or 0)
        except (TypeError, ValueError):
            budget_old = 0.0
        if budget_old < cost:
            conn.rollback()
            return False, "Недостаточно средств", None
        budget_new = budget_old - cost
        new_json = serialize_state(state)
        try:
            conn.execute(
                "UPDATE countries SET budget = ?, research_json = ?, res_slots_used = ?, updated_at = ? WHERE id = ?",
                (budget_new, new_json, active_slots_used(state), _now_iso(), row["id"]),
            )
        except sqlite3.OperationalError:
            conn.execute(
                "UPDATE countries SET budget = ?, research_json = ?, updated_at = ? WHERE id = ?",
                (budget_new, new_json, _now_iso(), row["id"]),
            )
        _write_research_log(
            conn,
            country_name,
            record["id"],
            record["name"],
            action=f"создана именная ракета (класс {record['class']}, стоимость {cost}, {record['hours']} ч)",
            reason="rocket_research",
            old_value=f"rocket:{record['id']}: not_started",
            new_value=f"rocket:{record['id']}: in_progress ({record['ends_at']})",
            admin_id=actor_id,
            secret=secret,
        )
        conn.commit()
        return True, f"Ракета создана: {record['name']}", {
            "budget": budget_new,
            "rocket": record,
            "secret": secret,
            "known_to_all": known_to_all,
        }
    except Exception:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        conn.close()


def _new_rocket_record(
    info: dict[str, Any],
    name: str,
    secret: bool,
    known_to_all: bool,
) -> dict[str, Any]:
    tech = get_tech(info["tech_id"])
    now = datetime.now(timezone.utc)
    started = now.isoformat(timespec="seconds")
    ends = (now + timedelta(hours=int(tech["hours"]))).isoformat(timespec="seconds")
    rid = re.sub(r"[^a-zA-Z0-9_-]+", "_", name.lower()).strip("_")[:40] or "rocket"
    record: dict[str, Any] = {
        "id": rid,
        "name": name,
        "class": next(k for k, v in ROCKET_CLASSES.items() if v is info),
        "range": int(info["max_range"]) if info and info["max_range"] is not None else None,
        "warhead": int(info["max_warhead"]) if info else 0,
        "cost": int(tech["cost"]) if tech else 0,
        "hours": int(tech["hours"]) if tech else 0,
        "status": "in_progress",
        "secret": bool(secret),
        "known_to_all": bool(known_to_all),
        "started_at": started,
        "ends_at": ends,
        "upgrades": [],
    }
    return record


def upgrade_rocket_record(
    country_name: str,
    rocket_id: str,
    updates: dict[str, Any],
) -> tuple[bool, str, dict[str, Any] | None]:
    """Модернизация именной ракеты (class?/range?/warhead?). Дополнительные ВР списываются."""
    from core.rockets import rocket_class_info, upgrade_rocket

    conn = _connect()
    try:
        row = _fetch_country(conn, country_name)
        if not row:
            return False, f"Страна '{country_name}' не найдена", None
        state = normalize_state(row.get("research_json"))
        rockets = [r for r in (state.get("custom_rockets") or []) if isinstance(r, dict)]
        rocket = next(
            (r for r in rockets if str(r.get("id") or r.get("name") or "").strip() == rocket_id),
            None,
        )
        if not rocket:
            return False, "Ракета не найдена", None
        if str(rocket.get("status") or "") != "completed":
            return False, "Модернизация доступна только после завершения", None
        new_updates: dict[str, Any] = {}
        for key in ("class", "range", "warhead"):
            if key in updates and updates[key] is not None:
                new_updates[key] = updates[key]
        if not new_updates:
            return False, "Нет изменений (нужен class/range/warhead)", None
        ok, err, updated = upgrade_rocket(dict(rocket), new_updates)
        if not ok:
            return False, err, None
        updated = dict(updated)
        old_cost = int(rocket.get("cost") or 0)
        new_cost = int(updated.get("cost") or old_cost)
        delta = max(0, new_cost - old_cost)
        try:
            budget = float(row.get("budget") or 0)
        except (TypeError, ValueError):
            budget = 0.0
        if budget < delta:
            return False, "Недостаточно средств", None
        budget_new = budget - delta
        found = False
        for i, r in enumerate(state["custom_rockets"]):
            if str(r.get("id") or r.get("name") or "").strip() == rocket_id:
                state["custom_rockets"][i] = updated
                found = True
                break
        if not found:
            return False, "Ракета не найдена", None
        new_json = serialize_state(state)
        try:
            conn.execute(
                "UPDATE countries SET research_json = ?, budget = ?, res_slots_used = ?, updated_at = ? WHERE id = ?",
                (new_json, int(budget_new) if abs(budget_new - round(budget_new)) < 1e-9 else budget_new,
                 active_slots_used(state), _now_iso(), row["id"]),
            )
        except sqlite3.OperationalError:
            conn.execute(
                "UPDATE countries SET research_json = ?, updated_at = ? WHERE id = ?",
                (new_json, _now_iso(), row["id"]),
            )
        _write_research_log(
            conn,
            country_name,
            rocket_id,
            str(updated.get("name") or rocket_id),
            action="модернизация ракеты",
            reason="rocket_upgrade",
            old_value=f"rocket:{rocket_id}: {rocket.get('class')}",
            new_value=f"rocket:{rocket_id}: {updated.get('class')}",
        )
        conn.commit()
        return True, "Ракета модернизирована", {"rocket": updated, "budget": budget_new}
    finally:
        conn.close()


def start_fuel_research(country_name: str, tech_id: str | None = None) -> tuple[bool, str, dict[str, Any] | None]:
    """Начать исследование топлива (узлы ms_fuel_*). Если tech_id не задан — первый доступный."""
    conn = _connect()
    try:
        row = _fetch_country(conn, country_name)
        if not row:
            return False, f"Страна '{country_name}' не найдена", None
        state = normalize_state(row.get("research_json"))
        if tech_id is None:
            for tid in FUEL_TECH_IDS:
                tech = get_tech(tid)
                if tech and tech["id"] not in set(state.get("completed") or []) and not any(
                    a.get("tech_id") == tid for a in state.get("active") or []
                ):
                    tech_id = tid
                    break
        if not tech_id or not get_tech(tech_id):
            return False, "Не найден узел топлива", None
        ok, msg, data = start_research(country_name, tech_id)
        if not ok:
            return False, msg, None
        return True, msg, data
    finally:
        conn.close()


def complete_research_admin(
    country_name: str,
    tech_id: str,
    deduct_cost: bool = False,
    actor_id: int | None = None,
    allow_secret: bool = True,
) -> tuple[bool, str, dict[str, Any] | None]:
    """Админ: мгновенно завершить активное исследование страны.

    deduct_cost=False — деньги не списываются (оплачено при старте);
    deduct_cost=True — проверить достаточность бюджета и списать cost.
    """
    tech_id = str(tech_id or "").strip()
    tech = get_tech(tech_id)
    if not tech:
        return False, "Исследование не найдено", None
    secret = bool(tech.get("secret"))
    if secret and not (allow_secret or _secret_allowed_by_country(tech, country_name)):
        return False, "Исследование не найдено", None
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = _fetch_country(conn, country_name)
        if not row:
            conn.rollback()
            return False, f"Страна '{country_name}' не найдена", None
        state = normalize_state(row.get("research_json"))
        active_item = None
        for item in state.get("active") or []:
            if str(item.get("tech_id") or "").strip() == tech_id:
                active_item = item
                break
        if active_item is None:
            conn.rollback()
            if tech_id in set(state.get("completed") or []):
                return False, "Исследование уже завершено", None
            return False, "Активное исследование не найдено", None
        cost = int(active_item.get("cost") if active_item.get("cost") is not None else tech["cost"])
        try:
            budget_old = float(row.get("budget") or 0)
        except (TypeError, ValueError):
            budget_old = 0.0
        if deduct_cost:
            if budget_old < cost:
                conn.rollback()
                return False, "Недостаточно средств", None
            budget_new = budget_old - cost
            if abs(budget_new - round(budget_new)) < 1e-9:
                budget_new = int(round(budget_new))
        else:
            budget_new = row.get("budget", 0)
        state["active"] = [a for a in state.get("active") or [] if str(a.get("tech_id") or "").strip() != tech_id]
        if tech_id not in state["completed"]:
            state["completed"].append(tech_id)
        now = _now_iso()
        if not any(isinstance(u, dict) and u.get("tech_id") == tech_id for u in state.get("unlocked") or []):
            state.setdefault("unlocked", []).append({
                "tech_id": tech_id,
                "name": tech.get("name", tech_id),
                "branch": tech.get("branch", ""),
                "applied_at": now,
                "effects": tech.get("effects") or "",
                "cost": cost,
                "hours": int(active_item.get("hours") if active_item.get("hours") is not None else tech["hours"]),
                "secret": secret,
            })
        new_json = serialize_state(state)
        try:
            conn.execute(
                "UPDATE countries SET budget = ?, research_json = ?, res_slots_used = ?, updated_at = ? WHERE id = ?",
                (budget_new, new_json, active_slots_used(state), now, row["id"]),
            )
        except sqlite3.OperationalError:
            conn.execute(
                "UPDATE countries SET budget = ?, research_json = ?, updated_at = ? WHERE id = ?",
                (budget_new, new_json, now, row["id"]),
            )
        _write_research_log(
            conn,
            country_name,
            tech_id,
            tech.get("name", tech_id),
            action=(
                "админ-завершение исследования"
                + (f" (списано {cost})" if deduct_cost else " (без списания)")
            ),
            reason="admin_research_complete",
            old_value=f"{tech_id}: in_progress",
            new_value=f"{tech_id}: completed, deduct_cost={'true' if deduct_cost else 'false'}",
            admin_id=actor_id,
            secret=secret,
            cost_deducted=bool(deduct_cost),
        )
        conn.commit()
        published = bool(active_item.get("published", active_item.get("message_id") is not None))
        return True, f"Исследование завершено: {tech.get('name', tech_id)}", {
            "tech_id": tech_id,
            "name": tech.get("name", tech_id),
            "completed_at": now,
            "cost": cost,
            "deduct_cost": bool(deduct_cost),
            "budget": budget_new,
            "message_id": active_item.get("message_id"),
            "published": published,
            "secret": secret,
            "known_to_all": bool(active_item.get("known_to_all", tech.get("known_to_all", False))),
            "research_topic_url": _topic_url(),
        }
    except Exception:
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        conn.close()


def assign_research(
    country_name: str,
    tech_id: str,
    state: str = "started",  # "started" or "completed"
    allow_secret: bool = False,
) -> tuple[bool, str, dict[str, Any] | None]:
    """Админ-функция: назначить исследование стране (старт или завершение).

    Бypass normal validation for admin use cases.
    state="started": начинает исследование (списывает бюджет, выделяет слот)
    state="completed": сразу завершает исследование (без ожидания таймера)
    """
    tech_id = str(tech_id or "").strip()
    tech = get_tech(tech_id)
    if not tech:
        return False, "Исследование не найдено", None

    secret = bool(tech.get("secret"))
    if secret and not (allow_secret or _secret_allowed_by_country(tech, country_name)):
        return False, "Секретное исследование доступно только админу/Паониции", None

    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = _fetch_country(conn, country_name)
        if not row:
            conn.rollback()
            return False, f"Страна '{country_name}' не найдена", None

        state_obj = normalize_state(row.get("research_json"))

        if state == "started":
            # Начинаем исследование (с проверкой требований, но без жесткого бюджета)
            ok, err = validate_start(tech_id, state_obj, row, allow_secret=allow_secret)
            if not ok:
                conn.rollback()
                return False, err, None

            # Добавляем как активное
            active_item = add_active_item(state_obj, tech)
            cost = int(tech["cost"])
            try:
                budget_old = float(row.get("budget") or 0)
            except (TypeError, ValueError):
                budget_old = 0.0
            budget_new = budget_old - cost
            if abs(budget_new - round(budget_new)) < 1e-9:
                budget_new = int(round(budget_new))
            new_json = serialize_state(state_obj)
            try:
                conn.execute(
                    "UPDATE countries SET budget = ?, research_json = ?, res_slots_used = ?, updated_at = ? WHERE id = ?",
                    (budget_new, new_json, active_slots_used(state_obj), _now_iso(), row["id"]),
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
                action=f"админ-назначение исследования (стоимость {cost}, {tech['hours']} ч)",
                reason="admin_research_assign",
                old_value=f"{tech_id}: not_started",
                new_value=f"{tech_id}: in_progress ends_at={active_item['ends_at']}",
                admin_id=None,
                secret=secret,
            )
            conn.commit()
            return True, f"Исследование начато: {tech['name']}", {
                "budget": budget_new,
                "tech_id": tech_id,
                "started_at": active_item["started_at"],
                "ends_at": active_item["ends_at"],
                "cost": cost,
                "hours": int(tech["hours"]),
                "slots_used": active_slots_used(state_obj),
                "slots_max": MAX_RESEARCH_SLOTS,
                "secret": secret,
                "known_to_all": bool(tech.get("known_to_all", False)),
            }

        elif state == "completed":
            # Мгновенно завершаем исследование
            # Находим активное исследование или добавляем в завершенные
            completed_now = []
            for item in state_obj.get("active", []):
                if item.get("tech_id") == tech_id:
                    # Помечаем как завершенное
                    item["ended_at"] = _now_iso()
                    completed_now.append(item)
                    # Убираем из активных
                    state_obj["active"] = [a for a in state_obj.get("active", []) if a.get("tech_id") != tech_id]
                    # Добавляем в завершенные
                    if tech_id not in set(state_obj.get("completed", [])):
                        state_obj.setdefault("completed", []).append(tech_id)
                    # Добавляем в unlocked если еще нет
                    tech_name = tech.get("name", tech_id)
                    already = any(u.get("tech_id") == tech_id for u in state_obj.get("unlocked", []))
                    if not already:
                        state_obj.setdefault("unlocked", []).append({
                            "tech_id": tech_id,
                            "name": tech_name,
                            "branch": tech.get("branch", ""),
                            "applied_at": _now_iso(),
                            "effects": tech.get("effects", ""),
                            "cost": int(item.get("cost", tech["cost"])),
                            "hours": int(item.get("hours", tech["hours"])),
                            "secret": secret,
                        })
                    break

            new_json = serialize_state(state_obj)
            try:
                conn.execute("UPDATE countries SET research_json = ?, updated_at = ? WHERE id = ?",
                    (new_json, _now_iso(), row["id"]))
            except sqlite3.OperationalError:
                conn.execute("UPDATE countries SET research_json = ?, updated_at = ? WHERE id = ?",
                    (new_json, _now_iso(), row["id"]))

            _write_research_log(
                conn,
                country_name,
                tech_id,
                tech.get("name", tech_id),
                action="админ-завершение исследования",
                reason="admin_research_complete",
                old_value=f"{tech_id}: in_progress" if any(a.get("tech_id") == tech_id for a in state_obj.get("active", [])) else f"{tech_id}: not_started",
                new_value=f"{tech_id}: completed",
                admin_id=None,
                secret=secret,
            )
            conn.commit()
            return True, f"Исследование завершено: {tech.get('name', tech_id)}", {
                "tech_id": tech_id,
                "name": tech.get("name", tech_id),
                "completed_at": _now_iso(),
                "secret": secret,
                "known_to_all": bool(tech.get("known_to_all", False)),
            }

        else:
            conn.rollback()
            return False, f"Неверное состояние: {state}, ожидается 'started' или 'completed'", None

    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()


