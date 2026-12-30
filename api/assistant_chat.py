"""
api/assistant_chat.py
ИИ-ассистент в Web App: история чата, лимиты, кэш, контекст из БД/правил.
"""
from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any

from bot.config import (
    DATABASE_PATH,
    DEEPSEEK_API_KEY,
    DEEPSEEK_MODEL_FAST,
)

log = logging.getLogger("warlord.assistant_chat")

# Лимиты на пользователя (Block 3)
RATE_LIMIT_PER_MINUTE = 5
DAILY_REQUEST_LIMIT = 50
MAX_TOKENS = 300
LLM_HISTORY_LIMIT = 6
HISTORY_RETURN_LIMIT = 50
CACHE_TTL_SECONDS = 3600
MAX_QUESTION_LENGTH = 2000

RATE_LIMIT_MINUTE_MESSAGE = "Слишком много запросов, попробуйте через минуту"
RATE_LIMIT_DAILY_MESSAGE = "Дневной лимит запросов исчерпан (50 в день), попробуйте завтра"
NOT_IN_KNOWLEDGE = "Этого нет в базе знаний"

_minute_events: dict[str, list[float]] = {}
_response_cache: dict[str, tuple[float, str]] = {}


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _today_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
# История чата
# ---------------------------------------------------------------------------

def save_chat_message(user_id: int, role: str, content: str) -> int:
    conn = _connect()
    try:
        cur = conn.execute(
            "INSERT INTO chat_messages (user_id, role, content, created_at) VALUES (?, ?, ?, ?)",
            (int(user_id), str(role), str(content), _now_iso()),
        )
        conn.commit()
        return int(cur.lastrowid or 0)
    finally:
        conn.close()


def get_chat_history(user_id: int, limit: int = HISTORY_RETURN_LIMIT, ascending: bool = True) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit or HISTORY_RETURN_LIMIT), 200))
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, role, content, created_at FROM chat_messages "
            "WHERE user_id = ? AND role IN ('user', 'assistant') "
            "ORDER BY id DESC LIMIT ?",
            (int(user_id), limit),
        ).fetchall()
        items = [dict(r) for r in rows]
        if ascending:
            items.reverse()
        return items
    finally:
        conn.close()


def clear_chat_history(user_id: int) -> int:
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM chat_messages WHERE user_id = ?", (int(user_id),))
        conn.commit()
        return int(cur.rowcount or 0)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# assistant_usage и лимиты
# ---------------------------------------------------------------------------

def get_assistant_usage(user_id: int, date: str | None = None) -> dict[str, Any]:
    day = date or _today_utc()
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT user_id, tokens_in, tokens_out, requests, date FROM assistant_usage "
            "WHERE user_id = ? AND date = ?",
            (int(user_id), day),
        ).fetchone()
        if not row:
            return {"user_id": int(user_id), "tokens_in": 0, "tokens_out": 0, "requests": 0, "date": day}
        return dict(row)
    finally:
        conn.close()


def record_assistant_usage(
    user_id: int,
    tokens_in: int = 0,
    tokens_out: int = 0,
    requests: int = 1,
    date: str | None = None,
) -> None:
    day = date or _today_utc()
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO assistant_usage (user_id, tokens_in, tokens_out, requests, date) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(user_id, date) DO UPDATE SET "
            "tokens_in = tokens_in + excluded.tokens_in, "
            "tokens_out = tokens_out + excluded.tokens_out, "
            "requests = requests + excluded.requests",
            (int(user_id), int(tokens_in or 0), int(tokens_out or 0), int(requests or 0), day),
        )
        conn.commit()
    finally:
        conn.close()


def _check_minute_limit(user_id: int) -> bool:
    key = str(user_id)
    now = time.time()
    events = [ts for ts in _minute_events.get(key, []) if now - ts < 60.0]
    if len(events) >= RATE_LIMIT_PER_MINUTE:
        _minute_events[key] = events
        return False
    events.append(now)
    _minute_events[key] = events
    return True


