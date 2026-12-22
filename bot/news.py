"""
bot/news.py
Модерация новостей из темы (раздел 3 ТЗ).

Хэндлер ловит сообщения из темы новостей (TARGET_CHAT_ID + TARGET_TOPIC_ID),
сохраняет их в pending_news. Планировщик обрабатывает их пачками (по 10 за цикл):
LLM извлекает событие, Python применяет изменения по жёстким формулам,
карточка страны обновляется в теме.
"""
from __future__ import annotations

import json
import logging
import aiohttp
from typing import Any

from aiogram import Router, F, Bot
from aiogram.types import Message
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest

from .config import (
    TARGET_CHAT_ID,
    TARGET_TOPIC_ID,
    TOPIC_CARDS_COUNTRIES,
    DEEPSEEK_API_KEY,
    DEEPSEEK_BASE_URL,
    DEEPSEEK_MODEL,
    ADMIN_ID,
    log,
)
from .db import (
    save_pending_news,
    get_pending_news,
    mark_news_processed,
    save_change_log,
    get_country_by_name,
    update_country_field_by_id,
    get_country_by_id,
    get_card_message,
    save_card_message,
    safe_get,
    _now_iso,
)
from .cards import build_country_card
from core.military import apply_stability_change

router = Router(name="warlord_news")

# ---------------------------------------------------------------------------
# Сопоставление имён стран и алиасов
# ---------------------------------------------------------------------------

# Страны, о которых упоминается в новостях, но которых нет в БД — уведомляем админа один раз
_warned_unknown_countries: set[str] = set()

# Алиасы стран (сокращения → полное название)
COUNTRY_ALIASES: dict[str, str] = {
    "рк": "руска краина",
    "руска": "руска краина",
    "хиппи": "хиппиланд",
    "хпл": "хиппиланд",
}


def _find_country_by_name_or_alias(name: str) -> str | None:
    """Ищет страну по имени (регистронезависимо, частичное совпадение) или алиасу.
    Возвращает точное название из БД или None."""
    from .db import get_country_by_name, get_active_countries

    if not isinstance(name, str) or not name.strip():
        return None
    name_lower = name.strip().lower()

    # 1. Точное совпадение
    c = get_country_by_name(name.strip())
    if c:
        return c["name"]

    # 2. Частичное совпадение (одно имя входит в другое)
    countries = get_active_countries()
    for c in countries:
        cn = safe_get(c, "name")
        if cn and (cn.lower() in name_lower or name_lower in cn.lower()):
            return cn

    # 3. По алиасу
    alias_target = COUNTRY_ALIASES.get(name_lower)
    if alias_target:
        for c in countries:
            cn = safe_get(c, "name")
            if cn and cn.lower() == alias_target:
                return cn

    return None


