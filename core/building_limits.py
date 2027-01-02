"""
core/building_limits.py
Покупка построек в населённых пунктах с лимитами (блок 10).

- Лимиты по типу населённого пункта — таблица из ТЗ (draft=true, владелец проекта
  утверждает/правит через админку; правки пишутся в admin_building_limits).
- Цены, сроки и эффекты — только из правил [7] (один словарь Python).
- Хранение — в industry_json (ключ settlement_buildings), схема countries не меняется.
- Стартовые объекты (2 фабрики + 1 военный завод и др.) миграцией привязываются
  к столице; при превышении лимита не удаляются, пункт считается заполненным.
- Деньги списываются сразу; стройка идёт по таймеру; завершение — в scheduler.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from bot.config import DATABASE_PATH

DRAFT = True

# Порядок колонок таблицы ТЗ: Деревня, Село, Посёлок, ПГТ, Город, Столица
SETTLEMENT_TYPES: tuple[str, ...] = (
    "village", "selo", "poselok", "pgt", "city", "capital",
)
SETTLEMENT_TYPE_LABELS: dict[str, str] = {
    "village": "Деревня",
    "selo": "Село",
    "poselok": "Посёлок",
    "pgt": "ПГТ",
    "city": "Город",
    "capital": "Столица",
}

# Лимиты: building_type -> [Деревня, Село, Посёлок, ПГТ, Город, Столица]
LIMITS_DRAFT: dict[str, list[int]] = {
    "factory": [0, 1, 1, 2, 3, 4],
    "farm": [1, 1, 2, 2, 3, 3],
    "hospital": [0, 0, 1, 1, 2, 3],
    "school": [1, 1, 1, 2, 2, 3],
    "sport": [0, 0, 1, 1, 1, 2],
    "port": [0, 0, 1, 1, 1, 1],
    "military_factory": [0, 0, 0, 1, 1, 2],
    "supply_factory": [0, 0, 0, 0, 1, 1],
    "shipyard": [0, 0, 0, 0, 1, 1],
    "research_center": [0, 0, 0, 0, 1, 2],
    "radar_center": [0, 0, 0, 1, 1, 1],
    "military_base": [1, 1, 1, 2, 2, 3],
    "polygon": [0, 0, 0, 1, 1, 1],
    "bunker": [1, 1, 1, 1, 2, 2],
    "watchtower": [1, 1, 2, 2, 2, 3],
    "checkpoint": [1, 1, 1, 1, 2, 2],
}

# Каталог объектов: цена/срок/эффект из правил [7]
BUILDING_CATALOG: dict[str, dict[str, Any]] = {
    "factory": {
        "name": "Фабрика", "category": "civil", "price": 15000, "hours": 6,
        "effect": "Доход по таблице фабрик (база 1000 ВР за две стартовые, далее убывающая).",
        "income_field": "num_factories", "industry_key": "factory",
    },
    "farm": {
        "name": "Ферма", "category": "civil", "price": 10000, "hours": 8,
        "effect": "Кормит до 50 жителей.",
    },
    "hospital": {
        "name": "Больница", "category": "social", "price": 5000, "hours": 6,
        "effect": "+5% стабильности, снижает потери от болезней.",
    },
    "school": {
        "name": "Школа/детсад", "category": "social", "price": 5000, "hours": 6,
        "effect": "+5% дохода фабрик/портов (макс +15%), +5% стабильности.",
        "income_field": "num_schools", "industry_key": "school",
    },
    "sport": {
        "name": "Спорткомплекс", "category": "social", "price": 5000, "hours": 6,
        "effect": "+5% стабильности.",
    },
    "port": {
        "name": "Порт", "category": "civil", "price": 35000, "hours": 12,
        "effect": "+300 ВР/день, +1 торговый договор. Только у воды.",
        "water_required": True, "income_field": "num_ports", "industry_key": "port",
    },
    "military_factory": {
        "name": "Военный завод", "category": "military", "price": 25000, "hours": 8,
        "effect": "Производство техники, миномётов, оружия и ракет.",
        "income_field": "num_military_factories", "industry_key": "military_factory",
    },
    "supply_factory": {
        "name": "Завод снабжения", "category": "military", "price": 25000, "hours": 8,
        "effect": "Производство униформы, аптечек и радиостанций.",
    },
    "shipyard": {
        "name": "Верфь", "category": "military", "price": 45000, "hours": 16,
        "effect": "Строительство кораблей, катеров и лодок. Только у воды.",
        "water_required": True,
    },
    "research_center": {
        "name": "Исследовательский центр", "category": "special", "price": 40000, "hours": 48,
        "effect": "Открывает сверхтяжёлый/особый/стратегический уровни исследований.",
    },
    "radar_center": {
        "name": "Радарный центр", "category": "military", "price": 15000, "hours": 15,
        "effect": "Радиолокационное обнаружение и поддержка ПВО.",
    },
    "military_base": {
        "name": "Военная база", "category": "military", "price": 12000, "hours": 24,
        "effect": "Размещение до 15 солдат.",
    },
    "polygon": {
        "name": "Полигон", "category": "military", "price": 8000, "hours": 10,
        "effect": "Подготовка до 35 солдат.",
    },
    "bunker": {
        "name": "Бункер", "category": "military", "price": 15000, "hours": 48,
        "effect": "Защита руководства и личного состава.",
    },
    "watchtower": {
        "name": "Сторожевая вышка", "category": "military", "price": 5000, "hours": 4,
        "effect": "Наблюдение и раннее оповещение.",
    },
    "checkpoint": {
        "name": "КПП", "category": "military", "price": 3000, "hours": 2,
        "effect": "Контроль перемещений и охрана периметра.",
    },
}

# Глобальный лимит механики №7: не больше 3 зданий одновременно в стройке
MAX_CONCURRENT_BUILDINGS = 3
# Механика №7: не больше 2 НП/дорог одновременно
MAX_CONCURRENT_SETTLEMENTS = 2

# Строительство самих населённых пунктов и трасс (правила [7])
SETTLEMENT_CATALOG: dict[str, dict[str, Any]] = {
    "village": {"name": "Деревня", "price": 5000, "hours": 8, "capacity": 30, "is_road": False},
    "selo": {"name": "Село", "price": 10000, "hours": 12, "capacity": 50, "is_road": False},
    "poselok": {"name": "Посёлок", "price": 15000, "hours": 16, "capacity": 70, "is_road": False},
    "pgt": {"name": "ПГТ", "price": 20000, "hours": 24, "capacity": 90, "is_road": False},
    "city": {"name": "Город", "price": 24500, "hours": 30, "capacity": 120, "is_road": False},
    "road": {"name": "Трасса", "price": 1000, "hours": 6, "capacity": 0, "is_road": True},
}
# Какой type записывать в settlements_json (русские типы понимает core.population)
SETTLEMENT_STORAGE_TYPES: dict[str, str] = {
    "village": "деревня",
    "selo": "село",
    "poselok": "посёлок",
    "pgt": "пгт",
    "city": "город",
    "capital": "столица",
    "road": "трасса",
}

# Стартовые объекты из create_country / START_INDUSTRY_JSON
LEGACY_INDUSTRY_KEYS = ("factory", "military_factory", "port", "school", "hospital")


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime | None = None) -> str:
    return (dt or _now()).isoformat(timespec="seconds")


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def normalize_settlement_type(value: Any) -> str:
    raw = str(value or "").strip().lower().replace("ё", "е")
    if raw in SETTLEMENT_TYPES:
        return raw
    if "столиц" in raw or raw in ("capital",):
        return "capital"
    if "пгт" in raw or "пгт" in raw or ("посел" in raw and "городск" in raw):
        return "pgt"
    if "город" in raw or raw in ("city", "town"):
        return "city"
    if "деревн" in raw or raw in ("village", "derevnya"):
        return "village"
    if "сел" in raw or raw in ("selo",):
        return "selo"
    if "посел" in raw or raw in ("poselok", "settlement"):
        return "poselok"
    return "poselok"


def parse_settlements(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, list):
        raw = value
    else:
        try:
            parsed = json.loads(str(value))
            raw = parsed if isinstance(parsed, list) else []
        except (TypeError, ValueError):
            raw = []
    out: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, str):
            out.append({"name": item, "type": "посёлок"})
        elif isinstance(item, dict):
            out.append(dict(item))
    return out


def _load_industry(country: dict[str, Any]) -> dict[str, Any]:
    raw = country.get("industry_json")
    if isinstance(raw, dict):
        data = dict(raw)
    else:
        try:
            data = json.loads(str(raw or "{}"))
            if not isinstance(data, dict):
                data = {}
        except (TypeError, ValueError):
            data = {}
    data.setdefault("settlement_buildings", {})
    if not isinstance(data["settlement_buildings"], dict):
        data["settlement_buildings"] = {}
    return data


def _save_industry_to_db(country_name: str, industry: dict[str, Any]) -> None:
    conn = _connect()
    try:
        conn.execute(
            "UPDATE countries SET industry_json = ?, updated_at = ? WHERE name = ?",
            (json.dumps(industry, ensure_ascii=False), _iso(), country_name),
        )
        conn.commit()
    finally:
        conn.close()


def get_settlements_with_types(country: dict[str, Any]) -> list[dict[str, Any]]:
    """НП страны с нормализованным типом; если список пуст — стартовый набор."""
    items = parse_settlements(country.get("settlements_json"))
    if not items:
        from core.population import START_SETTLEMENTS

        items = [dict(x) for x in START_SETTLEMENTS]
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        name = str(item.get("name") or item.get("title") or f"НП {idx + 1}").strip()
        stype = normalize_settlement_type(item.get("type") or item.get("kind"))
        out.append({
            "name": name,
            "type": stype,
            "type_label": SETTLEMENT_TYPE_LABELS.get(stype, stype),
            "waterfront": bool(item.get("waterfront") or item.get("at_water") or False),
        })
    # Столица всегда первая/с именем Столица
    return out


def ensure_settlement_buildings(country: dict[str, Any], persist: bool = True) -> dict[str, Any]:
    """Миграция: привязать стартовые/существующие объекты к столице.

    Возвращает industry dict с ключом settlement_buildings.
    """
    industry = _load_industry(country)
    sb = industry["settlement_buildings"]
    settlements = get_settlements_with_types(country)
    capital = next((s for s in settlements if s["type"] == "capital"), settlements[0] if settlements else None)
    capital_name = capital["name"] if capital else "Столица"
    if capital_name not in sb:
        sb[capital_name] = {
            "settlement_type": "capital",
            "buildings": [],
        }
    # Переносим legacy числовые ключи в столицу (один раз)
    migrated = bool(industry.get("_settlements_migrated"))
    if not migrated:
        cap_entry = sb[capital_name]
        existing_types = {b.get("type") for b in cap_entry.get("buildings", []) if isinstance(b, dict)}
        for key in LEGACY_INDUSTRY_KEYS:
            try:
                count = int(float(industry.get(key) or 0))
            except (TypeError, ValueError):
                count = 0
            if key not in BUILDING_CATALOG or count <= 0:
                continue
            for _ in range(count):
                if key in existing_types:
                    # не дублируем, если уже есть объект такого типа из новой схемы
                    existing_types.discard(key)
                    continue
                cap_entry.setdefault("buildings", []).append({
                    "uid": uuid.uuid4().hex[:12],
                    "type": key,
                    "status": "built",
                    "price": int(BUILDING_CATALOG[key]["price"]),
                    "started_at": None,
                    "ends_at": None,
                    "built_at": _iso(),
                    "legacy": True,
                })
        industry["_settlements_migrated"] = True
        if persist and country.get("name"):
            try:
                _save_industry_to_db(str(country["name"]), industry)
            except Exception:  # noqa: BLE001
                pass
    return industry


def get_limits_overrides() -> dict[tuple[str, str], int]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT settlement_type, building_type, limit_value FROM admin_building_limits"
        ).fetchall()
        return {(r["settlement_type"], r["building_type"]): int(r["limit_value"]) for r in rows}
    except sqlite3.OperationalError:
        return {}
    finally:
        conn.close()


def get_limit(settlement_type: str, building_type: str, overrides: dict | None = None) -> int:
    stype = normalize_settlement_type(settlement_type)
    if overrides is None:
        overrides = get_limits_overrides()
    if (stype, building_type) in overrides:
        return int(overrides[(stype, building_type)])
    row = LIMITS_DRAFT.get(building_type)
    if not row:
        return 0
    try:
        return int(row[SETTLEMENT_TYPES.index(stype)])
    except (ValueError, IndexError):
        return 0


def set_limit_override(settlement_type: str, building_type: str, value: int, admin_id: Any) -> None:
    stype = normalize_settlement_type(settlement_type)
    conn = _connect()
    try:
        conn.execute(
            """INSERT INTO admin_building_limits
               (settlement_type, building_type, limit_value, updated_by, updated_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(settlement_type, building_type) DO UPDATE SET
                 limit_value=excluded.limit_value,
                 updated_by=excluded.updated_by,
                 updated_at=excluded.updated_at""",
            (stype, building_type, max(0, int(value)), admin_id, _iso()),
        )
        conn.commit()
    finally:
        conn.close()


def _settlement_entry(industry: dict[str, Any], settlement_name: str, stype: str) -> dict[str, Any]:
    sb = industry["settlement_buildings"]
    if settlement_name not in sb or not isinstance(sb[settlement_name], dict):
        sb[settlement_name] = {"settlement_type": stype, "buildings": []}
    entry = sb[settlement_name]
    entry.setdefault("settlement_type", stype)
    entry.setdefault("buildings", [])
    return entry


def _count_buildings(entry: dict[str, Any], building_type: str) -> tuple[int, int]:
    """Вернуть (построено, строится) по типу в пункте."""
    built = 0
    building = 0
    for b in entry.get("buildings", []):
        if not isinstance(b, dict) or b.get("type") != building_type:
            continue
        if b.get("status") == "building":
            building += 1
        else:
            built += 1
    return built, building


def active_construction_count(industry: dict[str, Any]) -> int:
    total = 0
    for entry in industry.get("settlement_buildings", {}).values():
        if not isinstance(entry, dict):
            continue
        for b in entry.get("buildings", []):
            if isinstance(b, dict) and b.get("status") == "building":
                total += 1
    return total


def building_slots_view(country: dict[str, Any]) -> list[dict[str, Any]]:
    """Слоты по каждому НП и типу здания для интерфейса."""
    industry = ensure_settlement_buildings(country, persist=False)
    overrides = get_limits_overrides()
    settlements = get_settlements_with_types(country)
    sb = industry.get("settlement_buildings", {})
    out: list[dict[str, Any]] = []
    for s in settlements:
        entry = sb.get(s["name"]) if isinstance(sb.get(s["name"]), dict) else {
            "settlement_type": s["type"], "buildings": [],
        }
        buildings = []
        for b in entry.get("buildings", []):
            if isinstance(b, dict):
                buildings.append(dict(b))
        slots: list[dict[str, Any]] = []
        for btype, catalog in BUILDING_CATALOG.items():
            limit = get_limit(s["type"], btype, overrides)
            built, building = _count_buildings(entry, btype)
            used = built + building
            slots.append({
                "building_type": btype,
                "name": catalog["name"],
                "limit": limit,
                "built": built,
                "building": building,
                "used": used,
                "free": max(0, limit - used),
                "available": limit > 0 and used < limit,
                "price": catalog["price"],
                "hours": catalog["hours"],
                "effect": catalog["effect"],
                "water_required": bool(catalog.get("water_required")),
                "draft": DRAFT,
            })
        out.append({
            "name": s["name"],
            "type": s["type"],
            "type_label": s["type_label"],
            "waterfront": s["waterfront"],
            "buildings": buildings,
            "slots": slots,
        })
    return out


def purchase_building(
    country_name: str,
    settlement_name: str,
    building_type: str,
    *,
    admin_id: Any = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Купить/начать стройку. Списывает бюджет сразу, добавляет запись со статусом building."""
    if building_type not in BUILDING_CATALOG:
        return {"ok": False, "reason": "unknown_building", "message": "Неизвестный тип объекта"}
    catalog = BUILDING_CATALOG[building_type]
    moment = now or _now()
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM countries WHERE name = ?", (country_name,)
        ).fetchone()
        if not row:
            conn.rollback()
            return {"ok": False, "reason": "no_country", "message": "Страна не найдена"}
        country = dict(row)
        try:
            budget = float(country.get("budget") or 0)
        except (TypeError, ValueError):
            budget = 0.0
        price = int(catalog["price"])
        if budget <= 0:
            conn.rollback()
            return {"ok": False, "reason": "no_budget", "message": "Бюджет равен нулю — покупка недоступна"}
        if budget < price:
            conn.rollback()
            return {
                "ok": False, "reason": "not_enough_money",
                "message": f"Недостаточно средств: нужно {price} ВР, доступно {int(budget)} ВР",
            }

        # НП и его тип
        settlements = get_settlements_with_types(country)
        target = next(
            (s for s in settlements if s["name"].casefold() == str(settlement_name).strip().casefold()),
            None,
        )
        if target is None:
            conn.rollback()
            return {"ok": False, "reason": "no_settlement", "message": "Населённый пункт не найден"}
        stype = target["type"]

        industry = ensure_settlement_buildings(country, persist=False)
        entry = _settlement_entry(industry, target["name"], stype)

        # Лимит пункта (построенные + строящиеся)
        limit = get_limit(stype, building_type)
        built, building = _count_buildings(entry, building_type)
        used = built + building
        if limit <= 0:
            conn.rollback()
            return {
                "ok": False, "reason": "settlement_forbidden",
                "message": f"В {target['type_label'].lower()} «{target['name']}» нельзя построить {catalog['name'].lower()}",
            }
        if used >= limit:
            conn.rollback()
            return {
                "ok": False, "reason": "limit_full",
                "message": f"В {target['type_label'].lower()} «{target['name']}» уже {used}/{limit} {catalog['name'].lower()} (лимит занят, включая стройки)",
            }

        # Вода для порта/верфи
        if catalog.get("water_required") and not target.get("waterfront"):
            conn.rollback()
            return {
                "ok": False, "reason": "not_waterfront",
                "message": f"{catalog['name']} можно строить только у воды; отметьте пункт прибрежным (через админа)",
            }

        # Глобальный лимит одновременных строек
        active = active_construction_count(industry)
        if active >= MAX_CONCURRENT_BUILDINGS:
            conn.rollback()
            return {
                "ok": False, "reason": "global_limit",
                "message": f"Одновременно можно строить не более {MAX_CONCURRENT_BUILDINGS} зданий (сейчас {active})",
            }

        ends = moment + timedelta(hours=int(catalog["hours"]))
        record = {
            "uid": uuid.uuid4().hex[:12],
            "type": building_type,
            "name": catalog["name"],
            "status": "building",
            "price": price,
            "started_at": _iso(moment),
            "ends_at": _iso(ends),
            "built_at": None,
            "settlement": target["name"],
            "settlement_type": stype,
        }
        entry["buildings"].append(record)
        new_budget = budget - price
        if abs(new_budget - round(new_budget)) < 1e-9:
            new_budget = int(round(new_budget))
        industry_json = json.dumps(industry, ensure_ascii=False)
        conn.execute(
            "UPDATE countries SET budget = ?, industry_json = ?, updated_at = ? WHERE id = ?",
            (new_budget, industry_json, _iso(), row["id"]),
        )
        # changes_log reason=building_purchase
        try:
            conn.execute(
                """INSERT INTO changes_log
                   (country_name, content, event_type, field, old_value, new_value, reason, admin_id, created_at)
                   VALUES (?, ?, 'building_purchase', 'industry_json', ?, ?, 'building_purchase', ?, ?)""",
                (
                    country_name,
                    f"[building_purchase] {country_name}: {catalog['name']} в «{target['name']}» "
                    f"({target['type_label']}), цена {price} ВР, срок {catalog['hours']} ч, "
                    f"завершение {record['ends_at']}",
                    f"budget={int(budget)}",
                    f"budget={new_budget}; building={building_type}@{target['name']}",
                    admin_id,
                    _iso(),
                ),
            )
        except sqlite3.OperationalError:
            pass
        conn.commit()
        return {
            "ok": True,
            "message": f"{catalog['name']} куплена и строится в «{target['name']}»",
            "building": record,
            "budget": new_budget,
            "ends_at": record["ends_at"],
        }
    finally:
        conn.close()