def check_assistant_limits(user_id: int) -> tuple[bool, str, str]:
    """Проверить минутный и дневной лимиты. Возвращает (ok, reason, message)."""
    usage = get_assistant_usage(user_id)
    if int(usage.get("requests") or 0) >= DAILY_REQUEST_LIMIT:
        return False, "daily_limit", RATE_LIMIT_DAILY_MESSAGE
    if not _check_minute_limit(user_id):
        return False, "rate_limit", RATE_LIMIT_MINUTE_MESSAGE
    return True, "", ""


def clear_assistant_guards() -> None:
    _minute_events.clear()
    _response_cache.clear()


# ---------------------------------------------------------------------------
# Кэш ответов (sha256(вопрос + контекст), TTL 3600)
# ---------------------------------------------------------------------------

def _cache_key(question: str, context: str) -> str:
    norm_q = " ".join(str(question or "").lower().replace("ё", "е").split())
    raw = f"{norm_q}\n{context or ''}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _cache_get(key: str) -> str | None:
    entry = _response_cache.get(key)
    if not entry:
        return None
    ts, value = entry
    if time.time() - ts > CACHE_TTL_SECONDS:
        _response_cache.pop(key, None)
        return None
    return value


def _cache_set(key: str, value: str) -> None:
    _response_cache[key] = (time.time(), value)


# ---------------------------------------------------------------------------
# Контекст из БД/правил
# ---------------------------------------------------------------------------

def _log_usage(user_id: int, tokens_in: int, tokens_out: int, cached: bool, reason: str) -> None:
    try:
        record_assistant_usage(user_id, tokens_in, tokens_out, 1)
    except Exception as e:  # noqa: BLE001
        log.warning("Не удалось записать assistant_usage: %s", e)
    try:
        from bot.db import save_token_usage

        save_token_usage(
            model=DEEPSEEK_MODEL_FAST,
            input_tokens=tokens_in,
            output_tokens=tokens_out,
            cached=1 if cached else 0,
            route="assistant",
            user_id=user_id,
            reason=reason,
        )
    except Exception as e:  # noqa: BLE001
        log.debug("Не удалось записать token_usage: %s", e)


def _relevant_rules(question: str, rules_text: str) -> str:
    if not rules_text.strip():
        return ""
    from bot.assistant import _PROPER_STOPWORDS

    q_words = [
        w for w in re.findall(r"[а-яёa-z0-9]{4,}", question.lower().replace("ё", "е"))
        if w not in _PROPER_STOPWORDS
    ]
    lines = rules_text.splitlines()
    matched: list[str] = []
    if q_words:
        for idx, line in enumerate(lines):
            low_line = line.lower().replace("ё", "е")
            if any(w[:5] in low_line for w in q_words[:8]):
                start = max(0, idx - 1)
                end = min(len(lines), idx + 2)
                chunk = "\n".join(lines[start:end]).strip()
                if chunk and chunk not in matched:
                    matched.append(chunk)
                if len(matched) >= 14:
                    break
    if matched:
        return "\n---\n".join(matched)[:6000]
    return rules_text[:6000]


def _format_country_row(row: dict[str, Any]) -> str:
    return (
        f"Страна '{row.get('name') or '—'}': правитель={row.get('ruler') or '—'}, "
        f"идеология={row.get('ideology') or '—'}, партия={row.get('party') or '—'}, "
        f"население={row.get('population', '—')}, вместимость={row.get('population_capacity', '—')}, "
        f"бюджет={row.get('budget', '—')}, доход/день={row.get('income_daily', '—')}, "
        f"расход/день={row.get('expenses_daily', '—')}, армия={row.get('army_infantry', '—')}, "
        f"стабильность={row.get('stability', '—')}, счастье={row.get('happiness', '—')}, "
        f"поддержка войны={row.get('war_support', '—')}, "
        f"поддержка правительства={row.get('support_gov', '—')}, "
        f"налоги={row.get('tax_level', '—')}, статус={row.get('status', '—')}"
    )


