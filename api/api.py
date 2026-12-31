"""
Основные роуты FastAPI для WARLORD RP Web App.
"""
from __future__ import annotations

import sys
from pathlib import Path

# Добавляем корень проекта в sys.path для надёжных импортов независимо от рабочей папки
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from typing import Any

from bot.config import ADMIN_ID, WARLORD_WAR_BOT_TOKEN

from fastapi import FastAPI, Depends, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from api.auth import (
    SESSION_TTL_SECONDS,
    verify_session,
    login_user,
    logout_user,
    register_user,
    admin_login,
    is_admin,
)
from api.admin import router as admin_router
from api.db_countries import (
    create_country,
    delete_country,
    update_country_field,
)
from api.db_users import (
    get_active_countries,
    get_country_by_name,
    get_active_factions,
    get_faction_for_user,
)
from api.db_tops import create_top, delete_top, edit_top, get_all_tops, get_top_entries, get_project_stats
from api.db_init import init_db

app = FastAPI(title="Warlord RP Web API")

# CORS — позволяет веб-приложению делать запросы к API
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _extract_request_token(request: Request) -> str | None:
    token = request.cookies.get("session_token")
    if not token:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.lower().startswith("bearer "):
            token = auth_header.split(" ", 1)[1].strip()
    return token or None


def _request_is_https(request: Request | None) -> bool:
    """HTTPS-запрос напрямую или через прокси (Railway X-Forwarded-Proto)."""
    if request is None:
        return True
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or proto == "https"


def _set_session_cookie(response: Response, token: str, request: Request | None = None) -> None:
    response.set_cookie(
        key="session_token",
        value=token,
        httponly=True,
        secure=_request_is_https(request),
        samesite="lax",
        max_age=SESSION_TTL_SECONDS,
        path="/",
    )


@app.middleware("http")
async def sliding_session_middleware(request: Request, call_next):
    """Sliding-сессия: активный пользователь получает cookie с новым сроком 24ч."""
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        token = _extract_request_token(request)
        if token:
            if response.status_code == 401:
                response.delete_cookie("session_token", path="/")
            elif response.status_code < 400 and verify_session(token):
                _set_session_cookie(response, token, request)
    return response

# Инициализация таблиц БД
init_db()

# Подключаем админ-роутер
app.include_router(admin_router)

# Глобальная ссылка на бота (устанавливается из bot.main при запуске)
bot_instance = None

# Глобальная ссылка на военного бота (устанавливается из bot.war_bot при запуске)
war_bot_instance = None


async def notify_user(telegram_id: int, text: str) -> None:
    """Отправить уведомление пользователю через бота (с учётом его настроек)."""
    try:
        from bot.db import get_user_settings
        if get_user_settings(telegram_id).get("notifications", "1") != "1":
            return
    except Exception:
        pass
    if bot_instance:
        import asyncio
        try:
            await bot_instance.send_message(telegram_id, text, parse_mode="HTML")
        except Exception as e:
            import logging
            logging.getLogger("warlord.api").warning(f"Не удалось отправить уведомление пользователю {telegram_id}: {e}")


async def notify_admin(text: str) -> None:
    """Отправить уведомление админу через военного бота (с учётом настроек)."""
    try:
        from bot.db import get_admin_settings
        if get_admin_settings().get("admin_notifications", "1") != "1":
            return
    except Exception:
        pass
    if war_bot_instance:
        import asyncio
        try:
            await war_bot_instance.send_message(ADMIN_ID, text, parse_mode="HTML")
        except Exception as e:
            import logging
            logging.getLogger("warlord.api").warning(f"Не удалось отправить уведомление админу: {e}")


@app.post("/api/login")
def api_login(body: dict, response: Response, request: Request):
    """Вход пользователя по login (telegram_id или @username) и паролю."""
    login = body.get("login", "").strip()
    password = body.get("password", "")
    if not login or not password:
        raise HTTPException(status_code=400, detail="Нужен login и password")
    try:
        data = login_user(login, password)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Внутренняя ошибка сервера: {str(e)}")
    # Устанавливаем httpOnly cookie с токеном (TTL 24 часа, продлевается при активности)
    _set_session_cookie(response, data["token"], request)
    return {
        "ok": True,
        "user_id": data["user_id"],
        "telegram_id": data["telegram_id"],
        "telegram_username": data.get("telegram_username"),
        "role": data["role"],
        "country_name": data.get("country_name"),
        "faction_name": data.get("faction_name"),
        "is_confirmed": data.get("is_confirmed"),
    }


