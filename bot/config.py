"""
Конфигурация бота WARLORD RP (Вердер - судья).
Все переменные берутся из окружения (.env), с разумными значениями по умолчанию.
"""
from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

# =====================================================================
# БОТ
# =====================================================================
BOT_TOKEN: str = os.getenv("BOT_TOKEN", "")
ADMIN_ID: int = int(os.getenv("ADMIN_ID", "0") or "0")
WEBAPP_URL: str = os.getenv("WEBAPP_URL", "")
WARLORD_WAR_BOT_TOKEN: str = os.getenv("WARLORD_WAR_BOT_TOKEN", "")
WARLORD_ADMIN_PASSWORD: str = os.getenv("WARLORD_ADMIN_PASSWORD", "larpim333666999")

# =====================================================================
# ИСТОЧНИКИ НОВОСТЕЙ
# =====================================================================
# Доверенные пользователи (ID через запятую; ADMIN_ID добавляется автоматически)
NEWS_TRUSTED_USER_IDS_RAW: str = (
    os.getenv("NEWS_TRUSTED_USER_IDS", "")
    or os.getenv("NEWS_TRUSTED_SENDERS", "")
)
# Доверенные каналы (ссылки t.me/..., @username или ID через запятую).
# Каналы, указанные в анкетах стран (countries.channel_link), доверены автоматически.
NEWS_TRUSTED_CHANNELS_RAW: str = os.getenv("NEWS_TRUSTED_CHANNELS", "")

# =====================================================================
# USERBOT (Telethon) — чтение истории тем
# =====================================================================
# Поддерживаются оба формата имён переменных: TG_API_ID / API_ID
_TG_API_ID = os.getenv("TG_API_ID", "") or os.getenv("API_ID", "")
TG_API_ID: int = int(_TG_API_ID or "0")
_TG_API_HASH = os.getenv("TG_API_HASH", "") or os.getenv("API_HASH", "")
TG_API_HASH: str = _TG_API_HASH or ""
SESSION_NAME: str = os.getenv("SESSION_NAME", "warlord_userbot")

# =====================================================================
# БАЗА ДАННЫХ
# =====================================================================
_VOLUME_DATA_DIR = Path("/app/warlord_data")
_VOLUME_DB = str(_VOLUME_DATA_DIR / "warlord.sqlite3")
_LEGACY_DB = str((DATA_DIR / "warlord.sqlite3").resolve())
_DB_ENV = os.getenv("DATABASE_PATH", "").strip()
_DB_ENV_IS_LEGACY = bool(_DB_ENV) and str(Path(_DB_ENV).resolve()) == _LEGACY_DB
if _VOLUME_DATA_DIR.is_dir() and (not _DB_ENV or _DB_ENV_IS_LEGACY):
    # На Railway volume смонтирован в /app/warlord_data (см. railway.toml/DEPLOY.md).
    # Путь bot/data/... из .env.example внутри контейнера ведёт в перезаписываемый слой.
    DATABASE_PATH: str = _VOLUME_DB
elif _DB_ENV:
    DATABASE_PATH = _DB_ENV
else:
    DATABASE_PATH = str(DATA_DIR / "warlord.sqlite3")

# =====================================================================
# ТЕЛЕГРАМ КАНАЛ / ТЕМЫ СУПЕРГРУППЫ
# =====================================================================
# Ссылки: https://t.me/c/2446986804/{topic_id}
# Реальный chat_id для супергруппы: -1002446986804
TARGET_CHAT_ID: int = int(os.getenv("TARGET_CHAT_ID", "-1002446986804") or "0")
TARGET_TOPIC_ID: int = int(os.getenv("TARGET_TOPIC_ID", "65881") or "0")      # новости стран
NEWS_TOPIC_ID: int = int(os.getenv("NEWS_TOPIC_ID", "65881") or "0")           # новости стран (явный алиас)
RESEARCH_TOPIC_ID: int = int(os.getenv("RESEARCH_TOPIC_ID", "238416") or "0")   # тема исследований
RESEARCH_TOPIC_URL: str = os.getenv("RESEARCH_TOPIC_URL", "https://t.me/c/2446986804/238416")
TOPIC_NEWS_COUNTRIES: int = TARGET_TOPIC_ID                                    # то же самое, алиас для ясности

# Дополнительные темы той же супергруппы
TOPIC_CARDS_COUNTRIES = int(os.getenv("TOPIC_CARDS_COUNTRIES", "126109") or "0")   # карточки стран
TOPIC_CARDS_FACTIONS = int(os.getenv("TOPIC_CARDS_FACTIONS", "172865") or "0")     # карточки группировок
ANKETA_TOPIC_ID = int(os.getenv("ANKETA_TOPIC_ID", "65885") or "0")                # анкеты
TOPIC_APPLICATIONS = int(os.getenv("TOPIC_APPLICATIONS", "65885") or "0")          # анкеты (алиас)
TOPIC_WARS = int(os.getenv("TOPIC_WARS", "83064") or "0")                          # войны стран

