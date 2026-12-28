"""
Админ-API (раздел 5 ТЗ).
Все эндпоинты требуют role='admin'.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request, Depends

from .auth import (
    is_admin,
    make_admin,
    get_all_users,
    get_registration_requests,
    approve_registration,
    reject_registration,
    verify_session,
)
from .db_countries import (
    update_country_field,
    anreg_country,
    delete_country,
    create_country,
    rename_country,
    set_country_status,
    merge_countries,
    get_all_countries,
    _connect,
    get_logs,
)
from .db_tops import (
    create_top,
    edit_top,
    delete_top,
    get_project_stats,
    get_all_tops,
    get_top_entries,
)

router = APIRouter(prefix="/api/admin", tags=["admin"])


def _require_admin(user: dict[str, Any] | None) -> dict[str, Any]:
    if not user:
        raise HTTPException(status_code=401, detail="Не авторизован")
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Требуются права администратора")
    return user


async def get_admin_user(request: Request) -> dict[str, Any]:
    """Извлечь текущего пользователя из cookie и проверить права админа."""
    token = request.cookies.get("session_token")
    if not token:
        raise HTTPException(status_code=401, detail="Не авторизован")
    user = verify_session(token)
    if not user:
        raise HTTPException(status_code=401, detail="Сессия истекла")
    return _require_admin(user)


# =====================================================================
# Пользователи
# =====================================================================

@router.get("/users")
def api_admin_users(user: dict[str, Any] = Depends(get_admin_user)) -> list[dict[str, Any]]:
    """Список всех пользователей."""
    return get_all_users()


@router.post("/users/{user_id}/make_admin")
def api_admin_make_admin(user_id: int, user: dict[str, Any] = Depends(get_admin_user)) -> dict[str, Any]:
    """Сделать пользователя админом."""
    conn = _connect()
    try:
        cur = conn.execute("SELECT telegram_id FROM users WHERE id = ?", (user_id,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Пользователь не найден")
        telegram_id = row["telegram_id"]
    finally:
        conn.close()
    if make_admin(telegram_id):
        return {"ok": True, "message": "Пользователь стал админом"}
    raise HTTPException(status_code=400, detail="Не удалось сделать админом")


@router.post("/users/{user_id}/ban")
def api_admin_ban_user(user_id: int, user: dict[str, Any] = Depends(get_admin_user)) -> dict[str, Any]:
    """Заблокировать пользователя (отозвать подтверждение)."""
    conn = _connect()
    try:
        cur = conn.execute(
            "UPDATE users SET is_confirmed = 0 WHERE id = ?", (user_id,)
        )
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Пользователь не найден")
    finally:
        conn.close()
    return {"ok": True, "message": "Пользователь заблокирован"}


@router.post("/users/{user_id}/remove_admin")
def api_admin_remove_admin(user_id: int, user: dict[str, Any] = Depends(get_admin_user)) -> dict[str, Any]:
    """Снять права администратора."""
    conn = _connect()
    try:
        row = conn.execute("SELECT telegram_id FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Пользователь не найден")
        if row["telegram_id"] is not None and row["telegram_id"] == user.get("telegram_id"):
            raise HTTPException(status_code=400, detail="Нельзя снять права с самого себя")
        conn.execute("UPDATE users SET role = 'player' WHERE id = ?", (user_id,))
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "message": "Права администратора сняты"}


@router.post("/users/{user_id}/delete")
def api_admin_delete_user(user_id: int, user: dict[str, Any] = Depends(get_admin_user)) -> dict[str, Any]:
    """Удалить пользователя, его сессии и освободить принадлежащую ему страну."""
    conn = _connect()
    try:
        row = conn.execute("SELECT telegram_id FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Пользователь не найден")
        telegram_id = row["telegram_id"]
        if telegram_id is not None and telegram_id == user.get("telegram_id"):
            raise HTTPException(status_code=400, detail="Нельзя удалить самого себя")
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        if telegram_id is not None:
            conn.execute(
                "UPDATE countries SET owner_telegram_id = NULL WHERE owner_telegram_id = ?",
                (telegram_id,),
            )
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "message": "Пользователь удалён"}


@router.post("/approve_registration/{request_id}")
def api_admin_approve_registration(
    request_id: int,
    body: dict[str, Any] | None = None,
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Подтвердить заявку на регистрацию (можно указать другую страну)."""
    country_name = (body or {}).get("country_name") or None
    try:
        return approve_registration(request_id, user.get("telegram_id"), country_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/reject_registration/{request_id}")
def api_admin_reject_registration(request_id: int, user: dict[str, Any] = Depends(get_admin_user)) -> dict[str, Any]:
    """Отклонить заявку на регистрацию."""
    try:
        return reject_registration(request_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/registration_requests")
def api_admin_registration_requests(user: dict[str, Any] = Depends(get_admin_user)) -> list[dict[str, Any]]:
    """Список ожидающих подтверждения заявок."""
    return get_registration_requests()


@router.get("/factions")
def api_admin_factions(user: dict[str, Any] = Depends(get_admin_user)) -> list[dict[str, Any]]:
    """Список активных группировок для подтверждения заявок в админ-панели."""
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, name, strength, budget, status, owner_telegram_id FROM factions "
            "WHERE status = 'active' ORDER BY name"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


# =====================================================================
# Страны
# =====================================================================

@router.get("/countries")
def api_admin_countries(user: dict[str, Any] = Depends(get_admin_user)) -> list[dict[str, Any]]:
    """Список всех стран (включая неактивные) для админ-панели."""
    return get_all_countries()


@router.put("/country/{name}")
def api_admin_update_country(
    name: str,
    body: dict[str, Any],
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Пакетно обновить поля страны (включая переименование и статус)."""
    raw = body.get("updates") if isinstance(body.get("updates"), dict) else body
    if not isinstance(raw, dict) or not raw:
        raise HTTPException(status_code=400, detail="Нет данных для сохранения")
    updates = dict(raw)

    conn = _connect()
    try:
        row = conn.execute("SELECT id, status FROM countries WHERE name = ?", (name,)).fetchone()
    finally:
        conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Страна не найдена")
    cid = row["id"]

    new_name = str(updates.get("name", "")).strip() if "name" in updates else ""
    current_name = name
    if new_name and new_name != name:
        ok, msg = rename_country(cid, new_name, admin_id=user.get("telegram_id"))
        if not ok:
            raise HTTPException(status_code=400, detail=msg)
        current_name = new_name

    new_status = str(updates.get("status") or "").strip()
    if new_status and new_status != row["status"]:
        ok, msg = set_country_status(cid, new_status, admin_id=user.get("telegram_id"))
        if not ok:
            raise HTTPException(status_code=400, detail=msg)

    messages: list[str] = []
    errors: list[str] = []
    for field, value in updates.items():
        if field in ("name", "status"):
            continue
        if value is None:
            value = ""
        ok, msg = update_country_field(current_name, field, str(value), admin_id=user.get("telegram_id"))
        if ok:
            messages.append(msg)
        else:
            errors.append(msg)
    if errors:
        raise HTTPException(status_code=400, detail="; ".join(errors))
    return {"ok": True, "message": "; ".join(messages) or "Сохранено", "name": current_name}


@router.post("/country/{name}/edit")
def api_admin_edit_country(
    name: str,
    body: dict[str, Any],
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Редактировать любое поле страны."""
    field = body.get("field")
    value = body.get("value")
    if not field:
        raise HTTPException(status_code=400, detail="Нужен параметр field")
    ok, msg = update_country_field(name, field, value, admin_id=user.get("telegram_id"))
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg}


@router.post("/country/{name}/delete")
def api_admin_delete_country(name: str, user: dict[str, Any] = Depends(get_admin_user)) -> dict[str, Any]:
    """Удалить страну из БД."""
    ok, msg = delete_country(name)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg}


@router.post("/country/{name}/anreg")
def api_admin_anreg(name: str, user: dict[str, Any] = Depends(get_admin_user)) -> dict[str, Any]:
    """Анрег страны."""
    ok, msg = anreg_country(name, admin_id=user.get("telegram_id"), admin_username=user.get("telegram_username"))
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg}