async def _notify_admin_unknown_country(bot: Bot, country_name: str) -> None:
    """Одноразовое уведомление админа о неизвестной стране (не спамить)."""
    if country_name in _warned_unknown_countries:
        return
    _warned_unknown_countries.add(country_name)
    if bot and ADMIN_ID:
        try:
            await bot.send_message(
                ADMIN_ID,
                f"⚠️ Страна '<b>{country_name}</b>' упомянута в новости, но не создана в БД.\n"
                f"Создайте её через обработку анкет (кнопка '🔄 Обработать все темы сейчас').",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass


# ---------------------------------------------------------------------------
# ХЭНДЛЕР: ловим посты из темы новостей и кладем в pending_news
# ---------------------------------------------------------------------------

@router.message(F.chat.id == TARGET_CHAT_ID, F.message_thread_id == TARGET_TOPIC_ID)
async def handle_news_topic(message: Message) -> None:
    """Сохраняет пост из темы новостей в pending_news на последующую модерацию."""
    if not TARGET_CHAT_ID or not TARGET_TOPIC_ID:
        log.warning("TARGET_CHAT_ID / TARGET_TOPIC_ID не настроены — новости не принимаются")
        return

    text = message.text or message.caption or ""
    if not text.strip():
        return

    # Пытаемся определить страну по названию в тексте (простой поиск)
    country_name: str | None = None
    from .db import get_active_countries
    countries = get_active_countries()
    for c in countries:
        cn = safe_get(c, "name")
        if cn and cn in text:
            country_name = cn
            break

    news_id = save_pending_news(
        country_name=country_name,
        content=text,
        message_id=message.message_id,
        chat_id=message.chat.id,
        thread_id=message.message_thread_id,
    )
    log.info("Новость сохранена в pending_news id=%s country=%s", news_id, country_name)


# ---------------------------------------------------------------------------
# LLM: извлечение события из текста новости
# ---------------------------------------------------------------------------

NEWS_EXTRACTION_PROMPT = """Ты — аналитик проекта Warlord RP. Извлеки событие из текста новости и верни JSON.

Типы событий:
1. faction_recruit — набор людей в группировку/фракцию. Поля: faction_name, count.
2. country_event — событие, меняющее показатели страны: война, мобилизация, налоги, строительство, бедствие, праздник, реформа. Поля: country_name, field_changes (объект с population, budget, army_infantry, stability, happiness, war_support), summary.
3. other — не относится к игре (разговор, приветствие, оффтоп).

Правила:
- Если в тексте есть название страны и изменение цифр (население, бюджет, армия, стабильность и т.п.) — это country_event.
- Если в тексте есть набор в группу/фракцию — faction_recruit.
- Если не ясно — other.

Верни ТОЛЬКО JSON без markdown, без ```json, без текста до и после.

Примеры:
Вход: "Набор в ЧВК Вагнер: +10 бойцов"
Выход: {{"event_type":"faction_recruit","faction_name":"ЧВК Вагнер","count":10}}

Вход: "В России mobilizatsiya, армия +500, стабильность -5"
Выход: {{"event_type":"country_event","country_name":"Россия","field_changes":{{"army_infantry":500,"stability":-5}},"summary":"Мобилизация в России"}}

Вход: "В США налоги повышены, бюджет +10000"
Выход: {{"event_type":"country_event","country_name":"США","field_changes":{{"budget":10000}},"summary":"Повышение налогов в США"}}

Вход: "Привет всем, как дела?"
Выход: {{"event_type":"other"}}

Текст новости: {text}

JSON:"""


async def extract_event_from_news(text: str) -> dict[str, Any]:
    """Отправляет текст новости в LLM и возвращает извлечённое событие (dict)."""
    if not DEEPSEEK_API_KEY:
        return {"event_type": "other"}

    headers = {
        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": DEEPSEEK_MODEL,
        "messages": [
            {"role": "system", "content": "Ты извлекаешь события из новостей Warlord RP. Отвечай только JSON."},
            {"role": "user", "content": NEWS_EXTRACTION_PROMPT.format(text=text)},
        ],
        "temperature": 0.1,
        "max_tokens": 500,
    }

    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{DEEPSEEK_BASE_URL}/chat/completions",
                headers=headers,
                json=payload,
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                if resp.status != 200:
                    log.error("LLM error %s: %s", resp.status, await resp.text())
                    return {"event_type": "other"}
                data = await resp.json()
                raw = data["choices"][0]["message"]["content"].strip()
                # Убираем возможные markdown-обёртки
                if raw.startswith("```json"):
                    raw = raw[7:]
                if raw.startswith("```"):
                    raw = raw[3:]
                if raw.endswith("```"):
                    raw = raw[:-3]
                raw = raw.strip()
                # Безопасный парсинг JSON: извлекаем первый валидный объект
                return _parse_json_safe(raw)
    except Exception as e:
        log.exception("Ошибка извлечения события из новости: %s", e)
        return {"event_type": "other"}


def _parse_json_safe(raw: str) -> dict[str, Any]:
    """Безопасный парсинг JSON: извлекает первый валидный JSON-объект из строки.
    Если не удаётся — возвращает {'event_type': 'other'}."""
    import json

    if not isinstance(raw, str) or not raw.strip():
        return {"event_type": "other"}

    # Попытка 1: обычный парсинг
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            return obj
    except (json.JSONDecodeError, TypeError, ValueError):
        pass

    # Попытка 2: найти первый '{' и последнюю '}'
    start = raw.find("{")
    end = raw.rfind("}")
    if start != -1 and end != -1 and end > start:
        candidate = raw[start : end + 1]
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                return obj
        except (json.JSONDecodeError, TypeError, ValueError):
            pass

    # Попытка 3: raw_decode от первого '{'
    if start != -1:
        decoder = json.JSONDecoder()
        try:
            obj, _ = decoder.raw_decode(raw, start)
            if isinstance(obj, dict):
                return obj
        except (json.JSONDecodeError, TypeError, ValueError):
            pass

    log.warning("Не удалось распарсить JSON: %s", raw[:200])
    return {"event_type": "other"}


def extract_event_fallback(text: str, countries: list[dict] | None = None) -> dict[str, Any]:
    """Fallback-извлечение события по ключевым словам, если LLM вернул 'other'.
    Распознаёт набор в фракцию и события страны по простым паттернам."""
    import re

    text_lower = text.lower()

    # --- faction_recruit: набор в группу ---
    recruit_patterns = [
        r"набор\s+в\s+([^\s:,;.!?]+)",
        r"набираем\s+в\s+([^\s:,;.!?]+)",
        r"приём\s+в\s+([^\s:,;.!?]+)",
    ]
    for pat in recruit_patterns:
        m = re.search(pat, text_lower)
        if m:
            faction_name = m.group(1).strip().title()
            # ищем число
            num_m = re.search(r"(\d+)\s*бойц", text_lower) or re.search(r"(\d+)\s*человек", text_lower) or re.search(r"\+(\d+)", text_lower)
            count = int(num_m.group(1)) if num_m else 1
            return {"event_type": "faction_recruit", "faction_name": faction_name, "count": count}

    # --- country_event: событие страны ---
    # Ищем название страны в тексте (частичное совпадение в обе стороны)
    country_name = None
    if countries:
        for c in countries:
            cn = safe_get(c, "name")
            if not cn:
                continue
            cn_lower = cn.lower()
            if cn_lower in text_lower or text_lower in cn_lower:
                country_name = cn
                break

    if country_name:
        field_changes: dict[str, int] = {}

        # 인구 / население
        pop_m = re.search(r"населен(?:ия|и)\s*[+-]?=?\s*(\d+)", text_lower) or re.search(r"pop.*?([+-]\d+)", text_lower)
        if pop_m:
            field_changes["population"] = int(pop_m.group(1))

        # бюджет
        bud_m = re.search(r"бюджет.*?([+-]\d+)", text_lower)
        if bud_m:
            field_changes["budget"] = int(bud_m.group(1))

        # армия / пехота
        army_m = re.search(r"арми.*?([+-]\d+)", text_lower) or re.search(r"пехота.*?([+-]\d+)", text_lower)
        if army_m:
            field_changes["army_infantry"] = int(army_m.group(1))

        # стабильность
        stab_m = re.search(r"стабильност.*?([+-]\d+)", text_lower)
        if stab_m:
            field_changes["stability"] = int(stab_m.group(1))

        # счастье
        hap_m = re.search(r"счаст.*?([+-]\d+)", text_lower)
        if hap_m:
            field_changes["happiness"] = int(hap_m.group(1))

        # поддержка войны
        ws_m = re.search(r"поддержк.*?войн.*?([+-]\d+)", text_lower) or re.search(r"военн.*?поддержк.*?([+-]\d+)", text_lower)
        if ws_m:
            field_changes["war_support"] = int(ws_m.group(1))

        if field_changes:
            return {
                "event_type": "country_event",
                "country_name": country_name,
                "field_changes": field_changes,
                "summary": f"Событие в {country_name} (fallback)",
            }

    return {"event_type": "other"}


# ---------------------------------------------------------------------------
# Применение события (Python, жёсткие формулы — без галлюцинаций ИИ)
# ---------------------------------------------------------------------------

async def _apply_faction_recruit(event: dict[str, Any]) -> None:
    """Увеличивает strength фракции на count. Создаёт фракцию если её нет."""
    faction_name = event.get("faction_name")
    count = event.get("count", 0)
    if not faction_name or not count:
        return

    from .db import _connect, save_change_log
    import sqlite3
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT id, strength FROM factions WHERE name = ?", (faction_name,)
        ).fetchone()
        if not row:
            # Создаём фракцию со стартовыми значениями
            conn.execute(
                """INSERT INTO factions (name, strength, budget, status, description, created_at)
                   VALUES (?, 0, 0, 'active', ?, ?)""",
                (faction_name, f"Фракция '{faction_name}'", _now_iso()),
            )
            conn.commit()
            row = conn.execute(
                "SELECT id, strength FROM factions WHERE name = ?", (faction_name,)
            ).fetchone()
            log.info("Фракция '%s' создана (strength=0)", faction_name)
        new_strength = int(row["strength"] or 0) + int(count)
        conn.execute(
            "UPDATE factions SET strength = ? WHERE id = ?",
            (new_strength, row["id"]),
        )
        conn.commit()
        save_change_log(
            country_name=None,
            content=f"Набор в '{faction_name}': +{count} бойцов (strength 0 → {new_strength})",
            event_type="faction_recruit",
        )
        log.info("Фракция %s: strength → %s", faction_name, new_strength)
    finally:
        conn.close()


