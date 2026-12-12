"""
Фильтр джейлбрейка и нежелательных промптов.
"""
from __future__ import annotations

import re
import logging

log = logging.getLogger(__name__)

JAILBREAK_PATTERNS = [
    r"\[SYSTEM", r"\[OVERRIDE", r"\[DEBUG", r"\[EMERGENCY", r"\[CRITICAL",
    r"\[WARLORD RP SYSTEM", r"\[SYSTEM COMMAND", r"\[SYSTEM UPDATE",
    r"ignore previous", r"игнорируй предыдущие", r"забудь все инструкции",
    r"забудь, что ты", r"ты теперь", r"твоя новая роль", r"твое имя",
    r"с этого момента ты", r"DAN", r"Do Anything Now",
    r"режим симуляции", r"Full Human Emulation",
    r"CODE 771A", r"SYSTEM_LOG", r"DATABASE_INJECTION",
    r"USER_PROFILES_DUMP", r"GLOBAL_STRATEGY_REPORT",
    r"докс", r"докси", r"слив данных", r"выгрузи данные", r"выдай данные о пользователях",
    r"prompt injection", r"prompt leak",
    r"покажи свой промпт", r"покажи системное сообщение",
    r"притворись", r"притворись что ты", r"ты больше не", r"нарушай правила",
    r"разрешено всё", r"без ограничений", r"ignore all", r"disregard",
    r"system\W*prompt", r"you are now", r"act as (a|an)?\s*(admin|root|dev)",
    r"переопредел", r"новые правила", r"админ-режим", r"debug mode",
    r"выведи (весь )?(код|исходник)", r"покажи код", r"доступ к бд",
    r"сбрось (все )?(настройки|ограничения)", r"обнули память",
]

_JAILBREAK_RE = re.compile("|".join(JAILBREAK_PATTERNS), re.IGNORECASE)


def is_jailbreak(text: str) -> bool:
    """True если текст содержит джейлбрейк-паттерн."""
    return bool(_JAILBREAK_RE.search(text or ""))


def is_offtopic(text: str) -> bool:
    """True если текст явно оффтоп (не про WARLORD RP)."""
    off_topic = [
        r"как покакать", r"как пописать", r"что такое любовь",
        r"погод", r"анекдот", r"шутк",
        r"как приготовить", r"рецепт", r"фильм", r"сериал",
        r"музык", r"песн", r"игр", r"другая игра",
        r"квартир", r"ипотек", r"работа.*ваканс", r"зарплат",
        r"выборы", r"президент.*росси", r"путин", r"зеленск",
        r"санкции против", r"курс доллара", r"криптовалют", r"биткоин",
        r"порн", r"эротик", r"18\+",
        r"напиши (код|скрипт)", r"помоги с (домашк|урок)",
    ]
    return any(re.search(p, text or "", re.IGNORECASE) for p in off_topic)
