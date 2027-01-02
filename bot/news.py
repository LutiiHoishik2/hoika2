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
    WIPE_DATE,
    log,
)
from .db import (
    save_pending_news,
    get_pending_news,
    get_recent_country_news,
    mark_news_processed,
    set_news_processed,
    log_error,
    save_change_log,
    save_token_usage,
    get_country_by_name,
    get_active_countries,
    update_country_field_by_id,
    get_country_by_id,
    get_card_message,
    save_card_message,
    get_country_summary_cache,
    save_country_summary_cache,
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
from .news_sources import is_trusted_news_source, is_untrusted_news_source, telegram_sender_fields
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
    "паония": ("паониция",),
    "паониция": ("паониция",),
    "рк": ("руска краина",),
    "руска": ("руска краина",),
    "руска краина": ("руска краина",),
    "русская краина": ("руска краина",),
    "русской краины": ("руска краина",),
    "русская": ("руска краина",),
    "русь": ("руска краина",),
    "крг": ("крг", "конфедерация республик гнева"),
    "конфедерация республик гнева": ("крг", "конфедерация республик гнева"),
    "конфедерация республик гнева крг": ("крг", "конфедерация республик гнева"),
    "республика гнева": ("крг", "конфедерация республик гнева"),
    "республик гнева": ("крг", "конфедерация республик гнева"),
    "рейх": ("великий рейх",),
    "сф": ("силезия", "силезская федерация"),
    "новослободск": ("новослободск", "novoslobodsk"),
    "новослободская республика": ("новослободск", "novoslobodsk"),
    "novoslobodsk republic": ("новослободск", "novoslobodsk"),
    "nővőslőbődskie": ("новослободск", "novoslobodsk"),
    "nővőslőbődskiē": ("новослободск", "novoslobodsk"),
    "rēpublika nővőslőbődskiē": ("новослободск", "novoslobodsk"),
    "rēpublikā nővőslőbődskie": ("новослободск", "novoslobodsk"),
    "силезия": ("силезия", "силезская федерация"),
    "силезская федерация": ("силезия", "силезская федерация"),
    "silesia": ("силезия", "silesia", "silesian federation"),
    "silesian federation": ("силезия", "silesian federation", "силезская федерация"),
    "новослободск": ("новослободск", "novoslobodsk"),
    "новослободская": ("новослободск", "novoslobodsk"),
    "novoslobodsk": ("новослободск", "novoslobodsk"),
    "novoslobodskie": ("новослободск", "novoslobodsk"),
    "novoslobodskii": ("новослободск", "novoslobodsk"),
    "novoslobodskaya": ("новослободск", "novoslobodsk"),
    "republika novoslobodskie": ("новослободск", "novoslobodsk"),
    "republika novoslobodsk": ("новослободск", "novoslobodsk"),
    "rēpublikā nővőslőbődskie": ("новослободск", "novoslobodsk"),
    "rēpublika nővőslőbődskiē": ("новослободск", "novoslobodsk"),
    "силезская": ("силезия", "силезская федерация"),
    "силезской": ("силезия", "силезская федерация"),
    "силезии": ("силезия", "силезская федерация"),
    "silesian": ("силезия", "silesian federation", "силезская федерация"),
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


_TRANSLIT_MAP = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "i", "к": "k", "л": "l", "м": "m", "н": "n",
    "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f",
    "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch", "ъ": "", "ы": "y",
    "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def _transliterate(value: str) -> str:
    """Транслитерация кириллицы в латиницу для сравнения «Новослободск» ↔ Novoslobodsk."""
    text = _strip_diacritics(value).lower().replace("ё", "е")
    out = []
    for ch in text:
        out.append(_TRANSLIT_MAP.get(ch, ch))
    return " ".join("".join(out).split())


def _token_matches(a: str, b: str) -> bool:
    """Совпадение слов с падежами, диакритикой и транслитерацией кириллица↔латиница."""
    if not a or not b:
        return False
    if a == b or _name_stems_match(a, b):
        return True
    ta = _transliterate(a)
    tb = _transliterate(b)
    return ta == tb or _name_stems_match(ta, tb)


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
    """Сравнивает названия стран (падежи, диакритика, варианты через запятую).

    Сравнение идёт по целым словам: «Новая Паониция» и «Паониция» — разные названия,
    подстрочное вхождение не считается совпадением.
    """
    if not a or not b:
        return False
    na = _normalize_country_name(a)
    nb = _normalize_country_name(b)
    if not na or not nb:
        return False
    if na == nb:
        return True

    def tokens_eq(x: str, y: str) -> bool:
        wx = _significant_words(x.split())
        wy = _significant_words(y.split())
        if not wx or not wy or len(wx) != len(wy):
            return False
        return all(
            x1 == y1
            or _name_stems_match(x1, y1)
            or _transliterate(x1) == _transliterate(y1)
            or _name_stems_match(_transliterate(x1), _transliterate(y1))
            for x1, y1 in zip(wx, wy)
        )

    if tokens_eq(na, nb):
        return True
    parts_a = _country_name_parts(a)
    parts_b = _country_name_parts(b)
    if len(parts_a) > 1 or len(parts_b) > 1:
        for pa in parts_a:
            na_p = _normalize_country_name(pa)
            for pb in parts_b:
                if na_p and tokens_eq(na_p, _normalize_country_name(pb)):
                    return True
    return False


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
        if norm and len(norm) >= 2:
            if norm not in keys:
                keys.append(norm)
            lat = _transliterate(norm)
            if lat and lat != norm and lat not in keys:
                keys.append(lat)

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
        lat_words = _transliterate(" ".join(words)).split()
        if lat_words and lat_words != words and lat_words not in variants:
            variants.append(lat_words)
        stripped = [w for w in words if w not in _COUNTRY_PREFIX_WORDS]
        if stripped and stripped != words and stripped not in variants:
            variants.append(stripped)
        lat_stripped = [w for w in lat_words if w not in _COUNTRY_PREFIX_WORDS]
        if lat_stripped and lat_stripped != lat_words and lat_stripped not in variants:
            variants.append(lat_stripped)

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
    """Сравнение двух нормализованных имён/ключей по целым словам (падежи/основы).

    Подстрочное вхождение и совпадение одного слова с частью многословного названия
    запрещены: «новая паониция» не совпадает с «паониция».
    """
    if not a or not b:
        return False
    if a == b:
        return True
    wa = _significant_words(a.split())
    wb = _significant_words(b.split())
    if not wa or not wb:
        return False
    if len(wa) != len(wb):
        return False
    return all(_name_stems_match(x, y) for x, y in zip(wa, wb))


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
    return _norm_names_match(norm, alias_norm)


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

    # 3. Нечёткое совпадение (падежи, диакритика, транслитерация, порядок слов)
    for cn, keys in entries:
        if any(
            _norm_names_match(norm, key)
            or _norm_names_match(_transliterate(norm), _transliterate(key))
            for key in keys
        ):
            return cn

    # 4. Явные алиасы (с той же нормализацией: регистр, диакритика, пунктуация)
    for alias, targets in COUNTRY_ALIASES.items():
        if not _alias_matches(alias, norm):
            continue
        for target in targets:
            target_norm = _normalize_country_name(target)
            for cn, keys in entries:
                if any(_key_matches_target(key, target_norm) for key in keys):
                    return cn

    known_entities = [cn for cn, _ in entries][:30]
    log.warning(
        "Страна/алиас '%s' не найдена (normalized='%s'), known_entities=%s",
        raw,
        norm,
        known_entities,
    )
    return None


# Служебные слова, которые могут стоять прямо перед упоминанием страны
# (предлоги/союзы/титулы). Если перед названием стоит другое слово с заглавной
# буквы (например, «Новая» в «Новая Паониция»), это часть более длинного имени.
_SAFE_PREV_WORDS = {
    "в", "во", "на", "о", "об", "обо", "от", "ото", "до", "из", "изо", "к", "ко",
    "по", "с", "со", "у", "за", "над", "под", "пред", "при", "про", "для", "без",
    "через", "между", "перед", "около", "после", "вокруг", "против", "среди",
    "возле", "ради", "сквозь", "вдоль", "благодаря", "несмотря",
    "и", "а", "но", "или", "либо", "да", "же", "что", "чтобы", "как", "когда",
    "если", "то", "так", "не", "ни", "это", "этот", "эта", "эти", "тот", "та", "те",
    "его", "ее", "её", "их", "свой", "своя", "свое", "своё", "наш", "наша", "ваш",
    "все", "всех", "весь", "вся", "всё", "также", "тоже", "уже", "ещё", "еще",
    "был", "была", "были", "было", "будет", "стал", "стала", "стали", "стало",
    "the", "a", "an", "of", "in", "on", "at", "to", "from", "by", "with", "for",
    "and", "or", "but", "as", "is", "are", "was", "were", "that", "this", "these",
    "those", "its", "their", "his", "her",
    "президент", "президента", "премьер", "министр", "министра", "король",
    "короля", "королева", "император", "императора", "канцлер", "канцлера",
    "глава", "главы", "правительство", "правительства", "парламент", "парламента",
    "сенат", "сената", "армия", "армии", "флот", "флота", "народ", "народа",
    "население", "населения", "столица", "столицы", "город", "города",
    "республика", "республики", "федерация", "федерации", "администрация",
    "администрации", "жители", "жителей", "граждане", "граждан", "военные",
    "войска", "войск", "полиция", "полиции", "представитель", "представители",
}

# Модификаторы, которые превращают название в другое («Новая Паониция»)
_NAME_MODIFIER_WORDS = {
    "новая", "новый", "новое", "новые", "нового", "новой", "старая", "старый",
    "старое", "старые", "старой", "великая", "великий", "великое", "великие",
    "великой", "северная", "северный", "северное", "северные", "южная", "южный",
    "южное", "южные", "восточная", "восточный", "восточное", "восточные",
    "западная", "западный", "западное", "западные", "малая", "малый", "малое",
    "малые", "большая", "большой", "большое", "большие", "верхняя", "верхний",
    "нижняя", "нижний", "объединённая", "объединенная", "объединённый",
    "объединенный", "федеративная", "федеративный", "независимая", "независимый",
    "свободная", "свободный", "демократическая", "демократический", "народная",
    "народный", "республиканская", "республиканский", "нова", "ново",
}


def _token_meta(text: str) -> list[tuple[str, str, int, int]]:
    """Токены текста: (нормализованное слово, исходное слово, start, end)."""
    import re

    meta: list[tuple[str, str, int, int]] = []
    for m in re.finditer(r"[^\W_]+", text, flags=re.UNICODE):
        raw = m.group(0)
        for part in _normalize_country_name(raw).split():
            if part:
                meta.append((part, raw, m.start(), m.end()))
    return meta


def _mention_allowed(text: str, meta: list[tuple[str, str, int, int]], idx: int) -> bool:
    """Не является ли упоминание частью более длинного имени («Новая Паониция»)."""
    import re

    if idx <= 0:
        return True
    prev_norm, prev_raw, _prev_start, prev_end = meta[idx - 1]
    cur_start = meta[idx][2]
    gap = text[prev_end:cur_start] if 0 <= prev_end <= cur_start <= len(text) else ""
    if re.search(r"[.!?;:\n\r]", gap):
        return True
    if prev_norm in _NAME_MODIFIER_WORDS:
        return False
    if prev_norm in _SAFE_PREV_WORDS:
        return True
    for ch in prev_raw:
        if ch.isalpha():
            if ch.isupper():
                return False
            break
    return True


def _find_variant_spans(
    meta: list[tuple[str, str, int, int]],
    text: str,
    variant: list[str],
) -> list[tuple[int, int]]:
    """Все вхождения варианта названия (по целым словам) с учётом границ имени."""
    if not variant:
        return []
    size = len(variant)
    if size > len(meta):
        return []
    spans: list[tuple[int, int]] = []
    for i in range(0, len(meta) - size + 1):
        ok = True
        for j, vw in enumerate(variant):
            if not _token_matches(meta[i + j][0], vw):
                ok = False
                break
        if ok and _mention_allowed(text, meta, i):
            spans.append((i, i + size))
    return spans


def _find_countries_in_text(text: str, countries: list[dict] | None = None) -> list[str]:
    """Находит в тексте упоминания стран/алиасов (с учётом падежей и пунктуации);
    возвращает названия из БД в порядке упоминания.

    Совпадения только по целым словам; вложенные совпадения отбрасываются,
    а слова-модификаторы перед названием («Новая Паониция») не дают ложного матча.
    """
    if countries is None:
        from .db import get_active_countries

        countries = get_active_countries()

    meta = _token_meta(str(text or ""))
    if not meta:
        return []

    # (start_tok, end_tok, start_pos, country_name)
    matches: list[tuple[int, int, int, str]] = []

    def add_spans(spans: list[tuple[int, int]], country_name: str | None) -> None:
        if not country_name:
            return
        for start, end in spans:
            matches.append((start, end, meta[start][2], country_name))

    # Страны из БД (полное название, части двойного названия, варианты без префиксов)
    for c in countries:
        cn = safe_get(c, "name")
        if not cn or not _normalize_country_name(cn):
            continue
        for variant in _country_name_variants(cn):
            spans = _find_variant_spans(meta, text, variant)
            if spans:
                add_spans(spans, cn)

    # Алиасы (однословные и многословные) с резолвом в страну по ключам
    country_entries = [
        (safe_get(c, "name"), _country_name_keys(safe_get(c, "name") or ""))
        for c in countries
        if safe_get(c, "name")
    ]
    alias_matches: list[tuple[int, int, str]] = []
    for alias, targets in COUNTRY_ALIASES.items():
        alias_tokens = _normalize_country_name(alias).split()
        if not alias_tokens:
            continue
        spans = _find_variant_spans(meta, text, alias_tokens)
        if not spans and len(alias_tokens) == 1 and len(alias_tokens[0]) >= 4:
            aw = alias_tokens[0]
            for idx, (tw, _raw, _st, _en) in enumerate(meta):
                if (
                    tw.startswith(aw)
                    and 0 < len(tw) - len(aw) <= 2
                    and _mention_allowed(text, meta, idx)
                ):
                    spans.append((idx, idx + 1))
        if not spans:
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
            for start, end in spans:
                alias_matches.append((start, end, resolved))

    for start, end, resolved in alias_matches:
        matches.append((start, end, meta[start][2], resolved))

    if not matches:
        return []

    # Отбрасываем короткие совпадения, вложенные в более длинные
    def is_nested(match: tuple[int, int, int, str]) -> bool:
        s, e = match[0], match[1]
        size = e - s
        for other in matches:
            if other is match:
                continue
            os_, oe = other[0], other[1]
            if (oe - os_) > size and os_ <= s and e <= oe:
                return True
        return False

    filtered = [m for m in matches if not is_nested(m)]
    filtered.sort(key=lambda m: (m[2], m[0], -(m[1] - m[0])))

    result: list[str] = []
    seen: set[str] = set()
    for _s, _e, _pos, cn in filtered:
        if cn not in seen:
            seen.add(cn)
            result.append(cn)
    return result


# ---------------------------------------------------------------------------
# Сопоставление имён группировок и алиасов
# ---------------------------------------------------------------------------

_FACTION_PREFIXES = {
    "чвк", "мво", "дшрг", "легион", "группировка", "фракция", "отряд", "организация",
}

# Алиасы группировок: вариант написания → каноническое имя группировки в БД
FACTION_ALIASES: dict[str, tuple[str, ...]] = {
    "мво": ("мво ратич",),
    "ратич": ("мво ратич",),
    "мво ратич": ("мво ратич",),
    "легион": ("легион фраусваффен",),
    "фраусваффен": ("легион фраусваффен",),
    "легион фраусваффен": ("легион фраусваффен",),
    "фраусваффен легион": ("легион фраусваффен",),
}


def _faction_alias_targets(query: str) -> list[str]:
    """Канонические имена группировок, на которые указывает алиас/запрос."""
    q = _normalize_country_name(query)
    if not q:
        return []
    out: list[str] = []
    for alias, targets in FACTION_ALIASES.items():
        if _normalize_country_name(alias) == q:
            for tgt in targets:
                if tgt not in out:
                    out.append(tgt)
    return out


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
    norms = _faction_name_variants(faction_name)
    fn_norm = _normalize_country_name(faction_name)
    for alias, targets in FACTION_ALIASES.items():
        if any(_normalize_country_name(t) == fn_norm for t in targets):
            toks = _normalize_country_name(alias).split()
            if toks and toks not in norms:
                norms.append(toks)
    for variant in norms:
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
    # 4. Явные алиасы группировок (МВО/Ратич, Легион/Фраусваффен и т.п.)
    target_names = _faction_alias_targets(raw)
    if target_names:
        for f in factions:
            fn = str(safe_get(f, "name") or "")
            fn_norm = _normalize_country_name(fn)
            if fn and any(_normalize_country_name(t) == fn_norm for t in target_names):
                return f
        for f in factions:
            fn = str(safe_get(f, "name") or "")
            if fn and any(t and _faction_mentioned_in_text(fn, t) for t in target_names):
                return f
    log.warning(
        "Группировка/алиас '%s' не найдена (normalized='%s'), known_entities=%s",
        raw,
        _normalize_country_name(raw),
        [str(safe_get(f, "name") or "") for f in factions[:10]],
    )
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
    variants = _country_name_variants(country_name)
    for alias_variant in _country_alias_targets(country_name):
        if alias_variant not in variants:
            variants.append(alias_variant)
    positions: list[int] = []
    meta_content = _token_meta(content)
    for variant in variants:
        for start_idx, _end_idx in _find_variant_spans(meta_content, content, variant):
            positions.append(start_idx)
    if not mentioned and not positions:
        return False

    # Если в новости несколько стран, целевая должна быть упомянута первой
    # (главный субъект), иначе это чужая новость со вскользь упомянутой страной.
    if found:
        earliest_name = found[0]
        if not _same_country_name(earliest_name, country_name):
            try:
                resolved = _find_country_by_name_or_alias(country_name)
            except Exception:  # noqa: BLE001
                resolved = None
            if not _same_country_name(str(resolved or ""), earliest_name):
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
    # Заголовок/первое предложение (до ~200 символов) с упоминанием страны/алиаса
    first_sentence = re.split(r"[.!?\n]+", content.strip())[0][:220]
    meta_first = _token_meta(first_sentence)

    def _variant_in_chunk(variant: list[str]) -> bool:
        if not variant:
            return False
        if len(variant) == 1 and len(variant[0]) <= 3:
            return any(tok[0] == variant[0] for tok in meta_first)
        significant = [w for w in variant if w not in _COUNTRY_PREFIX_WORDS] or variant
        return bool(_find_variant_spans(meta_first, first_sentence, significant))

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

    sender_fields = telegram_sender_fields(message)
    if not is_trusted_news_source(**sender_fields):
        log.warning(
            "Новость из темы отклонена: недоверенный источник "
            "(message_id=%s, sender_id=%s, sender_chat_id=%s, username=%s)",
            message.message_id,
            sender_fields.get("sender_id"),
            sender_fields.get("sender_chat_id"),
            sender_fields.get("sender_chat_username"),
        )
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
        **sender_fields,
    )
    log.info("Новость сохранена в pending_news id=%s country=%s", news_id, country_name)


