"""
bot/news.py
Модерация новостей из темы (раздел 3 ТЗ).

Хэндлер ловит сообщения из темы новостей (TARGET_CHAT_ID + TARGET_TOPIC_ID),
сохраняет их в pending_news. Планировщик обрабатывает их пачками (по 10 за цикл):
LLM извлекает событие, Python применяет изменения по жёстким формулам,
карточка страны обновляется в теме.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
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
    DEEPSEEK_MODEL,
    DEEPSEEK_MODEL_FAST,
    CLOUDFLARE_ACCOUNT_ID,
    CLOUDFLARE_API_TOKEN,
    CLOUDFLARE_MODEL,
    GROQ_API_KEY,
    GROQ_BASE_URL,
    GROQ_MODEL,
    ADMIN_ID,
    log,
)
from .db import (
    save_pending_news,
    get_pending_news,
    get_recent_country_news,
    mark_news_processed,
    save_change_log,
    save_token_usage,
    get_country_by_name,
    update_country_field_by_id,
    get_country_by_id,
    get_card_message,
    save_card_message,
    safe_get,
    _now_iso,
)
from .cards import (
    build_country_card,
    get_previous_country_stats,
    remember_country_stats,
    seed_previous_country_stats,
)
from .ai import DeepSeekHTTPError, deepseek_chat_completion, deepseek_chat_url
from core.military import apply_stability_change

router = Router(name="warlord_news")

# ---------------------------------------------------------------------------
# Сопоставление имён стран и алиасов
# ---------------------------------------------------------------------------

# Страны, о которых упоминается в новостях, но которых нет в БД — уведомляем админа один раз
_warned_unknown_countries: set[str] = set()

# Алиасы стран (сокращения → варианты полного названия в БД)
COUNTRY_ALIASES: dict[str, tuple[str, ...]] = {
    "пао": ("паониция",),
    "pao": ("паониция",),
    "рк": ("руска краина",),
    "руска": ("руска краина",),
    "рейх": ("великий рейх",),
    "сф": ("силезия", "силезская федерация"),
    "силезия": ("силезия", "силезская федерация"),
    "шуань": ("шуаньская республика",),
    "hippiland": ("хиппиланд",),
    "хиппи": ("хиппиланд",),
    "хпл": ("хиппиланд",),
    "хиппиланд": ("хиппиланд",),
    "archidona": ("archidona",),
    "архидона": ("archidona",),
    "исфра": ("исфра",),
    "сип": ("šumadija i pomoravlje",),
    "sip": ("šumadija i pomoravlje",),
    "шумадия": ("šumadija i pomoravlje",),
    "шумадии": ("šumadija i pomoravlje",),
    "поморавле": ("šumadija i pomoravlje",),
}


def _normalize_country_name(value: str) -> str:
    """Нижний регистр, без пунктуации (включая подчёркивания), без лишних пробелов."""
    import re

    text = str(value or "").lower().replace("ё", "е")
    text = re.sub(r"[^\w\s]", "", text, flags=re.UNICODE).replace("_", " ")
    return " ".join(text.split())


def _name_stems_match(a: str, b: str) -> bool:
    """Сравнить два слова с учётом падежных окончаний (первые 4 буквы)."""
    if not a or not b:
        return False
    if a == b:
        return True
    if min(len(a), len(b)) < 4:
        return False
    if abs(len(a) - len(b)) > 3:
        return False
    return a[:4] == b[:4]


def _same_country_name(a: str, b: str) -> bool:
    """Сравнивает нормализованные названия (включая падежи и варианты через запятую)."""
    if not a or not b:
        return False
    if a == b or (min(len(a), len(b)) >= 3 and (a in b or b in a)):
        return True
    wa = [w for w in a.split() if w]
    wb = [w for w in b.split() if w]
    if not wa or not wb:
        return False
    return all(any(_name_stems_match(x, y) for y in wb) for x in wa) and all(
        any(_name_stems_match(y, x) for x in wa) for y in wb
    )


def _country_name_variants(norm_name: str) -> list[list[str]]:
    """Варианты названия страны из БД (через запятую/точку с запятой) + полное."""
    import re

    parts = [p.strip() for p in re.split(r"[,;/]+", norm_name) if p.strip()]
    variants = [[w for w in p.split() if w] for p in parts if p.split()]
    full = [w for w in norm_name.split() if w]
    if full and full not in variants:
        variants.append(full)
    return variants


def _find_country_by_name_or_alias(name: str) -> str | None:
    """Ищет страну по имени (регистронезависимо, без пунктуации, с падежами) или алиасу.
    Возвращает точное название из БД или None."""
    from .db import get_country_by_name, get_active_countries

    if not isinstance(name, str) or not name.strip():
        return None
    raw = name.strip()
    norm = _normalize_country_name(raw)
    if not norm:
        return None

    # 1. Точное совпадение
    c = get_country_by_name(raw)
    if c:
        return c["name"]

    countries = get_active_countries()
    norm_countries: list[tuple[str, str]] = []
    for c in countries:
        cn = safe_get(c, "name")
        if cn:
            norm_countries.append((_normalize_country_name(cn), cn))

    # 2. Нормализованное/нечёткое совпадение (падежи, пунктуация)
    for cn_norm, cn in norm_countries:
        if cn_norm == norm or _same_country_name(cn_norm, norm):
            return cn

    # 2b. Вхождение одного из вариантов названия (например, "силезия" в "силезия силезская федерация")
    if len(norm) >= 3:
        for cn_norm, cn in norm_countries:
            for variant in _country_name_variants(cn_norm):
                vtext = " ".join(variant)
                if vtext and (vtext in norm or norm in vtext):
                    return cn

    # 3. По алиасу (ключ в любом регистре; для длинных алиасов допускаем падежное окончание)
    for alias, targets in COUNTRY_ALIASES.items():
        alias_norm = _normalize_country_name(alias)
        if not alias_norm:
            continue
        alias_match = norm == alias_norm or _name_stems_match(norm, alias_norm)
        if not alias_match and len(alias_norm) >= 4:
            alias_match = norm.startswith(alias_norm) and 0 < len(norm) - len(alias_norm) <= 2
        if not alias_match:
            continue
        for target in targets:
            target_norm = _normalize_country_name(target)
            for cn_norm, cn in norm_countries:
                if _same_country_name(cn_norm, target_norm):
                    return cn

    return None


def _find_countries_in_text(text: str, countries: list[dict] | None = None) -> list[str]:
    """Находит в тексте упоминания стран/алиасов (с учётом падежей и пунктуации);
    возвращает названия из БД в порядке упоминания."""
    import re

    from .db import get_active_countries

    text_norm = _normalize_country_name(text)
    if not text_norm:
        return []
    if countries is None:
        countries = get_active_countries()

    tokens = [(m.group(0), m.start()) for m in re.finditer(r"\w+", text_norm, flags=re.UNICODE)]
    if not tokens:
        return []

    found: list[tuple[int, str]] = []
    seen: set[str] = set()

    def add(pos: int, country_name: str | None) -> None:
        if country_name and country_name not in seen:
            seen.add(country_name)
            found.append((pos, country_name))

    def find_variant(variant: list[str]) -> int | None:
        if not variant:
            return None
        size = len(variant)
        for i in range(0, len(tokens) - size + 1):
            ok = True
            for j, vw in enumerate(variant):
                tw = tokens[i + j][0]
                if not (tw == vw or _name_stems_match(tw, vw)):
                    ok = False
                    break
            if ok:
                return tokens[i][1]
        return None

    # Страны из БД (варианты через запятую + полное название)
    for c in countries:
        cn = safe_get(c, "name")
        if not cn:
            continue
        cn_norm = _normalize_country_name(cn)
        if not cn_norm:
            continue
        for variant in _country_name_variants(cn_norm):
            pos = find_variant(variant)
            if pos is not None:
                add(pos, cn)
                break

    # Алиасы (отдельные слова/токены)
    for alias, targets in COUNTRY_ALIASES.items():
        alias_norm = _normalize_country_name(alias)
        alias_tokens = alias_norm.split()
        if len(alias_tokens) != 1:
            continue
        aw = alias_tokens[0]
        match_pos = None
        for tw, pos in tokens:
            if tw == aw or _name_stems_match(tw, aw):
                match_pos = pos
                break
            if len(aw) >= 4 and tw.startswith(aw) and 0 < len(tw) - len(aw) <= 2:
                match_pos = pos
                break
        if match_pos is None:
            continue
        resolved: str | None = None
        for target in targets:
            target_norm = _normalize_country_name(target)
            for c in countries:
                cn = safe_get(c, "name")
                if cn and _same_country_name(_normalize_country_name(cn), target_norm):
                    resolved = cn
                    break
            if resolved:
                break
        if not resolved:
            resolved = _find_country_by_name_or_alias(alias)
        if resolved:
            add(match_pos, resolved)

    found.sort(key=lambda item: item[0])
    return [cn for _, cn in found]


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

    # Пытаемся определить страну по названию/алиасу в тексте
    found_countries = _find_countries_in_text(text)
    country_name: str | None = found_countries[0] if found_countries else None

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
1. faction_recruit — набор людей в группировку/фракцию с числом. Поля: faction_name, count.
2. country_event — событие, меняющее показатели страны (война, мобилизация, налоги, строительство, бедствие, праздник, реформа) с явными числами. Поля: country_name, field_changes (объект с population, budget, army_infantry, stability, happiness, war_support), summary.
3. diplomacy — союз, договор, соглашение, предложение союза/договора, переговоры, согласие с договором. Поля: country_name (инициатор/основная страна), target_country (вторая сторона, если есть), summary.
4. trade — валютный обмен, торговля, обмен, сделка, экспорт/импорт. Поля: country_name (если есть), target_country (если есть), summary.
5. production — производство, вооружение, выпуск техники/оружия/автоматов, строительство. Поля: country_name (если есть), summary.
6. faction_action — патруль, операция, рейд, набор или иное действие группировки/отряда/бойцов. Поля: faction_name (если есть), country_name (если есть), summary.
7. note — осмысленное действие/событие без чисел, не подходящее под типы выше. Поля: country_name (если есть), summary.
8. other — ТОЛЬКО пост без события: фото, картинка, форма/шаблон, анкета, приветствие, оффтоп, пустой пост.

Правила:
- НИКОГДА не используй other для новостей о дипломатии, союзах, договорах, торговле, валютном обмене, производстве/вооружении, патрулях/наборах/операциях группировок или иных осмысленных действиях — используй diplomacy/trade/production/faction_action/note.
- Если в тексте есть название страны и изменение цифр (население, бюджет, армия, стабильность и т.п.) — это country_event.
- Если в тексте есть набор в группу/фракцию с числом — faction_recruit.
- Названия стран могут быть сокращениями (ПАО, РК, Рейх, СФ, Шуань) — возвращай их как в тексте.
- Если событие осмысленное, но чисел нет и тип не ясен — note, а не other.
- other — только для постов без события (фото, форма, шаблон, приветствие, оффтоп).

Верни ТОЛЬКО JSON без markdown, без ```json, без текста до и после.

Примеры:
Вход: "Набор в ЧВК Вагнер: +10 бойцов"
Выход: {{"event_type":"faction_recruit","faction_name":"ЧВК Вагнер","count":10}}

Вход: "В России mobilizatsiya, армия +500, стабильность -5"
Выход: {{"event_type":"country_event","country_name":"Россия","field_changes":{{"army_infantry":500,"stability":-5}},"summary":"Мобилизация в России"}}

Вход: "Рейх предлагает ПАО союз"
Выход: {{"event_type":"diplomacy","country_name":"Рейх","target_country":"ПАО","summary":"Рейх предлагает ПАО союз"}}

Вход: "СФ запустила валютный обмен"
Выход: {{"event_type":"trade","country_name":"СФ","summary":"Валютный обмен"}}

Вход: "Первые два автомата СФ"
Выход: {{"event_type":"production","country_name":"СФ","summary":"Производство автоматов"}}

Вход: "Бойцы МВО на патрулировании"
Выход: {{"event_type":"faction_action","faction_name":"МВО","summary":"Бойцы МВО на патрулировании"}}

Вход: "Подписано соглашение о культурном обмене"
Выход: {{"event_type":"note","summary":"Культурный обмен"}}

Вход: "Привет всем, как дела?"
Выход: {{"event_type":"other"}}

Вход: "[фото]"
Выход: {{"event_type":"other"}}

Текст новости: {text}

JSON:"""