@router.post("/country/create")
def api_admin_create_country(
    body: dict[str, Any],
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Создать новую страну."""
    ok, msg = create_country(body, admin_id=user.get("telegram_id"))
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg}


@router.post("/country/{name}/rename")
def api_admin_rename_country(
    name: str,
    body: dict[str, Any],
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Переименовать страну."""
    new_name = str(body.get("new_name") or "").strip()
    if not new_name:
        raise HTTPException(status_code=400, detail="Нужно новое название")
    conn = _connect()
    try:
        row = conn.execute("SELECT id FROM countries WHERE name = ?", (name,)).fetchone()
    finally:
        conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Страна не найдена")
    ok, msg = rename_country(row["id"], new_name, admin_id=user.get("telegram_id"))
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg, "name": new_name}


@router.post("/country/{name}/status")
def api_admin_set_country_status(
    name: str,
    body: dict[str, Any],
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Сменить статус страны."""
    status = str(body.get("status") or "").strip()
    if not status:
        raise HTTPException(status_code=400, detail="Нужен статус")
    conn = _connect()
    try:
        row = conn.execute("SELECT id FROM countries WHERE name = ?", (name,)).fetchone()
    finally:
        conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Страна не найдена")
    ok, msg = set_country_status(row["id"], status, admin_id=user.get("telegram_id"))
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg}


@router.post("/country/merge")
def api_admin_merge_countries(
    body: dict[str, Any],
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Объединить две страны по названиям."""
    c1_name = str(body.get("country1_name") or "").strip()
    c2_name = str(body.get("country2_name") or "").strip()
    new_name = str(body.get("new_name") or c2_name).strip()
    if not c1_name or not c2_name:
        raise HTTPException(status_code=400, detail="Нужны названия двух стран")
    conn = _connect()
    try:
        c1 = conn.execute("SELECT id FROM countries WHERE name = ?", (c1_name,)).fetchone()
        c2 = conn.execute("SELECT id FROM countries WHERE name = ?", (c2_name,)).fetchone()
    finally:
        conn.close()
    if not c1 or not c2:
        raise HTTPException(status_code=404, detail="Одна из стран не найдена")
    if c1["id"] == c2["id"]:
        raise HTTPException(status_code=400, detail="Нельзя объединить страну с самой собой")
    ok, msg = merge_countries(c1["id"], c2["id"], new_name, admin_id=user.get("telegram_id"))
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg}


