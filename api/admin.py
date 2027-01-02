"""
Админ-API (раздел 5 ТЗ).
Все эндпоинты требуют role='admin'.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request, Depends

from .auth import (
    is_admin,
    get_all_users,
    get_registration_requests,
    approve_registration,
    reject_registration,
    verify_session,
)
from .db_countries import (
    update_country_field,
    update_faction_field,
    get_all_factions,
    anreg_country,
    delete_country,
    create_country,
    create_faction,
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


def _tg_api_call(method: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    """Синхронный вызов Telegram Bot API (без логирования токена)."""
    import json
    import urllib.request
    from bot.config import BOT_TOKEN, WARLORD_WAR_BOT_TOKEN

    token = WARLORD_WAR_BOT_TOKEN or BOT_TOKEN
    if not token:
        return None
    try:
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/{method}",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None


def _refresh_country_card(country_name: str) -> None:
    """Обновить карточку страны в теме карточек (или опубликовать новую)."""
    import logging
    from bot.config import TARGET_CHAT_ID, TOPIC_CARDS_COUNTRIES
    from bot.cards import build_country_card
    from bot.db import get_card_message, save_card_message

    try:
        from .db_countries import _connect as _c_connect
        conn = _c_connect()
        try:
            row = conn.execute("SELECT * FROM countries WHERE name = ?", (country_name,)).fetchone()
        finally:
            conn.close()
        if not row:
            return
        country = dict(row)
        summary = str(country.get("last_summary_text") or "").strip() or None
        text = build_country_card(country, prev=None, summary=summary)
        card = get_card_message(country_name)
        if card:
            res = _tg_api_call(
                "editMessageText",
                {
                    "chat_id": TARGET_CHAT_ID,
                    "message_id": card["message_id"],
                    "text": text,
                    "parse_mode": "HTML",
                },
            )
            if res and res.get("ok"):
                return
            if res and "message is not modified" in str(res.get("description", "")).lower():
                return
        res = _tg_api_call(
            "sendMessage",
            {
                "chat_id": TARGET_CHAT_ID,
                "message_thread_id": TOPIC_CARDS_COUNTRIES,
                "text": text,
                "parse_mode": "HTML",
            },
        )
        if res and res.get("ok") and res.get("result", {}).get("message_id"):
            save_card_message(
                country_name=country_name,
                message_id=int(res["result"]["message_id"]),
                chat_id=TARGET_CHAT_ID,
                thread_id=TOPIC_CARDS_COUNTRIES,
            )
    except Exception as e:  # noqa: BLE001
        logging.getLogger("warlord.api").warning("Не удалось обновить карточку страны %s: %s", country_name, e)


def _refresh_faction_card(faction_id: int) -> None:
    """Обновить карточку группировки в теме 172865."""
    import logging
    from bot.config import TARGET_CHAT_ID, TOPIC_CARDS_FACTIONS
    from bot.cards import build_faction_card

    try:
        conn = _connect()
        try:
            row = conn.execute("SELECT * FROM factions WHERE id = ?", (faction_id,)).fetchone()
        finally:
            conn.close()
        if not row:
            return
        faction = dict(row)
        try:
            from core.building_limits import list_faction_buildings

            faction["buildings"] = list_faction_buildings(faction_id)
        except Exception:  # noqa: BLE001
            faction["buildings"] = []
        text = build_faction_card(faction, summary=faction.get("last_summary_text") if isinstance(faction, dict) else None)
        card_id = faction.get("card_message_id")
        if card_id:
            res = _tg_api_call(
                "editMessageText",
                {
                    "chat_id": TARGET_CHAT_ID,
                    "message_id": int(card_id),
                    "text": text,
                    "parse_mode": "HTML",
                },
            )
            if res and (res.get("ok") or "message is not modified" in str(res.get("description", "")).lower()):
                return
        res = _tg_api_call(
            "sendMessage",
            {
                "chat_id": TARGET_CHAT_ID,
                "message_thread_id": TOPIC_CARDS_FACTIONS,
                "text": text,
                "parse_mode": "HTML",
            },
        )
        if res and res.get("ok") and res.get("result", {}).get("message_id"):
            conn = _connect()
            try:
                conn.execute(
                    "UPDATE factions SET card_message_id = ? WHERE id = ?",
                    (int(res["result"]["message_id"]), faction_id),
                )
                conn.commit()
            finally:
                conn.close()
    except Exception as e:  # noqa: BLE001
        logging.getLogger("warlord.api").warning("Не удалось обновить карточку группировки %s: %s", faction_id, e)


def _require_admin(user: dict[str, Any] | None) -> dict[str, Any]:
    if not user:
        raise HTTPException(status_code=401, detail="Не авторизован")
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Требуются права администратора")
    return user


async def get_admin_user(request: Request) -> dict[str, Any]:
    """Извлечь пользователя из cookie, проверить админ-роль и конкретное право
    эндпоинта (единая таблица прав core/roles.py, блок 6)."""
    token = request.cookies.get("session_token")
    if not token:
        raise HTTPException(status_code=401, detail="Не авторизован")
    user = verify_session(token)
    if not user:
        raise HTTPException(status_code=401, detail="Сессия истекла")
    user = _require_admin(user)
    try:
        from core.roles import has_permission, permission_for_request

        required = permission_for_request(request.method, request.url.path)
        if not has_permission(user, required):
            raise HTTPException(
                status_code=403,
                detail=f"Недостаточно прав: требуется '{required}' (роль: {user.get('role')})",
            )
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 — если таблица прав недоступна, не блокируем админа
        pass
    return user


# =====================================================================
# Пользователи
# =====================================================================

@router.get("/users")
def api_admin_users(user: dict[str, Any] = Depends(get_admin_user)) -> list[dict[str, Any]]:
    """Список всех пользователей."""
    return get_all_users()


@router.post("/users/{user_id}/make_admin")
def api_admin_make_admin(
    user_id: int,
    body: dict[str, Any] | None = None,
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Назначить пользователю админскую роль (supreme_admin/war_curator/moderator).

    Только supreme_admin (проверка права manage_roles в get_admin_user).
    Понижение последнего supreme_admin запрещено.
    """
    from core.roles import ADMIN_ROLES, ROLE_SUPREME, normalize_role, role_label
    from api.auth import count_supreme_admins, set_user_role_by_id

    body = body or {}
    role = normalize_role(body.get("role") or "supreme_admin")
    if role not in ADMIN_ROLES:
        raise HTTPException(status_code=400, detail=f"Неизвестная роль: {body.get('role')}")
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT id, telegram_id, role FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Пользователь не найден")
        target_tg = row["telegram_id"]
        old_role = normalize_role(row["role"])
        # Понижение/снятие последнего верховного запрещено
        if old_role == ROLE_SUPREME and role != ROLE_SUPREME:
            if count_supreme_admins() <= 1:
                raise HTTPException(
                    status_code=400,
                    detail="Нельзя понизить последнего верховного администратора",
                )
    finally:
        conn.close()
    if not set_user_role_by_id(user_id, role):
        raise HTTPException(status_code=400, detail="Не удалось изменить роль")
    _log_role_set(user, user_id, target_tg, old_role, role)
    return {"ok": True, "message": f"Роль назначена: {role_label(role)}", "role": role}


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
    """Снять админскую роль (→ player). Только supreme_admin.

    Нельзя снять роль у последнего верховного администратора (включая себя,
    если ты последний).
    """
    from core.roles import ROLE_PLAYER, ROLE_SUPREME, normalize_role
    from api.auth import count_supreme_admins, set_user_role_by_id

    conn = _connect()
    try:
        row = conn.execute(
            "SELECT id, telegram_id, role FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Пользователь не найден")
        target_tg = row["telegram_id"]
        old_role = normalize_role(row["role"])
        if old_role == ROLE_SUPREME and count_supreme_admins() <= 1:
            raise HTTPException(
                status_code=400,
                detail="Нельзя снять роль у последнего верховного администратора",
            )
    finally:
        conn.close()
    set_user_role_by_id(user_id, ROLE_PLAYER)
    _log_role_set(user, user_id, target_tg, old_role, ROLE_PLAYER)
    return {"ok": True, "message": "Права администратора сняты"}


