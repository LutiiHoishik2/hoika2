"""
core/rockets.py
Именные модернизируемые ракеты (custom_rockets в research_json).
Классы: small/medium/high/vh — соответствуют веткам missiles малой/средней/высокой/очень высокой.
Формулы, лимиты и валидация — Python.
"""
from __future__ import annotations

import re
from typing import Any

from core.research import get_tech, validate_start

# class -> max range (квадратов; None = вся карта), max warhead (кг), level, base tech_id
ROCKET_CLASSES: dict[str, dict[str, Any]] = {
    "small": {"max_range": 1, "max_warhead": 100, "level": "heavy", "tech_id": "ms_short"},
    "medium": {"max_range": 3, "max_warhead": 350, "level": "superheavy", "tech_id": "ms_medium"},
    "high": {"max_range": 6, "max_warhead": 750, "level": "special", "tech_id": "ms_long"},
    "vh": {"max_range": None, "max_warhead": 2000, "level": "strategic", "tech_id": "ms_vlong"},
}

ROCKET_CLASS_NAMES: dict[str, str] = {
    "small": "Малая",
    "medium": "Средняя",
    "high": "Высокая",
    "vh": "Очень высокая",
}

ROCKET_NAME_STOPLIST: tuple[str, ...] = (
    "мат", "пошлость", "оскорбления", "кадык", "писюн", "яичко", "говно", "хуй",
    "пизда", "бля", "секс", "порно", "гей", "педик", "соси", "член", "жопа",
    "попа", "рак", "спид", "нацизм", "кид", "хер", "еб", "тварь", "срака",
)

_STOP_RE = re.compile(
    "(?<![а-яёa-z])(" + "|".join(re.escape(w) for w in ROCKET_NAME_STOPLIST) + ")(?![а-яёa-z])",
    re.IGNORECASE,
)

MAX_VH_ROCKETS = 20


def normalize_rocket_name(name: str) -> str:
    return " ".join(str(name or "").split())


def is_rocket_name_stopped(name: str) -> bool:
    low = str(name or "").casefold().replace("ё", "е")
    return bool(_STOP_RE.search(low))


def validate_rocket_name_format(name: str) -> tuple[bool, str]:
    """Имя ракеты: длина 3–30, только буквы/цифры/дефис/пробел, без спецсимволов/эмодзи."""
    text = str(name or "").strip()
    if not (3 <= len(text) <= 30):
        return False, "Недопустимое название"
    if len(text) != len(normalize_rocket_name(text)):
        return False, "Недопустимое название"
    for ch in text:
        if ch.isascii() and not (ch.isalnum() or ch in "- "):
            return False, "Недопустимое название"
        if ord(ch) > 127 and not (ch.isalpha() or ch == "-" or ch == " "):
            return False, "Недопустимое название"
    return True, ""


def rocket_class_info(cls: str) -> dict[str, Any] | None:
    return ROCKET_CLASSES.get(str(cls or "").strip().lower())


def vh_stock_count(rockets: list[Any], country: dict[str, Any] | None = None) -> int:
    """Считаем ракеты very high (custom, не отменённые) + начальное r_vh."""
    count = 0
    for r in rockets or []:
        if isinstance(r, dict) and str(r.get("class") or "").lower() == "vh" and str(r.get("status") or "") in ("in_progress", "completed"):
            count += 1
    try:
        stock = int(float((country or {}).get("r_vh") or 0))
    except (TypeError, ValueError):
        stock = 0
    return count + max(0, stock)


def validate_create(tech_id: str, state: dict[str, Any], country: dict[str, Any] | None) -> tuple[bool, str]:
    """Валидация создания ракеты: требования выбранного класса tech."""
    ok, err = validate_start(tech_id, state, country)
    return ok, err


def new_rocket_record(tech_id: str, name: str, cls: str, secret: bool, known_to_all: bool,
                      now: dict[str, Any]) -> dict[str, Any]:
    info = rocket_class_info(cls)
    base = get_tech(info["tech_id"]) if info else None
    cost = int(base["cost"]) if base else 0
    hours = int(base["hours"]) if base else 0
    record = {
        "id": name.lower().replace(" ", "_")[:40],
        "name": str(name),
        "class": str(cls),
        "range": int(info["max_range"]) if info and info["max_range"] is not None else None,
        "warhead": int(info["max_warhead"]) if info else 0,
        "cost": cost,
        "hours": hours,
        "status": "in_progress",
        "secret": bool(secret),
        "known_to_all": bool(known_to_all),
        "started_at": now.get("now", now),
        "ends_at": now.get("ends_at", now),
        "upgrades": [],
    }
    return record


def upgrade_rocket(rocket: dict[str, Any], updates: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
    """Проверить и применить модернизацию (range?/warhead?/class?). Возвращает (ok, reason, record)."""
    out = dict(rocket)
    new_cls = updates.get("class") or out.get("class")
    new_range = updates.get("range")
    new_warhead = updates.get("warhead")
    if not new_cls:
        new_cls = str(out.get("class") or "")
    info = rocket_class_info(new_cls)
    if not info:
        return False, "Неверный класс ракеты", out
    cur_range = out.get("range")
    cur_warhead = out.get("warhead")
    max_range = info["max_range"]
    max_warhead = int(info["max_warhead"])
    # class не может быть пониже текущего
    ranks = ["small", "medium", "high", "vh"]
    cur_rank = ranks.index(str(out.get("class") or "small"))
    new_rank = ranks.index(new_cls)
    if new_rank < cur_rank:
        return False, "Нельзя понизить класс ракеты", out
    if new_range is not None:
        try:
            new_range = int(float(new_range))
        except (TypeError, ValueError):
            return False, "Неверное значение дальности", out
        if max_range is not None and new_range > max_range:
            return False, f"Дальность максимум {max_range} кв", out
        if cur_range is not None and new_range < int(cur_range):
            return False, "Дальность не может уменьшиться", out
        out["range"] = new_range
    if new_warhead is not None:
        try:
            new_warhead = int(float(new_warhead))
        except (TypeError, ValueError):
            return False, "Неверное значение БЧ", out
        if new_warhead > max_warhead:
            return False, f"Боевой вес максимум {max_warhead} кг", out
        if cur_warhead is not None and new_warhead < int(cur_warhead):
            return False, "Боевая часть не может уменьшиться", out
        out["warhead"] = new_warhead
    if "class" in updates and new_cls != out.get("class"):
        out["class"] = new_cls
        out["range"] = int(info["max_range"]) if max_range is not None else None
        out["warhead"] = max_warhead
    # стоимость/время по разнице уровней
    old_base = get_tech(ROCKET_CLASSES.get(str(rocket.get("class") or ""), {}).get("tech_id"))
    new_base = get_tech(info["tech_id"])
    if new_base is None:
        return False, "Не найден базовый техтология", out
    delta_cost = int(new_base["cost"]) - (int(old_base["cost"]) if old_base else 0)
    delta_hours = int(new_base["hours"]) - (int(old_base["hours"]) if old_base else 0)
    out["cost"] = int(out.get("cost") or 0) + max(0, delta_cost)
    out["hours"] = int(out.get("hours") or 0) + max(0, delta_hours)
    out.setdefault("upgrades", []).append({"at": out.get("updated_at") or out.get("started_at"), "class": new_cls})
    return True, "", out
