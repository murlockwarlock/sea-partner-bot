"""Хендлеры управления партнёрами (с логированием и кнопками назад)."""

import re
from datetime import date, datetime

from aiogram import Router, F
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.keyboards.admin_kb import (
    locations_kb, packages_kb, partners_kb, confirm_kb,
    skip_kb, cancel_kb, main_menu_kb, partners_menu_kb
)
from bot.states import AddPartner, UpdateEndDate, MovePartner, DeletePartner
from bot.utils import (
    admin_only_cb, admin_only, get_admin_info, notify_log_chat,
    format_package_ref
)
from database.models import SessionLocal
from database import crud
from userbot.editor import update_package_posts

router = Router()

DATE_RE = re.compile(r"^(?:(\d{2})\.)?(\d{2})\.(\d{4})$")


def parse_date(text: str) -> date | None:
    m = DATE_RE.match(text.strip())
    if not m:
        return None
    day_str, month_str, year_str = m.groups()
    month, year = int(month_str), int(year_str)
    day = int(day_str) if day_str else 1
    if not (1 <= month <= 12):
        return None
    try:
        return date(year, month, day)
    except ValueError:
        return None


# ════════════════════════════════════════════════════════════
# ДОБАВИТЬ ПАРТНЁРА
# ════════════════════════════════════════════════════════════

@router.callback_query(F.data == "partner:add")
async def partner_add_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    locations = crud.get_locations(db)
    db.close()

    if not locations:
        await callback.answer("Сначала создайте локацию!", show_alert=True)
        return

    await state.set_state(AddPartner.choose_location)
    await callback.message.edit_text(
        "📍 Выберите локацию:",
        reply_markup=locations_kb(locations, "add_p_loc", back_cb="menu:partners", include_no_location=True)
    )
    await callback.answer()