@app.post("/api/register")
async def api_register(body: dict):
    """Регистрация пользователя. Создаёт заявку на подтверждение админу."""
    login = body.get("login", "").strip()
    password = body.get("password", "")
    entity_type = "faction" if str(body.get("entity_type") or "country").strip().lower() == "faction" else "country"
    country_name = str(body.get("country_name") or body.get("entity_name") or body.get("faction_name") or "").strip()
    if not login or not password or not country_name:
        raise HTTPException(status_code=400, detail="Нужен login, password и страна или группировка")
    if len(password) < 6:
        raise HTTPException(status_code=400, detail="Пароль должен быть минимум 6 символов")

    # Проверка капчи-примера: a и b в диапазоне 1–10, ответ должен быть равен a + b
    try:
        captcha_a = int(body.get("captcha_a"))
        captcha_b = int(body.get("captcha_b"))
        captcha_answer = int(body.get("captcha_answer"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Неверный ответ на пример")
    if not (1 <= captcha_a <= 10 and 1 <= captcha_b <= 10) or captcha_answer != captcha_a + captcha_b:
        raise HTTPException(status_code=400, detail="Неверный ответ на пример")

    try:
        result = register_user(login, password, country_name, entity_type=entity_type)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Внутренняя ошибка сервера: {str(e)}")

    # Уведомляем админа о новой заявке через военного бота
    entity_label = "Группировка" if entity_type == "faction" else "Страна"
    admin_reg_text = (
        f"📥 <b>Новая заявка на регистрацию</b>\n\n"
        f"Telegram ID: {result.get('telegram_id', '—')}\n"
        f"Username: {result.get('telegram_username', '—')}\n"
        f"{entity_label}: {country_name}\n\n"
        f"Одобрить через админ-панель сайта или бота."
    )
    try:
        from bot.db import get_admin_settings
        admin_notifications_on = get_admin_settings().get("admin_notifications", "1") == "1"
    except Exception:
        admin_notifications_on = True
    if war_bot_instance and admin_notifications_on:
        import asyncio
        try:
            asyncio.create_task(war_bot_instance.send_message(
                ADMIN_ID,
                admin_reg_text,
                parse_mode="HTML"
            ))
        except Exception as e:
            import logging
            logging.getLogger("warlord.api").warning(f"Не удалось отправить уведомление админу: {e}")
    elif bot_instance and admin_notifications_on:
        # Фолбэк на основного бота, если военного нет
        import asyncio
        try:
            asyncio.create_task(bot_instance.send_message(
                ADMIN_ID,
                admin_reg_text,
                parse_mode="HTML"
            ))
        except Exception as e:
            import logging
            logging.getLogger("warlord.api").warning(f"Не удалось отправить уведомление админу: {e}")

    return {"ok": True, **result}


@app.post("/api/admin/login")
def api_admin_login(body: dict, response: Response, request: Request):
    """Вход администратора по паролю из .env (WARLORD_ADMIN_PASSWORD)."""
    password = body.get("password", "")
    if not password:
        raise HTTPException(status_code=400, detail="Нужен password")
    try:
        data = admin_login(password)
    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Внутренняя ошибка сервера: {str(e)}")
    _set_session_cookie(response, data["token"], request)
    return {
        "ok": True,
        "role": data["role"],
        "telegram_id": data["telegram_id"],
        "token": data["token"],
    }


@app.get("/api/me")
def api_me(request: Request):
    """Получить данные текущего пользователя."""
    token = _extract_request_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="Не авторизован")
    user = verify_session(token)
    if not user:
        raise HTTPException(status_code=401, detail="Сессия истекла")
    try:
        from core.roles import permissions_for_user, role_label

        perms = permissions_for_user(user)
        role_label_text = role_label(user.get("role"))
    except Exception:  # noqa: BLE001
        perms = []
        role_label_text = str(user.get("role") or "")
    return {
        "user_id": user["id"],
        "telegram_id": user["telegram_id"],
        "role": user["role"],
        "role_label": role_label_text,
        "permissions": perms,
        "country_name": user.get("country_name"),
        "faction_name": user.get("faction_name"),
        "entity_type": user.get("entity_type"),
        "is_confirmed": user.get("is_confirmed"),
    }


# Поля, которых не должно быть в карточке/JSON группировки (блок 1)
_FACTION_FORBIDDEN_KEYS = (
    "population",
    "population_capacity",
    "happiness",
    "war_support",
    "support_war",
    "support_gov",
)


def _public_faction(faction: dict[str, Any] | None) -> dict[str, Any]:
    """Очистить данные группировки от населения/счастья/поддержки войны."""
    if not faction:
        return {}
    data = dict(faction)
    for key in _FACTION_FORBIDDEN_KEYS:
        data.pop(key, None)
    return data


def _get_request_user(request: Request) -> dict[str, Any]:
    """Проверить сессию (JWT-cookie) и вернуть текущего пользователя."""
    token = _extract_request_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="Не авторизован")
    user = verify_session(token)
    if not user:
        raise HTTPException(status_code=401, detail="Сессия истекла")
    return user


