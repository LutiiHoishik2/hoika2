import asyncio
import logging
from typing import Callable, Any
from datetime import datetime

logger = logging.getLogger(__name__)


class Scheduler:
    """Планировщик задач, запускает callback каждые interval секунд."""
    
    def __init__(self, interval: float = 60.0):
        self.interval = interval
        self._task = None
        self._running = False
        self._callback = None

    def set_callback(self, callback: Callable) -> None:
        """Установить функцию обратного вызова."""
        self._callback = callback

    async def _loop(self) -> None:
        """Основной цикл планировщика."""
        while self._running:
            try:
                if self._callback:
                    await self._callback()
            except Exception as e:
                logger.exception(f"Ошибка в планировщике: {e}")
            await asyncio.sleep(self.interval)

    async def start(self) -> None:
        """Запустить планировщик."""
        if self._running:
            logger.warning("Планировщик уже запущен")
            return
        if self._callback is None:
            raise ValueError("Callback не установлен. Вызовите set_callback() перед start().")
        
        self._running = True
        self._task = asyncio.create_task(self._loop())
        logger.info(f"Планировщик запущен (интервал {self.interval} сек)")

    async def stop(self) -> None:
        """Остановить планировщик."""
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("Планировщик остановлен")

    def is_running(self) -> bool:
        """Проверить, запущен ли планировщик."""
        return self._running


# Глобальный экземпляр планировщика
scheduler: Scheduler | None = None


def get_scheduler() -> Scheduler:
    """Получить глобальный экземпляр планировщика."""
    global scheduler
    if scheduler is None:
        scheduler = Scheduler()
    return scheduler


# Для удобства, создаём экземпляр по умолчанию с интервалом 60 секунд
scheduler = Scheduler(interval=60.0)