def _log_role_set(
    actor: dict[str, Any],
    target_user_id: int,
    target_telegram_id: Any,
    old_role: str,
    new_role: str,
) -> None:
    """changes_log reason=admin_role_set: кто, кому, какая роль."""
    try:
        from bot.db import save_change_log

        actor_id = actor.get("telegram_id") or actor.get("id")
        save_change_log(
            country_name=None,
            content=(
                f"[admin_role_set] admin_id={actor_id} ({actor.get('telegram_username') or ''}) "
                f"пользователю user_id={target_user_id} tg={target_telegram_id} "
                f"роль {old_role} → {new_role}"
            ),
            event_type="admin_role_set",
            field="role",
            old_value=old_role,
            new_value=new_role,
            reason="admin_role_set",
            admin_id=actor_id,
        )
    except Exception:  # noqa: BLE001
        try:
            conn = _connect()
            conn.execute(
                """INSERT INTO changes_log
                   (country_name, content, event_type, field, old_value, new_value, reason, admin_id, created_at)
                   VALUES (NULL, ?, 'admin_role_set', 'role', ?, ?, 'admin_role_set', ?, ?)""",
                (
                    f"admin_id={actor.get('telegram_id')} user_id={target_user_id} {old_role}->{new_role}",
                    old_role,
                    new_role,
                    actor.get("telegram_id"),
                    __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(timespec="seconds"),
                ),
            )
            conn.commit()
            conn.close()
        except Exception:  # noqa: BLE001
            pass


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
def api_admin_factions(
    all: int = 0,
    user: dict[str, Any] = Depends(get_admin_user),
) -> list[dict[str, Any]]:
    """Список группировок: ?all=1 — все, иначе только активные."""
    if all:
        return get_all_factions()
    return [f for f in get_all_factions() if str(f.get("status") or "") == "active"]