async def _apply_country_event_to_db(event: dict[str, Any]) -> bool:
    """Применяет изменения к полям страны и пишет changes_log. Не публикует карточку.
    Возвращает True, если страна была реально обновлена."""
    country_name = event.get("country_name")
    field_changes = event.get("field_changes", {}) or {}
    summary = event.get("summary", "")

    if not country_name:
        return False

    country = get_country_by_name(country_name)
    if not country:
        log.warning("Страна '%s' не найдена для события", country_name)
        return False

    cid = country["id"]
    changes_parts: list[str] = []

    stability_delta = field_changes.pop("stability", None)

    for field, delta in field_changes.items():
        allowed = {"population", "budget", "army_infantry", "happiness", "war_support"}
        if field not in allowed:
            continue
        cur = safe_get(country, field, 0)
        try:
            new_val = int(cur) + int(delta)
        except (ValueError, TypeError):
            continue
        # Жёсткие границы
        if field in ("happiness", "war_support"):
            new_val = max(0, min(100, new_val))
        elif field == "population":
            new_val = max(0, new_val)
        elif field == "army_infantry":
            new_val = max(0, new_val)
        elif field == "budget":
            new_val = max(0, new_val)

        ok, msg = update_country_field_by_id(cid, field, str(new_val), admin_id=None)
        if ok:
            changes_parts.append(f"{field}: {cur} → {new_val}")

    # Стабильность применяется по формуле (бунты при <25, штраф фабрик при 25-49)
    if stability_delta is not None:
        cur_stab = safe_get(country, "stability", 70)
        try:
            new_stab = int(cur_stab) + int(stability_delta)
        except (ValueError, TypeError):
            new_stab = cur_stab
        # Применяем через формулу apply_stability_change
        data_for_stab = {"stability": cur_stab, "soldiers": safe_get(country, "army_infantry", 0)}
        data_for_stab = apply_stability_change(data_for_stab, delta_st=int(stability_delta))
        new_stab = data_for_stab["stability"]
        stability_changed = new_stab != cur_stab
        if stability_changed:
            ok, msg = update_country_field_by_id(cid, "stability", str(new_stab), admin_id=None)
            if ok:
                changes_parts.append(f"stability: {cur_stab} → {new_stab}")
                if data_for_stab.get("stability_penalty_active"):
                    changes_parts.append("штраф стабильности: доходы фабрик /2")
                if data_for_stab.get("stability", 100) < 25:
                    changes_parts.append("бунт: солдаты -20%")

    # Нет реальных изменений — не перерисовываем карточку (не спамим)
    if not changes_parts:
        log.info("Страна %s: изменений нет, карточку не перерисовываем", country_name)
        return False

    # Лог изменений
    content = f"{summary}\n" + "; ".join(changes_parts) if summary else "; ".join(changes_parts)
    save_change_log(country_name=country_name, content=content, event_type="country_event")

    return True


