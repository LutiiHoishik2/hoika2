"""
core/population.py
Population formulas for WARLORD RP country statistics.
Strictly follows the approved formulas. No approximations.
"""

from __future__ import annotations

import json
import math
import random
import re
from typing import Any

from .military import clamp_army, mobilization_limit_percent


SETTLEMENT_CAPACITY: dict[str, int] = {
    "столица": 200,
    "город": 120,
    "пгт": 90,
    "посёлок": 70,
    "село": 50,
    "деревня": 30,
}
START_SETTLEMENTS: list[dict[str, str]] = [
    {"type": "столица", "name": "Столица"},
    {"type": "пгт", "name": "ПГТ 1"},
    {"type": "пгт", "name": "ПГТ 2"},
]
START_CAPACITY: int = 380


def parse_settlements(value: Any) -> list[Any]:
    """Нормализовать settlements_json (строка/список/объект) в список НП."""
    if value is None:
        return []
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return []
        try:
            value = json.loads(raw)
        except (TypeError, ValueError):
            return []
    if isinstance(value, dict):
        for key in ("objects", "settlements", "items"):
            if isinstance(value.get(key), list):
                return list(value[key])
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return []


def _settlement_kind(value: Any) -> str:
    if isinstance(value, dict):
        sources = [
            str(value.get("type") or value.get("kind") or "").strip().lower(),
            str(value.get("name") or "").strip().lower(),
        ]
    else:
        sources = [str(value or "").strip().lower()]
    for raw in sources:
        if not raw:
            continue
        if "столиц" in raw or raw in ("capital", "столица"):
            return "столица"
        if "пгт" in raw or ("посёл" in raw and "городск" in raw) or ("посел" in raw and "городск" in raw):
            return "пгт"
        if "деревн" in raw or raw in ("derevnya", "derevnia"):
            return "деревня"
        if "посёл" in raw or "посел" in raw or raw in ("poselok", "settlement"):
            return "посёлок"
        if "село" in raw or raw in ("selo", "village"):
            return "село"
        if "город" in raw or raw in ("city", "town", "мегаполис"):
            return "город"
    return ""


def settlement_capacity(value: Any) -> int:
    """Вместимость одного НП по правилам; неизвестный НП считаем посёлком (70)."""
    kind = _settlement_kind(value)
    return SETTLEMENT_CAPACITY.get(kind, SETTLEMENT_CAPACITY["посёлок"])


def calculate_capacity_from_settlements(value: Any) -> int:
    """Сумма вместимости НП; если НП нет — стартовый набор (столица + 2 ПГТ = 380)."""
    items = parse_settlements(value)
    if not items:
        return START_CAPACITY
    return sum(settlement_capacity(item) for item in items)


def start_settlements_json() -> str:
    return json.dumps(START_SETTLEMENTS, ensure_ascii=False)


def country_capacity(country: Any) -> int:
    """Block 4: вместимость страны = сумма НП по settlements_json.

    Пустой settlements_json → стартовый набор (столица + 2 ПГТ) = 380.
    Сохранённое population_capacity не используется (защита от устаревших 80/меньше).
    """
    if not isinstance(country, dict):
        return START_CAPACITY
    try:
        return int(calculate_capacity_from_settlements(country.get("settlements_json")) or START_CAPACITY)
    except Exception:  # noqa: BLE001
        return START_CAPACITY


_SETTLEMENT_TYPE_WORDS: tuple[tuple[str, str], ...] = (
    ("столиц", "столица"),
    ("пгт", "пгт"),
    ("город", "город"),
    ("посел", "посёлок"),
    ("посёл", "посёлок"),
    ("село", "село"),
    ("сел", "село"),
    ("дерев", "деревня"),
)


def _settlement_type_from_text(text: str) -> tuple[str, str]:
    """Вернуть (канонический тип, текст без слов типа)."""
    low = str(text or "").lower().replace("ё", "е")
    for prefix, canonical in _SETTLEMENT_TYPE_WORDS:
        if prefix in low:
            cleaned = re.sub(
                r"столиц\w*|пгт|пос[её]л\w*|город\w*|с[её]л\w*|дерев\w*",
                " ",
                str(text or ""),
                flags=re.IGNORECASE,
            )
            return canonical, cleaned
    return "посёлок", str(text or "")


def _detect_settlement_type(part: str) -> str | None:
    low = str(part or "").lower().replace("ё", "е")
    for prefix, canonical in _SETTLEMENT_TYPE_WORDS:
        if prefix in low:
            return canonical
    return None


