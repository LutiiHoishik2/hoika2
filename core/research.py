"""
core/research.py
Справочник исследований Warlord RP: уровни, требования, состояние research_json,
старт/отмена/завершение. Все формулы (стоимость, время, слоты, требования) — Python.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

log = logging.getLogger("warlord.research")

ROOT_DIR = Path(__file__).resolve().parent.parent
CATALOG_PATH = ROOT_DIR / "core" / "research_tree.json"
LEGACY_CATALOG_PATH = ROOT_DIR / "research_tree.json"

MAX_RESEARCH_SLOTS = 2

# Уровни из rules.txt [8] ИССЛЕДОВАНИЯ
RESEARCH_LEVELS: dict[str, dict[str, Any]] = {
    "superlight": {"name": "Сверхлёгкое", "hours": 6, "cost": 1000, "buildings": {}},
    "light": {"name": "Лёгкое", "hours": 12, "cost": 3000, "buildings": {}},
    "medium": {"name": "Среднее", "hours": 24, "cost": 7000, "buildings": {}},
    "heavy": {
        "name": "Тяжёлое", "hours": 48, "cost": 15000,
        "buildings": {"military_factory": 1},
    },
    "superheavy": {
        "name": "Сверхтяжёлое", "hours": 72, "cost": 30000,
        "buildings": {"research_center": 1},
    },
    "special": {
        "name": "Особое", "hours": 96, "cost": 45000,
        "buildings": {"research_center": 1, "military_factory": 1},
    },
    "strategic": {
        "name": "Стратегическое", "hours": 120, "cost": 60000,
        "buildings": {"research_center": 2, "military_factory": 1},
    },
}

BRANCHES: tuple[dict[str, Any], ...] = (
    {"id": "firearm", "name": "Стрелковое вооружение", "icon": "🔫", "secret": False},
    {"id": "armor", "name": "Броня и снаряжение", "icon": "🛡", "secret": False},
    {"id": "vehicles", "name": "Бронетехника и транспорт", "icon": "🚙", "secret": False},
    {"id": "drones", "name": "Дроны", "icon": "🛩", "secret": False},
    {"id": "missiles", "name": "Ракеты и топливо", "icon": "🚀", "secret": False},
    {"id": "pvo", "name": "ПВО и РЭБ", "icon": "📡", "secret": False},
    {"id": "navy", "name": "Флот", "icon": "⚓", "secret": False},
    {"id": "chem", "name": "Химические боеприпасы", "icon": "☣", "secret": False},
    {"id": "secret", "name": "Секретно: ОЯТ и токсины", "icon": "🔒", "secret": True},
)
_BRANCH_BY_ID: dict[str, dict[str, Any]] = {b["id"]: b for b in BRANCHES}
_LEVEL_BUILDING: dict[str, str | None] = {
    "superlight": None,
    "light": None,
    "medium": None,
    "heavy": "military_factory",
    "superheavy": "research_center",
    "special": "research_center+military_factory",
    "strategic": "research_center+military_factory",
}

# Запрещённое к исследованию (rules.txt [3], [8]).
# Короткие аббревиатуры ищем отдельными словами, основы — с начала слова,
# чтобы не ловить «комплексы» на «омп» и т.п.
FORBIDDEN_PATTERNS: tuple[str, ...] = (
    r"(?<![а-яёa-z])танк",
    r"(?<![а-яёa-z])(бмп|бмд|бтр|сау|рсзо|омп|рофло)(?![а-яёa-z])",
    r"гусеничн",
    r"(?<![а-яёa-z])самол[её]т",
    r"(?<![а-яёa-z])авиац",
    r"(?<![а-яёa-z])авианос",
    r"(?<![а-яёa-z])косм(ос|ич)",
    r"(?<![а-яёa-z])спутник",
    r"(?<![а-яёa-z])лазер",
    r"(?<![а-яёa-z])плазм",
    r"(?<![а-яёa-z])ядерн",
    r"боевы[ех]?\s+робот",
    r"массового\s+поражения",
    r"(?<![а-яёa-z])(линкор|крейсер|фрегат|эсминец)",
    r"(?<![а-яёa-z])подводн",
)
_FORBIDDEN_RE = re.compile("|".join(FORBIDDEN_PATTERNS), re.IGNORECASE)

_BUILDING_ALIASES: dict[str, tuple[str, ...]] = {
    "military_factory": (
        "military_factory", "военный завод", "военный_завод", "воензавод",
        "оружейный завод", "оборонный завод", "mil_factory",
    ),
    "research_center": (
        "research_center", "research centre", "research_centre",
        "исследовательский центр", "исследовательский_центр", "ниц",
    ),
}
_BUILDING_LABELS = {
    "military_factory": "военный завод",
    "research_center": "исследовательский центр",
}


# ---------------------------------------------------------------------------
# Справочник
# ---------------------------------------------------------------------------
def is_forbidden_text(text: str) -> bool:
    low = str(text or "").casefold().replace("ё", "е")
    return bool(_FORBIDDEN_RE.search(low))


@lru_cache(maxsize=1)
def get_catalog() -> dict[str, Any]:
    """Загрузить core/research_tree.json и нормализовать по уровням правил."""
    nodes: dict[str, dict[str, Any]] = {}
    order: dict[str, list[str]] = {b["id"]: [] for b in BRANCHES}
    catalog_path = CATALOG_PATH if CATALOG_PATH.exists() else LEGACY_CATALOG_PATH
    if not catalog_path.exists():
        log.warning("Справочник исследований не найден: %s", CATALOG_PATH)
        return {"branches": [dict(b) for b in BRANCHES], "nodes": nodes, "order": order}
    try:
        raw = json.loads(catalog_path.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        log.error("Ошибка чтения %s: %s", catalog_path, e)
        return {"branches": [dict(b) for b in BRANCHES], "nodes": nodes, "order": order}

    raw_nodes = raw.get("nodes") if isinstance(raw, dict) else raw
    if not isinstance(raw_nodes, list):
        raw_nodes = []
    for item in raw_nodes:
        if not isinstance(item, dict):
            continue
        tech_id = str(item.get("id") or "").strip()
        name = str(item.get("name") or "").strip()
        branch = str(item.get("branch") or "").strip()
        level = str(item.get("level") or "").strip()
        if not tech_id or not name or branch not in _BRANCH_BY_ID or level not in RESEARCH_LEVELS:
            log.warning("Пропущен некорректный узел исследований: %s", item.get("id"))
            continue
        lvl = RESEARCH_LEVELS[level]
        if is_forbidden_text(name + " " + str(item.get("description") or "") + " " + str(item.get("stats") or "")):
            log.warning("Запрещённый узел исследований исключён: %s", tech_id)
            continue
        requires_raw = item.get("requires") if isinstance(item.get("requires"), dict) else {}
        previous = [str(x) for x in (requires_raw.get("previous") or []) if str(x).strip()]
        buildings = dict(lvl.get("buildings") or {})
        extra_buildings = requires_raw.get("buildings")
        if isinstance(extra_buildings, dict):
            for k, v in extra_buildings.items():
                try:
                    buildings[str(k)] = max(int(buildings.get(str(k), 0)), int(v or 0))
                except (TypeError, ValueError):
                    continue
        extra_building = requires_raw.get("building")
        if not buildings and isinstance(extra_building, str) and extra_building.strip():
            for part in extra_building.split("+"):
                key = part.strip()
                if key in _BUILDING_ALIASES:
                    buildings[key] = max(int(buildings.get(key, 0)), 1)
        building_name = requires_raw.get("building")
        if not isinstance(building_name, str) or not building_name.strip():
            building_name = _LEVEL_BUILDING.get(level)
        stats = item.get("stats")
        if not isinstance(stats, list):
            stats = [str(stats)] if stats else []
        image = item.get("image")
        is_secret = bool(item.get("secret")) or branch == "secret"
        if is_secret and level not in ("special", "strategic"):
            log.warning("Секретность допустима только для special/strategic, узел исключён: %s", tech_id)
            continue
        allowed_raw = item.get("allowed_countries")
        allowed_countries = (
            [str(x).strip() for x in allowed_raw if str(x).strip()]
            if isinstance(allowed_raw, list) else []
        )
        raw_conditions = (
            requires_raw.get("conditions")
            if isinstance(requires_raw.get("conditions"), dict)
            else item.get("conditions")
        )
        conditions: dict[str, float] = {}
        if isinstance(raw_conditions, dict):
            for k, v in raw_conditions.items():
                try:
                    conditions[str(k)] = float(v)
                except (TypeError, ValueError):
                    continue
        node = {
            "id": tech_id,
            "name": name,
            "branch": branch,
            "branch_name": _BRANCH_BY_ID[branch]["name"],
            "level": level,
            "level_name": lvl["name"],
            "cost": int(lvl["cost"]),
            "hours": int(lvl["hours"]),
            "requires": {
                "building": building_name,
                "buildings": buildings,
                "previous": previous,
                "conditions": conditions,
            },
            "conditions": conditions,
            "effects": str(item.get("effects") or ""),
            "image": str(image) if image else None,
            "description": str(item.get("description") or ""),
            "stats": [str(s) for s in stats if s],
            "secret": is_secret,
            "allowed_countries": allowed_countries,
            "known_to_all": bool(item.get("known_to_all", False)),
        }
        nodes[tech_id] = node
        if tech_id not in order[branch]:
            order[branch].append(tech_id)
    return {"branches": [dict(b) for b in BRANCHES], "nodes": nodes, "order": order}


def get_branches() -> list[dict[str, str]]:
    return [dict(b) for b in BRANCHES]


# Алиасы/синонимы исследований → id узлов каталога
RESEARCH_ALIASES: dict[str, tuple[str, ...]] = {
    "оят": ("sec_oyat_r", "sec_oyat_d", "sec_oyat_499"),
    "о я т": ("sec_oyat_r", "sec_oyat_d", "sec_oyat_499"),
    "особо ядовитые токсины": ("sec_oyat_r", "sec_oyat_d", "sec_oyat_499"),
    "тх-999": ("sec_tx999",),
    "тх999": ("sec_tx999",),
    "tx-999": ("sec_tx999",),
    "tx999": ("sec_tx999",),
    "fpv": ("dr_fpv",),
    "fpv-дроны": ("dr_fpv",),
    "fpv дроны": ("dr_fpv",),
    "дроны-камикадзе": ("dr_fpv",),
    "дроны камикадзе": ("dr_fpv",),
    "ударные дроны": ("dr_strike",),
    "ракеты малой дальности": ("ms_short",),
    "ракета малой дальности": ("ms_short",),
    "малая ракета": ("ms_short",),
    "ракеты средней дальности": ("ms_medium",),
    "ракета средней дальности": ("ms_medium",),
    "средняя ракета": ("ms_medium",),
    "ракеты высокой дальности": ("ms_long",),
    "ракета высокой дальности": ("ms_long",),
    "высокая ракета": ("ms_long",),
    "ракеты очень высокой дальности": ("ms_vlong",),
    "ракета очень высокой дальности": ("ms_vlong",),
    "очень высокая ракета": ("ms_vlong",),
    # Block 8: алиасы новых узлов (текущие не удаляются)
    "улучшенные автоматы": ("fa_improved_rifle",),
    "улучшенные винтовки": ("fa_improved_rifle",),
    "улучшенное стрелковое оружие": ("fa_improved_rifle",),
    "голографический прицел": ("fa_holo_sight",),
    "голографические прицелы": ("fa_holo_sight",),
    "глушители": ("fa_silencer",),
    "глушитель": ("fa_silencer",),
    "рации": ("ar_radio", "ar_radio_field"),
    "базовые рации": ("ar_radio",),
    "полевые рации": ("ar_radio_field",),
    "усиленное оружие": ("fa_heavy_rifle",),
    "усиленные винтовки": ("fa_heavy_rifle",),
    "осколочные гранаты": ("fa_frag_grenade",),
    "снайперские комплексы": ("fa_sniper_complex",),
    "снайперский комплекс": ("fa_sniper_complex",),
    "пулемёты до 14.5": ("fa_hmg145",),
    "пулеметы до 14.5": ("fa_hmg145",),
    "птур": ("fa_atgm",),
    "птрк": ("fa_atgm", "fa_atgm_manpads"),
    "пзрк": ("fa_manpads", "fa_atgm_manpads"),
    "орудия до 105": ("fa_gun105",),
    "орудие до 105 мм": ("fa_gun105",),
    "разведдроны": ("dr_recon_long", "dr_recon"),
    "разведывательные дроны дальнего действия": ("dr_recon_long",),
    "тяжёлые fpv-дроны": ("dr_fpv_heavy",),
    "тяжелые fpv-дроны": ("dr_fpv_heavy",),
    "радары дальнего обнаружения": ("pv_radar_long",),
    "рлс дальнего обнаружения": ("pv_radar_long",),
}


def _normalize_research_query(value: Any) -> str:
    import re
    import unicodedata

    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower().replace("ё", "е")
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE).replace("_", " ")
    return " ".join(text.split())


def find_tech_by_alias(query: str) -> dict[str, Any] | None:
    """Найти узел исследований по id, названию или алиасу."""
    catalog = get_catalog()["nodes"]
    raw = str(query or "").strip()
    if not raw:
        return None
    if raw in catalog:
        return catalog[raw]
    q = _normalize_research_query(raw)
    if not q:
        return None
    for tid, tech in catalog.items():
        if _normalize_research_query(tech.get("name")) == q:
            return tech
    ids = RESEARCH_ALIASES.get(q)
    if not ids:
        # Устойчивое сопоставление: ключи алиасов в словаре могут содержать
        # ё/пунктуацию — сравниваем их нормализованные формы.
        for alias_key, alias_ids in RESEARCH_ALIASES.items():
            if _normalize_research_query(alias_key) == q:
                ids = alias_ids
                break
    if ids:
        for tid in ids:
            if tid in catalog:
                return catalog[tid]
    log.warning(
        "Исследование/алиас '%s' не найдено, known_entities=%s",
        raw,
        list(catalog.keys())[:15],
    )
    return None


def get_tech(tech_id: str) -> dict[str, Any] | None:
    return find_tech_by_alias(tech_id)


def branch_icon(branch: str) -> str:
    return _BRANCH_BY_ID.get(branch, {}).get("icon", "🔬")


# ---------------------------------------------------------------------------
# JSON и состояние research_json
# ---------------------------------------------------------------------------
def _parse_json(raw: Any, default: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    text = str(raw or "").strip()
    if not text:
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def _now_utc(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _parse_dt(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def normalize_state(raw: Any, now: datetime | None = None) -> dict[str, Any]:
    """Привести research_json (dict или старый список) к виду active/completed/..."""
    catalog = get_catalog()["nodes"]
    data = _parse_json(raw, {})
    state: dict[str, Any] = {
        "active": [], "completed": [], "legacy": [], "unlocked": [], "custom_rockets": [],
    }
    moment = _now_utc(now)

    def add_completed(tid: str) -> None:
        if tid and tid not in state["completed"]:
            state["completed"].append(tid)

    def add_active(item: dict[str, Any]) -> None:
        tid = str(item.get("tech_id") or "").strip()
        tech = catalog.get(tid)
        if not tech:
            state["legacy"].append(item)
            return
        if tid in state["completed"] or any(a["tech_id"] == tid for a in state["active"]):
            return
        started = _parse_dt(item.get("started_at")) or moment
        ends = _parse_dt(item.get("ends_at")) or (started + timedelta(hours=int(tech["hours"])))
        entry = {
            "tech_id": tid,
            "started_at": _iso(started),
            "ends_at": _iso(ends),
            "cost": int(item.get("cost") if item.get("cost") is not None else tech["cost"]),
            "hours": int(item.get("hours") if item.get("hours") is not None else tech["hours"]),
        }
        if item.get("message_id") is not None:
            entry["message_id"] = item.get("message_id")
        entry["published"] = bool(item.get("published", item.get("message_id") is not None))
        if item.get("topic_url"):
            entry["topic_url"] = str(item.get("topic_url"))
        if "secret" in item:
            entry["secret"] = bool(item.get("secret"))
        if "known_to_all" in item:
            entry["known_to_all"] = bool(item.get("known_to_all"))
        state["active"].append(entry)

    def add_rocket(item: Any) -> None:
        if not isinstance(item, dict):
            return
        rid = str(item.get("id") or "").strip()
        if not rid:
            return
        entry = dict(item)
        entry["id"] = rid
        entry["upgrades"] = list(entry.get("upgrades") or [])
        state["custom_rockets"].append(entry)

    if isinstance(data, dict):
        for item in data.get("active") or []:
            if isinstance(item, dict):
                add_active(item)
            elif isinstance(item, str) and item in catalog:
                add_active({"tech_id": item})
        for item in data.get("completed") or []:
            if isinstance(item, str):
                add_completed(item)
            elif isinstance(item, dict):
                add_completed(str(item.get("tech_id") or item.get("id") or ""))
        for item in data.get("legacy") or []:
            state["legacy"].append(item)
        for item in data.get("unlocked") or []:
            if isinstance(item, dict):
                state["unlocked"].append(item)
            elif isinstance(item, str):
                state["unlocked"].append({"tech_id": item})
        for item in data.get("custom_rockets") or []:
            add_rocket(item)
    elif isinstance(data, list):
        # Старый формат: список записей новостей/исследований
        for item in data:
            if isinstance(item, str):
                if item in catalog:
                    add_completed(item)
                elif item.strip():
                    state["legacy"].append(item)
            elif isinstance(item, dict):
                tid = str(item.get("tech_id") or "").strip()
                if tid in catalog:
                    status = str(item.get("status") or "").strip().lower()
                    if status in ("completed", "done", "изучено", "завершено") or (
                        "ended_at" in item and "started_at" not in item
                    ):
                        add_completed(tid)
                    else:
                        add_active(item)
                else:
                    state["legacy"].append(item)
    return state


def serialize_state(state: dict[str, Any]) -> str:
    out: dict[str, Any] = {
        "active": list(state.get("active") or []),
        "completed": list(state.get("completed") or []),
        "unlocked": list(state.get("unlocked") or []),
    }
    rockets = list(state.get("custom_rockets") or [])
    if rockets:
        out["custom_rockets"] = rockets
    legacy = list(state.get("legacy") or [])
    if legacy:
        out["legacy"] = legacy
    return json.dumps(out, ensure_ascii=False)


def active_slots_used(state: dict[str, Any]) -> int:
    """Занятые слоты: активные исследования + ракеты в процессе."""
    rockets = state.get("custom_rockets") or []
    rockets_in_progress = sum(
        1 for r in rockets
        if isinstance(r, dict) and str(r.get("status") or "") == "in_progress"
    )
    return len(state.get("active") or []) + rockets_in_progress


# ---------------------------------------------------------------------------
# Здания и требования
# ---------------------------------------------------------------------------
def _industry_list(country: dict[str, Any]) -> list[Any]:
    raw = _parse_json(country.get("industry_json"), [])
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for key in ("items", "buildings", "objects"):
            if isinstance(raw.get(key), list):
                return raw[key]
        out: list[Any] = []
        for k, v in raw.items():
            if isinstance(v, bool):
                continue
            if isinstance(v, (int, float)):
                out.append({"type": str(k), "count": int(v)})
            elif isinstance(v, dict):
                item = dict(v)
                item.setdefault("type", str(k))
                out.append(item)
            elif isinstance(v, list):
                for e in v:
                    if isinstance(e, dict):
                        item = dict(e)
                        item.setdefault("type", str(k))
                        out.append(item)
        return out
    return []


def count_buildings(country: dict[str, Any] | None) -> dict[str, int]:
    """Посчитать военные заводы и исследовательские центры по industry_json."""
    c = dict(country or {})
    counts = {"military_factory": 0, "research_center": 0}
    for entry in _industry_list(c):
        count = 1
        tokens: list[str] = []
        if isinstance(entry, str):
            tokens.append(entry)
        elif isinstance(entry, dict):
            try:
                count = max(1, int(entry.get("count") or 1))
            except (TypeError, ValueError):
                count = 1
            for key in ("type", "object", "key", "id", "tech_id", "name", "object_name", "title"):
                if entry.get(key) is not None:
                    tokens.append(str(entry.get(key)))
        else:
            continue
        low_tokens = [" ".join(t.casefold().replace("ё", "е").split()) for t in tokens if t]
        joined = " ".join(low_tokens)
        for bkey, aliases in _BUILDING_ALIASES.items():
            if any(alias in joined for alias in aliases):
                counts[bkey] += count
                break
    # Фолбэк по старой числовой колонке
    try:
        legacy_mil = int(float(c.get("num_military_factories") or 0))
    except (TypeError, ValueError):
        legacy_mil = 0
    counts["military_factory"] = max(counts["military_factory"], legacy_mil)
    return counts


def _name_key(name: Any) -> str:
    return " ".join(str(name or "").casefold().replace("ё", "е").split())


def is_country_allowed(tech: dict[str, Any], country: dict[str, Any] | str | None) -> bool:
    """Проверить allowed_countries узла (пустой список = разрешено всем)."""
    allowed = tech.get("allowed_countries") or []
    if not allowed:
        return True
    name = country.get("name") if isinstance(country, dict) else country
    key = _name_key(name)
    return bool(key) and any(_name_key(a) == key for a in allowed)


def secret_visible(
    tech: dict[str, Any],
    country: dict[str, Any] | str | None,
    include_secret: bool = False,
) -> bool:
    """Секретный узел виден админу (include_secret) или разрешённой стране (Паониция)."""
    if not tech.get("secret"):
        return True
    if include_secret:
        return True
    return is_country_allowed(tech, country)


def check_conditions(tech: dict[str, Any], country: dict[str, Any] | None) -> tuple[bool, str]:
    """Проверить особые условия старта (conditions узла)."""
    cond = tech.get("conditions")
    if not isinstance(cond, dict) or not cond:
        cond = (tech.get("requires") or {}).get("conditions") or {}
    if not isinstance(cond, dict) or not cond:
        return True, ""
    c = dict(country or {})

    def num(key: str, default: float = 0.0) -> float:
        try:
            value = c.get(key)
            return float(default if value is None else value)
        except (TypeError, ValueError):
            return default

    def fmt_limit(value: float) -> str:
        return str(int(value)) if float(value).is_integer() else f"{value:g}"

    problems: list[str] = []
    if cond.get("stability_min") is not None and num("stability", 70) < float(cond["stability_min"]):
        problems.append(f"Требуется стабильность ≥ {fmt_limit(float(cond['stability_min']))}")
    if cond.get("war_support_min") is not None and num("war_support", 50) < float(cond["war_support_min"]):
        problems.append(f"Требуется поддержка войны ≥ {fmt_limit(float(cond['war_support_min']))}")
    if cond.get("happiness_min") is not None and num("happiness", 50) < float(cond["happiness_min"]):
        problems.append(f"Требуется счастье ≥ {fmt_limit(float(cond['happiness_min']))}")
    if cond.get("support_gov_min") is not None and num("support_gov", 50) < float(cond["support_gov_min"]):
        problems.append(f"Требуется поддержка правительства ≥ {fmt_limit(float(cond['support_gov_min']))}")
    if cond.get("budget_multiplier") is not None:
        mult = float(cond["budget_multiplier"])
        need = float(tech.get("cost") or 0) * mult
        if num("budget", 0) < need:
            problems.append(
                f"Недостаточно средств: требуется не менее {int(need)} ВР (×{mult:g} от стоимости)"
            )
    if problems:
        return False, "; ".join(problems)
    return True, ""


def check_requirements(
    tech: dict[str, Any],
    state: dict[str, Any],
    country: dict[str, Any] | None,
) -> tuple[bool, str]:
    """Проверить здания, предыдущие исследования и условия. Возвращает (ok, причина)."""
    missing: list[str] = []
    completed = set(state.get("completed") or [])
    requires = tech.get("requires") or {}
    catalog = get_catalog()["nodes"]
    for prev_id in requires.get("previous") or []:
        if prev_id not in completed:
            prev_name = (catalog.get(prev_id) or {}).get("name") or prev_id
            missing.append(f"Требуется предыдущее исследование: {prev_name}")
    counts = count_buildings(country)
    buildings = requires.get("buildings") or {}
    for bkey, need in buildings.items():
        need_int = int(need or 0)
        if need_int <= 0:
            continue
        have = int(counts.get(bkey, 0))
        if have >= need_int:
            continue
        if bkey == "military_factory":
            if need_int <= 1:
                missing.append("Нужен военный завод")
            else:
                missing.append(f"Нужно военных заводов: {need_int}")
        elif bkey == "research_center":
            if need_int <= 1:
                missing.append("Нужен исследовательский центр")
            else:
                missing.append(f"Нужны {need_int} исследовательских центра")
        else:
            missing.append(f"Нужно здание: {bkey} ({need_int})")
    ok_cond, cond_reason = check_conditions(tech, country)
    if not ok_cond:
        missing.append(cond_reason)
    if missing:
        return False, "; ".join(missing)
    return True, ""


def requirements_text(tech: dict[str, Any]) -> list[str]:
    """Человекочитаемый список требований для карточки/модалки."""
    items: list[str] = []
    catalog = get_catalog()["nodes"]
    for key, need in (tech.get("requires") or {}).get("buildings", {}).items():
        label = _BUILDING_LABELS.get(key, key)
        items.append(f"{label.capitalize() if key == 'military_factory' else label.capitalize()}: {need} шт.")
    for prev_id in (tech.get("requires") or {}).get("previous", []):
        name = (catalog.get(prev_id) or {}).get("name") or prev_id
        items.append(f"Предыдущее исследование: {name}")
    cond = tech.get("conditions") or (tech.get("requires") or {}).get("conditions") or {}
    if isinstance(cond, dict):
        if cond.get("stability_min") is not None:
            items.append(f"Стабильность: ≥ {int(float(cond['stability_min']))}%")
        if cond.get("war_support_min") is not None:
            items.append(f"Поддержка войны: ≥ {int(float(cond['war_support_min']))}%")
        if cond.get("budget_multiplier") is not None:
            items.append(f"Бюджет: не менее ×{float(cond['budget_multiplier']):g} от стоимости")
    if tech.get("allowed_countries"):
        items.append("Доступно только: " + ", ".join(str(x) for x in tech.get("allowed_countries") or []))
    return items


# ---------------------------------------------------------------------------
# Старт / отмена / статусы
# ---------------------------------------------------------------------------
def get_active_item(state: dict[str, Any], tech_id: str) -> dict[str, Any] | None:
    for item in state.get("active") or []:
        if item.get("tech_id") == tech_id:
            return item
    return None


def validate_start(
    tech_id: str,
    state: dict[str, Any],
    country: dict[str, Any] | None,
    now: datetime | None = None,
    allow_secret: bool = False,
) -> tuple[bool, str]:
    """Проверить возможность старта исследования (без списания денег)."""
    tech = get_tech(tech_id)
    if not tech:
        return False, "Исследование не найдено"
    if tech.get("secret") and not (allow_secret or is_country_allowed(tech, country)):
        return False, "Исследование не найдено"
    if is_forbidden_text(tech.get("name", "") + " " + tech.get("description", "")):
        return False, "Запрещено исследовать"
    completed = set(state.get("completed") or [])
    if tech_id in completed:
        return False, "Уже исследовано"
    if get_active_item(state, tech_id):
        return False, "Уже в процессе"
    if active_slots_used(state) >= MAX_RESEARCH_SLOTS:
        return False, f"Лимит {MAX_RESEARCH_SLOTS} исследования"
    try:
        budget = float((country or {}).get("budget") or 0)
    except (TypeError, ValueError):
        budget = 0.0
    if budget < float(tech["cost"]):
        return False, "Недостаточно средств"
    ok, reason = check_requirements(tech, state, country)
    if not ok:
        return False, reason
    return True, ""


def make_active_item(tech: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    started = _now_utc(now)
    ends = started + timedelta(hours=int(tech["hours"]))
    return {
        "tech_id": tech["id"],
        "started_at": _iso(started),
        "ends_at": _iso(ends),
        "cost": int(tech["cost"]),
        "hours": int(tech["hours"]),
        "secret": bool(tech.get("secret")),
        "known_to_all": bool(tech.get("known_to_all", False)),
        "published": False,
    }


def add_active_item(state: dict[str, Any], tech: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    item = make_active_item(tech, now)
    state.setdefault("active", []).append(item)
    return item


def remove_active_item(state: dict[str, Any], tech_id: str) -> tuple[bool, str]:
    active = list(state.get("active") or [])
    remaining = [a for a in active if a.get("tech_id") != tech_id]
    if len(remaining) == len(active):
        return False, "Исследование не запущено"
    state["active"] = remaining
    return True, ""


def node_status(
    tech: dict[str, Any],
    state: dict[str, Any],
    country: dict[str, Any] | None,
    now: datetime | None = None,
) -> tuple[str, str, bool]:
    """Вернуть (status, reason, requirements_ok)."""
    tech_id = tech["id"]
    if tech_id in set(state.get("completed") or []):
        return "completed", "", True
    if get_active_item(state, tech_id):
        return "in_progress", "", True
    ok, reason = check_requirements(tech, state, country)
    if not ok:
        return "locked", reason, False
    return "available", "", True


# ---------------------------------------------------------------------------
# Дерево для API/фронта
# ---------------------------------------------------------------------------
def research_tree_for_country(
    country: dict[str, Any],
    now: datetime | None = None,
    include_secret: bool = False,
) -> dict[str, Any]:
    """Построить дерево исследований со статусом для конкретной страны.

    Секретные узлы видны админу (include_secret=True) и разрешённым странам
    (allowed_countries, например Паониция). Остальным скрыты.
    """
    moment = _now_utc(now)
    c = dict(country or {})
    state = normalize_state(c.get("research_json"), moment)
    catalog = get_catalog()
    nodes_by_id = catalog["nodes"]
    active_by_id = {a["tech_id"]: a for a in state["active"]}

    def visible(tech: dict[str, Any]) -> bool:
        return secret_visible(tech, c.get("name"), include_secret)

    def enrich(tech: dict[str, Any]) -> dict[str, Any]:
        status, reason, req_ok = node_status(tech, state, c, moment)
        out = dict(tech)
        out["status"] = status
        out["status_label"] = {
            "completed": "Изучено",
            "in_progress": "В процессе",
            "available": "Доступно",
            "locked": "Недоступно",
        }.get(status, status)
        out["requirements_ok"] = req_ok
        out["lock_reason"] = reason
        out["requirements_text"] = requirements_text(tech)
        out["icon"] = branch_icon(tech["branch"])
        out["secret"] = bool(tech.get("secret"))
        # Block 2: характеристики исследования из core/tech_specs.py
        try:
            from core.tech_specs import get_tech_spec, spec_lines

            out["specs"] = get_tech_spec(tech["id"], tech)
            slines = spec_lines(tech["id"], tech)
            out["spec_lines"] = slines
            base_stats = [str(s) for s in (out.get("stats") or []) if str(s).strip()]
            existing_stats = {s.casefold() for s in base_stats}
            for ln in slines:
                if ln.startswith("Описание:") or ln.startswith("Черновые"):
                    continue
                if ln.casefold() not in existing_stats:
                    base_stats.append(ln)
                    existing_stats.add(ln.casefold())
            out["stats"] = base_stats[:24]
        except Exception:  # noqa: BLE001
            out["specs"] = {}
            out["spec_lines"] = []
        active_item = active_by_id.get(tech["id"])
        if status == "in_progress" and active_item:
            ends = _parse_dt(active_item.get("ends_at"))
            started = _parse_dt(active_item.get("started_at"))
            remaining = max(0, int((ends - moment).total_seconds())) if ends else 0
            total = 0.0
            if ends and started:
                total = max(1.0, (ends - started).total_seconds())
            progress = 100.0 if total <= 0 else max(0.0, min(100.0, (1.0 - remaining / total) * 100.0))
            out["active"] = {
                **active_item,
                "remaining_seconds": remaining,
                "progress_percent": round(progress, 1),
            }
        return out

    branches_out: list[dict[str, Any]] = []
    completed_set = set(state.get("completed") or [])
    for branch in catalog["branches"]:
        ids = catalog["order"].get(branch["id"]) or []
        nodes = [
            enrich(nodes_by_id[i])
            for i in ids
            if i in nodes_by_id and visible(nodes_by_id[i])
        ]
        if branch.get("secret") and not nodes:
            continue
        branches_out.append({
            **branch,
            "secret": bool(branch.get("secret")),
            "nodes": nodes,
            "total": len(nodes),
            "completed_count": sum(1 for n in nodes if n["id"] in completed_set),
            "available_count": sum(1 for n in nodes if n["status"] == "available"),
        })
    active_out: list[dict[str, Any]] = []
    for a in state["active"]:
        tech = nodes_by_id.get(a["tech_id"]) or {}
        if tech and not visible(tech):
            continue
        active_out.append({**a, "name": tech.get("name", a["tech_id"])})
    completed_out = [
        tid for tid in state["completed"]
        if not (nodes_by_id.get(tid) or {}).get("secret")
        or visible(nodes_by_id.get(tid) or {})
    ]
    rockets_out: list[dict[str, Any]] = []
    for r in state.get("custom_rockets") or []:
        if not isinstance(r, dict):
            continue
        item = dict(r)
        if item.get("status") == "in_progress":
            ends = _parse_dt(item.get("ends_at"))
            started = _parse_dt(item.get("started_at"))
            remaining = max(0, int((ends - moment).total_seconds())) if ends else 0
            total = max(1.0, (ends - started).total_seconds()) if (ends and started) else 0.0
            progress = 100.0 if total <= 0 else max(0.0, min(100.0, (1.0 - remaining / total) * 100.0))
            item["remaining_seconds"] = remaining
            item["progress_percent"] = round(progress, 1)
        rockets_out.append(item)
    rockets_in_progress = sum(1 for r in rockets_out if r.get("status") == "in_progress")
    return {
        "country": c.get("name"),
        "budget": c.get("budget", 0),
        "slots": {
            "used": len(active_out) + rockets_in_progress,
            "max": MAX_RESEARCH_SLOTS,
        },
        "active": active_out,
        "completed": completed_out,
        "unlocked": state["unlocked"],
        "rockets": rockets_out,
        "branches": branches_out,
        "include_secret": bool(include_secret),
        "now": _iso(moment),
    }


# ---------------------------------------------------------------------------
# Завершение исследований (scheduler)
# ---------------------------------------------------------------------------
def complete_due_research(country_data: dict[str, Any], now: datetime | None = None) -> list[dict[str, Any]]:
    """Завершить активные исследования с истёкшим ends_at.

    Мутирует country_data['research_json'] и (для инфраструктуры) industry_json.
    Возвращает список завершённых исследований [{tech_id, name, branch, effects}].
    """
    if "research_json" not in country_data and "research_json" not in (country_data.keys() if hasattr(country_data, "keys") else ()):
        return []
    moment = _now_utc(now)
    state = normalize_state(country_data.get("research_json"), moment)
    if not state["active"] and not any(
        isinstance(r, dict) and r.get("status") == "in_progress"
        for r in (state.get("custom_rockets") or [])
    ):
        return []
    completed_now: list[dict[str, Any]] = []
    still_active: list[dict[str, Any]] = []
    for item in state["active"]:
        ends = _parse_dt(item.get("ends_at"))
        if ends is None or ends > moment:
            still_active.append(item)
            continue
        tech_id = str(item.get("tech_id") or "")
        tech = get_tech(tech_id)
        if not tech:
            continue
        if tech_id not in state["completed"]:
            state["completed"].append(tech_id)
        if not any(u.get("tech_id") == tech_id for u in state["unlocked"]):
            state["unlocked"].append({
                "tech_id": tech_id,
                "name": tech["name"],
                "branch": tech["branch"],
                "applied_at": _iso(moment),
                "effects": tech.get("effects") or "",
                "cost": int(item.get("cost") if item.get("cost") is not None else tech["cost"]),
                "hours": int(item.get("hours") if item.get("hours") is not None else tech["hours"]),
                "secret": bool(tech.get("secret")),
            })
        completed_now.append({
            "kind": "research",
            "tech_id": tech_id,
            "name": tech["name"],
            "branch": tech["branch"],
            "branch_name": tech.get("branch_name", ""),
            "level": tech.get("level", ""),
            "level_name": tech.get("level_name", ""),
            "effects": tech.get("effects") or "",
            "description": tech.get("description", ""),
            "stats": list(tech.get("stats") or []),
            "secret": bool(tech.get("secret")),
            "known_to_all": bool(item.get("known_to_all", tech.get("known_to_all", False))),
            "message_id": item.get("message_id"),
            "published": bool(item.get("published", item.get("message_id") is not None)),
            "topic_url": item.get("topic_url"),
        })
    # Именные ракеты (custom_rockets): in_progress с истёкшим ends_at → completed
    rocket_level_names = {"small": "Малая", "medium": "Средняя", "high": "Высокая", "vh": "Очень высокая"}
    for rocket in state.get("custom_rockets") or []:
        if not isinstance(rocket, dict) or rocket.get("status") != "in_progress":
            continue
        ends = _parse_dt(rocket.get("ends_at"))
        if ends is None or ends > moment:
            continue
        rocket["status"] = "completed"
        rocket["completed_at"] = _iso(moment)
        rid = str(rocket.get("id") or "")
        rcls = str(rocket.get("class") or "")
        if rid and not any(u.get("tech_id") == rid for u in state["unlocked"]):
            state["unlocked"].append({
                "tech_id": rid,
                "name": rocket.get("name") or rid,
                "branch": "missiles",
                "applied_at": _iso(moment),
                "effects": f"Именная ракета ({rocket_level_names.get(rcls, rcls)})",
                "cost": int(rocket.get("cost") or 0),
                "hours": int(rocket.get("hours") or 0),
                "secret": bool(rocket.get("secret")),
                "rocket": True,
            })
        completed_now.append({
            "kind": "rocket",
            "tech_id": rid,
            "name": rocket.get("name") or rid,
            "branch": "missiles",
            "branch_name": "Ракеты и топливо",
            "level": rcls,
            "level_name": rocket_level_names.get(rcls, rcls),
            "effects": "Именная ракета",
            "description": "",
            "stats": [
                f"Дальность: {rocket.get('range')}",
                f"Боевая часть: {rocket.get('warhead')}",
            ],
            "secret": bool(rocket.get("secret")),
            "known_to_all": bool(rocket.get("known_to_all", False)),
            "message_id": rocket.get("message_id"),
            "rocket": True,
        })
    if not completed_now:
        return []
    state["active"] = still_active
    country_data["research_json"] = serialize_state(state)
    return completed_now
