"""
core/scheduler.py
Планировщик экономического тика (раздел 10 ТЗ).
Раз в N часов пересчитывает экономику, население, стабильность для всех стран
используя ядро core/.
"""
from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime, timezone

from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter

from core.db_manager import CountryDB
from core.economy import apply_economy_tick, apply_bankruptcy
from core.military import apply_stability_change, clamp_army, mobilization_limit_percent
from bot.growth import calculate_growth, calculate_capacity as calculate_growth_capacity

from bot.config import (
    DATABASE_PATH,
    SCHEDULER_INTERVAL_HOURS,
    UPDATE_INTERVAL_MINUTES,
    ADMIN_ID,
    TARGET_CHAT_ID,
    NEWS_TOPIC_ID,
    TOPIC_CARDS_COUNTRIES,
    TOPIC_CARDS_FACTIONS,
)
from bot.news import process_pending_news, summarize_country_news
from bot.cards import (
    build_country_card,
    remember_country_stats,
    seed_previous_country_stats,
    get_previous_country_stats,
)

log = logging.getLogger(__name__)


_NEWS_BATCH_SIZE = 10
_NEWS_MAX_BATCHES_PER_TICK = 5
_NEWS_MIN_SLEEP_SECONDS = 2


def _value_changed(old, new) -> bool:
    try:
        return abs(float(old or 0) - float(new or 0)) > 1e-9
    except (TypeError, ValueError):
        return str(old) != str(new)


def _fmt_change_value(value) -> str:
    try:
        num = float(value)
        if num.is_integer():
            return str(int(num))
        return f"{num:.4f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return str(value)


