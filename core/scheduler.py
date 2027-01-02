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
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter

from core.db_manager import CountryDB
from core.economy import apply_bankruptcy, apply_economy_tick
from core.military import apply_stability_change, clamp_army, volunteer_growth
from core.population import apply_population_tick, population_growth_components
from core.research import complete_due_research
from bot.growth import calculate_capacity as calculate_growth_capacity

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
from bot.news import (
    log_country_news_diagnostics,
    process_pending_news,
    summarize_country_news,
    summarize_faction_news,
)
from bot.db import get_admin_settings
from bot.cards import (
    build_country_card,
    build_faction_card,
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


_MANUAL_OVERRIDE_FIELDS = (
    "population", "population_capacity", "budget", "income_daily",
    "expenses_daily", "army_infantry", "stability", "happiness",
    "war_support", "support_gov",
)


def _active_manual_overrides(row) -> dict:
    """Ручные правки админа, ещё не истёкшие (manual_override_json/until)."""
    import json

    raw = row.get("manual_override_json") if hasattr(row, "get") else None
    until = str((row.get("manual_override_until") if hasattr(row, "get") else "") or "")
    if until:
        try:
            dt = datetime.fromisoformat(until)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if dt <= datetime.now(timezone.utc):
                return {}
        except ValueError:
            pass
    try:
        data = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _apply_manual_overrides(data: dict, overrides: dict) -> dict:
    for key, value in (overrides or {}).items():
        if key not in _MANUAL_OVERRIDE_FIELDS or key not in data:
            continue
        try:
            if key in ("population", "population_capacity", "army_infantry"):
                data[key] = int(float(value))
            elif key in ("stability", "happiness", "war_support", "support_gov", "income_daily", "expenses_daily"):
                data[key] = float(value)
            elif key == "budget":
                num = float(value)
                data[key] = int(num) if abs(num - round(num)) < 1e-9 else num
        except (TypeError, ValueError):
            continue
    return data


_NEG_BUDGET_TICKS_PER_DAY = 12
_negative_budget_partial_ticks: dict[int, int] = {}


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

    async def _process_news_batch(
        self,
        batch_size: int = _NEWS_BATCH_SIZE,
        exclude_ids: set[int] | list[int] | None = None,
        stats: dict | None = None,
    ) -> tuple[int, int]:
        """Обработать одну пачку pending_news (под блокировкой, без дублей)."""
        if not (TARGET_CHAT_ID and NEWS_TOPIC_ID and self.bot):
            return 0, 0
        async with self._news_lock:
            return await process_pending_news(
                self.bot,
                batch_size=batch_size,
                thread_id=NEWS_TOPIC_ID,
                stats=stats,
                exclude_ids=exclude_ids,
            )

    async def _news_loop(self) -> None:
        """Частая обработка очереди новостей, чтобы события применялись без ожидания 2 часов.
        Пачки обрабатываются до опустошения очереди без молчаливого обрезания."""
        interval = max(30, max(1, UPDATE_INTERVAL_MINUTES) * 60)
        while self._running:
            processed_any = False
            try:
                try:
                    from bot.news import reset_unconfirmed_news

                    reset_unconfirmed_news(int(NEWS_TOPIC_ID))
                except Exception:  # noqa: BLE001
                    pass
                exclude_ids: set[int] = set()
                for _batch_no in range(100000):
                    batch_stats: dict = {}
                    processed, updated = await self._process_news_batch(
                        exclude_ids=exclude_ids, stats=batch_stats
                    )
                    batch_errors = int(batch_stats.get("errors", 0) or 0)
                    err_ids = [int(x) for x in (batch_stats.get("error_ids") or [])]
                    for eid in err_ids:
                        exclude_ids.add(eid)
                    if processed:
                        processed_any = True
                        log.info(
                            "Фоновая обработка новостей: обработано %d, обновлено стран %d "
                            "(other %d, ошибок %d)",
                            processed,
                            updated,
                            int(batch_stats.get("other_skipped", 0) or 0),
                            batch_errors,
                        )
                        await asyncio.sleep(_NEWS_MIN_SLEEP_SECONDS / 4)
                    if processed == 0 and batch_errors == 0:
                        break
                    if processed == 0 and batch_errors > 0 and not err_ids:
                        break
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                log.exception("Ошибка фоновой обработки новостей: %s", exc)
            try:
                await asyncio.sleep(_NEWS_MIN_SLEEP_SECONDS if processed_any else interval)
            except asyncio.CancelledError:
                break

    async def _check_all_topics(self) -> dict:
        """Block 5: каждые 2 часа проверить ВСЕ темы (новости, верды, анкеты).
        Карточки 126109/172865 не импортируются — только публикация/редактирование."""
        try:
            from bot.topics import process_all_topics_cycle
        except Exception as e:  # noqa: BLE001
            log.warning("Проверка тем: не удалось импортировать обработчик: %s", e)
            return {}
        try:
            async with self._news_lock:
                return await process_all_topics_cycle(self.bot)
        except Exception as e:  # noqa: BLE001
            log.warning("Проверка тем: ошибка цикла: %s", e)
            return {}

    async def run_cycle(self) -> None:
        """Один тик: проверка всех тем (новости/верды/анкеты) + экономика + население + стабильность."""
        log.info("Цикл обновления начат: %s", datetime.now(timezone.utc).isoformat())

        # 1. Проверка ВСЕХ тем: 65881 новости, 83064 верды/войны, 65885 анкеты
        await self._check_all_topics()

        countries = await self.db.get_all_countries()
        updated = 0
        warnings = []
        pop_diag_logged = False

        for row in countries:
            cid = row["id"]
            name = row["name"] or "?"
            # Block 1: одна строка диагностики по проблемным странам за цикл
            try:
                log_country_news_diagnostics(name)
            except Exception as e:  # noqa: BLE001
                log.debug("Диагностика новостей %s не удалась: %s", name, e)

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
            # Ручные правки админа имеют приоритет над авто-пересчётом
            manual_overrides = _active_manual_overrides(row)
            data = _apply_manual_overrides(data, manual_overrides)
            # Алиасы полей, которые ожидают формулы ядра (soldiers/support_*)
            data["soldiers"] = data.get("army_infantry", 0) or 0
            data["support_war"] = data.get("war_support", 50)
            data["support_gov"] = data.get("support_gov") if data.get("support_gov") is not None else data.get("happiness", 50)

            # 1. Стабильность: только пересчёт флага штрафа фабрик; дезертирство — в блоке 4
            data = apply_stability_change(data, delta_st=0, apply_rebellion=False)
            data["army_infantry"] = int(data.get("soldiers", data.get("army_infantry", 0)) or 0)
            data["soldiers"] = data["army_infantry"]

            # 2. Экономика (тиковый расчёт дохода/расхода, аккумуляторы; учитывает stability_penalty_active)
            data = apply_economy_tick(data)

            # 3. Население: вместимость и рост
            #    Delta_Pop = clamp(Act+LS+Mood+Ev, -10..+10), 12 тиков в сутки,
            #    накопитель pop_accumulator += Delta_Pop / 12
            population_before = max(0, int(data.get("population", 0) or 0))
            # Вместимость зависит ТОЛЬКО от построенных НП (не от населения).
            # Если settlements_json пуст — calculate_capacity считает по стартовому набору (380).
            cap_total = calculate_growth_capacity(data)
            data["population_capacity"] = cap_total
            components = population_growth_components(data)
            # Блок 4: активность = одобренные посты/сводки за 24ч.
            # Суточная дельта распределяется на 12 тиков; счётчик тиков в БД
            # не даёт начислить её повторно при частых запусках и после рестарта.
            activity_state = None
            activity_tick_no = None
            country_is_active = str(data.get("status") or "active").strip().lower() == "active"
            if country_is_active:
                try:
                    from core.population_activity import (
                        consume_tick,
                        ensure_daily_state,
                        update_daily_delta,
                    )

                    activity_state = ensure_daily_state(name)
                    activity_tick_no = consume_tick(name, str(activity_state.get("day") or ""))
                    if activity_tick_no is not None:
                        components["act"] = int(activity_state.get("activity_delta") or 0)
                except Exception as e:  # noqa: BLE001
                    log.warning("Активность населения %s: ошибка: %s", name, e)
                    activity_state = None
                    activity_tick_no = 1
            if (not country_is_active) or activity_tick_no is not None:
                data = apply_population_tick(
                    data,
                    act=components["act"],
                    life_level_delta=components["life_level_delta"],
                    mood=components["mood"],
                    event_pop=components["event_pop"],
                    cap_total=cap_total,
                )
            else:
                # Суточные 12 тиков уже выбраны — повторно дельту не начисляем
                data["delta_pop"] = 0
            delta_pop = int(data.get("delta_pop", 0) or 0)
            # Лог population_activity — один раз в сутки (первый тик)
            if activity_state is not None and activity_tick_no == 1:
                try:
                    update_daily_delta(
                        name,
                        str(activity_state.get("day") or ""),
                        delta_pop,
                        str(activity_state.get("reason") or ""),
                    )
                    await self.db.save_change_log(
                        name,
                        f"[population_activity] {name}: постов за 24ч="
                        f"{activity_state.get('posts_count')}, активность="
                        f"{activity_state.get('activity_delta')}, итоговая суточная дельта="
                        f"{delta_pop} (reason=population_activity)",
                        event_type="population",
                        field="population",
                        old_value=old_state.get("population"),
                        new_value=data.get("population"),
                        reason="population_activity",
                    )
                except Exception as e:  # noqa: BLE001
                    log.debug("Лог population_activity %s: %s", name, e)
            if not pop_diag_logged and str(data.get("status") or "active").strip().lower() == "active":
                log.info(
                    "Delta_Pop диагностика: country=%s status=%s Act=%d LS=%d Mood=%d Ev=%d "
                    "Delta_Pop=%d capacity=%d population=%d pop_accumulator=%.4f",
                    name,
                    data.get("status") or "active",
                    components["act"],
                    components["life_level_delta"],
                    components["mood"],
                    components["event_pop"],
                    delta_pop,
                    cap_total,
                    int(data.get("population", 0) or 0),
                    float(data.get("pop_accumulator", 0.0) or 0.0),
                )
                pop_diag_logged = True

            # 4. Дни отрицательного бюджета (12 тиков = 1 сутки; >3 суток — банкротство)
            budget_now = float(data.get("budget", 0) or 0)
            if budget_now < 0:
                partial = _negative_budget_partial_ticks.get(cid, 0) + 1
                if partial >= _NEG_BUDGET_TICKS_PER_DAY:
                    partial = 0
                    data["negative_budget_days"] = int(data.get("negative_budget_days", 0) or 0) + 1
                _negative_budget_partial_ticks[cid] = partial
            else:
                data["negative_budget_days"] = 0
                _negative_budget_partial_ticks.pop(cid, None)
            neg_days = int(data.get("negative_budget_days", 0) or 0)
            if neg_days > 3:
                data = apply_bankruptcy(data)

            # 5. Прирост добровольцев (дробная ставка 0..+5/сутки) и дезертирство (%),
            #    12 тиков в сутках. Добровольцы переходят из населения в солдат;
            #    дезертиры возвращаются в население.
            #    Только для активных стран: у inactive/afk/neutral и т.п. армия
            #    и население заморожены (никаких добровольцев/дезертиров).
            pop = max(0, int(data.get("population", 0) or 0))
            army = max(0, int(data.get("army_infantry", 0) or 0))
            old_army_before_transfer = army
            old_pop_before_transfer = pop
            transfer_count = 0
            transfer_reason = ""
            army_reason = ""
            army_acc = float(data.get("army_accumulator", 0.0) or 0.0)
            country_status = str(data.get("status") or "active").strip().lower()
            if country_status == "active":
                growth = volunteer_growth(
                    data.get("stability", 70),
                    data.get("happiness", 50),
                    data.get("war_support", 50),
                    data.get("support_gov", 50),
                    budget_now,
                    neg_days,
                )
                # Лимит доли армии: не выше 40% населения. При превышении добровольцев нет,
                # включается лёгкое дезертирство 1%/сутки; сильное дезертирство (стабильность/бюджет)
                # не ослабляем.
                max_army_by_pop = int(pop * 0.40) if pop > 0 else 0
                if growth >= 0 and pop > 0 and army > max_army_by_pop:
                    growth = -1.0
                elif growth > 0 and pop > 0 and army >= max_army_by_pop:
                    growth = 0.0
                if growth > 0:
                    if army_acc < 0:
                        army_acc = 0.0
                    army_acc += float(growth) / 12.0
                    # Точность накопителя: 0.5/12 * 24 может быть чуть меньше 1.0
                    recruits = int(army_acc + 1e-9)
                    if recruits > 0:
                        recruits = min(
                            recruits,
                            max(0, max_army_by_pop - army),
                            max(0, pop - army - 1),
                        )
                        if recruits > 0:
                            army_acc -= recruits
                            if army_acc < 1e-9:
                                army_acc = 0.0
                            pop -= recruits
                            army += recruits
                            transfer_count = recruits
                            transfer_reason = "volunteer"
                            army_reason = "volunteer"
                elif growth < 0:
                    if army_acc > 0:
                        army_acc = 0.0
                    if army > 0:
                        pct = min(100.0, float(abs(growth)))
                        # Отрицательный аккумулятор копит долю суток; раз в 12 тиков —
                        # дезертирство floor(soldiers * pct%) за сутки (минимум 1 при pct > 0).
                        army_acc -= 1.0 / 12.0
                        if army_acc <= -0.999:
                            deserters = min(
                                army,
                                max(1, int(army * (pct / 100.0))) if pct > 0 else 0,
                            )
                            army_acc += 1.0
                            if deserters > 0:
                                army -= deserters
                                pop += deserters
                                transfer_count = deserters
                                transfer_reason = "desertion"
                                army_reason = "desertion"
                    else:
                        army_acc = 0.0
            data["army_infantry"] = army
            data["soldiers"] = army
            data["army_accumulator"] = army_acc
            data["population"] = pop

            # Финальный clamp армии: только при реальном превышении population - 1
            # (мобилизационный лимит применяется только к приросту N при мобилизации)
            data = clamp_army(data)
            army_clamped = bool(data.pop("_army_clamped", False))
            reduction_reason = str(data.pop("_army_reduction_reason", "") or "")
            data.pop("_army_reduction_reasons", None)
            if not army_reason:
                if army_clamped and not reduction_reason:
                    reduction_reason = "army_clamp"
                army_reason = reduction_reason
            elif army_clamped and reduction_reason and reduction_reason not in army_reason:
                army_reason = f"{army_reason}+{reduction_reason}"
            data["army_infantry"] = int(data.get("soldiers", data.get("army_infantry", 0)) or 0)
            data["soldiers"] = data["army_infantry"]

            # Повторно применяем ручные правки, чтобы формулы не затёрли их в этом тике
            if manual_overrides:
                data = _apply_manual_overrides(data, manual_overrides)
                data["soldiers"] = int(data.get("army_infantry", 0) or 0)
                data["support_war"] = data.get("war_support", 50)

            # Block 5: завершение исследований по времени (research_json.active → completed)
            completed_research: list[dict] = []
            try:
                completed_research = complete_due_research(data)
            except Exception as e:  # noqa: BLE001
                log.warning("Завершение исследований %s: ошибка: %s", name, e)

            # Блок 10: завершение строек по таймеру (industry_json)
            completed_buildings: list[dict] = []
            try:
                from core.building_limits import complete_due_buildings

                completed_buildings = complete_due_buildings(data)
            except Exception as e:  # noqa: BLE001
                log.warning("Завершение построек %s: ошибка: %s", name, e)

            # Строительство самих населённых пунктов и трасс
            completed_settlements: list[dict] = []
            try:
                from core.building_limits import complete_due_settlements

                completed_settlements = complete_due_settlements(data)
            except Exception as e:  # noqa: BLE001
                log.warning("Завершение НП %s: ошибка: %s", name, e)

            # Сохраняем в БД
            await self.db.save_country(cid, data)
            updated += 1

            # Блок 10: новость и лог о новых НП/трассах
            for stl in completed_settlements:
                try:
                    kind_label = "Трасса" if stl.get("is_road") else f"Населённый пункт ({stl.get('type_label')})"
                    await self.db.save_change_log(
                        name,
                        f"[building_purchase] {name}: {kind_label} «{stl.get('name')}» построен(а) "
                        f"(reason=building_purchase)",
                        event_type="building_purchase",
                        field="settlements_json",
                        old_value="construction",
                        new_value=str(stl.get("name")),
                        reason="building_purchase",
                    )
                except Exception:  # noqa: BLE001
                    pass
                # Block 4: отдельная запись changes_log reason=capacity_change
                if stl.get("cap_new") is not None and not stl.get("is_road"):
                    try:
                        await self.db.save_change_log(
                            name,
                            f"population_capacity: {stl.get('cap_old')} → {stl.get('cap_new')} "
                            f"(reason=capacity_change, object={stl.get('kind')}, name={stl.get('name')})",
                            event_type="capacity_change",
                            field="population_capacity",
                            old_value=stl.get("cap_old"),
                            new_value=stl.get("cap_new"),
                            reason="capacity_change",
                        )
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    from bot.config import NEWS_TOPIC_ID

                    if stl.get("is_road"):
                        text = f"🛣 В стране <b>{name}</b> построена трасса <b>{stl.get('name')}</b>."
                    else:
                        text = (
                            f"🏘 В стране <b>{name}</b> основан новый населённый пункт "
                            f"<b>{stl.get('name')}</b> ({stl.get('type_label')})."
                        )
                    await self.bot.send_message(
                        TARGET_CHAT_ID,
                        text,
                        parse_mode=ParseMode.HTML,
                        message_thread_id=NEWS_TOPIC_ID,
                    )
                except Exception as e:  # noqa: BLE001
                    log.debug("Новость о НП %s: %s", name, e)

            # Блок 10: новость и лог о завершённых постройках
            for bld in completed_buildings:
                try:
                    await self.db.save_change_log(
                        name,
                        f"[building_complete] {name}: {bld.get('name')} построен(а) в "
                        f"«{bld.get('settlement_name')}» (reason=building_purchase)",
                        event_type="building_complete",
                        field="industry_json",
                        old_value="building",
                        new_value="built",
                        reason="building_purchase",
                    )
                except Exception:  # noqa: BLE001
                    pass
                try:
                    from bot.config import NEWS_TOPIC_ID

                    text = (
                        f"🏗 <b>{name}</b>: в населённом пункте "
                        f"<b>{bld.get('settlement_name')}</b> завершено строительство: "
                        f"<b>{bld.get('name')}</b>. {bld.get('effect') or ''}"
                    )
                    await self.bot.send_message(
                        TARGET_CHAT_ID,
                        text,
                        parse_mode=ParseMode.HTML,
                        message_thread_id=NEWS_TOPIC_ID,
                    )
                except Exception as e:  # noqa: BLE001
                    log.debug("Новость о постройке %s: %s", name, e)

            # changes_log reason=research_done с country и tech_id
            for comp in completed_research:
                secret_mark = ", secret=true" if comp.get("secret") else ""
                await self.db.save_change_log(
                    name,
                    f"[research_done] {name}: исследование завершено "
                    f"tech_id={comp['tech_id']} ({comp.get('name', '')}), reason=research_done{secret_mark}",
                    event_type="research_done",
                    field="research_json",
                    old_value=f"{comp['tech_id']}: in_progress",
                    new_value=f"{comp['tech_id']}: completed",
                    reason="research_done",
                    entity="country",
                )
                if (not comp.get("secret") or bool(comp.get("known_to_all"))) and comp.get("kind") == "research":
                    try:
                        from core.research_publish import publish_research_finish, research_topic_url
                        from api.research_service import set_active_message_id

                        message_id = comp.get("message_id")
                        known_to_all = comp.get("known_to_all")
                        new_mid, published = await publish_research_finish(
                            self.bot,
                            name,
                            comp["tech_id"],
                            message_id=message_id,
                            known_to_all=known_to_all,
                            published=comp.get("published"),
                        )
                        if published:
                            set_active_message_id(
                                name,
                                comp["tech_id"],
                                new_mid,
                                published=True,
                                topic_url=research_topic_url(),
                            )
                    except Exception as e:  # noqa: BLE001
                        log.warning("Публикация завершения исследования %s: %s", comp["tech_id"], e)
                # Block 7: уведомление кураторам о завершении (дедуп внутри)
                try:
                    from core.research_publish import notify_research_curators

                    await notify_research_curators(
                        self.bot, name, comp["tech_id"], "finish"
                    )
                except Exception as e:  # noqa: BLE001
                    log.debug("Уведомление кураторов о завершении %s: %s", comp["tech_id"], e)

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
                if field == "army_infantry" and army_reason:
                    continue
                if field == "population" and transfer_count:
                    # Перевод населения в солдат/обратно логируем отдельно с точными значениями
                    continue
                old_val = old_state[field]
                new_val = data.get(field, 0)
                if _value_changed(old_val, new_val):
                    extra = f", delta_pop={delta_pop}" if field == "population" else ""
                    await self.db.save_change_log(
                        name,
                        f"{field}: {_fmt_change_value(old_val)} → {_fmt_change_value(new_val)} (reason=population{extra})",
                        "population",
                    )
            if transfer_count and transfer_reason:
                old_army_log = old_state["army_infantry"]
                new_army_log = data.get("army_infantry", 0)
                if _value_changed(old_army_log, new_army_log):
                    await self.db.save_change_log(
                        name,
                        f"army_infantry: {_fmt_change_value(old_army_log)} → {_fmt_change_value(new_army_log)} "
                        f"(reason={transfer_reason}, transfer={transfer_count})",
                        "population",
                        field="army_infantry",
                        old_value=old_army_log,
                        new_value=new_army_log,
                        reason=transfer_reason,
                    )
                new_pop_log = data.get("population", 0)
                if _value_changed(old_pop_before_transfer, new_pop_log):
                    sign = "+" if transfer_reason == "desertion" else "-"
                    await self.db.save_change_log(
                        name,
                        f"population: {_fmt_change_value(old_pop_before_transfer)} → {_fmt_change_value(new_pop_log)} "
                        f"(reason={transfer_reason}, transfer={sign}{transfer_count})",
                        "population",
                        field="population",
                        old_value=old_pop_before_transfer,
                        new_value=new_pop_log,
                        reason=transfer_reason,
                    )
            elif army_reason:
                old_army = old_state["army_infantry"]
                new_army = data.get("army_infantry", 0)
                if _value_changed(old_army, new_army):
                    await self.db.save_change_log(
                        name,
                        f"army_infantry: {_fmt_change_value(old_army)} → {_fmt_change_value(new_army)} (reason={army_reason})",
                        "population",
                        field="army_infantry",
                        old_value=old_army,
                        new_value=new_army,
                        reason=army_reason,
                    )

            # Предупреждение о стагнации населения
            cap = cap_total
            pop = data.get("population", 0)
            if cap <= pop:
                warnings.append(name)

        # Блок 10 (группировки): завершение строек военных объектов на базе
        try:
            from core.building_limits import complete_due_faction_buildings

            complete_due_faction_buildings()
        except Exception as e:  # noqa: BLE001
            log.warning("Завершение построек группировок: %s", e)

        admin_settings = get_admin_settings()
        if warnings and ADMIN_ID and admin_settings.get("admin_notifications", "1") == "1":
            warn_text = (
                "⚠️ <b>Население не растёт (capacity = population):</b>\n"
                + "\n".join(f"• {n}" for n in warnings[:10])
            )
            try:
                await self.bot.send_message(ADMIN_ID, warn_text)
            except Exception:
                pass

        log.info("Цикл завершён: обновлено стран %d, предупреждений %d", updated, len(warnings))

        # Публикация карточек стран и группировок (если включена авто-публикация)
        if admin_settings.get("auto_publish_cards", "1") == "1":
            try:
                await self.publish_all_cards()
            except Exception as e:  # noqa: BLE001
                log.exception("Ошибка публикации карточек: %s", e)
    # -----------------------------------------------------------------------
    # Публикация карточек стран и группировок в темы (каждые 2 часа)
    # -----------------------------------------------------------------------
    async def publish_all_cards(self) -> None:
        """Публиковать все карточки стран и группировок в соответствующие темы."""
        if get_admin_settings().get("auto_publish_cards", "1") != "1":
            log.info("Авто-публикация карточек отключена в настройках бота")
            return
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
                activity = None
                try:
                    from core.population_activity import get_daily_activity

                    activity = get_daily_activity(name)
                except Exception:  # noqa: BLE001
                    activity = None
                card_text = build_country_card(row, prev=prev, summary=summary, activity=activity)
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
                "SELECT * FROM factions WHERE status = 'active' ORDER BY name"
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
                faction_data = dict(row)
                try:
                    from core.building_limits import list_faction_buildings

                    faction_data["buildings"] = list_faction_buildings(fid)
                except Exception:  # noqa: BLE001
                    faction_data["buildings"] = []
                summary = await summarize_faction_news(name)
                card_text = build_faction_card(faction_data, summary=summary)
                try:
                    card_message_id = faction_data.get("card_message_id")
                except Exception:  # noqa: BLE001
                    card_message_id = None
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
