import asyncio
import os
import sys
from datetime import date
from sqlalchemy.orm import sessionmaker
from sqlalchemy import create_engine

sys.path.append("/root/sea-partner-bot")
import logging
logging.basicConfig(level=logging.INFO)

from aiogram import Bot
from config import BOT_TOKEN, LOG_CHAT_ID

SQLITE_URL = "sqlite:////root/sea-partner-bot/sea_partners.db"
engine = create_engine(SQLITE_URL)
SessionLocal = sessionmaker(bind=engine)

async def test_all():
    db = SessionLocal()
    from database.models import Package, Partner
    from database.crud import create_partner, delete_partner
    from bot.utils import notify_log_chat
    from scheduler.tasks import check_and_update_partners
    import userbot.editor
    
    async def fake_update(*args, **kwargs):
        print("Mocked update_package_posts called")
        
    userbot.editor.update_package_posts = fake_update

    bot = Bot(token=BOT_TOKEN)

    try:
        # 1. Найти пакет Тест
        pkg = db.query(Package).filter(Package.name == "Тест").first()
        if not pkg:
            print("Пакет Тест не найден!")
            return

        # Установить админа
        admin_id = 6661942363 # Первый админ из конфига
        pkg.notification_admin_id = admin_id
        db.commit()
        print(f"Админ для {pkg.name} установлен: {admin_id}")

        # 2. Удалить старого тестового партнера, если есть
        old_p = db.query(Partner).filter(Partner.username == "@test_expiring").first()
        if old_p:
            delete_partner(db, old_p.id)
            db.commit()

        # 3. Добавить партнера, который истекает сегодня
        start = date(2026, 5, 1)
        end = date.today()
        
        # Manually create it so we can force is_active=True even if it expires today
        from database.models import Partner
        # get position
        last = db.query(Partner).filter_by(package_id=pkg.id).order_by(Partner.position.desc()).first()
        pos = (last.position + 1) if last else 0
        
        p = Partner(
            package_id=pkg.id,
            username="@test_expiring",
            start_date=start,
            end_date=end,
            is_active=True,
            position=pos,
            added_by_admin_id=admin_id
        )
        db.add(p)
        db.commit()
        db.refresh(p)
        print("Тестовый партнер создан (истекает сегодня, статус активен).")

        # 4. Отправить тестовые логи от лица админа
        await notify_log_chat(bot, "🔧 ТЕСТИРОВАНИЕ: Отправляю примеры логов, как если бы вы нажимали кнопки:")
        await notify_log_chat(bot, f"➕ [Админ 6661942363] добавил партнера @test_expiring в пакет 'Тест'")
        await notify_log_chat(bot, f"📅 [Админ 6661942363] изменил дату окончания партнера @test_expiring на 05.2026")
        
        # 5. Вызвать планировщик!
        print("Запускаю планировщик...")
        await notify_log_chat(bot, "⏳ ВНИМАНИЕ: Сейчас сработает искусственный вызов планировщика!")
        
        await check_and_update_partners(bot)
        
        print("Тестирование завершено!")
    finally:
        db.close()
        await bot.session.close()

if __name__ == "__main__":
    asyncio.run(test_all())