def _format_faction_row(row: dict[str, Any]) -> str:
    return (
        f"Группировка '{row.get('name') or '—'}': численность={row.get('strength', 0)}, "
        f"бюджет={row.get('budget', 0)}, командир={row.get('commander') or '—'}, "
        f"база={row.get('base_country') or row.get('base') or '—'}, "
        f"зависимость={row.get('depends_on_country') or row.get('dependency') or '—'}, "
        f"отношение={row.get('relation_to_country') or 'neutral'}, "
        f"репутация={row.get('reputation', 0)}, задачи={row.get('tasks') or '—'}, "
        f"статус={row.get('status') or '—'}"
    )


def _user_personal_context(user: dict[str, Any]) -> list[str]:
    parts: list[str] = []
    conn = _connect()
    try:
        country_name = str(user.get("country_name") or "").strip()
        country = None
        if country_name:
            row = conn.execute("SELECT * FROM countries WHERE name = ?", (country_name,)).fetchone()
            if row:
                country = dict(row)
        if not country and user.get("telegram_id") is not None:
            row = conn.execute(
                "SELECT * FROM countries WHERE owner_telegram_id = ? "
                "ORDER BY CASE WHEN status = 'active' THEN 0 ELSE 1 END, id LIMIT 1",
                (user.get("telegram_id"),),
            ).fetchone()
            if row:
                country = dict(row)
        if country:
            parts.append("Данные страны пользователя: " + _format_country_row(country))

        faction_name = str(user.get("faction_name") or "").strip()
        faction = None
        if faction_name:
            row = conn.execute("SELECT * FROM factions WHERE name = ?", (faction_name,)).fetchone()
            if row:
                faction = dict(row)
        if not faction and user.get("telegram_id") is not None:
            row = conn.execute(
                "SELECT * FROM factions WHERE owner_telegram_id = ? ORDER BY id LIMIT 1",
                (user.get("telegram_id"),),
            ).fetchone()
            if row:
                faction = dict(row)
        if faction:
            parts.append("Данные группировки пользователя: " + _format_faction_row(faction))

        news_rows = conn.execute(
            "SELECT content FROM pending_news WHERE content IS NOT NULL ORDER BY id DESC LIMIT 5"
        ).fetchall()
        if news_rows:
            news_text = "; ".join(
                " ".join(str(r["content"] or "").split())[:250] for r in news_rows
            )
            parts.append(f"Последние новости ({len(news_rows)}): {news_text}")

        change_rows = conn.execute(
            "SELECT country_name, content, field, old_value, new_value, reason, created_at "
            "FROM changes_log ORDER BY id DESC LIMIT 5"
        ).fetchall()
        if change_rows:
            ch_text = "; ".join(
                " ".join(str(r["content"] or "").split())[:200]
                if r["content"]
                else f"{r['country_name']}: {r['field']} {r['old_value']} → {r['new_value']} ({r['reason']})"
                for r in change_rows
            )
            parts.append(f"Последние изменения ({len(change_rows)}): {ch_text}")
    finally:
        conn.close()
    return parts


async def build_chat_context(user: dict[str, Any], question: str) -> dict[str, Any]:
    """Собрать правила + факты БД для LLM. При отсутствии данных — прямой ответ."""
    from bot.assistant import build_ai_context, load_rules

    info = await build_ai_context(question)
    if info.get("status") in ("unknown_entity", "no_data"):
        return {"status": info.get("status"), "message": NOT_IN_KNOWLEDGE, "context": ""}

    parts: list[str] = []
    rules_excerpt = _relevant_rules(question, load_rules())
    if rules_excerpt:
        parts.append("Правила проекта (релевантные разделы):\n" + rules_excerpt)
    if info.get("context"):
        parts.append(str(info["context"]))
    try:
        parts.extend(_user_personal_context(user))
    except Exception as e:  # noqa: BLE001
        log.warning("Не удалось собрать персональный контекст: %s", e)
    return {"status": "ok", "context": "\n\n".join(p for p in parts if p).strip()}