def _get_country_for_user(user: dict[str, Any]) -> dict[str, Any] | None:
    """Найти страну пользователя по country_name или owner_telegram_id."""
    country_name = str(user.get("country_name") or "").strip()
    if country_name:
        country = get_country_by_name(country_name)
        if country:
            return dict(country)

    telegram_id = user.get("telegram_id")
    if telegram_id is None:
        return None
    from bot.config import DATABASE_PATH
    import sqlite3

    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    try:
        row = conn.execute(
            "SELECT * FROM countries WHERE owner_telegram_id = ? "
            "ORDER BY CASE WHEN status = 'active' THEN 0 ELSE 1 END, id LIMIT 1",
            (telegram_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def _resolve_target_country(user: dict[str, Any], country_name: str | None = None) -> dict[str, Any]:
    """Целевая страна запроса: игроку — только своя, админу (role=admin) — любая по имени."""
    requested = str(country_name or "").strip()
    if requested:
        if is_admin(user):
            country = get_country_by_name(requested)
            if not country:
                raise HTTPException(status_code=404, detail="Страна не найдена")
            return dict(country)
        own = _get_country_for_user(user)
        if not own:
            raise HTTPException(status_code=404, detail="Страна не привязана")
        if str(own.get("name") or "").strip().casefold() != requested.casefold():
            raise HTTPException(status_code=403, detail="Доступ только к своей стране")
        return own
    country = _get_country_for_user(user)
    if not country:
        raise HTTPException(status_code=404, detail="Страна не привязана")
    return country


@app.get("/api/my_country")
@app.get("/api/country/my")
def api_my_country(request: Request, include: str | None = None, country: str | None = None):
    """Вернуть страну текущего пользователя (админу можно ?country=любая)."""
    user = _get_request_user(request)
    target = _resolve_target_country(user, country)
    result = dict(target)
    if include and "breakdown" in str(include).lower():
        from api.breakdown import build_country_breakdown
        result["breakdown"] = build_country_breakdown(result)
    return result


# =====================================================================
# Исследования (дерево, старт, отмена)
# =====================================================================

def _user_owns_country(user: dict[str, Any], country: dict[str, Any]) -> bool:
    if not user or not country:
        return False
    if str(user.get("country_name") or "").strip().casefold() == str(country.get("name") or "").strip().casefold():
        return True
    return user.get("telegram_id") is not None and country.get("owner_telegram_id") == user.get("telegram_id")


def _assert_can_act_on_country(user: dict[str, Any], country: dict[str, Any], permission: str) -> None:
    """Игровое изменение страны — только владелец или роль с правом (supreme).

    Куратор/модератор могут смотреть, но не менять экономику/исследования чужой
    страны (блок 6). Владелец своей страны действует без админ-права.
    """
    if _user_owns_country(user, country):
        return
    try:
        from core.roles import has_permission

        if has_permission(user, permission):
            return
    except Exception:  # noqa: BLE001
        pass
    raise HTTPException(status_code=403, detail="Изменять эту страну может только её владелец или верховный администратор")


def _can_view_all_secrets(user: dict[str, Any]) -> bool:
    """Секретные исследования/ОЯТ: верховный и куратор войны (не модератор)."""
    try:
        from core.roles import ROLE_CURATOR, ROLE_SUPREME, normalize_role

        return normalize_role(user.get("role")) in (ROLE_SUPREME, ROLE_CURATOR)
    except Exception:  # noqa: BLE001
        return False


def _filter_secret_tree(tree: dict[str, Any]) -> dict[str, Any]:
    """Убрать секретные узлы/активности из дерева (для модератора на чужой стране)."""
    try:
        from core.research import get_tech

        def is_secret_id(tid: Any) -> bool:
            t = get_tech(str(tid or ""))
            return bool(t and t.get("secret"))

        for branch in tree.get("branches") or []:
            branch["nodes"] = [n for n in (branch.get("nodes") or []) if not n.get("secret")]
        tree["active"] = [a for a in (tree.get("active") or []) if not is_secret_id(a.get("tech_id"))]
        tree["completed"] = [tid for tid in (tree.get("completed") or []) if not is_secret_id(tid)]
        tree["unlocked"] = [u for u in (tree.get("unlocked") or []) if not is_secret_id(u.get("tech_id"))]
        tree["rockets"] = [r for r in (tree.get("rockets") or []) if not (isinstance(r, dict) and r.get("secret"))]
        tree["include_secret"] = False
    except Exception:  # noqa: BLE001
        pass
    return tree


@app.get("/api/research/tree")
def api_research_tree(request: Request, country: str | None = None):
    """Дерево исследований со статусами для своей страны (админу — для любой ?country=)."""
    user = _get_request_user(request)
    target = _resolve_target_country(user, country)
    from api.research_service import get_research_tree

    can_all_secret = _can_view_all_secrets(user)
    is_owner = _user_owns_country(user, target)
    tree = get_research_tree(str(target["name"]), include_secret=can_all_secret)
    if not tree:
        raise HTTPException(status_code=404, detail="Страна не найдена")
    # Модератор (и любой не-владелец без роли куратора) не видит ОЯТ даже для
    # страны из allowed_countries при админском просмотре.
    if not can_all_secret and not is_owner:
        tree = _filter_secret_tree(tree)
    from core.research_publish import research_topic_url

    tree["research_topic_url"] = research_topic_url()
    return tree


@app.post("/api/research/start")
async def api_research_start(request: Request, body: dict | None = None):
    """Запустить исследование: слоты < 2, бюджет, требования; changes_log reason=research_start."""
    user = _get_request_user(request)
    body = body or {}
    tech_id = str(body.get("tech_id") or "").strip()
    if not tech_id:
        raise HTTPException(status_code=400, detail="Нужен tech_id")
    target = _resolve_target_country(user, body.get("country"))
    # Старт исследования меняет бюджет/слоты: только владелец или supreme.
    _assert_can_act_on_country(user, target, "manage_research")
    # Секретные исследования через пользовательский API может стартовать только
    # верховный администратор (куратор/модератор — только просмотр, блок 6/8).
    try:
        from core.roles import has_permission

        can_manage_research = has_permission(user, "manage_research")
    except Exception:  # noqa: BLE001
        can_manage_research = bool(is_admin(user) and user.get("role") == "admin")
    from api.research_service import start_research

    ok, msg, data = start_research(
        str(target["name"]),
        tech_id,
        actor_id=user.get("id") or user.get("telegram_id"),
        allow_secret=can_manage_research,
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
                str(target["name"]),
                tech_id,
                known_to_all=bool(data.get("known_to_all")),
            )
            set_active_message_id(
                str(target["name"]),
                tech_id,
                message_id,
                published=bool(published),
                topic_url=research_topic_url(),
            )
        except Exception as exc:  # noqa: BLE001
            import logging

            logging.getLogger("api.research").warning("Публикация старта исследования: %s", exc)
    # Block 7: уведомление кураторам войны в ЛС (не блокирует ответ)
    try:
        import asyncio

        from core.research_publish import notify_research_curators

        asyncio.create_task(
            notify_research_curators(
                bot_instance,
                str(target["name"]),
                tech_id,
                "start",
                ends_at=(data or {}).get("ends_at"),
            )
        )
    except Exception:  # noqa: BLE001
        pass
    from core.research_publish import research_topic_url

    return {
        "ok": True,
        "message": msg,
        "country": target["name"],
        "published": bool(published),
        "research_topic_url": research_topic_url(),
        **(data or {}),
    }


@app.post("/api/research/cancel")
async def api_research_cancel(request: Request, body: dict | None = None):
    """Отменить исследование: прогресс сбрасывается, деньги не возвращаются."""
    user = _get_request_user(request)
    body = body or {}
    tech_id = str(body.get("tech_id") or "").strip()
    if not tech_id:
        raise HTTPException(status_code=400, detail="Нужен tech_id")
    target = _resolve_target_country(user, body.get("country"))
    _assert_can_act_on_country(user, target, "manage_research")
    from api.research_service import cancel_research

    try:
        from core.roles import has_permission

        can_manage_research = has_permission(user, "manage_research")
    except Exception:  # noqa: BLE001
        can_manage_research = False
    ok, msg, data = cancel_research(
        str(target["name"]),
        tech_id,
        actor_id=user.get("id") or user.get("telegram_id"),
        allow_secret=can_manage_research,
    )
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    from core.research_publish import research_topic_url

    return {
        "ok": True,
        "message": msg,
        "country": target["name"],
        "research_topic_url": research_topic_url(),
        **(data or {}),
    }


@app.get("/api/research/rockets")
async def api_research_rockets(request: Request, country: str | None = None):
    """Список именных ракет страны (свои для владельца, для админа — любые)."""
    user = _get_request_user(request)
    target = _resolve_target_country(user, country)
    from api.research_service import list_rockets

    rockets = list_rockets(
        str(target["name"]),
        include_secret=_can_view_all_secrets(user) or _user_owns_country(user, target),
    )
    return {"ok": True, "country": target["name"], "rockets": rockets}


@app.post("/api/research/rocket/create")
async def api_research_rocket_create(request: Request, body: dict | None = None):
    """Создать именную ракету (проверка названия через LLM, лимит vh ≤20)."""
    user = _get_request_user(request)
    body = body or {}
    target = _resolve_target_country(user, body.get("country"))
    from api.research_service import create_rocket

    ok, msg, data = await create_rocket(
        str(target["name"]),
        str(body.get("name") or ""),
        str(body.get("class") or ""),
        secret=bool(body.get("secret", False)),
        known_to_all=bool(body.get("known_to_all", False)),
        actor_id=user.get("id") or user.get("telegram_id"),
        allow_secret=is_admin(user),
    )
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg, **(data or {})}


@app.post("/api/research/rocket/{tech_id}/upgrade")
async def api_research_rocket_upgrade(request: Request, tech_id: str, body: dict | None = None):
    """Модернизация именной ракеты (range?/warhead?/class?)."""
    user = _get_request_user(request)
    body = body or {}
    target = _resolve_target_country(user, body.get("country"))
    from api.research_service import upgrade_rocket_record

    ok, msg, data = upgrade_rocket_record(str(target["name"]), tech_id, body)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg, **(data or {})}


