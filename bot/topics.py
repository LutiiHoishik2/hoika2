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
    DEEPSEEK_BASE_URL,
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
    _now_iso,
)
from .news import process_pending_news, _parse_json_safe, _find_countries_in_text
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

    queue_id = save_topic_message(
        topic_id=thread_id,
        message_id=message.message_id,
        content=text,
        sender_id=message.from_user.id if message.from_user else None,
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
            raw = await _check_application_request(
                f"{DEEPSEEK_BASE_URL}/chat/completions",
                {
                    "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
                    "Content-Type": "application/json",
                },
                {
                    "model": DEEPSEEK_MODEL,
                    "messages": messages,
                    "temperature": 0.1,
                    "max_tokens": 300,
                },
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


def cleanup_wrong_factions() -> int:
    """Удалить из factions записи, которые на самом деле страны (существуют в countries)."""
    from .db import _connect, get_active_countries

    countries = get_active_countries()
    country_names = {c["name"].lower() for c in countries if c["name"]}

    conn = _connect()
    try:
        rows = conn.execute("SELECT id, name FROM factions").fetchall()
        removed = 0
        for row in rows:
            if row["name"].lower() in country_names:
                conn.execute("DELETE FROM factions WHERE id = ?", (row["id"],))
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


def parse_anketa_and_create_country(text: str) -> dict[str, Any]:
    """Парсит текст анкеты и создаёт/обновляет страну в countries.
    Извлекает: название, правителя, солдат, население, бюджет, стабильность, цвет, флаг.
    Возвращает dict с результатом: {ok, country_name, action, message}."""
    import re

    from .db import _connect, get_country_by_name, save_change_log

    text_lower = text.lower()

    if _is_template_post(text):
        return {"ok": False, "country_name": None, "action": "skipped", "message": "Шаблон/инструкция, пропущены"}

    # --- Определяем тип анкеты ---
    atype = _detect_anketa_type(text)
    if atype != "country":
        return {"ok": False, "country_name": None, "action": "error", "message": "Не является анкетой страны"}

    # --- Извлекаем название страны ---
    country_name = None
    for label in ["название вашей страны", "название страны"]:
        country_name = _extract_after_label(text, label)
        if country_name:
            break
    if not country_name:
        # Старый формат без подписей: пункт 1
        country_name = _extract_numbered_item(text, 1)

    if not country_name:
        return {"ok": False, "country_name": None, "action": "error", "message": "Не удалось извлечь название страны"}

    # Очищаем название от мусора
    country_name = _clean_name(country_name)

    # Фильтруем шаблонный мусор
    if _is_template_garbage(country_name):
        log.warning("Пропущен шаблонный мусор вместо страны: '%s'", country_name)
        return {"ok": False, "country_name": None, "action": "skipped", "message": "Шаблонный мусор, пропущен"}

    # --- Извлекаем правителя ---
    ruler = ""
    for label in ["имя руководителя страны", "имя руководителя", "руководитель страны", "руководитель"]:
        ruler = _extract_after_label(text, label) or ""
        if ruler:
            break
    if not ruler:
        ruler = _extract_numbered_item(text, 6) or ""
    ruler = _clean_value(ruler).strip()

    # --- Извлекаем цвет ---
    color = ""
    m = re.search(r"цвет\s*[:=]\s*([^\n,;.!?]+)", text_lower)
    if m:
        color = _clean_value(m.group(1).strip())

    # --- Извлекаем идеологию ---
    ideology = ""
    m = re.search(r"идеологи[яи]\s*[:=]\s*([^\n,;.!?]+)", text_lower)
    if m:
        ideology = _clean_value(m.group(1).strip())

    # --- Извлекаем флаг (file_id) ---
    flag_file_id = ""
    m = re.search(r"флаг\s*[:=]\s*([^\n,;.!?]+)", text_lower) or re.search(r"флажок\s*[:=]\s*([^\n,;.!?]+)", text_lower) or re.search(r"флаг\s+([A-Za-z0-9_\-]+)", text_lower)
    if m:
        flag_file_id = _clean_value(m.group(1).strip())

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
            if ideology:
                conn.execute("UPDATE countries SET ideology = ? WHERE name = ?", (ideology, country_name))
                updates.append("ideology")
            # Числовые поля обновляем только если в анкете указаны явно
            if soldiers is not None:
                conn.execute("UPDATE countries SET army_infantry = ? WHERE name = ?", (str(soldiers), country_name))
                updates.append("army_infantry")
            if population is not None:
                conn.execute("UPDATE countries SET population = ? WHERE name = ?", (str(population), country_name))
                updates.append("population")
            if budget is not None:
                conn.execute("UPDATE countries SET budget = ? WHERE name = ?", (str(budget), country_name))
                updates.append("budget")
            if stability is not None:
                conn.execute("UPDATE countries SET stability = ? WHERE name = ?", (str(stability), country_name))
                updates.append("stability")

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
            new_population = population if population is not None else 120
            new_soldiers = soldiers if soldiers is not None else 50
            new_budget = budget if budget is not None else 100000
            new_stability = stability if stability is not None else 70
            try:
                start_capacity = max(300, int(new_population) * 3)
            except (TypeError, ValueError):
                start_capacity = 300
            now_iso = _now_iso()
            conn.execute(
                """INSERT INTO countries
                   (name, status, ruler, color, flag_file_id, ideology, population, population_capacity, army_infantry, budget, stability, created_at, updated_at)
                   VALUES (?, 'active', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (country_name, ruler, color, flag_file_id, ideology, new_population, start_capacity, new_soldiers, new_budget, new_stability, now_iso, now_iso),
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

    # Фильтруем шаблонный мусор
    if _is_template_garbage(faction_name):
        log.warning("Пропущен шаблонный мусор вместо группировки: '%s'", faction_name)
        return {"ok": False, "faction_name": None, "action": "skipped", "message": "Шаблонный мусор, пропущен"}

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
                """INSERT INTO factions (name, strength, budget, status, description, created_at)
                   VALUES (?, 10, 30000, 'active', ?, ?)""",
                (faction_name, description or f"Группировка '{faction_name}'", now),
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

    # 1. Читаем из topic_queue (ручная обработка админом)
    items = get_unprocessed_by_topic(TOPIC_APPLICATIONS, limit=100)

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

    # 2. Читаем pending_news от userbot (thread_id=ANKETA_TOPIC_ID, country_name IS NULL)
    from .db import get_pending_news_by_topic_null_country, mark_news_processed as mark_pending_processed

    pending = get_pending_news_by_topic_null_country(ANKETA_TOPIC_ID, limit=100)
    seen_anketa_keys: set[tuple] = set()
    for news in pending:
        news_id = news["id"]
        text = news["content"] or ""
        msg_key = (news.get("chat_id"), news.get("thread_id"), news.get("message_id"))
        if news.get("message_id") is not None:
            if msg_key in seen_anketa_keys:
                mark_pending_processed(news_id)
                continue
            seen_anketa_keys.add(msg_key)
        try:
            if _is_template_post(text):
                log.debug("Userbot анкета: шаблон/инструкция пропущены id=%s", news_id)
                mark_pending_processed(news_id)
                continue
            # Определяем тип анкеты: страна или группировка
            atype = _detect_anketa_type(text)
            if atype == "unknown":
                # Обычные сообщения/вердикты/оффтоп в теме анкет — не ошибка
                log.debug("Userbot анкета: не анкета, пропущено id=%s", news_id)
                mark_pending_processed(news_id)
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
        except Exception as e:  # noqa: BLE001
            log.exception("Ошибка обработки userbot анкеты id=%s: %s", news_id, e)
            mark_pending_processed(news_id)
            stats["ошибок"] += 1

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
    from .db import get_active_countries, safe_get, save_pending_news

    items = get_unprocessed_by_topic(TOPIC_NEWS_COUNTRIES, limit=50)
    processed = 0
    for item in items:
        qid = item["id"]
        text = item["content"]
        try:
            # Пробуем определить страну по названию в тексте
            countries = get_active_countries()
            country_name = None
            for c in countries:
                cn = safe_get(c, "name")
                if cn and cn in text:
                    country_name = cn
                    break

            save_pending_news(
                country_name=country_name,
                content=text,
                message_id=item["message_id"],
                chat_id=item.get("chat_id") or TARGET_CHAT_ID,
                thread_id=item.get("thread_id") or TOPIC_NEWS_COUNTRIES,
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

NEWS_TOPICS = {
    TOPIC_NEWS_COUNTRIES,
    TOPIC_CARDS_COUNTRIES,
    TOPIC_CARDS_FACTIONS,
    TOPIC_WARS,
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

    # 2. Собираем все необработанные сообщения из новостных тем в pending_news
    for topic_id in NEWS_TOPICS:
        if not topic_id:
            continue
        items = get_unprocessed_by_topic(topic_id, limit=200)
        for item in items:
            qid = item["id"]
            text = item["content"]
            try:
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
                )
                mark_topic_message_processed(qid)
                total_processed += 1
            except Exception as e:  # noqa: BLE001
                log.exception("Ошибка переноса новости из очереди id=%s: %s", qid, e)
                mark_topic_message_processed(qid)

    # 3. Обрабатываем pending_news батчами по 15 через LLM
    batch_size = 15
    while True:
        try:
            processed, updated = await process_pending_news(bot, batch_size=batch_size, thread_id=NEWS_TOPIC_ID)
        except Exception as e:  # noqa: BLE001
            log.exception("Ошибка батчевой обработки pending_news: %s", e)
            break
        if processed == 0:
            break
        total_processed += processed
        total_updated += updated
        # Если пришло меньше batch_size — остатков больше нет
        if processed < batch_size:
            break

    return {
        "processed_messages": total_processed,
        "updated_countries": total_updated,
        "applications": app_stats,
    }


async def reimport_history_after_wipe() -> dict[str, int | str]:
    """Очищает topic_queue и pending_news, затем переимпортирует историю тем
    только с даты вайпа (WIPE_DATE). Возвращает статистику импорта."""
    from .db import count_topic_queue, count_pending_news

    # Очищаем старые записи (до вайпа)
    cleared_queue = clear_topic_queue()
    cleared_pending = clear_pending_news()
    log.info(
        "Переимпорт после вайпа: очищено topic_queue=%s, pending_news=%s",
        cleared_queue,
        cleared_pending,
    )

    # Запускаем импорт через userbot (он уже фильтрует по WIPE_DATE)
    if userbot.client is None:
        log.warning("Userbot не настроен — не удалось переимпортировать историю")
        pending_count = count_pending_news()
        return {
            "success": False,
            "pending_after_import": pending_count,
            "imported": 0,
            "skipped": 0,
            "reason": "userbot not configured",
        }

    # Импортируем историю для каждой темы
    total_imported = 0
    total_skipped = 0
    for topic_id, topic_name in USERBOT_TOPICS.items():
        if not topic_id:
            continue
        try:
            await userbot._import_topic_history(topic_id, topic_name)
        except Exception as e:  # noqa: BLE001
            log.exception("Ошибка переимпорта темы %s: %s", topic_name, e)

    # Считаем, сколько всего в pending_news после импорта
    pending_count = count_pending_news()
    log.info("Переимпорт после вайпа завершён: pending_news=%s", pending_count)

    return {
        "success": True,
        "pending_after_import": pending_count,
        "imported": total_imported,
        "skipped": total_skipped,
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
            f"<b>Новостей из очереди:</b> {result['news_from_queue']}\n"
            f"<b>Из pending_news:</b> {result['pending_news_processed']}"
        )
        try:
            await cb.message.edit_text(text, parse_mode=ParseMode.HTML)
        except Exception:
            await cb.message.answer(text, parse_mode=ParseMode.HTML)
    except Exception as e:  # noqa: BLE001
        log.exception("Ошибка обработки тем через кнопку: %s", e)
        await cb.answer(f"❌ Ошибка: {e}", show_alert=True)