_LLM_TIMEOUT_SECONDS = 12
_LLM_FAIL_THRESHOLD = 2
_LLM_COOLDOWN_SECONDS = 600
_PROVIDER_RETRY_SECONDS = 300
_llm_fail_count = 0
_llm_skip_until = 0.0
_provider_down_until: dict[str, float] = {}


def _llm_record_failure(reason: str) -> None:
    """Учесть сбой LLM; после нескольких подряд — временно перейти на fallback."""
    global _llm_fail_count, _llm_skip_until
    _llm_fail_count += 1
    if _llm_fail_count >= _LLM_FAIL_THRESHOLD:
        _llm_skip_until = time.monotonic() + _LLM_COOLDOWN_SECONDS
        log.warning(
            "LLM недоступен (%s, сбоев подряд: %d) — fallback-классификация на %d мин",
            reason, _llm_fail_count, _LLM_COOLDOWN_SECONDS // 60,
        )
    else:
        log.warning("LLM недоступен (%s) — fallback-классификация", reason)


async def _llm_complete_deepseek(messages: list[dict[str, str]], max_tokens: int) -> str:
    """Запрос к DeepSeek через единый клиент (/chat/completions)."""
    content, _usage = await deepseek_chat_completion(
        messages=messages,
        model=DEEPSEEK_MODEL,
        max_tokens=max_tokens,
        timeout=_LLM_TIMEOUT_SECONDS,
    )
    if not content:
        raise RuntimeError("пустой ответ")
    return content