@app.post("/api/research/fuel/upgrade")
async def api_research_fuel_upgrade(request: Request, body: dict | None = None):
    """Начать исследование топлива (узлы ms_fuel_* из ветки missiles)."""
    user = _get_request_user(request)
    body = body or {}
    target = _resolve_target_country(user, body.get("country"))
    from api.research_service import start_fuel_research

    tech_id = body.get("tech_id")
    ok, msg, data = start_fuel_research(str(target["name"]), tech_id)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg, **(data or {})}


@app.get("/api/my_faction")
@app.get("/api/faction/my")
async def api_my_faction(request: Request):
    """Вернуть группировку текущего пользователя (по faction_name или owner_telegram_id)."""
    user = _get_request_user(request)
    faction = get_faction_for_user(user)
    if not faction:
        raise HTTPException(status_code=404, detail="Группировка не привязана")
    result = dict(faction)
    try:
        from bot.news import summarize_faction_news

        summary = await summarize_faction_news(str(result.get("name") or ""))
    except Exception as e:  # noqa: BLE001
        import logging

        logging.getLogger("warlord.api").warning("Не удалось получить пересказ группировки: %s", e)
        summary = ""
    if not summary or summary == "пересказ недоступен":
        summary = str(result.get("description") or "").strip() or "нет новых новостей"
    result["summary"] = summary
    return _public_faction(result)


