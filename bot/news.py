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
    NEWS_TOPIC_ID,
    TOPIC_CARDS_COUNTRIES,
    TOPIC_CARDS_FACTIONS,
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
    get_active_countries,
    update_country_field_by_id,
    get_country_by_id,
    get_card_message,
    save_card_message,
    get_faction_by_name,
    safe_get,
    _now_iso,
)
from .cards import (
    build_country_card,
    build_faction_card,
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
    "силезская федерация": ("силезия", "силезская федерация"),
    "silesia": ("силезия", "silesia", "silesian federation"),
    "silesian federation": ("силезия", "silesian federation", "силезская федерация"),
    "новослободск": ("новослободск", "novoslobodsk"),
    "новослободская": ("новослободск", "novoslobodsk"),
    "novoslobodsk": ("новослободск", "novoslobodsk"),
    "novoslobodskie": ("новослободск", "novoslobodsk"),
    "republika novoslobodskie": ("новослободск", "novoslobodsk"),
    "rēpublikā nővőslőbődskie": ("новослободск", "novoslobodsk"),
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


def _strip_diacritics(value: str) -> str:
    """Убирает диакритику: ē→e, ő→o, ā→a, ü→u и т.п. (NFKD + combining-знаки)."""
    import unicodedata

    normalized = unicodedata.normalize("NFKD", str(value or ""))
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def _normalize_country_name(value: str) -> str:
    """Нижний регистр, без диакритики и пунктуации (запятые/точки/кавычки → пробел)."""
    import re

    text = _strip_diacritics(value).lower().replace("ё", "е")
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE).replace("_", " ")
    return " ".join(text.split())


def _name_stems_match(a: str, b: str) -> bool:
    """Сравнить два слова с учётом падежных окончаний: общая основа не короче
    min(len)-3 и не короче 4 символов (отсекает ложные «ново…» → «новослободск»)."""
    if not a or not b:
        return False
    if a == b:
        return True
    shorter = min(len(a), len(b))
    if shorter < 4 or abs(len(a) - len(b)) > 3:
        return False
    common = 0
    for ca, cb in zip(a, b):
        if ca != cb:
            break
        common += 1
    return common >= 4 and common >= shorter - 3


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


# Служебные слова, которые не являются отличительной частью названия страны
_COUNTRY_PREFIX_WORDS = {
    "республика", "федерация", "империя", "королевство", "княжество", "государство",
    "republika", "respublica", "republic", "kingdom", "empire", "federation", "state",
}
_COUNTRY_NAME_SPLIT_RE = r"[,;/|\n]+"


def _country_name_parts(name: str) -> list[str]:
    """Части двойного названия («A, B») по запятой/точке с запятой/слэшу."""
    import re

    raw = str(name or "").strip()
    if not raw:
        return []
    parts = [p.strip() for p in re.split(_COUNTRY_NAME_SPLIT_RE, raw) if p.strip()]
    return parts or [raw]


def _country_name_keys(name: str) -> list[str]:
    """Ключи страны: полное имя, части двойного названия, варианты без префиксов
    (Республика/Федерация/…), нормализованные (диакритика и пунктуация убраны)."""
    keys: list[str] = []

    def add(value: str) -> None:
        norm = _normalize_country_name(value)
        if norm and len(norm) >= 2 and norm not in keys:
            keys.append(norm)

    raw = str(name or "").strip()
    if not raw:
        return keys
    add(raw)
    for part in _country_name_parts(raw):
        add(part)
        words = _normalize_country_name(part).split()
        stripped = [w for w in words if w not in _COUNTRY_PREFIX_WORDS]
        if stripped and stripped != words:
            add(" ".join(stripped))
    full_words = _normalize_country_name(raw).split()
    stripped_full = [w for w in full_words if w not in _COUNTRY_PREFIX_WORDS]
    if stripped_full and stripped_full != full_words:
        add(" ".join(stripped_full))
    return keys


def _country_name_variants(name: str) -> list[list[str]]:
    """Варианты названия (полное, части по запятой, без префиксов) — списки нормализованных слов."""
    variants: list[list[str]] = []

    def add(value: str) -> None:
        words = _normalize_country_name(value).split()
        if not words:
            return
        if words not in variants:
            variants.append(words)
        stripped = [w for w in words if w not in _COUNTRY_PREFIX_WORDS]
        if stripped and stripped != words and stripped not in variants:
            variants.append(stripped)

    raw = str(name or "").strip()
    if not raw:
        return variants
    add(raw)
    for part in _country_name_parts(raw):
        add(part)
    return variants


def _significant_words(words: list[str]) -> list[str]:
    filtered = [w for w in words if w and w not in _COUNTRY_PREFIX_WORDS]
    return filtered or [w for w in words if w]


def _norm_names_match(a: str, b: str) -> bool:
    """Сравнение двух нормализованных имён/ключей: падежи, основы слов, вхождение."""
    if not a or not b:
        return False
    if a == b:
        return True
    wa = _significant_words(a.split())
    wb = _significant_words(b.split())
    if not wa or not wb:
        return False
    if len(wa) == len(wb) and all(_name_stems_match(x, y) for x, y in zip(wa, wb)):
        return True
    if len(wa) == 1 and any(_name_stems_match(wa[0], y) for y in wb):
        return True
    if len(wb) == 1 and any(_name_stems_match(wb[0], x) for x in wa):
        return True
    if len(a) >= 5 and len(b) >= 5 and (a in b or b in a):
        return True
    return False


def _alias_matches(alias: str, norm: str) -> bool:
    """Совпадает ли нормализованный запрос с алиасом (одно- или многословным)."""
    alias_norm = _normalize_country_name(alias)
    norm = _normalize_country_name(norm)
    if not alias_norm or not norm:
        return False
    if norm == alias_norm:
        return True
    if " " not in alias_norm and " " not in norm:
        if _name_stems_match(norm, alias_norm):
            return True
        if len(alias_norm) >= 4 and norm.startswith(alias_norm) and 0 < len(norm) - len(alias_norm) <= 2:
            return True
        return False
    if _norm_names_match(norm, alias_norm):
        return True
    return len(alias_norm) >= 5 and alias_norm in norm


def _key_matches_target(key: str, target_norm: str) -> bool:
    if not key or not target_norm:
        return False
    return _norm_names_match(key, target_norm)


def _country_alias_targets(country_name: str) -> list[list[str]]:
    """Списки токенов алиасов, указывающих на данное название страны."""
    keys = _country_name_keys(country_name)
    if not keys:
        return []
    out: list[list[str]] = []
    for alias, targets in COUNTRY_ALIASES.items():
        hit = False
        for target in targets:
            target_norm = _normalize_country_name(target)
            if any(_key_matches_target(key, target_norm) for key in keys):
                hit = True
                break
        if hit:
            toks = _normalize_country_name(alias).split()
            if toks and toks not in out:
                out.append(toks)
    return out


