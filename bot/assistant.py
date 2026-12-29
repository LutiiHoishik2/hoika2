"""
bot/assistant.py
AI-ассистент WARLORD RP — отвечает только по правилам (rules.txt) и фактам из БД SQLite.
Команда /ai <вопрос>, упоминание @obsautonewsbot, реплай на сообщение бота.
"""
from __future__ import annotations

import html
import logging
import re
import aiosqlite
import aiohttp
import asyncio
from pathlib import Path
from typing import Optional, Any

from aiogram import Router, F, Bot
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.types import Message, CallbackQuery
from aiogram.enums import ParseMode

from .config import (
    ADMIN_ID,
    DEEPSEEK_API_KEY,
    DEEPSEEK_BASE_URL,
    DEEPSEEK_MODEL,
    DEEPSEEK_MODEL_FAST,
    DATABASE_PATH,
)
from .db import save_security_log
from .security import is_jailbreak, is_offtopic

log = logging.getLogger("warlord.assistant")

router = Router(name="warlord_assistant")

# Путь к файлу правил (в корне проекта)
RULES_PATH = Path(__file__).resolve().parent.parent / "rules.txt"

CANCEL_SUFFIX = "\n\n<i>Чтобы выйти, нажмите /cancel</i>"


class AskStates(StatesGroup):
    waiting_question = State()


# ----------------------------------------------------------------------
# БАЗА ДАННЫХ — только факты (один экземпляр на модуль)
# ----------------------------------------------------------------------

