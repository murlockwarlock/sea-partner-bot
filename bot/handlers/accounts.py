"""Управление аккаунтами (Userbot)."""

import logging
from aiogram import Router, F
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message, InlineKeyboardMarkup, InlineKeyboardButton
from pyrogram import Client
from pyrogram.errors import SessionPasswordNeeded, PhoneCodeInvalid, PhoneCodeExpired, PasswordHashInvalid

from bot.keyboards.admin_kb import confirm_kb, cancel_kb, main_menu_kb
from bot.states import ManageAccounts
from bot.utils import admin_only_cb, admin_only, get_pyrogram_proxy
from database.models import SessionLocal
from database import crud
from bot.handlers.menu import cmd_menu

logger = logging.getLogger(__name__)
router = Router()

# Храним активные клиенты во время авторизации, чтобы сессия не сбрасывалась
active_clients = {}


def accounts_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Добавить", callback_data="acc:add")],
        [InlineKeyboardButton(text="❌ Удалить", callback_data="acc:remove")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="menu:main")],
    ])


@router.callback_query(F.data == "menu:accounts")
async def accounts_menu(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return

    try:
        accounts = crud.get_accounts(db)
        text = "👤 <b>Управление аккаунтами</b>\n\n"
        if accounts:
            text += "Сохраненные аккаунты:\n"
            for acc in accounts:
                status = "✅" if acc.is_active else "❌"
                text += f"{status} <code>{acc.session_name}</code> ({acc.phone})\n"
        else:
            text += "Нет сохраненных аккаунтов."
    finally:
        db.close()

    await state.clear()
    await callback.message.edit_text(text, reply_markup=accounts_menu_kb())
    await callback.answer()


# ── Добавление аккаунта ──────────────────────────────────────────

@router.callback_query(F.data == "acc:add")
async def acc_add_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    db.close()

    await state.set_state(ManageAccounts.enter_session_name)
    await callback.message.edit_text(
        "Начинаем добавление.\n\n"
        "<b>Шаг 1/5:</b> Придумайте имя сессии (латиницей).",
        reply_markup=cancel_kb("menu:accounts")
    )
    await callback.answer()


@router.message(ManageAccounts.enter_session_name)
async def acc_add_name(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return

    session_name = message.text.strip()
    if crud.get_account_by_name(db, session_name):
        await message.answer("Аккаунт с таким именем уже существует.", reply_markup=cancel_kb("menu:accounts"))
        db.close()
        return
    db.close()

    await state.update_data(session_name=session_name)
    await state.set_state(ManageAccounts.enter_api_id)
    await message.answer(
        "<b>Шаг 2/5:</b> Введите API_ID (число, например <code>28336266</code>).",
        reply_markup=cancel_kb("menu:accounts")
    )


@router.message(ManageAccounts.enter_api_id)
async def acc_add_api_id(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    db.close()

    try:
        api_id = int(message.text.strip())
    except ValueError:
        await message.answer("API_ID должен быть числом.", reply_markup=cancel_kb("menu:accounts"))
        return

    await state.update_data(api_id=api_id)
    await state.set_state(ManageAccounts.enter_api_hash)
    await message.answer(
        "<b>Шаг 3/5:</b> Введите API_HASH (строка, например <code>a9b2c...</code>).",
        reply_markup=cancel_kb("menu:accounts")
    )


@router.message(ManageAccounts.enter_api_hash)
async def acc_add_api_hash(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    db.close()

    api_hash = message.text.strip()
    await state.update_data(api_hash=api_hash)
    await state.set_state(ManageAccounts.enter_phone)
    await message.answer(
        "<b>Шаг 4/5:</b> Введите номер телефона (например, <code>+79001234567</code>).",
        reply_markup=cancel_kb("menu:accounts")
    )


@router.message(ManageAccounts.enter_phone)
async def acc_add_phone(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    db.close()

    phone = message.text.strip()
    data = await state.get_data()
    api_id = data["api_id"]
    api_hash = data["api_hash"]
    session_name = data["session_name"]

    await message.answer("⏳ Пытаюсь подключиться и отправить код...")

    # Создаем клиент Pyrogram in-memory
    client = Client(
        name=session_name,
        api_id=api_id,
        api_hash=api_hash,
        in_memory=True,
        proxy=get_pyrogram_proxy()
    )
    
    try:
        await client.connect()
        sent_code = await client.send_code(phone)
        
        # Сохраняем во временные данные
        await state.update_data(
            phone=phone,
            phone_code_hash=sent_code.phone_code_hash,
        )
        # СОХРАНЯЕМ клиента живым в словаре, чтобы не потерять Auth Key
        active_clients[phone] = client
    except Exception as e:
        logger.error(f"Ошибка при запросе кода: {e}", exc_info=True)
        await message.answer(f"❌ Не удалось отправить код. Ошибка: {e}", reply_markup=cancel_kb("menu:accounts"))
        if client.is_connected:
            await client.disconnect()
        return

    # МЫ НЕ ДЕЛАЕМ disconnect() ЗДЕСЬ, иначе потеряем сессию!
    await state.set_state(ManageAccounts.enter_code)
    await message.answer("✅ Код отправлен! Введите его из Telegram.", reply_markup=cancel_kb("menu:accounts"))


@router.message(ManageAccounts.enter_code)
async def acc_add_code(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return

    code = message.text.strip()
    data = await state.get_data()
    
    client = active_clients.get(data["phone"])
    if not client:
        await message.answer("❌ Сессия устарела. Начните заново.", reply_markup=accounts_menu_kb())
        await state.clear()
        db.close()
        return
    
    try:
        # Мы уже подключены (connect был в acc_add_phone)
        await client.sign_in(
            phone_number=data["phone"],
            phone_code_hash=data["phone_code_hash"],
            phone_code=code
        )
        session_string = await client.export_session_string()
        
        crud.add_account(
            db, 
            session_name=data["session_name"], 
            api_id=data["api_id"], 
            api_hash=data["api_hash"], 
            phone=data["phone"], 
            session_string=session_string
        )
        db.commit()
        
        active_clients.pop(data["phone"], None)
        if client.is_connected:
            await client.disconnect()

        await message.answer("✅ Аккаунт успешно добавлен и авторизован!", reply_markup=accounts_menu_kb())
        await state.clear()
        
    except SessionPasswordNeeded:
        # Двухфакторка
        await state.update_data(code=code) # сохраняем код на всякий случай
        await state.set_state(ManageAccounts.enter_2fa)
        await message.answer("Этот аккаунт защищен 2FA. Введите пароль.", reply_markup=cancel_kb("menu:accounts"))
        
    except (PhoneCodeInvalid, PhoneCodeExpired) as e:
        await message.answer(f"❌ Ошибка кода: {e}. Начните заново.", reply_markup=accounts_menu_kb())
        active_clients.pop(data["phone"], None)
        if client.is_connected:
            await client.disconnect()
        await state.clear()
        
    except Exception as e:
        logger.error(f"Ошибка при входе: {e}", exc_info=True)
        await message.answer(f"❌ Непредвиденная ошибка: {e}", reply_markup=accounts_menu_kb())
        active_clients.pop(data["phone"], None)
        if client.is_connected:
            await client.disconnect()
        await state.clear()
        
        
    finally:
        db.close()


@router.message(ManageAccounts.enter_2fa)
async def acc_add_2fa(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return

    password = message.text.strip()
    data = await state.get_data()
    
    client = active_clients.get(data["phone"])
    if not client:
        await message.answer("❌ Сессия устарела. Начните заново.", reply_markup=accounts_menu_kb())
        await state.clear()
        db.close()
        return
    
    try:
        # Мы уже пытались sign_in(code) на предыдущем шаге, так что можно сразу check_password
            
        await client.check_password(password)
        session_string = await client.export_session_string()
        
        crud.add_account(
            db, 
            session_name=data["session_name"], 
            api_id=data["api_id"], 
            api_hash=data["api_hash"], 
            phone=data["phone"], 
            session_string=session_string
        )
        db.commit()
        
        active_clients.pop(data["phone"], None)
        if client.is_connected:
            await client.disconnect()

        await message.answer("✅ Аккаунт успешно добавлен (2FA)!", reply_markup=accounts_menu_kb())
        await state.clear()
        
    except PasswordHashInvalid:
        await message.answer("❌ Неверный пароль. Попробуйте еще раз.", reply_markup=cancel_kb("menu:accounts"))
        
    except Exception as e:
        logger.error(f"Ошибка при вводе 2FA: {e}", exc_info=True)
        await message.answer(f"❌ Ошибка: {e}", reply_markup=accounts_menu_kb())
        active_clients.pop(data["phone"], None)
        if client.is_connected:
            await client.disconnect()
        await state.clear()
        
    finally:
        db.close()


# ── Удаление аккаунта ────────────────────────────────────────────

@router.callback_query(F.data == "acc:remove")
async def acc_remove_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return

    try:
        accounts = crud.get_accounts(db)
        if not accounts:
            await callback.answer("Нет аккаунтов для удаления.", show_alert=True)
            return

        buttons = [
            [InlineKeyboardButton(text=f"❌ {acc.session_name}", callback_data=f"acc_del:{acc.session_name}")]
            for acc in accounts
        ]
        buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="menu:accounts")])
        
        await callback.message.edit_text("Выберите аккаунт для удаления:", reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
    finally:
        db.close()
    await callback.answer()


@router.callback_query(F.data.startswith("acc_del:"))
async def acc_remove_confirm(callback: CallbackQuery, state: FSMContext):
    session_name = callback.data.split(":")[1]
    
    db = SessionLocal()
    try:
        if crud.remove_account(db, session_name):
            db.commit()
            await callback.answer(f"Аккаунт {session_name} удален.", show_alert=True)
        else:
            await callback.answer("Аккаунт уже удален.", show_alert=True)
    except Exception as e:
        db.rollback()
        await callback.answer(f"Ошибка: {e}", show_alert=True)
    finally:
        db.close()
        
    # Возвращаемся в меню
    await accounts_menu(callback, state)
