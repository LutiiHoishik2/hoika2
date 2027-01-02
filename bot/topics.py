"""
bot/topics.py
Обработка сообщений из тем супергруппы (анкеты, новости, карточки).

Бот сохраняет входящие сообщения из настроенных тем в очередь topic_queue,
а админ может вручную запустить обработку через команду /обработать
или кнопку в админ-панели.

Для анкет: ИИ проверяет, написано ли "принято" / "отклонено".
При "принято" — страна добавляется в БД.
Для новостей: извлекается событие и обновляется карточка страны.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any
from aiogram import Router, F, Bot
from aiogram.types import Message
from aiogram.enums import ParseMode
import aiohttp

from .config import (
    TARGET_CHAT_ID,
    TARGET_TOPIC_ID,
    NEWS_TOPIC_ID,
    TOPIC_APPLICATIONS,
    TOPIC_NEWS_COUNTRIES,
    TOPIC_CARDS_COUNTRIES,
    TOPIC_CARDS_FACTIONS,
    TOPIC_WARS,
    ANKETA_TOPIC_ID,
    DEEPSEEK_API_KEY,
    DEEPSEEK_MODEL,
    CLOUDFLARE_ACCOUNT_ID,
    CLOUDFLARE_API_TOKEN,
    CLOUDFLARE_MODEL,
    ADMIN_ID,
    log,
)
from .db import (
    save_topic_message,
    get_unprocessed_by_topic,
    mark_topic_message_processed,
    save_change_log,
    get_country_by_name,
    get_active_countries,
    clear_topic_queue,
    clear_pending_news,
    reset_import_state,
    _now_iso,
)
from .news import process_pending_news, _parse_json_safe, _find_countries_in_text
from .ai import deepseek_chat_completion
from .userbot import userbot, USERBOT_TOPICS

router = Router(name="warlord_topics")

# ---------------------------------------------------------------------------
# ХЭНДЛЕРЫ: сохраняем сообщения из тем в очередь topic_queue
# ---------------------------------------------------------------------------

_TOPIC_IDS = {
    TOPIC_APPLICATIONS: "анкеты",
    TOPIC_NEWS_COUNTRIES: "новости стран",
    TOPIC_CARDS_COUNTRIES: "карточки стран",
    TOPIC_CARDS_FACTIONS: "карточки группировок",
    TOPIC_WARS: "войны стран",
}


@router.message(F.chat.id == TARGET_CHAT_ID)
async def handle_any_topic(message: Message) -> None:
    """Ловит любое сообщение из целевой супергруппы и сохраняет в очередь,
    если оно принадлежит одной из настроенных тем."""
    thread_id = message.message_thread_id
    if not thread_id or thread_id not in _TOPIC_IDS:
        return

    topic_name = _TOPIC_IDS[thread_id]
    text = message.text or message.caption or ""
    if not text.strip():
        return

    from .news_sources import telegram_sender_fields

    sender_fields = telegram_sender_fields(message)
    queue_id = save_topic_message(
        topic_id=thread_id,
        message_id=message.message_id,
        content=text,
        sender_id=sender_fields.get("sender_id"),
        sender_chat_id=sender_fields.get("sender_chat_id"),
        sender_chat_username=sender_fields.get("sender_chat_username"),
    )
    log.info(
        "Сообщение из темы '%s' (topic_id=%s) сохранено в очередь id=%s",
        topic_name,
        thread_id,
        queue_id,
    )


# ---------------------------------------------------------------------------
# ИИ: проверка анкеты (принято / отклонено)
# ---------------------------------------------------------------------------

APPLICATION_CHECK_PROMPT = """Ты — модератор заявок на регистрацию страны в игре Warlord RP.

Прочитай текст заявки и определи:
1. Статус: "принято" или "отклонено" или "неизвестно"
2. Если статус "принято" — извлеки название страны (country_name) и правителя (ruler, если есть)

Верни ТОЛЬКО валидный JSON без markdown-обёртки, без текста до и после.

Примеры:
Вход: "Заявка на регистрацию страны Россия принята. Правитель: Путин."
Выход: {{"status":"принято","country_name":"Россия","ruler":"Путин"}}

Вход: "Заявка Германии отклонена, недостаточно данных."
Выход: {{"status":"отклонено","country_name":"Германия","ruler":null}}

Вход: "Привет, хотим зарегистрировать Францию"
Выход: {{"status":"неизвестно","country_name":null,"ruler":null}}

Текст заявки: {text}

