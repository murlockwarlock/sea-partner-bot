"""Главное меню и навигация."""

from aiogram import Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import Message, CallbackQuery

from bot.keyboards.admin_kb import (
    main_menu_kb, partners_menu_kb, locations_menu_kb,
    packages_menu_kb, posts_menu_kb, media_menu_kb,
    admins_menu_kb, history_menu_kb,
)
from bot.utils import admin_only, admin_only_cb
from database.models import SessionLocal
from database import crud

router = Router()


def _get_main_menu_text(db) -> str:
    locations = crud.get_locations(db)
    total_packages = 0
    total_partners = 0
    active_partners = 0
    for loc in locations:
        packages = crud.get_packages(db, loc.id)
        total_packages += len(packages)
        for pkg in packages:
            partners = crud.get_partners(db, pkg.id)
            total_partners += len(partners)
            active_partners += sum(1 for p in partners if p.is_active)

    text = (
        f"⚙️ <b>Админ-панель</b>\n\n"
        f"📍 Постов: <b>{len(locations)}</b>\n"
        f"📦 Пакетов: <b>{total_packages}</b>\n"
        f"👥 Партнёров: <b>{active_partners}</b> активных / <b>{total_partners}</b> всего\n\n"
        f"👇 Выберите раздел:"
    )
    return text


@router.message(Command("start"))
async def cmd_start(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    await state.clear()
    text = _get_main_menu_text(db)
    db.close()
    await message.answer(text, reply_markup=main_menu_kb())


@router.message(Command("menu"))
async def cmd_menu(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    await state.clear()
    text = _get_main_menu_text(db)
    db.close()
    await message.answer(text, reply_markup=main_menu_kb())


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    await state.clear()
    text = _get_main_menu_text(db)
    db.close()
    await message.answer(f"Действие отменено.\n\n{text}", reply_markup=main_menu_kb())


@router.callback_query(lambda c: c.data == "menu:main")
async def menu_main(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    await state.clear()
    text = _get_main_menu_text(db)
    db.close()
    await callback.message.edit_text(text, reply_markup=main_menu_kb())
    await callback.answer()


@router.callback_query(lambda c: c.data == "menu:partners")
async def menu_partners(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    db.close()
    await state.clear()
    await callback.message.edit_text("🗂 <b>Управление партнёрами</b>\n\nВыберите действие:", reply_markup=partners_menu_kb())
    await callback.answer()


@router.callback_query(lambda c: c.data == "menu:locations")
async def menu_locations(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    db.close()
    await state.clear()
    await callback.message.edit_text("📍 <b>Управление постами</b>\n\nВыберите действие:", reply_markup=locations_menu_kb())
    await callback.answer()


@router.callback_query(lambda c: c.data == "menu:packages")
async def menu_packages(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    db.close()
    await state.clear()
    await callback.message.edit_text("📦 <b>Управление пакетами</b>\n\nВыберите действие:", reply_markup=packages_menu_kb())
    await callback.answer()


@router.callback_query(lambda c: c.data == "menu:posts")
async def menu_posts(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    db.close()
    await state.clear()
    await callback.message.edit_text("📌 <b>Управление постами</b>\n\nВыберите действие:", reply_markup=posts_menu_kb())
    await callback.answer()


@router.callback_query(lambda c: c.data == "menu:media")
async def menu_media(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    db.close()
    await state.clear()
    await callback.message.edit_text("🖼 <b>Управление медиа</b>\n\nВыберите действие:", reply_markup=media_menu_kb())
    await callback.answer()


@router.callback_query(lambda c: c.data == "menu:admins")
async def menu_admins(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    
    from database import crud
    from config import SUPER_ADMIN_IDS
    try:
        admins = crud.get_admins(db)
        
        text = "👮‍♂️ <b>Управление администраторами</b>\n\n"
        text += "Текущие администраторы:\n"
        
        # Суперадмины из .env
        for sid in SUPER_ADMIN_IDS:
            text += f"👑 <a href='tg://user?id={sid}'>{sid}</a> (Владелец)\n"

        # Из БД
        for a in admins:
            display_name = f"@{a.username}" if a.username else str(a.telegram_id)
            if a.full_name:
                display_name += f" ({a.full_name})"
            text += f"👮‍♂️ <a href='tg://user?id={a.telegram_id}'>{display_name}</a>\n"
            
    finally:
        db.close()
        
    await state.clear()
    await callback.message.edit_text(text, reply_markup=admins_menu_kb())
    await callback.answer()


@router.callback_query(lambda c: c.data == "menu:history")
async def menu_history(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    db.close()
    await state.clear()
    await callback.message.edit_text("📜 <b>История изменений</b>\n\nВыберите действие:", reply_markup=history_menu_kb())
    await callback.answer()


@router.callback_query(lambda c: c.data == "menu:find")
async def menu_find(callback: CallbackQuery, state: FSMContext):
    from bot.states import FindPost
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    db.close()
    await state.set_state(FindPost.enter_link)
    await callback.message.edit_text(
        "🔍 Отправьте ссылку на пост:\n"
        "Форматы:\n"
        "• <code>https://t.me/channel/123</code>\n"
        "• <code>https://t.me/c/1234567890/123</code>",
        reply_markup=__import__('bot.keyboards.admin_kb', fromlist=['cancel_kb']).cancel_kb("menu:posts"),
    )
    await callback.answer()


@router.callback_query(lambda c: c.data == "cancel")
async def cancel_handler(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    db = SessionLocal()
    text = _get_main_menu_text(db)
    db.close()
    await callback.message.edit_text(text, reply_markup=main_menu_kb())
    await callback.answer()
