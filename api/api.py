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
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from api.auth import (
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
from api.db_users import get_active_countries, get_country_by_name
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

# Инициализация таблиц БД
init_db()

# Подключаем админ-роутер
app.include_router(admin_router)

# Глобальная ссылка на бота (устанавливается из bot.main при запуске)
bot_instance = None

# Глобальная ссылка на военного бота (устанавливается из bot.war_bot при запуске)
war_bot_instance = None


async def notify_user(telegram_id: int, text: str) -> None:
    """Отправить уведомление пользователю через бота."""
    if bot_instance:
        import asyncio
        try:
            await bot_instance.send_message(telegram_id, text, parse_mode="HTML")
        except Exception as e:
            import logging
            logging.getLogger("warlord.api").warning(f"Не удалось отправить уведомление пользователю {telegram_id}: {e}")


async def notify_admin(text: str) -> None:
    """Отправить уведомление админу через военного бота."""
    if war_bot_instance:
        import asyncio
        try:
            await war_bot_instance.send_message(ADMIN_ID, text, parse_mode="HTML")
        except Exception as e:
            import logging
            logging.getLogger("warlord.api").warning(f"Не удалось отправить уведомление админу: {e}")


@app.post("/api/login")
def api_login(body: dict, response: Response):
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
    # Устанавливаем httpOnly cookie с токеном
    response.set_cookie(
        key="session_token",
        value=data["token"],
        httponly=True,
        secure=False,  # True в продакшене с HTTPS
        samesite="lax",
        max_age=7 * 24 * 60 * 60,
        path="/",
    )
    return {
        "ok": True,
        "user_id": data["user_id"],
        "telegram_id": data["telegram_id"],
        "telegram_username": data.get("telegram_username"),
        "role": data["role"],
        "country_name": data.get("country_name"),
        "is_confirmed": data.get("is_confirmed"),
    }


@app.post("/api/register")
def api_register(body: dict):
    """Регистрация пользователя. Создаёт заявку на подтверждение админу."""
    login = body.get("login", "").strip()
    password = body.get("password", "")
    country_name = body.get("country_name", "").strip()
    if not login or not password or not country_name:
        raise HTTPException(status_code=400, detail="Нужен login, password и country_name")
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
        result = register_user(login, password, country_name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Внутренняя ошибка сервера: {str(e)}")

    return {
        "ok": True,
        "user_id": result.get("user_id"),
        "telegram_id": result.get("telegram_id"),
        "telegram_username": result.get("telegram_username"),
        "country_name": result.get("country_name"),
        "status": result.get("status"),
        "message": result.get("message", "Заявка отправлена. Ожидайте подтверждения админа."),
    }

    # Уведомляем админа о новой заявке через военного бота
    if war_bot_instance:
        import asyncio
        try:
            asyncio.create_task(war_bot_instance.send_message(
                ADMIN_ID,
                f"📥 <b>Новая заявка на регистрацию</b>\n\n"
                f"Telegram ID: {result.get('telegram_id', '—')}\n"
                f"Username: {result.get('telegram_username', '—')}\n"
                f"Страна: {country_name}\n\n"
                f"Одобрить через админ-панель сайта или бота.",
                parse_mode="HTML"
            ))
        except Exception as e:
            import logging
            logging.getLogger("warlord.api").warning(f"Не удалось отправить уведомление админу: {e}")
    elif bot_instance:
        # Фолбэк на основного бота, если военного нет
        import asyncio
        try:
            asyncio.create_task(bot_instance.send_message(
                ADMIN_ID,
                f"📥 <b>Новая заявка на регистрацию</b>\n\n"
                f"Telegram ID: {result.get('telegram_id', '—')}\n"
                f"Username: {result.get('telegram_username', '—')}\n"
                f"Страна: {country_name}\n\n"
                f"Одобрить через админ-панель сайта или бота.",
                parse_mode="HTML"
            ))
        except Exception as e:
            import logging
            logging.getLogger("warlord.api").warning(f"Не удалось отправить уведомление админу: {e}")

    return result


@app.post("/api/admin/login")
def api_admin_login(body: dict, response: Response):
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
    response.set_cookie(
        key="session_token",
        value=data["token"],
        httponly=True,
        secure=False,  # True в продакшене с HTTPS
        samesite="lax",
        max_age=7 * 24 * 60 * 60,
        path="/",
    )
    return {
        "ok": True,
        "role": data["role"],
        "telegram_id": data["telegram_id"],
        "token": data["token"],
    }


@app.get("/api/me")
def api_me(request: Request):
    """Получить данные текущего пользователя."""
    token = request.cookies.get("session_token")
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
        "is_confirmed": user.get("is_confirmed"),
    }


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


@app.post("/api/logout")
def api_logout(request: Request):
    """Выйти из системы."""
    token = request.cookies.get("session_token")
    if token:
        logout_user(token)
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
    """Создать топ для конкретной страны."""
    ok, msg = create_top(body)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg}


# =====================================================================
# Монтирование статических файлов (веб-приложение) — ПОСЛЕ всех API-роутов
# =====================================================================
WEBAPP_DIR = Path(__file__).resolve().parent.parent / "webapp"
if WEBAPP_DIR.exists():
    app.mount("/", StaticFiles(directory=str(WEBAPP_DIR), html=True), name="webapp")