JSON:"""


async def _check_application_request(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
) -> str:
    async with aiohttp.ClientSession() as session:
        async with session.post(
            url,
            headers=headers,
            json=payload,
            timeout=aiohttp.ClientTimeout(total=30),
        ) as resp:
            if resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status}")
            data = await resp.json()
    if "choices" in data:
        return data["choices"][0]["message"]["content"]
    result = data.get("result") if isinstance(data, dict) else None
    if isinstance(result, dict):
        if isinstance(result.get("response"), str) and result["response"].strip():
            return result["response"]
        choices = result.get("choices")
        if isinstance(choices, list) and choices:
            content = (choices[0].get("message") or {}).get("content")
            if isinstance(content, str):
                return content
    raise RuntimeError("пустой ответ")


async def check_application_with_ai(text: str) -> dict[str, Any]:
    """Отправляет текст анкеты в ИИ и возвращает вердикт принято/отклонено."""
    if not DEEPSEEK_API_KEY and not (CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN):
        return {"status": "неизвестно", "country_name": None, "ruler": None}

    messages = [
        {"role": "system", "content": "Ты модератор заявок Warlord RP. Отвечай только JSON."},
        {"role": "user", "content": APPLICATION_CHECK_PROMPT.format(text=text)},
    ]

    raw: str | None = None
    errors: list[str] = []
    if DEEPSEEK_API_KEY:
        try:
            raw, _usage = await deepseek_chat_completion(
                messages=messages,
                model=DEEPSEEK_MODEL,
                max_tokens=300,
                timeout=30,
            )
        except Exception as e:
            errors.append(f"deepseek:{e}")
            log.warning("AI application check deepseek error: %s", e)

    if raw is None and CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN:
        try:
            url = (
                f"https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}"
                f"/ai/run/{CLOUDFLARE_MODEL}"
            )
            raw = await _check_application_request(
                url,
                {
                    "Authorization": f"Bearer {CLOUDFLARE_API_TOKEN}",
                    "Content-Type": "application/json",
                },
                {
                    "messages": messages,
                    "temperature": 0.1,
                    "max_tokens": 300,
                },
            )
        except Exception as e:
            errors.append(f"cloudflare:{e}")
            log.warning("AI application check cloudflare error: %s", e)

    if raw is None:
        log.error("AI application check error: %s", "; ".join(errors) or "нет провайдеров")
        return {"status": "неизвестно", "country_name": None, "ruler": None}

    try:
        raw = raw.strip()
        if raw.startswith("```json"):
            raw = raw[7:]
        if raw.startswith("```"):
            raw = raw[3:]
        if raw.endswith("```"):
            raw = raw[:-3]
        raw = raw.strip()
        parsed = _parse_json_safe(raw)
        if isinstance(parsed, dict) and "status" in parsed:
            return parsed
        return {"status": "неизвестно", "country_name": None, "ruler": None}
    except Exception as e:
        log.exception("Ошибка ИИ-проверки анкеты: %s", e)
        return {"status": "неизвестно", "country_name": None, "ruler": None}


# ---------------------------------------------------------------------------
# ОБРАБОТКА АНКЕТ
# ---------------------------------------------------------------------------

def check_application_fallback(text: str) -> dict[str, Any]:
    """Fallback-проверка анкеты по ключевым словам, если LLM вернул 'неизвестно'."""
    import re

    text_lower = text.lower()

    # Ключевые слова принятия
    accepted_keywords = ["принят", "одобрен", "утвержден", "утверждён", "заявка одобрена", "заявка принята"]
    # Ключевые слова отклонения
    rejected_keywords = ["отклонен", "отклонён", "отказ", "не принят", "не одобрен", "заявка отклонена"]

    is_accepted = any(k in text_lower for k in accepted_keywords)
    is_rejected = any(k in text_lower for k in rejected_keywords)

    if is_accepted and not is_rejected:
        # Пытаемся извлечь название страны
        country_match = re.search(r"страна\s+([^\s:,;.!?]+)", text_lower)
        ruler_match = re.search(r"правитель\s*[:]\s*([^\s:,;.!?]+)", text_lower)
        return {
            "status": "принято",
            "country_name": country_match.group(1).strip().title() if country_match else None,
            "ruler": ruler_match.group(1).strip() if ruler_match else None,
        }
    if is_rejected and not is_accepted:
        country_match = re.search(r"страна\s+([^\s:,;.!?]+)", text_lower)
        return {
            "status": "отклонено",
            "country_name": country_match.group(1).strip().title() if country_match else None,
            "ruler": None,
        }

    return {"status": "неизвестно", "country_name": None, "ruler": None}


def _clean_value(value: str) -> str:
    """Очистить значение от markdown-символов и эмодзи в начале."""
    import re
    value = re.sub(r'[*_`]', '', value)
    value = re.sub(r'^[\U0001F600-\U0001F64F\U0001F300-\U0001F5FF\U0001F680-\U0001F6FF\U0001F1E0-\U0001F1FF\u2600-\u27BF\uFE0F\s]+', '', value)
    return value.strip()


def _extract_after_label(text: str, label: str) -> str | None:
    """Извлечь значение после метки label. Если пусто после двоеточия — взять следующую непустую строку."""
    import re

    text_lower = text.lower()
    label_lower = label.lower()

    # Ищем метку с возможной нумерацией "1." или "1)" перед ней
    pattern = rf'(?:\d+[\.\)]\s*)?{re.escape(label_lower)}\s*:?\s*'
    m = re.search(pattern, text_lower)
    if not m:
        return None

    # Проверяем остаток той же строки после метки
    start = m.end()
    line_rest = text[start:]
    line_end = line_rest.find('\n')
    if line_end == -1:
        line_end = len(line_rest)
    after_label = line_rest[:line_end].strip()

    if after_label:
        return _clean_value(after_label)

    # Если после метки пусто — берем следующую непустую строку
    lines = text.split('\n')
    for i, line in enumerate(lines):
        if label_lower in line.lower():
            for j in range(i + 1, min(i + 5, len(lines))):
                next_line = lines[j].strip()
                if next_line:
                    # Пропускаем строки, которые выглядят как новые метки (содержат ":")
                    if ':' not in next_line and len(next_line) < 100:
                        return _clean_value(next_line)
            break

    return None


def _extract_int_by_patterns(text_lower: str, patterns: list[str]) -> int | None:
    """Вернуть первое целое число по списку regex-шаблонов (group(1)) или None."""
    import re

    for pat in patterns:
        m = re.search(pat, text_lower)
        if m:
            try:
                return max(0, int(m.group(1)))
            except (TypeError, ValueError):
                continue
    return None


def _is_template_post(text: str) -> bool:
    """True для шаблона/инструкции темы анкет, а не заполненной анкеты."""
    import re

    low = (text or "").lower()
    if not low.strip():
        return True
    if "стать какой-то личностью" in low:
        return True
    if "шаблон анкеты" in low:
        lines = [x.strip() for x in text.splitlines()]
        for i, line in enumerate(lines):
            if not line:
                continue
            if ":" in line:
                after = line.split(":", 1)[1].strip()
                line_low = line.lower()
                if (
                    after
                    and "примеры" not in line_low
                    and not after.lower().startswith("запрещены цвета")
                    and not _is_template_garbage(after)
                ):
                    return False
            if line.endswith(":"):
                for nxt in lines[i + 1 : i + 4]:
                    if not nxt:
                        continue
                    if re.match(r"^\d+\s*[\.\)]", nxt):
                        break
                    if not _is_template_garbage(nxt):
                        return False
                    break
        return True
    return False


def _detect_anketa_type(text: str) -> str:
    """Определить тип анкеты: 'country', 'faction' или 'unknown'."""
    import re

    text_lower = text.lower()

    if _is_template_post(text):
        return "unknown"

    # Признаки группировки
    faction_markers = [
        "префикс группировки",
        "название группировки",
        "позывной командира",
        "страна базирования",
        "зависимая от какого либо государства",
        "задачи и обязанности",
    ]
    if any(m in text_lower for m in faction_markers):
        return "faction"

    # Признаки страны
    country_markers = [
        "название вашей страны",
        "название страны",
        "форма правления",
        "территория на которой",
        "количество солдат в стране",
        "количество граждан",
        "флаг вашей страны",
        "имя руководителя",
        "руководитель страны",
        "цвет который будет обозначать",
        "идеология",
        "обновленная анкета",
        "обновлённая анкета",
    ]
    if any(m in text_lower for m in country_markers):
        return "country"

    # Старый формат: нумерованные пункты 1..6+ без подписей
    numbers = {int(n) for n in re.findall(r"(?:^|\n)\s*(\d+)\s*[\.\)]", text)}
    if len(numbers) >= 6 and not re.search(
        r"(?:^|\n)\s*1\s*[\.\)]\s*[^\n]*(?:позывной|имя человека|фамилия)", text_lower
    ):
        if any(w in text_lower for w in ("республика", "монархия", "демократия", "диктатура", "правитель", "форма правления")):
            return "country"

    return "unknown"


def _extract_numbered_item(text: str, number: int) -> str | None:
    """Извлечь значение нумерованного пункта (старый формат анкеты)."""
    import re

    m = re.search(rf"(?:^|\n)\s*{number}\s*[\.\)]\s*([^\n]+)", text)
    if not m:
        return None
    value = _clean_value(m.group(1).strip())
    return value or None


def _norm_name_key(value: str) -> str:
    """Ключ для регистронезависимого сравнения названий без пунктуации."""
    import re

    return " ".join(re.sub(r"[^\w\s]+", " ", str(value or "").lower().replace("ё", "е")).split())


def _clean_name(name: str) -> str:
    """Очистить название страны/группировки от мусора по краям."""
    import re

    if not name:
        return ""

    name = name.strip()

    # Убрать ведущую нумерацию "1." / "1)" / "2." и т.п.
    name = re.sub(r'^\d+[\.\)]\s*', '', name)

    # Убрать мусор по краям: точки, запятые, точки с запятой, двоеточия, кавычки, эмодзи
    name = re.sub(r'^[\.,;:!\?\s"\'»«]+', '', name)
    name = re.sub(r'[\.,;:!\?\s"\'»«]+$', '', name)

    # Схлопнуть двойные пробелы
    name = re.sub(r'\s+', ' ', name)

    return name.strip()


def _is_template_garbage(name: str) -> bool:
    """Вернуть True, если name — мусор из шаблона анкеты, а не реальное название."""
    if not name:
        return True

    name_lower = name.lower()

    # Слишком короткое (<2 символов)
    if len(name) < 2:
        return True

    # Содержит вопросительный знак — не название
    if "?" in name:
        return True

    # Ключевые слова шаблонов
    garbage_markers = [
        "примеры",
        "пример",
        "форма правления",
        "не выдуманная",
        "название вашей",
        "количество солдат",
        "количество граждан",
        "количество",
        "территория",
        "префикс",
        "позывной командира",
        "название группировки",
        "полное звучание",
        "ссылка на канал",
        "флаг",
        "имя руководителя",
        "местоположение",
        "запрещены цвета",
        "шаблон",
        "как подавать",
        "руководитель",
        "столица",
        "цвет",
        "идеология",
        "зависимость",
        "зависимая",
        "задачи",
        "страна базирования",
    ]
    if any(m in name_lower for m in garbage_markers):
        return True

    return False


# Block 3: стоп-лист мусорных группировок (МВД/ФСБ/ФСО/полиция/министерства,
# а также «МВО»/«ЧВК»/«ОПГ» без названия). Реальные группировки (МВО Ратич,
# Легион Фраусваффен) остаются.
_GARBAGE_FACTION_AGENCY_RE = re.compile(
    r"(?<![а-яёa-z])(мвд|фсб|фсо|фсин|гибдд|полици[а-яё]*|прокуратур[а-яё]*|"
    r"росгварди[а-яё]*|министерств[а-яё]*|ведомств[а-яё]*|администраци[а-яё]*)(?![а-яёa-z])",
    re.IGNORECASE,
)
_BARE_FACTION_PREFIX_RE = re.compile(
    r"^(мво|чвк|опг|мвд|фсб|фсо|полиция|министерство|отряд|группировка|фракция)"
    r"[\s\-—:.,!]*(?:без названия)?[\s\-—:.,!]*$",
    re.IGNORECASE,
)


def _is_garbage_faction(
    name: str,
    commander: str | None = None,
    base_country: str | None = None,
) -> bool:
    """Block 3: True, если название — мусорная/неполная группировка (стоп-лист)."""
    raw = str(name or "").strip()
    if not raw:
        return True
    if _is_template_garbage(raw):
        return True
    norm = re.sub(r"\s+", " ", raw).strip(" .,;:!?\"'«»")
    if _BARE_FACTION_PREFIX_RE.match(norm):
        return True
    if _GARBAGE_FACTION_AGENCY_RE.search(norm):
        return True
    return False


def _is_incomplete_faction_anketa(prefix: str, title: str, commander: str, base_country: str) -> list[str]:
    """Block 3: для импорта анкеты требуем префикс + название + командир + страна базирования."""
    missing: list[str] = []
    if not str(prefix or "").strip():
        missing.append("префикс")
    if not str(title or "").strip():
        missing.append("название")
    if not str(commander or "").strip():
        missing.append("командир")
    if not str(base_country or "").strip():
        missing.append("страна базирования")
    return missing


def cleanup_wrong_factions() -> int:
    """Удалить factions-страны и пометить status='invalid' мусорные группировки (Block 3)."""
    from .db import _connect, get_active_countries

    countries = get_active_countries()
    country_names = {c["name"].lower() for c in countries if c["name"]}

    conn = _connect()
    try:
        rows = conn.execute("SELECT id, name, status FROM factions").fetchall()
        removed = 0
        for row in rows:
            name = str(row["name"] or "")
            if name.lower() in country_names:
                conn.execute("DELETE FROM factions WHERE id = ?", (row["id"],))
                removed += 1
                continue
            if _is_garbage_faction(name) and str(row["status"] or "") != "invalid":
                conn.execute("UPDATE factions SET status = 'invalid' WHERE id = ?", (row["id"],))
                removed += 1
        conn.commit()
        return removed
    finally:
        conn.close()


def _repair_faction_names() -> int:
    """Исправить имена группировок, повреждённые старым парсером (перенос регистра/;)."""
    from .db import _connect

    conn = _connect()
    try:
        rows = conn.execute("SELECT id, name FROM factions").fetchall()
        renamed = 0
        for row in rows:
            old = row["name"] or ""
            new = old
            if ";" in old:
                parts = [p.strip() for p in old.split(";") if p.strip()]
                if parts:
                    new = " ".join(
                        (p[:1].upper() + p[1:]) if p[:1].islower() else p for p in parts
                    )
            elif " " in old:
                words = old.split()
                if len(words) >= 2 and words[0].isupper() and any(w.islower() for w in words[1:]):
                    fixed = []
                    for w in words:
                        if w.isupper() and len(w) <= 5:
                            fixed.append(w)
                        elif w.islower():
                            fixed.append(w[:1].upper() + w[1:])
                        else:
                            fixed.append(w)
                    new = " ".join(fixed)
            if new and new != old:
                conn.execute("UPDATE factions SET name = ? WHERE id = ?", (new, row["id"]))
                renamed += 1
        if renamed:
            conn.commit()
        return renamed
    finally:
        conn.close()


_ANKETA_TEMPLATE_LABELS = (
    "фио руководителя страны",
    "имя руководителя страны",
    "название вашей страны",
    "форма правления государства",
    "территория на которой",
    "флаг вашей страны",
    "ссылка на канал страны",
    "местоположение и название",
    "цвет который будет обозначать",
    "идеология вашего государства",
    "правитель",
    "руководитель",
    "идеология",
    "партия",
    "цвет",
    "флаг",
)

_ANKETA_EMOJI_RE = r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u20E3]"


def _clean_anketa_field(value: Any) -> str:
    """Очистить значение поля анкеты от шаблонных префиксов, эмодзи, Markdown и кавычек."""
    import re

    text = str(value or "").strip()
    if not text:
        return ""

    # Убрать ведущую нумерацию/маркеры списка/эмодзи
    text = re.sub(rf"^\s*(?:{_ANKETA_EMOJI_RE}|[-*•])*\s*", "", text)
    text = re.sub(r"^\d+\s*(?:[.)\]:\-–—]|\uFE0F?\u20E3)?\s*", "", text)
    text = re.sub(rf"^(?:{_ANKETA_EMOJI_RE}|\s)+", "", text)

    # Срезать шаблонный префикс до первого «:» (например, «ФИО руководителя страны: ...»)
    if ":" in text:
        prefix, after = text.split(":", 1)
        prefix_norm = " ".join(
            re.sub(r"[^\w\s]+", " ", prefix.lower().replace("ё", "е")).split()
        )
        if any(label in prefix_norm for label in _ANKETA_TEMPLATE_LABELS):
            text = after.strip()

    # Убрать Markdown-разметку
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = text.replace("**", "").replace("__", "").replace("~~", "").replace("`", "")
    text = re.sub(r"^[#>*_\-\s]+", "", text)
    text = re.sub(rf"{_ANKETA_EMOJI_RE}", "", text)

    # Убрать кавычки/лишние пробелы по краям
    text = text.strip().strip("\"'«»„“”‘’").strip()
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _extract_anketa_field(text: str, number: int, labels: list[str]) -> str:
    """Найти поле анкеты по номеру (2, 6, 9...) или ключевой фразе и очистить значение."""
    import re

    lines = text.splitlines()
    labels_norm = [label.lower().replace("ё", "е") for label in labels]

    def _strip_leading(line: str) -> str:
        line = re.sub(rf"^\s*(?:{_ANKETA_EMOJI_RE}|[-*•])*\s*", "", line)
        return line.strip()

    def _is_item_start(line: str) -> bool:
        raw = _strip_leading(line)
        return bool(re.match(r"^\d+\s*(?:[.)\]:\-–—]|\uFE0F?\u20E3)?\s+", raw))

    def _value_from_line(line: str) -> str:
        raw = line.strip()
        if ":" in raw:
            prefix, after = raw.split(":", 1)
            prefix_norm = " ".join(
                re.sub(r"[^\w\s]+", " ", prefix.lower().replace("ё", "е")).split()
            )
            if any(label in prefix_norm for label in _ANKETA_TEMPLATE_LABELS) or any(
                label in prefix_norm for label in labels_norm
            ):
                return after.strip()
        low = raw.lower().replace("ё", "е")
        for label in sorted(labels_norm, key=len, reverse=True):
            idx = low.find(label)
            if idx >= 0:
                tail = raw[idx + len(label):]
                return re.sub(r"^\s*[:=\-–—]+\s*", "", tail).strip()
        return raw

    for idx, line in enumerate(lines):
        raw = _strip_leading(line)
        if not raw:
            continue
        m = re.match(r"^(\d+)\s*(?:[.)\]:\-–—]|\uFE0F?\u20E3)?\s*(.*)$", raw)
        matched = False
        candidate = raw
        if m:
            if int(m.group(1)) == number:
                matched = True
                candidate = m.group(2).strip()
        if not matched:
            low = raw.lower().replace("ё", "е")
            if any(label in low for label in labels_norm):
                matched = True
                candidate = raw
        if not matched:
            continue

        value = _value_from_line(candidate)
        if not value:
            for nxt in lines[idx + 1 : idx + 4]:
                if not nxt.strip():
                    continue
                if _is_item_start(nxt):
                    break
                if _value_from_line(_strip_leading(nxt)):
                    value = _strip_leading(nxt)
                break
        cleaned = _clean_anketa_field(value)
        if cleaned:
            return cleaned

    return ""


_SETTLEMENT_TYPE_WORD_RE = re.compile(
    r"(столиц\w*|пгт|пос[её]л\w*|город\w*|с[её]л\w*|дерев\w*)",
    re.IGNORECASE,
)
_SETTLEMENT_TYPE_STORAGE = {
    "capital": "столица",
    "pgt": "пгт",
    "city": "город",
    "selo": "село",
    "poselok": "посёлок",
    "village": "деревня",
}
_SETTLEMENT_COLOR_WORDS = {
    "фиолетовый", "фиолетовая", "красный", "красная", "синий", "синяя", "зелёный", "зеленый",
    "жёлтый", "желтый", "жёлтая", "желтая", "оранжевый", "голубой", "розовый", "коричневый",
    "чёрный", "черный", "белый", "серый", "золотой", "серебряный", "бирюзовый", "салатовый",
    "бордовый", "изумрудный", "цвет",
}
_SETTLEMENT_STOP_WORDS = {
    "на", "в", "во", "у", "с", "со", "и", "или", "а", "но", "к", "ко", "по", "из", "до",
    "за", "под", "над", "о", "об", "рядом", "между", "около", "возле", "где", "это",
    "цвет", "цветом", "размер", "площадь", "территория", "территории",
}
_SETTLEMENT_DIRECTION_RE = re.compile(
    r"^(?:север|юг|запад|восток|северо|юго|западо|востоко)[\w\-]*$", re.IGNORECASE
)
_SETTLEMENT_NAME_TOKEN_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9][A-Za-zА-Яа-яЁё0-9'’\-.]*")


def _settlement_type_from_word(word: str) -> str:
    low = str(word or "").lower().replace("ё", "е")
    if low.startswith("столиц"):
        return _SETTLEMENT_TYPE_STORAGE["capital"]
    if "пгт" in low:
        return _SETTLEMENT_TYPE_STORAGE["pgt"]
    if low.startswith("город"):
        return _SETTLEMENT_TYPE_STORAGE["city"]
    if low.startswith("сел") or low.startswith("сёл"):
        return _SETTLEMENT_TYPE_STORAGE["selo"]
    if "посел" in low or "посёл" in low:
        return _SETTLEMENT_TYPE_STORAGE["poselok"]
    if low.startswith("дерев"):
        return _SETTLEMENT_TYPE_STORAGE["village"]
    return _SETTLEMENT_TYPE_STORAGE["pgt"]


_SETTLEMENT_ORDINAL_RE = re.compile(
    r"^(?:\d+[-.]?|первое|второе|третье|четвёртое|пятое|шестое|седьмое|восьмое|девятое|десятое)$",
    re.IGNORECASE,
)


def _read_settlement_names(text: str, start: int = 0) -> tuple[list[str], int]:
    """Прочитать одно/несколько имён НП с позиции. Имена разделяются запятыми."""
    names: list[str] = []
    cur: list[str] = []
    i = start
    n = len(text)

    def _flush() -> None:
        if cur:
            names.append(" ".join(cur))
            cur.clear()

    while i < n:
        m = _SETTLEMENT_NAME_TOKEN_RE.match(text, i)
        if not m:
            if text[i] in ",;":
                _flush()
            i += 1
            continue
        tok = m.group(0).strip("'’-.")
        low = tok.lower()
        if _SETTLEMENT_TYPE_WORD_RE.fullmatch(tok.strip(".")):
            break
        if low in _SETTLEMENT_STOP_WORDS or _SETTLEMENT_DIRECTION_RE.match(tok):
            break
        if _SETTLEMENT_ORDINAL_RE.match(tok):
            # Порядковый маркер («3», «третье») — пропускаем, но имя после него читаем
            i = m.end()
            continue
        if tok and tok[0].islower():
            # Имя НП в анкете пишется с заглавной; нижний регистр — конец имени
            break
        if low in _SETTLEMENT_COLOR_WORDS and not cur:
            i = m.end()
            continue
        if tok:
            cur.append(tok)
        i = m.end()
        j = i
        while j < n and text[j] in " \t":
            j += 1
        if j < n and text[j] in ",;":
            _flush()
            i = j + 1
            continue
    _flush()
    cleaned = []
    for name in names:
        name = re.sub(r"\s+", " ", name).strip(" .,-–—:")
        # Ведущий порядковый номер вида «2-» / «3)» / «1.»
        name = re.sub(r"^\d+\s*[).\-–—]\s*", "", name).strip()
        if len(name) < 2 or len(name) > 60:
            continue
        if not re.search(r"[A-Za-zА-Яа-яЁё]", name):
            continue
        if name.lower() in _SETTLEMENT_COLOR_WORDS:
            continue
        if _SETTLEMENT_TYPE_WORD_RE.fullmatch(name):
            continue
        cleaned.append(name)
    return cleaned, i


def _name_before_type(before: str) -> str | None:
    """Имя НП, когда тип стоит после него: 'Треугольник в квадрате - столица'."""
    text = str(before or "")
    # Убрать скобочные пометки (цвет и т.п.) и одиночные скобки
    text = re.sub(r"\([^)]*\)", " ", text)
    text = text.replace("(", " ").replace(")", " ")
    # Ведущая нумерация пункта
    text = re.sub(r"^\s*\d+\s*[).\-–—]?\s*", "", text)
    # Хвостовые разделители перед словом типа
    text = text.strip(" \t:–—-.,")
    # Если осталась конструкция вида «Имя - » — берём всё как имя (предлоги внутри допустимы)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) < 2 or len(text) > 60:
        return None
    # Имя не может быть просто цветом/словом цвета
    if text.lower() in _SETTLEMENT_COLOR_WORDS or text.lower().replace(" цвет", "") in _SETTLEMENT_COLOR_WORDS:
        return None
    if _SETTLEMENT_TYPE_WORD_RE.search(text) and len(text.split()) <= 2:
        return None
    if not re.search(r"[A-Za-zА-Яа-яЁё]", text):
        return None
    return text


def _anketa_settlement_block(text: str) -> str:
    """Выделить блок 'Местоположение и название ... столицы/ПГТ' из анкеты."""
    lines = text.splitlines()
    start_idx = -1
    for idx, line in enumerate(lines):
        low = line.lower().replace("ё", "е")
        if "местоположение" in low and ("назван" in low or "пгт" in low or "столиц" in low):
            start_idx = idx
            break
    if start_idx < 0:
        # Старый формат: пункт 7 без слова «название»
        for idx, line in enumerate(lines):
            low = line.lower().replace("ё", "е")
            if re.match(r"^\s*\d+[.)]?\s*", line) and "местоположение" in low and "столиц" in low:
                start_idx = idx
                break
    if start_idx < 0:
        # Анкета без строки «Местоположение»: строка вида
        # «7. Шапитре-сюр-Форет (столица), Пэ Сити»
        fallback_lines: list[str] = []
        for line in lines:
            low = line.lower().replace("ё", "е")
            if "столиц" in low and (
                "(" in line or "пгт" in low or "," in line or " - " in line or "–" in line
            ):
                fallback_lines.append(line)
        return "\n".join(fallback_lines[:4])
    if start_idx < 0:
        return ""
    head = lines[start_idx]
    if ":" in head:
        block_lines = [head.split(":", 1)[1]]
    else:
        block_lines = [""]
    stop_re = re.compile(
        r"^\s*\d+\s*[.)]?\s*(?:цвет|флаг|ссылк|идеолог|количество|численность|бюджет|"
        r"стабильност|территори|населени|солдат|арми|правител|фио|имя)",
        re.IGNORECASE,
    )
    for line in lines[start_idx + 1: start_idx + 12]:
        if stop_re.match(line):
            break
        block_lines.append(line)
    return "\n".join(block_lines)


def extract_settlements_from_anketa(text: str) -> list[dict[str, str]]:
    """Извлечь населённые пункты из пункта анкеты 'Местоположение и название ...'.

    Возвращает [{'type': 'столица'|'пгт'|..., 'name': ...}, ...] в порядке анкеты.
    Если блок не найден/не распознан — пустой список (вызывающий использует дефолт).
    """
    block = _anketa_settlement_block(text or "")
    if not block.strip():
        return []
    found: list[dict[str, str]] = []
    seen: set[str] = set()

    def _add(stype: str, name: str) -> None:
        name = re.sub(r"\s+", " ", str(name or "")).strip(" .,-–—:")
        if len(name) < 2 or len(name) > 60 or not re.search(r"[A-Za-zА-Яа-яЁё]", name):
            return
        if name.lower() in _SETTLEMENT_COLOR_WORDS or _SETTLEMENT_TYPE_WORD_RE.fullmatch(name):
            return
        key = name.casefold()
        if key in seen:
            return
        seen.add(key)
        found.append({"type": stype, "name": name})

    for raw_line in block.splitlines():
        line = re.sub(r"^\s*(?:\d+\s*[.)\]:\-–—]?\s*|[-*•]\s*)", "", raw_line).strip()
        if not line:
            continue
        type_matches = list(_SETTLEMENT_TYPE_WORD_RE.finditer(line))
        for tm in type_matches:
            stype = _settlement_type_from_word(tm.group(1))
            before = line[: tm.start()]
            after = line[tm.end():]
            in_parens = before.rstrip().endswith("(")
            # Имя ДО типа: «Шапитре-сюр-Форет (столица)» или «Треугольник в квадрате - столица»
            before_name = None
            if in_parens:
                pre = before.rstrip()
                if pre.endswith("("):
                    pre = pre[:-1]
                names_before, _ = _read_settlement_names(pre, max(0, len(pre) - 60))
                if names_before:
                    candidate = names_before[-1]
                    if candidate.casefold() not in _SETTLEMENT_COLOR_WORDS:
                        before_name = candidate
            if not before_name:
                before_name = _name_before_type(before)
            # Имя ПОСЛЕ типа: «Столица: X», «Пгт Бриклиг», «столица - Пи Ин»
            after_names, _ = _read_settlement_names(after, 0)
            if in_parens and before_name:
                # «Имя (столица), Пэ Сити»: имя типа — before; всё после ')' — отдельные НП
                _add(stype, before_name)
                tail = after
                close = tail.find(")")
                if close >= 0:
                    tail = tail[close + 1:]
                extra, _ = _read_settlement_names(tail, 0)
                for nm in extra:
                    _add(_SETTLEMENT_TYPE_STORAGE["pgt"], nm)
            elif after_names:
                # У столицы может быть список через запятую: первое — столица, остальные — ПГТ
                if stype == _SETTLEMENT_TYPE_STORAGE["capital"] and len(after_names) > 1:
                    _add(stype, after_names[0])
                    for nm in after_names[1:]:
                        _add(_SETTLEMENT_TYPE_STORAGE["pgt"], nm)
                else:
                    for nm in after_names:
                        _add(stype, nm)
            elif before_name:
                _add(stype, before_name)
        # Направления: «на северо-западе - Горен» (если типовое слово не покрыло)
        if re.search(r"(?:север|юг|запад|восток)[\w-]*\s*[-–—]\s*[А-ЯA-ZЁ]", line, re.IGNORECASE):
            for dm in re.finditer(
                r"(?:север|юг|запад|восток)[\w-]*\s*[-–—]\s*",
                line,
                re.IGNORECASE,
            ):
                names, _ = _read_settlement_names(line, dm.end())
                for nm in names[:1]:
                    _add(_SETTLEMENT_TYPE_STORAGE["pgt"], nm)
    return found


def parse_anketa_and_create_country(text: str) -> dict[str, Any]:
    """Парсит текст анкеты и создаёт/обновляет страну в countries.
    Извлекает: название, правителя, идеологию, форму правления, солдат, население, бюджет, стабильность, цвет, флаг.
    Возвращает dict с результатом: {ok, country_name, action, message}."""
    import re

    from .db import _connect, get_country_by_name, save_change_log
    from core.military import clamp_army

    text_lower = text.lower()

    if _is_template_post(text):
        return {"ok": False, "country_name": None, "action": "skipped", "message": "Шаблон/инструкция, пропущены"}

    # --- Определяем тип анкеты ---
    atype = _detect_anketa_type(text)
    if atype != "country":
        return {"ok": False, "country_name": None, "action": "error", "message": "Не является анкетой страны"}

    # --- Извлекаем название страны ---
    country_name = _extract_anketa_field(
        text, 1, ["название вашей страны", "название страны"]
    )
    if not country_name:
        for label in ["название вашей страны", "название страны"]:
            country_name = _extract_after_label(text, label)
            if country_name:
                break
    if not country_name:
        # Старый формат без подписей: пункт 1
        country_name = _extract_numbered_item(text, 1)

    if not country_name:
        return {"ok": False, "country_name": None, "action": "error", "message": "Не удалось извлечь название страны"}

    # Очищаем название от мусора и шаблонных префиксов
    country_name = _clean_name(_clean_anketa_field(country_name))

    # Фильтруем шаблонный мусор
    if _is_template_garbage(country_name):
        log.warning("Пропущен шаблонный мусор вместо страны: '%s'", country_name)
        return {"ok": False, "country_name": None, "action": "skipped", "message": "Шаблонный мусор, пропущен"}

    # --- Извлекаем правителя (пункт 6 или ключевые фразы) ---
    ruler = _extract_anketa_field(
        text,
        6,
        [
            "фио руководителя страны",
            "имя руководителя страны",
            "имя руководителя",
            "руководитель страны",
            "фио руководителя",
            "руководитель",
            "правитель",
        ],
    )
    if not ruler:
        ruler = _extract_after_label(text, "имя руководителя страны") or ""
    if not ruler:
        ruler = _extract_numbered_item(text, 6) or ""
    ruler = _clean_anketa_field(ruler)

    # --- Извлекаем форму правления (пункт 2) ---
    government_type = _extract_anketa_field(
        text,
        2,
        ["форма правления государства", "форма правления"],
    )

    # --- Извлекаем цвет ---
    color = _extract_anketa_field(
        text, 0, ["цвет который будет обозначать", "цвет"]
    )
    if not color:
        m = re.search(r"цвет\s*(?:который[^\n:]*)?[:=]\s*([^\n,;.!?]+)", text, re.IGNORECASE)
        if m:
            color = _clean_anketa_field(m.group(1))

    # --- Извлекаем идеологию (пункт 9) ---
    ideology = _extract_anketa_field(
        text,
        9,
        ["идеология вашего государства", "идеология государства", "идеология"],
    )
    if not ideology:
        m = re.search(r"идеологи[яи][^\n:]*[:=]\s*([^\n,;.!?]+)", text, re.IGNORECASE)
        if m:
            ideology = _clean_anketa_field(m.group(1))
    # Заглушки вместо идеологии не сохраняем (в карточке будет «—»)
    if ideology.strip("—–- \t").lower() in ("", "нет", "нет данных", "не указано", "н/д"):
        ideology = ""

    # --- Извлекаем флаг (file_id) ---
    flag_file_id = _extract_anketa_field(text, 0, ["флаг вашей страны", "флажок", "флаг"])
    if not flag_file_id:
        m = re.search(r"флаг\s*[:=]\s*([^\n,;.!?]+)", text, re.IGNORECASE) or re.search(
            r"флаг\s+([A-Za-z0-9_\-]+)", text, re.IGNORECASE
        )
        if m:
            flag_file_id = _clean_anketa_field(m.group(1))

    # Поля, которых нет в текущей схеме БД, но значения очищаем для полноты парсера
    territory = _extract_anketa_field(
        text, 0, ["территория на которой", "территория", "местоположение и название", "местоположение"]
    )
    channel_link = _extract_anketa_field(text, 0, ["ссылка на канал страны", "ссылка на канал"])
    from .news_sources import normalize_channel_ref

    channel_ref = normalize_channel_ref(channel_link)
    _ = territory

    # --- Числовые поля (None = в анкете не указано, брать дефолт/не трогать) ---
    def _extract_with_unit(patterns: list[str]) -> int | None:
        for pat in patterns:
            m = re.search(pat + r"\s*(тыс\w*|млн\w*|миллион\w*|к\b)?", text_lower)
            if not m:
                continue
            try:
                value = int(m.group(1))
            except (TypeError, ValueError):
                continue
            unit = (m.group(2) or "").lower()
            if unit.startswith("тыс") or unit == "к":
                value *= 1000
            elif unit.startswith("млн") or unit.startswith("миллион"):
                value *= 1_000_000
            return value
        return None

    num_after = r"\w*[^\n:]*:\s*(\d+)"
    population = _extract_int_by_patterns(text_lower, [
        rf"населен{num_after}", rf"граждан{num_after}", rf"жител{num_after}",
    ])
    soldiers = _extract_int_by_patterns(text_lower, [
        rf"солдат{num_after}", rf"арми{num_after}", rf"пехот{num_after}",
    ])
    budget = _extract_with_unit([
        rf"бюджет{num_after}", rf"казн{num_after}",
    ])
    stability = _extract_int_by_patterns(text_lower, [rf"стабильност{num_after}"])
    if stability is not None:
        stability = min(100, stability)

    # Населённые пункты из пункта анкеты «Местоположение и название ...»
    anketa_settlements = extract_settlements_from_anketa(text)

    conn = _connect()
    try:
        existing = get_country_by_name(country_name)
        if not existing:
            # Регистронезависимый поиск без учёта пунктуации
            norm_name = _norm_name_key(country_name)
            all_countries = get_active_countries()
            for c in all_countries:
                cn = c["name"] if c["name"] else ""
                if _norm_name_key(cn) == norm_name and norm_name:
                    existing = c
                    country_name = cn  # Используем точное название из БД
                    break

        if existing:
            # Обновляем поля
            updates = []
            now_iso = _now_iso()
            if ruler:
                conn.execute("UPDATE countries SET ruler = ? WHERE name = ?", (ruler, country_name))
                updates.append("ruler")
            if color:
                conn.execute("UPDATE countries SET color = ? WHERE name = ?", (color, country_name))
                updates.append("color")
            if flag_file_id:
                conn.execute("UPDATE countries SET flag_file_id = ? WHERE name = ?", (flag_file_id, country_name))
                updates.append("flag_file_id")
            if channel_ref:
                conn.execute(
                    "UPDATE countries SET channel_link = ? WHERE name = ?",
                    (channel_ref, country_name),
                )
                updates.append("channel_link")
            if ideology:
                conn.execute("UPDATE countries SET ideology = ? WHERE name = ?", (ideology, country_name))
                updates.append("ideology")
            if government_type:
                # В текущей схеме нет government_type — сохраняем форму правления в party
                conn.execute("UPDATE countries SET party = ? WHERE name = ?", (government_type, country_name))
                updates.append("party")
            # Числовые поля обновляем только если в анкете указаны явно
            eff_population = (
                population
                if population is not None
                else int(existing.get("population", 0) or 0)
            )
            eff_army = (
                soldiers
                if soldiers is not None
                else int(existing.get("army_infantry", 0) or 0)
            )
            army_data = clamp_army(
                {
                    "population": eff_population,
                    "soldiers": eff_army,
                    "war_support": existing.get("war_support", 50),
                    "happiness": existing.get("happiness", 50),
                }
            )
            clamped_army = int(army_data.get("army_infantry", eff_army) or 0)
            if population is not None:
                conn.execute("UPDATE countries SET population = ? WHERE name = ?", (str(population), country_name))
                updates.append("population")
            if soldiers is not None or clamped_army != int(existing.get("army_infantry", 0) or 0):
                conn.execute("UPDATE countries SET army_infantry = ? WHERE name = ?", (str(clamped_army), country_name))
                updates.append("army_infantry")
            if budget is not None:
                conn.execute("UPDATE countries SET budget = ? WHERE name = ?", (str(budget), country_name))
                updates.append("budget")
            if stability is not None:
                conn.execute("UPDATE countries SET stability = ? WHERE name = ?", (str(stability), country_name))
                updates.append("stability")
            # Названия НП из анкеты: обновляем только если сейчас стоит дефолтный
            # стартовый набор (Столица/ПГТ 1/ПГТ 2) или список пуст — ручные правки не трогаем.
            if anketa_settlements:
                try:
                    from core.population import (
                        calculate_capacity_from_settlements,
                        parse_settlements,
                    )

                    current = parse_settlements(existing.get("settlements_json"))
                    default_names = {"столица", "пгт 1", "пгт 2"}
                    current_names = {
                        str(s.get("name") or "").strip().casefold()
                        for s in current if isinstance(s, dict)
                    }
                    is_default = (not current) or current_names <= default_names
                    if is_default:
                        settlements_json = json.dumps(anketa_settlements, ensure_ascii=False)
                        new_cap = int(calculate_capacity_from_settlements(settlements_json) or 0)
                        conn.execute(
                            "UPDATE countries SET settlements_json = ?, population_capacity = ? WHERE name = ?",
                            (settlements_json, new_cap, country_name),
                        )
                        updates.append("settlements_json")
                except Exception as e:  # noqa: BLE001
                    log.warning("Анкета: не удалось обновить НП для %s: %s", country_name, e)

            conn.execute(
                "UPDATE countries SET status = 'active', updated_at = ? WHERE name = ?",
                (now_iso, country_name),
            )
            conn.commit()

            return {
                "ok": True,
                "country_name": country_name,
                "action": "updated",
                "message": f"Страна обновлена: {', '.join(updates) if updates else 'без изменений'}",
            }
        else:
            # Создаём новую страну со стартовыми значениями (ТЗ: 120 / 50 / 100000 / 70 / active)
            new_population = max(0, population if population is not None else 120)
            new_soldiers = soldiers if soldiers is not None else 50
            new_soldiers = max(0, min(int(new_soldiers), 50, max(0, int(new_population) - 1)))
            new_budget = budget if budget is not None else 100000
            new_stability = stability if stability is not None else 70
            from core.population import (
                START_CAPACITY,
                calculate_capacity_from_settlements,
                start_settlements_json,
            )
            if anketa_settlements:
                start_settlements = json.dumps(anketa_settlements, ensure_ascii=False)
                start_capacity = int(calculate_capacity_from_settlements(start_settlements) or START_CAPACITY)
            else:
                start_capacity = START_CAPACITY
                start_settlements = start_settlements_json()
            now_iso = _now_iso()
            conn.execute(
                """INSERT INTO countries
                   (name, status, ruler, party, color, flag_file_id, channel_link, ideology, population, population_capacity, settlements_json, army_infantry, budget, stability, created_at, updated_at)
                   VALUES (?, 'active', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (country_name, ruler, government_type, color, flag_file_id, channel_ref, ideology, new_population, start_capacity, start_settlements, new_soldiers, new_budget, new_stability, now_iso, now_iso),
            )
            from core.economy import (
                START_NUM_FACTORIES,
                START_NUM_MIL_FACTORIES,
                start_industry_json,
                calculate_factory_income,
                calculate_daily_income,
                calculate_income_bonus,
                calculate_stability_income_bonus,
            )

            try:
                stability_f = float(new_stability or 70)
                bonus = calculate_income_bonus(0, stability_f)
                daily_income = calculate_daily_income(
                    int(new_population or 0),
                    1.0,
                    calculate_factory_income(START_NUM_FACTORIES, bonus),
                    0,
                    0,
                    stability_bonus=calculate_stability_income_bonus(stability_f),
                )
            except Exception:  # noqa: BLE001
                daily_income = 0
            conn.execute(
                "UPDATE countries SET num_factories = ?, num_military_factories = ?, "
                "industry_json = ?, expenses_daily = ?, income_daily = ? WHERE name = ?",
                (
                    START_NUM_FACTORIES,
                    START_NUM_MIL_FACTORIES,
                    start_industry_json(),
                    int(new_soldiers or 0) * 5,
                    daily_income,
                    country_name,
                ),
            )
            conn.commit()

            save_change_log(
                country_name=country_name,
                content=f"Страна создана из анкеты (userbot импорт). pop={new_population}, army={new_soldiers}, budget={new_budget}, stability={new_stability}",
                event_type="country_created_from_application",
            )
            return {
                "ok": True,
                "country_name": country_name,
                "action": "created",
                "message": f"Страна '{country_name}' создана",
            }
    except Exception as e:  # noqa: BLE001
        log.exception("Ошибка создания страны '%s': %s", country_name, e)
        return {"ok": False, "country_name": country_name, "action": "error", "message": str(e)}
    finally:
        conn.close()