@app.get("/api/factions")
def api_factions():
    """Вернуть список активных группировок (для выбора при регистрации)."""
    factions = get_active_factions()
    return {"factions": [_public_faction(dict(f)) for f in factions]}


@app.get("/api/faction/recruit/options")
def api_faction_recruit_options(request: Request):
    """Варианты набора группировки и их доступность (кулдаун/лимит)."""
    user = _get_request_user(request)
    faction = get_faction_for_user(user)
    if not faction:
        raise HTTPException(status_code=404, detail="Группировка не привязана")
    from core.faction_recruit import list_recruit_options

    return {
        "faction": _public_faction(dict(faction)),
        "options": list_recruit_options(int(faction["id"])),
    }


@app.post("/api/faction/recruit")
async def api_faction_recruit(request: Request, body: dict | None = None):
    """Набор войск группировки без населения (блок 3): листовки +1, призыв +2."""
    user = _get_request_user(request)
    body = body or {}
    faction = get_faction_for_user(user)
    if not faction:
        raise HTTPException(status_code=404, detail="Группировка не привязана")
    from core.faction_recruit import recruit_faction

    result = recruit_faction(
        int(faction["id"]),
        str(faction.get("name") or ""),
        str(body.get("recruit_type") or body.get("type") or "volunteers"),
        source="webapp",
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("message") or "Набор отклонён")
    try:
        from bot.news import _publish_faction_card_update

        if bot_instance is not None:
            await _publish_faction_card_update(bot_instance, str(faction.get("name")))
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, **result, "faction": _public_faction(dict(faction))}


# =====================================================================
# Блок 9: заявки на технику/оружие (игровая часть)
# =====================================================================
@app.post("/api/weapon-requests")
def api_weapon_request_create(request: Request, body: dict | None = None):
    """Подать заявку на технику/оружие/автоматы (привязка к исследованию)."""
    user = _get_request_user(request)
    body = body or {}
    rtype = str(body.get("request_type") or body.get("type") or "").strip().lower()
    if rtype not in ("vehicle", "weapon", "firearm"):
        raise HTTPException(status_code=400, detail="Выберите тип заявки: vehicle/weapon/firearm")
    tech_id = str(body.get("tech_id") or "").strip()
    research_name = str(body.get("research_name") or "").strip()
    if tech_id:
        try:
            from core.research import get_tech

            tech = get_tech(tech_id)
            if not tech:
                raise HTTPException(status_code=400, detail="Исследование (tech_id) не найдено")
            research_name = research_name or str(tech.get("name") or "")
        except HTTPException:
            raise
        except Exception:  # noqa: BLE001
            pass
    else:
        raise HTTPException(status_code=400, detail="Заявка привязывается к исследованию: нужен tech_id")

    # Страна/группировка заявителя. Чужую страну в заявке может указать только
    # админ с правом управления; игрок — только свою (проверка через resolve).
    requested_country = str(body.get("country") or body.get("country_name") or "").strip() or None
    faction_name = str(body.get("faction") or body.get("faction_name") or "").strip() or None
    country_name = None
    own_faction = get_faction_for_user(user)
    if requested_country:
        target_country = _resolve_target_country(user, requested_country)
        if not _user_owns_country(user, target_country):
            try:
                from core.roles import has_permission

                if not has_permission(user, "manage_countries"):
                    raise HTTPException(status_code=403, detail="Подача заявки возможна только от своей страны")
            except HTTPException:
                raise
        country_name = str(target_country.get("name"))
    else:
        own_country = _get_country_for_user(user)
        if own_country:
            country_name = str(own_country.get("name"))
        elif own_faction:
            faction_name = faction_name or str(own_faction.get("name"))
            country_name = str(own_faction.get("base_country") or own_faction.get("depends_on_country") or "") or None
    if faction_name and not requested_country and not own_faction:
        # Явно указанная чужая группировка — только админ
        if not is_admin(user):
            raise HTTPException(status_code=403, detail="Нельзя подать заявку от чужой группировки")
    if not country_name and not faction_name:
        raise HTTPException(status_code=400, detail="Не определена страна или группировка заявителя")

    fields = body.get("fields") if isinstance(body.get("fields"), dict) else {
        k: v for k, v in body.items()
        if k not in ("request_type", "type", "tech_id", "research_name", "country",
                     "country_name", "faction", "faction_name", "secret")
    }
    title = str(body.get("title") or fields.get("title") or "").strip()
    secret = bool(body.get("secret"))

    from core.weapon_requests import create_request

    result = create_request(
        country_name=country_name,
        faction_name=faction_name,
        owner_telegram_id=user.get("telegram_id"),
        tech_id=tech_id,
        research_name=research_name,
        request_type=rtype,
        title=title,
        fields=fields,
        secret=secret,
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail={
            "message": "Заявка не принята",
            "errors": result.get("errors") or [],
            "abuse": result.get("abuse") or [],
        })
    return {"ok": True, "id": result["id"], "status": result["status"],
            "abuse_flags": result.get("abuse") or [],
            "message": "Заявка отправлена на проверку куратору"}