@router.callback_query(AddPartner.choose_location, F.data.startswith("add_p_loc:"))
async def partner_add_location(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    packages = crud.get_packages_no_location(db) if loc_id == 0 else crud.get_packages(db, loc_id)
    db.close()

    if not packages:
        await callback.answer("В этой локации нет пакетов!", show_alert=True)
        return

    await state.update_data(location_id=loc_id)
    await state.set_state(AddPartner.choose_package)
    await callback.message.edit_text(
        "📦 Выберите пакет:",
        reply_markup=packages_kb(packages, "add_p_pkg", back_cb="back:add_p:location")
    )
    await callback.answer()


@router.callback_query(AddPartner.choose_package, F.data.startswith("add_p_pkg:"))
async def partner_add_package(callback: CallbackQuery, state: FSMContext):
    pkg_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    try:
        package = crud.get_package(db, pkg_id)
        if package and package.source_pg_id:
            await callback.answer(
                "Это PostgreSQL-пакет. Партнёры добавляются только синхронизацией с БД.",
                show_alert=True
            )
            return
    finally:
        db.close()
    await state.update_data(package_id=pkg_id)
    await state.set_state(AddPartner.enter_username)
    await callback.message.edit_text(
        "✏️ Введите <b>username</b> партнёра (например: <code>@username</code>) или имя, если username нет:",
        reply_markup=cancel_kb("back:add_p:package")
    )
    await callback.answer()


@router.message(AddPartner.enter_username)
async def partner_add_username(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    db.close()
    raw_name = message.text.strip()
    if raw_name.startswith("@"):
        await state.update_data(username=raw_name, display_name=None)
    else:
        await state.update_data(username=raw_name, display_name=raw_name)
    await state.set_state(AddPartner.enter_telegram_id)
    await message.answer(
        "🆔 Отправьте ID пользователя (число) ИЛИ нажмите Пропустить, если хотите резолвить по юзернейму:",
        reply_markup=skip_kb("back:add_partner:username")
    )


@router.callback_query(AddPartner.enter_telegram_id, F.data == "skip")
async def skip_partner_id(callback: CallbackQuery, state: FSMContext):
    await state.update_data(telegram_id=None)
    await state.set_state(AddPartner.enter_start_date)
    await callback.message.edit_text(
        "📅 Введите дату НАЧАЛА рекламы (формат <code>DD.MM.YYYY</code> или <code>MM.YYYY</code>, например <code>23.05.2026</code>):",
        reply_markup=cancel_kb("back:add_partner:id")
    )
    await callback.answer()


@router.callback_query(F.data.startswith("back:add_partner:"))
async def back_add_partner(callback: CallbackQuery, state: FSMContext):
    step = callback.data.split(":")[2]
    data = await state.get_data()
    
    if step == "username":
        await state.set_state(AddPartner.enter_username)
        await callback.message.edit_text(
            f"✏️ Введите <b>username</b> партнёра (например: <code>@username</code>) или имя, если username нет:\n\n<i>Текущий пакет: {data.get('pkg_name', '')}</i>",
            reply_markup=cancel_kb("back:add_p:package")
        )
    elif step == "id":
        await state.set_state(AddPartner.enter_telegram_id)
        await callback.message.edit_text(
            "🆔 Отправьте ID пользователя (число) ИЛИ нажмите Пропустить, если хотите резолвить по юзернейму:",
            reply_markup=skip_kb("back:add_partner:username")
        )
    elif step == "start":
        await state.set_state(AddPartner.enter_start_date)
        await callback.message.edit_text(
            "📅 Введите дату НАЧАЛА рекламы (формат <code>DD.MM.YYYY</code> или <code>MM.YYYY</code>, например <code>23.05.2026</code>):",
            reply_markup=cancel_kb("back:add_partner:id")
        )
    await callback.answer()


@router.message(AddPartner.enter_telegram_id)
async def partner_add_id(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    db.close()
    text = message.text.strip()
    if not text.isdigit():
        await message.answer("❌ ID — только цифры. Попробуйте снова:", reply_markup=skip_kb("back:add_partner:username"))
        return
    await state.update_data(telegram_id=int(text))
    await state.set_state(AddPartner.enter_start_date)
    await message.answer(
        "📅 Введите дату НАЧАЛА рекламы (формат <code>DD.MM.YYYY</code> или <code>MM.YYYY</code>, например <code>23.05.2026</code>):",
        reply_markup=cancel_kb("back:add_partner:id")
    )


@router.message(AddPartner.enter_start_date)
async def partner_add_start_date(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    db.close()
    d = parse_date(message.text)
    if not d:
        await message.answer("❌ Формат: <code>DD.MM.YYYY</code> или <code>MM.YYYY</code>. Попробуйте снова:", reply_markup=cancel_kb("back:add_partner:id"))
        return
    await state.update_data(start_date=d.isoformat())
    await state.set_state(AddPartner.enter_end_date)
    await message.answer(
        "📅 Дата <b>окончания</b> рекламы (<code>DD.MM.YYYY</code> или <code>MM.YYYY</code>):\nПример: <code>23.05.2027</code>",
        reply_markup=cancel_kb("back:add_partner:start")
    )


@router.message(AddPartner.enter_end_date)
async def partner_add_end_date(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    db.close()
    d = parse_date(message.text)
    if not d:
        await message.answer("❌ Формат: <code>DD.MM.YYYY</code> или <code>MM.YYYY</code>. Попробуйте снова:", reply_markup=cancel_kb("back:add_partner:start"))
        return
    await state.update_data(end_date=d.isoformat())
    await state.set_state(AddPartner.enter_position)
    await message.answer(
        "↕️ Позиция в списке (0 = первый, пропустите = в конец):",
        reply_markup=skip_kb("back:add_partner:start")
    )


@router.callback_query(AddPartner.enter_position, F.data == "skip")
async def partner_add_position_skip(callback: CallbackQuery, state: FSMContext):
    await state.update_data(position=None)
    await _save_partner(callback.message, state, callback.from_user)
    await callback.answer()


@router.message(AddPartner.enter_position)
async def partner_add_position(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    db.close()
    if not message.text.strip().isdigit():
        await message.answer("❌ Введите число:", reply_markup=skip_kb("back:add_partner:start"))
        return
    await state.update_data(position=int(message.text.strip()))
    await _save_partner(message, state, message.from_user)


async def _save_partner(message: Message, state: FSMContext, user):
    admin_id, admin_username = get_admin_info(user)
    data = await state.get_data()
    db = SessionLocal()
    try:
        start = date.fromisoformat(data["start_date"])
        end = date.fromisoformat(data["end_date"])
        partner = crud.create_partner(
            db, package_id=data["package_id"],
            username=data["username"], telegram_id=data.get("telegram_id"),
            display_name=data.get("display_name"),
            start_date=start, end_date=end,
            admin_id=admin_id, admin_username=admin_username,
        )
        if data.get("position") is not None:
            crud.move_partner(db, partner.id, data["position"],
                              admin_id=admin_id, admin_username=admin_username)
        package = crud.get_package(db, data["package_id"])
        db.commit()
        await notify_log_chat(
            message.bot,
            f"➕ [Админ {admin_username or admin_id}] добавил партнера {partner.username}\n"
            f"Пакет: {format_package_ref(package)}"
        )
        db.refresh(package)
        channel_posts = crud.get_channel_posts(db, package.id)

        await state.clear()
        await message.answer(
            f"✅ Партнёр <b>{data['username']}</b> добавлен!\n"
            f"Начало: {start.strftime('%m.%Y')} | Окончание: {end.strftime('%m.%Y')}",
            reply_markup=partners_menu_kb()
        )
        if channel_posts:
            await update_package_posts(package, channel_posts)
    except Exception as e:
        db.rollback()
        await message.answer(f"❌ Ошибка: {e}", reply_markup=partners_menu_kb())
    finally:
        db.close()


# ════════════════════════════════════════════════════════════
# СПИСОК ПАРТНЁРОВ
# ════════════════════════════════════════════════════════════

@router.callback_query(F.data == "partner:list")
async def partner_list_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    locations = crud.get_locations(db)
    db.close()

    await state.set_state(AddPartner.choose_location)
    await callback.message.edit_text(
        "📍 Выберите локацию:",
        reply_markup=locations_kb(locations, "list_p_loc", back_cb="menu:partners", include_no_location=True)
    )
    await callback.answer()


@router.callback_query(AddPartner.choose_location, F.data.startswith("list_p_loc:"))
async def partner_list_location(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    packages = crud.get_packages_no_location(db) if loc_id == 0 else crud.get_packages(db, loc_id)
    db.close()
    await state.update_data(location_id=loc_id)
    await state.set_state(AddPartner.choose_package)
    await callback.message.edit_text(
        "📦 Выберите пакет:",
        reply_markup=packages_kb(packages, "list_p_pkg", back_cb="back:list_p:location")
    )
    await callback.answer()


@router.callback_query(AddPartner.choose_package, F.data.startswith("list_p_pkg:"))
async def partner_list_package(callback: CallbackQuery, state: FSMContext):
    pkg_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    try:
        package = crud.get_package(db, pkg_id)
        partners = crud.get_partners(db, pkg_id)
    finally:
        db.close()

    today = date.today()
    lines = [f"📦 <b>{package.name}</b> — {len(partners)} партнёров\n"]
    for i, p in enumerate(partners, 1):
        status = "✅" if p.is_active else "❌"
        days_left = (p.end_date - today).days
        exp = f"(ост. {days_left}д)" if p.is_active and days_left >= 0 else "(истёк)"
        lines.append(
            f"{i}. {status} <b>{p.username}</b>\n"
            f"   ID: {p.telegram_id or '—'} | с {p.start_date.strftime('%d.%m.%Y')}"
            f" | до {p.end_date.strftime('%d.%m.%Y')} {exp}"
        )

    await state.update_data(package_id=pkg_id)
    text = "\n".join(lines)
    if len(text) > 4096:
        text = text[:4090] + "\n..."
    await callback.message.edit_text(text, reply_markup=cancel_kb("back:list_p:package"))
    await callback.answer()


# ════════════════════════════════════════════════════════════
# ОБНОВИТЬ ДАТУ ОКОНЧАНИЯ
# ════════════════════════════════════════════════════════════

@router.callback_query(F.data == "partner:update_date")
async def update_date_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    locations = crud.get_locations(db)
    db.close()
    await state.set_state(UpdateEndDate.choose_location)
    await callback.message.edit_text(
        "📍 Выберите локацию:",
        reply_markup=locations_kb(locations, "upd_loc", back_cb="menu:partners", include_no_location=True)
    )
    await callback.answer()


@router.callback_query(UpdateEndDate.choose_location, F.data.startswith("upd_loc:"))
async def update_date_location(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    packages = crud.get_packages_no_location(db) if loc_id == 0 else crud.get_packages(db, loc_id)
    db.close()
    await state.update_data(location_id=loc_id)
    await state.set_state(UpdateEndDate.choose_package)
    await callback.message.edit_text(
        "📦 Выберите пакет:",
        reply_markup=packages_kb(packages, "upd_pkg", back_cb="back:upd:location")
    )
    await callback.answer()


@router.callback_query(UpdateEndDate.choose_package, F.data.startswith("upd_pkg:"))
async def update_date_package(callback: CallbackQuery, state: FSMContext):
    pkg_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    partners = crud.get_partners(db, pkg_id)
    db.close()
    await state.update_data(package_id=pkg_id)
    await state.set_state(UpdateEndDate.choose_partner)
    await callback.message.edit_text(
        "👤 Выберите партнёра:",
        reply_markup=partners_kb(partners, "upd_prtn", show_status=True, back_cb="back:upd:package")
    )
    await callback.answer()


@router.callback_query(UpdateEndDate.choose_partner, F.data.startswith("upd_prtn:"))
async def update_date_partner(callback: CallbackQuery, state: FSMContext):
    partner_id = int(callback.data.split(":")[1])
    await state.update_data(partner_id=partner_id)
    await state.set_state(UpdateEndDate.enter_new_date)
    await callback.message.edit_text(
        "📅 Новая дата окончания (<code>MM.YYYY</code>):",
        reply_markup=cancel_kb("back:upd:partner")
    )
    await callback.answer()


@router.message(UpdateEndDate.enter_new_date)
async def update_date_save(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    db.close()
    d = parse_date(message.text)
    if not d:
        await message.answer("❌ Формат: <code>MM.YYYY</code>:", reply_markup=cancel_kb("back:upd:partner"))
        return

    admin_id, admin_username = get_admin_info(message.from_user)
    data = await state.get_data()
    db = SessionLocal()
    try:
        partner = crud.update_partner_end_date(
            db, data["partner_id"], d,
            admin_id=admin_id, admin_username=admin_username
        )
        package = crud.get_package(db, data["package_id"])
        db.commit()
        await notify_log_chat(
            message.bot,
            f"📅 [Админ {admin_username or admin_id}] изменил дату окончания партнера {partner.username} на {d.strftime('%m.%Y')}\n"
            f"Пакет: {format_package_ref(package)}"
        )
        db.refresh(package)
        channel_posts = crud.get_channel_posts(db, package.id)

        await state.clear()
        await message.answer(
            f"✅ Дата окончания <b>{partner.username}</b> → <b>{d.strftime('%m.%Y')}</b>",
            reply_markup=partners_menu_kb()
        )
        if channel_posts:
            await update_package_posts(package, channel_posts)
    except Exception as e:
        db.rollback()
        await message.answer(f"❌ Ошибка: {e}", reply_markup=partners_menu_kb())
    finally:
        db.close()


# ════════════════════════════════════════════════════════════
# ПЕРЕМЕСТИТЬ ПАРТНЁРА
# ════════════════════════════════════════════════════════════

@router.callback_query(F.data == "partner:move")
async def move_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    locations = crud.get_locations(db)
    db.close()
    await state.set_state(MovePartner.choose_location)
    await callback.message.edit_text(
        "📍 Выберите локацию:",
        reply_markup=locations_kb(locations, "mv_loc", back_cb="menu:partners", include_no_location=True)
    )
    await callback.answer()


@router.callback_query(MovePartner.choose_location, F.data.startswith("mv_loc:"))
async def move_location(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    packages = crud.get_packages_no_location(db) if loc_id == 0 else crud.get_packages(db, loc_id)
    db.close()
    await state.update_data(location_id=loc_id)
    await state.set_state(MovePartner.choose_package)
    await callback.message.edit_text(
        "📦 Выберите пакет:",
        reply_markup=packages_kb(packages, "mv_pkg", back_cb="back:mv_p:location")
    )
    await callback.answer()


@router.callback_query(MovePartner.choose_package, F.data.startswith("mv_pkg:"))
async def move_package(callback: CallbackQuery, state: FSMContext):
    pkg_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    partners = crud.get_partners(db, pkg_id)
    db.close()
    await state.update_data(package_id=pkg_id)
    await state.set_state(MovePartner.choose_partner)
    await callback.message.edit_text(
        "👤 Выберите партнёра:",
        reply_markup=partners_kb(partners, "mv_prtn", back_cb="back:mv_p:package")
    )
    await callback.answer()


@router.callback_query(MovePartner.choose_partner, F.data.startswith("mv_prtn:"))
async def move_partner_choose(callback: CallbackQuery, state: FSMContext):
    partner_id = int(callback.data.split(":")[1])
    await state.update_data(partner_id=partner_id)
    await state.set_state(MovePartner.enter_position)
    await callback.message.edit_text(
        "↕️ Введите новую позицию (0 = первый):",
        reply_markup=cancel_kb("back:mv_p:partner")
    )
    await callback.answer()


@router.message(MovePartner.enter_position)
async def move_partner_save(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    db.close()
    if not message.text.strip().isdigit():
        await message.answer("❌ Введите число:", reply_markup=cancel_kb("back:mv_p:partner"))
        return

    admin_id, admin_username = get_admin_info(message.from_user)
    data = await state.get_data()
    db = SessionLocal()
    try:
        partner = crud.get_partner(db, data["partner_id"])
        p_username = partner.username
        crud.move_partner(db, data["partner_id"], int(message.text.strip()),
                                    admin_id=admin_id, admin_username=admin_username)
        package = crud.get_package(db, data["package_id"])
        db.commit()
        await notify_log_chat(
            message.bot,
            f"↕️ [Админ {admin_username or admin_id}] переместил партнера {p_username} на позицию {message.text.strip()}\n"
            f"Пакет: {format_package_ref(package)}"
        )
        db.refresh(package)
        channel_posts = crud.get_channel_posts(db, package.id)

        await state.clear()
        await message.answer(
            f"✅ <b>{p_username}</b> перемещён на позицию <b>{message.text.strip()}</b>",
            reply_markup=partners_menu_kb()
        )
        if channel_posts:
            await update_package_posts(package, channel_posts)
    except Exception as e:
        db.rollback()
        await message.answer(f"❌ Ошибка: {e}", reply_markup=partners_menu_kb())
    finally:
        db.close()


# ════════════════════════════════════════════════════════════
# УДАЛИТЬ ПАРТНЁРА
# ════════════════════════════════════════════════════════════

@router.callback_query(F.data == "partner:delete")
async def delete_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    locations = crud.get_locations(db)
    db.close()
    await state.set_state(DeletePartner.choose_location)
    await callback.message.edit_text(
        "📍 Выберите локацию:",
        reply_markup=locations_kb(locations, "del_loc", back_cb="menu:partners", include_no_location=True)
    )
    await callback.answer()


@router.callback_query(DeletePartner.choose_location, F.data.startswith("del_loc:"))
async def delete_location(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    packages = crud.get_packages_no_location(db) if loc_id == 0 else crud.get_packages(db, loc_id)
    db.close()
    await state.update_data(location_id=loc_id)
    await state.set_state(DeletePartner.choose_package)
    await callback.message.edit_text(
        "📦 Выберите пакет:",
        reply_markup=packages_kb(packages, "del_pkg", back_cb="back:del_p:location")
    )
    await callback.answer()


@router.callback_query(DeletePartner.choose_package, F.data.startswith("del_pkg:"))
async def delete_package_cb(callback: CallbackQuery, state: FSMContext):
    pkg_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    partners = crud.get_partners(db, pkg_id)
    db.close()
    await state.update_data(package_id=pkg_id)
    await state.set_state(DeletePartner.choose_partner)
    await callback.message.edit_text(
        "👤 Выберите партнёра для удаления:",
        reply_markup=partners_kb(partners, "del_prtn", show_status=True, back_cb="back:del_p:package")
    )
    await callback.answer()


@router.callback_query(DeletePartner.choose_partner, F.data.startswith("del_prtn:"))
async def delete_partner_confirm(callback: CallbackQuery, state: FSMContext):
    partner_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    partner = crud.get_partner(db, partner_id)
    name = partner.username if partner else "—"
    db.close()
    await state.update_data(partner_id=partner_id, partner_name=name)
    await state.set_state(DeletePartner.confirm)
    await callback.message.edit_text(
        f"⚠️ Удалить <b>{name}</b>?",
        reply_markup=confirm_kb(f"del_confirm:{partner_id}", "back:del_p:partner")
    )
    await callback.answer()


@router.callback_query(DeletePartner.confirm, F.data.startswith("del_confirm:"))
async def delete_partner_do(callback: CallbackQuery, state: FSMContext):
    partner_id = int(callback.data.split(":")[1])
    admin_id, admin_username = get_admin_info(callback.from_user)
    data = await state.get_data()
    db = SessionLocal()
    try:
        partner = crud.get_partner(db, partner_id)
        p_username = partner.username
        package = crud.get_package(db, data["package_id"])
        crud.delete_partner(db, partner_id, admin_id=admin_id, admin_username=admin_username)
        db.commit()
        await notify_log_chat(
            callback.bot,
            f"🗑 [Админ {admin_username or admin_id}] удалил партнера {p_username}\n"
            f"Пакет: {format_package_ref(package)}"
        )
        db.refresh(package)
        channel_posts = crud.get_channel_posts(db, package.id)

        await state.clear()
        await callback.message.edit_text(
            f"✅ Партнёр <b>{data.get('partner_name', '')}</b> удалён.",
            reply_markup=partners_menu_kb()
        )
        if channel_posts:
            await update_package_posts(package, channel_posts)
    except Exception as e:
        db.rollback()
        await callback.message.edit_text(f"❌ Ошибка: {e}", reply_markup=partners_menu_kb())
    finally:
        db.close()
    await callback.answer()


# ════════════════════════════════════════════════════════════
# КНОПКИ НАЗАД
# ════════════════════════════════════════════════════════════

async def _show_location_picker(callback, state, prefix: str, fsm_state, back_cb: str):
    db = SessionLocal()
    locations = crud.get_locations(db)
    db.close()
    await state.set_state(fsm_state)
    await callback.message.edit_text(
        "📍 Выберите локацию:",
        reply_markup=locations_kb(locations, prefix, back_cb=back_cb, include_no_location=True)
    )
    await callback.answer()


async def _show_package_picker(callback, state, prefix: str, fsm_state, back_cb: str):
    data = await state.get_data()
    loc_id = data.get("location_id", 0)
    db = SessionLocal()
    packages = crud.get_packages_no_location(db) if loc_id == 0 else crud.get_packages(db, loc_id)
    db.close()
    await state.set_state(fsm_state)
    await callback.message.edit_text(
        "📦 Выберите пакет:",
        reply_markup=packages_kb(packages, prefix, back_cb=back_cb)
    )
    await callback.answer()


async def _show_partner_picker(callback, state, prefix: str, fsm_state, back_cb: str, show_status=False):
    data = await state.get_data()
    pkg_id = data.get("package_id")
    db = SessionLocal()
    partners = crud.get_partners(db, pkg_id) if pkg_id else []
    db.close()
    await state.set_state(fsm_state)
    await callback.message.edit_text(
        "👤 Выберите партнёра:",
        reply_markup=partners_kb(partners, prefix, back_cb=back_cb, show_status=show_status)
    )
    await callback.answer()


# -- add partner back
@router.callback_query(F.data == "back:add_p:location")
async def back_add_p_location(callback: CallbackQuery, state: FSMContext):
    await _show_location_picker(callback, state, "add_p_loc", AddPartner.choose_location, "menu:partners")


@router.callback_query(F.data == "back:add_p:package")
async def back_add_p_package(callback: CallbackQuery, state: FSMContext):
    await _show_package_picker(callback, state, "add_p_pkg", AddPartner.choose_package, "back:add_p:location")


# -- list partners back
@router.callback_query(F.data == "back:list_p:location")
async def back_list_p_location(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await _show_location_picker(callback, state, "list_p_loc", AddPartner.choose_location, "menu:partners")


@router.callback_query(F.data == "back:list_p:package")
async def back_list_p_package(callback: CallbackQuery, state: FSMContext):
    await _show_package_picker(callback, state, "list_p_pkg", AddPartner.choose_package, "back:list_p:location")


# -- update date back
@router.callback_query(F.data == "back:upd:location")
async def back_upd_location(callback: CallbackQuery, state: FSMContext):
    await _show_location_picker(callback, state, "upd_loc", UpdateEndDate.choose_location, "menu:partners")


@router.callback_query(F.data == "back:upd:package")
async def back_upd_package(callback: CallbackQuery, state: FSMContext):
    await _show_package_picker(callback, state, "upd_pkg", UpdateEndDate.choose_package, "back:upd:location")


@router.callback_query(F.data == "back:upd:partner")
async def back_upd_partner(callback: CallbackQuery, state: FSMContext):
    await _show_partner_picker(callback, state, "upd_prtn", UpdateEndDate.choose_partner,
                               "back:upd:package", show_status=True)


# -- move partner back
@router.callback_query(F.data == "back:mv_p:location")
async def back_mv_p_location(callback: CallbackQuery, state: FSMContext):
    await _show_location_picker(callback, state, "mv_loc", MovePartner.choose_location, "menu:partners")


@router.callback_query(F.data == "back:mv_p:package")
async def back_mv_p_package(callback: CallbackQuery, state: FSMContext):
    await _show_package_picker(callback, state, "mv_pkg", MovePartner.choose_package, "back:mv_p:location")


@router.callback_query(F.data == "back:mv_p:partner")
async def back_mv_p_partner(callback: CallbackQuery, state: FSMContext):
    await _show_partner_picker(callback, state, "mv_prtn", MovePartner.choose_partner, "back:mv_p:package")


# -- delete partner back
@router.callback_query(F.data == "back:del_p:location")
async def back_del_p_location(callback: CallbackQuery, state: FSMContext):
    await _show_location_picker(callback, state, "del_loc", DeletePartner.choose_location, "menu:partners")


@router.callback_query(F.data == "back:del_p:package")
async def back_del_p_package(callback: CallbackQuery, state: FSMContext):
    await _show_package_picker(callback, state, "del_pkg", DeletePartner.choose_package, "back:del_p:location")


@router.callback_query(F.data == "back:del_p:partner")
async def back_del_p_partner(callback: CallbackQuery, state: FSMContext):
    await _show_partner_picker(callback, state, "del_prtn", DeletePartner.choose_partner,
                               "back:del_p:package", show_status=True)