def parse_settlements_text(text: str) -> list[dict[str, str]]:
    """Распарсить человекочитаемый список НП.

    Поддерживает: 'Столица: Москва; Город Тула', 'Москва (столица), Тула (город)',
    'деревня Малая; село Речное', 'Пгт: Север, Юг' (общий тип для списка имён),
    названия через запятую/новую строку. Без указания типа НП считается посёлком.
    """
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    raw = str(text or "").replace("ё", "е")

    def _add(stype: str, name: str) -> None:
        name = re.sub(r"^\s*\d+\s*[).\-–—]?\s*", "", name)
        name = name.strip(" \t:–—-.,()")
        name = re.sub(r"\s+", " ", name)
        if len(name) < 2 or len(name) > 60:
            return
        if not re.search(r"[A-Za-zА-Яа-яЁё]", name):
            return
        # Если в имени осталось типовое слово в начале — убрать его
        name = re.sub(
            r"^(?:столиц\w*|пгт|пос[её]л\w*|город\w*|с[её]л\w*|дерев\w*)\s*[:\-–—]?\s*",
            "",
            name,
            flags=re.IGNORECASE,
        ).strip(" \t:–—-.,()")
        if len(name) < 2:
            return
        key = name.casefold()
        if key in seen:
            return
        seen.add(key)
        out.append({"type": stype or "посёлок", "name": name})

    type_word_re = re.compile(
        r"столиц\w*|пгт|пос[её]л\w*|город\w*|с[её]л\w*|дерев\w*",
        re.IGNORECASE,
    )
    for seg in re.split(r"[\n;；]+", raw):
        # Тип, который наследуют следующие имена через запятую (только префиксный формат «Пгт: А, Б»)
        inherit_type: str | None = None
        for part in re.split(r"[,，]", str(seg or "")):
            p = part.strip()
            if not p:
                continue
            tm = type_word_re.search(p)
            detected = _detect_settlement_type(p)
            # Постфиксная пометка («Имя (столица)», «Имя — город»): тип относится только к этому НП
            postfix = bool(tm and tm.start() > 3)
            if detected and not postfix:
                inherit_type = detected
            stype = detected or inherit_type or "посёлок"
            name = p
            # «Имя (тип)» / «Имя — тип»: берём часть до скобки/тире с типом
            m = re.match(
                r"^(.*?)\s*[(–—-]\s*(?:столиц\w*|пгт|пос[её]л\w*|город\w*|с[её]л\w*|дерев\w*)\s*\)?\s*$",
                p,
                re.IGNORECASE,
            )
            if m and m.group(1).strip():
                name = m.group(1)
            else:
                # Убрать типовые слова из начала/середины
                name = type_word_re.sub(" ", name)
            _add(stype, name)
            if postfix:
                inherit_type = None
    return out


def parse_settlements_input(value: Any) -> list[dict[str, Any]]:
    """Толерантный разбор поля settlements_json: список, JSON-обёртка или текст."""
    if value is None:
        return []
    if isinstance(value, list):
        return parse_settlements(value)
    if isinstance(value, dict):
        for key in ("settlements", "items", "data", "list", "nodes"):
            inner = value.get(key)
            if isinstance(inner, list):
                return parse_settlements(inner)
        # {name: type} или {name: {...}}
        items: list[Any] = []
        for k, v in value.items():
            if isinstance(v, dict):
                item = dict(v)
                item.setdefault("name", k)
                items.append(item)
            else:
                items.append({"name": k, "type": str(v or "посёлок")})
        return parse_settlements(items)
    text = str(value).strip()
    if not text:
        return []
    if text[0] in "[{":
        try:
            obj = json.loads(text)
        except (TypeError, ValueError):
            obj = None
        if isinstance(obj, list):
            return parse_settlements(obj)
        if isinstance(obj, dict):
            return parse_settlements_input(obj)
    return parse_settlements_text(text)


def calculate_delta_pop(
    act: int,
    life_level_delta: int,
    mood: int,
    event_pop: int,
) -> int:
    """
    Delta_Pop = Act (-2..+3) + LS (-2..+3) + Mood (-3..+2) + Ev (-3..+2).
    Hard limit: max(-10, min(10, Delta_Pop)).
    """
    delta_pop = act + life_level_delta + mood + event_pop
    return max(-10, min(10, delta_pop))


ACTIVE_COUNTRY_STATUS = "active"


def _clamp_int(value: Any, low: int, high: int) -> int:
    try:
        num = int(round(float(value)))
    except (TypeError, ValueError):
        num = 0
    return max(low, min(high, num))


def is_population_active(data: dict[str, Any]) -> bool:
    """Рост населения идёт только у активных стран; inactive/afk — заморозка."""
    status = str(data.get("status") or ACTIVE_COUNTRY_STATUS).strip().lower()
    return status == ACTIVE_COUNTRY_STATUS