# ---------------------------------------------------------------------------
# LLM: извлечение события из текста новости
# ---------------------------------------------------------------------------

NEWS_EXTRACTION_PROMPT = """Ты — аналитик проекта Warlord RP. Извлеки ВСЕ значимые события из текста новости и верни JSON-объект вида {{"events": [ {{...}}, {{...}} ]}}.

Типы событий (поле event_type):
1. build — строительство объекта страной: hospital (больница), school (школа/детсад), factory (фабрика/завод), military_factory (военный завод), port (порт), stadium (стадион/спорткомплекс), pgt (ПГТ), city (город), poselok (посёлок), selo (село), derevnya (деревня), other (иной объект). Поля: object, object_name, cost (ОБЩАЯ сумма события если указана, иначе null), count (число одинаковых объектов, по умолчанию 1), country_name, summary.
2. research — исследование/разработка/НИОКР. Поля: name (название проекта), country_name, summary. Каждый проект — отдельное событие.
3. production — производство/выпуск/изготовление техники, оружия, снаряжения. Поля: name (название изделия), count (число единиц, если есть), country_name, summary. Каждая позиция — отдельное событие.
4. mobilization — мобилизация/набор в армию страны с числом. Поля: count (число солдат), country_name, summary.
5. country_event — событие, меняющее показатели страны (налоги, бедствие, праздник, реформа, потеря/прирост) с явными числами. Поля: country_name, field_changes (объект с population, budget, army_infantry, stability, happiness, war_support), summary.
6. diplomacy — союз, договор, соглашение, предложение союза/договора, переговоры. Поля: country_name, target_country (вторая сторона, если есть), summary.
7. trade — валютный обмен, торговля, обмен, сделка, экспорт/импорт. Поля: country_name, target_country, summary.
8. appointment — назначение на должность, отставка. Поля: country_name, summary.
9. law — закон, указ, реформа, постановление. Поля: country_name, summary.
10. faction_recruit — набор людей в группировку/фракцию с числом. Поля: faction_name, count.
11. faction_action — патруль, операция, рейд, заявление или иное действие группировки. Поля: faction_name, country_name, summary.
12. faction_production — производство/выпуск техники или оружия группировкой. Поля: faction_name, count, summary.
13. faction_budget — доход, расход, контракт, сделка или бюджетное событие группировки. Поля: faction_name, amount, direction (income/expense), summary.
14. note — осмысленное действие/событие без чисел (флаг, гимн, радио, заявление и т.п.). Поля: country_name, summary.
15. other — ТОЛЬКО пост без события: фото, картинка, форма/шаблон, анкета, приветствие, оффтоп, пустой пост.

Правила:
- В одном посте может быть МНОГО событий (стройки, исследования, производство, мобилизация, дипломатия, назначения, законы, заметки). Верни их ВСЕ отдельными элементами массива events (до 20 самых значимых, с числами/действиями).
- Не объединяй разные объекты/проекты/изделия в одно событие: 2 завода = 2 build, 4 исследования = 4 research, 3 изделия = 3 production. Одинаковые объекты с числом (например «3 школы») — один build с count=3 и общей cost.
- cost указывай только если сумма явно есть в тексте; если указана цена за единицу и count>1 — cost = общая сумма (цена × count).
- Названия стран могут быть сокращениями/с диакритикой/латиницей (ПАО, РК, Рейх, СФ, Шуань, Rēpublika Nővőslőbődskiē) — возвращай как в тексте.
- other — только для постов без события (фото, форма, шаблон, приветствие, оффтоп). Если пост осмысленный — используй note, а не other.
- Не включай в events упоминания флага/гимна/радио, если это не действие; но назначения, законы и дипломатию включай.

Верни ТОЛЬКО JSON без markdown, без ```json, без текста до и после.

Примеры:
Вход: "Набор в ЧВК Вагнер: +10 бойцов"
Выход: {{"events":[{{"event_type":"faction_recruit","faction_name":"ЧВК Вагнер","count":10}}]}}

Вход: "В России mobilizatsiya, армия +500, стабильность -5"
Выход: {{"events":[{{"event_type":"country_event","country_name":"Россия","field_changes":{{"army_infantry":500,"stability":-5}},"summary":"Мобилизация в России"}}]}}

Вход: "Рейх предлагает ПАО союз"
Выход: {{"events":[{{"event_type":"diplomacy","country_name":"Рейх","target_country":"ПАО","summary":"Рейх предлагает ПАО союз"}}]}}

Вход: "СФ запустила валютный обмен"
Выход: {{"events":[{{"event_type":"trade","country_name":"СФ","summary":"Валютный обмен"}}]}}

Вход: "В России построена больница за 5000"
Выход: {{"events":[{{"event_type":"build","object":"hospital","object_name":"больница","cost":5000,"count":1,"country_name":"Россия","summary":"Построена больница"}}]}}

Вход: "Страна построила 3 школы за 15000, начала исследование FPV и мобилизовала 60 солдат"
Выход: {{"events":[{{"event_type":"build","object":"school","object_name":"школы","cost":15000,"count":3,"country_name":"Страна","summary":"Построены 3 школы"}},{{"event_type":"research","name":"FPV","country_name":"Страна","summary":"Исследование FPV"}},{{"event_type":"mobilization","count":60,"country_name":"Страна","summary":"Мобилизовано 60 солдат"}}]}}

Вход: "Привет всем, как дела?"
Выход: {{"events":[{{"event_type":"other"}}]}}

Текст новости: {text}

JSON:"""


_LLM_TIMEOUT_SECONDS = 12
_LLM_FAIL_THRESHOLD = 2
_LLM_COOLDOWN_SECONDS = 600
_PROVIDER_RETRY_SECONDS = 300
_llm_fail_count = 0
_llm_skip_until = 0.0
_provider_down_until: dict[str, float] = {}


class _LLMTransientError(RuntimeError):
    """Block 5: временная недоступность LLM (skip_until/таймаут) — не ошибка БД."""


def _event_country_missing(event: dict[str, Any]) -> bool:
    """Block 5: True, если у события указана страна, которой нет в БД."""
    cname = event.get("country_name") if isinstance(event, dict) else None
    if not cname or not str(cname).strip():
        return False
    cname = str(cname).strip()
    try:
        if get_country_by_name(cname):
            return False
        if _find_country_by_name_or_alias(cname):
            return False
    except Exception:  # noqa: BLE001
        return False
    return True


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


_SUMMARY_PREFIX_RE = re.compile(
    r"^\s*(?:ответ|обзор|итог|итоги|пересказ|сводка|кратко|новости)\s*[:—–-]\s*",
    re.IGNORECASE,
)