async def _llm_complete_cloudflare(messages: list[dict[str, str]], max_tokens: int) -> str:
    """Запрос к Cloudflare Workers AI (резервный провайдер)."""
    url = (
        f"https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}"
        f"/ai/run/{CLOUDFLARE_MODEL}"
    )
    headers = {
        "Authorization": f"Bearer {CLOUDFLARE_API_TOKEN}",
        "Content-Type": "application/json",
    }
    payload = {
        "messages": messages,
        "temperature": 0.1,
        "max_tokens": max_tokens,
    }
    async with aiohttp.ClientSession() as session:
        async with session.post(
            url,
            headers=headers,
            json=payload,
            timeout=aiohttp.ClientTimeout(total=_LLM_TIMEOUT_SECONDS),
        ) as resp:
            if resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status}")
            data = await resp.json()
    result = data.get("result") if isinstance(data, dict) else None
    if isinstance(result, dict):
        if isinstance(result.get("response"), str) and result["response"].strip():
            return result["response"]
        choices = result.get("choices")
        if isinstance(choices, list) and choices:
            content = (choices[0].get("message") or {}).get("content")
            if isinstance(content, str) and content.strip():
                return content
    raise RuntimeError("пустой ответ")


async def _llm_complete_groq(messages: list[dict[str, str]], max_tokens: int) -> str:
    """Запрос к Groq (OpenAI-совместимый /chat/completions, резервный провайдер)."""
    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": GROQ_MODEL,
        "messages": messages,
        "temperature": 0.1,
        "max_tokens": max_tokens,
    }
    async with aiohttp.ClientSession() as session:
        async with session.post(
            f"{GROQ_BASE_URL}/chat/completions",
            headers=headers,
            json=payload,
            timeout=aiohttp.ClientTimeout(total=_LLM_TIMEOUT_SECONDS),
        ) as resp:
            if resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status}")
            data = await resp.json()
            return data["choices"][0]["message"]["content"]


_TIMEOUT_ERRORS = (TimeoutError, asyncio.TimeoutError)


async def _llm_complete_with_timeout_retry(
    name: str,
    complete: Any,
    messages: list[dict[str, str]],
    max_tokens: int,
) -> str:
    """1 повтор при TimeoutError провайдера; при повторном таймауте — пробрасываем."""
    for attempt in range(2):
        try:
            return await complete(messages, max_tokens)
        except _TIMEOUT_ERRORS:
            if attempt == 0:
                log.warning("LLM-провайдер %s: TimeoutError — повтор 1/1", name)
                continue
            raise
    raise RuntimeError("timeout retry exhausted")


# ---------------------------------------------------------------------------
# Краткий пересказ последних новостей страны для карточки
# ---------------------------------------------------------------------------

_SUMMARY_CACHE_TTL_SECONDS = 3600
_SUMMARY_MAX_NEWS = 3
_SUMMARY_MAX_NEWS_CHARS = 300
_SUMMARY_MAX_TOKENS = 80
_SUMMARY_MAX_CHARS = 200
_SUMMARY_MAX_SENTENCES = 2
_SUMMARY_FALLBACK_TEXT = "пересказ недоступен"
_SUMMARY_FAIL_COOLDOWN_SECONDS = 300
_summary_cache: dict[str, tuple[float, str]] = {}
_summary_latest_key_by_country: dict[str, str] = {}
_summary_fail_until = 0.0
_summary_endpoint_logged = False


def _summary_cache_key(
    country_name: str,
    texts: list[str],
    ids: list | None = None,
) -> str:
    """Ключ кэша: sha256(имя страны + id новостей + тексты новостей)."""
    parts: list[str] = []
    for idx, text in enumerate(texts):
        news_id = ids[idx] if ids is not None and idx < len(ids) else ""
        parts.append(f"{news_id}:{text}")
    raw = str(country_name) + "\n" + "\n".join(parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _summary_cache_get(key: str) -> str | None:
    entry = _summary_cache.get(key)
    if not entry:
        return None
    ts, value = entry
    if time.time() - ts > _SUMMARY_CACHE_TTL_SECONDS:
        _summary_cache.pop(key, None)
        return None
    return value


def _shorten_summary(raw: str) -> str:
    """Нормализует пересказ: до 2 предложений и не длиннее 200 символов."""
    text = " ".join((raw or "").split())
    if not text:
        return ""
    sentences = re.split(r"(?<=[.!?…])\s+", text)
    text = " ".join(s for s in sentences[:_SUMMARY_MAX_SENTENCES] if s).strip()
    if len(text) <= _SUMMARY_MAX_CHARS:
        return text
    cut = text[:_SUMMARY_MAX_CHARS - 1].rstrip()
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0].rstrip()
    return (cut or text[: _SUMMARY_MAX_CHARS - 1]).rstrip() + "…"