@app.get("/api/weapon-requests/mine")
def api_weapon_requests_mine(request: Request):
    """Мои заявки (страна/группировка/владелец)."""
    user = _get_request_user(request)
    from core.weapon_requests import list_requests

    country_name = user.get("country_name")
    faction_name = user.get("faction_name")
    items = list_requests(
        country_name=country_name or None,
        faction_name=faction_name or None,
        owner_telegram_id=user.get("telegram_id") if not (country_name or faction_name) else None,
    )
    # Если привязана страна/фракция — показываем все заявки этой сущности;
    # иначе только личные.
    if not (country_name or faction_name):
        items = list_requests(owner_telegram_id=user.get("telegram_id"))
    return {"requests": items}


@app.post("/api/weapon-requests/{request_id}/resubmit")
def api_weapon_request_resubmit(request_id: int, request: Request, body: dict | None = None):
    """Повторная подача после доработки (версия ², ³...)."""
    user = _get_request_user(request)
    body = body or {}
    fields = body.get("fields") if isinstance(body.get("fields"), dict) else body
    from core.weapon_requests import resubmit_request

    result = resubmit_request(
        request_id,
        owner_telegram_id=user.get("telegram_id"),
        fields=fields or {},
        title=body.get("title"),
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("errors") or result.get("message"))
    return result


# =====================================================================
# Блок 10: постройки в населённых пунктах
# =====================================================================
@app.get("/api/buildings/catalog")
def api_buildings_catalog(request: Request, country: str | None = None):
    """Каталог построек, лимиты и слоты выбранной страны."""
    user = _get_request_user(request)
    target = _resolve_target_country(user, country)
    from core.building_limits import (
        BUILDING_CATALOG,
        building_slots_view,
        settlement_construction_view,
    )

    slots = building_slots_view(target)
    stl = settlement_construction_view(target)
    return {
        "catalog": BUILDING_CATALOG,
        "settlements": slots,
        "settlement_catalog": stl["catalog"],
        "settlement_construction": stl["settlement_construction"],
        "road_construction": stl["road_construction"],
        "roads": stl["roads"],
        "settlement_limit": stl["limit"],
        "global_concurrent_limit": 3,
        "draft": True,
    }


@app.get("/api/buildings/slots")
def api_buildings_slots(request: Request, country: str | None = None):
    user = _get_request_user(request)
    target = _resolve_target_country(user, country)
    from core.building_limits import building_slots_view

    return {"country": target.get("name"), "settlements": building_slots_view(target)}


@app.post("/api/buildings/buy")
def api_buildings_buy(request: Request, body: dict | None = None):
    """Купить/начать стройку в выбранном населённом пункте."""
    user = _get_request_user(request)
    body = body or {}
    target = _resolve_target_country(user, body.get("country"))
    _assert_can_act_on_country(user, target, "manage_countries")
    settlement = str(body.get("settlement") or body.get("settlement_name") or "").strip()
    btype = str(body.get("building_type") or body.get("type") or "").strip()
    if not settlement or not btype:
        raise HTTPException(status_code=400, detail="Нужны settlement и building_type")
    from core.building_limits import purchase_building

    result = purchase_building(
        str(target["name"]),
        settlement,
        btype,
        admin_id=user.get("telegram_id") if is_admin(user) else None,
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("message") or "Покупка отклонена")
    return result


@app.post("/api/settlements/build")
def api_settlement_build(request: Request, body: dict | None = None):
    """Основать новый населённый пункт или построить трассу (правила [7])."""
    user = _get_request_user(request)
    body = body or {}
    target = _resolve_target_country(user, body.get("country"))
    _assert_can_act_on_country(user, target, "manage_countries")
    kind = str(body.get("kind") or body.get("settlement_type") or "").strip()
    name = str(body.get("name") or "").strip()
    from core.building_limits import purchase_settlement

    result = purchase_settlement(
        str(target["name"]),
        kind,
        name,
        admin_id=user.get("telegram_id") if is_admin(user) else None,
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("message") or "Строительство отклонено")
    return result