def parse_anketa_and_create_faction(text: str) -> dict[str, Any]:
    """Парсит текст анкеты группировки и создаёт запись в factions.
    Извлекает: название, описание.
    Возвращает dict с результатом: {ok, faction_name, action, message}."""
    import re

    text_lower = text.lower()

    if _is_template_post(text):
        return {"ok": False, "faction_name": None, "action": "skipped", "message": "Шаблон/инструкция, пропущены"}

    # --- Определяем тип анкеты ---
    atype = _detect_anketa_type(text)
    if atype != "faction":
        return {"ok": False, "faction_name": None, "action": "error", "message": "Не является анкетой группировки"}

    # --- Извлекаем название группировки ---
    prefix = _clean_name(_extract_after_label(text, "префикс группировки") or "")
    title = _clean_name(_extract_after_label(text, "название группировки и полное звучание") or "")
    if not title:
        title = _clean_name(_extract_after_label(text, "название группировки") or "")
    if prefix and title:
        if prefix.lower() in title.lower():
            faction_name = title
        else:
            faction_name = f"{prefix} {title}"
    else:
        faction_name = title or prefix

    if not faction_name:
        return {"ok": False, "faction_name": None, "action": "error", "message": "Не удалось извлечь название группировки"}

    # Очищаем название от мусора
    faction_name = _clean_name(faction_name)

    # Фильтруем шаблонный мусор и мусорные группировки (Block 3)
    if _is_template_garbage(faction_name) or _is_garbage_faction(faction_name):
        log.warning("Пропущена мусорная группировка из анкеты: '%s'", faction_name)
        return {"ok": False, "faction_name": None, "action": "skipped", "message": "Мусорная группировка, пропущена"}

    # Block 3: требовать префикс + название + командир + страна базирования
    commander = _clean_name(_extract_after_label(text, "позывной командира") or "")
    if not commander:
        commander = _clean_name(_extract_after_label(text, "командир") or "")
    if not commander:
        commander = _clean_name(_extract_after_label(text, "лидер") or "")
    base_country = _clean_name(_extract_after_label(text, "страна базирования") or "")
    if not base_country:
        base_country = _clean_name(_extract_after_label(text, "базирование") or "")
    missing_fields = _is_incomplete_faction_anketa(prefix, title, commander, base_country)
    if missing_fields:
        log.warning("Анкета группировки '%s' отклонена: не хватает %s", faction_name, ", ".join(missing_fields))
        return {
            "ok": False,
            "faction_name": None,
            "action": "skipped",
            "message": "Анкета группировки неполная: нужны " + ", ".join(missing_fields),
        }

    # --- Извлекаем описание ---
    description = ""
    m = re.search(r"описание\s*[:=]\s*([^\n,;.!?]+)", text_lower)
    if m:
        description = _clean_value(m.group(1).strip())

    from .db import _connect, save_change_log
    conn = _connect()
    try:
        existing = conn.execute(
            "SELECT id, strength FROM factions WHERE name = ?", (faction_name,)
        ).fetchone()

        if not existing:
            # Регистронезависимый поиск без учёта пунктуации
            norm_name = _norm_name_key(faction_name)
            all_factions = conn.execute("SELECT id, name AS faction_name FROM factions").fetchall()
            for f in all_factions:
                fn = f["faction_name"] if f["faction_name"] else ""
                if _norm_name_key(fn) == norm_name and norm_name:
                    existing = f
                    faction_name = fn  # Используем точное название из БД
                    break

        if existing:
            # Обновляем описание если указано
            updates = []
            if description:
                conn.execute("UPDATE factions SET description = ? WHERE id = ?", (description, existing["id"]))
                updates.append("description")
            conn.commit()
            return {
                "ok": True,
                "faction_name": faction_name,
                "action": "updated",
                "message": f"Группировка обновлена: {', '.join(updates) if updates else 'без изменений'}",
            }
        else:
            # Создаём новую группировку
            from datetime import timezone
            from datetime import datetime
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            conn.execute(
                """INSERT INTO factions (name, strength, budget, status, description, created_at,
                       commander, base_country, base)
                   VALUES (?, 10, 30000, 'active', ?, ?, ?, ?, ?)""",
                (
                    faction_name,
                    description or f"Группировка '{faction_name}'",
                    now,
                    commander,
                    base_country,
                    base_country,
                ),
            )
            conn.commit()
            save_change_log(
                country_name=None,
                content=f"Группировка создана из анкеты: '{faction_name}' (strength=10, budget=30000)",
                event_type="faction_created",
            )
            return {
                "ok": True,
                "faction_name": faction_name,
                "action": "created",
                "message": f"Группировка '{faction_name}' создана",
            }
    except Exception as e:  # noqa: BLE001
        log.exception("Ошибка создания группировки '%s': %s", faction_name, e)
        return {"ok": False, "faction_name": faction_name, "action": "error", "message": str(e)}
    finally:
        conn.close()


