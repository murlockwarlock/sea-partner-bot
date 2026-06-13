import asyncio
import logging
import logging.handlers
import os
import signal
import sys

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand
from aiogram.client.session.aiohttp import AiohttpSession

from config import BOT_TOKEN, INSTANCE_NAME, PROXY_URL
from database.models import init_db
from scheduler.tasks import start_scheduler
from bot.handlers import menu, partners, admin, admins, media, history, accounts

# ── Настройка логирования (файл + консоль) ─────────────────────────
LOGS_DIR = 'logs'
LOG_FILE = os.getenv("LOG_FILE", f"sea_partner_bot_{INSTANCE_NAME}.log")

if not os.path.exists(LOGS_DIR):
    os.makedirs(LOGS_DIR)

log_path = os.path.join(LOGS_DIR, LOG_FILE)

# Ротация логов и форматирование
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[
        logging.handlers.RotatingFileHandler(
            log_path, maxBytes=5 * 1024 * 1024, backupCount=3, encoding='utf-8'
        ),
        logging.StreamHandler(sys.stdout)
    ]
)

# Уменьшаем уровень логирования для шумных библиотек
logging.getLogger("aiogram").setLevel(logging.WARNING)
logging.getLogger("apscheduler").setLevel(logging.WARNING)
logging.getLogger("pyrogram").setLevel(logging.WARNING)

logger = logging.getLogger(__name__)


async def main():
    init_db()
    logger.info(f"✅ БД инициализирована ({INSTANCE_NAME}).")

    if PROXY_URL:
        session = AiohttpSession(proxy=PROXY_URL, timeout=120)
        bot = Bot(
            token=BOT_TOKEN,
            session=session,
            default=DefaultBotProperties(
                parse_mode=ParseMode.HTML,
                link_preview_is_disabled=True,
            ),
        )
        logger.info(f"Используется прокси для Bot API: {PROXY_URL}")
    else:
        session = AiohttpSession(timeout=120)
        bot = Bot(
            token=BOT_TOKEN,
            session=session,
            default=DefaultBotProperties(
                parse_mode=ParseMode.HTML,
                link_preview_is_disabled=True,
            ),
        )

    # Запускаем планировщик
    start_scheduler(bot)

    dp = Dispatcher(storage=MemoryStorage())

    # Устанавливаем меню команд (слева внизу). Не блокируем polling из-за проблем прокси.
    try:
        await asyncio.wait_for(
            bot.set_my_commands([
                BotCommand(command="start", description="Главное меню"),
                BotCommand(command="admin", description="Админ-панель (только для админов)"),
            ]),
            timeout=10,
        )
    except Exception as e:
        logger.warning(f"Не удалось быстро установить команды бота, продолжаю запуск: {e}")

    # Подключаем роутеры
    dp.include_router(menu.router)
    dp.include_router(partners.router)
    dp.include_router(admin.router)
    dp.include_router(admins.router)
    dp.include_router(accounts.router)
    dp.include_router(media.router)
    dp.include_router(history.router)

    # Перехват SIGINT и SIGTERM для корректной остановки
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, lambda: asyncio.create_task(shutdown(dp, bot)))

    try:
        try:
            await asyncio.wait_for(bot.delete_webhook(drop_pending_updates=True), timeout=10)
        except Exception as e:
            logger.warning(f"Не удалось быстро удалить webhook, продолжаю polling: {e}")
        logger.info(f"🤖 Бот запущен (Long Polling, {INSTANCE_NAME})...")
        await dp.start_polling(bot)
    finally:
        await bot.session.close()


async def shutdown(dp: Dispatcher, bot: Bot):
    logger.info("🛑 Завершение работы...")
    from scheduler.tasks import stop_scheduler
    stop_scheduler()
    await dp.storage.close()
    await bot.session.close()
    sys.exit(0)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Остановка бота вручную.")