# ---------------------------------------------------------------------------
# Отправка сообщения
# ---------------------------------------------------------------------------

def _validate_text_body(content_type: str, body: Any) -> tuple[bool, str, str]:
    """Только текстовый JSON с полем message; без файлов/изображений/аттачей."""
    ct = str(content_type or "").lower()
    if "multipart" in ct or "form-urlencoded" in ct or "octet-stream" in ct:
        return False, "Поддерживается только текст", ""
    if "application/json" not in ct:
        return False, "Поддерживается только текст", ""
    if not isinstance(body, dict):
        return False, "Поддерживается только текст", ""
    forbidden = {
        "image", "images", "photo", "photos", "picture", "pictures",
        "file", "files", "attachment", "attachments", "document", "documents",
        "audio", "voice", "video", "media", "image_url", "file_id", "upload",
    }
    if any(k in body for k in forbidden):
        return False, "Поддерживается только текст", ""
    raw_message = body.get("message")
    if not isinstance(raw_message, str):
        return False, "Поддерживается только текст", ""
    message = raw_message.strip()
    if not message:
        return False, "Введите вопрос", ""
    if len(message) > MAX_QUESTION_LENGTH:
        return False, f"Слишком длинное сообщение (максимум {MAX_QUESTION_LENGTH} символов)", ""
    return True, "", message


def validate_text_request(content_type: str, body: Any) -> tuple[bool, str, str]:
    return _validate_text_body(content_type, body)