async def process_applications(bot: Bot) -> dict[str, int]:
    """Обрабатывает необработанные сообщения из темы анкет.
    ИИ определяет принято/отклонено. При принятии — создаёт страну в БД.
    Также читает pending_news от userbot (thread_id=ANKETA_TOPIC_ID) и парсит их.
    Возвращает статистику: {принято, отклонено, неизвестно, ошибок}."""
    stats = {"принято": 0, "отклонено": 0, "неизвестно": 0, "ошибок": 0}

    # Удаляем ошибочные записи из factions, которые на самом деле страны
    removed = cleanup_wrong_factions()
    if removed:
        log.info("Очищено ошибочных записей factions (на самом деле страны): %d", removed)
    repaired = _repair_faction_names()
    if repaired:
        log.info("Исправлены имена группировок после старого парсера: %d", repaired)

    # 1. Читаем из topic_queue (ручная обработка админом) — все пачки до опустошения
    for _batch_no in range(10000):
        items = get_unprocessed_by_topic(TOPIC_APPLICATIONS, limit=100)
        if not items:
            break
        for item in items:
            qid = item["id"]
            text = item["content"]
            try:
                if _is_template_post(text):
                    log.debug("Очередь анкет: шаблон/инструкция пропущены id=%s", qid)
                    mark_topic_message_processed(qid)
                    continue
                verdict = await check_application_with_ai(text)
                status = verdict.get("status", "неизвестно")
                country_name = verdict.get("country_name")
                ruler = verdict.get("ruler")

                # Fallback: если LLM не определил статус, пробуем ключевые слова
                if status == "неизвестно":
                    fallback = check_application_fallback(text)
                    if fallback.get("status") != "неизвестно":
                        log.info("Fallback распознал анкету: %s", fallback)
                        status = fallback["status"]
                        country_name = fallback.get("country_name")
                        ruler = fallback.get("ruler")

                if status == "принято" and country_name:
                    # Определяем тип: страна или группировка
                    atype = _detect_anketa_type(text)

                    if atype == "faction":
                        result = parse_anketa_and_create_faction(text)
                        if result["ok"]:
                            log.info(
                                "Анкета принята: группировка '%s' %s (%s)",
                                result["faction_name"], result["action"], result["message"],
                            )
                            stats["принято"] += 1
                        else:
                            log.error("Не удалось создать группировку '%s': %s", country_name, result["message"])
                            stats["ошибок"] += 1
                    else:
                        # Проверяем, не существует ли уже такая страна
                        existing = get_country_by_name(country_name)
                        if existing:
                            log.warning("Страна '%s' уже существует в БД, пропускаем", country_name)
                            mark_topic_message_processed(qid)
                            stats["неизвестно"] += 1
                            continue

                        # Создаём страну через прямой SQL (парсим все поля из текста)
                        result = parse_anketa_and_create_country(text)
                        if result["ok"]:
                            log.info("Анкета принята: страна '%s' создана (%s)", country_name, result["message"])
                            stats["принято"] += 1
                        else:
                            log.error("Не удалось создать страну '%s': %s", country_name, result["message"])
                            stats["ошибок"] += 1
                elif status == "отклонено":
                    log.info("Анкета отклонена ИИ: %s", text[:100])
                    stats["отклонено"] += 1
                else:
                    log.info("Анкета: статус不明 (%s), пропускаем: %s", status, text[:100])
                    stats["неизвестно"] += 1

                mark_topic_message_processed(qid)
            except Exception as e:  # noqa: BLE001
                log.exception("Ошибка обработки анкеты id=%s: %s", qid, e)
                mark_topic_message_processed(qid)
                stats["ошибок"] += 1

    # 2. Читаем pending_news от userbot (thread_id=ANKETA_TOPIC_ID, country_name IS NULL) — все пачки
    from .db import get_pending_news_by_topic_null_country, mark_news_processed as mark_pending_processed

    for _batch_no in range(10000):
        pending = get_pending_news_by_topic_null_country(ANKETA_TOPIC_ID, limit=100)
        if not pending:
            break
        seen_anketa_keys: set[tuple] = set()
        progressed = False
        for news in pending:
            news_id = news["id"]
            text = news["content"] or ""
            msg_key = (news.get("chat_id"), news.get("thread_id"), news.get("message_id"))
            if news.get("message_id") is not None:
                if msg_key in seen_anketa_keys:
                    mark_pending_processed(news_id)
                    progressed = True
                    continue
                seen_anketa_keys.add(msg_key)
            try:
                if _is_template_post(text):
                    log.debug("Userbot анкета: шаблон/инструкция пропущены id=%s", news_id)
                    mark_pending_processed(news_id)
                    progressed = True
                    continue
                # Определяем тип анкеты: страна или группировка
                atype = _detect_anketa_type(text)
                if atype == "unknown":
                    # Обычные сообщения/вердикты/оффтоп в теме анкет — не ошибка
                    log.debug("Userbot анкета: не анкета, пропущено id=%s", news_id)
                    mark_pending_processed(news_id)
                    progressed = True
                    continue

                if atype == "faction":
                    result = parse_anketa_and_create_faction(text)
                    if result["ok"]:
                        log.info(
                            "Userbot анкета: группировка '%s' %s (%s)",
                            result["faction_name"], result["action"], result["message"],
                        )
                        stats["принято"] += 1
                    elif result.get("action") == "skipped":
                        log.debug("Userbot анкета: пропущено (%s)", result["message"])
                    else:
                        log.warning("Userbot анкета: не удалось распарсить группировку: %s", result["message"])
                        stats["ошибок"] += 1
                else:
                    result = parse_anketa_and_create_country(text)
                    if result["ok"]:
                        log.info("Userbot анкета: страна '%s' %s (%s)", result["country_name"], result["action"], result["message"])
                        stats["принято"] += 1
                    elif result.get("action") == "skipped":
                        log.debug("Userbot анкета: пропущено (%s)", result["message"])
                    else:
                        log.warning("Userbot анкета: не удалось распарсить: %s", result["message"])
                        stats["ошибок"] += 1
                mark_pending_processed(news_id)
                progressed = True
            except Exception as e:  # noqa: BLE001
                log.exception("Ошибка обработки userbot анкеты id=%s: %s", news_id, e)
                mark_pending_processed(news_id)
                stats["ошибок"] += 1
                progressed = True
        if not progressed:
            break

    # Удаляем ошибочные faction-записи, которые turned out to be countries
    removed = cleanup_wrong_factions()
    if removed:
        log.info("Очищено ошибочных записей factions (на самом деле страны): %d", removed)

    return stats


