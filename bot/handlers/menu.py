"""Главное меню и навигация."""

import re

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import Message, CallbackQuery

from bot.keyboards.admin_kb import (
    main_menu_kb, partners_menu_kb, locations_menu_kb,
    packages_menu_kb, posts_menu_kb, media_menu_kb,
    admins_menu_kb, history_menu_kb,
    settings_menu_kb, cancel_kb,
)
from bot.states import BotSettings
from bot.utils import admin_only, admin_only_cb
from config import LOG_CHAT_ID
from database.models import SessionLocal
from database import crud
from userbot.editor import update_package_posts

router = Router()
LOG_CHAT_RE = re.compile(r"^(?:-?\d+|@[A-Za-z][A-Za-z0-9_]{3,})$")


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


def _chat_status(db, key: str, fallback=None) -> tuple[str, bool]:
    configured = crud.get_setting(db, key)
    if configured == "":
        current = "отключён"
        enabled = False
    elif configured is not None:
        current = f"<code>{configured}</code>"
        enabled = True
    elif fallback:
        current = f"<code>{fallback}</code> (из конфигурации)"
        enabled = True
    else:
        current = "не настроен"
        enabled = False
    return current, enabled


def _chat_enabled(db, key: str, fallback=None) -> bool:
    return _chat_status(db, key, fallback)[1]