def _shorten_summary(raw: str) -> str:
    """Нормализует пересказ: убирает служебные префиксы, до 2 предложений и ≤ 200 символов."""
    text = " ".join((raw or "").split())
    if not text:
        return ""
    text = _SUMMARY_PREFIX_RE.sub("", text).strip()
    if not text:
        return ""
    sentences = re.split(r"(?<=[.!?…])\s+", text)
    cleaned = [_SUMMARY_PREFIX_RE.sub("", s).strip() for s in sentences]
    text = " ".join(s for s in cleaned[:_SUMMARY_MAX_SENTENCES] if s).strip()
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
    persist_country: str | None = None,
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

    # Постоянный кэш в БД: тот же ключ (имя + id + тексты) → тот же текст
    # без повторного вызова LLM (переживает рестарт).
    if persist_country:
        try:
            stored = get_country_summary_cache(persist_country)
        except Exception:  # noqa: BLE001
            stored = {}
        stored_key = str(stored.get("last_summary_key") or "")
        stored_text = str(stored.get("last_summary_text") or "").strip()
        if stored_key == key and stored_text:
            _summary_cache[key] = (time.time(), stored_text)
            save_token_usage(
                model=model,
                input_tokens=sum(len(t) for t in texts) // 4,
                output_tokens=max(1, len(stored_text) // 4),
                cached=1,
                route=route,
            )
            return stored_text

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
                "предложения (всего до 25 слов). Выбери 1–2 главных события. "
                "Не пиши префиксы вроде «Ответ:», «Обзор:», «Итог:» — сразу текст."
            ),
        },
        {
            "role": "user",
            "content": (
                f"{entity_label}: {entity_name}\nНовости:\n{news_block}\n\n"
                "Напиши ОДНО предложение (до 20 слов) или ДВА коротких предложения "
                "(всего до 25 слов). Только факты. Выбери 1–2 главных события. "
                "Без префиксов «Ответ:», «Обзор:», «Итог:»."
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
        if persist_country:
            try:
                save_country_summary_cache(persist_country, key, ids, text)
            except Exception as e:  # noqa: BLE001
                log.warning("Не удалось сохранить кэш итогов %s: %s", persist_country, e)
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
    Кэш по sha256(имя + id новостей + тексты) на 1 час + постоянный кэш в countries;
    новые новости меняют id/состав и инвалидируют прежний кэш; без новостей LLM не вызывается."""
    items = get_recent_country_news(country_name, limit=_SUMMARY_MAX_NEWS)
    if not items:
        save_token_usage(
            model=DEEPSEEK_MODEL_FAST or DEEPSEEK_MODEL,
            input_tokens=0,
            output_tokens=0,
            cached=1,
            route="summary",
        )
        return "нет новых новостей"
    return await _summarize_news_items(
        "Страна", country_name, items, route="summary", persist_country=country_name
    )


async def summarize_faction_news(faction_name: str) -> str:
    """Краткий пересказ последних новостей группировки (кэш TTL 3600)."""
    from .db import get_recent_faction_news

    items = get_recent_faction_news(faction_name, limit=_SUMMARY_MAX_NEWS)
    return await _summarize_news_items("Группировка", faction_name, items, route="summary_faction")


MAX_EVENTS_PER_NEWS = 20


def _normalize_event_item(item: Any) -> dict[str, Any] | None:
    """Приводит одно событие от LLM/fallback к единому виду (event_type, params → поля)."""
    if not isinstance(item, dict):
        return None
    ev = dict(item)
    params = ev.get("params")
    if isinstance(params, dict):
        for key, value in params.items():
            ev.setdefault(key, value)
    etype = ev.get("event_type") or ev.get("type") or "other"
    etype = str(etype).strip().lower()
    aliases = {
        "строительство": "build", "постройка": "build", "research_event": "research",
        "investigation": "research", "исследование": "research",
        "production_event": "production", "производство": "production",
        "mobilisation": "mobilization", "мобилизация": "mobilization",
        "appointment_event": "appointment", "law_event": "law",
    }
    ev["event_type"] = aliases.get(etype, etype)
    if not ev.get("country_name"):
        for key in ("country", "state", "nation"):
            if isinstance(ev.get(key), str) and ev[key].strip():
                ev["country_name"] = ev[key]
                break
    return ev


def _normalize_events_payload(payload: Any) -> list[dict[str, Any]]:
    """Разворачивает ответ LLM в список событий: {"events":[...]}, [...] или один объект."""
    raw_items: list[Any]
    if isinstance(payload, list):
        raw_items = payload
    elif isinstance(payload, dict) and isinstance(payload.get("events"), list):
        raw_items = payload["events"]
    elif isinstance(payload, dict):
        raw_items = [payload]
    else:
        raw_items = []
    events: list[dict[str, Any]] = []
    for item in raw_items:
        ev = _normalize_event_item(item)
        if ev is not None:
            events.append(ev)
        if len(events) >= MAX_EVENTS_PER_NEWS:
            break
    if not events:
        events = [{"event_type": "other"}]
    return events


async def extract_events_from_news(text: str) -> list[dict[str, Any]]:
    """Отправляет текст новости в LLM и возвращает СПИСОК событий (мультисобытия).
    Провайдеры перебираются по очереди: DeepSeek → Groq → Cloudflare.
    При сбое всех провайдеров возвращает [{'event_type': 'other'}] — вызывающий код применит fallback."""
    global _llm_fail_count, _llm_skip_until

    if time.monotonic() < _llm_skip_until:
        return [{"event_type": "other", "_llm_error": "LLM временно недоступен (skip_until)"}]

    providers: list[tuple[str, Any]] = []
    if DEEPSEEK_API_KEY:
        providers.append(("deepseek", _llm_complete_deepseek))
    if GROQ_API_KEY:
        providers.append(("groq", _llm_complete_groq))
    if CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN:
        providers.append(("cloudflare", _llm_complete_cloudflare))
    if not providers:
        return [{"event_type": "other", "_llm_error": "нет настроенных LLM-провайдеров"}]

    try:
        prompt_text = NEWS_EXTRACTION_PROMPT.format(text=text)
    except (KeyError, IndexError, ValueError):
        # Защита от неэкранированных фигурных скобок в промпте: не роняем извлечение
        prompt_text = (
            NEWS_EXTRACTION_PROMPT.replace("{{", "{").replace("}}", "}").replace("{text}", str(text))
        )
    messages = [
        {"role": "system", "content": "Ты извлекаешь события из новостей Warlord RP. Отвечай только JSON."},
        {"role": "user", "content": prompt_text},
    ]

    errors: list[str] = []
    for name, complete in providers:
        if time.monotonic() < _provider_down_until.get(name, 0.0):
            continue
        try:
            raw = (
                await _llm_complete_with_timeout_retry(name, complete, messages, 900)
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
        # Безопасный парсинг JSON: извлекаем первый валидный объект/массив
        result = _parse_json_safe(raw)
        if (
            isinstance(result, dict)
            and result.get("event_type") == "other"
            and '"events"' not in raw
            and "event_type" not in raw
        ):
            reason = f"{name}:invalid_json"
            errors.append(reason)
            log.warning("LLM-провайдер %s вернул невалидный JSON: %s", name, raw[:160])
            continue
        _provider_down_until.pop(name, None)
        _llm_fail_count = 0
        _llm_skip_until = 0.0
        return _normalize_events_payload(result)

    _llm_record_failure(", ".join(errors) or "нет провайдеров")
    return [{"event_type": "other", "_llm_error": ", ".join(errors) or "LLM недоступен"}]


async def extract_event_from_news(text: str) -> dict[str, Any]:
    """Обратная совместимость: возвращает первое событие (dict) и полный список в поле events."""
    events = await extract_events_from_news(text)
    first = dict(events[0]) if events else {"event_type": "other"}
    first["events"] = events
    return first


def _parse_json_safe(raw: str) -> dict[str, Any]:
    """Безопасный парсинг JSON: извлекает первый валидный JSON-объект (или массив → {"events": [...]})
    из строки. Если не удаётся — возвращает {'event_type': 'other'}."""
    import json

    if not isinstance(raw, str) or not raw.strip():
        return {"event_type": "other"}

    def _wrap(obj: Any) -> dict[str, Any] | None:
        if isinstance(obj, dict):
            return obj
        if isinstance(obj, list):
            return {"events": obj}
        return None

    # Попытка 1: обычный парсинг
    try:
        obj = json.loads(raw)
        wrapped = _wrap(obj)
        if wrapped is not None:
            return wrapped
    except (json.JSONDecodeError, TypeError, ValueError):
        pass

    # Попытка 2: найти первый '{' или '[' и последнюю '}' / ']'
    starts = [(p, "}") for p in (raw.find("{"),) if p != -1]
    if raw.find("[") != -1 and (raw.find("{") == -1 or raw.find("[") < raw.find("{")):
        starts = [(raw.find("["), "]")]
    for start, close_ch in starts:
        end = raw.rfind(close_ch)
        if end != -1 and end > start:
            candidate = raw[start : end + 1]
            try:
                obj = json.loads(candidate)
                wrapped = _wrap(obj)
                if wrapped is not None:
                    return wrapped
            except (json.JSONDecodeError, TypeError, ValueError):
                pass

    # Попытка 3: raw_decode от первого '{' / '['
    for pos in sorted(p for p in (raw.find("{"), raw.find("[")) if p != -1):
        decoder = json.JSONDecoder()
        try:
            obj, _ = decoder.raw_decode(raw, pos)
            wrapped = _wrap(obj)
            if wrapped is not None:
                return wrapped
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
    "event_type": "build",
    "cost": 5000,
    "stability_bonus": 5,
    "industry_add": [],
    "research_add": [],
    "note": "fallback",
}
_build_estimate_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_BUILD_ESTIMATE_CACHE_TTL = 3600
# Block 6: лимиты ИИ-оценки сложных объектов (FAST, reasoning OFF)
_BUILD_AI_MAX_TOKENS = 1500
_BUILD_AI_TOKEN_BUDGET = 10000
_NONSTANDARD_BUILD_RE = re.compile(
    r"нефтеперерабатывающ[а-яё]*\s+(?:станц[а-яё]*|завод[а-яё]*|комплекс[а-яё]*|установк[а-яё]*)|"
    r"нефтепереработк[а-яё]*|(?<![а-яё])нпз(?![а-яё])|нефтезавод[а-яё]*|"
    r"газоперерабатывающ[а-яё]*\s+(?:станц[а-яё]*|завод[а-яё]*|комплекс[а-яё]*)|"
    r"металлургическ[а-яё]*\s+(?:завод[а-яё]*|комбинат[а-яё]*)|"
    r"химическ[а-яё]*\s+(?:завод[а-яё]*|комбинат[а-яё]*|станц[а-яё]*)|"
    r"цементн[а-яё]*\s+завод[а-яё]*|кирпичн[а-яё]*\s+завод[а-яё]*|"
    r"опреснительн[а-яё]*\s+(?:станц[а-яё]*|установк[а-яё]*)|"
    r"кругов[а-яё]*\s+оборон[а-яё]*|орбитальн[а-яё]*\s+станц[а-яё]*|"
    r"космодром[а-яё]*|(?<![а-яё])(?:аэс|гэс|тэц)(?![а-яё])",
    re.IGNORECASE,
)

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


def _load_build_rules_snippet(max_chars: int = 3500) -> str:
    """Block 6: загрузить правила (rules.txt) для промпта ИИ-оценки."""
    try:
        from pathlib import Path as _Path

        path = _Path(__file__).resolve().parent.parent / "rules.txt"
        text = path.read_text(encoding="utf-8")
        return text[:max_chars]
    except Exception:  # noqa: BLE001
        return ""


def _build_country_ai_context(country: dict[str, Any] | None) -> dict[str, Any]:
    """Block 6: данные страны для промпта (budget, population, army, stability, happiness, industry/research)."""
    if not isinstance(country, dict):
        return {}
    out: dict[str, Any] = {}
    for key in ("name", "budget", "population", "army", "stability", "happiness"):
        if country.get(key) is not None:
            out[key] = country.get(key)
    for key in ("industry_json", "research_json"):
        val = country.get(key)
        if val is not None:
            out[key] = str(val)[:1500]
    return out


def _clean_ai_add_list(value: Any, limit: int = 5) -> list[str]:
    """Block 6: нормализовать industry_add/research_add из JSON ИИ в список строк."""
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple, set)):
        return []
    items: list[str] = []
    for item in value:
        if isinstance(item, dict):
            item = item.get("name") or item.get("object") or item.get("type") or ""
        s = str(item or "").strip()
        if s:
            items.append(s[:120])
        if len(items) >= limit:
            break
    return items


def _extract_nonstandard_object_name(text: str) -> str:
    """Block 6: выделить название нестандартного объекта из текста новости."""
    m = _NONSTANDARD_BUILD_RE.search(str(text or ""))
    if not m:
        return ""
    return re.sub(r"\s+", " ", m.group(0)).strip()[:120]


async def estimate_build_cost_with_ai(
    text: str,
    default_object: str = "other",
    country: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Block 6: ИИ-оценка сложного/нестандартного объекта (FAST, reasoning OFF, ≤1500 токенов ответа,
    лимит ~10000 токенов, кэш sha256 TTL 3600, route=build_ai)."""
    import hashlib as _hashlib
    import json as _json

    model = DEEPSEEK_MODEL_FAST or DEEPSEEK_MODEL
    ai_text = str(text or "").strip()[:1000]
    country_ctx = _build_country_ai_context(country)
    ctx_json = _json.dumps(country_ctx, ensure_ascii=False, sort_keys=True, default=str)
    key_src = f"{model}:{default_object}:{ai_text}:{ctx_json}"
    key = _hashlib.sha256(key_src.encode("utf-8")).hexdigest()

    cached_entry = _build_estimate_cache.get(key)
    if cached_entry and time.time() - cached_entry[0] <= _BUILD_ESTIMATE_CACHE_TTL:
        save_token_usage(
            model=model,
            input_tokens=0,
            output_tokens=0,
            cached=1,
            route="build_ai",
        )
        result_cached = dict(cached_entry[1])
        result_cached["cached"] = True
        return result_cached

    fallback = dict(_BUILD_ESTIMATE_FALLBACK)
    fallback["object"] = default_object if default_object and default_object != "other" else "other"
    fallback["cached"] = False
    if not DEEPSEEK_API_KEY:
        _build_estimate_cache[key] = (time.time(), dict(fallback))
        save_token_usage(
            model=model, input_tokens=0, output_tokens=0, cached=0, route="build_ai"
        )
        return dict(fallback)

    rules_snippet = _load_build_rules_snippet(3500)
    # Лимит ~10000 токенов на сложный разбор: вход (правила+страна+текст) ≤ ~8500 токенов
    max_input_chars = max(1200, (_BUILD_AI_TOKEN_BUDGET - _BUILD_AI_MAX_TOKENS) * 3)
    if len(rules_snippet) + len(ctx_json) + len(ai_text) > max_input_chars:
        rules_snippet = rules_snippet[:2000]
        max_country = max(400, max_input_chars - len(rules_snippet) - len(ai_text) - 200)
        if len(ctx_json) > max_country:
            ctx_json = ctx_json[:max_country]
        still_over = len(rules_snippet) + len(ctx_json) + len(ai_text) - max_input_chars
        if still_over > 0:
            ai_text = ai_text[: max(200, len(ai_text) - still_over)]

    system_prompt = (
        "Ты — экономист игры Warlord RP. Оцени сложный/нестандартный объект или ситуацию по правилам. "
        "Верни ТОЛЬКО JSON без пояснений: "
        '{"event_type":"build","cost":N,"stability_bonus":X,'
        '"industry_add":["..."],"research_add":["..."],"note":"..."}. '
        "cost — целое число от 3000 до 50000. stability_bonus — от 0 до 10 (%). "
        "industry_add — список объектов/предприятий для industry_json (может быть пустым). "
        "research_add — список технологий/исследований для research_json (может быть пустым). "
        "Если оценить невозможно — верни cost 5000 и stability_bonus 5."
    )
    user_prompt = (
        "ПРАВИЛА ИГРЫ (rules.txt):\n"
        + (rules_snippet or "—")
        + "\n\nДАННЫЕ СТРАНЫ (JSON):\n"
        + (ctx_json or "{}")
        + f"\n\nТИП СОБЫТИЯ: {default_object}\nТЕКСТ НОВОСТИ:\n{ai_text}"
    )
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    result: dict[str, Any] | None = None
    usage: dict[str, Any] = {}
    try:
        raw, usage = await deepseek_chat_completion(
            messages=messages,
            model=model,
            max_tokens=_BUILD_AI_MAX_TOKENS,
            timeout=_LLM_TIMEOUT_SECONDS,
            reasoning=False,
        )
        parsed = _parse_json_safe(raw)
        if not isinstance(parsed, dict) or "cost" not in parsed:
            raise ValueError("невалидный JSON оценки: нет поля cost")
        if "event_type" in parsed and len(parsed) == 1:
            raise ValueError("невалидный JSON оценки")
        cost_raw = parsed.get("cost")
        bonus_raw = parsed.get("stability_bonus", 5)
        try:
            cost_val = int(float(str(cost_raw).replace(",", ".").replace(" ", "")))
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
            "event_type": str(parsed.get("event_type") or "build").strip().lower()[:40] or "build",
            "cost": cost_val,
            "stability_bonus": int(bonus_val) if float(bonus_val).is_integer() else bonus_val,
            "industry_add": _clean_ai_add_list(parsed.get("industry_add")),
            "research_add": _clean_ai_add_list(parsed.get("research_add")),
            "note": str(parsed.get("note") or "")[:200],
        }
    except Exception as e:  # noqa: BLE001
        log.warning("Оценка build через ИИ не удалась (%s) — fallback cost=5000, stability_bonus=5", e)
        result = dict(fallback)

    in_tokens = int(usage.get("prompt_tokens") or max(1, (len(system_prompt) + len(user_prompt)) // 3))
    out_tokens = int(usage.get("completion_tokens") or max(1, len(str(result)) // 3))
    if in_tokens + out_tokens > _BUILD_AI_TOKEN_BUDGET:
        log.warning(
            "Оценка build через ИИ: расход %d токенов превысил лимит ~%d",
            in_tokens + out_tokens, _BUILD_AI_TOKEN_BUDGET,
        )
    save_token_usage(
        model=model,
        input_tokens=in_tokens,
        output_tokens=out_tokens,
        cached=0,
        route="build_ai",
    )
    _build_estimate_cache[key] = (time.time(), dict(result))
    result["cached"] = False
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
            try:
                from core.faction_recruit import detect_recruit_type

                recruit_type = detect_recruit_type(text_lower)
            except Exception:  # noqa: BLE001
                recruit_type = "volunteers"
            return {
                "event_type": "faction_recruit",
                "faction_name": faction_name,
                "count": count,
                "recruit_type": recruit_type,
                "summary": stripped[:300],
            }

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
            try:
                from core.faction_recruit import detect_recruit_type

                recruit_type = detect_recruit_type(text_lower)
            except Exception:  # noqa: BLE001
                recruit_type = "volunteers"
            return {
                "event_type": "faction_recruit",
                "faction_name": detected_faction,
                "count": count,
                "recruit_type": recruit_type,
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


def extract_events_fallback(text: str, countries: list[dict] | None = None) -> list[dict[str, Any]]:
    """Эвристическое извлечение НЕСКОЛЬКИХ событий из одного большого поста
    (стройки, исследования, производство, мобилизация, дипломатия, назначения/законы)."""
    import re

    raw = str(text or "")
    lower = raw.lower()
    if not raw.strip():
        return []
    events: list[dict[str, Any]] = []
    seen_keys: set[tuple] = set()

    found_countries = _find_countries_in_text(raw, countries)
    c1 = found_countries[0] if found_countries else None
    c2 = found_countries[1] if len(found_countries) > 1 else None

    build_verb_re = re.compile(
        r"постро|строит|возвед|сооруж|основан|создан|запущ|открыт|введ[её]н|реконструир|расшир"
    )

    def _sentence_at(pos: int) -> str:
        left = max(raw.rfind("\n", 0, pos), raw.rfind(".", 0, pos)) + 1
        rights = [x for x in (raw.find("\n", pos), raw.find(".", pos)) if x != -1]
        right = min(rights) if rights else len(raw)
        return raw[left:right].strip()[:300]

    def _cost_near(pos: int, span: int = 110) -> int | None:
        cost_re = re.compile(
            r"(?:за|по|стоимост[а-яё]*|стоит|бюджет[а-яё]*)[^\d\n]{0,15}"
            r"(\d{1,3}(?:[ \u00a0]\d{3})+|\d{4,7})",
            re.I,
        )

        def _find_after(seg: str) -> int | None:
            m = cost_re.search(seg)
            if m:
                val = _parse_cost_number(m.group(1))
                if val:
                    return val
            return None

        # Сначала ищем сумму сразу после объекта (за/по), затем рядом
        after = raw[pos: min(len(raw), pos + 90)]
        val = _find_after(after)
        if val:
            return val
        seg = raw[max(0, pos - span): min(len(raw), pos + span)]
        val = _find_after(seg)
        if val:
            return val
        for m in re.finditer(r"(?<!\d)(\d{1,3}(?:[ \u00a0]\d{3})+|\d{4,6})(?!\d)", seg):
            val = _parse_cost_number(m.group(1))
            if val and 1000 <= val <= 100000:
                return val
        return None

    def _has_build_verb(pos: int) -> bool:
        seg = lower[max(0, pos - 130): pos + 150]
        return bool(build_verb_re.search(seg))

    def _name_after(pos: int) -> str:
        seg = raw[pos: pos + 90].lstrip(" \t:—-–\"'«»")
        seg = re.sub(
            r"^(?:имени|под\s+названием|названный|новый|нового|новые)\s+",
            "",
            seg,
            flags=re.I,
        )
        m = re.match(
            r"([A-ZА-ЯЁ][A-Za-zА-Яа-яЁ0-9&.\-]*"
            r"(?:\s+(?:&\s+)?[A-Za-zА-Яа-яЁ][A-Za-zА-Яа-яЁ0-9&.\-]*){0,3})",
            seg,
        )
        return m.group(1).strip()[:80] if m else ""

    def _add_build(obj: str, name: str, count: int, cost: int | None, pos: int) -> None:
        count = max(1, min(20, int(count or 1)))
        unit = BUILD_PRICES.get(obj)
        price = cost
        if unit:
            if price is None or (count > 1 and price <= unit):
                price = unit * count
        elif price is None:
            price = None
        key = ("build", obj, _normalize_country_name(name or obj),
               cost if cost is not None else -1, count)
        if key in seen_keys:
            return
        # Одинаковый объект без имени/суммы не дублируем
        simple_key = ("build", obj, "" if not name else _normalize_country_name(name))
        if not name and simple_key in seen_keys:
            return
        seen_keys.add(key)
        seen_keys.add(simple_key)
        events.append({
            "event_type": "build",
            "object": obj,
            "object_name": name or obj,
            "cost": price,
            "count": count,
            "country_name": c1,
            "summary": _sentence_at(pos) or f"Постройка: {name or obj}",
        })

    # --- Военные заводы (отдельно от обычных заводов) ---
    for m in re.finditer(
        r"(?:военн[а-яё]*|оружейн[а-яё]*|оборонн[а-яё]*)\s+завод[а-яё]*",
        lower,
    ):
        if not _has_build_verb(m.start()):
            continue
        name = _name_after(m.end())
        _add_build("military_factory", name or "военный завод", 1, _cost_near(m.start()), m.start())

    # --- Обычные фабрики/заводы ---
    for m in re.finditer(r"(?:фабрик[а-яё]*|завод[а-яё]*)", lower):
        before = lower[max(0, m.start() - 25): m.start()]
        if re.search(r"(?:военн|оружейн|оборонн)[а-яё]*\s+$", before):
            continue
        if not _has_build_verb(m.start()):
            continue
        name = _name_after(m.end())
        _add_build("factory", name or "завод", 1, _cost_near(m.start()), m.start())

    # --- Соц. объекты и прочие здания ---
    social_patterns = (
        ("school", r"(\d{1,2})?\s*школ[а-яё]*"),
        ("kindergarten", r"(\d{1,2})?\s*(?:детск[а-яё]*\s+сад[а-яё]*|детсад[а-яё]*)"),
        ("hospital", r"(\d{1,2})?\s*(?:больниц[а-яё]*|госпитал[а-яё]*|клиник[а-яё]*|медцентр[а-яё]*)"),
        ("port", r"(\d{1,2})?\s*(?<![а-яё])порт[а-яё]*"),
        ("stadium", r"(\d{1,2})?\s*(?:стадион[а-яё]*|спорткомплекс[а-яё]*)"),
    )
    for obj, pat in social_patterns:
        for m in re.finditer(pat, lower):
            if not _has_build_verb(m.start()):
                continue
            count = int(m.group(1)) if m.group(1) else 1
            _add_build(obj, obj, count, _cost_near(m.start()), m.start())

    # --- НП (город/ПГТ/посёлок/село/деревня) ---
    for obj, pat in _SETTLEMENT_BUILD_PATTERNS:
        for m in re.finditer(pat, lower):
            if not _has_build_verb(m.start()):
                continue
            count_m = re.search(r"(\d{1,2})\s*$", lower[max(0, m.start() - 12): m.start()])
            count = int(count_m.group(1)) if count_m else 1
            _add_build(obj, obj, count, _cost_near(m.start()), m.start())

    # --- Нестандартный объект (НПЗ, стадион, круговая оборона и т.п.) ---
    # Явное строительство есть, известный объект не распознан → build object=other;
    # стоимость и бонус стабильности оценит ИИ (estimate_build_cost_with_ai).
    if not any(ev.get("event_type") == "build" for ev in events):
        generic_m = re.search(
            r"(постро(?:ен[а-яё]*|ил[а-яё]*|ить)?|строит(?:ся|ельств[а-яё]*)?|возвед[а-яё]*|сооруж[а-яё]*|реконструир[а-яё]*)"
            r"\s+(?:нов(?:ый|ую|ое|ые|ого|ой|ым|ом)\s+)?"
            r"([а-яёa-z][а-яёa-z0-9\-]+(?:\s+[а-яёa-z0-9\-]+){0,2})",
            lower,
        )
        if generic_m:
            stop = {
                "в", "во", "на", "с", "со", "для", "по", "и", "а", "но", "что", "это",
                "свой", "свою", "своей", "свое", "свои", "страна", "государство",
            }
            non_physical = (
                "государствен", "политическ", "экономическ", "социальн", "административн",
                "центральн", "орган", "аппарат", "систем", "программ", "отношен", "компан",
                "министерств", "совет", "вооружен", "реформ", "кампани", "выбор",
            )
            words = [w.strip(".,;:!?()\"'«»") for w in generic_m.group(2).split()]
            words = [w for w in words if w and w not in stop]
            if words and not any(w.startswith(non_physical) for w in words):
                obj_name = " ".join(words[:3])[:80]
                key = ("build", "other", _normalize_country_name(obj_name))
                if key not in seen_keys:
                    seen_keys.add(key)
                    pos = generic_m.start()
                    events.append({
                        "event_type": "build",
                        "object": "other",
                        "object_name": obj_name,
                        "cost": _cost_near(pos),
                        "count": 1,
                        "country_name": c1,
                        "summary": _sentence_at(pos) or raw[:300],
                    })

    # --- Исследования ---
    research_added = 0
    for m in re.finditer(
        r"(?:исследован[а-яё]*|разработ[а-яё]*|НИОКР|изуча[а-яё]*|осваива[а-яё]*)([^.\n]{0,260})",
        raw,
        re.I,
    ):
        tail = m.group(1)
        paren = re.search(r"\(([^)]{3,300})\)", tail)
        chunk = paren.group(1) if paren else tail
        if ":" in chunk:
            chunk = chunk.split(":", 1)[1]
        elif "—" in chunk:
            chunk = chunk.split("—", 1)[1]
        for part in re.split(r"[,;/\n]+|\s+и\s+", chunk):
            name = part.strip(" .:—–-\"'«»")
            name = re.sub(
                r"^(?:исследован[а-яё]*|разработ[а-яё]*|проект[а-яё]*|по|на|тему|новые|новых)\s+",
                "",
                name,
                flags=re.I,
            ).strip(" .:—–-\"'«»")
            if not (2 <= len(name) <= 80):
                continue
            low_name = name.lower()
            if low_name.startswith(("что", "которые", "в ", "с ", "и ", "на ")) and len(name.split()) > 4:
                continue
            key = ("research", _normalize_country_name(name))
            if key in seen_keys:
                continue
            seen_keys.add(key)
            events.append({
                "event_type": "research",
                "name": name,
                "country_name": c1,
                "summary": _sentence_at(m.start()) or f"Исследование: {name}",
            })
            research_added += 1
            if research_added >= 10:
                break
        if research_added >= 10:
            break

    # --- Производство ---
    if re.search(r"производ|произвед|произведен|производств|выпуск|выпущ|изготов|собран", lower):
        prod_added = 0
        prod_seen: set[str] = set()

        def _add_production(name: str, count: int, pos: int) -> None:
            nonlocal prod_added
            name = name.strip(" .:—–-\"'«»")
            if not (1 <= len(name) <= 80):
                return
            low_name = _normalize_country_name(name)
            if not low_name or low_name in prod_seen:
                return
            if re.fullmatch(r"(?:и|на|в|с|по|за|шт|единиц|единицы|техник[а-яё]*)", low_name):
                return
            prod_seen.add(low_name)
            seen_keys.add(("production", low_name))
            events.append({
                "event_type": "production",
                "name": name,
                "count": max(1, min(100000, int(count or 1))),
                "country_name": c1,
                "summary": _sentence_at(pos) or f"Производство: {name}",
            })
            prod_added += 1

        # Модели вида «50 LMTV-1», «30 LVV-61», «45 UVS-61»
        for m in re.finditer(
            r"(?<!\d)(\d{1,5})\s*([A-Z][A-Za-z0-9]*(?:[-–][A-Za-z0-9]+)+|[A-Z]{2,}[A-Za-z0-9\-]*)",
            raw,
        ):
            _add_production(m.group(2), int(m.group(1)), m.start())

        # Списки после «производство/выпуск/изготовлено: ...»
        for m in re.finditer(
            r"(?:производ[а-яё]*|произвед[а-яё]*|выпуск|выпущ[а-яё]*|изготов[а-яё]*|собран[а-яё]*)"
            r"\s*(?:\(([^)]{2,300})\)|:\s*([^\n.]{2,300}))",
            raw,
            re.I,
        ):
            chunk = m.group(1) or m.group(2) or ""
            for part in re.split(r"[,;]+|\s+и\s+", chunk):
                part = part.strip()
                if not part:
                    continue
                pm = re.match(r"(\d{1,5})?\s*([A-Za-zА-Яа-яЁ][A-Za-zА-Яа-яЁ0-9][\w\-/ ]{0,50})", part)
                if pm:
                    nm = pm.group(2).strip(" /-")
                    for sub in re.split(r"/", nm):
                        if sub.strip():
                            _add_production(sub.strip(), int(pm.group(1)) if pm.group(1) else 1, m.start())
                if prod_added >= 15:
                    break
            if prod_added >= 15:
                break

    # --- Мобилизация ---
    mob_patterns = (
        r"(?:мобилиз[а-яё]*|призыв[а-яё]*|набор[а-яё]*|мобилизован[а-яё]*|пополн[а-яё]*|призван[а-яё]*)"
        r"[^.\n]{0,90}?(\d{1,5})\s*(?:солдат|бойц[а-яё]*|человек|новобранц[а-яё]*)",
        r"(?<!\d)(\d{1,5})\s*(?:солдат|бойц[а-яё]*|новобранц[а-яё]*)"
        r"[^.\n]{0,60}?(?:мобилиз|призыв|набор|арми|войск|пополн|отправ)",
        r"(\d{1,5})\s*(?:солдат|бойц[а-яё]*)[^.\n]{0,40}?(?:мобилиз|призыв|набор|арми|пополн)",
    )
    for pat in mob_patterns:
        m = re.search(pat, lower)
        if m:
            count = int(m.group(1))
            if count > 0 and ("mobilization",) not in seen_keys:
                seen_keys.add(("mobilization",))
                events.append({
                    "event_type": "mobilization",
                    "count": count,
                    "country_name": c1,
                    "summary": _sentence_at(m.start()) or f"Мобилизация {count} солдат",
                })
            break

    # --- Дипломатия ---
    if re.search(r"дипломат|союз|договор|соглашен|переговор", lower):
        dm = re.search(r"(?:дипломат|союз|договор|соглашен|переговор)[^.\n]{0,200}", raw, re.I)
        if dm:
            key = ("diplomacy", _normalize_country_name((c2 or "") + (c1 or "")))
            if key not in seen_keys:
                seen_keys.add(key)
                events.append({
                    "event_type": "diplomacy",
                    "country_name": c1,
                    "target_country": c2,
                    "summary": _sentence_at(dm.start()) or raw[:300],
                })

    # --- Назначения/законы/прочие действия (note) ---
    note_re = re.compile(
        r"назнач|отставк|закон|указ|постановлен|реформ|флаг|гимн|радио|министр|парламент|декрет",
        re.I,
    )
    note_added = 0
    for sent in re.split(r"(?<=[.!?])\s+|\n+", raw):
        sent = sent.strip()
        if len(sent) < 10 or len(sent) > 500:
            continue
        if not note_re.search(sent):
            continue
        key = ("note", _normalize_country_name(sent[:120]))
        if key in seen_keys:
            continue
        seen_keys.add(key)
        events.append({
            "event_type": "note",
            "country_name": c1,
            "summary": sent[:300],
        })
        note_added += 1
        if note_added >= 6:
            break

    if events:
        return events[:MAX_EVENTS_PER_NEWS]

    single = extract_event_fallback(raw, countries)
    if single.get("event_type") not in (None, "", "other"):
        return [single]
    return []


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
    # Block 3: не создавать мусорные группировки (МВД/ФСБ/ФСО/полиция/министерства,
    # «МВО»/«ЧВК»/«ОПГ» без названия и т.п.)
    try:
        from .topics import _is_garbage_faction

        if _is_garbage_faction(name):
            log.info("Пропущено автосоздание мусорной группировки: '%s'", name)
            return None
    except Exception:  # noqa: BLE001
        pass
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
        if event_type == "faction_recruit":
            # Блок 3: набор без населения, жёсткие +1 (листовки/агитация) и
            # +2 (призыв/добровольцы), кулдаун 24ч на тип и лимит +3/сутки.
            # Число из LLM/текста не используется для расчёта — формула в Python.
            try:
                from core.faction_recruit import detect_recruit_type, recruit_faction

                recruit_text = " ".join([
                    str(event.get("recruit_type") or ""),
                    str(event.get("summary") or ""),
                    str(event.get("description") or ""),
                    summary,
                ])
                rtype = detect_recruit_type(recruit_text, event)
                result = recruit_faction(
                    int(fid),
                    resolved_name,
                    rtype,
                    source="news_event",
                )
                if result.get("ok"):
                    changed = True
                    log.info(
                        "Группировка %s: набор %s +%s → %s",
                        resolved_name, rtype, result.get("delta"), result.get("new_strength"),
                    )
                else:
                    # Понятная причина отказа (кулдаун/дневной лимит) — в changes_log
                    save_change_log(
                        country_name=None,
                        content=(
                            f"[faction_recruit] {resolved_name}: набор отклонён "
                            f"({result.get('type_label')}): {result.get('message')} "
                            f"(reason=faction_recruit_{result.get('reason')})"
                        ),
                        event_type="faction_recruit",
                        field="strength",
                        old_value=int(row.get("strength") or 0),
                        new_value=int(row.get("strength") or 0),
                        reason=f"faction_recruit_{result.get('reason')}",
                    )
            except Exception as e:  # noqa: BLE001
                log.warning("faction_recruit %s: ошибка применения: %s", resolved_name, e)
        elif event_type == "faction_production":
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
            if not changed:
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
    # Block 6: сложные/нестандартные объекты (НПЗ, нефтеперерабатывающая станция,
    # круговая оборона, АЭС и т.п.) — всегда через ИИ-оценку, а не прайс «factory»
    if _NONSTANDARD_BUILD_RE.search(f"{raw} {text or ''}".lower()):
        return "other"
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
            "AND field = 'stability' AND reason IN ('build', 'build_ai') AND created_at >= ? LIMIT 1",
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
    if obj == "other":
        nonstd_name = _extract_nonstandard_object_name(summary or obj_name)
        if nonstd_name:
            obj_name = nonstd_name
    try:
        count = int(float(event.get("count") or 1))
    except (TypeError, ValueError):
        count = 1
    count = max(1, min(20, count))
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
    estimate: dict[str, Any] = {}
    if obj in BUILD_PRICES:
        unit_price = BUILD_PRICES[obj]
        if cost is None:
            # Сначала сумма из текста (например «школа + больница 10 000»), затем прайс
            extracted_cost = _extract_build_cost(summary)
            if extracted_cost and (count == 1 or extracted_cost > unit_price):
                cost = extracted_cost
            else:
                cost = unit_price * count
        elif count > 1 and cost <= unit_price:
            # Передана цена за единицу — пересчитываем в общую стоимость
            cost = unit_price * count
        if stability_bonus is None:
            stability_bonus = 5 * count if obj in ("hospital", "school", "kindergarten") else 0
    else:
        # Block 6: нестандартный объект (стадион, круговая оборона и т.п.) — оценка ИИ
        estimate = await estimate_build_cost_with_ai(
            summary or obj_name or str(event.get("object") or ""),
            default_object=obj,
            country=country,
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
    build_reason = "build_ai" if estimate_used else "build"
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
    bonus_int = max(0, min(50, bonus_int))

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
            f"object_name={obj_name}, summary={summary[:200]}, reason={build_reason})"
        ),
        event_type="build",
        field="budget",
        old_value=old_budget,
        new_value=new_budget,
        reason=build_reason,
    )
    log.info(
        "Build %s: %s за %s (%s; бюджет %s → %s)",
        country_name, obj_name, cost_int, build_reason, old_budget, new_budget,
    )

    # --- Эффекты по типу объекта ---
    counter_fields: dict[str, str] = {
        "factory": "num_factories",
        "military_factory": "num_military_factories",
        "port": "num_ports",
        "school": "num_schools",
        "kindergarten": "num_schools",
    }
    # Мультисобытия: каждый build-объект приходит отдельным событием со своим count
    effect_objects: list[str] = [obj]
    counters_done: set[str] = set()
    for effect_obj in effect_objects:
        counter_field = counter_fields.get(effect_obj)
        if not counter_field or counter_field in counters_done:
            continue
        counters_done.add(counter_field)
        old_count = int(float(country.get(counter_field) or 0))
        new_count = old_count + count
        if await _apply_country_field_direct(cid, counter_field, new_count, allow=(counter_field,)):
            bonus_note = ""
            if counter_field == "num_schools":
                bonus_note = f", income_bonus=+{min(15, 5 * new_count)}% (max 15%)"
            save_change_log(
                country_name=country_name,
                content=(
                    f"{counter_field}: {old_count} → {new_count} "
                    f"(object={effect_obj}, reason={build_reason}{bonus_note})"
                ),
                event_type="build",
                field=counter_field,
                old_value=old_count,
                new_value=new_count,
                reason=build_reason,
            )

    # НП: вместимость растёт только при постройке НП (+90 ПГТ, +120 город, +70 посёлок, +50 село, +30 деревня)
    if obj in SETTLEMENT_BUILD_CAPACITY:
        cap_delta = SETTLEMENT_BUILD_CAPACITY[obj] * count
        try:
            # Block 4: вместимость = сумма НП по settlements_json (пусто → старт 380)
            from core.population import country_capacity as _country_capacity
            old_capacity = int(_country_capacity(country) or 380)
        except Exception:  # noqa: BLE001
            old_capacity = int(float(country.get("population_capacity") or 0) or 0) or 380
        new_capacity = old_capacity + cap_delta
        if await _apply_country_field_direct(cid, "population_capacity", new_capacity, allow=("population_capacity",)):
            save_change_log(
                country_name=country_name,
                content=(
                    f"population_capacity: {old_capacity} → {new_capacity} "
                    f"(+{cap_delta}, object={obj}, object_name={obj_name}, reason=capacity_change)"
                ),
                event_type="capacity_change",
                field="population_capacity",
                old_value=old_capacity,
                new_value=new_capacity,
                reason="capacity_change",
            )

    # +5% стабильности (или оценка ИИ) для больницы/школы/детсада/стадиона/иного объекта
    if bonus_int > 0 and (estimate_used or obj in ("hospital", "school", "kindergarten", "stadium", "other")):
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
                        f"reason={build_reason})"
                    ),
                    event_type="build",
                    field="stability",
                    old_value=old_stab,
                    new_value=new_stab,
                    reason=build_reason,
                )

    # --- industry_json / settlements_json (если колонки есть в БД) ---
    if obj in ("factory", "military_factory", "port") or estimate_used:
        json_column = "industry_json"
    else:
        json_column = "settlements_json"
    item_record = {
        "type": SETTLEMENT_BUILD_TYPES.get(obj, obj),
        "name": obj_name,
        "count": count,
        "cost": cost_int,
        "stability_bonus": bonus_int,
        "estimated": estimate_used,
        "estimate_note": str(estimate.get("note") or "")[:200] if estimate_used else "",
        "summary": summary[:200],
        "built_at": _now_iso(),
    }
    if _append_country_json_object(cid, json_column, item_record):
        save_change_log(
            country_name=country_name,
            content=f"{json_column}: добавлен объект {obj_name} ({obj}, reason={build_reason})",
            event_type="build",
            field=json_column,
            old_value=None,
            new_value=obj_name,
            reason=build_reason,
        )
    # Block 6: применение industry_add / research_add из ИИ-оценки (reason=build_ai)
    if estimate_used:
        for add_field, add_items in (
            ("industry_json", estimate.get("industry_add") or []),
            ("research_json", estimate.get("research_add") or []),
        ):
            for add_name in add_items:
                add_name = str(add_name or "").strip()[:120]
                if not add_name:
                    continue
                add_record = {
                    "name": add_name,
                    "source": "build_ai",
                    "object": obj_name,
                    "summary": summary[:200],
                    "built_at": _now_iso(),
                }
                if _append_country_json_object(cid, add_field, add_record):
                    save_change_log(
                        country_name=country_name,
                        content=(
                            f"{add_field}: добавлен элемент {add_name} "
                            f"(object={obj_name}, reason=build_ai)"
                        ),
                        event_type="build",
                        field=add_field,
                        old_value=None,
                        new_value=add_name,
                        reason="build_ai",
                    )
    return True


def _resolve_event_country(event: dict[str, Any], summary: str = "") -> str | None:
    """Единое определение страны события: поле события → алиас → упоминание в тексте."""
    for key in ("country_name", "country", "target_country", "target"):
        value = event.get(key)
        if isinstance(value, str) and value.strip():
            found = _find_country_by_name_or_alias(value) or value.strip()
            if found:
                return found
    found_list = _find_countries_in_text(summary)
    if found_list:
        return found_list[0]
    return None


async def _apply_research_event(event: dict[str, Any]) -> bool:
    """Block 3: исследование/НИОКР → research_json (статус «в процессе») + changes_log reason=research."""
    summary = str(event.get("summary") or event.get("description") or "").strip()
    name = str(
        event.get("name") or event.get("project") or event.get("object_name") or ""
    ).strip()
    if not name:
        m = re.search(r"(?:исследован[а-яё]*|разработ[а-яё]*|НИОКР)\s*[:\-—]?\s*([^.\n]{2,80})", summary, re.I)
        name = (m.group(1).strip() if m else summary[:80]) or "Исследование"
    country_name = _resolve_event_country(event, summary)
    if not country_name:
        save_change_log(
            country_name=None,
            content=f"[research] Страна не указана: {name}",
            event_type="research_rejected",
            field="research_json",
            reason="research_no_country",
        )
        return False
    country = get_country_by_name(country_name)
    if not country:
        log.warning("Research: страна '%s' не найдена", country_name)
        save_change_log(
            country_name=country_name,
            content=f"[research] Страна '{country_name}' не найдена: {name}",
            event_type="research_rejected",
            field="research_json",
            reason="research_country_not_found",
        )
        return False

    cid = int(country["id"])
    try:
        from core.research_publish import research_topic_url
        topic_url = research_topic_url()
    except Exception:  # noqa: BLE001
        topic_url = "https://t.me/c/2446986804/238416"
    item = {
        "type": "research",
        "name": name[:160],
        "status": "в процессе",
        "started_at": _now_iso(),
        "summary": summary[:200],
        "research_topic_url": topic_url,
    }
    added = _append_country_json_object(cid, "research_json", item)
    save_change_log(
        country_name=country_name,
        content=(
            f"[research] {name}: статус «в процессе»"
            + (", добавлено в research_json" if added else "")
            + f", summary={summary[:200]}, reason=research, research_topic_url={topic_url}"
        ),
        event_type="research",
        field="research_json",
        old_value=None,
        new_value=f"{name} (в процессе)",
        reason="research",
    )
    # tech_stock — целочисленный показатель; исследование в процессе фиксируем без начисления
    try:
        tech_old = int(float(safe_get(country, "tech_stock", 0) or 0))
    except (TypeError, ValueError):
        tech_old = 0
    save_change_log(
        country_name=country_name,
        content=f"tech_stock={tech_old} (исследование «{name}» в процессе, reason=research)",
        event_type="research",
        field="tech_stock",
        old_value=tech_old,
        new_value=tech_old,
        reason="research",
    )
    log.info("Research %s: %s (в процессе)", country_name, name)
    return True


async def _apply_production_event(event: dict[str, Any]) -> bool:
    """Block 3: производство техники/снаряжения → реестр industry_json, reason=production."""
    summary = str(event.get("summary") or event.get("description") or "").strip()
    name = str(
        event.get("name") or event.get("object_name") or event.get("item") or ""
    ).strip()
    if not name:
        m = re.search(
            r"(?:производ[а-яё]*|выпуск|выпущ[а-яё]*|изготов[а-яё]*|собран[а-яё]*)\s*[:\-—]?\s*([^.\n]{2,80})",
            summary,
            re.I,
        )
        name = (m.group(1).strip() if m else summary[:80]) or "Продукция"
    try:
        count = int(float(event.get("count") or 1))
    except (TypeError, ValueError):
        count = 1
    count = max(1, min(100000, count))
    country_name = _resolve_event_country(event, summary)
    if not country_name:
        save_change_log(
            country_name=None,
            content=f"[production] Страна не указана: {name} x{count}",
            event_type="production_rejected",
            field="industry_json",
            reason="production_no_country",
        )
        return False
    country = get_country_by_name(country_name)
    if not country:
        log.warning("Production: страна '%s' не найдена", country_name)
        save_change_log(
            country_name=country_name,
            content=f"[production] Страна '{country_name}' не найдена: {name}",
            event_type="production_rejected",
            field="industry_json",
            reason="production_country_not_found",
        )
        return False

    cid = int(country["id"])
    item = {
        "type": "production",
        "name": name[:160],
        "count": count,
        "status": "произведено",
        "produced_at": _now_iso(),
        "summary": summary[:200],
    }
    added = _append_country_json_object(cid, "industry_json", item)
    save_change_log(
        country_name=country_name,
        content=(
            f"[production] {name} x{count}: добавлено в реестр industry_json "
            f"({item['status']}, summary={summary[:200]}, reason=production)"
        ),
        event_type="production",
        field="industry_json",
        old_value=None,
        new_value=f"{name} x{count}",
        reason="production",
    )
    if not added:
        save_change_log(
            country_name=country_name,
            content=f"[production] industry_json недоступен, запись сохранена только в changes_log: {name} x{count}",
            event_type="production",
            field="production_registry",
            new_value=f"{name} x{count}",
            reason="production",
        )
    log.info("Production %s: %s x%s", country_name, name, count)
    return True


async def _apply_mobilization_event(event: dict[str, Any]) -> bool:
    """Block 3: мобилизация N = min(request, population*percent_mob, population-soldiers-1)."""
    from core.population import apply_mobilization

    summary = str(event.get("summary") or event.get("description") or "").strip()
    request_raw = event.get("count") or event.get("amount") or event.get("soldiers")
    try:
        request = int(float(str(request_raw).replace(" ", ""))) if request_raw not in (None, "") else 0
    except (TypeError, ValueError):
        request = 0
    if request <= 0:
        m = re.search(r"(\d{1,6})\s*(?:солдат|бойц[а-яё]*|человек|новобранц[а-яё]*)", summary, re.I)
        request = int(m.group(1)) if m else 0
    if request <= 0:
        return False
    country_name = _resolve_event_country(event, summary)
    if not country_name:
        save_change_log(
            country_name=None,
            content=f"[mobilization] Страна не указана: {request} солдат",
            event_type="mobilization_rejected",
            field="army_infantry",
            reason="mobilization_no_country",
        )
        return False
    country = get_country_by_name(country_name)
    if not country:
        log.warning("Mobilization: страна '%s' не найдена", country_name)
        save_change_log(
            country_name=country_name,
            content=f"[mobilization] Страна '{country_name}' не найдена",
            event_type="mobilization_rejected",
            field="army_infantry",
            reason="mobilization_country_not_found",
        )
        return False

    population = _int_field(country, "population", 0)
    soldiers = _int_field(country, "army_infantry", 0)
    support_war = float(safe_get(country, "war_support", 50) or 0)
    support_gov = float(safe_get(country, "happiness", 50) or 0)
    data = {
        "population": population,
        "soldiers": soldiers,
        "army_infantry": soldiers,
    }
    data = apply_mobilization(data, request, support_war, support_gov)
    new_population = int(data.get("population", population) or 0)
    new_army = int(data.get("army_infantry", data.get("soldiers", soldiers)) or 0)
    n = max(0, new_army - soldiers)
    if n <= 0:
        save_change_log(
            country_name=country_name,
            content=(
                f"[mobilization] Мобилизация {request} солдат не выполнена: лимит/население "
                f"(population={population}, soldiers={soldiers}, "
                f"war_support={support_war}, support_gov={support_gov}, reason=mobilization)"
            ),
            event_type="mobilization",
            field="army_infantry",
            old_value=soldiers,
            new_value=soldiers,
            reason="mobilization",
        )
        return False

    cid = int(country["id"])
    await _apply_country_field_direct(cid, "population", new_population, allow=("population",))
    await _apply_country_field_direct(cid, "army_infantry", new_army, allow=("army_infantry",))
    save_change_log(
        country_name=country_name,
        content=(
            f"Мобилизация: запрошено {request}, призвано {n} "
            f"(population: {population} → {new_population}; army_infantry: {soldiers} → {new_army}, "
            f"reason=mobilization, summary={summary[:200]})"
        ),
        event_type="mobilization",
        field="army_infantry",
        old_value=soldiers,
        new_value=new_army,
        reason="mobilization",
    )
    save_change_log(
        country_name=country_name,
        content=f"population: {population} → {new_population} (мобилизация {n}, reason=mobilization)",
        event_type="mobilization",
        field="population",
        old_value=population,
        new_value=new_population,
        reason="mobilization",
    )
    log.info("Mobilization %s: запрошено %s, призвано %s", country_name, request, n)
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
    resolved_name = country_name
    try:
        alias_resolved = _find_country_by_name_or_alias(country_name)
        if alias_resolved:
            resolved_name = alias_resolved
    except Exception:  # noqa: BLE001
        pass
    country = get_country_by_name(resolved_name)
    if not country:
        country = get_country_by_name(country_name)
    if not country:
        return False
    country_name = resolved_name if get_country_by_name(resolved_name) else country_name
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
    elif event_type == "research":
        updated = await _apply_research_event(event)
        if updated and publish_card and bot:
            cname = _resolve_event_country(event, str(event.get("summary") or ""))
            if cname:
                await _publish_country_card_update(bot, cname)
        return updated
    elif event_type == "production":
        updated = await _apply_production_event(event)
        if updated and publish_card and bot:
            cname = _resolve_event_country(event, str(event.get("summary") or ""))
            if cname:
                await _publish_country_card_update(bot, cname)
        return updated
    elif event_type == "mobilization":
        updated = await _apply_mobilization_event(event)
        if updated and publish_card and bot:
            cname = _resolve_event_country(event, str(event.get("summary") or ""))
            if cname:
                await _publish_country_card_update(bot, cname)
        return updated
    elif event_type == "diplomacy":
        updated = await _apply_diplomacy_event(event)
        if updated and publish_card and bot:
            for key in ("country_name", "target_country"):
                raw_name = event.get(key)
                if isinstance(raw_name, str) and raw_name.strip():
                    resolved = _find_country_by_name_or_alias(raw_name) or raw_name.strip()
                    await _publish_country_card_update(bot, resolved)
        return updated
    elif event_type in ("trade", "faction_action", "note", "appointment", "law"):
        await _apply_note_event(event)
        return False
    else:
        log.debug("Событие пропущено (type=%s): %s", event_type, event)
        return False


# ---------------------------------------------------------------------------
# Пакетная обработка pending_news (вызывается из планировщика)
# ---------------------------------------------------------------------------

KNOWN_NEWS_EVENT_TYPES = {
    "faction_recruit", "faction_production", "faction_action", "faction_budget",
    "build", "country_event", "diplomacy", "trade", "research",
    "production", "mobilization", "appointment", "law", "note", "other",
}


def _event_dedup_marker(message_id: int | None, event_index: int) -> str:
    return f"[event_applied] message_id={int(message_id)} event_index={int(event_index)}"


def _is_event_already_applied(message_id: int | None, event_index: int) -> bool:
    """Долговременный дедуп: событие (message_id + индекс события) уже применялось.
    Сначала по колонкам message_id/event_index, затем по content-маркеру (legacy)."""
    if message_id is None:
        return False
    from .db import _connect

    conn = _connect()
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(changes_log)").fetchall()}
        if {"message_id", "event_index"}.issubset(cols):
            row = conn.execute(
                "SELECT 1 FROM changes_log WHERE message_id = ? AND event_index = ? LIMIT 1",
                (int(message_id), int(event_index)),
            ).fetchone()
        else:
            marker = f"%{_event_dedup_marker(message_id, event_index)}%"
            row = conn.execute(
                "SELECT 1 FROM changes_log WHERE content LIKE ? LIMIT 1", (marker,)
            ).fetchone()
        return row is not None
    finally:
        conn.close()


def _record_event_applied(
    country_name: str | None,
    message_id: int | None,
    event_index: int,
    event_type: str,
) -> None:
    if message_id is None:
        return
    marker = _event_dedup_marker(message_id, event_index)
    save_change_log(
        country_name=None,
        content=f"{marker} type={event_type}",
        event_type="event_applied",
        field="event",
        reason="dedup",
        message_id=message_id,
        event_index=event_index,
    )


def _record_news_checked(message_id: int | None, thread_id: int | None) -> None:
    """Служебная отметка, что новость проверена (чтобы повторная кнопка не брала её снова)."""
    if message_id is None:
        return
    save_change_log(
        country_name=None,
        content=f"[news_checked] message_id={int(message_id)} thread_id={int(thread_id or 0)}",
        event_type="news_checked",
        field="news",
        reason="dedup",
        message_id=message_id,
    )


def _has_news_log_marker(message_id: int | None) -> bool:
    """Есть ли в changes_log подтверждение РЕАЛЬНОГО применения события новости
    (event_applied) или явная классификация other_processed.
    Служебные отметки news_checked / news_skipped подтверждением НЕ считаются."""
    if message_id is None:
        return False
    from .db import _connect

    conn = _connect()
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(changes_log)").fetchall()}
        if "message_id" in cols:
            row = conn.execute(
                """SELECT 1 FROM changes_log
                   WHERE message_id = ?
                     AND (event_type = 'event_applied'
                          OR (event_type = 'other' AND reason = 'other_processed')
                          OR (event_type = 'news_skipped' AND reason = 'untrusted_source'
                              AND COALESCE(content, '') NOT LIKE '%sender_id=None sender_chat_id=None%'))
                   LIMIT 1""",
                (int(message_id),),
            ).fetchone()
        else:
            row = conn.execute(
                """SELECT 1 FROM changes_log
                   WHERE content LIKE ?
                     AND (event_type = 'event_applied' OR reason = 'other_processed')
                   LIMIT 1""",
                (f"%message_id={int(message_id)} %",),
            ).fetchone()
        return row is not None
    finally:
        conn.close()


NEWS_DB_AUDIT_PROMPT = """Ты — аудитор проекта Warlord RP. По БД определи, была ли новость уже применена к стране (использована и введена в стату/показатели), или её ещё нужно применить.

Новость:
{text}

Страна из БД: {country_name}

Текущие показатели страны из БД:
{country_stats}

Последние записи changes_log по стране:
{changes}
{markers}
Правила:
- already_applied = true только если события этой новости УЖЕ отражены в БД: бюджет списан, объект есть в industry_json/settlements_json/research_json, армия/население/стабильность уже изменены, производство/мобилизация/дипломатия/назначение/закон уже есть в changes_log.
- Не считай новость применённой только потому, что она лежит в pending_news или есть служебная отметка о проверке.
- Если в показателях/журнале нет следов события — already_applied = false.
- Если новость без события (фото/шаблон/приветствие) — already_applied = false (её обработает извлечение как other).
- reason — кратко, что именно найдено или чего не хватает.

Верни ТОЛЬКО JSON без markdown:
{{"already_applied": true, "reason": "кратко"}} или {{"already_applied": false, "reason": "кратко"}}"""


def _news_audit_context(country_name: str | None, message_id: int | None = None) -> tuple[str, str, str]:
    """Собирает из БД показатели страны и последние changes_log для AI-сверки новости."""
    from .db import _connect

    if not country_name:
        return "не определена", "нет данных", ""
    country_name = _find_country_by_name_or_alias(str(country_name)) or str(country_name)
    country = get_country_by_name(country_name) or {}
    fields = (
        "budget", "population", "army_infantry", "stability", "happiness",
        "war_support", "num_factories", "num_military_factories", "num_schools",
        "num_ports", "tech_stock",
    )
    stats: dict[str, Any] = {}
    for f in fields:
        if country:
            stats[f] = safe_get(country, f)
    for col in ("research_json", "industry_json", "settlements_json"):
        raw = safe_get(country, col) if country else None
        if not raw:
            continue
        try:
            data = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError):
            data = []
        names: list[Any] = []
        if isinstance(data, dict):
            data = data.get("objects") or data.get("items") or []
        if isinstance(data, list):
            for item in data[-30:]:
                if isinstance(item, dict):
                    names.append({
                        "type": item.get("type") or item.get("object"),
                        "name": item.get("name") or item.get("object_name"),
                        "count": item.get("count"),
                        "status": item.get("status"),
                        "cost": item.get("cost"),
                    })
                else:
                    names.append(str(item)[:120])
        stats[col] = names[-30:]
    stats_text = json.dumps(stats, ensure_ascii=False)[:3500]

    changes: list[str] = []
    markers: list[str] = []
    conn = _connect()
    try:
        rows = conn.execute(
            """SELECT content, event_type, field, reason, created_at
               FROM changes_log WHERE country_name = ?
               ORDER BY id DESC LIMIT 35""",
            (country_name,),
        ).fetchall()
        for r in rows:
            content = str(r["content"] or "")[:220]
            changes.append(
                f"{r['created_at']} [{r['event_type']}/{r['field'] or '-'}/{r['reason'] or '-'}] {content}"
            )
        if message_id is not None:
            mrows = conn.execute(
                """SELECT content FROM changes_log
                   WHERE content LIKE ? ORDER BY id DESC LIMIT 15""",
                (f"%message_id={int(message_id)} %",),
            ).fetchall()
            markers = [str(r["content"] or "")[:220] for r in mrows]
    finally:
        conn.close()
    changes_text = "\n".join(changes)[-4000:] if changes else "записей нет"
    markers_text = ""
    if markers:
        markers_text = "\nСлужебные отметки по этой новости:\n" + "\n".join(markers)
    return country_name, stats_text, changes_text + markers_text


async def verify_news_applied_with_ai(
    text: str,
    country_name: str | list[str] | tuple[str, ...] | None,
    message_id: int | None = None,
) -> dict[str, Any] | None:
    """Block 4: AI сверяет новость с текущим состоянием БД (показатели + changes_log).
    country_name может быть строкой или списком упомянутых стран.
    Возвращает {'already_applied': bool, 'reason': str} или None, если все LLM недоступны."""
    global _llm_fail_count, _llm_skip_until

    if time.monotonic() < _llm_skip_until:
        return None
    providers: list[tuple[str, Any]] = []
    if DEEPSEEK_API_KEY:
        providers.append(("deepseek", _llm_complete_deepseek))
    if GROQ_API_KEY:
        providers.append(("groq", _llm_complete_groq))
    if CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN:
        providers.append(("cloudflare", _llm_complete_cloudflare))
    if not providers:
        return None

    names: list[str] = []
    if isinstance(country_name, (list, tuple, set)):
        names = [str(x) for x in country_name if str(x or "").strip()][:3]
    elif country_name and str(country_name).strip():
        names = [str(country_name).strip()]
    if names:
        ctx_parts = [_news_audit_context(n, message_id) for n in names]
        resolved_name = ", ".join(dict.fromkeys(p[0] for p in ctx_parts))
        stats_text = " || ".join(p[1] for p in ctx_parts)[:5000]
        changes_text = "\n".join(dict.fromkeys(p[2] for p in ctx_parts))[-5000:]
    else:
        resolved_name, stats_text, changes_text = _news_audit_context(None, message_id)
    prompt = NEWS_DB_AUDIT_PROMPT.format(
        text=str(text or "")[:2500],
        country_name=resolved_name,
        country_stats=stats_text,
        changes=changes_text,
    )
    messages = [
        {"role": "system", "content": "Ты сверяешь новости Warlord RP с БД. Отвечай только JSON."},
        {"role": "user", "content": prompt},
    ]
    errors: list[str] = []
    for name, complete in providers:
        if time.monotonic() < _provider_down_until.get(name, 0.0):
            continue
        try:
            raw = (
                await _llm_complete_with_timeout_retry(name, complete, messages, 250)
            ).strip()
        except (TimeoutError, asyncio.TimeoutError, aiohttp.ClientError) as e:
            _provider_down_until[name] = time.monotonic() + _PROVIDER_RETRY_SECONDS
            errors.append(f"{name}:{type(e).__name__}")
            continue
        except Exception as e:  # noqa: BLE001
            _provider_down_until[name] = time.monotonic() + _PROVIDER_RETRY_SECONDS
            errors.append(f"{name}:{e}")
            continue
        if raw.startswith("```json"):
            raw = raw[7:]
        if raw.startswith("```"):
            raw = raw[3:]
        if raw.endswith("```"):
            raw = raw[:-3]
        raw = raw.strip()
        parsed = _parse_json_safe(raw)
        _provider_down_until.pop(name, None)
        _llm_fail_count = 0
        _llm_skip_until = 0.0
        if not isinstance(parsed, dict) or "already_applied" not in parsed:
            return {"already_applied": False, "reason": "AI не распознал ответ проверки"}
        raw_flag = parsed.get("already_applied")
        if isinstance(raw_flag, str):
            flag = raw_flag.strip().lower() in ("true", "1", "yes", "да", "applied", "применено")
        else:
            flag = bool(raw_flag)
        return {"already_applied": flag, "reason": str(parsed.get("reason") or "")[:300]}

    _llm_record_failure(", ".join(errors) or "нет провайдеров")
    return None


def reset_unconfirmed_news(thread_id: int) -> int:
    """Сбросить processed=1 в processed=0 для новостей темы после WIPE_DATE,
    по которым нет подтверждения реального применения (event_applied/other_processed)
    или валидного untrusted_source. Возвращает число сброшенных.
    Нужно, чтобы планировщик подхватывал «зависшие» processed=1 без записи."""
    from .db import _connect

    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, message_id, created_at FROM pending_news WHERE thread_id = ? AND processed = 1",
            (int(thread_id),),
        ).fetchall()
        wipe = str(WIPE_DATE or "")[:10]
        reset_ids: list[int] = []
        for r in rows:
            d = dict(r)
            created = str(d.get("created_at") or "")[:10]
            if wipe and created and created < wipe:
                continue
            mid = d.get("message_id")
            if mid is None or not _has_news_log_marker(int(mid)):
                reset_ids.append(int(d["id"]))
        if reset_ids:
            for start in range(0, len(reset_ids), 500):
                chunk = reset_ids[start:start + 500]
                placeholders = ",".join("?" for _ in chunk)
                conn.execute(
                    f"UPDATE pending_news SET processed = 0 WHERE id IN ({placeholders})",
                    chunk,
                )
            conn.commit()
        return len(reset_ids)
    finally:
        conn.close()


def get_news_for_full_check(thread_id: int, limit: int = 0) -> list[dict[str, Any]]:
    """ВСЕ новости темы с даты вайпа независимо от processed/времени (limit<=0 — без ограничения).
    Сообщения до WIPE_DATE пропускаются (processed=1).
    processed=1 без подтверждения реального применения сбрасывается в processed=0."""
    from .db import _connect

    conn = _connect()
    try:
        cur = conn.execute(
            "SELECT * FROM pending_news WHERE thread_id = ? ORDER BY id ASC",
            (int(thread_id),),
        )
        result: list[dict[str, Any]] = []
        wipe = str(WIPE_DATE or "")[:10]
        reset_ids: list[int] = []
        for r in cur.fetchall():
            d = dict(r)
            created = str(d.get("created_at") or "")[:10]
            if wipe and created and created < wipe:
                if not d.get("processed"):
                    conn.execute("UPDATE pending_news SET processed = 1 WHERE id = ?", (int(d["id"]),))
                continue
            mid = d.get("message_id")
            if d.get("processed") == 1 and (mid is None or not _has_news_log_marker(int(mid))):
                reset_ids.append(int(d["id"]))
                d["processed"] = 0
            result.append(d)
            if limit and limit > 0 and len(result) >= limit:
                break
        if reset_ids:
            placeholders = ",".join("?" for _ in reset_ids)
            conn.execute(
                f"UPDATE pending_news SET processed = 0 WHERE id IN ({placeholders})",
                reset_ids,
            )
        conn.commit()
        return result
    finally:
        conn.close()


def _event_signature(event: dict[str, Any]) -> tuple:
    etype = str(event.get("event_type") or "").strip().lower()
    if etype == "build":
        return (etype, str(event.get("object") or "").lower(),
                _normalize_country_name(str(event.get("object_name") or "")))
    if etype in ("research", "production"):
        return (etype, _normalize_country_name(str(event.get("name") or "")))
    if etype == "mobilization":
        return (etype, str(event.get("count") or ""))
    if etype == "diplomacy":
        return (etype, _normalize_country_name(str(event.get("country_name") or "")),
                _normalize_country_name(str(event.get("target_country") or "")))
    return (etype, _normalize_country_name(str(event.get("summary") or ""))[:80])


async def process_pending_news(
    bot: Bot,
    batch_size: int = 10,
    thread_id: int | None = None,
    stats: dict[str, Any] | None = None,
    exclude_ids: set[int] | list[int] | None = None,
) -> tuple[int, int]:
    """Обрабатывает до batch_size необработанных новостей.
    Каждая новость может содержать МНОГО событий: применяются ВСЕ с дедупом
    (message_id + индекс события). Если thread_id задан — только эта тема.
    exclude_ids — id, которые временно пропустить (например, новости с ошибкой в этом же прогоне).
    Возвращает (число обработанных новостей, число стран с обновлением)."""
    news_list = get_pending_news(limit=batch_size, thread_id=thread_id, exclude_ids=exclude_ids)
    if not news_list:
        if stats is not None:
            stats.update({
                "processed": 0, "checked": 0, "events_applied": 0, "applied": 0,
                "updated_countries": 0, "skipped": 0, "other_skipped": 0,
                "errors": 0, "error_ids": [],
            })
        return 0, 0

    # Без активных стран невозможно определить страну события — не помечаем новости
    # обработанными, чтобы не потерять их после импорта анкет/исправления DATABASE_PATH.
    from .db import get_active_countries

    active_countries = get_active_countries()
    if not active_countries:
        log.warning(
            "В БД нет активных стран — обработка новостей отложена "
            "(pending_news не помечены; проверьте DATABASE_PATH и обработку анкет)"
        )
        if stats is not None:
            stats.update({
                "processed": 0, "checked": 0, "events_applied": 0, "applied": 0,
                "updated_countries": 0, "skipped": 0, "other_skipped": 0,
                "errors": 0, "error_ids": [],
            })
        return 0, 0

    processed = 0
    checked = 0
    events_applied = 0
    skipped_events = 0
    updated_countries = 0
    other_skipped = 0
    untrusted_skipped = 0
    pre_wipe_skipped = 0
    deferred = 0
    errors = 0
    error_ids: list[int] = []
    changed_country_names: set[str] = set()
    changed_faction_names: set[str] = set()
    seen_message_keys: set[tuple] = set()
    seen_event_keys: set[tuple] = set()
    try:
        from .db import get_active_factions
        active_factions = get_active_factions()
    except Exception:  # noqa: BLE001
        active_factions = []
    for news in news_list:
        news_id = news["id"]
        checked += 1
        text = str(news.get("content") or "")
        message_id = news.get("message_id")
        created_at = str(news.get("created_at") or "")
        wipe = str(WIPE_DATE or "")[:10]
        if wipe and created_at[:10] and created_at[:10] < wipe:
            # Сообщения до даты вайпа не валидны — пропускаем
            mark_news_processed(news_id)
            pre_wipe_skipped += 1
            processed += 1
            continue
        sender_id = safe_get(news, "sender_id")
        sender_chat_id = safe_get(news, "sender_chat_id")
        sender_chat_username = safe_get(news, "sender_chat_username")
        if is_untrusted_news_source(sender_id, sender_chat_id, sender_chat_username):
            log.warning(
                "Новость id=%s пропущена: недоверенный источник "
                "(sender_id=%s, sender_chat_id=%s, username=%s)",
                news_id,
                sender_id,
                sender_chat_id,
                sender_chat_username,
            )
            mark_news_processed(news_id)
            if message_id is not None and not _has_news_log_marker(int(message_id)):
                save_change_log(
                    country_name=None,
                    content=(
                        f"[untrusted_source] message_id={int(message_id)} "
                        f"thread_id={int(news.get('thread_id') or 0)} "
                        f"sender_id={sender_id} sender_chat_id={sender_chat_id} "
                        f"sender_chat_username={sender_chat_username}"
                    ),
                    event_type="news_skipped",
                    field="news",
                    reason="untrusted_source",
                    message_id=message_id,
                )
            untrusted_skipped += 1
            processed += 1
            continue
        msg_key = (news.get("chat_id"), news.get("thread_id"), message_id)
        if message_id is not None:
            if msg_key in seen_message_keys:
                mark_news_processed(news_id)
                processed += 1
                continue
            seen_message_keys.add(msg_key)
        try:
            raw_events = await extract_events_from_news(text)
            if not isinstance(raw_events, list):
                raw_events = [raw_events] if isinstance(raw_events, dict) else []
            events: list[dict[str, Any]] = []
            llm_error: str | None = None
            for item in raw_events:
                if isinstance(item, dict) and item.get("_llm_error"):
                    llm_error = str(item.get("_llm_error"))
                ev = _normalize_event_item(item)
                if ev is None:
                    continue
                etype = str(ev.get("event_type") or "").strip().lower()
                ev["event_type"] = etype if etype in KNOWN_NEWS_EVENT_TYPES else "other"
                events.append(ev)
            if llm_error:
                # Block 5: временная недоступность LLM — не ошибка БД (retry без error_log)
                raise _LLMTransientError(f"LLM extraction error: {llm_error}")
            if not events:
                events = [{"event_type": "other"}]
            if len(events) > MAX_EVENTS_PER_NEWS:
                events = events[:MAX_EVENTS_PER_NEWS]

            all_other = all(ev.get("event_type") == "other" for ev in events)
            has_build = any(ev.get("event_type") == "build" for ev in events)
            need_fallback = all_other or (not has_build and _is_build_news(text))
            if need_fallback:
                fallback_events = extract_events_fallback(text, active_countries)
                if fallback_events:
                    if all_other:
                        events = fallback_events
                    else:
                        existing_sigs = {_event_signature(ev) for ev in events}
                        for fe in fallback_events:
                            sig = _event_signature(fe)
                            if sig not in existing_sigs:
                                events.append(fe)
                                existing_sigs.add(sig)
                        events = events[:MAX_EVENTS_PER_NEWS]

            # Пост без события (фото/шаблон/приветствие) — тихо пропускаем
            if all(ev.get("event_type") == "other" for ev in events):
                log.debug("Пост без события (type=other): %s", text[:100])
                if message_id is not None:
                    save_change_log(
                        country_name=None,
                        content=(
                            f"[other_processed] message_id={int(message_id)} "
                            f"thread_id={int(news.get('thread_id') or 0)}"
                        ),
                        event_type="other",
                        reason="other_processed",
                        message_id=message_id,
                    )
                mark_news_processed(news_id)
                other_skipped += 1
                processed += 1
                continue

            build_events_count = sum(1 for ev in events if ev.get("event_type") == "build")
            text_countries_cache: list[str] | None = None
            news_recorded = False
            news_failed = False

            for event_index, event in enumerate(events):
                event_type = str(event.get("event_type") or "").strip().lower()
                if event_type not in KNOWN_NEWS_EVENT_TYPES or event_type == "other":
                    continue
                summary = str(event.get("summary") or event.get("description") or "").strip()

                # Дедуп: message_id + индекс события (в памяти и в changes_log)
                if message_id is not None:
                    ev_key = (message_id, event_index)
                    if ev_key in seen_event_keys or _is_event_already_applied(message_id, event_index):
                        skipped_events += 1
                        log.info("Событие уже применено (message_id=%s, index=%s) — пропуск", message_id, event_index)
                        continue
                    seen_event_keys.add(ev_key)

                # Build: если LLM не указал сумму/объект — берём из полного текста новости
                if event_type == "build":
                    if event.get("cost") in (None, "") and build_events_count == 1:
                        text_cost = _extract_build_cost(text)
                        if text_cost:
                            event["cost"] = text_cost
                    if not event.get("object") or str(event.get("object")).strip().lower() in ("", "other"):
                        detected_obj = _detect_build_object(text)
                        if detected_obj:
                            event["object"] = detected_obj

                # Страна: проверяем/подставляем для всех событий
                if event_type == "country_event":
                    cname = event.get("country_name")
                    if cname:
                        found = _find_country_by_name_or_alias(str(cname))
                        if found:
                            event["country_name"] = found
                        else:
                            await _notify_admin_unknown_country(bot, str(cname))
                            skipped_events += 1
                            continue
                elif event_type in (
                    "diplomacy", "trade", "production", "research", "mobilization",
                    "build", "faction_action", "note", "appointment", "law",
                ):
                    if not event.get("country_name"):
                        news_country = safe_get(news, "country_name")
                        if news_country:
                            event["country_name"] = news_country
                        else:
                            if text_countries_cache is None:
                                text_countries_cache = _find_countries_in_text(text)
                            if text_countries_cache:
                                event["country_name"] = text_countries_cache[0]
                    if event.get("country_name"):
                        found = _find_country_by_name_or_alias(str(event.get("country_name")))
                        if found:
                            event["country_name"] = found
                    if event_type == "diplomacy":
                        target = event.get("target_country")
                        if target:
                            tf = _find_country_by_name_or_alias(str(target))
                            if tf:
                                event["target_country"] = tf
                        else:
                            if text_countries_cache is None:
                                text_countries_cache = _find_countries_in_text(text)
                            for found_name in text_countries_cache or []:
                                if found_name != event.get("country_name"):
                                    event["target_country"] = found_name
                                    break

                applied = await apply_extracted_event(event, bot)
                is_explicit = event_type in (
                    "note", "appointment", "law", "trade", "faction_action",
                    "faction_recruit", "faction_production", "faction_budget",
                ) or event_type in FACTION_EVENT_TYPES
                if not applied and not is_explicit and _event_country_missing(event):
                    # Block 5: страна события отсутствует в БД — не ошибка, тихо пропускаем
                    log.warning(
                        "Событие %s пропущено: страна '%s' отсутствует в БД",
                        event_type, event.get("country_name"),
                    )
                    _record_event_applied(
                        str(event.get("country_name") or "") or None,
                        message_id,
                        event_index,
                        f"{event_type}_skipped_missing_country",
                    )
                    news_recorded = True
                    skipped_events += 1
                    continue
                if not applied and not is_explicit:
                    # Событие с типом, отличным от other/note, но не применено —
                    # новость остаётся непроцессированной (processed=0), ошибка в error_log
                    log.error(
                        "Событие не применено (type=%s, event=%s): %s",
                        event_type, event, str(text)[:120],
                    )
                    log_error(
                        "news_apply_event",
                        f"message_id={message_id} event_index={event_index} type={event_type} "
                        f"не применено: {str(event)[:300]} | news={str(text)[:200]}",
                    )
                    news_failed = True
                    continue
                marker_country = event.get("country_name")
                if not marker_country:
                    marker_country = _resolve_event_country(event, summary)
                _record_event_applied(
                    str(marker_country) if marker_country else None,
                    message_id,
                    event_index,
                    event_type,
                )
                if applied or is_explicit:
                    events_applied += 1
                    news_recorded = True
                if applied:
                    updated_countries += 1
                    for key in ("country_name", "target_country"):
                        value = event.get(key)
                        if isinstance(value, str) and value.strip():
                            resolved = _find_country_by_name_or_alias(value) or value.strip()
                            changed_country_names.add(resolved)
                    if event_type == "diplomacy":
                        for found_name in _find_countries_in_text(str(event.get("summary") or "")):
                            changed_country_names.add(found_name)

            if news_failed:
                # Любое не применённое событие (type != other) — новость processed=0
                try:
                    set_news_processed(news_id, 0)
                except Exception:  # noqa: BLE001
                    pass
                errors += 1
                error_ids.append(int(news_id))
                continue

            any_real_event = any(ev.get("event_type") != "other" for ev in events)
            has_result_marker = False
            if message_id is not None:
                has_result_marker = _has_news_log_marker(int(message_id))
            if message_id is None or news_recorded or not any_real_event or has_result_marker:
                # Новость обработана: есть применённые события, явный note/other,
                # события уже применены ранее (дедуп) или все other
                mark_news_processed(news_id)
                processed += 1
            else:
                try:
                    set_news_processed(news_id, 0)
                except Exception:  # noqa: BLE001
                    pass
                log.error(
                    "Новость id=%s не применена: события %s",
                    news_id, [ev.get("event_type") for ev in events],
                )
                log_error(
                    "news_not_applied",
                    f"news_id={news_id} message_id={message_id}: ни одно событие не применено "
                    f"(types={[ev.get('event_type') for ev in events]})",
                )
                errors += 1
                error_ids.append(int(news_id))
            # Карточка группировки обновляется при событиях (сразу в apply_extracted_event)
            # и при новых новостях с упоминанием группировки (в конце пачки).
            if not any(ev.get("event_type") in FACTION_EVENT_TYPES for ev in events):
                for f in active_factions:
                    fname = str(safe_get(f, "name") or "")
                    if fname and _faction_mentioned_in_text(text, fname):
                        changed_faction_names.add(fname)
        except _LLMTransientError as e:
            # Block 5: LLM временно недоступен/таймаут — оставляем processed=0 для повтора,
            # но не засоряем error_log (только warning в файл лога)
            log.warning("Новость id=%s отложена (LLM временно недоступен): %s", news_id, e)
            try:
                set_news_processed(news_id, 0)
            except Exception:  # noqa: BLE001
                pass
            deferred += 1
            continue
        except Exception as e:
            log.exception("Ошибка обработки новости id=%s: %s", news_id, e)
            # Block 5: ошибка LLM/apply_event → error_log + processed=0 (не теряем новость)
            try:
                set_news_processed(news_id, 0)
            except Exception:  # noqa: BLE001
                pass
            log_error(
                "news_processing",
                f"news_id={news_id} message_id={message_id}: {type(e).__name__}: {e}",
            )
            errors += 1
            error_ids.append(int(news_id))

    # Обновляем карточки затронутых стран (по одному разу на страну за пачку)
    if bot and changed_country_names:
        for country_name in sorted(changed_country_names):
            await _publish_country_card_update(bot, country_name)
    if bot and changed_faction_names:
        for faction_name in sorted(changed_faction_names):
            await _publish_faction_card_update(bot, faction_name)

    updated_countries = len(changed_country_names)
    log.info(
        "Обработано новостей: %d (проверено %d), применено событий: %d, обновлено стран: %d, "
        "пропущено других: %d, событий-дублей: %d, ошибок: %d",
        processed, checked, events_applied, updated_countries,
        other_skipped, skipped_events, errors,
    )
    if stats is not None:
        stats.update({
            "processed": processed,
            "checked": checked,
            "events_applied": events_applied,
            "applied": events_applied,
            "updated_countries": updated_countries,
            "skipped": skipped_events,
            "other_skipped": other_skipped,
            "untrusted_skipped": untrusted_skipped,
            "pre_wipe_skipped": pre_wipe_skipped,
            "deferred": deferred,
            "errors": errors,
            "error_ids": error_ids,
            "changed_country_names": sorted(changed_country_names),
        })
    return processed, updated_countries


def _mark_news_already_applied(
    news_id: int,
    message_id: int | None,
    thread_id: int | None,
    country_name: str | None,
    reason: str | None,
) -> None:
    """Новость по сверке ИИ уже отражена в БД: помечаем processed=1 и пишем маркер
    с message_id, чтобы повторная проверка не брала её снова и не дублировала события."""
    mark_news_processed(news_id)
    if message_id is None:
        return
    marker = (
        f"[news_checked] message_id={int(message_id)} thread_id={int(thread_id or 0)} "
        f"already_applied=true reason={str(reason or '')[:200]}"
    )
    save_change_log(
        country_name=country_name,
        content=marker,
        event_type="news_checked",
        field="news",
        reason="already_applied",
        message_id=message_id,
    )


async def check_all_news(
    bot: Bot,
    thread_id: int | None = None,
    limit: int = 0,
    batch_size: int = 10,
    progress_cb=None,
) -> dict[str, Any]:
    """Block 4: проверяет ВСЕ неприменённые новости темы (65881).

    Для КАЖДОЙ новости ИИ сверяет её с БД (показатели страны + industry/research/
    settlements + changes_log): использована ли новость и введена ли она в стату.
    - ИИ ответил already_applied=true → новость не применяем повторно, помечаем
      processed=1 и пишем маркер с message_id (повторное нажатие её не возьмёт).
    - ИИ ответил false / ИИ недоступен → применяем мультисобытия через
      process_pending_news (дедуп message_id + индекс события).
    Возвращает статистику: checked, total, audited, ai_verified, already_applied,
    events_applied, updated_countries, skipped, changed_country_names."""
    from .db import _connect
    from .config import NEWS_TOPIC_ID as _DEFAULT_NEWS_TOPIC_ID

    tid = int(thread_id or _DEFAULT_NEWS_TOPIC_ID or 65881)
    stats: dict[str, Any] = {
        "checked": 0,
        "total": 0,
        "audited": 0,
        "ai_verified": 0,
        "already_applied": 0,
        "applied": 0,
        "events_applied": 0,
        "updated_countries": 0,
        "skipped": 0,
        "other_skipped": 0,
        "deferred": 0,
        "llm_error": None,
        "errors": 0,
        "changed_country_names": [],
        "error_ids": [],
    }
    rows = get_news_for_full_check(tid, limit=limit)
    if not rows:
        return stats
    stats["total"] = len(rows)
    ids = [int(r["id"]) for r in rows]

    # Проверка доступности LLM до сброса processed: если провайдеры не настроены
    # или активна пауза после сбоев — не крутим новости вхолостую.
    if not (
        DEEPSEEK_API_KEY
        or GROQ_API_KEY
        or (CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN)
    ):
        stats["deferred"] = stats["total"]
        stats["llm_error"] = "LLM-провайдеры не настроены (нет API-ключей)"
        log.warning("Проверка всех новостей: %s", stats["llm_error"])
        return stats
    if time.monotonic() < _llm_skip_until:
        wait_left = max(1, int(_llm_skip_until - time.monotonic()))
        stats["deferred"] = stats["total"]
        stats["llm_error"] = f"LLM на паузе после сбоев, повторите через ~{wait_left} с"
        log.warning("Проверка всех новостей: %s", stats["llm_error"])
        return stats

    # Block 2: кнопка берёт ВСЕ новости темы (после WIPE_DATE) независимо от processed/времени.
    # Сбрасываем processed=0, чтобы process_pending_news переобработал их;
    # уже применённые события отсеются дедупом changes_log(message_id + event_index).
    conn = _connect()
    try:
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            placeholders = ",".join("?" for _ in chunk)
            conn.execute(
                f"UPDATE pending_news SET processed = 0 WHERE id IN ({placeholders})",
                chunk,
            )
        conn.commit()
    finally:
        conn.close()

    async def _notify() -> None:
        if progress_cb is None:
            return
        try:
            await progress_cb(dict(stats))
        except Exception:  # noqa: BLE001
            pass

    # Этап 1: применяем ВСЕ новости темы (мультисобытия + дедуп по факту применения)
    exclude_ids: set[int] = set()
    changed_names: set[str] = set()
    max_iterations = max(10, len(ids) * 2 + 10)
    for _ in range(max_iterations):
        batch_stats: dict[str, Any] = {}
        try:
            processed, _updated = await process_pending_news(
                bot,
                batch_size=max(1, batch_size),
                thread_id=tid,
                stats=batch_stats,
                exclude_ids=exclude_ids,
            )
        except Exception as e:  # noqa: BLE001
            log.exception("Проверка всех новостей: ошибка батча: %s", e)
            log_error("check_all_news", f"ошибка батча: {type(e).__name__}: {e}")
            stats["errors"] += 1
            break
        batch_errors = int(batch_stats.get("errors", 0) or 0)
        batch_deferred = int(batch_stats.get("deferred", 0) or 0)
        stats["checked"] += int(batch_stats.get("checked", processed) or 0)
        stats["applied"] += int(batch_stats.get("events_applied", 0) or 0)
        stats["events_applied"] += int(batch_stats.get("events_applied", 0) or 0)
        stats["skipped"] += int(batch_stats.get("skipped", 0) or 0)
        stats["other_skipped"] += int(batch_stats.get("other_skipped", 0) or 0)
        stats["deferred"] += batch_deferred
        stats["errors"] += batch_errors
        err_ids = [int(x) for x in (batch_stats.get("error_ids") or [])]
        for eid in err_ids:
            exclude_ids.add(eid)
        if err_ids:
            stats["error_ids"] = sorted(exclude_ids)
        changed_names.update(batch_stats.get("changed_country_names") or [])
        stats["updated_countries"] = len(changed_names)
        stats["changed_country_names"] = sorted(changed_names)
        await _notify()
        if batch_deferred > 0:
            # LLM временно недоступен/таймаут — остальные новости не крутим,
            # сообщаем их как отложенные (processed=0, будут взяты при повторе)
            stats["llm_error"] = stats.get("llm_error") or "LLM временно недоступен (таймаут/пауза)"
            stats["deferred"] += max(0, stats["total"] - stats["checked"])
            break
        if processed == 0 and batch_errors == 0:
            break
        if processed == 0 and batch_errors > 0 and not err_ids:
            break

    log.info(
        "Проверка всех новостей завершена: проверено %d из %d, применено событий %d, "
        "обновлено стран %d, пропущено other %d, отложено %d, ошибок %d",
        stats["checked"], stats["total"], stats["events_applied"],
        stats["updated_countries"], stats["other_skipped"], stats["deferred"], stats["errors"],
    )
    return stats
