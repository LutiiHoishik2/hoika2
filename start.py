"""
Точка входа для одновременного запуска бота и API.
Запуск: python start.py
"""
import asyncio
import uvicorn
from bot.main import main as bot_main


async def run_api():
    config = uvicorn.Config("api.api:app", host="0.0.0.0", port=8000, log_level="info")
    server = uvicorn.Server(config)
    await server.serve()


async def main():
    await asyncio.gather(
        bot_main(),
        run_api()
    )


if __name__ == "__main__":
    asyncio.run(main())