async def handle_chat_message(user: dict[str, Any], question: str) -> dict[str, Any]:
    """Обработать сообщение пользователя ассистенту с лимитами, кэшем и историей."""
    user_id = int(user.get("id") or 0)
    question = str(question or "").strip()

    allowed, reason, message = check_assistant_limits(user_id)
    if not allowed:
        return {"ok": False, "rate_limited": True, "reason": reason, "detail": message, "answer": message}

    # История для LLM: последние ≤6 сообщений до текущего вопроса
    history = get_chat_history(user_id, limit=LLM_HISTORY_LIMIT, ascending=False)
    history = list(reversed(history))

    ctx = await build_chat_context(user, question)
    if ctx.get("status") in ("unknown_entity", "no_data"):
        answer = NOT_IN_KNOWLEDGE
        save_chat_message(user_id, "user", question)
        save_chat_message(user_id, "assistant", answer)
        _log_usage(user_id, 0, 0, True, "not_found_direct")
        return {"ok": True, "answer": answer, "cached": False, "reason": "not_found"}

    context_text = str(ctx.get("context") or "")
    cache_key = _cache_key(question, context_text)
    cached_answer = _cache_get(cache_key)
    if cached_answer is not None:
        answer = cached_answer
        save_chat_message(user_id, "user", question)
        save_chat_message(user_id, "assistant", answer)
        _log_usage(user_id, 0, 0, True, "cache")
        return {"ok": True, "answer": answer, "cached": True, "reason": "cache"}

    if not DEEPSEEK_API_KEY:
        answer = "❌ Ошибка ИИ. Попробуйте позже."
        save_chat_message(user_id, "user", question)
        save_chat_message(user_id, "assistant", answer)
        _log_usage(user_id, 0, 0, True, "no_api_key")
        return {"ok": False, "answer": answer, "cached": False, "detail": answer}

    system_prompt = (
        "Ты — ИИ-ассистент проекта Warlord RP в веб-приложении. "
        "Отвечай только по фактам из БД и правилам проекта, приведённым ниже. "
        "Не выдумывай цифры, события и сущности. "
        "Если информации нет в фактах — ответь ровно: «Этого нет в базе знаний». "
        "Не пиши «Вопрос:» и «Ответ:» — их добавляет код. "
        "Отвечай кратко и по делу, без HTML.\n\n"
        f"Правила и факты из базы данных:\n{context_text[:14000]}"
    )
    messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
    for msg in history[-LLM_HISTORY_LIMIT:]:
        role = msg.get("role")
        content = str(msg.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content[:2000]})
    messages.append({"role": "user", "content": question})

    from bot.ai import deepseek_chat_completion

    tokens_in = 0
    tokens_out = 0
    try:
        raw_answer, usage = await deepseek_chat_completion(
            messages=messages,
            model=DEEPSEEK_MODEL_FAST,
            max_tokens=MAX_TOKENS,
            timeout=30,
            reasoning=False,
        )
        answer = str(raw_answer or "").strip()
        if not answer:
            raise RuntimeError("пустой ответ LLM")
        # Чистим префиксы «Вопрос:/Ответ:», если модель их добавила
        try:
            from bot.assistant import _clean_llm_answer

            answer = _clean_llm_answer(answer, question)
        except Exception:  # noqa: BLE001
            pass
        tokens_in = int((usage or {}).get("prompt_tokens") or max(1, len(system_prompt + question) // 4))
        tokens_out = int((usage or {}).get("completion_tokens") or max(1, len(answer) // 4))
        _cache_set(cache_key, answer)
        cached = False
    except Exception as e:  # noqa: BLE001
        log.error("Ошибка LLM в веб-ассистенте: %s", e)
        answer = "❌ Ошибка ИИ. Попробуйте позже."
        cached = True
        tokens_in = 0
        tokens_out = 0

    save_chat_message(user_id, "user", question)
    save_chat_message(user_id, "assistant", answer)
    if cached:
        _log_usage(user_id, 0, 0, True, "llm_error")
        return {"ok": False, "answer": answer, "cached": False, "detail": answer}
    _log_usage(user_id, tokens_in, tokens_out, False, "llm")
    return {"ok": True, "answer": answer, "cached": cached, "reason": None}


# ---------------------------------------------------------------------------
# Админ-просмотр запросов
# ---------------------------------------------------------------------------

def get_assistant_requests(
    user_id: int | None = None,
    date: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    limit = max(1, min(int(limit or 50), 200))
    offset = max(0, int(offset or 0))
    where = ["u.role = 'user'"]
    params: list[Any] = []
    if user_id is not None:
        where.append("u.user_id = ?")
        params.append(int(user_id))
    if date:
        where.append("substr(u.created_at, 1, 10) = ?")
        params.append(str(date))
    where_sql = " AND ".join(where)

    conn = _connect()
    try:
        total = conn.execute(
            f"SELECT COUNT(*) FROM chat_messages u WHERE {where_sql}", params
        ).fetchone()[0]
        rows = conn.execute(
            f"""
            SELECT
                u.id AS question_id,
                u.user_id AS user_id,
                COALESCE(us.telegram_username, '') AS username,
                u.content AS question,
                COALESCE((
                    SELECT a.content FROM chat_messages a
                    WHERE a.user_id = u.user_id AND a.role = 'assistant' AND a.id > u.id
                    ORDER BY a.id ASC LIMIT 1
                ), '') AS answer,
                u.created_at AS created_at
            FROM chat_messages u
            LEFT JOIN users us ON us.id = u.user_id
            WHERE {where_sql}
            ORDER BY u.id DESC
            LIMIT ? OFFSET ?
            """,
            (*params, limit, offset),
        ).fetchall()
        items = [dict(r) for r in rows]
        return {
            "items": items,
            "total": int(total),
            "limit": limit,
            "offset": offset,
            "has_more": offset + len(items) < int(total),
        }
    finally:
        conn.close()