@router.callback_query(F.data == "menu:settings")
async def menu_settings(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    await state.clear()
    log_status, log_enabled = _chat_status(db, "log_chat_id", LOG_CHAT_ID)
    notification_status, notification_enabled = _chat_status(db, "notification_chat_id")
    verified_months = crud.get_verified_months(db)
    removal_days_str = crud.get_setting(db, "verified_removal_days")
    removal_days = int(removal_days_str) if removal_days_str and removal_days_str.isdigit() else 0
    db.close()
    text = (
        "⚙️ <b>Настройки</b>\n\n"
        f"📝 Лог-чат: {log_status}\n"
        f"🔔 Уведомления об истечении: {notification_status}\n"
        f"📅 Срок проверенного партнёра: {verified_months} мес.\n"
        f"⏳ Дни удаления проверенных: {removal_days}"
    )
    await callback.message.edit_text(
        text,
        reply_markup=settings_menu_kb(log_enabled, notification_enabled, verified_months, removal_days),
    )
    await callback.answer()


@router.callback_query(F.data == "settings:log_chat")
async def log_chat_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    db.close()
    await state.set_state(BotSettings.enter_log_chat)
    await callback.message.edit_text(
        "📝 Отправьте ID лог-чата, например <code>-1001234567890</code>, "
        "или публичный username <code>@channel</code>.\n\n"
        "Бот должен быть добавлен в чат и иметь право отправлять сообщения.",
        reply_markup=cancel_kb("menu:settings"),
    )
    await callback.answer()


@router.message(BotSettings.enter_log_chat)
async def log_chat_save(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    value = (message.text or "").strip()
    if not LOG_CHAT_RE.fullmatch(value):
        db.close()
        await message.answer(
            "❌ Нужен числовой ID чата или <code>@username</code>:",
            reply_markup=cancel_kb("menu:settings"),
        )
        return
    target = int(value) if value.lstrip("-").isdigit() else value
    try:
        await message.bot.send_message(
            target,
            "✅ Этот чат подключён для журналирования действий админ-бота.",
        )
        crud.set_setting(db, "log_chat_id", value)
        db.commit()
        await state.clear()
        db2 = SessionLocal()
        kwargs = _settings_kwargs(db2)
        db2.close()
        await message.answer(
            f"✅ Лог-чат сохранён: <code>{value}</code>",
            reply_markup=settings_menu_kb(**kwargs),
        )
    except Exception as exc:
        db.rollback()
        await message.answer(
            f"❌ Не удалось отправить тестовое сообщение: {exc}",
            reply_markup=cancel_kb("menu:settings"),
        )
    finally:
        db.close()


@router.callback_query(F.data == "settings:log_chat_disable")
async def log_chat_disable(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    crud.set_setting(db, "log_chat_id", "")
    db.commit()
    db.close()
    await state.clear()
    db2 = SessionLocal()
    kwargs = _settings_kwargs(db2)
    db2.close()
    await callback.message.edit_text(
        "⚙️ <b>Настройки</b>\n\nЛог-чат: отключён",
        reply_markup=settings_menu_kb(**kwargs),
    )
    await callback.answer("Лог-чат отключён")


@router.callback_query(F.data == "settings:notification_chat")
async def notification_chat_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    db.close()
    await state.set_state(BotSettings.enter_notification_chat)
    await callback.message.edit_text(
        "🔔 Отправьте ID чата уведомлений, например <code>-1001234567890</code>, "
        "или публичный username <code>@channel</code>.\n\n"
        "Сюда будут приходить только уведомления о пакетах, истекающих сегодня.",
        reply_markup=cancel_kb("menu:settings"),
    )
    await callback.answer()


@router.message(BotSettings.enter_notification_chat)
async def notification_chat_save(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    value = (message.text or "").strip()
    if not LOG_CHAT_RE.fullmatch(value):
        db.close()
        await message.answer(
            "❌ Нужен числовой ID чата или <code>@username</code>:",
            reply_markup=cancel_kb("menu:settings"),
        )
        return
    target = int(value) if value.lstrip("-").isdigit() else value
    try:
        await message.bot.send_message(
            target,
            "✅ Этот чат подключён для уведомлений о пакетах, истекающих сегодня.",
        )
        crud.set_setting(db, "notification_chat_id", value)
        db.commit()
        await state.clear()
        db2 = SessionLocal()
        kwargs = _settings_kwargs(db2)
        db2.close()
        await message.answer(
            f"✅ Чат уведомлений сохранён: <code>{value}</code>",
            reply_markup=settings_menu_kb(**kwargs),
        )
    except Exception as exc:
        db.rollback()
        await message.answer(
            f"❌ Не удалось отправить тестовое сообщение: {exc}",
            reply_markup=cancel_kb("menu:settings"),
        )
    finally:
        db.close()


@router.callback_query(F.data == "settings:notification_chat_disable")
async def notification_chat_disable(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    crud.set_setting(db, "notification_chat_id", "")
    db.commit()
    db.close()
    await state.clear()
    db2 = SessionLocal()
    kwargs = _settings_kwargs(db2)
    db2.close()
    await callback.message.edit_text(
        "⚙️ <b>Настройки</b>\n\n"
        "🔔 Уведомления об истечении: отключены",
        reply_markup=settings_menu_kb(**kwargs),
    )
    await callback.answer("Уведомления отключены")


def _settings_kwargs(db) -> dict:
    log_enabled = _chat_enabled(db, "log_chat_id", LOG_CHAT_ID)
    notification_enabled = _chat_enabled(db, "notification_chat_id")
    verified_months = crud.get_verified_months(db)
    removal_days_str = crud.get_setting(db, "verified_removal_days")
    removal_days = int(removal_days_str) if removal_days_str and removal_days_str.isdigit() else 0
    return dict(log_chat_enabled=log_enabled, notification_chat_enabled=notification_enabled,
                verified_months=verified_months, verified_removal_days=removal_days)


@router.callback_query(F.data == "settings:verified_months")
async def verified_months_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    db.close()
    await state.set_state(BotSettings.enter_verified_months)
    await callback.message.edit_text(
        "📅 Через сколько месяцев партнёр становится проверенным?\n\n"
        "Введите число (например: 6):",
        reply_markup=cancel_kb("menu:settings"),
    )
    await callback.answer()


@router.message(BotSettings.enter_verified_months)
async def verified_months_save(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    text = (message.text or "").strip()
    if not text.isdigit() or int(text) < 1:
        await message.answer("❌ Введите положительное число:", reply_markup=cancel_kb("menu:settings"))
        db.close()
        return
    months = int(text)
    crud.set_setting(db, "verified_months", str(months))
    changed = crud.reconcile_partner_groups(db)
    affected_package_ids = {partner.package_id for partner in changed}
    db.commit()
    for package_id in affected_package_ids:
        package = crud.get_package(db, package_id)
        if not package:
            continue
        db.refresh(package)
        posts = crud.get_channel_posts(db, package_id)
        if posts:
            await update_package_posts(package, posts)
    db.close()
    await state.clear()
    db2 = SessionLocal()
    kwargs = _settings_kwargs(db2)
    db2.close()
    await message.answer(
        f"✅ Срок проверенного партнёра: {months} мес.",
        reply_markup=settings_menu_kb(**kwargs),
    )


@router.callback_query(F.data == "settings:verified_removal_days")
async def verified_removal_days_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    db.close()
    await state.set_state(BotSettings.enter_verified_removal_days)
    await callback.message.edit_text(
        "⏳ Через сколько дней удалять проверенных партнёров после истечения?\n\n"
        "Введите число (0 = сразу):",
        reply_markup=cancel_kb("menu:settings"),
    )
    await callback.answer()


@router.message(BotSettings.enter_verified_removal_days)
async def verified_removal_days_save(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    text = (message.text or "").strip()
    if not text.isdigit():
        await message.answer("❌ Введите число (0 = сразу):", reply_markup=cancel_kb("menu:settings"))
        db.close()
        return
    days = int(text)
    crud.set_setting(db, "verified_removal_days", str(days))
    db.commit()
    db.close()
    await state.clear()
    db2 = SessionLocal()
    kwargs = _settings_kwargs(db2)
    db2.close()
    await message.answer(
        f"✅ Дни удаления проверенных: {days}",
        reply_markup=settings_menu_kb(**kwargs),
    )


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
