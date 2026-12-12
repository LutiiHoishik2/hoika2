"""
assistant/config.py
Конфигурация бота-ассистента Warlord RP.
"""

from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent

# Токен бота-ассистента (отдельный от основного бота)
ASSISTANT_BOT_TOKEN: str = os.getenv("ASSISTANT_BOT_TOKEN", "")

# ID администратора (для доступа к админ-функциям)
ADMIN_ID: int = int(os.getenv("ADMIN_ID", "0") or "0")

# Путь к основной базе данных Warlord RP
DB_PATH: str = str(BASE_DIR.parent / "bot" / "data" / "warlord.sqlite3")

# Модель DeepSeek (если будет использоваться для уточнений)
DEEPSEEK_API_KEY: str = os.getenv("DEEPSEEK_API_KEY", "")
DEEPSEEK_BASE_URL: str = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
DEEPSEEK_MODEL: str = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")

# Логирование
LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO")