def _summary_model_candidates() -> list[str]:
    primary = (DEEPSEEK_MODEL_FAST or DEEPSEEK_MODEL or "").strip()
    main = (DEEPSEEK_MODEL or "").strip()
    candidates: list[str] = []
    for model in (primary, main):
        if not model:
            continue
        for name in (model, f"standard/{model}" if "/" not in model else ""):
            if name and name not in candidates:
                candidates.append(name)
    return candidates


def _log_summary_endpoint_once() -> None:
    global _summary_endpoint_logged
    if _summary_endpoint_logged:
        return
    _summary_endpoint_logged = True
    candidates = _summary_model_candidates()
    log.info(
        "Пересказ новостей: endpoint=%s, FAST-модель=%s (варианты: %s)",
        deepseek_chat_url(),
        candidates[0] if candidates else "—",
        ", ".join(candidates) or "—",
    )


async def _llm_complete_summary(
    messages: list[dict[str, str]],
) -> tuple[str, int, int]:
    """Короткий запрос к FAST-модели с отключённым reasoning для пересказа новостей."""
    if not DEEPSEEK_API_KEY:
        raise RuntimeError("DEEPSEEK_API_KEY не задан")
    candidates = _summary_model_candidates()
    if not candidates:
        raise RuntimeError("DEEPSEEK_MODEL_FAST/DEEPSEEK_MODEL не задан")
    last_error: Exception | None = None
    for idx, model in enumerate(candidates):
        try:
            content, usage = await deepseek_chat_completion(
                messages=messages,
                model=model,
                max_tokens=_SUMMARY_MAX_TOKENS,
                timeout=_LLM_TIMEOUT_SECONDS,
                reasoning=False,
            )
            input_tokens = int(usage.get("prompt_tokens") or 0)
            output_tokens = int(usage.get("completion_tokens") or 0)
            return content.strip(), input_tokens, output_tokens
        except DeepSeekHTTPError as e:
            last_error = e
            if e.status in (400, 404) and idx < len(candidates) - 1:
                log.info(
                    "Пересказ: модель %s вернула HTTP %s — пробую %s",
                    model,
                    e.status,
                    candidates[idx + 1],
                )
                continue
            raise
    if last_error is not None:
        raise last_error
    raise RuntimeError("не удалось получить пересказ")