@app.get("/api/faction/buildings")
def api_faction_buildings(request: Request):
    """Военные объекты базы группировки (привязка к текстовому полю base)."""
    user = _get_request_user(request)
    faction = get_faction_for_user(user)
    if not faction:
        raise HTTPException(status_code=404, detail="Группировка не привязана")
    from core.building_limits import (
        BUILDING_CATALOG,
        faction_base_name,
        list_faction_buildings,
    )

    fid = int(faction["id"])
    return {
        "faction": _public_faction(dict(faction)),
        "base_name": faction_base_name(dict(faction)),
        "buildings": list_faction_buildings(fid),
        "catalog": {k: v for k, v in BUILDING_CATALOG.items() if v.get("category") == "military"},
        "concurrent_limit": 3,
    }


@app.post("/api/faction/buildings/buy")
async def api_faction_building_buy(request: Request, body: dict | None = None):
    """Купить военный объект для базы группировки."""
    user = _get_request_user(request)
    body = body or {}
    faction = get_faction_for_user(user)
    if not faction:
        raise HTTPException(status_code=404, detail="Группировка не привязана")
    btype = str(body.get("building_type") or body.get("type") or "").strip()
    if not btype:
        raise HTTPException(status_code=400, detail="Нужен building_type")
    from core.building_limits import purchase_faction_building

    result = purchase_faction_building(
        int(faction["id"]),
        btype,
        admin_id=user.get("telegram_id") if is_admin(user) else None,
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("message") or "Покупка отклонена")
    try:
        from bot.news import _publish_faction_card_update

        if bot_instance is not None:
            await _publish_faction_card_update(bot_instance, str(faction.get("name")))
    except Exception:  # noqa: BLE001
        pass
    return result


@app.get("/api/countries")
def api_countries():
    """Вернуть список всех активных стран (для выбора при регистрации)."""
    countries = get_active_countries()
    return {"countries": [dict(c) for c in countries]}


@app.get("/api/country/{name}")
def api_get_country_by_name(name: str):
    """Получить страну по имени (для админ-панели и дашборда)."""
    country = get_country_by_name(name)
    if not country:
        raise HTTPException(status_code=404, detail="Страна не найдена")
    return country


@app.get("/api/country/{name}/breakdown")
def api_country_breakdown(name: str):
    """Пояснения к показателям страны: из чего складывается цифра и как растёт."""
    from api.breakdown import build_country_breakdown

    country = get_country_by_name(name)
    if not country:
        raise HTTPException(status_code=404, detail="Страна не найдена")
    return build_country_breakdown(dict(country))


def _tops_with_entries(entity: str | None = None) -> list[dict]:
    tops = get_all_tops(entity) if entity else get_all_tops()
    for top in tops:
        top["items"] = get_top_entries(top["id"])
    return tops


@app.get("/api/tops")
def api_tops(entity: str | None = None, entity_type: str | None = None):
    """Список кастомных топов с записями; ?entity=faction — только группировки."""
    return _tops_with_entries(entity or entity_type)


@app.get("/api/faction_tops")
def api_faction_tops():
    """Список топов группировок с записями (алиас /api/tops?entity=faction)."""
    return _tops_with_entries("faction")


@app.get("/api/top/{top_id}")
def api_top_by_id(top_id: int):
    """Данные топа по id: описание, entity_type и отсортированные записи."""
    tops = get_all_tops()
    top = next((t for t in tops if t["id"] == top_id), None)
    if not top:
        raise HTTPException(status_code=404, detail="Топ не найден")
    top["items"] = get_top_entries(top_id)
    return top


@app.post("/api/ai")
async def api_ai(request: Request, body: dict | None = None):
    """Block 7–8: ИИ-ассистент с поиском по БД, лимитом 5 запросов/мин и кэшем повторов."""
    body = body or {}
    question = str(body.get("question") or body.get("q") or body.get("message") or "").strip()
    if not question:
        raise HTTPException(status_code=400, detail="Нужен вопрос")

    user_id: Any = None
    token = _extract_request_token(request)
    if token:
        session_user = verify_session(token)
        if session_user:
            user_id = session_user.get("id") or session_user.get("telegram_id")
    if user_id in (None, ""):
        for key in ("user_id", "telegram_id"):
            if body.get(key) not in (None, ""):
                user_id = body.get(key)
                break
    if user_id in (None, ""):
        forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
        host = forwarded or (request.client.host if request.client else "anon")
        user_id = f"anon:{host}"

    from bot.assistant import prepare_ai_answer

    try:
        result = await prepare_ai_answer(question, user_id)
    except Exception as e:  # noqa: BLE001
        import logging

        logging.getLogger("warlord.api").exception("Ошибка /api/ai: %s", e)
        return JSONResponse(
            status_code=500,
            content={"ok": False, "answer": "❌ Ошибка ИИ. Попробуйте позже.", "detail": "ai_error"},
        )

    payload = {
        "ok": not bool(result.get("rate_limited")),
        "answer": result.get("answer") or "",
        "cached": bool(result.get("cached")),
        "reason": result.get("reason"),
    }
    if result.get("rate_limited"):
        payload["detail"] = result.get("answer") or ""
        return JSONResponse(status_code=429, content=payload)
    return payload