# ---------------------------------------------------------------------------
# ОБРАБОТКА НОВОСТЕЙ (создание карточек стран)
# ---------------------------------------------------------------------------

async def process_news_from_queue(bot: Bot) -> int:
    """Переносит необработанные новости из темы новостей в pending_news,
    откуда их подхватит process_pending_news (извлечение событий + карточки стран)."""
    from .db import get_active_countries, save_pending_news
    from .news_sources import is_untrusted_news_source

    processed = 0
    for _batch_no in range(10000):
        items = get_unprocessed_by_topic(TOPIC_NEWS_COUNTRIES, limit=50)
        if not items:
            break
        for item in items:
            qid = item["id"]
            text = item["content"]
            try:
                sender_id = item.get("sender_id")
                sender_chat_id = item.get("sender_chat_id")
                sender_chat_username = item.get("sender_chat_username")
                if is_untrusted_news_source(sender_id, sender_chat_id, sender_chat_username):
                    log.warning(
                        "Новость из topic_queue id=%s отклонена: недоверенный источник "
                        "(sender_id=%s, sender_chat_id=%s, username=%s)",
                        qid, sender_id, sender_chat_id, sender_chat_username,
                    )
                    mark_topic_message_processed(qid)
                    continue

                # Пробуем определить страну по названию/алиасу в тексте
                countries = get_active_countries()
                found_countries = _find_countries_in_text(text, countries)
                country_name = found_countries[0] if found_countries else None

                save_pending_news(
                    country_name=country_name,
                    content=text,
                    message_id=item["message_id"],
                    chat_id=item.get("chat_id") or TARGET_CHAT_ID,
                    thread_id=item.get("thread_id") or TOPIC_NEWS_COUNTRIES,
                    sender_id=sender_id,
                    sender_chat_id=sender_chat_id,
                    sender_chat_username=sender_chat_username,
                )
                mark_topic_message_processed(qid)
                processed += 1
            except Exception as e:  # noqa: BLE001
                log.exception("Ошибка переноса новости из очереди id=%s: %s", qid, e)
                mark_topic_message_processed(qid)

    return processed


