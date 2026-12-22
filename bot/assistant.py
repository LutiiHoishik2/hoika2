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
            WHERE country_name = ?
            ORDER BY id DESC LIMIT ?
            """,
            (country_name, limit),
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    async def get_changes_log(self, country_name: str, limit: int = 5) -> list[dict[str, Any]]:
        conn = await self._get_conn()
        async with conn.execute(
            """
            SELECT * FROM changes_log
            WHERE country_name = ?
            ORDER BY id DESC LIMIT ?
            """,
            (country_name, limit),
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
        return f"Страна '{country_name}' не найдена в базе."

    parts.append(
        f"Карточка страны '{country['name']}': "
        f"правитель={country.get('ruler','—')}, "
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
        news_text = "; ".join(str(n.get("content", "") or "") for n in news[:5])
        parts.append(f"Последние новости: {news_text}")

    changes = await db_instance.get_changes_log(country["name"])
    if changes:
        changes_text = "; ".join(str(c.get("content", "") or "") for c in changes[:5])
        parts.append(f"Изменения за последние дни: {changes_text}")

    return "\n".join(parts)


def format_response(question: str, answer: str) -> str:
    """Форматирует ответ в единый HTML-шаблон."""
    return (
        "<b>🤖 БОТ WARLORD RP</b>\n"
        "<b>━━━━━━━━━━━━━━━━━━</b>\n\n"
        f"<blockquote>📋 <b>Вопрос:</b> {html.escape(question)}</blockquote>\n\n"
        f"<b>💡 Ответ:</b>\n{answer}\n\n"
        "<b>━━━━━━━━━━━━━━━━━━</b>\n"
        "<i>Чтобы выйти, нажмите /cancel</i>"
    )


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

СОДЕРЖАНИЕ:
- Отвечай только по фактам из правил Warlord RP.
- Если данных нет — "Этого нет в базе знаний. Уточни у админа".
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


async def ask_llm_with_context(question: str, rules_text: str, context: str) -> str:
    """Отправляет правила + факты в LLM для оформления ответа."""
    if not DEEPSEEK_API_KEY:
        return "❌ AI-ассистент не настроен: DEEPSEEK_API_KEY не задан в .env"

    user_prompt = (
        f"Правила проекта:\n{rules_text}\n\n"
        f"Данные из базы:\n{context}\n\n"
        f"Вопрос игрока: {question}\n\n"
        "Ответь, используя только приведённые выше правила и данные. "
        "Если информации недостаточно — напиши 'Этого нет в базе знаний. Уточни у админа'."
    )

    is_complex = _is_complex_question(question)
    model = DEEPSEEK_MODEL if is_complex else DEEPSEEK_MODEL_FAST

    from .ai import ask_llm_cached
    return await ask_llm_cached(
        user_prompt,
        model=model,
        system_prompt=LLM_SYSTEM_PROMPT,
        max_tokens=300,
    )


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
    # 1. Загружаем правила
    rules_text = load_rules()
    if not rules_text:
        await message.answer(
            "❌ Файл правил rules.txt не найден. Обратитесь к админу."
            + CANCEL_SUFFIX,
            parse_mode=ParseMode.HTML,
        )
        return

    # 2. Собираем контекст из БД
    context_parts: list[str] = []

    # Проверяем, есть ли в вопросе название страны
    country_name = find_country_in_text(question)
    if country_name:
        country_ctx = await gather_country_context(country_name)
        context_parts.append(country_ctx)

    context_parts = context_parts[-6:]
    context = "\n".join(context_parts) if context_parts else "(данных из базы не найдено)"

    # 3. LLM формирует ответ
    answer = await ask_llm_with_context(question, rules_text, context)

    # 4. Форматируем через format_response() и добавляем суффикс /cancel
    final_text = format_response(question, answer)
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