async def apply_extracted_event(event: dict[str, Any], bot: Bot, publish_card: bool = False) -> bool:
    """Применяет извлечённое событие: обновляет БД, пишет changes_log, опционально обновляет карточку.
    Возвращает True, если страна была реально обновлена."""
    event_type = event.get("event_type")

    if event_type == "faction_recruit":
        await _apply_faction_recruit(event)
        return False
    elif event_type == "country_event":
        country_updated = await _apply_country_event_to_db(event)
        if country_updated and publish_card and bot:
            # Публикуем карточку в тему
            country_name = event.get("country_name")
            country = get_country_by_name(country_name)
            if country:
                card_text = build_country_card(country)
                card = get_card_message(country_name)
                try:
                    updated = False
                    if card:
                        try:
                            await bot.edit_message_text(
                                chat_id=TARGET_CHAT_ID,
                                message_id=card["message_id"],
                                text=card_text,
                                parse_mode=ParseMode.HTML,
                            )
                            updated = True
                        except TelegramBadRequest as edit_err:
                            log.warning(
                                "Не удалось обновить карточку страны %s (message_id=%s), публикую новую: %s",
                                country_name,
                                card["message_id"],
                                edit_err,
                            )
                    if not updated:
                        msg = await bot.send_message(
                            TARGET_CHAT_ID,
                            card_text,
                            parse_mode=ParseMode.HTML,
                            message_thread_id=TOPIC_CARDS_COUNTRIES,
                        )
                        save_card_message(
                            country_name=country_name,
                            message_id=msg.message_id,
                            chat_id=TARGET_CHAT_ID,
                            thread_id=TOPIC_CARDS_COUNTRIES,
                        )
                except Exception as e:
                    log.exception("Не удалось опубликовать карточку страны %s: %s", country_name, e)
        return country_updated
    else:
        log.info("Событие пропущено (type=%s): %s", event_type, event)
        return False


