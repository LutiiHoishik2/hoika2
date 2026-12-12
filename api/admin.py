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


@router.post("/approve_registration/{request_id}")
def api_admin_approve_registration(request_id: int, user: dict[str, Any] = Depends(get_admin_user)) -> dict[str, Any]:
    """Подтвердить заявку на регистрацию."""
    return approve_registration(request_id, user.get("telegram_id"))


@router.post("/reject_registration/{request_id}")
def api_admin_reject_registration(request_id: int, user: dict[str, Any] = Depends(get_admin_user)) -> dict[str, Any]:
    """Отклонить заявку на регистрацию."""
    return reject_registration(request_id)


@router.get("/registration_requests")
def api_admin_registration_requests(user: dict[str, Any] = Depends(get_admin_user)) -> list[dict[str, Any]]:
    """Список ожидающих подтверждения заявок."""
    return get_registration_requests()


# =====================================================================
# Страны
# =====================================================================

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


# =====================================================================
# Топы
# =====================================================================

@router.post("/top/create")
def api_admin_create_top(
    body: dict[str, Any],
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Создать кастомный топ."""
    ok, msg = create_top(body)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg}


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
def api_admin_list_tops(user: dict[str, Any] = Depends(get_admin_user)) -> list[dict[str, Any]]:
    """Список всех кастомных топов."""
    return get_all_tops()


@router.get("/top/{top_id}/entries")
def api_admin_top_entries(top_id: int, user: dict[str, Any] = Depends(get_admin_user)) -> list[dict[str, Any]]:
    """Записи топа."""
    return get_top_entries(top_id)