def _find_country_by_name_or_alias(name: str) -> str | None:
    """Ищет страну по имени/части двойного названия/алиасу (регистронезависимо,
    без диакритики и пунктуации, с падежами). Возвращает точное название из БД или None."""
    from .db import get_country_by_name, get_active_countries

    if not isinstance(name, str) or not name.strip():
        return None
    raw = name.strip()
    norm = _normalize_country_name(raw)
    if not norm:
        return None

    # 1. Точное совпадение как в БД
    c = get_country_by_name(raw)
    if c:
        return c["name"]

    countries = get_active_countries()
    entries: list[tuple[str, list[str]]] = []
    for c in countries:
        cn = safe_get(c, "name")
        if not cn:
            continue
        keys = _country_name_keys(cn)
        if keys:
            entries.append((cn, keys))

    # 2. Точное совпадение с ключом (полное имя / часть двойного названия / без префикса)
    for cn, keys in entries:
        if norm in keys:
            return cn

    # 3. Нечёткое совпадение (падежи, диакритика, порядок слов)
    for cn, keys in entries:
        if any(_norm_names_match(norm, key) for key in keys):
            return cn

    # 4. Частичное совпадение / по первому слову
    if len(norm) >= 3:
        norm_first = norm.split()[0]
        for cn, keys in entries:
            for key in keys:
                if len(key) >= 3 and (key in norm or norm in key):
                    return cn
                key_first = key.split()[0]
                if (
                    len(norm_first) >= 4
                    and norm_first not in _COUNTRY_PREFIX_WORDS
                    and _name_stems_match(norm_first, key_first)
                ):
                    return cn

    # 5. Явные алиасы (с той же нормализацией: регистр, диакритика, пунктуация)
    for alias, targets in COUNTRY_ALIASES.items():
        if not _alias_matches(alias, norm):
            continue
        for target in targets:
            target_norm = _normalize_country_name(target)
            for cn, keys in entries:
                if any(_key_matches_target(key, target_norm) for key in keys):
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

    # Страны из БД (полное название, части двойного названия, варианты без префиксов)
    for c in countries:
        cn = safe_get(c, "name")
        if not cn:
            continue
        if not _normalize_country_name(cn):
            continue
        for variant in _country_name_variants(cn):
            pos = find_variant(variant)
            if pos is not None:
                add(pos, cn)
                break

    # Алиасы (однословные и многословные) с резолвом в страну по ключам
    country_entries = [
        (safe_get(c, "name"), _country_name_keys(safe_get(c, "name") or ""))
        for c in countries
        if safe_get(c, "name")
    ]
    for alias, targets in COUNTRY_ALIASES.items():
        alias_tokens = _normalize_country_name(alias).split()
        if not alias_tokens:
            continue
        match_pos = find_variant(alias_tokens)
        if match_pos is None and len(alias_tokens) == 1 and len(alias_tokens[0]) >= 4:
            aw = alias_tokens[0]
            for tw, pos in tokens:
                if tw.startswith(aw) and 0 < len(tw) - len(aw) <= 2:
                    match_pos = pos
                    break
        if match_pos is None:
            continue
        resolved: str | None = None
        for target in targets:
            target_norm = _normalize_country_name(target)
            for cn, keys in country_entries:
                if any(_key_matches_target(key, target_norm) for key in keys):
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


# ---------------------------------------------------------------------------
# Сопоставление имён группировок и алиасов
# ---------------------------------------------------------------------------

_FACTION_PREFIXES = {
    "чвк", "мво", "дшрг", "легион", "группировка", "фракция", "отряд", "организация",
}


def _faction_name_variants(faction_name: str) -> list[list[str]]:
    """Варианты названия группировки: полное, без префикса и значимое слово."""
    norm = _normalize_country_name(faction_name)
    if not norm:
        return []
    variants: list[list[str]] = []

    def add(tokens_list: list[str]) -> None:
        if tokens_list and tokens_list not in variants:
            variants.append(tokens_list)

    tokens = norm.split()
    if len(norm) >= 3:
        add(tokens)
    stripped = [t for t in tokens if t not in _FACTION_PREFIXES]
    if stripped and stripped != tokens:
        add(stripped)
    for token in stripped:
        if len(token) >= 4:
            add([token])
    return variants


def _faction_mentioned_in_text(text: str, faction_name: str) -> bool:
    """True, если в тексте упомянута группировка (с падежами/алиасами)."""
    text_norm = _normalize_country_name(text)
    if not text_norm or not str(faction_name or "").strip():
        return False
    tokens = re.findall(r"\w+", text_norm, flags=re.UNICODE)
    if not tokens:
        return False
    for variant in _faction_name_variants(faction_name):
        size = len(variant)
        if size == 0:
            continue
        for i in range(0, len(tokens) - size + 1):
            ok = True
            for j, vw in enumerate(variant):
                tw = tokens[i + j]
                matched = tw == vw or _name_stems_match(tw, vw)
                if not matched and len(vw) >= 4 and tw.startswith(vw) and 0 < len(tw) - len(vw) <= 2:
                    matched = True
                if not matched:
                    ok = False
                    break
            if ok:
                return True
    return False


def _find_faction_by_name_or_alias(name: str) -> dict[str, Any] | None:
    """Ищет группировку по имени/алиасу среди активных записей factions."""
    from .db import get_faction_by_name, get_active_factions

    if not isinstance(name, str) or not name.strip():
        return None
    raw = name.strip()
    try:
        exact = get_faction_by_name(raw)
        if exact:
            return exact
    except Exception:  # noqa: BLE001
        pass
    factions = get_active_factions()
    # 1. Точное/нормализованное совпадение
    for f in factions:
        fn = str(safe_get(f, "name") or "")
        if fn and _faction_mentioned_in_text(fn, raw):
            if _normalize_country_name(fn) == _normalize_country_name(raw):
                return f
    # 2. Вхождение имени группировки в запрос или запроса в имя
    for f in factions:
        fn = str(safe_get(f, "name") or "")
        if not fn:
            continue
        if _faction_mentioned_in_text(raw, fn):
            return f
    # 3. Перебор вариантов запроса
    for f in factions:
        fn = str(safe_get(f, "name") or "")
        if not fn:
            continue
        for variant in _faction_name_variants(raw):
            vtext = " ".join(variant)
            if len(vtext) >= 4 and _faction_mentioned_in_text(fn, vtext):
                return f
    return None


def _country_news_subject_match(text: str, country_name: str) -> bool:
    """True, если страна является субъектом новости: имя/алиас в начале/заголовке
    или рядом с явным действием, а не вскользь в середине текста."""
    content = str(text or "").strip()
    if not content or not str(country_name or "").strip():
        return False
    norm_country = _normalize_country_name(country_name)
    if not norm_country:
        return False
    norm_content = _normalize_country_name(content)
    # Полное нормализованное имя в тексте
    if norm_country in norm_content:
        if norm_content.lstrip(" -—•#*").startswith(norm_country):
            return True
    from .db import get_active_countries

    try:
        countries = get_active_countries()
    except Exception:  # noqa: BLE001
        countries = []
    try:
        found = _find_countries_in_text(content, countries)
    except Exception:  # noqa: BLE001
        found = []
    mentioned = any(_same_country_name(f, country_name) for f in found) or _find_country_by_name_or_alias(country_name) in found
    # Проверяем варианты имени/алиаса прямо в тексте (включая страны вне БД)
    tokens_text = norm_content.split()
    variants = _country_name_variants(country_name)
    for alias_variant in _country_alias_targets(country_name):
        if alias_variant not in variants:
            variants.append(alias_variant)
    positions: list[int] = []
    for variant in variants:
        size = len(variant)
        if not size:
            continue
        for i in range(0, len(tokens_text) - size + 1):
            if all(
                tokens_text[i + j] == variant[j]
                or _name_stems_match(tokens_text[i + j], variant[j])
                for j in range(size)
            ):
                positions.append(i)
                break
    if not mentioned and not positions:
        return False

    # Явное действие рядом с упоминанием (до/после в пределах ~12 слов)
    action_re = re.compile(
        r"(?:постро|строит|строительств|возвед|открыт|закрыт|запущ|созда|создан|"
        r"объяв|подпис|заключ|начал|заверш|принял|принят|введ|ввел|ввёл|запрет|разреш|"
        r"мобилиз|атаков|напал|обстрел|захват|заявил|сообщил|назнач|провел|провёл|"
        r"выделил|направил|отправил|получил|заработал|потратил|потерял|увелич|сократ|"
        r"вырос|упал|сниз|подня|реформ|учред|ликвидир|эвакуир|восстанов|реконструир|"
        r"затопил|погиб|убит|ранен|теракт|праздн|траур|ввел|ввела|ввели|приняла|приняли)"
    )
    plain_tokens = re.findall(r"\w+", norm_content)
    if not plain_tokens:
        return mentioned
    head_part = " ".join(plain_tokens[:18])
    # Заголовок/первое предложение (до ~160 символов) с упоминанием страны/алиаса
    first_chunk = _normalize_country_name(re.split(r"[.!?\n]+", content.strip())[0][:200])
    first_chunk_tokens = set(first_chunk.split())

    def _variant_in_chunk(variant: list[str]) -> bool:
        if not variant:
            return False
        if len(variant) == 1 and len(variant[0]) <= 3:
            return variant[0] in first_chunk_tokens
        significant = [w for w in variant if w not in _COUNTRY_PREFIX_WORDS]
        if not significant:
            return " ".join(variant) in first_chunk
        if significant[0] in first_chunk:
            return True
        return len(significant) > 1 and " ".join(significant) in first_chunk

    if any(_variant_in_chunk(v) for v in variants):
        return True
    # Упоминание в первых 12 словах + действие в первых 25 словах
    if positions and min(positions) <= 12 and action_re.search(" ".join(plain_tokens[:30])):
        return True
    if action_re.search(head_part):
        # действие рядом с упоминанием в первых 18 словах
        for variant in variants:
            vtext = " ".join(variant)
            if vtext and vtext in head_part:
                return True
    return False