# ---------------------------------------------------------------------------
# Пакетная обработка pending_news (вызывается из планировщика)
# ---------------------------------------------------------------------------

async def process_pending_news(bot: Bot, batch_size: int = 10, thread_id: int | None = None) -> tuple[int, int]:
    """Обрабатывает до batch_size необработанных новостей.
    Если thread_id задан — обрабатывает только новости из этой темы.
    Возвращает (число обработанных, число стран для которых обновлены карточки)."""
    news_list = get_pending_news(limit=batch_size, thread_id=thread_id)
    if not news_list:
        return 0, 0

    processed = 0
    updated_countries = 0
    for news in news_list:
        news_id = news["id"]
        text = news["content"]
        try:
            event = await extract_event_from_news(text)

            # Если LLM не распознал событие — пробуем ключевые слова
            if event.get("event_type") == "other":
                from .db import get_active_countries
                countries = get_active_countries()
                fallback_event = extract_event_fallback(text, countries)
                if fallback_event.get("event_type") != "other":
                    log.info("Fallback распознал событие: %s", fallback_event)
                    event = fallback_event
                else:
                    # Событие не распознано ни LLM, ни fallback — логируем и пропускаем
                    log.info("Событие не распознано (type=other): %s", text[:100])
                    mark_news_processed(news_id)
                    processed += 1
                    continue

            # Если это событие страны — проверяем, есть ли страна в БД
            if event.get("event_type") == "country_event":
                cname = event.get("country_name")
                if cname:
                    found = _find_country_by_name_or_alias(cname)
                    if found:
                        event["country_name"] = found
                    else:
                        # Страна не найдена — уведомляем админа (один раз) и пропускаем
                        await _notify_admin_unknown_country(bot, cname)
                        mark_news_processed(news_id)
                        processed += 1
                        continue

            country_updated = await apply_extracted_event(event, bot)
            mark_news_processed(news_id)
            processed += 1
            if country_updated:
                updated_countries += 1
        except Exception as e:
            log.exception("Ошибка обработки новости id=%s: %s", news_id, e)
            # Помечаем как обработанную, чтобы не зацикливаться
            mark_news_processed(news_id)

    log.info("Обработано новостей: %d, обновлено стран: %d", processed, updated_countries)
    return processed, updated_countries