class Scheduler:
    def __init__(self, bot) -> None:
        self.bot = bot
        self._task: asyncio.Task | None = None
        self._news_task: asyncio.Task | None = None
        self._running = False
        self._news_lock = asyncio.Lock()
        self.db = CountryDB(DATABASE_PATH)

    async def start(self) -> None:
        await self.db.init_db()
        self._running = True
        # Первый цикл считаем сразу, не дожидаясь интервала (иначе после рестарта
        # статистика стран остаётся стартовой до 2 часов).
        self._task = asyncio.create_task(self._loop())
        self._news_task = asyncio.create_task(self._news_loop())
        log.info(
            "Планировщик запущен (экономика — раз в %.1f ч, первый цикл сразу; новости — каждые %d мин)",
            SCHEDULER_INTERVAL_HOURS,
            max(1, UPDATE_INTERVAL_MINUTES),
        )

    async def stop(self) -> None:
        self._running = False
        tasks = [t for t in (self._task, self._news_task) if t]
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
        log.info("Планировщик остановлен")

    async def _loop(self) -> None:
        while self._running:
            try:
                await self.run_cycle()
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                log.exception("Планировщик упал: %s", exc)
            try:
                await asyncio.sleep(SCHEDULER_INTERVAL_HOURS * 3600)
            except asyncio.CancelledError:
                break

    async def _process_news_batch(self, batch_size: int = _NEWS_BATCH_SIZE) -> tuple[int, int]:
        """Обработать одну пачку pending_news (под блокировкой, без дублей)."""
        if not (TARGET_CHAT_ID and NEWS_TOPIC_ID and self.bot):
            return 0, 0
        async with self._news_lock:
            return await process_pending_news(
                self.bot, batch_size=batch_size, thread_id=NEWS_TOPIC_ID
            )

    async def _news_loop(self) -> None:
        """Частая обработка очереди новостей, чтобы события применялись без ожидания 2 часов."""
        interval = max(30, max(1, UPDATE_INTERVAL_MINUTES) * 60)
        while self._running:
            processed_any = False
            try:
                for _ in range(_NEWS_MAX_BATCHES_PER_TICK):
                    processed, updated = await self._process_news_batch()
                    if not processed:
                        break
                    processed_any = True
                    log.info(
                        "Фоновая обработка новостей: обработано %d, обновлено стран %d",
                        processed,
                        updated,
                    )
                    if processed < _NEWS_BATCH_SIZE:
                        break
                    await asyncio.sleep(1)
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                log.exception("Ошибка фоновой обработки новостей: %s", exc)
            try:
                await asyncio.sleep(_NEWS_MIN_SLEEP_SECONDS if processed_any else interval)
            except asyncio.CancelledError:
                break

    async def run_cycle(self) -> None:
        """Один тик: новости (пачками) + экономика + население + стабильность для всех стран."""
        log.info("Цикл обновления начат: %s", datetime.now(timezone.utc).isoformat())

        # 1. Обрабатываем pending_news пачками по 10, чтобы не перегружать LLM
        try:
            processed, updated = await self._process_news_batch(_NEWS_BATCH_SIZE)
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

            data = dict(row)
            seed_previous_country_stats(row)
            old_state = {
                "budget": row.get("budget") if row.get("budget") is not None else 0,
                "income_daily": row.get("income_daily") if row.get("income_daily") is not None else 0,
                "expenses_daily": row.get("expenses_daily") if row.get("expenses_daily") is not None else 0,
                "income_accumulator": row.get("income_accumulator") if row.get("income_accumulator") is not None else 0.0,
                "expense_accumulator": row.get("expense_accumulator") if row.get("expense_accumulator") is not None else 0.0,
                "negative_budget_days": row.get("negative_budget_days") if row.get("negative_budget_days") is not None else 0,
                "population": row.get("population") if row.get("population") is not None else 0,
                "population_capacity": row.get("population_capacity") if row.get("population_capacity") is not None else 0,
                "pop_accumulator": row.get("pop_accumulator") if row.get("pop_accumulator") is not None else 0.0,
                "army_infantry": row.get("army_infantry") if row.get("army_infantry") is not None else 0,
                "army_accumulator": row.get("army_accumulator") if row.get("army_accumulator") is not None else 0.0,
                "mob_accumulator": row.get("mob_accumulator") if row.get("mob_accumulator") is not None else 0.0,
                "stability": row.get("stability") if row.get("stability") is not None else 70,
            }
            # Алиасы полей, которые ожидают формулы ядра (soldiers/support_*)
            data["soldiers"] = data.get("army_infantry", 0) or 0
            data["support_war"] = data.get("war_support", 50)
            data["support_gov"] = data.get("happiness", 50)

            # 1. Стабильность (проверка бунтов при <25, штраф фабрик при 25-49)
            data = apply_stability_change(data, delta_st=0)
            data["army_infantry"] = int(data.get("soldiers", data.get("army_infantry", 0)) or 0)
            data["soldiers"] = data["army_infantry"]

            # 2. Экономика (тиковый расчёт дохода/расхода, аккумуляторы; учитывает stability_penalty_active)
            data = apply_economy_tick(data)

            # 3. Население: вместимость и рост (формула раздела 6, 12 тиков в сутки)
            cap_total = calculate_growth_capacity(data)
            data["population_capacity"] = cap_total
            daily_growth = calculate_growth(data)
            pop_acc = float(data.get("pop_accumulator") or 0.0)
            if daily_growth > 0:
                pop_acc += daily_growth / 12.0
                whole = int(pop_acc)
                if whole > 0:
                    old_pop = int(data.get("population", 0) or 0)
                    new_pop = old_pop + whole
                    if cap_total > 0:
                        new_pop = min(new_pop, cap_total)
                    data["population"] = max(0, new_pop)
                    pop_acc -= whole
            data["pop_accumulator"] = pop_acc

            # 4. Добровольный рост армии: +5 солдат в день (аккумулятор, 12 тиков в сутках)
            army_acc = data.get("army_accumulator", 0.0) + 5.0 / 12.0
            army_growth = int(army_acc)
            army_acc = army_acc - army_growth

            # 5. Мобилизация (уровень зависит от поддержки войны и счастья)
            ws = data.get("war_support", 50)
            hp = data.get("happiness", 50)
            mob_cap_percent = mobilization_limit_percent(ws, hp)

            if mob_cap_percent <= 0:
                mob_percent = 0.0
                stab_cost = 0
            elif ws >= 80 and hp >= 80:
                mob_percent = 0.05      # 5% населения в сутки
                stab_cost = -2
            elif ws >= 60 and hp >= 60:
                mob_percent = 0.03      # 3% в сутки
                stab_cost = -1
            elif ws >= 40 and hp >= 40:
                mob_percent = 0.015     # 1.5% в сутки
                stab_cost = 0
            else:
                mob_percent = 0.005     # 0.5% в сутки
                stab_cost = 0

            mob_acc = data.get("mob_accumulator", 0.0)
            pop = max(0, int(data.get("population", 0) or 0))
            if mob_percent > 0:
                mob_acc += pop * mob_percent / 12.0
            mob_soldiers = int(mob_acc)
            mob_acc = mob_acc - mob_soldiers

            army = max(0, int(data.get("army_infantry", 0) or 0))
            free_pop = max(0, pop - army - 1)  # минимум 1 гражданин вне армии

            # Добровольцы (из свободного населения)
            voluntary = min(army_growth, free_pop)
            army += voluntary
            free_pop = max(0, pop - army - 1)

            # Мобилизованные: N = min(request, max_mob, population - soldiers - 1)
            max_mob = math.floor(pop * mob_cap_percent) if mob_cap_percent > 0 else 0
            mobilized = max(0, min(mob_soldiers, max_mob, free_pop))
            pop -= mobilized
            army += mobilized
            data["population"] = pop
            data["army_infantry"] = army
            data["soldiers"] = army
            data["army_accumulator"] = army_acc
            data["mob_accumulator"] = mob_acc

            # Стабильность: цена мобилизации (через формулу)
            if stab_cost != 0 and (voluntary + mobilized) > 0:
                data = apply_stability_change(data, delta_st=stab_cost)
                data["army_infantry"] = int(data.get("soldiers", data.get("army_infantry", 0)) or 0)
                data["soldiers"] = data["army_infantry"]

            # 6. Стабильность (если банкротство — применяем штрафы)
            if int(data.get("budget", 0) or 0) < 0:
                data["negative_budget_days"] = int(data.get("negative_budget_days", 0) or 0) + 1
            else:
                data["negative_budget_days"] = 0
            data = apply_bankruptcy(data)
            data["army_infantry"] = int(data.get("soldiers", data.get("army_infantry", 0)) or 0)
            data["soldiers"] = data["army_infantry"]

            # Финальный clamp армии: soldiers <= population - 1 и <= мобилизационного лимита
            data = clamp_army(data, ws, hp)
            army_clamped = bool(data.pop("_army_clamped", False))
            data["army_infantry"] = int(data.get("soldiers", data.get("army_infantry", 0)) or 0)
            data["soldiers"] = data["army_infantry"]

            # Сохраняем в БД
            await self.db.save_country(cid, data)
            updated += 1

            # Логируем каждое изменённое формулами поле с причиной economy/population
            for field in (
                "budget",
                "income_daily",
                "expenses_daily",
                "income_accumulator",
                "expense_accumulator",
                "negative_budget_days",
            ):
                old_val = old_state[field]
                new_val = data.get(field, 0)
                if _value_changed(old_val, new_val):
                    await self.db.save_change_log(
                        name,
                        f"{field}: {_fmt_change_value(old_val)} → {_fmt_change_value(new_val)} (reason=economy)",
                        "economy",
                    )
            for field in (
                "population",
                "population_capacity",
                "pop_accumulator",
                "army_infantry",
                "army_accumulator",
                "mob_accumulator",
                "stability",
            ):
                if field == "army_infantry" and army_clamped:
                    continue
                old_val = old_state[field]
                new_val = data.get(field, 0)
                if _value_changed(old_val, new_val):
                    await self.db.save_change_log(
                        name,
                        f"{field}: {_fmt_change_value(old_val)} → {_fmt_change_value(new_val)} (reason=population)",
                        "population",
                    )
            if army_clamped:
                old_army = old_state["army_infantry"]
                new_army = data.get("army_infantry", 0)
                await self.db.save_change_log(
                    name,
                    f"army_infantry: {_fmt_change_value(old_army)} → {_fmt_change_value(new_army)} (reason=army_clamp)",
                    "population",
                )

            # Предупреждение о стагнации населения
            cap = cap_total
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

        # Публикация карточек стран и группировок
        try:
            await self.publish_all_cards()
        except Exception as e:  # noqa: BLE001
            log.exception("Ошибка публикации карточек: %s", e)
    # -----------------------------------------------------------------------
    # Публикация карточек стран и группировок в темы (каждые 2 часа)
    # -----------------------------------------------------------------------
    async def publish_all_cards(self) -> None:
        """Публиковать все карточки стран и группировок в соответствующие темы."""
        await self.publish_country_cards()
        await self.publish_faction_cards()

    # -----------------------------------------------------------------------
    # Публикация карточек стран и группировок в темы (каждые 2 часа)
    # -----------------------------------------------------------------------
    async def publish_country_cards(self) -> None:
        """Публиковать/редактировать карточки стран в теме карточек стран."""
        countries = await self.db.get_all_countries()
        published = 0
        errors = 0
        for row in countries:
            name = row["name"] or "?"
            if not name:
                continue
            try:
                summary = await summarize_country_news(name)
                prev = get_previous_country_stats(name)
                card_text = build_country_card(row, prev=prev, summary=summary)
                card = await self.db.get_card_message(name)
                updated = False
                if card:
                    for attempt in range(2):
                        try:
                            await self.bot.edit_message_text(
                                chat_id=TARGET_CHAT_ID,
                                message_id=card["message_id"],
                                text=card_text,
                                parse_mode=ParseMode.HTML,
                            )
                            updated = True
                            break
                        except TelegramRetryAfter as retry_err:
                            if attempt == 0:
                                wait = float(getattr(retry_err, "retry_after", 3)) + 0.5
                                log.warning(
                                    "Flood control при обновлении карточки страны %s — повтор через %.1f с",
                                    name,
                                    wait,
                                )
                                await asyncio.sleep(wait)
                                continue
                            log.warning(
                                "Не удалось обновить карточку страны %s (flood control): %s",
                                name,
                                retry_err,
                            )
                        except TelegramBadRequest as edit_err:
                            if "message is not modified" in str(edit_err).lower():
                                updated = True
                            else:
                                log.warning(
                                    "Не удалось обновить карточку страны %s (message_id=%s), публикую новую: %s",
                                    name,
                                    card["message_id"],
                                    edit_err,
                                )
                            break
                if not updated:
                    msg = await self.bot.send_message(
                        TARGET_CHAT_ID,
                        card_text,
                        parse_mode=ParseMode.HTML,
                        message_thread_id=TOPIC_CARDS_COUNTRIES,
                    )
                    await self.db.save_card_message(
                        country_name=name,
                        message_id=msg.message_id,
                        chat_id=TARGET_CHAT_ID,
                        thread_id=TOPIC_CARDS_COUNTRIES,
                    )
                remember_country_stats(row)
                published += 1
                await asyncio.sleep(1.05)
            except Exception as e:  # noqa: BLE001
                log.exception("Не удалось опубликовать карточку страны %s: %s", name, e)
                errors += 1
        log.info("Карточки стран опубликованы: %d, ошибок: %d", published, errors)

    async def publish_faction_cards(self) -> None:
        """Публиковать/редактировать карточки группировок в теме карточек группировок."""
        async with self.db._connect() as conn:
            async with conn.execute(
                "SELECT id, name, strength, budget, status, description, card_message_id FROM factions WHERE status = 'active' ORDER BY name"
            ) as cur:
                factions = await cur.fetchall()
        published = 0
        errors = 0
        for row in factions:
            fid = row["id"]
            name = row["name"] or ""
            if not name:
                continue
            try:
                card_text = (
                    f"<b>🏛 ГРУППИРОВКА: {name}</b>\n"
                    f"Сила: {row['strength'] if row['strength'] else 0}\n"
                    f"Бюджет: {row['budget'] if row['budget'] else 0}\n"
                    f"Статус: {row['status'] if row['status'] else 'active'}\n"
                    f"Описание: {row['description'] if row['description'] else '—'}"
                )
                card_message_id = (
                    row["card_message_id"]
                    if row["card_message_id"] is not None
                    else None
                )
                if card_message_id:
                    updated = False
                    try:
                        await self.bot.edit_message_text(
                            chat_id=TARGET_CHAT_ID,
                            message_id=card_message_id,
                            text=card_text,
                            parse_mode=ParseMode.HTML,
                        )
                        updated = True
                    except TelegramBadRequest as edit_err:
                        if "message is not modified" in str(edit_err).lower():
                            updated = True
                        else:
                            log.warning(
                                "Не удалось обновить карточку группировки %s (message_id=%s), публикую новую: %s",
                                name,
                                card_message_id,
                                edit_err,
                            )
                    if not updated:
                        msg = await self.bot.send_message(
                            TARGET_CHAT_ID,
                            card_text,
                            parse_mode=ParseMode.HTML,
                            message_thread_id=TOPIC_CARDS_FACTIONS,
                        )
                        async with self.db._connect() as conn2:
                            await conn2.execute(
                                "UPDATE factions SET card_message_id = ? WHERE id = ?",
                                (msg.message_id, fid),
                            )
                            await conn2.commit()
                else:
                    msg = await self.bot.send_message(
                        TARGET_CHAT_ID,
                        card_text,
                        parse_mode=ParseMode.HTML,
                        message_thread_id=TOPIC_CARDS_FACTIONS,
                    )
                    async with self.db._connect() as conn2:
                        await conn2.execute(
                            "UPDATE factions SET card_message_id = ? WHERE id = ?",
                            (msg.message_id, fid),
                        )
                        await conn2.commit()
                published += 1
            except Exception as e:  # noqa: BLE001
                log.exception("Не удалось опубликовать карточку группировки %s: %s", name, e)
                errors += 1
        log.info("Карточки группировок опубликованы: %d, ошибок: %d", published, errors)


# Глобальный экземпляр (устанавливается в main.py)
scheduler: Scheduler | None = None