# =====================================================================
# АИ (DeepSeek)
# =====================================================================
DEEPSEEK_API_KEY: str = os.getenv("DEEPSEEK_API_KEY", "")
DEEPSEEK_BASE_URL: str = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
DEEPSEEK_MODEL: str = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
DEEPSEEK_MODEL_FAST: str = os.getenv("DEEPSEEK_MODEL_FAST", "deepseek-chat")
# Резервный LLM-провайдер (Cloudflare Workers AI) — используется, если DeepSeek недоступен
CLOUDFLARE_ACCOUNT_ID: str = os.getenv("CLOUDFLARE_ACCOUNT_ID", "")
CLOUDFLARE_API_TOKEN: str = os.getenv("CLOUDFLARE_API_TOKEN", "")
CLOUDFLARE_MODEL: str = os.getenv(
    "CLOUDFLARE_MODEL", "@cf/meta/llama-3.3-70b-instruct-fp8-fast"
)
# Резервный LLM-провайдер (Groq) — используется при сбоях/таймаутах DeepSeek
GROQ_API_KEY: str = os.getenv("GROQ_API_KEY", "")
GROQ_BASE_URL: str = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1")
GROQ_MODEL: str = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
GROQ_MODEL_FAST: str = os.getenv("GROQ_MODEL_FAST", "llama-3.1-8b-instant")
# Экономия токенов: лимиты на ответ (в токенах)
LLM_MAX_TOKENS_FAST: int = int(os.getenv("LLM_MAX_TOKENS_FAST", "300"))
LLM_MAX_TOKENS_NEWS: int = int(os.getenv("LLM_MAX_TOKENS_NEWS", "200"))
LLM_MAX_TOKENS_NEWS_SMALL: int = int(os.getenv("LLM_MAX_TOKENS_NEWS_SMALL", "150"))
LLM_CACHE_TTL_SECONDS: int = int(os.getenv("LLM_CACHE_TTL_SECONDS", "3600"))

# =====================================================================
# ТАЙМЕРЫ
# =====================================================================
# Время ожидания ответа защитника (секунды)
DEFENDER_RESPONSE_TIMEOUT_HOURS: int = 24

# =====================================================================
# ФОРМУЛЫ БОЯ
# =====================================================================
# Бонусы тактик (множитель к силе)
TACTIC_BONUSES: dict[str, float] = {
    "оборона": 0.20,
    "наступление": 0.10,
    "фланг": 0.15,
    "засада": 0.15,
    "рекон scatter": 0.10,
    "морская блокада": 0.05,
}

# Коэффициент потерь (доля от силы противника)
LOSS_COEFFICIENT: float = 0.30

# =====================================================================
# Рост населения
# =====================================================================
POPULATION_GROWTH_RATE: float = 0.02
POPULATION_GROWTH_MIN: int = 1
POPULATION_GROWTH_MAX: int = 50
POPULATION_STAGNATION_DAYS: int = 3

# =====================================================================
# Инфраструктура (вместимость)
# =====================================================================
INFRA_CITY: int = 120
INFRA_PGT: int = 90
INFRA_SETTLEMENT: int = 70
INFRA_VILLAGE: int = 50
INFRA_HOSPITAL: int = 10
INFRA_SCHOOL: int = 5

# =====================================================================
# Планировщик
# =====================================================================
SCHEDULER_INTERVAL_HOURS: float = float(os.getenv("SCHEDULER_INTERVAL_HOURS", "2.0") or "2.0")
# Как часто проверять очередь новостей (минуты); экономический тик остаётся 1 раз в 2 часа (12 в сутки)
UPDATE_INTERVAL_MINUTES: int = int(os.getenv("UPDATE_INTERVAL_MINUTES", "1") or "1")

# =====================================================================
# ВАЙП ИГРЫ (сообщения до этой даты не обрабатываются)
# =====================================================================
WIPE_DATE = "2026-12-15"  # дата вайпа, сообщения до неё не валидны

# =====================================================================
# Белый список полей для ручного редактирования
# =====================================================================
EDITABLE_NUMERIC_FIELDS: tuple[str, ...] = (
    "population", "population_capacity", "budget", "income_daily", "expenses_daily",
    "army_infantry", "stability", "happiness", "war_support", "support_gov",
)
EDITABLE_TEXT_FIELDS: tuple[str, ...] = (
    "tax_level", "ruler", "party", "ideology", "color", "status", "flag_file_id",
)
EDITABLE_JSON_FIELDS: tuple[str, ...] = (
    "settlements_json", "industry_json", "research_json", "resources_json",
)
ALL_EDITABLE_FIELDS: tuple[str, ...] = EDITABLE_NUMERIC_FIELDS + EDITABLE_TEXT_FIELDS + EDITABLE_JSON_FIELDS

# =====================================================================
# Статусы стран
# =====================================================================
ACTIVITY_STATUSES: tuple[str, ...] = (
    "active", "inactive", "afk", "neutral", "data_error", "not_accepted",
    "anreg", "unreg", "not_registered",
)
FACTION_STATUSES: tuple[str, ...] = (
    "active", "inactive", "afk", "neutral", "anreg", "disbanded",
)
FROZEN_STATUSES: tuple[str, ...] = (
    "inactive", "afk", "neutral", "anreg", "unreg",
    "not_registered", "not_accepted", "data_error",
)
UNPUBLISHABLE_STATUSES: tuple[str, ...] = ("neutral", "data_error")
STATUS_BANNERED: tuple[str, ...] = (
    "not_accepted", "not_registered", "unreg", "anreg",
    "inactive", "afk",
)

# Логгер
import logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
log = logging.getLogger("warlord")
if _VOLUME_DATA_DIR.is_dir() and not DATABASE_PATH.startswith(str(_VOLUME_DATA_DIR)):
    log.warning(
        "DATABASE_PATH=%s вне Railway volume %s — данные могут теряться при рестарте",
        DATABASE_PATH,
        _VOLUME_DATA_DIR,
    )