@router.post("/factions")
def api_admin_create_faction(
    body: dict[str, Any],
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Создать группировку из админки (блок 5).

    Поля как у страны, но БЕЗ населения/счастья/поддержки войны.
    Уникальность имени с учётом алиасов; после создания — карточка в тему 172865
    и changes_log reason=admin_faction_create с admin_id.
    Право create_faction есть только у supreme_admin (guard в get_admin_user).
    """
    body = body or {}
    name = str(body.get("name") or "").strip()
    if len(name) < 2:
        raise HTTPException(status_code=400, detail="Название группировки слишком короткое")
    if len(name) > 100:
        raise HTTPException(status_code=400, detail="Название группировки слишком длинное")

    # Уникальность: точное имя + алиасы/похожие названия
    try:
        from bot.news import _find_faction_by_name_or_alias

        alias_row = _find_faction_by_name_or_alias(name)
        if alias_row and str(alias_row.get("name") or "").strip().casefold() != name.casefold():
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Название или алиас уже заняты группировкой "
                    f"«{alias_row.get('name')}»"
                ),
            )
        if alias_row:
            raise HTTPException(status_code=400, detail=f"Группировка «{name}» уже существует")
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 — если поиск алиасов недоступен, проверяем точное имя
        conn = _connect()
        try:
            if conn.execute("SELECT id FROM factions WHERE lower(name) = lower(?)", (name,)).fetchone():
                raise HTTPException(status_code=400, detail=f"Группировка «{name}» уже существует")
        finally:
            conn.close()

    ok, msg = create_faction(body, admin_id=user.get("telegram_id") or user.get("id"))
    if not ok:
        raise HTTPException(status_code=400, detail=msg)

    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM factions WHERE name = ?", (name,)).fetchone()
        faction_id = int(row["id"]) if row else None
    finally:
        conn.close()

    try:
        from bot.db import save_change_log

        save_change_log(
            country_name=None,
            content=(
                f"[admin_faction_create] admin_id={user.get('telegram_id') or user.get('id')} "
                f"создал группировку «{name}» (id={faction_id})"
            ),
            event_type="admin_faction_create",
            field="faction",
            old_value=None,
            new_value=name,
            reason="admin_faction_create",
            admin_id=user.get("telegram_id") or user.get("id"),
        )
    except Exception:  # noqa: BLE001
        pass

    if faction_id is not None:
        try:
            _refresh_faction_card(faction_id)
        except Exception:  # noqa: BLE001
            pass
    return {"ok": True, "message": msg, "faction_id": faction_id}


@router.get("/faction/{faction_id}")
def api_admin_faction_get(
    faction_id: int, user: dict[str, Any] = Depends(get_admin_user)
) -> dict[str, Any]:
    """Получить группировку по id."""
    for f in get_all_factions():
        if int(f.get("id") or 0) == faction_id:
            return f
    raise HTTPException(status_code=404, detail="Группировка не найдена")


@router.post("/faction/{faction_id}/edit")
def api_admin_faction_edit(
    faction_id: int,
    body: dict[str, Any],
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Редактировать любое поле группировки."""
    field = str(body.get("field") or "").strip()
    value = body.get("value")
    if not field:
        raise HTTPException(status_code=400, detail="Нужен параметр field")
    ok, msg = update_faction_field(
        faction_id, field, value, admin_id=user.get("id") or user.get("telegram_id")
    )
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    _refresh_faction_card(faction_id)
    return {"ok": True, "message": msg}


@router.put("/faction/{faction_id}")
def api_admin_faction_update(
    faction_id: int,
    body: dict[str, Any],
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Пакетно обновить поля группировки."""
    raw = body.get("updates") if isinstance(body.get("updates"), dict) else body
    if not isinstance(raw, dict) or not raw:
        raise HTTPException(status_code=400, detail="Нет данных для сохранения")
    messages: list[str] = []
    errors: list[str] = []
    for field, value in raw.items():
        ok, msg = update_faction_field(
            faction_id, str(field), value, admin_id=user.get("id") or user.get("telegram_id")
        )
        if ok:
            messages.append(msg)
        else:
            errors.append(msg)
    if errors:
        raise HTTPException(status_code=400, detail="; ".join(errors))
    _refresh_faction_card(faction_id)
    return {"ok": True, "message": "; ".join(messages) or "Сохранено"}


@router.get("/faction/{faction_id}/explain")
def api_admin_faction_explain(
    faction_id: int,
    field: str,
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Пояснение «почему так» по полю группировки."""
    from bot.admin_fields import explain_faction_field

    for f in get_all_factions():
        if int(f.get("id") or 0) == faction_id:
            return {"field": field, "text": explain_faction_field(f, field)}
    raise HTTPException(status_code=404, detail="Группировка не найдена")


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

    messages: list[str] = []
    errors: list[str] = []
    for field, value in updates.items():
        if field == "name":
            continue
        if value is None:
            value = ""
        ok, msg = update_country_field(
            current_name, field, value, admin_id=user.get("id") or user.get("telegram_id")
        )
        if ok:
            messages.append(msg)
        else:
            errors.append(msg)
    if errors:
        raise HTTPException(status_code=400, detail="; ".join(errors))
    _refresh_country_card(current_name)
    return {"ok": True, "message": "; ".join(messages) or "Сохранено", "name": current_name}


@router.get("/country/{name}/explain")
def api_admin_country_explain(
    name: str,
    field: str,
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Пояснение «почему так» по полю страны (правила и формулы)."""
    from bot.admin_fields import explain_country_field

    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM countries WHERE name = ?", (name,)).fetchone()
    finally:
        conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Страна не найдена")
    return {"field": field, "text": explain_country_field(dict(row), field)}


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
    ok, msg = update_country_field(
        name, field, value, admin_id=user.get("id") or user.get("telegram_id")
    )
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    _refresh_country_card(name)
    return {"ok": True, "message": msg}


@router.post("/country/{name}/research/start")
async def api_admin_research_start(
    name: str,
    body: dict[str, Any],
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Запустить исследование для любой страны (админ)."""
    tech_id = str((body or {}).get("tech_id") or "").strip()
    if not tech_id:
        raise HTTPException(status_code=400, detail="Нужен tech_id")
    from .research_service import start_research

    ok, msg, data = start_research(
        name, tech_id, actor_id=user.get("id") or user.get("telegram_id"), allow_secret=True
    )
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    data = data or {}
    published = False
    if (not data.get("secret")) or bool(data.get("known_to_all")):
        try:
            from core.research_publish import publish_research_start, research_topic_url
            from api.research_service import set_active_message_id

            message_id, published = await publish_research_start(
                None,
                name,
                tech_id,
                known_to_all=bool(data.get("known_to_all")),
            )
            set_active_message_id(
                name,
                tech_id,
                message_id,
                published=bool(published),
                topic_url=research_topic_url(),
            )
        except Exception:  # noqa: BLE001
            pass
    # Block 7: уведомление кураторам войны (не блокирует ответ)
    try:
        import asyncio

        from core.research_publish import notify_research_curators

        asyncio.create_task(
            notify_research_curators(None, name, tech_id, "start", ends_at=(data or {}).get("ends_at"))
        )
    except Exception:  # noqa: BLE001
        pass
    from core.research_publish import research_topic_url

    return {
        "ok": True,
        "message": msg,
        "country": name,
        "published": bool(published),
        "research_topic_url": research_topic_url(),
        **(data or {}),
    }


@router.post("/research/complete")
async def api_admin_research_complete(
    body: dict[str, Any],
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Мгновенно завершить активное исследование страны (только admin).

    Тело: {country, tech_id, deduct_cost: bool}. deduct_cost по умолчанию False.
    """
    body = body or {}
    country = str(body.get("country") or body.get("name") or "").strip()
    tech_id = str(body.get("tech_id") or "").strip()
    deduct_cost = bool(body.get("deduct_cost", False))
    if not country:
        raise HTTPException(status_code=400, detail="Нужен параметр country")
    if not tech_id:
        raise HTTPException(status_code=400, detail="Нужен параметр tech_id")
    try:
        from bot.news import _find_country_by_name_or_alias
        country = _find_country_by_name_or_alias(country) or country
    except Exception:  # noqa: BLE001
        pass
    from .research_service import complete_research_admin, set_active_message_id

    ok, msg, data = complete_research_admin(
        country,
        tech_id,
        deduct_cost=deduct_cost,
        actor_id=user.get("id") or user.get("telegram_id"),
        allow_secret=True,
    )
    if not ok:
        detail = msg
        low = msg.lower()
        status = 404 if ("не найдена" in low or "не найдено" in low or "не запущено" in low or "уже завершено" in low) else 400
        raise HTTPException(status_code=status, detail=detail)
    data = data or {}
    published = False
    if (not data.get("secret")) or bool(data.get("known_to_all")):
        try:
            from core.research_publish import publish_research_finish, research_topic_url

            mid, published = await publish_research_finish(
                None,
                country,
                tech_id,
                message_id=data.get("message_id"),
                known_to_all=bool(data.get("known_to_all")),
                published=data.get("published"),
            )
            if published:
                set_active_message_id(
                    country,
                    tech_id,
                    mid,
                    published=True,
                    topic_url=research_topic_url(),
                )
        except Exception:  # noqa: BLE001
            pass
    # Block 7: второе уведомление кураторам о завершении
    try:
        import asyncio

        from core.research_publish import notify_research_curators

        asyncio.create_task(notify_research_curators(None, country, tech_id, "finish"))
    except Exception:  # noqa: BLE001
        pass
    from core.research_publish import research_topic_url

    return {
        "ok": True,
        "message": msg,
        "country": country,
        "published": bool(published),
        "research_topic_url": research_topic_url(),
        **data,
    }


@router.post("/country/{name}/research/cancel")
def api_admin_research_cancel(
    name: str,
    body: dict[str, Any],
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Отменить исследование для любой страны (админ)."""
    tech_id = str((body or {}).get("tech_id") or "").strip()
    if not tech_id:
        raise HTTPException(status_code=400, detail="Нужен tech_id")
    from .research_service import cancel_research

    ok, msg, data = cancel_research(
        name, tech_id, actor_id=user.get("id") or user.get("telegram_id"), allow_secret=True
    )
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg, "country": name, **(data or {})}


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


# =====================================================================
# Block 1: действия разделов админки (карточки, анрег группировки,
# настройки, отчёт по токенам)
# =====================================================================

@router.post("/country/{name}/publish_card")
def api_admin_publish_country_card(
    name: str,
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Опубликовать/обновить карточку страны в теме карточек."""
    _refresh_country_card(name)
    return {"ok": True, "message": f"Карточка страны «{name}» опубликована"}


@router.post("/faction/{faction_id}/anreg")
def api_admin_faction_anreg(
    faction_id: int,
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Анрег группировки: status='invalid' (скрывается из списков)."""
    conn = _connect()
    try:
        row = conn.execute("SELECT id, name, status FROM factions WHERE id = ?", (faction_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Группировка не найдена")
        old_status = row["status"]
        conn.execute("UPDATE factions SET status = 'invalid' WHERE id = ?", (faction_id,))
        try:
            from bot.db import _now_iso
            conn.execute(
                "INSERT INTO changes_log (country_name, content, event_type, field, old_value, new_value, "
                "reason, entity, admin_id, created_at) VALUES (?, ?, 'admin_faction_anreg', 'status', ?, 'invalid', "
                "'admin_faction_anreg', 'faction', ?, ?)",
                (
                    row["name"],
                    f"[admin_faction_anreg] admin_id={user.get('id')}: {row['name']} {old_status} -> invalid",
                    str(old_status),
                    user.get("id"),
                    _now_iso(),
                ),
            )
        except Exception:  # noqa: BLE001
            pass
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "message": f"Группировка «{row['name']}» анрегнута (status=invalid)"}


@router.post("/faction/{faction_id}/publish_card")
def api_admin_publish_faction_card(
    faction_id: int,
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Опубликовать/обновить карточку группировки в теме карточек."""
    _refresh_faction_card(faction_id)
    return {"ok": True, "message": f"Карточка группировки #{faction_id} опубликована"}


@router.get("/settings")
def api_admin_settings_get(user: dict[str, Any] = Depends(get_admin_user)) -> dict[str, Any]:
    """Настройки бота (уведомления, авто-публикация)."""
    from bot.db import get_admin_settings

    s = get_admin_settings()
    return {
        "admin_notifications": str(s.get("admin_notifications", "1")),
        "auto_publish_cards": str(s.get("auto_publish_cards", "1")),
    }


@router.post("/settings")
def api_admin_settings_set(
    body: dict[str, Any],
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Изменить настройки бота: {key, value} или {admin_notifications, auto_publish_cards}."""
    from bot.db import get_admin_settings, set_admin_setting

    body = body or {}
    allowed = {"admin_notifications", "auto_publish_cards"}
    changed: list[str] = []
    for key in allowed:
        if key in body:
            val = "1" if str(body[key]) in ("1", "true", "True", "on", "yes") else "0"
            set_admin_setting(key, val)
            changed.append(key)
    if not changed:
        raise HTTPException(status_code=400, detail="Нет настроек для изменения")
    s = get_admin_settings()
    return {
        "ok": True,
        "message": "Настройки сохранены",
        "admin_notifications": str(s.get("admin_notifications", "1")),
        "auto_publish_cards": str(s.get("auto_publish_cards", "1")),
    }


@router.get("/tokens")
def api_admin_tokens(user: dict[str, Any] = Depends(get_admin_user)) -> dict[str, Any]:
    """Отчёт по токенам: агрегаты по маршрутам и последние записи."""
    conn = _connect()
    try:
        try:
            rows = conn.execute(
                "SELECT route, COUNT(*) AS calls, COALESCE(SUM(input_tokens), 0) AS tokens_in, "
                "COALESCE(SUM(output_tokens), 0) AS tokens_out, COALESCE(SUM(cached), 0) AS cached "
                "FROM token_usage GROUP BY route ORDER BY calls DESC"
            ).fetchall()
        except Exception:  # noqa: BLE001
            rows = []
        try:
            recent = conn.execute(
                "SELECT model, route, input_tokens, output_tokens, cached, timestamp "
                "FROM token_usage ORDER BY id DESC LIMIT 20"
            ).fetchall()
        except Exception:  # noqa: BLE001
            recent = []
    finally:
        conn.close()
    total = sum(int(r["tokens_in"] or 0) + int(r["tokens_out"] or 0) for r in rows)
    return {
        "by_route": [dict(r) for r in rows],
        "recent": [dict(r) for r in recent],
        "total_tokens": total,
    }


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


@router.get("/assistant/requests")
def api_admin_assistant_requests(
    user_id: int | None = None,
    date: str | None = None,
    limit: int = 50,
    offset: int = 0,
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Просмотр запросов/ответов ИИ-ассистента Web App (только для role=admin)."""
    from .assistant_chat import get_assistant_requests

    return get_assistant_requests(
        user_id=user_id,
        date=(date or "").strip() or None,
        limit=limit,
        offset=offset,
    )


# =====================================================================
# Блок 9: очередь заявок на технику/оружие и вердикт куратора
# =====================================================================
@router.get("/weapon-requests")
def api_admin_weapon_requests(
    status: str | None = None,
    request_type: str | None = None,
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Очередь заявок. Модератор — только просмотр (guard: view_weapon_requests)."""
    from core.weapon_requests import list_requests

    items = list_requests(status=status)
    if request_type:
        items = [x for x in items if x.get("request_type") == request_type]
    return {"requests": items, "can_review": bool(_can(user, "review_weapons"))}


@router.get("/weapon-requests/{request_id}")
def api_admin_weapon_request_get(
    request_id: int,
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    from core.weapon_requests import get_request

    req = get_request(request_id)
    if not req:
        raise HTTPException(status_code=404, detail="Заявка не найдена")
    return req


@router.post("/weapon-requests/{request_id}/review")
async def api_admin_weapon_request_review(
    request_id: int,
    body: dict[str, Any],
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Вердикт: approve/reject/rework/ban/info. Право review_weapons (куратор/верховный)."""
    from core.weapon_requests import review_request

    body = body or {}
    action = str(body.get("action") or body.get("status") or "").strip()
    comment = str(body.get("comment") or body.get("decision_comment") or "").strip()
    result = review_request(request_id, user, action, comment)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("message"))

    # Уведомление игроку и главе страны (с комментарием)
    try:
        from api.api import notify_user

        status_labels = {
            "approved": "✅ одобрена",
            "rejected": "❌ отклонена",
            "rework": "✏️ отправлена на доработку",
            "banned": "🚫 запрещена",
            "info_requested": "❓ запрошены сведения",
        }
        status_text = status_labels.get(result.get("status"), result.get("status"))
        text = (
            f"📋 Заявка #{request_id} «{result.get('title')}»: {status_text}.\n"
            f"Комментарий куратора: {comment or '—'}"
        )
        tg_id = result.get("notify_telegram_id")
        if tg_id:
            await notify_user(int(tg_id), text)
        # Глава страны
        country = result.get("country_name")
        if country:
            conn = _connect()
            try:
                row = conn.execute(
                    "SELECT owner_telegram_id FROM countries WHERE name = ?", (country,)
                ).fetchone()
                head_id = row["owner_telegram_id"] if row else None
            finally:
                conn.close()
            if head_id and head_id != tg_id:
                await notify_user(int(head_id), f"🏴 {country}: " + text)
    except Exception:  # noqa: BLE001
        pass

    return result


def _can(user: dict[str, Any], permission: str) -> bool:
    try:
        from core.roles import has_permission

        return has_permission(user, permission)
    except Exception:  # noqa: BLE001
        return False


# =====================================================================
# Блок 10: лимиты построек и ручная правка зданий
# =====================================================================
@router.get("/building-limits")
def api_admin_building_limits_get(
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    from core.building_limits import (
        BUILDING_CATALOG,
        LIMITS_DRAFT,
        SETTLEMENT_TYPES,
        SETTLEMENT_TYPE_LABELS,
        get_limits_overrides,
    )

    overrides = get_limits_overrides()
    limits: dict[str, dict[str, int]] = {}
    for btype, row in LIMITS_DRAFT.items():
        limits[btype] = {}
        for idx, stype in enumerate(SETTLEMENT_TYPES):
            val = row[idx]
            if (stype, btype) in overrides:
                val = overrides[(stype, btype)]
            limits[btype][stype] = int(val)
    return {
        "settlement_types": [{"id": s, "label": SETTLEMENT_TYPE_LABELS[s]} for s in SETTLEMENT_TYPES],
        "limits": limits,
        "catalog": BUILDING_CATALOG,
        "draft": True,
    }


@router.put("/building-limits")
def api_admin_building_limits_set(
    body: dict[str, Any],
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Изменить лимит: {settlement_type, building_type, limit}."""
    from core.building_limits import set_limit_override

    body = body or {}
    stype = str(body.get("settlement_type") or "").strip()
    btype = str(body.get("building_type") or "").strip()
    try:
        limit = int(body.get("limit"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="limit должен быть числом")
    if not stype or not btype:
        raise HTTPException(status_code=400, detail="Нужны settlement_type и building_type")
    set_limit_override(stype, btype, limit, user.get("telegram_id") or user.get("id"))
    try:
        from bot.db import save_change_log

        save_change_log(
            country_name=None,
            content=f"[admin_building_limit] {stype}/{btype} = {limit} (admin_id={user.get('telegram_id')})",
            event_type="admin_building_limit",
            field="building_limits",
            old_value=None,
            new_value=f"{stype}/{btype}={limit}",
            reason="admin_building_limit",
            admin_id=user.get("telegram_id"),
        )
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "message": "Лимит обновлён"}


@router.post("/country/{name}/buildings")
def api_admin_country_buildings_edit(
    name: str,
    body: dict[str, Any],
    user: dict[str, Any] = Depends(get_admin_user),
) -> dict[str, Any]:
    """Ручная правка зданий пункта: {settlement, building_type, action}."""
    from core.building_limits import admin_settle_building

    body = body or {}
    settlement = str(body.get("settlement") or "").strip()
    btype = str(body.get("building_type") or "").strip()
    action = str(body.get("action") or "add_built").strip()
    if not settlement or not btype:
        raise HTTPException(status_code=400, detail="Нужны settlement и building_type")
    result = admin_settle_building(
        name, settlement, btype, action,
        admin_id=user.get("telegram_id") or user.get("id"),
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("message"))
    return result