class AssistantDB:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self._conn: Optional[aiosqlite.Connection] = None
        self._lock = asyncio.Lock()

    async def _get_conn(self) -> aiosqlite.Connection:
        async with self._lock:
            if self._conn is None:
                self._conn = await aiosqlite.connect(self.db_path)
                self._conn.row_factory = aiosqlite.Row
                await self._conn.execute("PRAGMA journal_mode=WAL")
            return self._conn

    async def close(self) -> None:
        async with self._lock:
            if self._conn is not None:
                await self._conn.close()
                self._conn = None

    async def get_country_by_name(self, name: str) -> Optional[dict[str, Any]]:
        conn = await self._get_conn()
        async with conn.execute(
            "SELECT * FROM countries WHERE name = ?", (name,)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def get_country_news(self, country_name: str, limit: int = 5) -> list[dict[str, Any]]:
        conn = await self._get_conn()
        async with conn.execute(
            """
            SELECT * FROM pending_news
            WHERE country_name = ? OR content LIKE ?
            ORDER BY id DESC LIMIT 40
            """,
            (country_name, f"%{country_name}%"),
        ) as cur:
            rows = await cur.fetchall()
        try:
            from .news import _country_news_subject_match
        except Exception:  # noqa: BLE001
            _country_news_subject_match = None
        result: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            if item.get("country_name") == country_name:
                result.append(item)
            elif _country_news_subject_match:
                if _country_news_subject_match(str(item.get("content") or ""), country_name):
                    result.append(item)
            else:
                result.append(item)
            if len(result) >= limit:
                break
        return result

    async def get_faction_news(self, faction_name: str, limit: int = 5) -> list[dict[str, Any]]:
        conn = await self._get_conn()
        async with conn.execute(
            "SELECT * FROM pending_news WHERE content IS NOT NULL ORDER BY id DESC LIMIT 500"
        ) as cur:
            rows = await cur.fetchall()
        try:
            from .news import _faction_mentioned_in_text
        except Exception:  # noqa: BLE001
            _faction_mentioned_in_text = None
        result: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            content = str(item.get("content") or "")
            if _faction_mentioned_in_text and _faction_mentioned_in_text(content, faction_name):
                result.append(item)
            elif not _faction_mentioned_in_text and faction_name.lower() in content.lower():
                result.append(item)
            if len(result) >= limit:
                break
        return result

    async def get_changes_log(
        self,
        country_name: str,
        limit: int = 5,
        entity_type: str = "country",
    ) -> list[dict[str, Any]]:
        conn = await self._get_conn()
        if entity_type == "faction":
            query = """
                SELECT * FROM changes_log
                WHERE content LIKE ?
                ORDER BY id DESC LIMIT ?
            """
            params: tuple[Any, ...] = (f"%{country_name}%", limit)
        else:
            query = """
                SELECT * FROM changes_log
                WHERE country_name = ?
                ORDER BY id DESC LIMIT ?
            """
            params = (country_name, limit)
        async with conn.execute(query, params) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    async def get_all_countries(self) -> list[dict[str, Any]]:
        conn = await self._get_conn()
        async with conn.execute("SELECT * FROM countries ORDER BY name") as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    async def get_all_factions(self) -> list[dict[str, Any]]:
        conn = await self._get_conn()
        async with conn.execute("SELECT * FROM factions ORDER BY name") as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    async def get_faction_by_name(self, name: str) -> Optional[dict[str, Any]]:
        conn = await self._get_conn()
        try:
            async with conn.execute(
                "SELECT * FROM factions WHERE name = ?", (name,)
            ) as cur:
                row = await cur.fetchone()
                if row:
                    return dict(row)
        except Exception:  # noqa: BLE001
            return None
        return None

    async def get_latest_news(self, limit: int = 5) -> list[dict[str, Any]]:
        conn = await self._get_conn()
        async with conn.execute(
            "SELECT * FROM pending_news ORDER BY id DESC LIMIT ?", (limit,)
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    async def get_latest_changes(self, limit: int = 5) -> list[dict[str, Any]]:
        conn = await self._get_conn()
        async with conn.execute(
            "SELECT * FROM changes_log ORDER BY id DESC LIMIT ?", (limit,)
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]


db_instance = AssistantDB(DATABASE_PATH)


# ----------------------------------------------------------------------
# ХЕЛПЕРЫ
# ----------------------------------------------------------------------

def load_rules() -> str:
    """Загружает текст правил из rules.txt."""
    try:
        return RULES_PATH.read_text(encoding="utf-8")
    except Exception as e:
        log.error(f"Не удалось загрузить rules.txt: {e}")
        return ""


def find_country_in_text(question: str) -> Optional[str]:
    """Ищет название страны в вопросе (простой поиск по заглавным словам)."""
    quoted = re.findall(r'«([^»]+)»|"([^"]+)"', question)
    for q in quoted:
        name = q[0] or q[1]
        if name:
            return name.strip()

    words = re.findall(r"[А-ЯЁ][а-яё]+(?:\s+[А-ЯЁ][а-яё]+)*", question)
    return words[0] if words else None


async def gather_country_context(country_name: str) -> str:
    """Собирает данные о стране из БД: карточка, новости, изменения."""
    parts: list[str] = []

    country = await db_instance.get_country_by_name(country_name)
    if not country:
        # Поиск по алиасу/падежу среди стран БД
        countries = await db_instance.get_all_countries()
        from .news import _same_country_name

        for c in countries:
            if _same_country_name(str(c.get("name") or ""), country_name):
                country = c
                break
    if not country:
        return f"Страна '{country_name}' не найдена в базе."

    parts.append(
        f"Карточка страны '{country['name']}': "
        f"правитель={country.get('ruler') or '—'}, "
        f"идеология={country.get('ideology') or '—'}, "
        f"население={country.get('population','—')}, "
        f"армия={country.get('army_infantry','—')}, "
        f"бюджет={country.get('budget','—')}, "
        f"стабильность={country.get('stability','—')}, "
        f"ПВ={country.get('war_support','—')}, "
        f"ПП={country.get('happiness','—')}, "
        f"статус={country.get('status','—')}"
    )

    news = await db_instance.get_country_news(country["name"])
    if news:
        news_text = "; ".join(
            " ".join(str(n.get("content", "") or "").split())[:250] for n in news[:5]
        )
        parts.append(f"Последние новости ({len(news[:5])}): {news_text}")

    changes = await db_instance.get_changes_log(country["name"])
    if changes:
        changes_text = "; ".join(
            " ".join(str(c.get("content", "") or "").split())[:250] for c in changes[:5]
        )
        parts.append(f"Изменения за последние дни: {changes_text}")

    return "\n".join(parts)


async def gather_faction_context(faction_name: str) -> str:
    """Собирает факты о группировке из БД: сила, бюджет, командир, база, новости, изменения."""
    parts: list[str] = []
    faction = await db_instance.get_faction_by_name(faction_name)
    if not faction:
        factions = await db_instance.get_all_factions()
        from .news import _find_faction_by_name_or_alias, _faction_mentioned_in_text

        for f in factions:
            fname = str(f.get("name") or "")
            if fname and (
                _faction_mentioned_in_text(fname, faction_name)
                or _faction_mentioned_in_text(faction_name, fname)
            ):
                faction = f
                break
        if not faction:
            found = _find_faction_by_name_or_alias(faction_name)
            if found:
                faction = found
    if not faction:
        return f"Группировка '{faction_name}' не найдена в базе."

    fname = str(faction.get("name") or faction_name)
    parts.append(
        f"Карточка группировки '{fname}': "
        f"сила={faction.get('strength', 0)}, "
        f"бюджет={faction.get('budget', 0)}, "
        f"командир={faction.get('commander') or '—'}, "
        f"база={faction.get('base') or '—'}, "
        f"зависимость={faction.get('dependency') or '—'}, "
        f"задачи={faction.get('tasks') or '—'}, "
        f"статус={faction.get('status') or '—'}, "
        f"описание={faction.get('description') or '—'}"
    )

    news = await db_instance.get_faction_news(fname)
    if news:
        news_text = "; ".join(
            " ".join(str(n.get("content", "") or "").split())[:250] for n in news[:5]
        )
        parts.append(f"Последние новости группировки ({len(news[:5])}): {news_text}")

    changes = await db_instance.get_changes_log(fname, entity_type="faction")
    if changes:
        changes_text = "; ".join(
            " ".join(str(c.get("content", "") or "").split())[:250] for c in changes[:5]
        )
        parts.append(f"Последние изменения группировки: {changes_text}")

    return "\n".join(parts)


_PROPER_STOPWORDS = {
    # Вопросительные и служебные слова
    "что", "как", "кто", "где", "когда", "почему", "зачем", "сколько", "какой",
    "какая", "какое", "какие", "каков", "какова", "каковы", "расскажи", "расскажите",
    "покажи", "покажите", "объясни", "объясните", "скажи", "подскажи", "напиши",
    "можно", "нельзя", "нужно", "есть", "ли", "или", "это", "этот", "эта", "эти",
    "страна", "страны", "страну", "стране", "группировка", "группировки",
    "группировку", "фракция", "фракции", "фракцию", "правила", "правило", "правил",
    "новости", "новость", "новостей", "последние", "сейчас", "сегодня", "вообще",
    # Игровые термины (не имена собственные)
    "армия", "армии", "армию", "бюджет", "бюджета", "бюджету", "население",
    "населения", "стабильность", "стабильности", "счастье", "счастья", "война",
    "войны", "войну", "налог", "налоги", "налогов", "мобилизация", "мобилизации",
    "анрег", "анрега", "экономика", "экономики", "доход", "дохода", "расход",
    "расходы", "фабрика", "фабрики", "завод", "завода", "порт", "порта", "школа",
    "школы", "больница", "больницы", "стадион", "стадиона", "технологии",
    "технология", "ракета", "ракеты", "лимит", "лимита", "формула", "формулы",
    "механика", "механики", "механизм", "механизма", "система", "системы",
    "игра", "игры", "игре", "проект", "проекта", "warlord", "rp", "бот", "бота",
    "объяснение", "пояснение", "данные", "база", "базы", "знаний", "список",
    "статус", "статуса", "идеология", "идеологии", "правитель", "правителя",
}


def _variants_match_tokens(variants: list[list[str]], tokens: list[str]) -> bool:
    from .news import _name_stems_match

    for variant in variants:
        size = len(variant)
        if not size:
            continue
        for i in range(0, len(tokens) - size + 1):
            ok = True
            for j, vw in enumerate(variant):
                tw = tokens[i + j]
                if tw == vw:
                    continue
                if len(vw) >= 4 and _name_stems_match(tw, vw):
                    continue
                if len(vw) >= 5 and len(tw) >= 4 and (tw.startswith(vw[:5]) or vw.startswith(tw[:5]) and abs(len(tw) - len(vw)) <= 3):
                    continue
                if len(vw) >= 4 and tw.startswith(vw) and 0 < len(tw) - len(vw) <= 2:
                    continue
                ok = False
                break
            if ok and any(len(w) >= 3 for w in variant):
                return True
    return False


async def detect_question_entity(question: str) -> dict[str, Any]:
    """Block 7: определяет сущность вопроса (страна, группировка, правило, новость)
    по имени/алиасу и данным БД."""
    from .news import (
        COUNTRY_ALIASES,
        _country_name_variants,
        _faction_name_variants,
        _normalize_country_name,
        _same_country_name,
    )

    raw_question = str(question or "").strip()
    norm_question = _normalize_country_name(raw_question)
    q_tokens = re.findall(r"\w+", norm_question, flags=re.UNICODE)
    q_lower = raw_question.lower().replace("ё", "е")
    countries = await db_instance.get_all_countries()
    factions = await db_instance.get_all_factions()

    def _check_quoted() -> Optional[dict[str, Any]]:
        for q in re.findall(r'«([^»]+)»|"([^"]+)"', raw_question):
            cand = (q[0] or q[1] or "").strip()
            if not cand:
                continue
            for c in countries:
                cname = str(c.get("name") or "")
                if cname and (cand.casefold() == cname.casefold() or _same_country_name(cname, cand)):
                    return {"type": "country", "name": cname}
            for f in factions:
                fname = str(f.get("name") or "")
                if fname and (cand.casefold() == fname.casefold() or _variants_match_tokens(_faction_name_variants(fname), re.findall(r"\w+", _normalize_country_name(cand)))):
                    return {"type": "faction", "name": fname}
            return {"type": "unknown", "name": cand}
        return None

    quoted_entity = _check_quoted()
    if quoted_entity:
        return quoted_entity

    # 1. Страны: имя, варианты, алиасы
    for c in countries:
        cname = str(c.get("name") or "").strip()
        if not cname:
            continue
        norm_name = _normalize_country_name(cname)
        variants = [norm_name.split()] + _country_name_variants(norm_name)
        if _variants_match_tokens(variants, q_tokens) or norm_question.find(norm_name) != -1:
            return {"type": "country", "name": cname}
        for alias, targets in COUNTRY_ALIASES.items():
            if alias in q_tokens and any(
                _normalize_country_name(t) == norm_name or _same_country_name(t, cname)
                for t in targets
            ):
                return {"type": "country", "name": cname}
        if any(norm_question.startswith(v) for v in ("пао ", "рк ")) and norm_name in ("паониция", "руска краина"):
            return {"type": "country", "name": cname}

    # 2. Группировки: имя, префикс/значимое слово
    for f in factions:
        fname = str(f.get("name") or "").strip()
        if not fname:
            continue
        variants = _faction_name_variants(fname)
        full = _normalize_country_name(fname).split()
        if full and full not in variants:
            variants.append(full)
        if _variants_match_tokens(variants, q_tokens) or _normalize_country_name(fname) in norm_question:
            return {"type": "faction", "name": fname}

    # 3. Нераспознанная сущность (имя собственное) -> не найдена в БД
    proper_patterns = (
        r"(?:что\s+такое|кто\s+так(?:ой|ая|ое)|расскажи(?:те)?\s+(?:о|об|про)|покажи(?:те)?\s+(?:о|об|про))\s+([А-ЯЁA-Z][\w-]+)",
        r"\b(?:у|о|об|про|для|по)\s+([А-ЯЁA-Z][а-яёa-z-]{2,})",
    )
    for pat in proper_patterns:
        for m in re.finditer(pat, raw_question):
            cand = m.group(1).strip()
            if cand.lower().replace("ё", "е") in _PROPER_STOPWORDS:
                continue
            return {"type": "unknown", "name": cand}
    # Капитализированное слово, не являющееся вопросом/игровым термином
    words_raw = re.findall(r"[А-ЯЁA-Z][а-яёa-z-]+", raw_question)
    for w in words_raw:
        low = w.lower().replace("ё", "е")
        if low in _PROPER_STOPWORDS:
            continue
        if len(low) < 3:
            continue
        return {"type": "unknown", "name": w}

    # 4. Правила / новости
    rule_keywords = (
        "правил", "как работает", "как рассчитывает", "сколько стоит", "механизм",
        "разреш", "можно ли", "нельзя ли", "как построить", "как объявить",
        "анрег", "мобилизац", "налог", "лимит", "формул", "указ", "закон",
        "что делать", "как стать", "как создать", "как выйти", "как получить",
        "какие есть", "что значит", "зачем нужн", "где найти",
    )
    news_keywords = ("новост", "последние событ", "что происходит", "сводка", "что нового")
    if any(k in q_lower for k in news_keywords):
        return {"type": "news", "name": None}
    if any(k in q_lower for k in rule_keywords):
        return {"type": "rule", "name": None}
    return {"type": "rule", "name": None}


async def build_ai_context(question: str) -> dict[str, Any]:
    """Собирает факты из БД/правил под определённую сущность вопроса."""
    entity = await detect_question_entity(question)
    etype = entity.get("type")
    ename = entity.get("name")
    if etype == "unknown":
        return {
            "status": "unknown_entity",
            "entity": entity,
            "context": "",
            "message": "Страна/группировка не найдена в БД",
        }
    if etype == "country" and ename:
        context = await gather_country_context(str(ename))
        if "не найдена в базе" in context:
            return {
                "status": "unknown_entity",
                "entity": entity,
                "context": "",
                "message": "Страна/группировка не найдена в БД",
            }
        return {"status": "ok", "entity": entity, "context": context, "message": ""}
    if etype == "faction" and ename:
        context = await gather_faction_context(str(ename))
        if "не найдена в базе" in context:
            return {
                "status": "unknown_entity",
                "entity": entity,
                "context": "",
                "message": "Страна/группировка не найдена в БД",
            }
        return {"status": "ok", "entity": entity, "context": context, "message": ""}

    parts: list[str] = []
    rules_text = load_rules()
    if etype == "news":
        latest_news = await db_instance.get_latest_news(limit=5)
        if latest_news:
            news_text = "; ".join(
                " ".join(str(n.get("content", "") or "").split())[:250] for n in latest_news
            )
            parts.append(f"Последние новости из БД: {news_text}")
        latest_changes = await db_instance.get_latest_changes(limit=5)
        if latest_changes:
            changes_text = "; ".join(
                " ".join(str(c.get("content", "") or "").split())[:250] for c in latest_changes
            )
            parts.append(f"Последние изменения: {changes_text}")
        if not parts:
            return {
                "status": "no_data",
                "entity": entity,
                "context": "",
                "message": "Этого нет в базе знаний",
            }
        return {"status": "ok", "entity": entity, "context": "\n".join(parts), "message": ""}

    # Правила: ищем релевантные фрагменты rules.txt
    if rules_text.strip():
        q_words = [
            w for w in re.findall(r"[а-яёa-z0-9]{4,}", question.lower().replace("ё", "е"))
            if w not in _PROPER_STOPWORDS
        ]
        lines = rules_text.splitlines()
        matched_chunks: list[str] = []
        for idx, line in enumerate(lines):
            low_line = line.lower().replace("ё", "е")
            if any(w[:5] in low_line for w in q_words[:8]):
                start = max(0, idx - 1)
                end = min(len(lines), idx + 2)
                chunk = "\n".join(lines[start:end]).strip()
                if chunk and chunk not in matched_chunks:
                    matched_chunks.append(chunk)
                if len(matched_chunks) >= 14:
                    break
        if matched_chunks:
            parts.append("Фрагменты правил:\n" + "\n---\n".join(matched_chunks))
        else:
            parts.append("Правила проекта:\n" + rules_text[:6000])
    latest_changes = await db_instance.get_latest_changes(limit=5)
    if etype == "rule" and latest_changes and not parts:
        changes_text = "; ".join(
            " ".join(str(c.get("content", "") or "").split())[:250] for c in latest_changes
        )
        parts.append(f"Последние изменения: {changes_text}")
    if not parts:
        return {
            "status": "no_data",
            "entity": entity,
            "context": "",
            "message": "Этого нет в базе знаний",
        }
    return {"status": "ok", "entity": entity, "context": "\n".join(parts), "message": ""}


_LLM_PREFIX_RE = re.compile(
    r"^(?P<open>(?:\s*<[^>]+>)*)\s*"
    r"(?:"
    r"(?:вопрос|ответ|обобщение|итог|резюме|вывод)\s*:\s*"
    r"|"
    r"(?:что\s+такое|кто\s+так(?:ой|ая|ое)|расскажи(?:те)?\s+(?:о|об|про))\s+[^<\n:]{1,120}:\s*"
    r")"
    r"(?P<close>(?:</[^>]+>\s*)*)",
    re.IGNORECASE,
)


def _plain_for_compare(text: str) -> str:
    s = re.sub(r"<[^>]+>", " ", text or "")
    s = html.unescape(s).lower().replace("ё", "е")
    s = re.sub(r"[^\w\s]+", " ", s, flags=re.UNICODE)
    return " ".join(s.split())


def _is_heading_like(line: str) -> bool:
    plain = _plain_for_compare(line)
    if not plain:
        return False
    raw = re.sub(r"<[^>]+>", "", line).strip()
    return raw.endswith(":") or len(plain.split()) <= 3


def _clean_llm_answer(answer: str, question: str = "") -> str:
    """Убирает из ответа LLM дубли префиксов «Ответ:/Вопрос:/Обобщение:»,
    повтор вопроса и «обобщение обобщения», схлопывает лишние пустые строки."""
    text = str(answer or "").replace("\r\n", "\n").replace("\r", "\n")
    lines: list[str] = []
    for raw_line in text.split("\n"):
        line = raw_line.rstrip()
        prev = None
        while line and line != prev:
            prev = line
            m = _LLM_PREFIX_RE.match(line)
            if not m:
                break
            open_tags = m.group("open") or ""
            close_tags = m.group("close") or ""
            rest = line[m.end():].lstrip()
            line = (open_tags + rest) if (open_tags and not close_tags) else rest

        # Если строка начинается с самого вопроса («Что такое Паониция?») — убираем её
        if not any(x.strip() for x in lines) and question:
            plain_line = _plain_for_compare(line)
            plain_q = _plain_for_compare(question)
            if plain_line and plain_q and plain_line == plain_q:
                continue

        stripped = line.strip()
        if not stripped:
            if not lines or lines[-1] == "":
                continue
            lines.append("")
            continue
        # Два одинаковых/почти одинаковых заголовка подряд — оставляем один
        if lines and lines[-1].strip():
            prev_plain = _plain_for_compare(lines[-1])
            cur_plain = _plain_for_compare(line)
            if (
                prev_plain
                and prev_plain == cur_plain
                and (_is_heading_like(lines[-1]) or _is_heading_like(line))
            ):
                continue
        lines.append(line)

    while lines and not lines[-1].strip():
        lines.pop()
    while lines and not lines[0].strip():
        lines.pop(0)
    return "\n".join(lines).strip()


def format_response(question: str, answer: str) -> str:
    """Форматирует ответ в единый HTML-шаблон (ровно один «Вопрос:» и один «Ответ:»)."""
    clean_answer = _clean_llm_answer(answer, question)
    if not clean_answer:
        clean_answer = "Этого нет в базе знаний"
    return (
        "<b>🤖 БОТ WARLORD RP</b>\n"
        "<b>━━━━━━━━━━━━━━━━━━</b>\n\n"
        f"<blockquote>📋 <b>Вопрос:</b> {html.escape(str(question or '').strip())}</blockquote>\n\n"
        f"<b>💡 Ответ:</b>\n{clean_answer}\n\n"
        "<b>━━━━━━━━━━━━━━━━━━</b>\n"
        "<i>Чтобы выйти, нажмите /cancel</i>"
    )


_INDICATOR_HINTS: dict[str, dict[str, Any]] = {
    "stability": {
        "title": "Стабильность",
        "field": "stability",
        "points": (
            "🏗️ Стройте больницы, школы, спорткомплексы, проводите реформы, побеждайте, "
            "устраивайте праздники и пропаганду, осваивайте территории.",
            "📉 Повышенный налог, голод, антинародные законы, теракты и крупные поражения снижают стабильность.",
            "⚠️ Пороги: 80+ — +10% ко всему доходу; 25–49 — доход фабрик −50% и минус к производству; ниже 25 — риск бунта.",
        ),
    },
    "happiness": {
        "title": "Счастье",
        "field": "happiness",
        "points": (
            "🏡 Растите стабильность и уровень жизни: соцобъекты, жильё, праздники.",
            "🚫 Голод, террор, диктатура и ущемление прав сильно снижают счастье.",
        ),
    },
    "support_gov": {
        "title": "Поддержка правительства",
        "field": "happiness",
        "points": (
            "🏆 Растёт от стабильности, побед, успешных реформ и соцобъектов.",
            "📉 Падает от поражений, голода и репрессий.",
        ),
    },
    "war_support": {
        "title": "Поддержка войны",
        "field": "war_support",
        "points": (
            "🎖️ Растёт от побед и пропаганды.",
            "📉 Падает от поражений, тяжёлых потерь и затяжной войны.",
        ),
    },
}


def detect_indicator(question: str) -> Optional[str]:
    """Определяет, о каком показателе спрашивает игрок (для блока «Как растить»)."""
    q = str(question or "").lower().replace("ё", "е")
    if "поддержк" in q and "войн" in q:
        return "war_support"
    if "поддержк" in q and ("правительств" in q or "власт" in q or "режим" in q):
        return "support_gov"
    if "стабильн" in q:
        return "stability"
    if "счасть" in q or "довольств" in q:
        return "happiness"
    if re.search(r"(?<!\w)пв(?!\w)", q):
        return "war_support"
    if re.search(r"(?<!\w)пп(?!\w)", q):
        return "support_gov"
    return None


async def build_indicator_hint(question: str) -> str:
    """Детерминированный HTML-блок: текущее значение показателя (если есть в БД)
    + короткие подсказки «как растить» по правилам проекта."""
    key = detect_indicator(question)
    if not key:
        return ""
    info = _INDICATOR_HINTS[key]
    current_line = ""
    try:
        entity = await detect_question_entity(question)
        if entity.get("type") == "country" and entity.get("name"):
            country = await db_instance.get_country_by_name(str(entity["name"]))
            if not country:
                from .news import _same_country_name

                for c in await db_instance.get_all_countries():
                    if _same_country_name(str(c.get("name") or ""), str(entity["name"])):
                        country = c
                        break
            if country:
                val = country.get(info["field"])
                if val is not None and str(val).strip() != "":
                    current_line = (
                        f"<b>{info['title']}:</b> <code>{html.escape(str(val))}</code> "
                        f"({html.escape(str(country.get('name') or ''))})"
                    )
    except Exception as e:  # noqa: BLE001
        log.debug("Не удалось получить значение показателя: %s", e)

    lines: list[str] = []
    if current_line:
        lines.append(current_line)
    lines.append("<b>📈 Как растить:</b>")
    for point in info["points"]:
        lines.append(f"• {point}")
    return "\n".join(lines)


def _append_indicator_hint(answer: str, hint: str) -> str:
    if not hint:
        return answer
    low = (answer or "").lower()
    if "📈 как растить" in low or "как растить:" in low:
        return answer
    return f"{(answer or '').rstrip()}\n\n{hint}"


# ----------------------------------------------------------------------
# LLM — только форматирование, никаких выдумок
# ----------------------------------------------------------------------

LLM_SYSTEM_PROMPT = """Ты — ассистент проекта Warlord RP.

КРИТИЧЕСКИЕ ПРАВИЛА ФОРМАТИРОВАНИЯ:
1. Ответ формируй ТОЛЬКО через HTML. НЕ используй Markdown.
2. ЗАПРЕЩЕНО: **, *, __, _, ~~, #.
3. РАЗРЕШЕНО: <b>, <i>, <u>, , <code>, <tg-spoiler>.
4. Структурируй ответ:
   - Заголовки блоков делай жирным: <b>📌 Правила:</b>
   - Ключевые термины — <b>жирным</b>.
   - Цифры и цены — <code>моноширинным</code>.
   - Пояснения — <i>курсивом</i>.
   - Списки — через • с новой строки.
5. Разбивай текст на абзацы через \n\n.
6. Не пиши сплошным текстом — структурируй.
7. НЕ пиши "Вопрос:" и "Ответ:" — их добавляет код. Начинай ответ сразу с факта. Не повторяй вопрос в начале ответа. Не используй фразы "Обобщение:", "Резюме:", "Итог:".
8. Отвечай 2–5 предложениями, только факты из БД; если данных нет — "Этого нет в базе знаний".
9. Блок «📈 Как растить» для показателей добавляет код — не дублируй его.

СОДЕРЖАНИЕ:
- Отвечай только по фактам из приведённых правил и данных БД.
- Если данных нет — ответь ровно: "Этого нет в базе знаний".
- Если сущность (страна/группировка) не найдена — ответь: "Страна/группировка не найдена в БД".
- Не выдумывай цифры и события.
"""


def _is_complex_question(text: str) -> bool:
    """Определяет сложный вопрос: длина > 200 или ключевые слова сложной темы."""
    text_lower = text.lower()
    if len(text) > 200:
        return True
    complex_keywords = (
        "война", "армия", "мобилизация", "бюджет", "налог",
        "реформа", "союз", "анрег", "анрегнута", "колонизац",
        "оят", "тх-999", "стратегия", "план",
    )
    return any(k in text_lower for k in complex_keywords)


async def ask_llm_with_context(
    question: str,
    rules_text: str,
    context: str,
    user_id: object = None,
) -> str:
    """Отправляет правила + факты в LLM для оформления ответа (только по фактам)."""
    if not DEEPSEEK_API_KEY:
        return "❌ AI-ассистент не настроен: DEEPSEEK_API_KEY не задан в .env"

    user_prompt = (
        f"Правила проекта:\n{rules_text or '(правила не загружены)'}\n\n"
        f"Факты из базы данных:\n{context}\n\n"
        f"Вопрос игрока: {question}\n\n"
        "Отвечай ТОЛЬКО по приведённым выше правилам и фактам из базы. "
        "Не придумывай цифры, события и сущности. "
        "Не пиши «Вопрос:» и «Ответ:» — их добавляет код. Начинай сразу с факта, не повторяй вопрос. "
        "Не используй «Обобщение:», «Резюме:», «Итог:». "
        "Если информации нет в фактах — ответь ровно: «Этого нет в базе знаний»."
    )

    is_complex = _is_complex_question(question)
    model = DEEPSEEK_MODEL if is_complex else DEEPSEEK_MODEL_FAST

    from .ai import ask_llm_cached
    return await ask_llm_cached(
        user_prompt,
        model=model,
        system_prompt=LLM_SYSTEM_PROMPT,
        max_tokens=300,
        route="ai",
        user_id=user_id,
        reason=None,
    )


async def prepare_ai_answer(question: str, user_id: object) -> dict[str, Any]:
    """Block 7–8: rate limit, кэш повторов, поиск фактов в БД и ответ ассистента.
    Используется и ботом (/ai), и веб-API (/api/ai)."""
    from .ai import (
        AI_RATE_LIMIT_MESSAGE,
        check_ai_rate_limit,
        get_ai_repeat_answer,
        log_ai_usage,
        set_ai_repeat_answer,
        short_repeat_response,
    )

    question = str(question or "").strip()
    if not check_ai_rate_limit(user_id):
        log_ai_usage(user_id=user_id, cached=True, reason="rate_limit")
        return {
            "answer": AI_RATE_LIMIT_MESSAGE,
            "plain_answer": AI_RATE_LIMIT_MESSAGE,
            "cached": True,
            "reason": "rate_limit",
            "rate_limited": True,
            "direct": True,
        }

    previous = get_ai_repeat_answer(user_id, question)
    if previous is not None:
        repeat_text = short_repeat_response(previous)
        log_ai_usage(user_id=user_id, cached=True, reason="repeat", output_tokens=10)
        return {
            "answer": repeat_text,
            "plain_answer": repeat_text,
            "cached": True,
            "reason": "repeat",
            "rate_limited": False,
            "direct": True,
        }

    ctx_info = await build_ai_context(question)
    if ctx_info["status"] in ("unknown_entity", "no_data"):
        direct_answer = ctx_info.get("message") or "Этого нет в базе знаний"
        hint = await build_indicator_hint(question)
        if hint:
            direct_answer = _append_indicator_hint(direct_answer, hint)
        set_ai_repeat_answer(user_id, question, direct_answer)
        log_ai_usage(
            user_id=user_id,
            cached=True,
            reason="not_found" if ctx_info["status"] == "unknown_entity" else "no_data",
        )
        return {
            "answer": direct_answer,
            "plain_answer": direct_answer,
            "cached": True,
            "reason": ctx_info["status"],
            "rate_limited": False,
            "direct": True,
            "entity": ctx_info.get("entity"),
        }

    rules_text = load_rules()
    answer = await ask_llm_with_context(
        question,
        rules_text,
        ctx_info.get("context") or "",
        user_id=user_id,
    )
    if answer and not answer.startswith("❌"):
        answer = _clean_llm_answer(answer, question)
        hint = await build_indicator_hint(question)
        if hint:
            answer = _append_indicator_hint(answer, hint)
        set_ai_repeat_answer(user_id, question, answer)
    return {
        "answer": answer,
        "plain_answer": answer,
        "cached": False,
        "reason": None,
        "rate_limited": False,
        "direct": False,
        "entity": ctx_info.get("entity"),
    }


async def process_ai_request(message: Message, question: str, bot: Bot) -> None:
    """Основная логика обработки вопроса через /ai."""
    user_id = message.from_user.id if message.from_user else 0
    username = message.from_user.username if message.from_user else None
    if is_jailbreak(question):
        save_security_log(user_id=user_id, username=username, content=question[:1000], reason="jailbreak")
        await message.answer("⛔ Запрос отклонён системой безопасности.")
        return
    if is_offtopic(question):
        save_security_log(user_id=user_id, username=username, content=question[:1000], reason="offtopic")
        await message.answer("⛔ Вопрос не относится к WARLORD RP.")
        return

    result = await prepare_ai_answer(question, user_id)
    if result.get("rate_limited"):
        await message.answer(result["answer"])
        return
    if result.get("direct"):
        await message.answer(result["answer"])
        return
    # Форматируем через format_response() и добавляем суффикс /cancel
    final_text = format_response(question, result["answer"])
    await message.answer(final_text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)


async def show_ai_menu(message: Message) -> None:
    """Показать меню с примерами вопросов."""
    menu_text = (
        "<b>🤖 БОТ WARLORD RP</b>\n\n"
        "<b>━━━━━━━━━━━━━━━━━━</b>\n\n"
        "Напиши свой вопрос после команды (например: `/ai как построить завод?`). "
        "Или выбери пример из списка ниже:\n\n"
        "• Как работает рост населения?\n"
        "• Сколько стоит военный завод?\n"
        "• Что такое анрег и как он работает?\n"
        "• Какие ракеты разрешены в проекте?\n"
        "• Как объявить войну другой стране?"
        + CANCEL_SUFFIX
    )
    await message.answer(menu_text, parse_mode=ParseMode.HTML)


# ----------------------------------------------------------------------
# ХЕНДЛЕРЫ
# ----------------------------------------------------------------------

@router.message(Command("start"))
async def cmd_start(message: Message) -> None:
    text = (
        "<b>🤖 БОТ WARLORD RP</b>\n\n"
        "<b>━━━━━━━━━━━━━━━━━━</b>\n\n"
        "Я отвечаю только по правилам проекта и фактам из базы данных.\n"
        "Задавайте вопросы о странах, правилах, механиках, новостях.\n\n"
        "Примеры:\n"
        "• /ai какая стабильность у России?\n"
        "• /ai как рассчитывается доход фабрик?\n"
        "• /ai кто с кем воюет?\n"
        "• /ai каков лимит ракет очень высокой дальности?\n\n"
        "<b>📈 Как растить показатели:</b>\n"
        "• Стабильность: соцобъекты, реформы, праздники, победы; вредят налоги, голод, теракты. 80+ даёт +10% ко всему доходу.\n"
        "• Счастье: стабильность, уровень жизни, соцобъекты, жильё, праздники; вредят голод, террор, диктатура.\n"
        "• Поддержка правительства: стабильность, победы, реформы, соцобъекты; вредят поражения, голод, репрессии.\n"
        "• Поддержка войны: победы и пропаганда; вредят поражения, потери, затяжная война.\n\n"
        "Используйте /ai <вопрос> или просто напишите свой вопрос.\n"
        "Чтобы выйти из любого режима — /cancel."
    )
    await message.answer(text, parse_mode=ParseMode.HTML)


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await cmd_start(message)


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    """Сброс всех FSM-состояний."""
    current_state = await state.get_state()
    if current_state is None:
        await message.answer(
            "Нет активных действий для отмены." + CANCEL_SUFFIX,
            parse_mode=ParseMode.HTML,
        )
        return
    await state.clear()
    await message.answer(
        "✅ Режим ассистента отключён." + CANCEL_SUFFIX,
        parse_mode=ParseMode.HTML,
    )


@router.message(Command("ai"))
async def cmd_ai(message: Message, state: FSMContext, bot: Bot) -> None:
    """Обработка команды /ai <вопрос>."""
    text = message.text.strip()
    if not text:
        await message.answer("Я понимаю только текстовые вопросы. Напиши свой вопрос текстом.")
        return
    question = text.replace("/ai", "", 1).strip()

    if not question:
        await show_ai_menu(message)
        return

    await process_ai_request(message, question, bot)


@router.message(F.text.contains("@obsautonewsbot"))
async def handle_ai_mention(message: Message, bot: Bot) -> None:
    """Обработчик упоминания @obsautonewsbot."""
    if not message.text:
        await message.answer("Я понимаю только текстовые вопросы. Напиши свой вопрос текстом.")
        return
    question = message.text.replace("@obsautonewsbot", "").strip()

    if not question:
        await show_ai_menu(message)
        return

    await process_ai_request(message, question, bot)


# Ключевые слова, указывающие на тему Warlord RP
WARLORD_TOPICS = (
    "страна", "страны", "страну", "стране",
    "армия", "армию", "армии",
    "бюджет", "бюджета",
    "стабильн", "стабильность",
    "счастье", "поддержк",
    "войн", "война",
    "насел", "население",
    "карточк",
    "анрет", "анрег",
    "государств",
    "налог", "налога",
    "артефак", "ресурс",
    "технолог", "технологии",
    "факция", "фракци",
    "карта",
    "игра", "игр",
)

WARLORD_QUESTION_WORDS = (
    "как", "что", "где", "когда", "почему", "зачем",
    "сколько", "какой", "какая", "какие", "чьей",
    "можно ли", "нельзя ли", "нужно ли",
    "будет ли", "есть ли", "имеется ли",
    "кто", "чьей",
)


def _is_question(text: str) -> bool:
    """Проверяет, является ли текст вопросом (без ИИ)."""
    t = text.strip().lower()
    if not t:
        return False
    if "?" in t:
        return True
    for w in WARLORD_QUESTION_WORDS:
        if t.startswith(w):
            return True
    if " ли " in t:
        return True
    return False


def _is_warlord_topic(text: str) -> bool:
    """Проверяет, относится ли текст к теме Warlord RP."""
    t = text.lower()
    return any(k in t for k in WARLORD_TOPICS)


@router.message(F.reply_to_message)
async def handle_ai_reply(message: Message, bot: Bot) -> None:
    """Обработчик реплая на сообщение бота.
    Отвечает только если:
      - реплай на сообщение бота;
      - есть текст;
      - текст — вопрос (ключевые слова / "?");
      - тема относится к Warlord RP.
    Иначе — молча игнорирует.
    """
    replied = message.reply_to_message
    if not replied or not replied.from_user or replied.from_user.id != bot.id:
        return
    if not message.text:
        return
    text = message.text.strip()
    if not text:
        return
    user_id = message.from_user.id if message.from_user else 0
    username = message.from_user.username if message.from_user else None
    if is_jailbreak(text):
        save_security_log(user_id=user_id, username=username, content=text[:1000], reason="jailbreak")
        log.warning("Jailbreak попытка от %s", user_id)
        return
    if is_offtopic(text):
        save_security_log(user_id=user_id, username=username, content=text[:1000], reason="offtopic")
        log.info("Реплай не по теме от %s", user_id)
        return
    if not _is_question(text):
        log.info("Реплаю не вопрос: %s", text[:100])
        return
    if not _is_warlord_topic(text):
        log.info("Реплаю не по теме: %s", text[:100])
        return
    question = text
    await process_ai_request(message, question, bot)


@router.callback_query(F.data == "assistant:help")
async def cb_assistant_help(cb: CallbackQuery) -> None:
    await cb.message.answer(
        "⚔️ <b>WARLORD RP — AI-ассистент</b>\n\n"
        "Напишите любой вопрос о правилах и механиках игры.\n"
        "Используйте /ai <вопрос> или просто напишите свой вопрос.\n\n"
        "Я отвечаю только по правилам проекта и фактам из базы."
        + CANCEL_SUFFIX,
        parse_mode=ParseMode.HTML,
    )
    await cb.answer()