# ---------------------------------------------------------------------------
# ОБЩАЯ ОБРАБОТКА ВСЕХ ТЕМ (вызывается админ-командой)
# ---------------------------------------------------------------------------

# Карточки (126109/172865) НЕ импортируются в pending_news — только публикация/редактирование
NEWS_TOPICS = {
    TOPIC_NEWS_COUNTRIES,
}


async def process_all_topics(bot: Bot) -> dict[str, Any]:
    """Запускает обработку всех тем: анкеты + новости (карточки стран).
    Собирает сообщения из topic_queue по всем настроенным темам,
    обрабатывает батчами по 10-15 через LLM, применяет события к БД.
    Возвращает сводную статистику: processed_messages, updated_countries,
    applications_stats."""
    from .db import (
        get_unprocessed_by_topic,
        save_pending_news,
        mark_topic_message_processed,
        get_active_countries,
    )

    total_processed = 0
    total_updated = 0
    app_stats = {"принято": 0, "отклонено": 0, "неизвестно": 0, "ошибок": 0}

    # 1. Обрабатываем анкеты (тема анкет) — ИИ проверяет принято/отклонено
    if TOPIC_APPLICATIONS:
        app_stats = await process_applications(bot)
        total_processed += sum(app_stats.values())

    # 2. Собираем все необработанные сообщения из новостных тем в pending_news (все пачки)
    from .news_sources import is_untrusted_news_source

    for topic_id in NEWS_TOPICS:
        if not topic_id:
            continue
        for _batch_no in range(10000):
            items = get_unprocessed_by_topic(topic_id, limit=200)
            if not items:
                break
            for item in items:
                qid = item["id"]
                text = item["content"]
                try:
                    sender_id = item.get("sender_id")
                    sender_chat_id = item.get("sender_chat_id")
                    sender_chat_username = item.get("sender_chat_username")
                    if is_untrusted_news_source(sender_id, sender_chat_id, sender_chat_username):
                        log.warning(
                            "Новость из topic_queue id=%s отклонена: недоверенный источник "
                            "(sender_id=%s, sender_chat_id=%s, username=%s)",
                            qid, sender_id, sender_chat_id, sender_chat_username,
                        )
                        mark_topic_message_processed(qid)
                        continue

                    # Определяем страну по названию/алиасу в тексте
                    countries = get_active_countries()
                    found_countries = _find_countries_in_text(text, countries)
                    country_name = found_countries[0] if found_countries else None

                    save_pending_news(
                        country_name=country_name,
                        content=text,
                        message_id=item["message_id"],
                        chat_id=item.get("chat_id") or TARGET_CHAT_ID,
                        thread_id=item.get("thread_id") or topic_id,
                        sender_id=sender_id,
                        sender_chat_id=sender_chat_id,
                        sender_chat_username=sender_chat_username,
                    )
                    mark_topic_message_processed(qid)
                    total_processed += 1
                except Exception as e:  # noqa: BLE001
                    log.exception("Ошибка переноса новости из очереди id=%s: %s", qid, e)
                    mark_topic_message_processed(qid)

    # 3. Обрабатываем pending_news батчами по 15 через LLM (все пачки, без обрезания)
    batch_size = 15
    exclude_ids: set[int] = set()
    for _ in range(100000):
        batch_stats: dict[str, Any] = {}
        try:
            processed, updated = await process_pending_news(
                bot, batch_size=batch_size, thread_id=NEWS_TOPIC_ID,
                stats=batch_stats, exclude_ids=exclude_ids,
            )
        except Exception as e:  # noqa: BLE001
            log.exception("Ошибка батчевой обработки pending_news: %s", e)
            break
        for eid in batch_stats.get("error_ids") or []:
            exclude_ids.add(int(eid))
        batch_errors = int(batch_stats.get("errors", 0) or 0)
        total_processed += int(batch_stats.get("processed", processed) or 0)
        total_updated += updated
        if processed == 0 and batch_errors == 0:
            break
        if processed == 0 and batch_errors > 0 and not (batch_stats.get("error_ids") or []):
            break

    return {
        "processed_messages": total_processed,
        "updated_countries": total_updated,
        "applications": app_stats,
    }


