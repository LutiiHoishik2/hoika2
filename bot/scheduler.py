"""
Планировщик экономического цикла (раздел 10 ТЗ).
Раз в N часов пересчитывает экономику и рост населения для всех стран.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from .config import SCHEDULER_INTERVAL_HOURS, log, ADMIN_ID
from .db import get_active_countries, update_country_field_by_id, log_error, get_country_by_id, safe_get
from .growth import calculate_growth

log = logging.getLogger(__name__)


class Scheduler:
    def __init__(self, bot) -> None:
        self.bot = bot
        self._task: asyncio.Task | None = None
        self._running = False

    async def start(self) -> None:
        self._running = True
        self._task = asyncio.create_task(self._loop())
        log.info("Планировщик запущен (интервал %.1f ч)", SCHEDULER_INTERVAL_HOURS)

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        log.info("Планировщик остановлен")

    async def _loop(self) -> None:
        while self._running:
            try:
                await asyncio.sleep(SCHEDULER_INTERVAL_HOURS * 3600)
                if not self._running:
                    break
                await self.run_cycle()
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                log.exception("Планировщик упал: %s", exc)
                log_error("scheduler", str(exc))

    async def run_cycle(self) -> None:
        """Один цикл: рост населения для активных стран."""
        log.info("Цикл обновления начат: %s", datetime.now(timezone.utc).isoformat())
        countries = get_active_countries()
        updated = 0
        warnings = []

        for c in countries:
            cid = c["id"]
            name = safe_get(c, "name") or "?"
            # Ручная правка админа (manual override) приоритетнее авто-прироста
            try:
                import json as _json
                from datetime import datetime as _dt, timezone as _tz

                until = str(c.get("manual_override_until") or "")
                overrides = _json.loads(c.get("manual_override_json") or "{}")
                if not isinstance(overrides, dict):
                    overrides = {}
                if until:
                    try:
                        udt = _dt.fromisoformat(until)
                        if udt.tzinfo is None:
                            udt = udt.replace(tzinfo=_tz.utc)
                        if udt <= _dt.now(_tz.utc):
                            overrides = {}
                    except ValueError:
                        pass
                if "population" in overrides:
                    continue
            except Exception:  # noqa: BLE001
                pass
            growth = calculate_growth(c)
            if growth > 0:
                new_pop = int(safe_get(c, "population") or 0) + growth
                ok, _ = update_country_field_by_id(
                    cid, "population", new_pop, admin_id=None
                )
                if ok:
                    updated += 1
            else:
                # Проверка застоя (раздел 6.4)
                cap = safe_get(c, "population_capacity") or 0
                pop = int(safe_get(c, "population") or 0)
                if cap <= pop:
                    warnings.append(name)

        if warnings and ADMIN_ID:
            warn_text = (
                "⚠️ <b>Население не растёт (capacity = population):</b>\n"
                + "\n".join(f"• {n}" for n in warnings[:10])
            )
            try:
                await self.bot.send_message(ADMIN_ID, warn_text)
            except Exception:
                pass

        log.info("Цикл завершён: обновлено стран %d, предупреждений %d", updated, len(warnings))


# Глобальный экземпляр (устанавливается в main.py)
scheduler: Scheduler | None = None