def complete_due_buildings(country_data: dict[str, Any], now: datetime | None = None) -> list[dict[str, Any]]:
    """Завершить просроченные стройки в industry_json (вызывается из scheduler).

    Мутирует country_data['industry_json'] и счётчики num_* для экономических
    зданий. Возвращает список завершённых объектов.
    """
    moment = now or _now()
    industry = ensure_settlement_buildings(country_data, persist=False)
    completed: list[dict[str, Any]] = []
    changed = False
    for settlement_name, entry in industry.get("settlement_buildings", {}).items():
        if not isinstance(entry, dict):
            continue
        for b in entry.get("buildings", []):
            if not isinstance(b, dict) or b.get("status") != "building":
                continue
            ends = _parse_dt(b.get("ends_at"))
            if ends is None or ends > moment:
                continue
            b["status"] = "built"
            b["built_at"] = _iso(moment)
            b["settlement"] = b.get("settlement") or settlement_name
            catalog = BUILDING_CATALOG.get(b.get("type"), {})
            # Экономические эффекты через существующие счётчики
            field = catalog.get("income_field")
            if field:
                try:
                    country_data[field] = int(float(country_data.get(field) or 0)) + 1
                except (TypeError, ValueError):
                    country_data[field] = 1
            ikey = catalog.get("industry_key")
            if ikey:
                try:
                    industry[ikey] = int(float(industry.get(ikey) or 0)) + 1
                except (TypeError, ValueError):
                    industry[ikey] = 1
            completed.append({
                **b,
                "name": catalog.get("name", b.get("type")),
                "effect": catalog.get("effect", ""),
                "settlement_name": settlement_name,
            })
            changed = True
    if changed:
        country_data["industry_json"] = json.dumps(industry, ensure_ascii=False)
    return completed


