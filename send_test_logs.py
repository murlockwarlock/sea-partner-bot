import asyncio
import sys
from aiogram import Bot

sys.path.append("/root/sea-partner-bot")
from config import BOT_TOKEN, LOG_CHAT_ID

async def main():
    bot = Bot(token=BOT_TOKEN)
    admin_id = 6661942363 # The user's super admin ID based on config
    pkg_name = "Недвижимость Нячанг Тест"
    
    try:
        if not LOG_CHAT_ID:
            print("LOG_CHAT_ID not found!")
            return
            
        print("Sending tests to log chat...")
        await bot.send_message(LOG_CHAT_ID, f"🔧 ТЕСТ: Отправляю искусственные логи для пакета '{pkg_name}'")
        await bot.send_message(LOG_CHAT_ID, f"➕ [Админ {admin_id}] добавил партнера @test_partner в пакет '{pkg_name}'")
        await bot.send_message(LOG_CHAT_ID, f"📅 [Админ {admin_id}] изменил дату окончания партнера @test_partner на 05.2026")
        await bot.send_message(LOG_CHAT_ID, f"↕️ [Админ {admin_id}] переместил партнера @test_partner в пакете '{pkg_name}' на позицию 1")
        await bot.send_message(LOG_CHAT_ID, f"🗑 [Админ {admin_id}] удалил партнера @test_partner из пакета '{pkg_name}'")
        
        await bot.send_message(LOG_CHAT_ID, "---")
        await bot.send_message(LOG_CHAT_ID, f"⏰ Планировщик автоматически отключил партнера @test_partner (срок истёк 2026-05-25)")
        
        print("Sending expiration notice to admin...")
        try:
            await bot.send_message(
                chat_id=admin_id,
                text=f"⚠️ У партнера <b>@test_partner</b> в пакете <b>{pkg_name}</b> сегодня закончился срок размещения (2026-05-25)!"
            )
            print("Sent to admin.")
        except Exception as e:
            print(f"Failed to send to admin: {e}")
            
    finally:
        await bot.session.close()

if __name__ == "__main__":
    asyncio.run(main())