def _is_diag_target_country(name: str) -> bool:
    """Block 1: страны для разовой диагностики новостей (двойные названия и проблемные)."""
    raw = str(name or "")
    norm = _normalize_country_name(raw)
    if not norm:
        return False
    if "," in raw:
        return True
    return any(k in norm for k in ("новослободск", "novoslobodsk", "силез", "silesia", "паониц"))


def log_country_news_diagnostics(country_name: str, probes: list[str] | None = None) -> dict[str, Any]:
    """Block 1: одна строка диагностики в лог на страну за цикл: что нашёл поиск,
    сколько новостей в pending_news, что вернул get_recent_country_news, processed/changes_log."""
    target = str(country_name or "").strip()
    if not target or not _is_diag_target_country(target):
        return {}
    probe_list: list[str] = []

    def add_probe(value: str | None) -> None:
        text = str(value or "").strip()
        if text and text not in probe_list:
            probe_list.append(text)

    for p in probes or []:
        add_probe(p)
    for part in _country_name_parts(target):
        add_probe(part)
    for alias_variant in _country_alias_targets(target):
        if len(alias_variant) == 1 and len(alias_variant[0]) <= 4:
            for alias in COUNTRY_ALIASES:
                if _normalize_country_name(alias) == alias_variant[0]:
                    add_probe(alias)
                    break
    # Для двойного названия «Республика X, Y» добавляем короткое имя X без префикса
    for part in _country_name_parts(target):
        words = _normalize_country_name(part).split()
        stripped = [w for w in words if w not in _COUNTRY_PREFIX_WORDS]
        if stripped and stripped != words:
            add_probe(" ".join(stripped))
    probe_list = probe_list[:8]

    resolved: dict[str, str | None] = {}
    for probe in probe_list:
        try:
            resolved[probe] = _find_country_by_name_or_alias(probe)
        except Exception:  # noqa: BLE001
            resolved[probe] = None

    try:
        recent = get_recent_country_news(target, limit=5)
    except Exception:  # noqa: BLE001
        recent = []
    recent_ids = [r.get("id") for r in recent]

    like_counts: dict[str, int] = {}
    processed_map: dict[Any, int] = {}
    changes_count = 0
    try:
        from .db import _connect

        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT id, content, processed FROM pending_news "
                "WHERE thread_id = ? AND content IS NOT NULL AND TRIM(content) != ''",
                (NEWS_TOPIC_ID,),
            ).fetchall()
            probe_lows = [(p, p.lower()) for p in probe_list]
            for row in rows:
                content_low = str(row["content"] or "").lower()
                for probe, probe_low in probe_lows:
                    if probe_low and probe_low in content_low:
                        like_counts[probe] = like_counts.get(probe, 0) + 1
            for nid in recent_ids:
                for row in rows:
                    if row["id"] == nid:
                        processed_map[nid] = int(row["processed"] or 0)
                        break
            short_key = probe_list[0] if probe_list else target
            changes_count = int(
                conn.execute(
                    "SELECT COUNT(*) AS n FROM changes_log WHERE country_name = ? OR country_name LIKE ?",
                    (target, f"%{short_key}%"),
                ).fetchone()["n"]
                or 0
            )
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        log.debug("Диагностика новостей %s: ошибка чтения БД: %s", target, e)

    log.info(
        "Диагностика новостей [%s]: resolved=%s | pending_like=%s | recent=%s | processed=%s | changes_log=%d",
        target,
        resolved,
        like_counts,
        [(r.get("id"), str(r.get("content") or "")[:50]) for r in recent],
        processed_map,
        changes_count,
    )
    return {
        "country": target,
        "resolved": resolved,
        "pending_like": like_counts,
        "recent_ids": recent_ids,
        "processed": processed_map,
        "changes_log": changes_count,
    }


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
2. country_event — событие, меняющее показатели страны (война, мобилизация, налоги, бедствие, праздник, реформа) с явными числами. Поля: country_name, field_changes (объект с population, budget, army_infantry, stability, happiness, war_support), summary.
3. diplomacy — союз, договор, соглашение, предложение союза/договора, переговоры, согласие с договором. Поля: country_name (инициатор/основная страна), target_country (вторая сторона, если есть), summary.
4. trade — валютный обмен, торговля, обмен, сделка, экспорт/импорт. Поля: country_name (если есть), target_country (если есть), summary.
5. production — производство, вооружение, выпуск техники/оружия/автоматов, строительство. Поля: country_name (если есть), summary.
6. faction_action — патруль, операция, рейд, заявление или иное действие группировки/отряда/бойцов. Поля: faction_name (если есть), country_name (если есть), summary.
7. faction_production — производство/выпуск техники или оружия группировкой. Поля: faction_name, count (число единиц, если есть), summary.
8. faction_budget — доход, расход, контракт, сделка или бюджетное событие группировки. Поля: faction_name, amount (сумма), direction (income/expense), summary.
9. build — строительство объекта страной: hospital (больница), school (школа/детсад), factory (фабрика/завод), military_factory (военный завод), port (порт), stadium (стадион/спорткомплекс), pgt (ПГТ), city (город), poselok (посёлок), selo (село), derevnya (деревня), other (иной объект, например круговая оборона). Поля: object, object_name, cost (сумма если указана, иначе null), country_name, summary.
10. note — осмысленное действие/событие без чисел, не подходящее под типы выше. Поля: country_name (если есть), summary.
11. other — ТОЛЬКО пост без события: фото, картинка, форма/шаблон, анкета, приветствие, оффтоп, пустой пост.

Правила:
- НИКОГДА не используй other для новостей о дипломатии, союзах, договорах, торговле, валютном обмене, производстве/вооружении, строительстве, патрулях/наборах/операциях/бюджете группировок или иных осмысленных действиях — используй diplomacy/trade/production/build/faction_action/faction_recruit/faction_production/faction_budget/note.
- Если в тексте есть название страны и изменение цифр (население, бюджет, армия, стабильность и т.п.) — это country_event. Исключение: строительство объекта страной с суммой или без — всегда build, а не country_event/production/note.
- Если в тексте есть набор в группу/фракцию с числом — faction_recruit.
- Если страна строит объект (больница, школа, завод, порт, стадион, оборона, ПГТ, город, посёлок, село, деревня и т.п.) — build; cost указывай только если сумма явно есть в тексте.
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

Вход: "ЧВК Вагнер выпустила 3 единицы техники"
Выход: {{"event_type":"faction_production","faction_name":"ЧВК Вагнер","count":3,"summary":"Выпуск техники"}}

Вход: "ЧВК Вагнер получила доход 500 по контракту"
Выход: {{"event_type":"faction_budget","faction_name":"ЧВК Вагнер","amount":500,"direction":"income","summary":"Доход по контракту"}}

Вход: "В России построена больница за 5000"
Выход: {{"event_type":"build","object":"hospital","object_name":"больница","cost":5000,"country_name":"Россия","summary":"Построена больница"}}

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