def admin_settle_building(
    country_name: str,
    settlement_name: str,
    building_type: str,
    action: str,
    *,
    admin_id: Any = None,
) -> dict[str, Any]:
    """Ручная правка зданий пункта админом: add_built / remove / set_waterfront."""
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM countries WHERE name = ?", (country_name,)).fetchone()
        if not row:
            return {"ok": False, "message": "Страна не найдена"}
        country = dict(row)
        industry = ensure_settlement_buildings(country, persist=False)
        settlements = get_settlements_with_types(country)
        target = next(
            (s for s in settlements if s["name"].casefold() == str(settlement_name).strip().casefold()),
            None,
        )
        if target is None:
            return {"ok": False, "message": "Пункт не найден"}
        entry = _settlement_entry(industry, target["name"], target["type"])
        action = str(action or "").strip().lower()
        if action == "add_built":
            if building_type not in BUILDING_CATALOG:
                return {"ok": False, "message": "Неизвестный объект"}
            entry["buildings"].append({
                "uid": uuid.uuid4().hex[:12],
                "type": building_type,
                "name": BUILDING_CATALOG[building_type]["name"],
                "status": "built",
                "price": int(BUILDING_CATALOG[building_type]["price"]),
                "started_at": None,
                "ends_at": None,
                "built_at": _iso(),
                "admin_added": True,
            })
        elif action == "remove":
            before = len(entry["buildings"])
            entry["buildings"] = [
                b for b in entry["buildings"]
                if not (isinstance(b, dict) and b.get("type") == building_type)
            ]
            if len(entry["buildings"]) == before:
                return {"ok": False, "message": "Объект не найден в пункте"}
        elif action == "set_waterfront":
            # Флаг прибрежности храним в settlements_json
            try:
                sett = parse_settlements(country.get("settlements_json"))
                for s in sett:
                    if str(s.get("name") or "").casefold() == target["name"].casefold():
                        s["waterfront"] = bool(building_type in ("1", "true", "yes", "water"))
                conn.execute(
                    "UPDATE countries SET settlements_json = ? WHERE id = ?",
                    (json.dumps(sett, ensure_ascii=False), row["id"]),
                )
            except Exception:  # noqa: BLE001
                pass
        else:
            return {"ok": False, "message": f"Неизвестное действие {action}"}
        conn.execute(
            "UPDATE countries SET industry_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(industry, ensure_ascii=False), _iso(), row["id"]),
        )
        try:
            conn.execute(
                """INSERT INTO changes_log
                   (country_name, content, event_type, field, old_value, new_value, reason, admin_id, created_at)
                   VALUES (?, ?, 'admin_building_edit', 'industry_json', NULL, ?, 'admin_building_limit', ?, ?)""",
                (
                    country_name,
                    f"[admin_building_limit] admin_id={admin_id} {action} {building_type} @ {target['name']} ({country_name})",
                    f"{action}:{building_type}@{target['name']}",
                    admin_id,
                    _iso(),
                ),
            )
        except sqlite3.OperationalError:
            pass
        conn.commit()
        return {"ok": True, "message": "Изменения сохранены"}
    finally:
        conn.close()


