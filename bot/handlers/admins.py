"""Управление администраторами."""

import logging
from aiogram import Router, F
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.keyboards.admin_kb import (
    admins_menu_kb, admins_kb, cancel_kb, main_menu_kb
)
from bot.states import ManageAdmins
from bot.utils import admin_only_cb, admin_only, get_admin_info, notify_log_chat, parse_user_link
from config import SUPER_ADMIN_IDS
from database.models import SessionLocal
from database import crud
from bot.handlers.menu import menu_admins

logger = logging.getLogger(__name__)
router = Router()


# ── Добавить администратора ───────────────────────────────────

@router.callback_query(F.data == "admin:add")
async def admin_add_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    db.close()
    await state.set_state(ManageAdmins.enter_admin_id_or_link)
    await state.update_data(action="add")
    await callback.message.edit_text(
        "Отправьте <b>числовой User ID</b> нового администратора.\n\n"
        "<b>Как его узнать?</b>\n"
        "Пользователь должен написать боту @userinfobot, и тот пришлет ему его ID.",
        reply_markup=cancel_kb("menu:admins"),
    )
    await callback.answer()


@router.message(ManageAdmins.enter_admin_id_or_link)
async def admin_add_process(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return

    text = message.text.strip()
    admin_id, admin_username = get_admin_info(message.from_user)

    try:
        new_admin_id = int(text)
    except ValueError:
        await message.answer("ID должен быть числом. Попробуйте еще раз.", reply_markup=cancel_kb("menu:admins"))
        db.close()
        return

    if new_admin_id in SUPER_ADMIN_IDS:
        await message.answer("Этот пользователь уже является администратором (суперадмин).", reply_markup=admins_menu_kb())
        db.close()
        await state.clear()
        return

    existing = crud.is_admin_in_db(db, new_admin_id)
    if existing:
        await message.answer("Этот пользователь уже является администратором.", reply_markup=admins_menu_kb())
        db.close()
        await state.clear()
        return

    try:
        # Попробуем подтянуть имя и юзернейм если получится
        target_username = None
        target_name = None
        try:
            chat = await message.bot.get_chat(new_admin_id)
            target_username = chat.username
            target_name = f"{chat.first_name or ''} {chat.last_name or ''}".strip()
        except Exception:
            pass

        crud.add_admin(db, telegram_id=new_admin_id, username=target_username,
                       full_name=target_name, added_by_id=admin_id)
        db.commit()
        await notify_log_chat(
            message.bot,
            f"👤 [{admin_username or admin_id}] добавил администратора "
            f"<code>{new_admin_id}</code>"
            f"{f' (@{target_username})' if target_username else ''}"
            f"{f' — {target_name}' if target_name else ''}"
        )
        await message.answer(
            f"✅ Администратор с ID <code>{new_admin_id}</code> успешно добавлен.",
        )
    except Exception as e:
        db.rollback()
        await message.answer(f"❌ Ошибка: {e}", reply_markup=admins_menu_kb())
    finally:
        db.close()

    await state.clear()
    
    # Чтобы отобразить обновленный список администраторов, сымитируем вызов меню:
    class DummyCallback:
        def __init__(self, msg):
            self.message = msg
            self.from_user = msg.from_user
        async def answer(self, *args, **kwargs):
            pass

    dummy_cb = DummyCallback(message)
    # Отправим новое сообщение со списком, так как мы только что ответили обычным текстом
    # Для этого создадим фейковый callback
    msg = await message.answer("Загрузка...")
    dummy_cb.message = msg
    await menu_admins(dummy_cb, state)


# ── Удалить администратора ────────────────────────────────────

@router.callback_query(F.data == "admin:remove")
async def admin_remove_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return

    try:
        admins = crud.get_admins(db)
    finally:
        db.close()

    if not admins:
        await callback.answer("Нет администраторов для удаления.", show_alert=True)
        # Имитируем возврат
        await menu_admins(callback, state)
        return

    await state.set_state(ManageAdmins.confirm_remove)
    await callback.message.edit_text(
        "Выберите администратора для удаления:",
        reply_markup=admins_kb(admins, cb_prefix="admin_del", back_cb="menu:admins")
    )
    await callback.answer()


@router.callback_query(ManageAdmins.confirm_remove, F.data.startswith("admin_del:"))
async def admin_remove_confirm(callback: CallbackQuery, state: FSMContext):
    target_id = int(callback.data.split(":")[1])
    admin_id, _ = get_admin_info(callback.from_user)

    if target_id in SUPER_ADMIN_IDS:
        await callback.answer("Нельзя удалить суперадмина из конфига.", show_alert=True)
        return

    if target_id == admin_id:
        await callback.answer("Нельзя удалить самого себя.", show_alert=True)
        return

    db = SessionLocal()
    try:
        is_admin = crud.is_admin_in_db(db, target_id)
        if is_admin:
            crud.remove_admin(db, target_id, removed_by_id=admin_id)
            db.commit()
            await notify_log_chat(
                callback.bot,
                f"👤 [{admin_username or admin_id}] удалил администратора <code>{target_id}</code>"
            )
            await callback.answer(f"Администратор {target_id} удален.", show_alert=True)
        else:
            await callback.answer("Администратор уже удален.", show_alert=True)
    except Exception as e:
        db.rollback()
        await callback.answer(f"Ошибка: {e}", show_alert=True)
    finally:
        db.close()
    
    await state.clear()
    await menu_admins(callback, state)