async def _summarize_news_items(
    entity_label: str,
    entity_name: str,
    items: list[dict],
    route: str,
) -> str:
    """Общий краткий пересказ новостей сущности (страны/группировки)."""
    global _summary_fail_until
    no_news = "нет новых новостей"
    model = DEEPSEEK_MODEL_FAST or DEEPSEEK_MODEL
    pairs: list[tuple[object, str]] = []
    for item in items:
        text = str(item.get("content") or "").strip()[:_SUMMARY_MAX_NEWS_CHARS]
        if text:
            pairs.append((item.get("id"), text))
    pairs = pairs[:_SUMMARY_MAX_NEWS]
    if not pairs:
        save_token_usage(
            model=model, input_tokens=0, output_tokens=0, cached=1, route=route
        )
        return no_news

    texts = [text for _, text in pairs]
    ids = [news_id for news_id, _ in pairs]
    cache_name = f"{entity_label}:{entity_name}"
    key = _summary_cache_key(cache_name, texts, ids)
    prev_key = _summary_latest_key_by_country.get(cache_name)
    if prev_key and prev_key != key:
        _summary_cache.pop(prev_key, None)
    _summary_latest_key_by_country[cache_name] = key
    cached = _summary_cache_get(key)
    if cached is not None:
        save_token_usage(
            model=model,
            input_tokens=sum(len(t) for t in texts) // 4,
            output_tokens=max(1, len(cached) // 4),
            cached=1,
            route=route,
        )
        return cached

    if time.monotonic() < _summary_fail_until:
        save_token_usage(
            model=model, input_tokens=0, output_tokens=0, cached=0, route=route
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
                f"{entity_label}: {entity_name}\nНовости:\n{news_block}\n\n"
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
            route=route,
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
            model=model, input_tokens=0, output_tokens=0, cached=0, route=route
        )
        return _SUMMARY_FALLBACK_TEXT


async def summarize_country_news(country_name: str) -> str:
    """Краткий пересказ (1–2 предложения, ≤ 200 символов) последних новостей страны.
    Кэш по sha256(имя + id новостей + тексты) на 1 час; новые новости меняют id/состав
    и инвалидируют прежний кэш; без новостей LLM не вызывается."""
    items = get_recent_country_news(country_name, limit=_SUMMARY_MAX_NEWS)
    return await _summarize_news_items("Страна", country_name, items, route="summary")


async def summarize_faction_news(faction_name: str) -> str:
    """Краткий пересказ последних новостей группировки (кэш TTL 3600)."""
    from .db import get_recent_faction_news

    items = get_recent_faction_news(faction_name, limit=_SUMMARY_MAX_NEWS)
    return await _summarize_news_items("Группировка", faction_name, items, route="summary_faction")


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


# ---------------------------------------------------------------------------
# Block 5–6: строительство объектов, прайс и ИИ-оценка нестандартных объектов
# ---------------------------------------------------------------------------

BUILD_PRICES: dict[str, int] = {
    "factory": 15000,
    "military_factory": 25000,
    "port": 35000,
    "hospital": 5000,
    "school": 5000,
    "kindergarten": 5000,
    "derevnya": 5000,
    "selo": 10000,
    "poselok": 15000,
    "pgt": 20000,
    "city": 24500,
}
SETTLEMENT_BUILD_CAPACITY: dict[str, int] = {
    "derevnya": 30,
    "selo": 50,
    "poselok": 70,
    "pgt": 90,
    "city": 120,
}
SETTLEMENT_BUILD_TYPES: dict[str, str] = {
    "derevnya": "деревня",
    "selo": "село",
    "poselok": "посёлок",
    "pgt": "пгт",
    "city": "город",
}
_BUILD_ESTIMATE_MIN_COST = 3000
_BUILD_ESTIMATE_MAX_COST = 50000
_BUILD_ESTIMATE_FALLBACK = {
    "object": "other",
    "cost": 5000,
    "stability_bonus": 5,
    "note": "fallback",
}
_build_estimate_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_BUILD_ESTIMATE_CACHE_TTL = 3600

_BUILD_OBJECT_RULES: tuple[tuple[str, str], ...] = (
    ("military_factory", r"военн[а-яё]*\s+завод|оружейн[а-яё]*\s+завод|оборонн[а-яё]*\s+завод"),
    ("factory", r"фабрик[а-яё]*|завод[а-яё]*|комбинат[а-яё]*|предприяти[а-яё]*"),
    ("port", r"порт[а-яё]*|гаван[а-яё]*|пристан[а-яё]*"),
    ("hospital", r"больниц[а-яё]*|госпитал[а-яё]*|клиник[а-яё]*|медцентр[а-яё]*"),
    ("kindergarten", r"детск[а-яё]*\s+сад[а-яё]*|детсад[а-яё]*"),
    ("school", r"школ[а-яё]*|лице[а-яё]*|гимназ[а-яё]*|училищ[а-яё]*"),
    ("stadium", r"стадион[а-яё]*|спорткомплекс[а-яё]*|спорткомпл[а-яё]*|спортивн[а-яё]*\s+комплекс[а-яё]*|футбольн[а-яё]*\s+(?:пол[ея]|арен[а-яё]*)"),
    ("other", r"кругов[а-яё]*\s+оборон[а-яё]*|телебашн[а-яё]*|аэропорт[а-яё]*|мост[а-яё]*|плотин[а-яё]*|электростанц[а-яё]*|метро|тоннел[а-яё]*|бункер[а-яё]*"),
)

BUILD_TRIGGER_RE = re.compile(
    r"(?:постро(?:ен|ена|ено|ены|ил|ила|или|ить)?|строит(?:ельств[а-яё]*|ся)?|"
    r"возвед(?:ен|ена|ено|ены|ли)?|сооруж(?:ен|ена|ено|ены|ли)?|"
    r"открыт(?:ие|а)?|открыл[а-яё]*|запущ(?:ен|ена|ены)?|создан(?:а|о|ы)?|реконструир[а-яё]*|"
    r"введ(?:ен|ена|ено|ены)?\s+в\s+эксплуатац)"
)


def _parse_cost_number(raw: str) -> int | None:
    if not raw:
        return None
    cleaned = re.sub(r"[^\d]", "", raw)
    if not cleaned:
        return None
    try:
        value = int(cleaned)
    except ValueError:
        return None
    return value if value > 0 else None


def _extract_build_cost(text: str) -> int | None:
    lower = (text or "").lower()
    num_group = r"(?<!\d)(\d{1,3}(?:[\s\u00a0.,]\d{3})+|\d{4,9})(?!\d)"
    patterns = (
        r"стоимост[а-яё]*[^.\n]{0,35}?(\d[\d\s\u00a0.,]{2,})",
        rf"(?:за|на|стоит|обошл[а-яё]*|обошел[а-яё]*|потрат[а-яё]*|затрат[а-яё]*|выделил[а-яё]*|бюджет[а-яё]*)[^.\n]{{0,25}}?{num_group}",
        r"(?:за|на)\s+(\d[\d\s.,]{3,})\s*(?:₽|руб|рубл|млн|тыс)",
        r"(?:потрат|затрат|выделил|обошел|обошл|бюджет)[а-яё]*[^.\n]{0,25}?(\d[\d\s.,]{3,})",
        r"(\d[\d\s.,]{3,})\s*(?:₽|руб|рубл|млн|тыс)",
    )
    for pat in patterns:
        m = re.search(pat, lower)
        if m:
            value = _parse_cost_number(m.group(1))
            if value and value >= 100:
                # «5 млн» / «15 тыс»
                ctx = lower[m.start(1):m.end() + 4]
                if "млн" in ctx or "миллион" in ctx:
                    value *= 1_000_000
                elif "тыс" in ctx:
                    value *= 1_000
                return value
    # Отдельное число от 4 цифр (например «больница 5000») или «10 000»
    for m in re.finditer(num_group, lower):
        value = _parse_cost_number(m.group(1))
        if value and _BUILD_ESTIMATE_MIN_COST <= value <= 50_000_000:
            return value
    return None


_SETTLEMENT_BUILD_PATTERNS: tuple[tuple[str, str], ...] = (
    ("pgt", r"\bпгт\b|пос[её]л[а-яё]*\s+городск[а-яё]*\s+тип[а-яё]*"),
    ("city", r"\bгород(?:а|у|ом|е|ов|ам|ами|ах)?\b"),
    ("poselok", r"пос[её]л(?:ок|ка|ки|ке|ком|ков)\b"),
    ("selo", r"\bс[её]л(?:о|а|е|ом|ах)\b"),
    ("derevnya", r"деревн[а-яё]*"),
)
_SETTLEMENT_BUILD_VERBS_RE = re.compile(
    r"(?:постро[а-яё]*|строит[а-яё]*|возвед[а-яё]*|сооруж[а-яё]*|основа[а-яё]*|"
    r"образован[а-яё]*|расшир[а-яё]*|открыт[а-яё]*)"
)


def _detect_settlement_build(text: str) -> str | None:
    """НП в новости о строительстве (строительный глагол рядом с названием НП)."""
    lower = (text or "").lower()
    for obj, pat in _SETTLEMENT_BUILD_PATTERNS:
        m = re.search(pat, lower)
        if not m:
            continue
        window = lower[max(0, m.start() - 60): m.end() + 60]
        if _SETTLEMENT_BUILD_VERBS_RE.search(window):
            return obj
    return None


def _detect_build_object(text: str) -> str | None:
    objects = _detect_build_objects(text)
    if objects:
        return objects[0]
    return _detect_settlement_build(text)


def _detect_build_objects(text: str) -> list[str]:
    """Все известные объекты строительства, упомянутые в тексте (без дублей)."""
    lower = (text or "").lower()
    found: list[str] = []
    for obj, pat in _BUILD_OBJECT_RULES:
        if obj == "other":
            continue
        if re.search(pat, lower) and obj not in found:
            found.append(obj)
    return found


def _is_build_news(text: str) -> bool:
    if not text:
        return False
    if not BUILD_TRIGGER_RE.search(text.lower()):
        return False
    return _detect_build_object(text) is not None


def _extract_faction_from_text(text: str) -> str | None:
    """Извлекает известную группировку (по БД) или маркер из текста."""
    try:
        from .db import get_active_factions

        for f in get_active_factions():
            fname = str(safe_get(f, "name") or "")
            if fname and _faction_mentioned_in_text(text, fname):
                return fname
    except Exception:  # noqa: BLE001
        pass
    return _extract_faction_name(text)


async def estimate_build_cost_with_ai(text: str, default_object: str = "other") -> dict[str, Any]:
    """Block 6: ИИ-оценка стоимости/эффекта нестандартного объекта (FAST, reasoning OFF)."""
    import hashlib as _hashlib

    model = DEEPSEEK_MODEL_FAST or DEEPSEEK_MODEL
    key_src = f"{default_object}:{text}"
    key = _hashlib.sha256(key_src.encode("utf-8")).hexdigest()
    cached_entry = _build_estimate_cache.get(key)
    if cached_entry and time.time() - cached_entry[0] <= _BUILD_ESTIMATE_CACHE_TTL:
        save_token_usage(
            model=model,
            input_tokens=len(text) // 4,
            output_tokens=20,
            cached=1,
            route="build_estimate",
        )
        return dict(cached_entry[1])

    fallback = dict(_BUILD_ESTIMATE_FALLBACK)
    fallback["object"] = default_object if default_object and default_object != "other" else "other"
    if not DEEPSEEK_API_KEY:
        _build_estimate_cache[key] = (time.time(), fallback)
        save_token_usage(
            model=model, input_tokens=0, output_tokens=0, cached=0, route="build_estimate"
        )
        return dict(fallback)

    messages = [
        {
            "role": "system",
            "content": (
                "Ты оцениваешь стоимость постройки объекта в игре Warlord RP. "
                "Верни ТОЛЬКО JSON {\"object\":\"...\",\"cost\":N,\"stability_bonus\":X,\"note\":\"...\"}. "
                "Ориентиры: фабрика 15000, военный завод 25000, порт 35000, больница/школа 5000, "
                "спорткомплекс ~5000, стадион ~10000–25000, круговая оборона ~15000–30000. "
                "Бонус стабильности 0–10%. cost в диапазоне 3000–50000."
            ),
        },
        {"role": "user", "content": f"Объект: {default_object}\nТекст: {text}"},
    ]
    result: dict[str, Any] | None = None
    usage: dict[str, Any] = {}
    try:
        raw, usage = await deepseek_chat_completion(
            messages=messages,
            model=model,
            max_tokens=80,
            timeout=_LLM_TIMEOUT_SECONDS,
            reasoning=False,
        )
        parsed = _parse_json_safe(raw)
        if not isinstance(parsed, dict) or "event_type" in parsed and len(parsed) == 1:
            raise ValueError("невалидный JSON оценки")
        cost_raw = parsed.get("cost")
        bonus_raw = parsed.get("stability_bonus", 5)
        try:
            cost_val = int(float(str(cost_raw).replace(",", ".")))
        except (TypeError, ValueError):
            raise ValueError("cost не число")
        try:
            bonus_val = float(str(bonus_raw).replace(",", ".").replace("%", ""))
        except (TypeError, ValueError):
            bonus_val = 5.0
        cost_val = max(_BUILD_ESTIMATE_MIN_COST, min(_BUILD_ESTIMATE_MAX_COST, cost_val))
        bonus_val = max(0.0, min(10.0, bonus_val))
        obj_val = str(parsed.get("object") or default_object or "other").strip()[:80]
        result = {
            "object": obj_val,
            "cost": cost_val,
            "stability_bonus": int(bonus_val) if float(bonus_val).is_integer() else bonus_val,
            "note": str(parsed.get("note") or "")[:200],
        }
    except Exception as e:  # noqa: BLE001
        log.warning("Оценка build через ИИ не удалась (%s) — fallback cost=5000, stability_bonus=5", e)
        result = fallback

    save_token_usage(
        model=model,
        input_tokens=int(usage.get("prompt_tokens") or len(text) // 4),
        output_tokens=int(usage.get("completion_tokens") or 20),
        cached=0,
        route="build_estimate",
    )
    _build_estimate_cache[key] = (time.time(), dict(result))
    return dict(result)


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

    # --- Block 5: строительство объектов страной ---
    if _is_build_news(text):
        build_obj = _detect_build_object(text) or "other"
        build_cost = _extract_build_cost(text)
        return {
            "event_type": "build",
            "object": build_obj,
            "object_name": build_obj,
            "cost": build_cost,
            "country_name": c1,
            "summary": stripped[:300],
        }

    # --- Block 3: события группировок (набор/производство/бюджет/действия) ---
    detected_faction = _extract_faction_from_text(text)
    if detected_faction:
        if re.search(r"набор|набрал|пополн|рекрут|призыв|принял[а-яё]*\s+\d+\s*бойц", text_lower):
            num_m = (
                re.search(r"(\d+)\s*бойц", text_lower)
                or re.search(r"(\d+)\s*человек", text_lower)
                or re.search(r"\+(\d+)", text_lower)
                or re.search(r"(\d+)", text_lower)
            )
            count = int(num_m.group(1)) if num_m else 0
            return {
                "event_type": "faction_recruit",
                "faction_name": detected_faction,
                "count": count,
                "summary": stripped[:300],
            }
        if re.search(
            r"доход|расход|контракт|бюджет|оплат|закуп|продаж|заработал|потратил|"
            r"выделил|перевел|перевёл|получил[а-яё]*\s+(?:сумму\s+)?\d|финансир",
            text_lower,
        ):
            num_m = re.search(r"(\d[\d\s]{1,12})", text_lower)
            amount = _parse_cost_number(num_m.group(1)) if num_m else None
            expense = bool(re.search(r"расход|потрат|закуп|куп|оплат|потер|перевел|перевёл|выделил", text_lower))
            return {
                "event_type": "faction_budget",
                "faction_name": detected_faction,
                "amount": amount or 0,
                "direction": "expense" if expense else "income",
                "summary": stripped[:300],
            }
        if re.search(r"производ|произвел|произвёл|выпуск|выпустил|изготов|собрал|техник|оруж|автомат|вооружен", text_lower):
            num_m = re.search(r"(\d+)\s*(?:единиц|шт|техник|автомат|оруж|машин)", text_lower)
            return {
                "event_type": "faction_production",
                "faction_name": detected_faction,
                "count": int(num_m.group(1)) if num_m else 0,
                "summary": stripped[:300],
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
    faction_name = _extract_faction_name(text) or detected_faction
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

FACTION_EVENT_TYPES = {
    "faction_recruit",
    "faction_production",
    "faction_action",
    "faction_budget",
}
MAX_FACTION_STRENGTH = 100_000


def _resolve_faction_row(faction_name: str) -> dict[str, Any] | None:
    name = str(faction_name or "").strip()
    if not name:
        return None
    try:
        exact = get_faction_by_name(name)
        if exact:
            return dict(exact)
    except Exception:  # noqa: BLE001
        pass
    found = _find_faction_by_name_or_alias(name)
    return dict(found) if found else None


def _ensure_faction_row(faction_name: str) -> dict[str, Any] | None:
    from .db import _connect

    row = _resolve_faction_row(faction_name)
    if row:
        return row
    name = str(faction_name or "").strip()
    if not name:
        return None
    conn = _connect()
    try:
        conn.execute(
            """INSERT INTO factions (name, strength, budget, status, description, created_at)
               VALUES (?, 0, 0, 'active', ?, ?)""",
            (name, f"Фракция '{name}'", _now_iso()),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM factions WHERE name = ?", (name,)).fetchone()
        log.info("Фракция '%s' создана (strength=0, budget=0)", name)
        return dict(row) if row else None
    finally:
        conn.close()


def _faction_name_for_event(event: dict[str, Any]) -> str | None:
    for key in ("faction_name", "group_name", "name"):
        value = event.get(key)
        if isinstance(value, str) and value.strip():
            row = _resolve_faction_row(value)
            if row:
                return str(row["name"])
            return value.strip()
    summary = str(event.get("summary") or event.get("description") or "").strip()
    if summary:
        detected = _extract_faction_from_text(summary)
        if detected:
            row = _resolve_faction_row(detected)
            return str(row["name"]) if row else detected
    return None


async def _apply_faction_recruit(event: dict[str, Any]) -> None:
    """Обратная совместимость: набор в группировку."""
    await _apply_faction_event({**event, "event_type": "faction_recruit"})


async def _apply_faction_event(event: dict[str, Any]) -> tuple[bool, str | None]:
    """Block 3: применяет событие группировки (strength/budget/note) и пишет changes_log.
    Возвращает (изменилось ли, имя группировки для обновления карточки)."""
    from .db import _connect

    event_type = str(event.get("event_type") or "faction_action")
    summary = str(event.get("summary") or event.get("description") or "").strip()
    faction_name = _faction_name_for_event(event)
    if not faction_name:
        save_change_log(
            country_name=None,
            content=f"[{event_type}] Группировка не указана: {summary}",
            event_type=event_type,
            field="note",
            reason=event_type,
        )
        return False, None

    row = _ensure_faction_row(faction_name) if event_type == "faction_recruit" else _resolve_faction_row(faction_name)
    if not row:
        save_change_log(
            country_name=None,
            content=f"[{event_type}] {faction_name}: {summary or 'событие без изменений'}",
            event_type=event_type,
            field="note",
            reason=event_type,
        )
        return False, None

    resolved_name = str(row.get("name") or faction_name)
    fid = row.get("id")
    changed = False
    conn = _connect()
    try:
        if event_type in ("faction_recruit", "faction_production"):
            try:
                count = int(float(event.get("count") or event.get("strength_delta") or 0))
            except (TypeError, ValueError):
                count = 0
            if count > 0:
                old_strength = int(row.get("strength") or 0)
                if old_strength >= MAX_FACTION_STRENGTH:
                    save_change_log(
                        country_name=None,
                        content=(
                            f"[{event_type}] {resolved_name}: лимит численности "
                            f"{MAX_FACTION_STRENGTH} достигнут, +{count} не начислено "
                            f"(reason={event_type})"
                        ),
                        event_type=event_type,
                        field="strength",
                        old_value=old_strength,
                        new_value=old_strength,
                        reason=f"{event_type}_limit",
                    )
                else:
                    new_strength = min(MAX_FACTION_STRENGTH, old_strength + count)
                    applied = new_strength - old_strength
                    conn.execute(
                        "UPDATE factions SET strength = ? WHERE id = ?",
                        (new_strength, fid),
                    )
                    conn.commit()
                    save_change_log(
                        country_name=None,
                        content=(
                            f"[{event_type}] {resolved_name}: strength {old_strength} → {new_strength} "
                            f"(+{applied}, reason={event_type})"
                        ),
                        event_type=event_type,
                        field="strength",
                        old_value=old_strength,
                        new_value=new_strength,
                        reason=event_type,
                    )
                    log.info("Группировка %s: strength → %s (%s)", resolved_name, new_strength, event_type)
                    changed = True
            if event_type == "faction_production" and not changed:
                save_change_log(
                    country_name=None,
                    content=f"[faction_production] {resolved_name}: {summary or 'производство без числа'}",
                    event_type=event_type,
                    field="note",
                    reason=event_type,
                )
                changed = True
        elif event_type == "faction_budget":
            try:
                raw_amount = event.get("amount")
                if raw_amount is None:
                    raw_amount = event.get("budget_delta") or 0
                amount = abs(int(float(str(raw_amount).replace(" ", "").replace(",", "."))))
            except (TypeError, ValueError):
                amount = 0
            direction = str(event.get("direction") or "").strip().lower()
            if not direction:
                if any(w in summary.lower() for w in ("расход", "потрат", "закуп", "куп", "оплат", "потер", "выделил", "перевел", "перевёл")):
                    direction = "expense"
                else:
                    direction = "income"
            if amount > 0:
                old_budget = int(float(row.get("budget") or 0))
                delta = -amount if direction == "expense" else amount
                new_budget = max(0, old_budget + delta)
                conn.execute(
                    "UPDATE factions SET budget = ? WHERE id = ?",
                    (new_budget, fid),
                )
                conn.commit()
                save_change_log(
                    country_name=None,
                    content=(
                        f"[faction_budget] {resolved_name}: budget {old_budget} → {new_budget} "
                        f"({direction} {amount}, reason=faction_budget)"
                    ),
                    event_type=event_type,
                    field="budget",
                    old_value=old_budget,
                    new_value=new_budget,
                    reason=event_type,
                )
                log.info("Группировка %s: budget %s → %s (%s)", resolved_name, old_budget, new_budget, direction)
                changed = True
            else:
                save_change_log(
                    country_name=None,
                    content=f"[faction_budget] {resolved_name}: {summary or 'бюджетное событие без суммы'}",
                    event_type=event_type,
                    field="note",
                    reason=event_type,
                )
                changed = True
        else:
            # faction_action и прочие действия группировки — заметка
            save_change_log(
                country_name=None,
                content=f"[{event_type}] {resolved_name}: {summary or 'действие без описания'}",
                event_type=event_type,
                field="note",
                reason=event_type,
            )
            changed = True
    finally:
        conn.close()
    return changed, resolved_name if changed else None


async def _publish_faction_card_update(bot: Bot, faction_name: str) -> bool:
    """Обновить карточку группировки в теме 172865 (редактирование или новая публикация)."""
    from .db import get_admin_settings, _connect

    if get_admin_settings().get("auto_publish_cards", "1") != "1":
        log.info("Авто-публикация карточек отключена — обновление группировки %s пропущено", faction_name)
        return False
    row = _resolve_faction_row(faction_name)
    if not row:
        return False
    resolved_name = str(row.get("name") or faction_name)
    try:
        summary = await summarize_faction_news(resolved_name)
        card_text = build_faction_card(row, summary=summary)
        card_message_id = row.get("card_message_id")
        updated = False
        if card_message_id:
            try:
                await bot.edit_message_text(
                    chat_id=TARGET_CHAT_ID,
                    message_id=card_message_id,
                    text=card_text,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                )
                updated = True
            except TelegramBadRequest as edit_err:
                if "message is not modified" in str(edit_err).lower():
                    updated = True
                else:
                    log.warning(
                        "Не удалось обновить карточку группировки %s (message_id=%s), публикую новую: %s",
                        resolved_name,
                        card_message_id,
                        edit_err,
                    )
        if not updated:
            msg = await bot.send_message(
                TARGET_CHAT_ID,
                card_text,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
                message_thread_id=TOPIC_CARDS_FACTIONS,
            )
            conn = _connect()
            try:
                conn.execute(
                    "UPDATE factions SET card_message_id = ? WHERE id = ?",
                    (msg.message_id, row.get("id")),
                )
                conn.commit()
            finally:
                conn.close()
        return True
    except Exception as e:  # noqa: BLE001
        log.exception("Не удалось опубликовать карточку группировки %s: %s", resolved_name, e)
        return False


_BUILD_OBJECT_ALIASES: dict[str, str] = {
    "больница": "hospital",
    "госпиталь": "hospital",
    "клиника": "hospital",
    "медцентр": "hospital",
    "школа": "school",
    "детсад": "kindergarten",
    "детский сад": "kindergarten",
    "фабрика": "factory",
    "завод": "factory",
    "военный завод": "military_factory",
    "порт": "port",
    "стадион": "stadium",
    "спорткомплекс": "stadium",
    "спортивный комплекс": "stadium",
    "круговая оборона": "other",
    "деревня": "derevnya",
    "село": "selo",
    "посёлок": "poselok",
    "поселок": "poselok",
    "пгт": "pgt",
    "город": "city",
}


def _normalize_build_object(value: Any, text: str = "") -> str:
    raw = str(value or "").strip().lower()
    if raw in BUILD_PRICES or raw in ("stadium", "other"):
        detected = raw
    elif raw in _BUILD_OBJECT_ALIASES:
        detected = _BUILD_OBJECT_ALIASES[raw]
    else:
        detected = _detect_build_object(text) or _detect_build_object(raw) or "other"
    # Уточняем военный завод/детсад по тексту
    lower = (text or "").lower()
    if detected == "factory" and re.search(r"военн[а-яё]*\s+завод|оружейн[а-яё]*\s+завод", lower):
        return "military_factory"
    if detected == "school" and re.search(r"детск[а-яё]*\s+сад|детсад", lower):
        return "kindergarten"
    return detected


def _has_recent_build_stability(country_name: str, obj_key: str = "", days: int = 7) -> bool:
    """Бонус стабильности за строительство начисляется стране не чаще раза в 7 дней."""
    from .db import _connect

    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT 1 FROM changes_log WHERE country_name = ? AND event_type = 'build' "
            "AND field = 'stability' AND reason = 'build' AND created_at >= ? LIMIT 1",
            (country_name, cutoff),
        ).fetchone()
        return row is not None
    finally:
        conn.close()


def _append_country_json_object(cid: int, column: str, item: dict[str, Any]) -> bool:
    """Добавить объект в industry_json/settlements_json, если колонка существует."""
    import json as _json
    from .db import _connect

    conn = _connect()
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(countries)").fetchall()}
        if column not in cols:
            return False
        row = conn.execute(f"SELECT {column} FROM countries WHERE id = ?", (cid,)).fetchone()
        raw = row[column] if row else None
        try:
            data = _json.loads(raw) if raw else []
        except (TypeError, ValueError):
            data = []
        if column == "settlements_json":
            from core.population import START_SETTLEMENTS
            start_items = [dict(s) for s in START_SETTLEMENTS]
            if isinstance(data, dict):
                if not isinstance(data.get("objects"), list) or not data.get("objects"):
                    data["objects"] = start_items
            elif isinstance(data, list):
                if not data:
                    data.extend(start_items)
            else:
                data = start_items
        if isinstance(data, dict):
            data.setdefault("objects", [])
            if isinstance(data["objects"], list):
                data["objects"].append(item)
            else:
                data["objects"] = [item]
        elif isinstance(data, list):
            data.append(item)
        else:
            data = [item]
        conn.execute(
            f"UPDATE countries SET {column} = ?, updated_at = ? WHERE id = ?",
            (_json.dumps(data, ensure_ascii=False), _now_iso(), cid),
        )
        conn.commit()
        return True
    finally:
        conn.close()


async def _apply_country_field_direct(
    cid: int, field: str, new_value: object, *, allow: tuple[str, ...]
) -> bool:
    if field not in allow:
        return False
    from .db import _connect

    conn = _connect()
    try:
        conn.execute(
            f"UPDATE countries SET {field} = ?, updated_at = ? WHERE id = ?",
            (new_value, _now_iso(), cid),
        )
        conn.commit()
        return True
    finally:
        conn.close()


async def _apply_build_event(event: dict[str, Any]) -> bool:
    """Block 5–6: применяет строительство объекта страной.
    Списывает бюджет с проверкой достаточности, начисляет эффекты и пишет changes_log."""
    summary = str(event.get("summary") or event.get("description") or "").strip()
    country_name: str | None = None
    for key in ("country_name", "country", "target_country"):
        value = event.get(key)
        if isinstance(value, str) and value.strip():
            country_name = _find_country_by_name_or_alias(value) or value.strip()
            if country_name:
                break
    if not country_name:
        found = _find_countries_in_text(summary)
        if found:
            country_name = found[0]
    if not country_name:
        try:
            known_entities = [str(safe_get(c, "name")) for c in get_active_countries() if safe_get(c, "name")]
        except Exception:  # noqa: BLE001
            known_entities = []
        log.warning("Build: страна не указана для события, known_entities=%s", known_entities[:20])
        save_change_log(
            country_name=None,
            content=f"[build] Страна не указана: {summary}",
            event_type="build_rejected",
            field="build",
            reason="build_no_country",
        )
        return False
    country = get_country_by_name(country_name)
    if not country:
        try:
            known_entities = [str(safe_get(c, "name")) for c in get_active_countries() if safe_get(c, "name")]
        except Exception:  # noqa: BLE001
            known_entities = []
        log.warning(
            "Build: страна '%s' не найдена, known_entities=%s", country_name, known_entities[:20]
        )
        save_change_log(
            country_name=country_name,
            content=f"[build] Страна '{country_name}' не найдена: {summary}",
            event_type="build_rejected",
            field="build",
            reason="build_country_not_found",
        )
        return False

    cid = int(country["id"])
    obj = _normalize_build_object(event.get("object"), summary)
    obj_name = str(event.get("object_name") or event.get("object") or obj).strip()[:120]
    raw_cost = event.get("cost")
    cost: int | None = None
    if raw_cost not in (None, ""):
        try:
            parsed_cost = int(float(str(raw_cost).replace(" ", "").replace(",", ".")))
            if parsed_cost > 0:
                cost = parsed_cost
        except (TypeError, ValueError):
            cost = None

    stability_bonus = event.get("stability_bonus")
    estimate_used = False
    if obj in BUILD_PRICES:
        if cost is None:
            # Сначала сумма из текста (например «школа + больница 10 000»), затем прайс
            cost = _extract_build_cost(summary) or BUILD_PRICES[obj]
        if stability_bonus is None:
            stability_bonus = 5 if obj in ("hospital", "school", "kindergarten") else 0
    else:
        # Block 6: нестандартный объект (стадион, круговая оборона и т.п.) — оценка ИИ
        estimate = await estimate_build_cost_with_ai(
            summary or obj_name or str(event.get("object") or ""), default_object=obj
        )
        estimate_used = True
        if cost is None:
            cost = int(estimate.get("cost") or _BUILD_ESTIMATE_FALLBACK["cost"])
        if stability_bonus is None:
            stability_bonus = estimate.get("stability_bonus", _BUILD_ESTIMATE_FALLBACK["stability_bonus"])
        est_obj = str(estimate.get("object") or "").strip()
        if obj == "other" and est_obj and est_obj.lower() not in ("other", "объект"):
            obj_name = est_obj[:120]
        if not event.get("object_name") and est_obj:
            event["object_name"] = est_obj
    try:
        cost_int = int(cost or 0)
    except (TypeError, ValueError):
        cost_int = 0
    if cost_int <= 0:
        cost_int = _BUILD_ESTIMATE_FALLBACK["cost"]
    try:
        bonus_int = int(round(float(stability_bonus or 0)))
    except (TypeError, ValueError):
        bonus_int = 0
    bonus_int = max(0, min(10, bonus_int))

    old_budget = int(float(country.get("budget") or 0))
    if old_budget < cost_int:
        save_change_log(
            country_name=country_name,
            content=(
                f"[build] Отказ: недостаточно бюджета на {obj_name} "
                f"(cost={cost_int}, budget={old_budget}, object={obj}, reason=build)"
            ),
            event_type="build_rejected",
            field="budget",
            old_value=old_budget,
            new_value=old_budget,
            reason="build_insufficient_funds",
        )
        log.info("Build отклонён: %s — бюджет %s < стоимости %s (%s)", country_name, old_budget, cost_int, obj_name)
        return False

    new_budget = old_budget - cost_int
    await _apply_country_field_direct(cid, "budget", new_budget, allow=("budget",))
    save_change_log(
        country_name=country_name,
        content=(
            f"budget: {old_budget} → {new_budget} (cost={cost_int}, object={obj}, "
            f"object_name={obj_name}, summary={summary[:200]}, reason=build)"
        ),
        event_type="build",
        field="budget",
        old_value=old_budget,
        new_value=new_budget,
        reason="build",
    )
    log.info("Build %s: %s за %s (бюджет %s → %s)", country_name, obj_name, cost_int, old_budget, new_budget)

    # --- Эффекты по типу объекта ---
    counter_fields: dict[str, str] = {
        "factory": "num_factories",
        "military_factory": "num_military_factories",
        "port": "num_ports",
        "school": "num_schools",
        "kindergarten": "num_schools",
    }
    effect_objects: list[str] = [obj]
    for extra_obj in _detect_build_objects(summary):
        if extra_obj not in effect_objects:
            effect_objects.append(extra_obj)
    counters_done: set[str] = set()
    for effect_obj in effect_objects:
        counter_field = counter_fields.get(effect_obj)
        if not counter_field or counter_field in counters_done:
            continue
        counters_done.add(counter_field)
        old_count = int(float(country.get(counter_field) or 0))
        new_count = old_count + 1
        if await _apply_country_field_direct(cid, counter_field, new_count, allow=(counter_field,)):
            bonus_note = ""
            if counter_field == "num_schools":
                bonus_note = f", income_bonus=+{min(15, 5 * new_count)}% (max 15%)"
            save_change_log(
                country_name=country_name,
                content=(
                    f"{counter_field}: {old_count} → {new_count} "
                    f"(object={effect_obj}, reason=build{bonus_note})"
                ),
                event_type="build",
                field=counter_field,
                old_value=old_count,
                new_value=new_count,
                reason="build",
            )

    # НП: вместимость растёт только при постройке НП (+90 ПГТ, +120 город, +70 посёлок, +50 село, +30 деревня)
    if obj in SETTLEMENT_BUILD_CAPACITY:
        cap_delta = SETTLEMENT_BUILD_CAPACITY[obj]
        try:
            from bot.growth import calculate_capacity as _calc_capacity
            old_capacity = int(_calc_capacity(country) or 0)
        except Exception:  # noqa: BLE001
            old_capacity = int(float(country.get("population_capacity") or 0) or 0) or 380
        new_capacity = old_capacity + cap_delta
        if await _apply_country_field_direct(cid, "population_capacity", new_capacity, allow=("population_capacity",)):
            save_change_log(
                country_name=country_name,
                content=(
                    f"population_capacity: {old_capacity} → {new_capacity} "
                    f"(+{cap_delta}, object={obj}, object_name={obj_name}, reason=build_settlement)"
                ),
                event_type="build",
                field="population_capacity",
                old_value=old_capacity,
                new_value=new_capacity,
                reason="build_settlement",
            )

    # +5% стабильности (или оценка ИИ) для больницы/школы/детсада/стадиона/иного объекта
    if bonus_int > 0 and obj in ("hospital", "school", "kindergarten", "stadium", "other"):
        obj_key = obj if obj != "other" else (obj_name or "other")
        if _has_recent_build_stability(country_name, obj_key):
            save_change_log(
                country_name=country_name,
                content=(
                    f"[build] Бонус стабильности за {obj_name} уже начислялся за последние 7 дней "
                    f"(object={obj_key}, reason=build)"
                ),
                event_type="build",
                field="stability",
                old_value=country.get("stability"),
                new_value=country.get("stability"),
                reason="build_stability_weekly_limit",
            )
        else:
            old_stab = float(country.get("stability") or 0)
            new_stab = round(min(100.0, old_stab + bonus_int), 2)
            if await _apply_country_field_direct(cid, "stability", new_stab, allow=("stability",)):
                save_change_log(
                    country_name=country_name,
                    content=(
                        f"stability: {old_stab} → {new_stab} (+{bonus_int}%, object={obj_key}, "
                        f"reason=build)"
                    ),
                    event_type="build",
                    field="stability",
                    old_value=old_stab,
                    new_value=new_stab,
                    reason="build",
                )

    # --- industry_json / settlements_json (если колонки есть в БД) ---
    json_column = "industry_json" if obj in ("factory", "military_factory", "port") else "settlements_json"
    item_record = {
        "type": SETTLEMENT_BUILD_TYPES.get(obj, obj),
        "name": obj_name,
        "cost": cost_int,
        "stability_bonus": bonus_int,
        "estimated": estimate_used,
        "summary": summary[:200],
        "built_at": _now_iso(),
    }
    if _append_country_json_object(cid, json_column, item_record):
        save_change_log(
            country_name=country_name,
            content=f"{json_column}: добавлен объект {obj_name} ({obj}, reason=build)",
            event_type="build",
            field=json_column,
            old_value=None,
            new_value=obj_name,
            reason="build",
        )
    return True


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

    if event_type in FACTION_EVENT_TYPES:
        _changed, faction_name = await _apply_faction_event(event)
        if faction_name and bot:
            await _publish_faction_card_update(bot, faction_name)
        return False
    elif event_type == "build":
        updated = await _apply_build_event(event)
        if updated and publish_card and bot:
            cname_raw = event.get("country_name")
            if isinstance(cname_raw, str) and cname_raw.strip():
                resolved = _find_country_by_name_or_alias(cname_raw) or cname_raw.strip()
                await _publish_country_card_update(bot, resolved)
        return updated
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
    changed_faction_names: set[str] = set()
    seen_message_keys: set[tuple] = set()
    try:
        from .db import get_active_factions
        active_factions = get_active_factions()
    except Exception:  # noqa: BLE001
        active_factions = []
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
                "faction_recruit", "faction_production", "faction_action", "faction_budget",
                "build", "country_event", "diplomacy", "trade",
                "production", "note", "other",
            }
            if event.get("event_type") not in known_types:
                event["event_type"] = "other"

            # Если LLM не распознал событие — пробуем ключевые слова.
            # Строительство объектов всегда ведём через build, даже если LLM вернул
            # production/note/country_event (иначе бюджет не списывается).
            llm_type = event.get("event_type")
            need_fallback = llm_type == "other" or (llm_type != "build" and _is_build_news(text))
            if need_fallback:
                countries = get_active_countries()
                fallback_event = extract_event_fallback(text, countries)
                if fallback_event.get("event_type") != "other":
                    if fallback_event.get("event_type") == "build":
                        for key in ("country_name", "cost"):
                            if fallback_event.get(key) in (None, "") and event.get(key) not in (None, ""):
                                fallback_event[key] = event[key]
                    log.info("Fallback распознал событие: %s", fallback_event)
                    event = fallback_event
                elif llm_type == "other":
                    # Пост без события (фото/шаблон/приветствие) — тихо пропускаем
                    log.debug("Пост без события (type=other): %s", text[:100])
                    mark_news_processed(news_id)
                    processed += 1
                    continue

            # Build: если LLM не указал сумму/объект — берём из полного текста новости
            if event.get("event_type") == "build":
                if event.get("cost") in (None, ""):
                    text_cost = _extract_build_cost(text)
                    if text_cost:
                        event["cost"] = text_cost
                if not event.get("object") or str(event.get("object")).strip().lower() in ("", "other"):
                    detected_obj = _detect_build_object(text)
                    if detected_obj:
                        event["object"] = detected_obj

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
                # Для diplomacy/trade/production/build/faction_action/note подставляем страну из новости, если LLM её не указал
                if event.get("event_type") in ("diplomacy", "trade", "production", "build", "faction_action", "note") and not event.get("country_name"):
                    news_country = safe_get(news, "country_name")
                    if news_country:
                        event["country_name"] = news_country
                    else:
                        # country_name в pending_news часто NULL (userbot) — ищем по тексту новости
                        text_countries = _find_countries_in_text(text)
                        if text_countries:
                            event["country_name"] = text_countries[0]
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
            # Карточка группировки обновляется при событиях (сразу в apply_extracted_event)
            # и при новых новостях с упоминанием группировки (в конце пачки).
            if event.get("event_type") not in FACTION_EVENT_TYPES:
                for f in active_factions:
                    fname = str(safe_get(f, "name") or "")
                    if fname and _faction_mentioned_in_text(text, fname):
                        changed_faction_names.add(fname)
        except Exception as e:
            log.exception("Ошибка обработки новости id=%s: %s", news_id, e)
            # Помечаем как обработанную, чтобы не зацикливаться
            mark_news_processed(news_id)

    # Обновляем карточки затронутых стран (по одному разу на страну за пачку)
    if bot and changed_country_names:
        for country_name in sorted(changed_country_names):
            await _publish_country_card_update(bot, country_name)
    if bot and changed_faction_names:
        for faction_name in sorted(changed_faction_names):
            await _publish_faction_card_update(bot, faction_name)

    log.info("Обработано новостей: %d, обновлено стран: %d", processed, updated_countries)
    return processed, updated_countries