# =====================================================================
# Строительство населённых пунктов и трасс (правила [7], блок 10)
# =====================================================================
def settlement_construction_view(country: dict[str, Any]) -> dict[str, Any]:
    """Текущие стройки НП/дорог и каталог для интерфейса."""
    industry = _load_industry(country)
    return {
        "catalog": SETTLEMENT_CATALOG,
        "settlement_construction": list(industry.get("settlement_construction") or []),
        "road_construction": list(industry.get("road_construction") or []),
        "roads": list(industry.get("roads") or []),
        "limit": MAX_CONCURRENT_SETTLEMENTS,
    }


def purchase_settlement(
    country_name: str,
    kind: str,
    name: str,
    *,
    admin_id: Any = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Начать строительство нового НП или трассы. Деньги списываются сразу."""
    kind = str(kind or "").strip().lower()
    if kind not in SETTLEMENT_CATALOG:
        return {"ok": False, "reason": "unknown_kind", "message": "Неизвестный тип населённого пункта"}
    catalog = SETTLEMENT_CATALOG[kind]
    is_road = bool(catalog.get("is_road"))
    name = str(name or "").strip()
    if is_road and not name:
        name = "Трасса"
    if not is_road and len(name) < 2:
        return {"ok": False, "reason": "name_required", "message": "Укажите название населённого пункта"}
    if len(name) > 60:
        return {"ok": False, "reason": "name_too_long", "message": "Название слишком длинное"}

    moment = now or _now()
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM countries WHERE name = ?", (country_name,)).fetchone()
        if not row:
            conn.rollback()
            return {"ok": False, "reason": "no_country", "message": "Страна не найдена"}
        country = dict(row)
        try:
            budget = float(country.get("budget") or 0)
        except (TypeError, ValueError):
            budget = 0.0
        price = int(catalog["price"])
        if budget <= 0:
            conn.rollback()
            return {"ok": False, "reason": "no_budget", "message": "Бюджет равен нулю — строительство недоступно"}
        if budget < price:
            conn.rollback()
            return {
                "ok": False, "reason": "not_enough_money",
                "message": f"Недостаточно средств: нужно {price} ВР, доступно {int(budget)} ВР",
            }

        industry = _load_industry(country)
        sc = industry.setdefault("settlement_construction", [])
        rc = industry.setdefault("road_construction", [])
        active = len([x for x in sc if isinstance(x, dict)]) + len([x for x in rc if isinstance(x, dict)])
        if active >= MAX_CONCURRENT_SETTLEMENTS:
            conn.rollback()
            return {
                "ok": False, "reason": "global_settlement_limit",
                "message": f"Одновременно можно строить не более {MAX_CONCURRENT_SETTLEMENTS} НП/дорог (сейчас {active})",
            }

        # Дубликат имени среди существующих и строящихся НП
        existing = get_settlements_with_types(country)
        taken = {s["name"].casefold() for s in existing}
        taken |= {str(x.get("name") or "").casefold() for x in sc if isinstance(x, dict)}
        if not is_road and name.casefold() in taken:
            conn.rollback()
            return {"ok": False, "reason": "duplicate_name", "message": f"Населённый пункт «{name}» уже существует или строится"}

        ends = moment + timedelta(hours=int(catalog["hours"]))
        record = {
            "uid": uuid.uuid4().hex[:12],
            "kind": kind,
            "name": name,
            "price": price,
            "started_at": _iso(moment),
            "ends_at": _iso(ends),
        }
        if is_road:
            rc.append(record)
        else:
            sc.append(record)

        new_budget = budget - price
        if abs(new_budget - round(new_budget)) < 1e-9:
            new_budget = int(round(new_budget))
        conn.execute(
            "UPDATE countries SET budget = ?, industry_json = ?, updated_at = ? WHERE id = ?",
            (new_budget, json.dumps(industry, ensure_ascii=False), _iso(), row["id"]),
        )
        try:
            conn.execute(
                """INSERT INTO changes_log
                   (country_name, content, event_type, field, old_value, new_value, reason, admin_id, created_at)
                   VALUES (?, ?, 'building_purchase', 'settlements_json', NULL, ?, 'building_purchase', ?, ?)""",
                (
                    country_name,
                    f"[building_purchase] {country_name}: {'трасса' if is_road else 'НП'} "
                    f"«{name}» ({catalog['name']}), цена {price} ВР, срок {catalog['hours']} ч, "
                    f"завершение {record['ends_at']}",
                    f"settlement:{kind}:{name}",
                    admin_id,
                    _iso(),
                ),
            )
        except sqlite3.OperationalError:
            pass
        conn.commit()
        return {
            "ok": True,
            "message": f"{'Трасса' if is_road else catalog['name'] + ' «' + name + '»'} начата(а) строительством",
            "construction": record,
            "budget": new_budget,
        }
    finally:
        conn.close()


def complete_due_settlements(country_data: dict[str, Any], now: datetime | None = None) -> list[dict[str, Any]]:
    """Завершить просроченные стройки НП/дорог. Мутирует industry_json и settlements_json."""
    moment = now or _now()
    industry = _load_industry(country_data)
    completed: list[dict[str, Any]] = []
    changed = False
    prev_capacity: int | None = None

    sc = industry.get("settlement_construction")
    if isinstance(sc, list):
        remaining_np: list[dict[str, Any]] = []
        settlements: list[Any] | None = None
        for item in sc:
            if not isinstance(item, dict):
                continue
            ends = _parse_dt(item.get("ends_at"))
            if ends is None or ends > moment:
                remaining_np.append(item)
                continue
            kind = str(item.get("kind") or "village")
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            if settlements is None:
                from core.population import calculate_capacity_from_settlements, parse_settlements

                prev_capacity = int(calculate_capacity_from_settlements(country_data.get("settlements_json")) or 380)
                settlements = parse_settlements(country_data.get("settlements_json"))
            storage_type = SETTLEMENT_STORAGE_TYPES.get(kind, "посёлок")
            if not any(
                isinstance(s, dict) and str(s.get("name") or "").casefold() == name.casefold()
                for s in settlements
            ):
                settlements.append({"type": storage_type, "name": name})
            completed.append({**item, "is_road": False, "type_label": SETTLEMENT_CATALOG.get(kind, {}).get("name", kind)})
            changed = True
        industry["settlement_construction"] = remaining_np
        if settlements is not None:
            country_data["settlements_json"] = json.dumps(settlements, ensure_ascii=False)
            # Block 4: вместимость = сумма НП; при постройке НП capacity += вместимость НП
            try:
                from core.population import calculate_capacity_from_settlements

                new_capacity = int(calculate_capacity_from_settlements(settlements) or 380)
                old_capacity = int(
                    prev_capacity if prev_capacity is not None
                    else (country_data.get("population_capacity") or 380)
                )
                if new_capacity != old_capacity:
                    country_data["population_capacity"] = new_capacity
                    for stl in completed:
                        if not stl.get("is_road"):
                            stl["cap_old"] = old_capacity
                            stl["cap_new"] = new_capacity
            except Exception:  # noqa: BLE001
                pass

    rc = industry.get("road_construction")
    if isinstance(rc, list):
        remaining_roads: list[dict[str, Any]] = []
        roads = industry.get("roads")
        if not isinstance(roads, list):
            roads = []
        for item in rc:
            if not isinstance(item, dict):
                continue
            ends = _parse_dt(item.get("ends_at"))
            if ends is None or ends > moment:
                remaining_roads.append(item)
                continue
            name = str(item.get("name") or "Трасса")
            if name not in roads:
                roads.append(name)
            completed.append({**item, "is_road": True, "type_label": "Трасса"})
            changed = True
        industry["road_construction"] = remaining_roads
        industry["roads"] = roads

    if changed:
        country_data["industry_json"] = json.dumps(industry, ensure_ascii=False)
    return completed


# =====================================================================
# Группировки: только военные объекты, привязка к текстовому полю «база»
# (отдельных населённых пунктов у группировок нет — решение владельца проекта)
# =====================================================================
FACTION_ALLOWED_CATEGORIES = {"military"}
FACTION_DEFAULT_BASE = "База группировки"


def faction_base_name(faction: dict[str, Any]) -> str:
    return (
        str(faction.get("base") or "").strip()
        or str(faction.get("base_country") or "").strip()
        or FACTION_DEFAULT_BASE
    )


def list_faction_buildings(faction_id: int) -> list[dict[str, Any]]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM faction_buildings WHERE faction_id = ? ORDER BY id",
            (int(faction_id),),
        ).fetchall()
        return [dict(r) for r in rows]
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()


def purchase_faction_building(
    faction_id: int,
    building_type: str,
    *,
    admin_id: Any = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Купить военный объект для базы группировки. Деньги списываются сразу."""
    btype = str(building_type or "").strip()
    if btype not in BUILDING_CATALOG:
        return {"ok": False, "reason": "unknown_building", "message": "Неизвестный тип объекта"}
    catalog = BUILDING_CATALOG[btype]
    if catalog.get("category") not in FACTION_ALLOWED_CATEGORIES:
        return {
            "ok": False,
            "reason": "not_military",
            "message": "Группировкам доступны только военные объекты",
        }
    moment = now or _now()
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        faction = conn.execute("SELECT * FROM factions WHERE id = ?", (int(faction_id),)).fetchone()
        if not faction:
            conn.rollback()
            return {"ok": False, "reason": "no_faction", "message": "Группировка не найдена"}
        faction = dict(faction)
        try:
            budget = float(faction.get("budget") or 0)
        except (TypeError, ValueError):
            budget = 0.0
        price = int(catalog["price"])
        if budget <= 0:
            conn.rollback()
            return {"ok": False, "reason": "no_budget", "message": "Бюджет группировки равен нулю"}
        if budget < price:
            conn.rollback()
            return {
                "ok": False, "reason": "not_enough_money",
                "message": f"Недостаточно средств: нужно {price} ВР, доступно {int(budget)} ВР",
            }
        try:
            active = conn.execute(
                "SELECT COUNT(*) AS c FROM faction_buildings WHERE faction_id = ? AND status = 'building'",
                (int(faction_id),),
            ).fetchone()["c"]
        except sqlite3.OperationalError:
            active = 0
        if int(active or 0) >= MAX_CONCURRENT_BUILDINGS:
            conn.rollback()
            return {
                "ok": False, "reason": "global_limit",
                "message": f"Одновременно можно строить не более {MAX_CONCURRENT_BUILDINGS} объектов",
            }
        base_name = faction_base_name(faction)
        ends = moment + timedelta(hours=int(catalog["hours"]))
        uid = uuid.uuid4().hex[:12]
        conn.execute(
            """INSERT INTO faction_buildings
               (faction_id, building_type, base_name, status, price, uid, started_at, ends_at, created_at)
               VALUES (?, ?, ?, 'building', ?, ?, ?, ?, ?)""",
            (
                int(faction_id), btype, base_name, price, uid,
                _iso(moment), _iso(ends), _iso(moment),
            ),
        )
        new_budget = budget - price
        if abs(new_budget - round(new_budget)) < 1e-9:
            new_budget = int(round(new_budget))
        conn.execute("UPDATE factions SET budget = ? WHERE id = ?", (new_budget, int(faction_id)))
        conn.commit()
    finally:
        conn.close()

    try:
        from bot.db import save_change_log

        save_change_log(
            country_name=None,
            content=(
                f"[building_purchase] faction «{faction.get('name')}» (id={faction_id}), "
                f"база «{base_name}»: {catalog['name']} ({btype}), цена {price} ВР, "
                f"срок {catalog['hours']} ч, завершение {_iso(ends)}"
            ),
            event_type="building_purchase",
            field="faction_buildings",
            old_value=None,
            new_value=f"{btype}@{base_name}",
            reason="building_purchase",
            admin_id=admin_id,
        )
    except Exception:  # noqa: BLE001
        pass
    return {
        "ok": True,
        "message": f"{catalog['name']} куплен для базы «{base_name}» и строится",
        "base_name": base_name,
        "budget": new_budget,
        "ends_at": _iso(ends),
    }


def complete_due_faction_buildings(now: datetime | None = None) -> list[dict[str, Any]]:
    """Завершить просроченные стройки группировок (все фракции). Идемпотентно."""
    moment = now or _now()
    conn = _connect()
    completed: list[dict[str, Any]] = []
    try:
        try:
            rows = conn.execute(
                """SELECT fb.*, f.name AS faction_name
                   FROM faction_buildings fb JOIN factions f ON f.id = fb.faction_id
                   WHERE fb.status = 'building'"""
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        for row in rows:
            item = dict(row)
            ends = _parse_dt(item.get("ends_at"))
            if ends is None or ends > moment:
                continue
            conn.execute(
                "UPDATE faction_buildings SET status = 'built', built_at = ? WHERE id = ?",
                (_iso(moment), item["id"]),
            )
            catalog = BUILDING_CATALOG.get(item.get("building_type"), {})
            completed.append({
                **item,
                "name": catalog.get("name", item.get("building_type")),
                "effect": catalog.get("effect", ""),
            })
        if completed:
            conn.commit()
    finally:
        conn.close()

    for item in completed:
        try:
            from bot.db import save_change_log

            save_change_log(
                country_name=None,
                content=(
                    f"[building_purchase] faction «{item.get('faction_name')}»: "
                    f"{item.get('name')} построен на базе «{item.get('base_name')}»"
                ),
                event_type="building_purchase",
                field="faction_buildings",
                old_value="building",
                new_value="built",
                reason="building_purchase",
            )
        except Exception:  # noqa: BLE001
            pass
    return completed