async def reimport_history_after_wipe() -> dict[str, int | str]:
    """Сбрасывает прогресс импорта (last_message_id) и переимпортирует историю
    ТОЛЬКО тем анкет (65885) и войн (83064) с даты вайпа (WIPE_DATE).
    Новости (65881) не трогаем — их проверяет кнопка «Проверить все новости».
    Карточки (126109/172865) не импортируются."""
    from .db import count_pending_news, _connect

    reimport_topics = [
        int(t) for t in (ANKETA_TOPIC_ID, TOPIC_WARS) if t
    ]
    cleared_queue = 0
    cleared_pending = 0
    cleared_state = 0
    conn = _connect()
    try:
        if reimport_topics:
            placeholders = ",".join("?" for _ in reimport_topics)
            cur = conn.execute(
                f"DELETE FROM topic_queue WHERE topic_id IN ({placeholders})",
                reimport_topics,
            )
            cleared_queue = cur.rowcount or 0
            cur = conn.execute(
                f"DELETE FROM pending_news WHERE thread_id IN ({placeholders})",
                reimport_topics,
            )
            cleared_pending = cur.rowcount or 0
            conn.commit()
    finally:
        conn.close()
    for topic_id in reimport_topics:
        cleared_state += reset_import_state(topic_id)
    log.info(
        "Переимпорт после вайпа (анкеты/войны): очищено topic_queue=%s, pending_news=%s, import_state=%s",
        cleared_queue,
        cleared_pending,
        cleared_state,
    )

    # Запускаем импорт через userbot (он уже фильтрует по WIPE_DATE)
    if userbot.client is None:
        log.warning("Userbot не настроен — не удалось переимпортировать историю")
        pending_count = count_pending_news()
        return {
            "success": False,
            "pending_after_import": pending_count,
            "imported": 0,
            "duplicates": 0,
            "skipped": 0,
            "cleared_queue": cleared_queue,
            "cleared_pending": cleared_pending,
            "cleared_state": cleared_state,
            "reason": "userbot not configured",
        }

    # Импортируем историю только для тем анкет и войн
    total_imported = 0
    total_duplicates = 0
    total_skipped = 0
    for topic_id, topic_name in USERBOT_TOPICS.items():
        if not topic_id or int(topic_id) not in reimport_topics:
            continue
        try:
            stats = await userbot._import_topic_history(topic_id, topic_name)
            total_imported += int(stats.get("imported", 0) or 0)
            total_duplicates += int(stats.get("duplicates", 0) or 0)
            total_skipped += int(stats.get("skipped", 0) or 0)
        except Exception as e:  # noqa: BLE001
            log.exception("Ошибка переимпорта темы %s: %s", topic_name, e)

    # Считаем, сколько всего в pending_news после импорта
    pending_count = count_pending_news()
    log.info(
        "Переимпорт после вайпа завершён: новых=%s, пропущено (уже есть)=%s, "
        "до вайпа=%s, pending_news=%s",
        total_imported,
        total_duplicates,
        total_skipped,
        pending_count,
    )

    return {
        "success": True,
        "pending_after_import": pending_count,
        "imported": total_imported,
        "duplicates": total_duplicates,
        "skipped": total_skipped,
        "cleared_queue": cleared_queue,
        "cleared_pending": cleared_pending,
        "cleared_state": cleared_state,
        "reason": None,
    }


# ---------------------------------------------------------------------------
# АДМИН-КОМАНДА: ручной запуск обработки тем
# ---------------------------------------------------------------------------

@router.message(F.text == "/обработать")
async def cmd_process_topics(message: Message, bot: Bot) -> None:
    """Ручной запуск обработки тем: анкеты (ИИ-проверка) + новости (карточки стран)."""
    if message.from_user.id != ADMIN_ID:
        await message.answer("❌ Доступ только для администратора.")
        return

    status_msg = await message.answer(
        "🔄 Запускаю обработку тем...\n"
        "• Анкеты: ИИ-проверка (принято / отклонено)\n"
        "• Новости: извлечение событий и создание карточек стран",
        parse_mode=ParseMode.HTML,
    )

    try:
        result = await process_all_topics(bot)

        app = result["applications"]
        lines = [
            "<b>✅ Обработка всех тем завершена</b>",
            "",
            f"<b>Обработано сообщений:</b> {result['processed_messages']}",
            f"<b>Обновлено стран:</b> {result['updated_countries']}",
            "",
            "<b>Анкеты:</b>",
            f"• Принято: {app['принято']}",
            f"• Отклонено: {app['отклонено']}",
            f"• Неизвестно: {app['неизвестно']}",
            f"• Ошибок: {app['ошибок']}",
        ]

        await status_msg.edit_text(
            "\n".join(lines),
            parse_mode=ParseMode.HTML,
        )
    except Exception as e:  # noqa: BLE001
        log.exception("Ошибка при обработке тем: %s", e)
        await status_msg.edit_text(
            f"❌ Ошибка при обработке тем: {e}",
            parse_mode=ParseMode.HTML,
        )


# ---------------------------------------------------------------------------
# АДМИН-КНОПКА: callback для обработки тем из админ-панели
# ---------------------------------------------------------------------------

async def admin_process_topics_callback(cb, bot: Bot) -> None:
    """Обработка нажатия кнопки 'Обработать темы' в админ-панели."""
    if cb.from_user.id != ADMIN_ID:
        await cb.answer("❌ Только для админа.", show_alert=True)
        return

    await cb.answer("Запускаю обработку тем...")
    try:
        result = await process_all_topics(bot)

        app = result["applications"]
        text = (
            "<b>✅ Обработка тем завершена</b>\n\n"
            "<b>Анкеты:</b>\n"
            f"• Принято: {app['принято']}\n"
            f"• Отклонено: {app['отклонено']}\n"
            f"• Неизвестно: {app['неизвестно']}\n"
            f"• Ошибок: {app['ошибок']}\n\n"
            f"<b>Обработано сообщений:</b> {result.get('processed_messages', 0)}\n"
            f"<b>Обновлено стран:</b> {result.get('updated_countries', 0)}"
        )
        try:
            await cb.message.edit_text(text, parse_mode=ParseMode.HTML)
        except Exception:
            await cb.message.answer(text, parse_mode=ParseMode.HTML)
    except Exception as e:  # noqa: BLE001
        log.exception("Ошибка обработки тем через кнопку: %s", e)
        await cb.answer(f"❌ Ошибка: {e}", show_alert=True)


# ---------------------------------------------------------------------------
# Block 5: обработка темы войн/вердов (83064) и 2-часовой обход всех тем
# ---------------------------------------------------------------------------

def _war_extract_deltas(text: str) -> dict[str, int]:
    """Извлекает из сводки/приказа только явные числовые итоги боя/потери.
    Без самоверда: если чисел нет — возвращает пустой dict (будет note)."""
    import re

    lower = str(text or "").lower().replace("ё", "е")
    deltas: dict[str, int] = {}

    # --- Армия (потери/пополнение) ---
    army_patterns = (
        r"(?:потер[а-яё]*|погиб[а-яё]*|убит[а-яё]*|лишил[а-яё]*|дезертир[а-яё]*)[^.\n]{0,40}?(\d{1,6})\s*(?:солдат|бойц[а-яё]*|военнослужащ[а-яё]*|новобранц[а-яё]*)",
        r"(\d{1,6})\s*(?:солдат|бойц[а-яё]*|военнослужащ[а-яё]*)[^.\n]{0,30}?(?:потер|погиб|убит|дезертир)",
        r"(?:арми[а-яё]*|войск[а-яё]*)[^.\n]{0,25}?(?:потер[а-яё]*|погиб[а-яё]*|убит[а-яё]*|сократ[а-яё]*|уменьш[а-яё]*)[^.\n]{0,15}?(\d{1,6})",
    )
    for pat in army_patterns:
        m = re.search(pat, lower, re.I)
        if m:
            try:
                v = abs(int(m.group(1)))
            except (TypeError, ValueError):
                v = 0
            if v > 0:
                deltas["army_infantry"] = -v
                break
    if "army_infantry" not in deltas:
        m = re.search(r"арми[а-яё]*\s*[:=]?\s*([+-]\s*\d{1,6})", lower)
        if m:
            try:
                v = int(m.group(1).replace(" ", ""))
            except ValueError:
                v = 0
            if v:
                deltas["army_infantry"] = v
        else:
            m = re.search(r"арми[а-яё]*[^.\n]{0,20}?(увелич|пополн|прибыл)[^.\n]{0,15}?(\d{1,6})", lower)
            if m:
                deltas["army_infantry"] = abs(int(m.group(2)))

    # --- Население (потери/прирост) ---
    pop_patterns = (
        r"(?:потер[а-яё]*|погиб[а-яё]*|убит[а-яё]*|лишил[а-яё]*)[^.\n]{0,40}?(\d{1,6})\s*(?:жител[а-яё]*|мирн[а-яё]*|человек|населени[а-яё]*)",
        r"(\d{1,6})\s*(?:жител[а-яё]*|мирн[а-яё]*|человек)[^.\n]{0,30}?(?:потер|погиб|убит)",
        r"населени[а-яё]*[^.\n]{0,25}?(?:потер[а-яё]*|уменьш[а-яё]*|сократ[а-яё]*)[^.\n]{0,15}?(\d{1,6})",
    )
    for pat in pop_patterns:
        m = re.search(pat, lower, re.I)
        if m:
            try:
                v = abs(int(m.group(1)))
            except (TypeError, ValueError):
                v = 0
            if v > 0:
                deltas["population"] = -v
                break
    if "population" not in deltas:
        m = re.search(r"населени[а-яё]*\s*[:=]?\s*([+-]\s*\d{1,6})", lower)
        if m:
            try:
                v = int(m.group(1).replace(" ", ""))
            except ValueError:
                v = 0
            if v:
                deltas["population"] = v

    # --- Стабильность ---
    m = re.search(r"стабильност[а-яё]*([^.\n]{0,45})", lower)
    if m:
        tail = m.group(1)
        num = re.search(r"([+-]?\s*\d{1,3})", tail)
        if num:
            raw_num = num.group(1).replace(" ", "")
            try:
                val = int(raw_num)
            except ValueError:
                val = 0
            if val != 0:
                if re.search(r"сниз|упал|уменьш|потер|обвал|минус|[-–—]", tail[: num.start() + 1]):
                    val = -abs(val) if not raw_num.startswith("+") else val
                elif re.search(r"вырос|увелич|повыс|плюс|\+", tail[: num.start() + 1]):
                    val = abs(val)
                deltas["stability"] = max(-100, min(100, val))

    return deltas


