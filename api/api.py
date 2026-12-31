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
    return {
        "user_id": user["id"],
        "telegram_id": user["telegram_id"],
        "role": user["role"],
        "country_name": user.get("country_name"),
        "faction_name": user.get("faction_name"),
        "is_confirmed": user.get("is_confirmed"),
    }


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

@app.get("/api/research/tree")
def api_research_tree(request: Request, country: str | None = None):
    """Дерево исследований со статусами для своей страны (админу — для любой ?country=)."""
    user = _get_request_user(request)
    target = _resolve_target_country(user, country)
    from api.research_service import get_research_tree

    tree = get_research_tree(str(target["name"]), include_secret=is_admin(user))
    if not tree:
        raise HTTPException(status_code=404, detail="Страна не найдена")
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
    admin_user = is_admin(user)
    from api.research_service import start_research

    ok, msg, data = start_research(
        str(target["name"]),
        tech_id,
        actor_id=user.get("id") or user.get("telegram_id"),
        allow_secret=admin_user,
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
    from api.research_service import cancel_research

    ok, msg, data = cancel_research(
        str(target["name"]),
        tech_id,
        actor_id=user.get("id") or user.get("telegram_id"),
        allow_secret=is_admin(user),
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

    rockets = list_rockets(str(target["name"]), include_secret=is_admin(user))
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
    return result


@app.get("/api/factions")
def api_factions():
    """Вернуть список активных группировок (для выбора при регистрации)."""
    factions = get_active_factions()
    return {"factions": factions}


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
    if not user or user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Требуются права администратора")
    return user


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
def api_admin_create_top_for_country(name: str, body: dict, user=Depends(require_admin)):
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