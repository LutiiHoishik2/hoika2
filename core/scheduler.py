"""
core/scheduler.py
Планировщик экономического тика (раздел 10 ТЗ).
Раз в N часов пересчитывает экономику, население, стабильность для всех стран
используя ядро core/.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from aiogram.enums import ParseMode

from core.db_manager import CountryDB
from core.economy import apply_economy_tick, apply_bankruptcy, calculate_factory_income
from core.population import apply_population_tick, apply_mobilization, calculate_capacity
from core.military import apply_stability_change

from bot.config import DATABASE_PATH, SCHEDULER_INTERVAL_HOURS, ADMIN_ID, TARGET_CHAT_ID, TARGET_TOPIC_ID, NEWS_TOPIC_ID
from bot.news import process_pending_news
from bot.db import get_card_message, save_card_message
from bot.cards import build_country_card

KEY_CARD_FIELDS = (
    "population", "budget", "army_infantry", "stability", "happiness", "war_support",
)

log = logging.getLogger(__name__)


class Scheduler:
    def __init__(self, bot) -> None:
        self.bot = bot
        self._task: asyncio.Task | None = None
        self._running = False
        self.db = CountryDB(DATABASE_PATH)

    async def start(self) -> None:
        await self.db.init_db()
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

    async def run_cycle(self) -> None:
        """Один тик: новости (пачками) + экономика + население + стабильность для всех стран."""
        log.info("Цикл обновления начат: %s", datetime.now(timezone.utc).isoformat())

        # 1. Обрабатываем pending_news пачками по 10, чтобы не перегружать LLM
        if TARGET_CHAT_ID and NEWS_TOPIC_ID and self.bot:
            try:
                processed, updated = await process_pending_news(self.bot, batch_size=10, thread_id=NEWS_TOPIC_ID)
                if processed:
                    log.info("Новостей обработано в этом цикле: %d, обновлено стран: %d", processed, updated)
            except Exception as e:  # noqa: BLE001
                log.exception("Ошибка обработки новостей: %s", e)

        countries = await self.db.get_all_countries()
        updated = 0
        warnings = []

        for row in countries:
            cid = row["id"]
            name = row["name"] or "?"

            # 1. Стабильность (проверка бунтов при <25, штраф фабрик при 25-49)
            data = dict(row)
            data = apply_stability_change(data, delta_st=0)

            # 2. Экономика (тиковый расчёт дохода/расхода, аккумуляторы; учитывает stability_penalty_active)
            data = apply_economy_tick(data)

            # 3. Население (тиковый прирост, аккумулятор)
            data = apply_population_tick(
                data,
                act=0,
                life_level_delta=0,
                mood=0,
                event_pop=0,
                cap_total=calculate_capacity(capital=1),
            )

            # 4. Добровольный рост армии: +5 солдат в день (аккумулятор, 12 тиков в сутках)
            army_acc = data.get("army_accumulator", 0.0) + 5.0 / 12.0
            army_growth = int(army_acc)
            army_acc = army_acc - army_growth

            # 5. Мобилизация (уровень зависит от поддержки войны и счастья)
            ws = data.get("war_support", 50)
            hp = data.get("happiness", 50)

            if ws >= 80 and hp >= 80:
                mob_percent = 0.05      # 全面 mobilization: 5% населения в сутки
                stab_cost = -2
            elif ws >= 60 and hp >= 60:
                mob_percent = 0.03      # Общая мобилизация: 3% в сутки
                stab_cost = -1
            elif ws >= 40 and hp >= 40:
                mob_percent = 0.015     # Частичная мобилизация: 1.5% в сутки
                stab_cost = 0
            elif ws >= 20 and hp >= 20:
                mob_percent = 0.005     # Ограниченная мобилизация: 0.5% в сутки
                stab_cost = 0
            else:
                mob_percent = 0.0
                stab_cost = 0

            mob_acc = data.get("mob_accumulator", 0.0)
            pop = data.get("population", 0)
            if mob_percent > 0:
                mob_acc += pop * mob_percent / 12.0
            mob_soldiers = int(mob_acc)
            mob_acc = mob_acc - mob_soldiers

            army = data.get("army_infantry", 0)
            free_pop = pop - army  # civiles не в армии

            # Добровольцы (из свободного населения)
            voluntary = min(army_growth, free_pop)
            # Мобилизованные (из свободного населения)
            mobilized = min(mob_soldiers, max(0, free_pop - voluntary))

            data["army_infantry"] = min(pop, army + voluntary + mobilized)
            data["army_accumulator"] = army_acc
            data["mob_accumulator"] = mob_acc

            # Стабильность: цена мобилизации
            if stab_cost != 0 and (voluntary + mobilized) > 0:
                data["stability"] = max(0, min(100, data.get("stability", 70) + stab_cost))

            # 6. Стабильность (если банкротство — применяем штрафы)
            data = apply_bankruptcy(data)

            # Сохраняем в БД
            await self.db.save_country(cid, data)
            updated += 1

            # Обновляем карточку страны в теме, если изменились ключевые поля
            country_changed = any(
                data.get(f) != row.get(f) for f in KEY_CARD_FIELDS
            )
            if country_changed and TARGET_CHAT_ID and TARGET_TOPIC_ID and self.bot:
                try:
                    card = get_card_message(name)
                    card_text = build_country_card(data)
                    if card:
                        await self.bot.edit_message_text(
                            chat_id=TARGET_CHAT_ID,
                            message_id=card["message_id"],
                            text=card_text,
                            parse_mode=ParseMode,
                            message_thread_id=TARGET_TOPIC_ID,
                        )
                    else:
                        msg = await self.bot.send_message(
                            TARGET_CHAT_ID,
                            card_text,
                            parse_mode=ParseMode,
                            message_thread_id=TARGET_TOPIC_ID,
                        )
                        save_card_message(
                            country_name=name,
                            message_id=msg.message_id,
                            chat_id=TARGET_CHAT_ID,
                            thread_id=TARGET_TOPIC_ID,
                        )
                except Exception as e:  # noqa: BLE001
                    log.exception("Не удалось обновить карточку страны %s: %s", name, e)

            # Предупреждение о стагнации населения
            cap = calculate_capacity(capital=1)
            pop = data.get("population", 0)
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