async def _apply_war_report(text: str) -> tuple[bool, str | None]:
    """Применяет распознаваемые итоги боя/потери; иначе сохраняет note. Без самоверда."""
    from .db import update_country_field_by_id

    countries = _find_countries_in_text(text)
    country_name = countries[0] if countries else None
    deltas = _war_extract_deltas(text)
    if not country_name or not deltas:
        save_change_log(
            country_name=country_name,
            content=f"[war_note] {str(text)[:500]}",
            event_type="note",
            field="war",
            reason="war_note",
        )
        return True, country_name

    country = get_country_by_name(country_name)
    if not country:
        save_change_log(
            country_name=country_name,
            content=f"[war_note] Страна не найдена в БД: {str(text)[:500]}",
            event_type="note",
            field="war",
            reason="war_note",
        )
        return True, country_name

    cid = int(country["id"])
    parts: list[str] = []
    for field, delta in deltas.items():
        if not delta:
            continue
        try:
            cur = float(country.get(field) or 0)
        except (TypeError, ValueError):
            cur = 0.0
        if field == "stability":
            new_val: float | int = round(max(0.0, min(100.0, cur + float(delta))), 2)
            if new_val == cur:
                continue
        else:
            new_val = max(0, int(round(cur)) + int(delta))
            if new_val == int(round(cur)):
                continue
            cur = int(round(cur))
        ok, _ = update_country_field_by_id(cid, field, str(new_val), admin_id=None)
        if ok:
            parts.append(f"{field}: {cur} -> {new_val}")
            save_change_log(
                country_name=country_name,
                content=(
                    f"[war_result] {field}: {cur} → {new_val} "
                    f"(reason=war_result, summary={str(text)[:250]})"
                ),
                event_type="war_result",
                field=field,
                old_value=cur,
                new_value=new_val,
                reason="war_result",
            )
    if not parts:
        save_change_log(
            country_name=country_name,
            content=f"[war_note] {str(text)[:500]}",
            event_type="note",
            field="war",
            reason="war_note",
        )
    return True, country_name


async def process_wars_topic(bot: Bot | None = None, limit: int = 200) -> dict[str, Any]:
    """Обрабатывает ВСЕ новые сообщения темы войн/вердов (83064) из pending_news (без обрезания).
    Распознаваемые потери/итоги боя применяются к army/population/stability,
    остальное пишется как note. Возвращает {processed, applied, updated_countries, errors}."""
    from .db import get_pending_news, mark_news_processed, set_news_processed, log_error
    from .config import WIPE_DATE

    stats: dict[str, Any] = {
        "processed": 0,
        "applied": 0,
        "updated_countries": 0,
        "errors": 0,
    }
    if not TOPIC_WARS:
        return stats
    seen_keys: set[tuple] = set()
    updated_names: set[str] = set()
    exclude_ids: set[int] = set()
    for _batch_no in range(100000):
        items = get_pending_news(limit=limit, thread_id=TOPIC_WARS, exclude_ids=exclude_ids)
        if not items:
            break
        for news in items:
            news_id = news["id"]
            created_at = str(news.get("created_at") or "")
            wipe = str(WIPE_DATE or "")[:10]
            if wipe and created_at[:10] and created_at[:10] < wipe:
                mark_news_processed(news_id)
                stats["processed"] += 1
                continue
            msg_key = (news.get("chat_id"), news.get("thread_id"), news.get("message_id"))
            if news.get("message_id") is not None:
                if msg_key in seen_keys:
                    mark_news_processed(news_id)
                    stats["processed"] += 1
                    continue
                seen_keys.add(msg_key)
            try:
                text = str(news.get("content") or "").strip()
                if text:
                    _ok, cname = await _apply_war_report(text)
                    stats["applied"] += 1
                    if cname:
                        updated_names.add(cname)
                mark_news_processed(news_id)
                stats["processed"] += 1
            except Exception as e:  # noqa: BLE001
                stats["errors"] = int(stats.get("errors", 0)) + 1
                log.warning("Верды: ошибка обработки id=%s: %s", news_id, e)
                log_error("wars_topic", f"news_id={news_id} message_id={news.get('message_id')}: {type(e).__name__}: {e}")
                try:
                    set_news_processed(news_id, 0)
                except Exception:  # noqa: BLE001
                    pass
                exclude_ids.add(int(news_id))
    stats["updated_countries"] = len(updated_names)
    return stats


async def process_news_topic_cycle(
    bot: Bot,
    thread_id: int | None = None,
    batch_size: int = 15,
    max_batches: int = 0,
) -> dict[str, Any]:
    """Обрабатывает новые новости (65881) пачками через process_pending_news (мультисобытия).
    max_batches<=0 — все пачки до опустошения очереди (без молчаливого обрезания)."""
    tid = int(thread_id or NEWS_TOPIC_ID or 65881)
    stats: dict[str, Any] = {
        "processed": 0,
        "events_applied": 0,
        "updated_countries": 0,
        "skipped": 0,
        "other_skipped": 0,
        "errors": 0,
        "changed_country_names": [],
    }
    changed_names: set[str] = set()
    exclude_ids: set[int] = set()
    # Block 2: подобрать «зависшие» processed=1 без подтверждения применения
    try:
        from .news import reset_unconfirmed_news

        reset_unconfirmed_news(tid)
    except Exception:  # noqa: BLE001
        pass
    limit_batches = int(max_batches) if max_batches and int(max_batches) > 0 else 100000
    for _ in range(limit_batches):
        batch_stats: dict[str, Any] = {}
        processed, _updated = await process_pending_news(
            bot, batch_size=batch_size, thread_id=tid, stats=batch_stats, exclude_ids=exclude_ids
        )
        batch_errors = int(batch_stats.get("errors", 0) or 0)
        err_ids = [int(x) for x in (batch_stats.get("error_ids") or [])]
        for eid in err_ids:
            exclude_ids.add(eid)
        stats["processed"] += int(batch_stats.get("processed", processed) or 0)
        stats["events_applied"] += int(batch_stats.get("events_applied", 0) or 0)
        stats["skipped"] += int(batch_stats.get("skipped", 0) or 0)
        stats["other_skipped"] += int(batch_stats.get("other_skipped", 0) or 0)
        stats["errors"] += batch_errors
        changed_names.update(batch_stats.get("changed_country_names") or [])
        stats["updated_countries"] = len(changed_names)
        if processed == 0 and batch_errors == 0:
            break
        if processed == 0 and batch_errors > 0 and not err_ids:
            break
    stats["changed_country_names"] = sorted(changed_names)
    return stats


async def process_all_topics_cycle(bot: Bot) -> dict[str, Any]:
    """Единый 2-часовой обход всех тем:
    - 65881 новости → process_pending_news (мультисобытия)
    - 83064 верды/войны → итоги боя/потери или note (без самоверда)
    - 65885 анкеты → process_applications (создание/обновление стран и группировок)
    - 126109/172865 карточки — не импортируются (только публикация/редактирование)
    Без новых сообщений — тихий пропуск; ошибки — один warning на цикл."""
    result: dict[str, Any] = {
        "news": {"processed": 0, "events_applied": 0, "updated_countries": 0},
        "wars": {"processed": 0, "applied": 0, "updated_countries": 0},
        "applications": {"processed": 0, "created_or_updated": 0, "stats": {}},
        "errors": [],
    }

    # 1. Новости (65881)
    try:
        news_stats = await process_news_topic_cycle(bot)
        result["news"] = news_stats
        if int(news_stats.get("processed", 0) or 0) > 0:
            log.info(
                "Проверка тем — новости: обработано %d, применено %d",
                int(news_stats.get("processed", 0) or 0),
                int(news_stats.get("events_applied", 0) or 0),
            )
    except Exception as e:  # noqa: BLE001
        result["errors"].append(f"новости: {e}")

    # 2. Верды/войны (83064)
    try:
        war_stats = await process_wars_topic(bot)
        result["wars"] = war_stats
        if int(war_stats.get("errors", 0) or 0) > 0:
            result["errors"].append(f"верды: ошибок {war_stats.get('errors')}")
        if int(war_stats.get("processed", 0) or 0) > 0:
            log.info(
                "Проверка тем — верды: обработано %d, применено %d",
                int(war_stats.get("processed", 0) or 0),
                int(war_stats.get("applied", 0) or 0),
            )
    except Exception as e:  # noqa: BLE001
        result["errors"].append(f"верды: {e}")

    # 3. Анкеты (65885) — все пачки до опустошения очереди (без обрезания)
    try:
        total_app = {"принято": 0, "отклонено": 0, "неизвестно": 0, "ошибок": 0}
        for _batch_no in range(10000):
            app_stats = await process_applications(bot)
            chunk_total = sum(
                int(app_stats.get(k, 0) or 0)
                for k in ("принято", "отклонено", "неизвестно", "ошибок")
            )
            for k in total_app:
                total_app[k] += int(app_stats.get(k, 0) or 0)
            if chunk_total == 0:
                break
        app_processed = sum(
            int(total_app.get(k, 0) or 0)
            for k in ("принято", "отклонено", "неизвестно", "ошибок")
        )
        created = int(total_app.get("принято", 0) or 0)
        result["applications"] = {
            "processed": app_processed,
            "created_or_updated": created,
            "stats": total_app,
        }
        if app_processed > 0:
            log.info(
                "Проверка тем — анкеты: обработано %d, создано/обновлено %d",
                app_processed,
                created,
            )
    except Exception as e:  # noqa: BLE001
        result["errors"].append(f"анкеты: {e}")

    if result["errors"]:
        log.warning(
            "Проверка тем: ошибок %d: %s",
            len(result["errors"]),
            "; ".join(str(x) for x in result["errors"][:3]),
        )
    return result