def population_growth_components(data: dict[str, Any]) -> dict[str, int]:
    """Компоненты Delta_Pop из имеющихся показателей страны.

    Act (-2..+3): активность (active = +1, иначе 0);
    LS (-2..+3): дельта уровня жизни по стабильности;
    Mood (-3..+2): настроение по счастью/поддержке правительства;
    Ev (-3..+2): эффект события (поле event_pop, по умолчанию 0).
    """
    act = 1 if is_population_active(data) else 0

    stability = float(data.get("stability", 70) or 0)
    if stability >= 80:
        life_level_delta = 2
    elif stability >= 60:
        life_level_delta = 1
    elif stability >= 40:
        life_level_delta = 0
    elif stability >= 25:
        life_level_delta = -1
    else:
        life_level_delta = -2

    happiness = float(data.get("happiness", data.get("support_gov", 50)) or 0)
    if happiness >= 80:
        mood = 2
    elif happiness >= 60:
        mood = 1
    elif happiness >= 40:
        mood = 0
    elif happiness >= 20:
        mood = -1
    else:
        mood = -2

    return {
        "act": _clamp_int(act, -2, 3),
        "life_level_delta": _clamp_int(life_level_delta, -2, 3),
        "mood": _clamp_int(mood, -3, 2),
        "event_pop": _clamp_int(data.get("event_pop", 0), -3, 2),
    }


def apply_population_tick(
    data: dict[str, Any],
    act: int = 0,
    life_level_delta: int = 0,
    mood: int = 0,
    event_pop: int = 0,
    cap_total: int | None = None,
) -> dict[str, Any]:
    """
    Apply one population tick (1 of 12 per day) to country data.
    Delta_Pop = clamp(Act+LS+Mood+Ev, -10..+10); при Delta_Pop == 0 и свободной
    вместимости — минимум +1. Накопитель: pop_accumulator += Delta_Pop / 12,
    при >= 1 — population += 1. Для inactive/afk — заморозка (Delta_Pop = 0).
    """
    data["delta_pop"] = 0
    if not is_population_active(data):
        return data

    population = max(0, int(data.get("population", 0) or 0))
    if cap_total is None:
        cap_total = max(300, population * 3)
    delta_pop = calculate_delta_pop(act, life_level_delta, mood, event_pop)

    free_capacity = cap_total <= 0 or population < cap_total
    if not free_capacity:
        # Вместимость исчерпана: рост не положительный
        delta_pop = min(0, delta_pop)
    elif delta_pop == 0:
        # Свободная вместимость есть — минимальный прирост +1
        delta_pop = 1

    data["delta_pop"] = delta_pop
    eps = 1e-9
    pop_accumulator = float(data.get("pop_accumulator", 0.0) or 0.0) + delta_pop / 12.0

    whole = 0
    if pop_accumulator >= 1.0 - eps:
        whole = int(pop_accumulator + eps)
        pop_accumulator = max(0.0, pop_accumulator - whole)
    elif pop_accumulator <= -1.0 + eps:
        whole = -int(-pop_accumulator + eps)
        pop_accumulator = min(0.0, pop_accumulator - whole)
    if abs(pop_accumulator) < eps:
        pop_accumulator = 0.0
    if whole != 0:
        new_population = max(0, population + whole)
        if whole > 0 and cap_total > 0:
            new_population = min(new_population, cap_total)
        data["population"] = new_population

    data["pop_accumulator"] = pop_accumulator
    return data


def apply_mobilization(
    data: dict[str, Any],
    request: int,
    support_war: int,
    support_gov: int,
) -> dict[str, Any]:
    """
    Max percent: PV/PP >= 80 -> 40%, >=60 -> 30%, >=40 -> 20%, >=20 -> 10%, else 0%.
    MaxMob = floor(population * Percent_mob).
    N = min(request, MaxMob, population - soldiers - 1).
    population -= N, soldiers += N. После расчёта действует clamp_army.
    """
    percent_mob = mobilization_limit_percent(support_war, support_gov)
    population = max(0, int(data.get("population", 0) or 0))
    soldiers = max(0, int(data.get("soldiers", data.get("army_infantry", 0)) or 0))
    max_mob = math.floor(population * percent_mob)
    free_for_mob = max(0, population - soldiers - 1)
    n = max(0, min(int(request or 0), max_mob, free_for_mob))

    data["population"] = population - n
    data["soldiers"] = soldiers + n
    data = clamp_army(data, support_war, support_gov)
    data["army_infantry"] = data["soldiers"]

    return data


def apply_cataclysm(
    data: dict[str, Any],
    quarantine_played: bool = False,
) -> dict[str, Any]:
    """
    Loss = floor(population * random(0.03, 0.10)).
    If quarantine played: Loss = floor(Loss / 2).
    """
    loss = math.floor(data.get("population", 0) * random.uniform(0.03, 0.10))
    if quarantine_played:
        loss = math.floor(loss / 2)
    data["population"] = max(0, data.get("population", 0) - loss)
    return data


def calculate_capacity(
    capital: int = 1,
    pgt: int = 0,
    cities: int = 0,
    villages: int = 0,
    selo: int = 0,
    poselok: int = 0,
) -> int:
    """
    Cap_total = 200 (capital) + PGT*90 + Cities*120 + Villages*30 + Selo*50 + Poselok*70.
    """
    return (
        capital * 200
        + pgt * 90
        + cities * 120
        + villages * 30
        + selo * 50
        + poselok * 70
    )
