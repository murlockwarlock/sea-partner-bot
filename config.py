import os
from dotenv import load_dotenv

load_dotenv()

# Instance
INSTANCE_NAME = os.getenv("INSTANCE_NAME", "vietnam")

# Telegram Bot
BOT_TOKEN = os.getenv("BOT_TOKEN")

# Администраторы
SUPER_ADMIN_IDS = [
    int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()
]

# Database
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///sea_partners.db")
PG_DATABASE_URL = os.getenv("PG_DATABASE_URL")

# Proxy
PROXY_URL = os.getenv("PROXY_URL")

# Логирование
LOG_CHAT_ID = os.getenv("LOG_CHAT_ID")
if LOG_CHAT_ID:
    try:
        LOG_CHAT_ID = int(LOG_CHAT_ID)
    except ValueError:
        pass
