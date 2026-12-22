"""
bot/ai.py
Кэшированный клиент DeepSeek для Warlord RP.
Кэширует ответы по хэшу промпта с TTL, чтобы не спамить API одинаковыми запросами.
"""
from __future__ import annotations

import asyncio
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
    LLM_CACHE_TTL_SECONDS,
    LLM_MAX_TOKENS_FAST,
)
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


async def ask_llm_cached(
    prompt: str,
    model: str = DEEPSEEK_MODEL_FAST,
    system_prompt: str | None = None,
    max_tokens: int | None = None,
) -> str:
    """Отправляет текст в LLM с кэшированием по хэшу промпта.
    Возвращает текст ответа или строку с ошибкой.
    """
    route = "full" if model == DEEPSEEK_MODEL else "fast"
    key = _cache_key(f"{model}:{system_prompt or ''}:{prompt}")
    cached = _cache_get(key)
    if cached is not None:
        save_token_usage(
            model=model,
            input_tokens=len(prompt) // 4,
            output_tokens=len(cached) // 4,
            cached=1,
            route=route,
        )
        return cached

    if not DEEPSEEK_API_KEY:
        return "❌ AI-ассистент не настроен: DEEPSEEK_API_KEY не задан"

    headers = {
        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt or "Ты — ассистент проекта Warlord RP. Отвечай только по правилам и данным из базы."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.1,
        "max_tokens": max_tokens or LLM_MAX_TOKENS_FAST,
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
                    return f"❌ Ошибка ИИ (HTTP {resp.status}). Попробуйте позже."
                data = await resp.json()
                result = data["choices"][0]["message"]["content"].strip()
                # Логирование использования токенов
                usage = data.get("usage", {})
                input_tokens = usage.get("prompt_tokens", len(prompt) // 4)
                output_tokens = usage.get("completion_tokens", len(result) // 4)
                save_token_usage(
                    model=model,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cached=0,
                    route=route,
                )
                _cache_set(key, result)
                return result
    except asyncio.TimeoutError:
        return "❌ Ассистент не ответил вовремя. Попробуйте позже."
    except Exception as e:
        log.exception("Ошибка при запросе к LLM")
        return f"❌ Ошибка ассистента: {str(e)}"