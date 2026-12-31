"""
core/roles.py
Единая таблица ролей и прав администраторов Warlord RP (блок 6).

Роли хранятся в users.role:
  - supreme_admin — «Верховный администратор» (всё, включая роли);
  - war_curator   — «Куратор войны» (войны, исследования/армии — просмотр,
                    вердикты по заявкам на технику/оружие, уведомления);
  - moderator     — «Модератор» (только просмотр админ-панели);
  - player        — обычный игрок.
Устаревшее значение role='admin' считается supreme_admin (миграция без потери доступа).
"""
from __future__ import annotations

from typing import Any

ROLE_SUPREME = "supreme_admin"
ROLE_CURATOR = "war_curator"
ROLE_MODERATOR = "moderator"
ROLE_PLAYER = "player"

ADMIN_ROLES: tuple[str, ...] = (ROLE_SUPREME, ROLE_CURATOR, ROLE_MODERATOR)

ROLE_LABELS: dict[str, str] = {
    ROLE_SUPREME: "Верховный администратор",
    ROLE_CURATOR: "Куратор войны",
    ROLE_MODERATOR: "Модератор",
    ROLE_PLAYER: "Игрок",
}

# Единая таблица прав. «*» — все права.
ALL_PERMISSIONS: tuple[str, ...] = (
    "admin_panel",
    "view_users",
    "view_countries",
    "view_factions",
    "view_research",
    "view_armies",
    "view_logs",
    "view_stats",
    "view_weapon_requests",
    "view_buildings",
    "manage_roles",
    "manage_users",
    "manage_countries",
    "manage_economy",
    "delete_country",
    "create_faction",
    "edit_factions",
    "manage_research",
    "manage_tops",
    "manage_wars",
    "review_weapons",
    "manage_buildings",
)

ROLE_PERMISSIONS: dict[str, tuple[str, ...]] = {
    ROLE_SUPREME: ("*",),
    ROLE_CURATOR: (
        "admin_panel",
        "view_users",
        "view_countries",
        "view_factions",
        "view_research",
        "view_armies",
        "view_logs",
        "view_stats",
        "view_weapon_requests",
        "view_buildings",
        "manage_wars",
        "review_weapons",
    ),
    ROLE_MODERATOR: (
        "admin_panel",
        "view_users",
        "view_countries",
        "view_factions",
        "view_research",
        "view_armies",
        "view_logs",
        "view_stats",
        "view_weapon_requests",
        "view_buildings",
    ),
    ROLE_PLAYER: (),
}


def normalize_role(role: Any) -> str:
    """Привести роль из БД к канонической; legacy 'admin' → supreme_admin."""
    raw = str(role or "").strip().lower()
    if raw in ("admin", "supreme_admin", "supreme", "верховный администратор"):
        return ROLE_SUPREME
    if raw in ("war_curator", "curator", "куратор войны"):
        return ROLE_CURATOR
    if raw in ("moderator", "mod", "модератор"):
        return ROLE_MODERATOR
    return ROLE_PLAYER


def role_label(role: Any) -> str:
    return ROLE_LABELS.get(normalize_role(role), ROLE_LABELS[ROLE_PLAYER])


def is_admin_role(role: Any) -> bool:
    return normalize_role(role) in ADMIN_ROLES


def is_admin_user(user: dict[str, Any] | None) -> bool:
    if not isinstance(user, dict):
        return False
    return is_admin_role(user.get("role"))


def has_permission(user: dict[str, Any] | None, permission: str) -> bool:
    if not isinstance(user, dict):
        return False
    role = normalize_role(user.get("role"))
    perms = ROLE_PERMISSIONS.get(role, ())
    if "*" in perms:
        return True
    return permission in perms


def permissions_for_role(role: Any) -> list[str]:
    r = normalize_role(role)
    perms = ROLE_PERMISSIONS.get(r, ())
    if "*" in perms:
        return list(ALL_PERMISSIONS)
    return list(perms)


def permissions_for_user(user: dict[str, Any] | None) -> list[str]:
    if not isinstance(user, dict):
        return []
    return permissions_for_role(user.get("role"))


def can_manage_roles(user: dict[str, Any] | None) -> bool:
    return has_permission(user, "manage_roles")


def can_review_weapons(user: dict[str, Any] | None) -> bool:
    return has_permission(user, "review_weapons")


def is_curator(user: dict[str, Any] | None) -> bool:
    return isinstance(user, dict) and normalize_role(user.get("role")) == ROLE_CURATOR


def is_supreme(user: dict[str, Any] | None) -> bool:
    return isinstance(user, dict) and normalize_role(user.get("role")) == ROLE_SUPREME


def permission_for_request(method: str, path: str) -> str:
    """Определить необходимое право по HTTP-методу и пути админ-API.

    Используется серверным guard'ом в api/admin.py: неизвестные изменяющие
    запросы требуют прав верховного администратора (default deny).
    """
    m = str(method or "GET").upper()
    p = "/" + str(path or "").strip("/")
    # Убираем префикс /api/admin
    for prefix in ("/api/admin", "/admin"):
        if p.startswith(prefix + "/"):
            p = p[len(prefix):]
            break
        if p == prefix:
            p = "/"
            break
    segs = [s for s in p.split("/") if s]

    # Заявки на технику/оружие
    if "weapon-requests" in segs or "weapon_requests" in segs:
        if m == "GET":
            return "view_weapon_requests"
        return "review_weapons"
    # Лимиты/ручное редактирование зданий
    if "building-limits" in segs or "buildings" in segs:
        if m == "GET":
            return "view_buildings"
        return "manage_buildings"
    # Пользователи и роли
    if segs and segs[0] == "users":
        if m == "GET":
            return "view_users"
        if any(x in segs for x in ("make_admin", "remove_admin", "role")):
            return "manage_roles"
        return "manage_users"
    # Исследования (старт/завершение/отмена — только верховный)
    if "research" in segs:
        if m == "GET":
            return "view_research"
        return "manage_research"
    # Группировки
    if "factions" in segs or ("faction" in segs):
        if m == "GET":
            return "view_factions"
        if m == "POST" and segs == ["factions"]:
            return "create_faction"
        return "edit_factions"
    # Страны
    if "countries" in segs or "country" in segs:
        if m == "GET":
            return "view_countries"
        if "delete" in segs or "anreg" in segs:
            return "delete_country"
        return "manage_countries"
    # Топы
    if "top" in segs or "tops" in segs or "top" in p:
        if m == "GET":
            return "view_stats"
        return "manage_tops"
    # Логи/статистика/ассистент
    if "logs" in segs:
        return "view_logs"
    if "stats" in segs:
        return "view_stats"
    if "assistant" in segs:
        return "view_logs" if m == "GET" else "manage_users"

    if m == "GET":
        return "admin_panel"
    return "manage_countries"