@app.get("/api/assistant/history")
def api_assistant_history(request: Request, limit: int = 50):
    """История чата ИИ-ассистента текущего пользователя (только свои сообщения)."""
    user = _get_request_user(request)
    from api.assistant_chat import get_chat_history

    messages = get_chat_history(int(user["id"]), limit=limit, ascending=True)
    return {"messages": messages}


@app.post("/api/assistant/send")
async def api_assistant_send(request: Request):
    """Отправить текстовое сообщение ИИ-ассистенту (только текст, без файлов/изображений)."""
    user = _get_request_user(request)
    content_type = request.headers.get("content-type", "")
    ct = content_type.lower()
    if "multipart" in ct or "form-urlencoded" in ct or "octet-stream" in ct:
        raise HTTPException(status_code=400, detail="Поддерживается только текст")
    if "application/json" not in ct:
        raise HTTPException(status_code=400, detail="Поддерживается только текст")
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="Поддерживается только текст")

    from api.assistant_chat import handle_chat_message, validate_text_request

    ok, err, message = validate_text_request(content_type, body)
    if not ok:
        raise HTTPException(status_code=400, detail=err)

    try:
        result = await handle_chat_message(user, message)
    except Exception as e:  # noqa: BLE001
        import logging

        logging.getLogger("warlord.api").exception("Ошибка /api/assistant/send: %s", e)
        return JSONResponse(
            status_code=500,
            content={"ok": False, "detail": "Ошибка ИИ. Попробуйте позже."},
        )

    if result.get("rate_limited"):
        msg = result.get("detail") or result.get("answer") or "Слишком много запросов, попробуйте позже"
        return JSONResponse(
            status_code=429,
            content={
                "ok": False,
                "detail": msg,
                "answer": msg,
                "rate_limited": True,
                "reason": result.get("reason"),
            },
        )
    if not result.get("ok"):
        msg = result.get("detail") or result.get("answer") or "Ошибка ИИ. Попробуйте позже."
        return JSONResponse(status_code=500, content={"ok": False, "detail": msg})
    return {
        "ok": True,
        "answer": result.get("answer") or "",
        "cached": bool(result.get("cached")),
    }


@app.post("/api/assistant/clear")
def api_assistant_clear(request: Request):
    """Очистить историю чата ИИ-ассистента текущего пользователя."""
    user = _get_request_user(request)
    from api.assistant_chat import clear_chat_history

    deleted = clear_chat_history(int(user["id"]))
    return {"ok": True, "deleted": deleted}


@app.post("/api/logout")
def api_logout(request: Request, response: Response):
    """Выйти из системы."""
    token = _extract_request_token(request)
    if token:
        logout_user(token)
    response.delete_cookie("session_token", path="/")
    return {"ok": True}


# =====================================================================
# Админ-API уникальные роуты (остальные в api.admin.router)
# =====================================================================

def require_admin(request: Request):
    token = request.cookies.get("session_token")
    if not token:
        raise HTTPException(status_code=401, detail="Не авторизован")
    user = verify_session(token)
    if not user or not is_admin(user):
        raise HTTPException(status_code=403, detail="Требуются права администратора")
    return user


def require_permission(permission: str):
    """Зависимость FastAPI: требовать конкретное право (core/roles.py)."""
    def _dep(request: Request):
        user = require_admin(request)
        try:
            from core.roles import has_permission

            if not has_permission(user, permission):
                raise HTTPException(status_code=403, detail=f"Недостаточно прав: {permission}")
        except HTTPException:
            raise
        except Exception:  # noqa: BLE001
            pass
        return user

    return _dep


@app.get("/api/admin/country/my")
def api_admin_country_my(request: Request, user=Depends(require_admin)):
    """Вернуть страну админа (через owner_telegram_id)."""
    from bot.config import DATABASE_PATH
    import sqlite3
    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    try:
        cur = conn.execute(
            "SELECT * FROM countries WHERE owner_telegram_id = ?",
            (user.get("telegram_id"),),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Страна не найдена")
        return dict(row)
    finally:
        conn.close()


@app.post("/api/admin/country/{name}/top/create")
def api_admin_create_top_for_country(name: str, body: dict, user=Depends(require_permission("manage_tops"))):
    """Создать топ (в т.ч. в контексте страны из админки)."""
    body = body or {}
    top_name = str(body.get("name") or f"Топ: {name}").strip()
    top_field = str(body.get("field") or "population").strip()
    top_order = str(body.get("order_type") or "desc").strip().lower()
    top_entity = str(body.get("entity_type") or "country").strip().lower()
    ok, msg = create_top(top_name, top_field, top_order, entity_type=top_entity)
    if not ok:
        raise HTTPException(status_code=400, detail=str(msg))
    return {"ok": True, "message": str(msg)}


# =====================================================================
# Монтирование статических файлов (веб-приложение) — ПОСЛЕ всех API-роутов
# =====================================================================
WEBAPP_DIR = Path(__file__).resolve().parent.parent / "webapp"
if WEBAPP_DIR.exists():
    app.mount("/", StaticFiles(directory=str(WEBAPP_DIR), html=True), name="webapp")