# =====================================================================
# Топы
# =====================================================================

@router.post("/top/create")
def api_admin_create_top(
    body: dict[str, Any],
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Создать кастомный топ."""
    name = str(body.get("name") or "").strip()
    field = str(body.get("field") or "").strip()
    order_type = str(body.get("order_type") or "desc").strip().lower()
    entity_type = str(body.get("entity_type") or "country").strip().lower()
    if not name or not field:
        raise HTTPException(status_code=400, detail="Нужны название и поле топа")
    ok, msg = create_top(name, field, order_type, entity_type=entity_type)
    if not ok:
        raise HTTPException(status_code=400, detail=str(msg))
    return {"ok": True, "message": str(msg)}


@router.post("/top/{top_id}/edit")
def api_admin_edit_top(top_id: int, body: dict[str, Any], user: dict[str, Any] = Depends(get_admin_user)) -> dict[str, Any]:
    """Редактировать топ."""
    ok, msg = edit_top(top_id, body)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg}


@router.post("/top/{top_id}/delete")
def api_admin_delete_top(top_id: int, user: dict[str, Any] = Depends(get_admin_user)) -> dict[str, Any]:
    """Удалить топ."""
    ok, msg = delete_top(top_id)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg}


# =====================================================================
# Логи
# =====================================================================

@router.get("/logs/{log_type}")
def api_admin_logs(log_type: str, user: dict[str, Any] = Depends(get_admin_user)) -> list[dict[str, Any]]:
    """Логи: security_log, error_log, changes_log."""
    return get_logs(log_type)


# =====================================================================
# Статистика проекта
# =====================================================================

@router.get("/stats")
def api_admin_stats(user: dict[str, Any] = Depends(get_admin_user)) -> dict[str, Any]:
    """Сводка по проекту."""
    return get_project_stats()


@router.get("/tops")
def api_admin_list_tops(
    entity: str | None = None,
    user: dict[str, Any] = Depends(get_admin_user),
) -> list[dict[str, Any]]:
    """Список кастомных топов (можно фильтровать ?entity=faction)."""
    tops = get_all_tops(entity) if entity else get_all_tops()
    for top in tops:
        top["items"] = get_top_entries(top["id"])
    return tops


@router.get("/top/{top_id}/entries")
def api_admin_top_entries(top_id: int, user: dict[str, Any] = Depends(get_admin_user)) -> list[dict[str, Any]]:
    """Записи топа."""
    return get_top_entries(top_id)