async def summarize_country_news(country_name: str) -> str:
    """Краткий пересказ (1–2 предложения, ≤ 200 символов) последних новостей страны.
    Кэш по sha256(имя + id новостей + тексты) на 1 час; новые новости меняют id/состав
    и инвалидируют прежний кэш; без новостей LLM не вызывается."""
    global _summary_fail_until
    no_news = "нет новых новостей"
    model = DEEPSEEK_MODEL_FAST or DEEPSEEK_MODEL
    items = get_recent_country_news(country_name, limit=_SUMMARY_MAX_NEWS)
    pairs: list[tuple[object, str]] = []
    for item in items:
        text = str(item.get("content") or "").strip()[:_SUMMARY_MAX_NEWS_CHARS]
        if text:
            pairs.append((item.get("id"), text))
    pairs = pairs[:_SUMMARY_MAX_NEWS]
    if not pairs:
        save_token_usage(
            model=model, input_tokens=0, output_tokens=0, cached=1, route="summary"
        )
        return no_news

    texts = [text for _, text in pairs]
    ids = [news_id for news_id, _ in pairs]
    key = _summary_cache_key(country_name, texts, ids)
    prev_key = _summary_latest_key_by_country.get(country_name)
    if prev_key and prev_key != key:
        _summary_cache.pop(prev_key, None)
    _summary_latest_key_by_country[country_name] = key
    cached = _summary_cache_get(key)
    if cached is not None:
        save_token_usage(
            model=model,
            input_tokens=sum(len(t) for t in texts) // 4,
            output_tokens=max(1, len(cached) // 4),
            cached=1,
            route="summary",
        )
        return cached

    if time.monotonic() < _summary_fail_until:
        save_token_usage(
            model=model, input_tokens=0, output_tokens=0, cached=0, route="summary"
        )
        return _SUMMARY_FALLBACK_TEXT

    _log_summary_endpoint_once()
    news_block = "\n".join(f"- {t}" for t in texts)
    messages = [
        {
            "role": "system",
            "content": (
                "Ты кратко пересказываешь новости Warlord RP. Только факты из текста, "
                "без выдумок. Напиши ОДНО предложение (до 20 слов) или ДВА коротких "
                "предложения (всего до 25 слов). Выбери 1–2 главных события."
            ),
        },
        {
            "role": "user",
            "content": (
                f"Страна: {country_name}\nНовости:\n{news_block}\n\n"
                "Напиши ОДНО предложение (до 20 слов) или ДВА коротких предложения "
                "(всего до 25 слов). Только факты. Выбери 1–2 главных события."
            ),
        },
    ]
    try:
        raw, input_tokens, output_tokens = await _llm_complete_summary(messages)
        text = _shorten_summary(raw)
        if not text:
            raise RuntimeError("пустой ответ")
        save_token_usage(
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached=0,
            route="summary",
        )
        _summary_cache[key] = (time.time(), text)
        _summary_fail_until = 0.0
        return text
    except Exception as e:  # noqa: BLE001
        if time.monotonic() >= _summary_fail_until:
            _summary_fail_until = time.monotonic() + _SUMMARY_FAIL_COOLDOWN_SECONDS
            log.warning(
                "Не удалось получить пересказ новостей (endpoint=%s, model=%s): %s — "
                "fallback «%s» на %d мин",
                deepseek_chat_url(),
                DEEPSEEK_MODEL_FAST or DEEPSEEK_MODEL,
                e,
                _SUMMARY_FALLBACK_TEXT,
                _SUMMARY_FAIL_COOLDOWN_SECONDS // 60,
            )
        save_token_usage(
            model=model, input_tokens=0, output_tokens=0, cached=0, route="summary"
        )
        return _SUMMARY_FALLBACK_TEXT


async def extract_event_from_news(text: str) -> dict[str, Any]:
    """Отправляет текст новости в LLM и возвращает извлечённое событие (dict).
    Провайдеры перебираются по очереди: DeepSeek → Groq (если задан) → Cloudflare.
    При TimeoutError провайдера — 1 повтор, затем переход к следующему.
    При сбое всех провайдеров возвращает other — вызывающий код применит fallback."""
    global _llm_fail_count, _llm_skip_until

    if time.monotonic() < _llm_skip_until:
        return {"event_type": "other"}

    providers: list[tuple[str, Any]] = []
    if DEEPSEEK_API_KEY:
        providers.append(("deepseek", _llm_complete_deepseek))
    if GROQ_API_KEY:
        providers.append(("groq", _llm_complete_groq))
    if CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN:
        providers.append(("cloudflare", _llm_complete_cloudflare))
    if not providers:
        return {"event_type": "other"}

    messages = [
        {"role": "system", "content": "Ты извлекаешь события из новостей Warlord RP. Отвечай только JSON."},
        {"role": "user", "content": NEWS_EXTRACTION_PROMPT.format(text=text)},
    ]

    errors: list[str] = []
    for name, complete in providers:
        if time.monotonic() < _provider_down_until.get(name, 0.0):
            continue
        try:
            raw = (
                await _llm_complete_with_timeout_retry(name, complete, messages, 500)
            ).strip()
        except (TimeoutError, asyncio.TimeoutError, aiohttp.ClientError) as e:
            _provider_down_until[name] = time.monotonic() + _PROVIDER_RETRY_SECONDS
            reason = f"{name}:{type(e).__name__}"
            errors.append(reason)
            log.warning("LLM-провайдер %s недоступен (%s)", name, type(e).__name__)
            continue
        except Exception as e:
            _provider_down_until[name] = time.monotonic() + _PROVIDER_RETRY_SECONDS
            reason = f"{name}:{e}"
            errors.append(reason)
            log.warning("LLM-провайдер %s недоступен (%s)", name, e)
            continue

        # Убираем возможные markdown-обёртки
        if raw.startswith("```json"):
            raw = raw[7:]
        if raw.startswith("```"):
            raw = raw[3:]
        if raw.endswith("```"):
            raw = raw[:-3]
        raw = raw.strip()
        # Безопасный парсинг JSON: извлекаем первый валидный объект
        result = _parse_json_safe(raw)
        _provider_down_until.pop(name, None)
        _llm_fail_count = 0
        _llm_skip_until = 0.0
        return result

    _llm_record_failure(", ".join(errors) or "нет провайдеров")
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


def _extract_faction_name(text: str) -> str | None:
    """Извлекает название группировки из маркеров вида МВО «Ратич» / Легион Фраусваффен.
    Не принимает за название случайные слова после «бойцы»/«отряд»."""
    import re

    marker_re = (
        r"(?<![А-Яа-яЁё])(?P<prefix>МВО|ЧВК|ДШРГ|Легион[а-яё]*|легион[а-яё]*|"
        r"группировк[а-яё]*|фракци[а-яё]*|отряд[а-яё]*)\s*"
    )

    def _join(prefix: str, name: str) -> str:
        low = prefix.lower()
        if low in ("мво", "чвк", "дшрг"):
            return f"{prefix.upper()} {name}"
        if low.startswith("легион"):
            return f"Легион {name}"
        return name

    fm = re.search(marker_re + r"[«\"'](?P<name>[^«»\"']{2,40})[»\"']", text)
    if fm:
        return _join(fm.group("prefix"), fm.group("name").strip())
    # Анкеты/заявки: «Префикс группировки: Легион; Название группировки ...: Фраусваффен»
    f_prefix = re.search(
        r"префикс\s+группировк[а-яё]*\s*:\s*(?P<p>[A-Za-zА-Яа-яЁё-]+)", text, re.IGNORECASE
    )
    f_name = re.search(
        r"название\s+группировк[а-яё]*[^:\n]{0,60}:\s*"
        r"(?P<n>[A-ZА-ЯЁ][A-Za-zА-Яа-яЁё0-9_-]+(?:\s+[A-ZА-ЯЁ][A-Za-zА-Яа-яЁё0-9_-]+)?)",
        text,
        re.IGNORECASE,
    )
    if f_name:
        prefix = f_prefix.group("p").strip() if f_prefix else ""
        name = f_name.group("n").strip()
        if prefix and prefix.lower() not in name.lower():
            return _join(prefix, name)
        return name
    fm = re.search(
        marker_re + r"(?P<name>[A-ZА-ЯЁ][A-Za-zА-Яа-яЁё0-9_-]{2,}(?:\s+[A-ZА-ЯЁ][A-Za-zА-Яа-яЁё0-9_-]+)?)",
        text,
    )
    if fm:
        return _join(fm.group("prefix"), fm.group("name").strip())
    fm = re.search(r"(?:бойцы|отряд|группировка)\s+[«\"']([^«»\"']{2,40})[»\"']", text)
    if fm:
        return fm.group(1).strip()
    return None


def extract_event_fallback(text: str, countries: list[dict] | None = None) -> dict[str, Any]:
    """Fallback-извлечение события по ключевым словам, если LLM вернул 'other'.
    Распознаёт набор в фракцию, события страны по числам, дипломатию, торговлю,
    производство, действия группировок и осмысленные заметки."""
    import re

    text_lower = text.lower()
    stripped = text.strip()

    # Посты без события: фото/картинки, форма/шаблоны/уставы, приветствия, оффтоп, мета-объявления
    no_event_markers = (
        "фото", "фотограф", "на фото", "картинк", "изображен", "мем",
        "уставн", "форма одежды", "военная форма", "пример к ", "примеры:",
        "шаблон", "анкета", "привет", "как дела", "добрый день", "добрый вечер",
        "не выкладывать", "временно не", "починю", "техработ", "технические работы",
        "обслуживан", "спам", "оффтоп",
        "название вашей страны", "количество солдат в стране", "количество граждан",
        "ваша страна", "заполните",
    )
    if any(m in text_lower for m in no_event_markers):
        return {"event_type": "other"}
    if not re.sub(r"[@#]\w+|[^\w\s]", "", text_lower).strip():
        return {"event_type": "other"}
    # Явные просьбы/вопросы (например, «прошу рассказать характеристики оружия») — не событие
    if re.search(
        r"(?:прошу|просьба)\s+[^.!?\n]{0,40}(?:рассказать|подсказать|уточнить|объяснить)"
        r"|(?:подскажите|расскажите)[,!.\s]",
        text_lower,
    ):
        return {"event_type": "other"}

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

    # --- Определяем упомянутые страны (алиасы, падежи, пунктуация) ---
    found_countries = _find_countries_in_text(text, countries)
    c1 = found_countries[0] if found_countries else None
    c2 = found_countries[1] if len(found_countries) > 1 else None

    # --- country_event: только явные изменения чисел (знак или «выросло/сократилось на N») ---
    if c1:
        field_patterns: tuple[tuple[str, str], ...] = (
            ("population", r"(?:населен[а-яё]*|жител[а-яё]*|граждан(?:е|ам|ами|ах)?)\b"),
            ("budget", r"(?:бюджет[а-яё]*|казн[а-яё]*)\b"),
            ("army_infantry", r"(?:арми(?:я|и|ю|ей|е)|солдат[а-яё]*|пехот[а-яё]*)\b"),
            ("stability", r"стабильност[а-яё]*\b"),
            ("happiness", r"счаст[а-яё]*\b"),
            (
                "war_support",
                r"(?:поддержк[а-яё]*\s+войн[а-яё]*|военн[а-яё]*\s+поддержк[а-яё]*)\b",
            ),
        )
        inc_verbs = (
            r"(?:увелич[а-яё]*|вырос[а-яё]*|выраст[а-яё]*|подня[а-яё]*|повыс[а-яё]*|"
            r"прибав[а-яё]*|прирост[а-яё]*|пополн[а-яё]*|нараст[а-яё]*)"
        )
        dec_verbs = (
            r"(?:сократ[а-яё]*|сниз[а-яё]*|уменьш[а-яё]*|упал[а-яё]*|упаст[а-яё]*|"
            r"пониз[а-яё]*|потеря[а-яё]*|лишил[а-яё]*|погибл[а-яё]*|дезертир[а-яё]*)"
        )
        percent_guard = r"(?!\s*(?:%|процент))"
        field_changes: dict[str, int] = {}
        for field, fpat in field_patterns:
            sign_re = re.compile(
                rf"(?<![а-яё])(?:{fpat})[^.!?\n]{{0,40}}?(?<!\d)([+-])\s*(?P<num>\d+)(?!\d){percent_guard}"
            )
            verb_re = re.compile(
                rf"(?<![а-яё])(?:{fpat})[^.!?\n]{{0,50}}?"
                rf"(?:(?P<inc>{inc_verbs})|(?P<dec>{dec_verbs}))[^.!?\n]{{0,18}}?"
                rf"\bна\s+(?P<num>\d+)(?!\d){percent_guard}"
            )
            m = sign_re.search(text_lower)
            if m:
                value = int(m.group("num"))
                field_changes[field] = value if m.group(1) == "+" else -value
                continue
            m = verb_re.search(text_lower)
            if m:
                value = int(m.group("num"))
                field_changes[field] = value if m.group("inc") else -value

        if field_changes:
            return {
                "event_type": "country_event",
                "country_name": c1,
                "field_changes": field_changes,
                "summary": stripped[:300] or f"Событие в {c1} (fallback)",
            }

    # --- Классификация без чисел: дипломатия/торговля/производство/действия группировок/заметка ---
    def _has_any(words: tuple[str, ...]) -> bool:
        return any(w in text_lower for w in words)

    dip_word = r"(?:союз(?!ник)|альянс|пакт|договор(?!н)|соглашени|переговор)"
    dip_action = (
        r"(?:предлаг[а-яё]*|предлож[а-яё]*|заключ[а-яё]*|подпис[а-яё]*|"
        r"соглас[а-яё]*|согласи[а-яё]*|одобр[а-яё]*|ратифиц[а-яё]*|"
        r"вступ[а-яё]*|присоедин[а-яё]*|договорил[а-яё]*|вести\s+переговор)"
    )
    dip_re = re.compile(
        rf"(?:{dip_action}[^.!?\n]{{0,60}}{dip_word})|(?:{dip_word}[^.!?\n]{{0,40}}{dip_action})"
    )
    if dip_re.search(text_lower):
        return {
            "event_type": "diplomacy",
            "country_name": c1,
            "target_country": c2,
            "summary": stripped[:300],
        }
    legal_marker = bool(re.search(
        r"(?<![а-яё])(?:законопроект[а-яё]*|закон[а-яё]*|конституц[а-яё]*|комисси[а-яё]*|"
        r"парламент[а-яё]*|дум[а-яё]*|указ[а-яё]*|постановлен[а-яё]*|реформ[а-яё]*|"
        r"министерств[а-яё]*|правительств[а-яё]*|собрани[а-яё]*)(?![а-яё])",
        text_lower,
    ))
    trade_re = re.compile(
        r"(?:"
        r"валютн[а-яё]*\s+(?:обмен|торгов|сделк|поставк|банк|курс)|"
        r"обмен[а-яё]*\s+(?:национальн[а-яё]*\s+)?(?:валют|товар|денег|купюр|ценност)|"
        r"обменн[а-яё]*\s+банк|"
        r"торгов[а-яё]*\s+(?:договор|соглаш|сделк|отношен|поставк|представител)|"
        r"торговл[а-яё]*\s+(?:с|между|договор|соглаш|отношен|сделк|поставк|экспорт|импорт)|"
        r"(?:экспорт|импорт|поставк|сделк)[а-яё]*|"
        r"(?:покупател|продав)[а-яё]*|"
        r"(?<![а-яё])груз(?![а-яё])|"
        r"(?:передан[а-яё]*|передал[а-яё]*)\s+(?:груз|товар|валют)|"
        r"(?:товар|продукц|оружи|техник)[а-яё]*\s+(?:передан|постав|продан|обмен|на\s+продаж)|"
        r"(?:выставлен[а-яё]*|отправлен[а-яё]*|поступ[а-яё]*)\s+на\s+продаж"
        r")"
    )
    if trade_re.search(text_lower):
        return {
            "event_type": "trade",
            "country_name": c1,
            "target_country": c2,
            "summary": stripped[:300],
        }
    prod_action = re.compile(
        r"(?:производ|произвед|произвес|выпуск|выплав|изготов|налаж|строит|постро|"
        r"открыт|начат|создан|запущ|освоен|собран)"
    )
    prod_strong = re.compile(
        r"(?:производ(?:ств[а-яё]*|ит|ят|ил[а-яё]*|ить|я(?:т|тся)?)|"
        r"произвед(?:ен[а-яё]*|ено|ены)(?=\s+(?:товар|продукц|автомат|оруж|техник|машин|единиц|суд|станк|оборудован))|"
        r"произвес(?:ти|тен[а-яё]*|тено|тены)|"
        r"выпуск|выплав|изготов|налаж|строительств|"
        r"постро[а-яё]*|автомат(?:ы|ов|а|у|ом|е)?(?![а-яё]))"
    )
    prod_weak = re.compile(
        r"(?<![а-яё])(?:завод[а-яё]*|техник[а-яё]*|грузовик[а-яё]*|автомобил[а-яё]*|"
        r"оружи[а-яё]*|вооружени[а-яё]*)(?![а-яё])"
    )
    prod_sentences = re.split(r"[.!?\n]+", text_lower)
    request_sentence_re = re.compile(
        r"(?:прошу|просьба|подскаж|расскаж|кто\s+знает|характеристик|вопрос\b)"
    )
    prod_strong_found = any(
        prod_strong.search(s) and not request_sentence_re.search(s)
        for s in prod_sentences
    )
    prod_weak_action = any(
        prod_weak.search(s) and prod_action.search(s) and not request_sentence_re.search(s)
        for s in prod_sentences
    )
    if prod_strong_found or (prod_weak_action and not legal_marker):
        return {
            "event_type": "production",
            "country_name": c1,
            "summary": stripped[:300],
        }
    faction_marker = re.search(
        r"(?<![а-яё])(?:мво|чвк|дшрг|легион[а-яё]*|группировк[а-яё]*)(?![а-яё])",
        text_lower,
    )
    faction_generic = re.search(r"(?<![а-яё])фракци[а-яё]*(?![а-яё])", text_lower)
    faction_action = bool(re.search(
        r"(?<![а-яё])(?:патрул[а-яё]*|операци[а-яё]*|рейд[а-яё]*|штурм[а-яё]*|на[её]мник[а-яё]*)(?![а-яё])",
        text_lower,
    ))
    faction_name = _extract_faction_name(text)
    if faction_marker or faction_name or (
        (faction_generic or faction_action) and not legal_marker
    ):
        return {
            "event_type": "faction_action",
            "faction_name": faction_name,
            "country_name": c1,
            "summary": stripped[:300],
        }

    action_words = (
        "объяв", "заключ", "подпис", "начал", "заверш", "отправ", "принял", "принят",
        "одобр", "запрет", "разреш", "ввел", "ввёл", "встрет", "посет", "назнач",
        "открыл", "закрыл", "провел", "провёл", "созда", "решил", "выражает",
        "соболезн", "теракт", "траур", "помощь", "поставлен", "задержан", "арест",
        "нападен", "атак", "стрельб", "погиб", "убит", "ранен", "усилен", "охрана",
        "кампани", "реформ", "строит", "запуск", "сотруднич", "предложен",
        "исследу", "начнем", "начнём",
    )
    if _has_any(action_words) and len(stripped) > 12:
        return {
            "event_type": "note",
            "country_name": c1,
            "summary": stripped[:300],
        }

    # Осмысленный длинный пост без ключевых слов — заметка, а не other
    if len(stripped) >= 70 and len(stripped.split()) >= 6:
        return {
            "event_type": "note",
            "country_name": c1,
            "summary": stripped[:300],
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
        old_soldiers = _int_field(country, "army_infantry", 0)
        data_for_stab = {"stability": cur_stab, "soldiers": old_soldiers}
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
        new_soldiers = int(data_for_stab.get("soldiers", old_soldiers) or 0)
        if new_soldiers != old_soldiers:
            ok, _ = update_country_field_by_id(cid, "army_infantry", str(new_soldiers), admin_id=None)
            if ok:
                changes_parts.append(f"army_infantry: {old_soldiers} → {new_soldiers}")

    # Нет реальных изменений — не перерисовываем карточку (не спамим)
    if not changes_parts:
        log.info("Страна %s: изменений нет, карточку не перерисовываем", country_name)
        return False

    # Лог изменений
    content = f"{summary}\n" + "; ".join(changes_parts) if summary else "; ".join(changes_parts)
    save_change_log(country_name=country_name, content=content, event_type="country_event")

    return True


def _int_field(country: dict[str, Any], field: str, default: int) -> int:
    value = safe_get(country, field, default)
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _clamp_pct(value: int) -> int:
    return max(0, min(100, int(value)))


def _has_recent_diplomacy(country_name: str, days: int = 7) -> bool:
    """True, если по стране уже была дипломатия (союз/договор) за последние days дней."""
    from .db import _connect

    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT 1 FROM changes_log WHERE country_name = ? AND event_type = 'diplomacy' AND created_at >= ? LIMIT 1",
            (country_name, cutoff),
        ).fetchone()
        return row is not None
    finally:
        conn.close()


async def _apply_diplomacy_event(event: dict[str, Any]) -> bool:
    """Дипломатия (союз/договор): stability +5 (не чаще раза в неделю),
    war_support +2, support_gov +2 (хранится в happiness)."""
    summary = str(event.get("summary") or "").strip() or "Дипломатическое событие"
    names: list[str] = []
    for key in ("country_name", "target_country", "country", "target"):
        value = event.get(key)
        if isinstance(value, str) and value.strip():
            found = _find_country_by_name_or_alias(value)
            if found and found not in names:
                names.append(found)
    for found in _find_countries_in_text(summary):
        if found not in names:
            names.append(found)

    if not names:
        save_change_log(country_name=None, content=f"Дипломатия (страна не указана): {summary}", event_type="diplomacy")
        return False

    updated_any = False
    for name in names:
        if _has_recent_diplomacy(name):
            save_change_log(
                country_name=name,
                content=f"Дипломатия (повтор ранее чем через 7 дней, бонус не начислен): {summary}",
                event_type="diplomacy_skipped",
            )
            continue
        country = get_country_by_name(name)
        if not country:
            continue
        cid = country["id"]
        parts: list[str] = []

        cur_stab = _int_field(country, "stability", 70)
        new_stab = _clamp_pct(cur_stab + 5)
        if new_stab != cur_stab:
            ok, _ = update_country_field_by_id(cid, "stability", str(new_stab), admin_id=None)
            if ok:
                parts.append(f"stability: {cur_stab} → {new_stab}")

        for field, label in (("war_support", "war_support"), ("happiness", "support_gov")):
            cur = _int_field(country, field, 50)
            new_val = _clamp_pct(cur + 2)
            if new_val != cur:
                ok, _ = update_country_field_by_id(cid, field, str(new_val), admin_id=None)
                if ok:
                    parts.append(f"{label}: {cur} → {new_val}")

        save_change_log(
            country_name=name,
            content=f"{summary}\nДипломатия (союз/договор): "
                    + ("; ".join(parts) if parts else "без числовых изменений"),
            event_type="diplomacy",
        )
        if parts:
            updated_any = True
            log.info("Дипломатия %s: %s", name, "; ".join(parts))
    return updated_any


async def _apply_note_event(event: dict[str, Any]) -> None:
    """trade/production/faction_action/note: пишет событие в changes_log как note, числа не меняет."""
    event_type = str(event.get("event_type") or "note")
    summary = str(event.get("summary") or event.get("description") or "").strip()
    if not summary:
        summary = f"Событие типа {event_type}"

    country_name: str | None = None
    for key in ("country_name", "target_country", "country", "target"):
        value = event.get(key)
        if isinstance(value, str) and value.strip():
            country_name = _find_country_by_name_or_alias(value) or value.strip()
            if country_name:
                break
    if not country_name:
        found = _find_countries_in_text(summary)
        if found:
            country_name = found[0]

    extra = ""
    if event.get("faction_name"):
        extra = f" (группировка: {event['faction_name']})"
    save_change_log(
        country_name=country_name,
        content=f"[{event_type}]{extra} {summary}",
        event_type="note",
    )
    log.info("Событие type=%s сохранено в changes_log (note): %s", event_type, summary[:100])


async def _publish_country_card_update(bot: Bot, country_name: str) -> bool:
    """Обновить существующую карточку страны или опубликовать новую (без дублей)."""
    from .db import get_admin_settings
    if get_admin_settings().get("auto_publish_cards", "1") != "1":
        log.info("Авто-публикация карточек отключена в настройках бота — обновление %s пропущено", country_name)
        return False
    country = get_country_by_name(country_name)
    if not country:
        return False
    summary = await summarize_country_news(country_name)
    prev = get_previous_country_stats(country_name)
    card_text = build_country_card(country, prev=prev, summary=summary)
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
                if "message is not modified" in str(edit_err).lower():
                    updated = True
                else:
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
        remember_country_stats(country)
        return True
    except Exception as e:  # noqa: BLE001
        log.exception("Не удалось опубликовать карточку страны %s: %s", country_name, e)
        return False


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
            if country_name:
                await _publish_country_card_update(bot, str(country_name))
        return country_updated
    elif event_type == "diplomacy":
        return await _apply_diplomacy_event(event)
    elif event_type in ("trade", "production", "faction_action", "note"):
        await _apply_note_event(event)
        return False
    else:
        log.debug("Событие пропущено (type=%s): %s", event_type, event)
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

    # Без активных стран невозможно определить страну события — не помечаем новости
    # обработанными, чтобы не потерять их после импорта анкет/исправления DATABASE_PATH.
    from .db import get_active_countries

    if not get_active_countries():
        log.warning(
            "В БД нет активных стран — обработка новостей отложена "
            "(pending_news не помечены; проверьте DATABASE_PATH и обработку анкет)"
        )
        return 0, 0

    processed = 0
    updated_countries = 0
    changed_country_names: set[str] = set()
    seen_message_keys: set[tuple] = set()
    for news in news_list:
        news_id = news["id"]
        text = news["content"]
        msg_key = (news.get("chat_id"), news.get("thread_id"), news.get("message_id"))
        if news.get("message_id") is not None:
            if msg_key in seen_message_keys:
                mark_news_processed(news_id)
                continue
            seen_message_keys.add(msg_key)
        try:
            event = await extract_event_from_news(text)
            if not isinstance(event, dict):
                event = {"event_type": "other"}
            event["event_type"] = str(event.get("event_type") or "").strip().lower()
            known_types = {
                "faction_recruit", "country_event", "diplomacy", "trade",
                "production", "faction_action", "note", "other",
            }
            if event.get("event_type") not in known_types:
                event["event_type"] = "other"

            # Если LLM не распознал событие — пробуем ключевые слова
            if event.get("event_type") == "other":
                from .db import get_active_countries
                countries = get_active_countries()
                fallback_event = extract_event_fallback(text, countries)
                if fallback_event.get("event_type") != "other":
                    log.info("Fallback распознал событие: %s", fallback_event)
                    event = fallback_event
                else:
                    # Пост без события (фото/шаблон/приветствие) — тихо пропускаем
                    log.debug("Пост без события (type=other): %s", text[:100])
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
            else:
                # Для diplomacy/trade/production/faction_action/note подставляем страну из новости, если LLM её не указал
                if event.get("event_type") in ("diplomacy", "trade", "production", "faction_action", "note") and not event.get("country_name"):
                    news_country = safe_get(news, "country_name")
                    if news_country:
                        event["country_name"] = news_country
                if event.get("country_name"):
                    found = _find_country_by_name_or_alias(str(event.get("country_name")))
                    if found:
                        event["country_name"] = found

            country_updated = await apply_extracted_event(event, bot)
            if country_updated:
                cname_hint = event.get("country_name")
                if isinstance(cname_hint, str) and cname_hint.strip():
                    old_row = get_country_by_name(cname_hint)
                    if old_row:
                        # Для первой карточки после рестарта — зафиксировать состояние до события
                        seed_previous_country_stats(old_row)
            mark_news_processed(news_id)
            processed += 1
            if country_updated:
                updated_countries += 1
                for key in ("country_name", "target_country"):
                    value = event.get(key)
                    if isinstance(value, str) and value.strip():
                        resolved = _find_country_by_name_or_alias(value) or value.strip()
                        changed_country_names.add(resolved)
                if event.get("event_type") == "diplomacy":
                    for found_name in _find_countries_in_text(str(event.get("summary") or "")):
                        changed_country_names.add(found_name)
        except Exception as e:
            log.exception("Ошибка обработки новости id=%s: %s", news_id, e)
            # Помечаем как обработанную, чтобы не зацикливаться
            mark_news_processed(news_id)

    # Обновляем карточки затронутых стран (по одному разу на страну за пачку)
    if bot and changed_country_names:
        for country_name in sorted(changed_country_names):
            await _publish_country_card_update(bot, country_name)

    log.info("Обработано новостей: %d, обновлено стран: %d", processed, updated_countries)
    return processed, updated_countries