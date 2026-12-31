"""
Точка входа бота Warlord RP.
Запуск: python -m bot.main
"""
from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand

# Добавляем корень проекта в путь для импорта
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from bot.config import BOT_TOKEN, ADMIN_ID, DATABASE_PATH, log
from core.db_manager import CountryDB
from core.scheduler import Scheduler, scheduler as scheduler_instance

from bot.handlers_start import router as start_router, assistant_router
from bot.handlers_edit import router as edit_router
from bot.handlers_anreg import router as anreg_router
from bot.news import router as news_router
from bot.topics import router as topics_router
from bot.userbot import userbot

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
log = logging.getLogger("warlord")


class WarlordBot:
    def __init__(self) -> None:
        self.bot: Bot | None = None
        self.dp: Dispatcher | None = None
        self.scheduler: Scheduler | None = None
        self.db: CountryDB | None = None

    async def start(self) -> None:
        if not BOT_TOKEN:
            raise RuntimeError("BOT_TOKEN не задан в окружении")
        if not ADMIN_ID:
            raise RuntimeError("ADMIN_ID не задан в окружении")
        log.info("База данных: %s", DATABASE_PATH)

        self.bot = Bot(token=BOT_TOKEN)
        try:
            import api.api as api_module
            api_module.bot_instance = self.bot
        except Exception:
            pass
        self.dp = Dispatcher()

        # Инициализируем ядро базы данных
        self.db = CountryDB(DATABASE_PATH)
        await self.db.init_db()

        # Регистрируем все роутеры
        self.dp.include_router(start_router)
        self.dp.include_router(assistant_router)
        self.dp.include_router(edit_router)
        self.dp.include_router(anreg_router)
        self.dp.include_router(news_router)
        self.dp.include_router(topics_router)

        # Планировщик (ядро core/)
        self.scheduler = Scheduler(self.bot)
        scheduler_instance = self.scheduler
        self.bot._scheduler = self.scheduler
        await self.scheduler.start()

        # Меню команд
        await self.bot.set_my_commands([
            BotCommand(command="start", description="Главное меню"),
            BotCommand(command="help", description="Помощь"),
            BotCommand(command="admin", description="Панель администратора"),
            BotCommand(command="webapp", description="Открыть веб-приложение"),
            BotCommand(command="ai", description="Ассистент WARLORD RP"),
        ])

        log.info("Бот запущен")

    async def run(self) -> None:
        if not self.dp or not self.bot:
            raise RuntimeError("Бот не инициализирован")
        try:
            await self.dp.start_polling(self.bot)
        finally:
            await self.shutdown()

    async def shutdown(self) -> None:
        log.info("Остановка бота...")
        if self.scheduler:
            await self.scheduler.stop()
        if self.dp:
            try:
                await self.dp.stop_polling()
            except Exception:
                pass
        if self.bot:
            try:
                import api.api as api_module
                if getattr(api_module, "bot_instance", None) is self.bot:
                    api_module.bot_instance = None
            except Exception:
                pass
            await self.bot.session.close()
        log.info("Бот остановлен")


async def main() -> None:
    bot = WarlordBot()

    # Запускаем userbot в фоне для чтения истории тем (Вариант А)
    if userbot.client is not None:
        asyncio.create_task(userbot.start())
        log.info("Userbot запущен в фоне для чтения истории тем")

    try:
        await bot.start()
        await bot.run()
    except KeyboardInterrupt:
        log.info("Прервано пользователем")
    except Exception as exc:
        log.exception("Фатальная ошибка: %s", exc)
        sys.exit(1)
    finally:
        await bot.shutdown()
        if userbot.client is not None:
            await userbot.stop()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
