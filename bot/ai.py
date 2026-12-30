"""
bot/ai.py
Кэшированный клиент DeepSeek для Warlord RP.
Кэширует ответы по хэшу промпта с TTL, чтобы не спамить API одинаковыми запросами.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from typing import Any, Optional

import aiohttp

from bot.config import (
    DEEPSEEK_API_KEY,
    DEEPSEEK_BASE_URL,
    DEEPSEEK_MODEL,
    DEEPSEEK_MODEL_FAST,
    CLOUDFLARE_ACCOUNT_ID,
    CLOUDFLARE_API_TOKEN,
    CLOUDFLARE_MODEL,
    LLM_CACHE_TTL_SECONDS,
    LLM_MAX_TOKENS_FAST,
)
from core.rockets import is_rocket_name_stopped, validate_rocket_name_format
from bot.db import save_token_usage

log = logging.getLogger("warlord.ai")

# Кэш ответов LLM: ключ -> (время_сохранения, текст_ответа)
_cache: dict[str, tuple[float, str]] = {}
CACHE_TTL_SECONDS = LLM_CACHE_TTL_SECONDS


def _cache_key(prompt: str) -> str:
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


def _cache_get(key: str) -> Optional[str]:
    entry = _cache.get(key)
    if entry is None:
        return None
    timestamp, value = entry
    if time.time() - timestamp > CACHE_TTL_SECONDS:
        del _cache[key]
        return None
    return value


def _cache_set(key: str, value: str) -> None:
    _cache[key] = (time.time(), value)


# ---------------------------------------------------------------------------
# Block 8: rate limit и кэш повторных вопросов ИИ-ассистента
# ---------------------------------------------------------------------------

AI_RATE_LIMIT = 5
AI_RATE_WINDOW_SECONDS = 60
AI_REPEAT_TTL_SECONDS = 600
AI_RATE_LIMIT_MESSAGE = "Слишком много запросов, попробуйте через минуту"
_ai_rate_events: dict[str, list[float]] = {}
_ai_repeat_cache: dict[tuple[str, str], tuple[float, str]] = {}


def normalize_ai_question(question: str) -> str:
    """Нормализация вопроса для кэша повторов (регистр, пунктуация, пробелы)."""
    import re as _re

    text = str(question or "").lower().replace("ё", "е")
    text = _re.sub(r"[^\w\s]", " ", text, flags=_re.UNICODE)
    return " ".join(text.split())


def check_ai_rate_limit(
    user_id: object,
    limit: int = AI_RATE_LIMIT,
    window: float = AI_RATE_WINDOW_SECONDS,
) -> bool:
    """True, если запрос разрешён (не более limit за window секунд на пользователя)."""
    key = str(user_id)
    now = time.time()
    events = [ts for ts in _ai_rate_events.get(key, []) if now - ts < window]
    if len(events) >= limit:
        _ai_rate_events[key] = events
        return False
    events.append(now)
    _ai_rate_events[key] = events
    return True


def get_ai_repeat_answer(user_id: object, question: str) -> Optional[str]:
    """Вернуть прошлый ответ, если тот же вопрос задан недавно (TTL ~10 минут)."""
    key = (str(user_id), normalize_ai_question(question))
    entry = _ai_repeat_cache.get(key)
    if not entry:
        return None
    ts, answer = entry
    if time.time() - ts > AI_REPEAT_TTL_SECONDS:
        _ai_repeat_cache.pop(key, None)
        return None
    return answer


def set_ai_repeat_answer(user_id: object, question: str, answer: str) -> None:
    key = (str(user_id), normalize_ai_question(question))
    if key[1]:
        _ai_repeat_cache[key] = (time.time(), str(answer or ""))


def short_repeat_response(previous_answer: str) -> str:
    """Короткий ответ на повтор без полного LLM-вызова."""
    import html as _html

    plain = _html.unescape(str(previous_answer or ""))
    plain = " ".join(plain.split())
    if len(plain) > 140:
        cut = plain[:139].rstrip()
        if " " in cut:
            cut = cut.rsplit(" ", 1)[0].rstrip()
        plain = cut + "…"
    if not plain:
        plain = "ответ уже был дан выше"
    return (
        f"Я уже отвечал на этот вопрос: {plain}. "
        "Попробуйте переформулировать или уточнить."
    )


def log_ai_usage(
    user_id: object = None,
    cached: bool = False,
    reason: str | None = None,
    model: str | None = None,
    input_tokens: int = 0,
    output_tokens: int = 0,
) -> None:
    """Записать token_usage для маршрута ai (rate_limit/repeat/cache/llm)."""
    save_token_usage(
        model=model or DEEPSEEK_MODEL_FAST or DEEPSEEK_MODEL,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached=1 if cached else 0,
        route="ai",
        user_id=user_id,
        reason=reason,
    )


def clear_ai_guards() -> None:
    """Сбросить in-memory rate limit и кэш повторов (для тестов/рестарта)."""
    _ai_rate_events.clear()
    _ai_repeat_cache.clear()


def _normalize_deepseek_chat_url(base: str) -> str:
    base = (base or "").strip().rstrip("/")
    if not base:
        return ""
    if base.endswith("/chat/completions"):
        return base
    if "://" in base:
        host_path = base.split("://", 1)[1]
        if "/" not in host_path:
            base = f"{base}/v1"
    return f"{base}/chat/completions"


_FALLBACK_DEEPSEEK_BASE_URL = os.getenv(
    "DEEPSEEK_FALLBACK_BASE_URL", "https://api.zexkora.cc/v1"
)
_active_chat_url: str | None = None


def deepseek_chat_urls() -> list[str]:
    """Рабочий endpoint из DEEPSEEK_BASE_URL + резервный известный endpoint."""
    urls: list[str] = []
    for raw in (DEEPSEEK_BASE_URL, _FALLBACK_DEEPSEEK_BASE_URL):
        url = _normalize_deepseek_chat_url(raw)
        if url and url not in urls:
            urls.append(url)
    return urls


def deepseek_chat_url() -> str:
    """Единый URL /chat/completions для DeepSeek-совместимого API (/ai и пересказ)."""
    urls = deepseek_chat_urls()
    if _active_chat_url and _active_chat_url in urls:
        return _active_chat_url
    return urls[0] if urls else ""


class DeepSeekHTTPError(RuntimeError):
    def __init__(self, status: int, detail: str = "") -> None:
        self.status = status
        self.detail = detail[:200]
        message = f"HTTP {status}"
        if self.detail:
            message = f"{message}: {self.detail}"
        super().__init__(message)


async def deepseek_chat_completion(
    messages: list[dict[str, str]],
    model: str,
    max_tokens: int,
    timeout: float = 30,
    reasoning: bool | None = None,
) -> tuple[str, dict[str, Any]]:
    """Единый HTTP-клиент DeepSeek /chat/completions (/ai, пересказ новостей)."""
    global _active_chat_url
    if not DEEPSEEK_API_KEY:
        raise RuntimeError("DEEPSEEK_API_KEY не задан")
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": 0.1,
        "max_tokens": max_tokens,
    }
    if reasoning is False:
        payload["reasoning"] = {"enabled": False}
    headers = {
        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
        "Content-Type": "application/json",
    }
    urls = deepseek_chat_urls()
    if _active_chat_url and _active_chat_url in urls:
        urls = [_active_chat_url] + [u for u in urls if u != _active_chat_url]
    if not urls:
        raise RuntimeError("DEEPSEEK_BASE_URL не задан")
    last_error: DeepSeekHTTPError | None = None
    for idx, url in enumerate(urls):
        async with aiohttp.ClientSession() as session:
            async with session.post(
                url,
                headers=headers,
                json=payload,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                if resp.status == 200:
                    try:
                        data = await resp.json(content_type=None)
                    except Exception as e:  # noqa: BLE001
                        last_error = DeepSeekHTTPError(resp.status, f"non-JSON response: {e}")
                        if idx < len(urls) - 1:
                            log.warning(
                                "DeepSeek endpoint %s вернул не JSON — пробую резервный %s",
                                url,
                                urls[idx + 1],
                            )
                            continue
                        raise last_error
                    _active_chat_url = url
                    choices = data.get("choices") or []
                    content = ""
                    if choices:
                        content = str((choices[0].get("message") or {}).get("content") or "")
                    usage = data.get("usage") or {}
                    return content.strip(), usage
                detail = (await resp.text())[:200]
                error = DeepSeekHTTPError(resp.status, detail)
                if resp.status == 404 and idx < len(urls) - 1:
                    log.warning(
                        "DeepSeek endpoint %s вернул HTTP 404 — пробую резервный %s",
                        url,
                        urls[idx + 1],
                    )
                    last_error = error
                    continue
                raise error
    if last_error is not None:
        raise last_error
    raise RuntimeError("не удалось выполнить запрос к DeepSeek")


async def ask_llm_cached(
    prompt: str,
    model: str = DEEPSEEK_MODEL_FAST,
    system_prompt: str | None = None,
    max_tokens: int | None = None,
    route: str | None = None,
    user_id: object = None,
    reason: str | None = None,
    reasoning: bool | None = None,
) -> str:
    """Отправляет текст в LLM с кэшированием по хэшу промпта.
    Возвращает текст ответа или строку с ошибкой.
    """
    route_name = route or ("full" if model == DEEPSEEK_MODEL else "fast")
    key = _cache_key(f"{model}:{system_prompt or ''}:{prompt}")
    cached = _cache_get(key)
    if cached is not None:
        save_token_usage(
            model=model,
            input_tokens=len(prompt) // 4,
            output_tokens=len(cached) // 4,
            cached=1,
            route=route_name,
            user_id=user_id,
            reason=reason or "cache",
        )
        return cached

    if not DEEPSEEK_API_KEY and not (CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN):
        return "❌ AI-ассистент не настроен: DEEPSEEK_API_KEY не задан"

    messages = [
        {"role": "system", "content": system_prompt or "Ты — ассистент проекта Warlord RP. Отвечай только по правилам и данным из базы."},
        {"role": "user", "content": prompt},
    ]
    max_tokens_value = max_tokens or LLM_MAX_TOKENS_FAST

    result: str | None = None
    usage: dict[str, Any] = {}
    errors: list[str] = []

    if DEEPSEEK_API_KEY:
        try:
            raw, usage = await deepseek_chat_completion(
                messages=messages,
                model=model,
                max_tokens=max_tokens_value,
                timeout=30,
                reasoning=reasoning,
            )
            result = raw.strip()
        except Exception as e:
            errors.append(f"deepseek:{type(e).__name__}:{e}" if not isinstance(e, RuntimeError) else f"deepseek:{e}")

    if result is None and CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN:
        try:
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
                "max_tokens": max_tokens_value,
            }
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
            cf_result = data.get("result") if isinstance(data, dict) else None
            content = None
            if isinstance(cf_result, dict):
                if isinstance(cf_result.get("response"), str) and cf_result["response"].strip():
                    content = cf_result["response"]
                else:
                    choices = cf_result.get("choices")
                    if isinstance(choices, list) and choices:
                        candidate = (choices[0].get("message") or {}).get("content")
                        if isinstance(candidate, str) and candidate.strip():
                            content = candidate
            if content is None:
                raise RuntimeError("пустой ответ")
            result = content.strip()
            usage = (cf_result or {}).get("usage", {}) or {}
        except Exception as e:
            errors.append(f"cloudflare:{type(e).__name__}:{e}" if not isinstance(e, RuntimeError) else f"cloudflare:{e}")

    if result is None:
        log.error("Ошибка запроса к LLM: %s", "; ".join(errors) or "нет доступных провайдеров")
        return "❌ Ошибка ИИ. Попробуйте позже."

    input_tokens = usage.get("prompt_tokens", len(prompt) // 4)
    output_tokens = usage.get("completion_tokens", len(result) // 4)
    save_token_usage(
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached=0,
        route=route_name,
        user_id=user_id,
        reason=reason,
    )
    _cache_set(key, result)
    return result


# ---------------------------------------------------------------------------
# Block 2/3: проверка названий именных ракет
# ---------------------------------------------------------------------------

async def check_rocket_name(name: str) -> tuple[bool, str]:
    """Проверить название ракеты: стоп-лист (без LLM) → LLM FAST (макс. 24 токена) → кэш."""
    ok, err = validate_rocket_name_format(name)
    if not ok:
        return False, err
    if is_rocket_name_stopped(name):
        return False, "Недопустимое название"
    prompt = (
        "Это нормальное название для оружия/ракеты в военно-политической игре? "
        f"Ответь только YES или NO. Название: {name}"
    )
    try:
        answer = await ask_llm_cached(
            prompt,
            model=DEEPSEEK_MODEL_FAST,
            max_tokens=24,
            route="name_check",
            reasoning=False,
            user_id=None,
            reason="name_check",
        )
    except Exception as e:  # noqa: BLE001
        log.warning("Проверка названия ракеты %r пропущена: %s", name, e)
        return False, "Не удалось проверить название"
    if isinstance(answer, str) and answer.strip() == "YES":
        return True, ""
    return False, "Недопустимое название"