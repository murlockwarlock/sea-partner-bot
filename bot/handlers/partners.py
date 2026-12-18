"""Хендлеры управления партнёрами (с логированием и кнопками назад)."""

import re
import logging
import asyncio
from datetime import date, datetime

from aiogram import Router, F
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.keyboards.admin_kb import (
    locations_kb, packages_kb, partners_kb, confirm_kb,
    skip_kb, cancel_kb, main_menu_kb, partners_menu_kb,
    hidden_partners_kb,
)
from bot.states import (
    AddPartner, UpdateStartDate, MovePartner, DeletePartner, PartnerAppearance,
    ToggleHiddenPartner,
)
from bot.utils import (
    admin_only_cb, admin_only, get_admin_info, notify_log_chat,
    format_package_ref, format_post_ref
)
from database.models import SessionLocal
from database import crud
from userbot.editor import update_package_posts, validate_html_custom_emojis
from userbot.custom_emoji import format_invalid_custom_emojis_html

router = Router()
logger = logging.getLogger(__name__)

DATE_RE = re.compile(r"^(?:(\d{2})\.)?(\d{2})\.(\d{4})$")
CUSTOM_EMOJI_RE = re.compile(
    r'<tg-emoji\s+emoji-id="(\d+)">(.*?)</tg-emoji>', re.DOTALL
)


def _packages_with_partners(db, packages):
    return [package for package in packages if crud.get_partners(db, package.id)]


def _appearance_candidates(db, query: str, location_id: int | None = None):
    partners = (
        db.query(crud.Partner)
        .filter(crud.Partner.is_source_present == True)
        .all()
    )
    if location_id is not None:
        packages = (
            crud.get_packages_no_location(db)
            if location_id == 0 else crud.get_packages(db, location_id)
        )
        package_ids = {package.id for package in packages}
        partners = [p for p in partners if p.package_id in package_ids]

    value = query.strip()
    if value.isdigit():
        lookup_id = int(value)
        return [
            p for p in partners
            if p.telegram_id == lookup_id or p.id == lookup_id
        ]

    username = value.lower().lstrip("@")
    if not username:
        return []
    return [
        p for p in partners
        if (p.username or "").lower().lstrip("@") == username
    ]


async def _ask_appearance_target(target, state: FSMContext, back_cb: str):
    await state.set_state(PartnerAppearance.choose_partner)
    await target(
        "🎨 <b>Оформление партнёра</b>\n\n"
        "Отправьте Telegram ID, внутренний ID или <code>@username</code> партнёра:",
        reply_markup=cancel_kb(back_cb),
    )


def _package_context(package, posts=None) -> str:
    if not package:
        return "📦 <b>Пакет:</b> не найден"
    lines = [f"📦 <b>Пакет:</b> {format_package_ref(package)}"]
    source = f"PostgreSQL ID {package.source_pg_id}" if package.source_pg_id else "локальный пакет"
    lines.append(f"🗄 <b>Источник:</b> {source}")
    if posts is not None:
        if posts:
            lines.append("📌 <b>Привязанные посты:</b>")
            for post in posts[:5]:
                media_mark = " 🖼" if post.has_media else ""
                lines.append(f"• {format_post_ref(post.channel_id, post.message_id)}{media_mark}")
            if len(posts) > 5:
                lines.append(f"• ... ещё {len(posts) - 5}")
        else:
            lines.append("📌 <b>Привязанные посты:</b> нет")
    return "\n".join(lines)


def _partner_context(partner, package=None) -> str:
    lines = []
    if package:
        lines.append(f"📦 <b>Пакет:</b> {format_package_ref(package)}")
    if not partner:
        lines.append("👤 <b>Партнёр:</b> не найден")
        return "\n".join(lines)
    lines.append(f"👤 <b>Партнёр:</b> {partner.username}")
    lines.append(f"🆔 <b>ID:</b> <code>{partner.telegram_id or '—'}</code>")
    lines.append(
        f"📅 <b>Срок:</b> {partner.start_date.strftime('%d.%m.%Y')} → {partner.end_date.strftime('%d.%m.%Y')}"
    )
    return "\n".join(lines)


def _location_partner_rows(db, location_id: int):
    packages = crud.get_packages_no_location(db) if location_id == 0 else crud.get_packages(db, location_id)
    rows = []
    for package in packages:
        for partner in crud.get_partners(db, package.id):
            rows.append(partner)
    return sorted(
        rows,
        key=lambda partner: (not partner.is_long_term, partner.position, partner.id),
    )


def _move_partner_in_location(db, partner_id: int, location_id: int, new_position: int,
                              admin_id=None, admin_username=None):
    partner = crud.get_partner(db, partner_id)
    if not partner:
        return None
    old_pos = partner.position
    partners = [
        p for p in _location_partner_rows(db, location_id)
        if p.id != partner_id and p.is_long_term == partner.is_long_term
    ]
    new_position = max(0, min(new_position, len(partners)))
    partners.insert(new_position, partner)
    for pos, item in enumerate(partners):
        item.position = pos
    crud.log(
        db, admin_id=admin_id, admin_username=admin_username,
        entity_type="partner", entity_id=partner.id, entity_name=partner.username,
        action="move", old_value={"position": old_pos}, new_value={"position": new_position},
        package_id=partner.package_id
    )
    return partner


async def _bg_update_move_posts(
    bot,
    chat_id: int,
    status_message_id: int,
    post_keys: list[tuple[int, int]],
    p_username: str,
    new_position_label: int,
    location_id
):
    db = SessionLocal()
    updated, failed = 0, 0
    try:
        for pkg_id, cp_id in post_keys:
            pkg = crud.get_package(db, pkg_id)
            cp = db.query(crud.ChannelPost).filter(crud.ChannelPost.id == cp_id).first()
            if not pkg or not cp:
                continue

            ok, fail = await update_package_posts(pkg, [cp])
            updated += ok
            failed += fail
            await asyncio.sleep(0.2)

        update_status = f"\n\n🔄 Посты обновлены: <b>{updated}</b>"
        if failed:
            update_status += f", ошибок: <b>{failed}</b>"

        await bot.edit_message_text(
            chat_id=chat_id,
            message_id=status_message_id,
            text=f"✅ <b>{p_username}</b> перемещён на позицию <b>{new_position_label}</b>"
                 f"{update_status}",
            reply_markup=cancel_kb(f"loc_open:{location_id}" if location_id is not None else "menu:main")
        )
    except Exception as e:
        logger.error(f"Error in background post update: {e}", exc_info=True)
        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=status_message_id,
                text=f"✅ <b>{p_username}</b> перемещён на позицию <b>{new_position_label}</b>\n\n"
                     f"❌ Ошибка фонового обновления постов: {e}",
                reply_markup=cancel_kb(f"loc_open:{location_id}" if location_id is not None else "menu:main")
            )
        except Exception as edit_err:
            logger.error(f"Failed to edit status message with background task error: {edit_err}", exc_info=True)
    finally:
        db.close()


def _position_index(text: str) -> int | None:
    """Convert a user-facing 1-based position to the internal 0-based index."""
    if not text.strip().isdigit():
        return None
    position = int(text.strip())
    return position - 1 if position >= 1 else None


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
        await callback.answer("Сначала создайте пост!", show_alert=True)
        return

    await state.set_state(AddPartner.choose_location)
    await callback.message.edit_text(
        "📍 Выберите пост:",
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
        await callback.answer("В этом посту нет пакетов!", show_alert=True)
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
        posts = crud.get_channel_posts(db, pkg_id)
        context = _package_context(package, posts)
        if package and package.source_pg_id:
            await callback.answer(
                "Это PostgreSQL-пакет. Партнёры добавляются только синхронизацией с БД.",
                show_alert=True
            )
            return
    finally:
        db.close()
    await state.update_data(package_id=pkg_id, package_context=context)
    await state.set_state(AddPartner.enter_username)
    await callback.message.edit_text(
        f"➕ <b>Добавление партнёра</b>\n\n{context}\n\n"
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
    data = await state.get_data()
    await state.set_state(AddPartner.enter_telegram_id)
    await message.answer(
        f"➕ <b>Добавление партнёра</b>\n\n{data.get('package_context', '')}\n\n"
        f"👤 <b>Партнёр:</b> {raw_name}\n\n"
        "🆔 Отправьте ID пользователя (число) ИЛИ нажмите Пропустить, если хотите резолвить по юзернейму:",
        reply_markup=skip_kb("back:add_partner:username")
    )


@router.callback_query(AddPartner.enter_telegram_id, F.data == "skip")
async def skip_partner_id(callback: CallbackQuery, state: FSMContext):
    await state.update_data(telegram_id=None)
    data = await state.get_data()
    await state.set_state(AddPartner.enter_start_date)
    await callback.message.edit_text(
        f"➕ <b>Добавление партнёра</b>\n\n{data.get('package_context', '')}\n\n"
        f"👤 <b>Партнёр:</b> {data.get('username', '—')}\n\n"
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
            f"➕ <b>Добавление партнёра</b>\n\n{data.get('package_context', '')}\n\n"
            "✏️ Введите <b>username</b> партнёра (например: <code>@username</code>) или имя, если username нет:",
            reply_markup=cancel_kb("back:add_p:package")
        )
    elif step == "id":
        await state.set_state(AddPartner.enter_telegram_id)
        await callback.message.edit_text(
            f"➕ <b>Добавление партнёра</b>\n\n{data.get('package_context', '')}\n\n"
            f"👤 <b>Партнёр:</b> {data.get('username', '—')}\n\n"
            "🆔 Отправьте ID пользователя (число) ИЛИ нажмите Пропустить, если хотите резолвить по юзернейму:",
            reply_markup=skip_kb("back:add_partner:username")
        )
    elif step == "start":
        await state.set_state(AddPartner.enter_start_date)
        await callback.message.edit_text(
            f"➕ <b>Добавление партнёра</b>\n\n{data.get('package_context', '')}\n\n"
            f"👤 <b>Партнёр:</b> {data.get('username', '—')}\n\n"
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
    data = await state.get_data()
    await state.set_state(AddPartner.enter_start_date)
    await message.answer(
        f"➕ <b>Добавление партнёра</b>\n\n{data.get('package_context', '')}\n\n"
        f"👤 <b>Партнёр:</b> {data.get('username', '—')}\n"
        f"🆔 <b>ID:</b> <code>{data.get('telegram_id') or '—'}</code>\n\n"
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
    data = await state.get_data()
    await state.set_state(AddPartner.enter_end_date)
    await message.answer(
        f"➕ <b>Добавление партнёра</b>\n\n{data.get('package_context', '')}\n\n"
        f"👤 <b>Партнёр:</b> {data.get('username', '—')}\n"
        f"📅 <b>Начало:</b> {d.strftime('%d.%m.%Y')}\n\n"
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
    data = await state.get_data()
    await state.set_state(AddPartner.enter_position)
    await message.answer(
        f"➕ <b>Добавление партнёра</b>\n\n{data.get('package_context', '')}\n\n"
        f"👤 <b>Партнёр:</b> {data.get('username', '—')}\n"
        f"📅 <b>Срок:</b> {date.fromisoformat(data['start_date']).strftime('%d.%m.%Y')} → {d.strftime('%d.%m.%Y')}\n\n"
        "↕️ Позиция в списке (1 = первый, пропустите = в конец):",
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
    position = _position_index(message.text)
    if position is None:
        await message.answer("❌ Введите номер позиции, начиная с 1:", reply_markup=skip_kb("back:add_partner:start"))
        return
    await state.update_data(position=position)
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
        location = crud.get_location(db, data["location_id"]) if data.get("location_id") else None
        db.commit()
        await notify_log_chat(
            message.bot,
            f"➕ [Админ {admin_username or admin_id}] добавил партнера {partner.username}\n"
            f"Пакет: {format_package_ref(package, location)}"
        )
        db.refresh(package)
        channel_posts = crud.get_channel_posts(db, package.id)

        await state.clear()
        await message.answer(
            f"✅ Партнёр <b>{data['username']}</b> добавлен!\n"
            f"Начало: {partner.start_date.strftime('%m.%Y')} | Окончание: {end.strftime('%m.%Y')}",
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
# ОФОРМЛЕНИЕ ПАРТНЁРА
# ════════════════════════════════════════════════════════════

def _appearance_menu(partner, root_back_cb: str) -> InlineKeyboardMarkup:
    root_label = (
        "⬅️ К партнёрам поста"
        if root_back_cb.startswith("card_partners:")
        else "⬅️ В управление партнёрами"
    )
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text=f"💎 Premium emoji: {'задан' if partner.premium_emoji else 'нет'}",
            callback_data="app:set_emoji",
        )],
        [InlineKeyboardButton(
            text="🗑 Убрать premium emoji", callback_data="app:clear_emoji",
        )],
        [InlineKeyboardButton(
            text=f"🔠 Жирное имя: {'да' if partner.is_bold else 'нет'}",
            callback_data="app:toggle_bold",
        )],
        [InlineKeyboardButton(
            text=f"📝 Текст: {'задан' if partner.custom_text else 'нет'}",
            callback_data="app:set_text",
        )],
        [InlineKeyboardButton(
            text="✏️ Задать username вручную",
            callback_data="app:set_username",
        )],
        [InlineKeyboardButton(
            text="🗑 Убрать текст", callback_data="app:clear_text",
        )],
        [InlineKeyboardButton(
            text="⬅️ К выбору партнёра", callback_data="back:app:partner",
        )],
        [InlineKeyboardButton(
            text=root_label, callback_data=root_back_cb,
        )],
    ])


async def _show_appearance_menu(message: Message, state: FSMContext):
    data = await state.get_data()
    db = SessionLocal()
    try:
        partner = crud.get_partner(db, data["partner_id"])
        if not partner:
            await message.edit_text("❌ Партнёр не найден.", reply_markup=partners_menu_kb())
            return
        text_value = partner.custom_text or "нет"
        await state.set_state(PartnerAppearance.menu)
        await message.edit_text(
            f"🎨 <b>Оформление партнёра</b>\n\n"
            f"👤 {partner.username}\n"
            f"💎 Premium emoji: {'задан' if partner.premium_emoji else 'нет'}\n"
            f"🔠 Жирное имя: {'да' if partner.is_bold else 'нет'}\n"
            f"📝 Текст: {text_value}\n"
            f"✏️ Username вручную: {'да' if partner.manual_username else 'нет'}",
            reply_markup=_appearance_menu(
                partner, data.get("appearance_root_cb", "menu:partners")
            ),
        )
    finally:
        db.close()


async def _update_appearance_posts(db, package_id: int):
    package = crud.get_package(db, package_id)
    db.refresh(package)
    posts = crud.get_channel_posts(db, package_id)
    if posts:
        await update_package_posts(package, posts)


@router.callback_query(F.data == "partner:appearance")
async def partner_appearance_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    db.close()
    await state.update_data(
        appearance_root_cb="menu:partners",
        appearance_location_id=None,
        package_id=None,
    )
    await _ask_appearance_target(
        callback.message.edit_text, state, "menu:partners"
    )
    await callback.answer()


@router.callback_query(PartnerAppearance.choose_location, F.data.startswith("app_loc:"))
async def partner_appearance_location(callback: CallbackQuery, state: FSMContext):
    location_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    packages = (
        crud.get_packages_no_location(db)
        if location_id == 0 else crud.get_packages(db, location_id)
    )
    packages = _packages_with_partners(db, packages)
    db.close()
    if not packages:
        await callback.answer("В этом посте нет партнёров.", show_alert=True)
        return
    await state.update_data(location_id=location_id)
    await state.set_state(PartnerAppearance.choose_package)
    await callback.message.edit_text(
        "📦 Выберите пакет:",
        reply_markup=packages_kb(packages, "app_pkg", back_cb="back:app:location"),
    )
    await callback.answer()


@router.callback_query(PartnerAppearance.choose_package, F.data.startswith("app_pkg:"))
async def partner_appearance_package(callback: CallbackQuery, state: FSMContext):
    package_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    partners = crud.get_partners(db, package_id)
    db.close()
    if not partners:
        await callback.answer("В этом пакете нет партнёров.", show_alert=True)
        return
    await state.update_data(package_id=package_id)
    await state.set_state(PartnerAppearance.choose_partner)
    await callback.message.edit_text(
        "👤 Выберите партнёра или отправьте его ID / @username:",
        reply_markup=partners_kb(
            partners, "app_prtn", show_status=True, back_cb="back:app:package"
        ),
    )
    await callback.answer()


@router.message(PartnerAppearance.choose_partner)
async def partner_appearance_find_by_id(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    text = (message.text or "").strip()
    data = await state.get_data()
    try:
        candidates = _appearance_candidates(
            db, text, data.get("appearance_location_id")
        )
        if not candidates:
            await message.answer(
                "❌ Партнёр с таким ID или username не найден.",
                reply_markup=cancel_kb("back:app:partner"),
            )
            return
        if len(candidates) > 1:
            buttons = []
            for partner in candidates:
                package = crud.get_package(db, partner.package_id)
                package_name = package.name if package else f"ID {partner.package_id}"
                buttons.append([InlineKeyboardButton(
                    text=f"{partner.username} — {package_name}",
                    callback_data=f"app_prtn:{partner.id}",
                )])
            buttons.append([InlineKeyboardButton(
                text="⬅️ Назад", callback_data="back:app:partner"
            )])
            await message.answer(
                "Найдено несколько записей. Выберите нужную:",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
            )
            return
        partner = candidates[0]
        await state.update_data(
            partner_id=partner.id,
            package_id=partner.package_id,
        )
    finally:
        db.close()
    response = await message.answer("✅ Партнёр найден.")
    await _show_appearance_menu(response, state)


@router.callback_query(PartnerAppearance.choose_partner, F.data.startswith("app_prtn:"))
async def partner_appearance_partner(callback: CallbackQuery, state: FSMContext):
    partner_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    try:
        partner = crud.get_partner(db, partner_id)
        if not partner:
            await callback.answer("Партнёр не найден.", show_alert=True)
            return
        await state.update_data(
            partner_id=partner.id,
            package_id=partner.package_id,
        )
    finally:
        db.close()
    await _show_appearance_menu(callback.message, state)
    await callback.answer()


@router.callback_query(PartnerAppearance.menu, F.data == "app:set_emoji")
async def partner_appearance_emoji_start(callback: CallbackQuery, state: FSMContext):
    await state.set_state(PartnerAppearance.enter_emoji)
    await callback.message.edit_text(
        "💎 Отправьте одним сообщением один или несколько premium emoji.\n"
        "После всей группы emoji будет добавлен один пробел.",
        reply_markup=cancel_kb("back:app:menu"),
    )
    await callback.answer()


@router.message(PartnerAppearance.enter_emoji)
async def partner_appearance_emoji_save(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    db.close()
    raw_html = (message.html_text or "").strip()
    emoji_matches = list(CUSTOM_EMOJI_RE.finditer(raw_html))
    remainder = CUSTOM_EMOJI_RE.sub("", raw_html)
    if not emoji_matches or remainder.strip():
        await message.answer(
            "❌ Отправьте только premium emoji, один или несколько.",
            reply_markup=cancel_kb("back:app:menu"),
        )
        return
    emoji_html = "".join(match.group(0) for match in emoji_matches)
    validation = await validate_html_custom_emojis(emoji_html)
    if validation.checked and validation.invalid:
        await message.answer(
            "❌ <b>Недоступный custom emoji — не сохранён:</b>\n"
            f"{format_invalid_custom_emojis_html(validation.invalid, include_sources=False)}\n\n"
            "Отправьте другой premium emoji или нажмите «Отмена».",
            reply_markup=cancel_kb("back:app:menu"),
        )
        return
    data = await state.get_data()
    admin_id, admin_username = get_admin_info(message.from_user)
    db = SessionLocal()
    try:
        crud.update_partner_appearance(
            db, data["partner_id"], premium_emoji=emoji_html,
            admin_id=admin_id, admin_username=admin_username,
        )
        db.commit()
        await _update_appearance_posts(db, data["package_id"])
    finally:
        db.close()
    response = await message.answer("✅ Premium emoji сохранён, пост обновлён.")
    await _show_appearance_menu(response, state)


@router.callback_query(PartnerAppearance.menu, F.data == "app:toggle_bold")
async def partner_appearance_bold(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    admin_id, admin_username = get_admin_info(callback.from_user)
    db = SessionLocal()
    try:
        partner = crud.get_partner(db, data["partner_id"])
        crud.update_partner_appearance(
            db, partner.id, is_bold=not partner.is_bold,
            admin_id=admin_id, admin_username=admin_username,
        )
        db.commit()
        await _update_appearance_posts(db, data["package_id"])
    finally:
        db.close()
    await _show_appearance_menu(callback.message, state)
    await callback.answer("Пост обновлён.")


@router.callback_query(PartnerAppearance.menu, F.data == "app:set_text")
async def partner_appearance_text_start(callback: CallbackQuery, state: FSMContext):
    await state.set_state(PartnerAppearance.enter_text)
    await callback.message.edit_text(
        "📝 Отправьте дополнительный текст партнёра.\n\n"
        "По умолчанию он выводится после даты через пробел. Место можно изменить "
        "переменной <code>{text}</code> в формате партнёра.",
        reply_markup=cancel_kb("back:app:menu"),
    )
    await callback.answer()


@router.callback_query(PartnerAppearance.menu, F.data == "app:set_username")
async def partner_username_start(callback: CallbackQuery, state: FSMContext):
    await state.set_state(PartnerAppearance.enter_username)
    await callback.message.edit_text(
        "✏️ Отправьте username партнёра в формате <code>@username</code>.\n\n"
        "Когда в PostgreSQL появится реальный username, он заменит введённый вручную.",
        reply_markup=cancel_kb("back:app:menu"),
    )
    await callback.answer()


@router.message(PartnerAppearance.enter_username)
async def partner_username_save(message: Message, state: FSMContext):
    value = (message.text or "").strip()
    if not re.fullmatch(r"@[A-Za-z0-9_]{5,32}", value):
        await message.answer(
            "❌ Нужен username в формате <code>@username</code>:",
            reply_markup=cancel_kb("back:app:menu"),
        )
        return
    data = await state.get_data()
    admin_id, admin_username = get_admin_info(message.from_user)
    db = SessionLocal()
    try:
        partner = crud.update_partner_username(
            db, data["partner_id"], value,
            admin_id=admin_id, admin_username=admin_username,
        )
        if not partner:
            await message.answer("❌ Партнёр не найден.", reply_markup=partners_menu_kb())
            return
        db.commit()
        package_ids = {partner.package_id}
        if partner.telegram_id:
            package_ids = {
                row[0] for row in db.query(crud.Partner.package_id)
                .filter(crud.Partner.telegram_id == partner.telegram_id)
                .distinct()
                .all()
            }
        for package_id in package_ids:
            await _update_appearance_posts(db, package_id)
    finally:
        db.close()
    response = await message.answer("✅ Username сохранён, пост обновлён.")
    await _show_appearance_menu(response, state)


@router.message(PartnerAppearance.enter_text)
async def partner_appearance_text_save(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    db.close()
    custom_text = (message.html_text or "").strip()
    validation = await validate_html_custom_emojis(custom_text) if custom_text else None
    data = await state.get_data()
    admin_id, admin_username = get_admin_info(message.from_user)
    db = SessionLocal()
    try:
        crud.update_partner_appearance(
            db, data["partner_id"], custom_text=custom_text,
            admin_id=admin_id, admin_username=admin_username,
        )
        db.commit()
        await _update_appearance_posts(db, data["package_id"])
    finally:
        db.close()
    if validation and validation.checked and validation.invalid:
        await message.answer(
            "⚠️ <b>Внимание: в доп. тексте найдены недоступные custom emoji:</b>\n"
            f"{format_invalid_custom_emojis_html(validation.invalid, include_sources=False)}\n"
            "В Telegram-посте они будут заменены на обычные эмодзи — рекомендуется заменить их."
        )
    response = await message.answer("✅ Текст сохранён, пост обновлён.")
    await _show_appearance_menu(response, state)


@router.callback_query(PartnerAppearance.menu, F.data.in_({"app:clear_emoji", "app:clear_text"}))
async def partner_appearance_clear(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    admin_id, admin_username = get_admin_info(callback.from_user)
    kwargs = (
        {"premium_emoji": ""}
        if callback.data == "app:clear_emoji" else {"custom_text": ""}
    )
    db = SessionLocal()
    try:
        crud.update_partner_appearance(
            db, data["partner_id"], **kwargs,
            admin_id=admin_id, admin_username=admin_username,
        )
        db.commit()
        await _update_appearance_posts(db, data["package_id"])
    finally:
        db.close()
    await _show_appearance_menu(callback.message, state)
    await callback.answer("Удалено, пост обновлён.")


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
        "📍 Выберите пост:",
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
# ОБНОВИТЬ ДАТУ НАЧАЛА
# ════════════════════════════════════════════════════════════

@router.callback_query(F.data == "partner:update_date")
async def update_date_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    locations = crud.get_locations(db)
    db.close()
    await state.set_state(UpdateStartDate.choose_location)
    await callback.message.edit_text(
        "📍 Выберите пост:",
        reply_markup=locations_kb(locations, "upd_loc", back_cb="menu:partners", include_no_location=True)
    )
    await callback.answer()


@router.callback_query(UpdateStartDate.choose_location, F.data.startswith("upd_loc:"))
async def update_date_location(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    packages = crud.get_packages_no_location(db) if loc_id == 0 else crud.get_packages(db, loc_id)
    db.close()
    await state.update_data(location_id=loc_id)
    await state.set_state(UpdateStartDate.choose_package)
    await callback.message.edit_text(
        "📦 Выберите пакет:",
        reply_markup=packages_kb(packages, "upd_pkg", back_cb="back:upd:location")
    )
    await callback.answer()


@router.callback_query(UpdateStartDate.choose_package, F.data.startswith("upd_pkg:"))
async def update_date_package(callback: CallbackQuery, state: FSMContext):
    pkg_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    package = crud.get_package(db, pkg_id)
    posts = crud.get_channel_posts(db, pkg_id)
    partners = crud.get_partners(db, pkg_id)
    context = _package_context(package, posts)
    db.close()
    await state.update_data(package_id=pkg_id, package_context=context)
    await state.set_state(UpdateStartDate.choose_partner)
    await callback.message.edit_text(
        f"✏️ <b>Обновление даты начала</b>\n\n{context}\n\n"
        f"👤 Выберите партнёра или отправьте его ID / @username:",
        reply_markup=partners_kb(partners, "upd_prtn", show_status=True, back_cb="back:upd:package")
    )
    await callback.answer()


def _find_partners(candidates, query: str):
    value = query.strip()
    if value.isdigit():
        lookup_id = int(value)
        by_telegram_id = [
            partner for partner in candidates if partner.telegram_id == lookup_id
        ]
        if by_telegram_id:
            return by_telegram_id
        return [partner for partner in candidates if partner.id == lookup_id]

    username = value.lower().lstrip("@")
    if not username:
        return []
    return [
        partner for partner in candidates
        if (partner.username or "").lower().lstrip("@") == username
    ]


def _find_partner_by_id(candidates, lookup_id: int):
    matches = _find_partners(candidates, str(lookup_id))
    return matches[0] if matches else None


def _partner_match_kb(db, partners, callback_prefix: str, back_cb: str):
    buttons = []
    for partner in partners:
        package = crud.get_package(db, partner.package_id)
        package_name = package.name if package else f"ID {partner.package_id}"
        buttons.append([InlineKeyboardButton(
            text=f"{partner.username} — {package_name}",
            callback_data=f"{callback_prefix}:{partner.id}",
        )])
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=back_cb)])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


async def _ask_new_start_date(target, state: FSMContext, partner, package, back_cb: str):
    context = _partner_context(partner, package)
    await state.update_data(
        partner_id=partner.id,
        package_id=partner.package_id,
        partner_context=context,
    )
    await state.set_state(UpdateStartDate.enter_new_date)
    await target(
        f"✏️ <b>Обновление даты начала</b>\n\n{context}\n\n"
        f"📅 Текущая дата начала: <b>{partner.start_date.strftime('%m.%Y')}</b>\n\n"
        f"Новая дата начала (<code>MM.YYYY</code>):",
        reply_markup=cancel_kb(back_cb),
    )


@router.message(UpdateStartDate.choose_partner)
async def update_date_partner_find_by_id(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    text = (message.text or "").strip()
    data = await state.get_data()
    location_id = data.get("location_id")
    package_id = data.get("package_id")
    back_cb = f"card_partners:{location_id}" if not package_id else "back:upd:partner"
    try:
        if package_id:
            candidates = crud.get_partners(db, int(package_id))
        else:
            packages = (
                crud.get_packages_no_location(db)
                if int(location_id) == 0 else crud.get_packages(db, int(location_id))
            )
            candidates = [
                partner
                for package in packages
                for partner in crud.get_partners(db, package.id)
            ]
        matches = _find_partners(candidates, text)
        if not matches:
            await message.answer(
                "❌ Партнёр с таким ID или username не найден в выбранном списке.",
                reply_markup=cancel_kb(back_cb),
            )
            return
        if len(matches) > 1:
            await message.answer(
                "Найдено несколько записей. Выберите нужную:",
                reply_markup=_partner_match_kb(
                    db, matches, "upd_prtn", back_cb
                ),
            )
            return
        partner = matches[0]
        package = crud.get_package(db, partner.package_id)
        await _ask_new_start_date(message.answer, state, partner, package, back_cb)
    finally:
        db.close()


@router.callback_query(UpdateStartDate.choose_partner, F.data.startswith("upd_prtn:"))
async def update_date_partner(callback: CallbackQuery, state: FSMContext):
    partner_id = int(callback.data.split(":")[1])
    data = await state.get_data()
    db = SessionLocal()
    try:
        partner = crud.get_partner(db, partner_id)
        package = crud.get_package(db, partner.package_id) if partner else None
    finally:
        db.close()
    back_cb = (
        f"card_partners:{data['location_id']}"
        if not data.get("package_id") and data.get("location_id") is not None
        else "back:upd:partner"
    )
    await _ask_new_start_date(
        callback.message.edit_text, state, partner, package, back_cb
    )
    await callback.answer()


@router.message(UpdateStartDate.enter_new_date)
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
        partner = crud.update_partner_start_date(
            db, data["partner_id"], d,
            admin_id=admin_id, admin_username=admin_username
        )
        package = crud.get_package(db, data["package_id"])
        location = crud.get_location(db, data["location_id"]) if data.get("location_id") else None
        db.commit()
        await notify_log_chat(
            message.bot,
            f"📅 [Админ {admin_username or admin_id}] изменил дату начала партнера {partner.username} на {d.strftime('%m.%Y')}\n"
            f"Пакет: {format_package_ref(package, location)}"
        )
        db.refresh(package)
        channel_posts = crud.get_channel_posts(db, package.id)

        await state.clear()
        await message.answer(
            f"✅ Дата начала <b>{partner.username}</b> → <b>{d.strftime('%m.%Y')}</b>",
            reply_markup=cancel_kb(f"loc_open:{data['location_id']}")
        )
        if channel_posts:
            await update_package_posts(package, channel_posts)
    except Exception as e:
        db.rollback()
        await message.answer(f"❌ Ошибка: {e}", reply_markup=cancel_kb(f"loc_open:{data.get('location_id', 'menu:main')}"))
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
        "📍 Выберите пост:",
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
    package = crud.get_package(db, pkg_id)
    posts = crud.get_channel_posts(db, pkg_id)
    partners = crud.get_partners(db, pkg_id)
    context = _package_context(package, posts)
    db.close()
    await state.update_data(package_id=pkg_id, package_context=context)
    await state.set_state(MovePartner.choose_partner)
    await callback.message.edit_text(
        f"↕️ <b>Перемещение партнёра</b>\n\n{context}\n\n"
        f"👤 Выберите партнёра или отправьте его ID / @username:",
        reply_markup=partners_kb(partners, "mv_prtn", back_cb="back:mv_p:package")
    )
    await callback.answer()


@router.message(MovePartner.choose_partner)
async def move_partner_find_by_id(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    text = message.text.strip()

    data = await state.get_data()
    package_id = data.get("package_id")
    location_id = data.get("location_id")
    # Глобальный ли move: инициатор — cp_move (по посту), т.е. package_id пуст, location_id задан
    is_global = (not package_id) and (location_id is not None)
    back_cb = f"card_partners:{location_id}" if is_global else "back:mv_p:partner"
    try:
        candidates = []
        if package_id:
            candidates = crud.get_partners(db, int(package_id))
        elif location_id is not None:
            packages = crud.get_packages_no_location(db) if int(location_id) == 0 else crud.get_packages(db, int(location_id))
            for package in packages:
                candidates.extend(crud.get_partners(db, package.id))

        matches = _find_partners(candidates, text)
        if not matches:
            await message.answer(
                "❌ Партнёр с таким ID или username не найден в выбранном списке.",
                reply_markup=cancel_kb(back_cb),
            )
            return
        if len(matches) > 1:
            if is_global:
                buttons = []
                for item in matches:
                    package = crud.get_package(db, item.package_id)
                    package_name = package.name if package else f"ID {item.package_id}"
                    buttons.append([InlineKeyboardButton(
                        text=f"{item.username} — {package_name}",
                        callback_data=f"cpm:{location_id}:{item.id}",
                    )])
                buttons.append([InlineKeyboardButton(
                    text="⬅️ Назад", callback_data=back_cb
                )])
                reply_markup = InlineKeyboardMarkup(inline_keyboard=buttons)
            else:
                reply_markup = _partner_match_kb(
                    db, matches, "mv_prtn", back_cb
                )
            await message.answer(
                "Найдено несколько записей. Выберите нужную:",
                reply_markup=reply_markup,
            )
            return
        partner = matches[0]

        package = crud.get_package(db, partner.package_id)
        context = _partner_context(partner, package)
        # Текущая позиция и общее количество в той же выборке, откуда искали
        sorted_candidates = sorted(
            (p for p in candidates if p.is_long_term == partner.is_long_term),
            key=lambda p: (p.position, p.id),
        )
        current_pos = next(
            (i for i, p in enumerate(sorted_candidates) if p.id == partner.id),
            0,
        ) + 1
        total = len(sorted_candidates)
        last_pos = max(1, total)
        update_kwargs = {
            "partner_id": partner.id,
            "package_id": partner.package_id,
            "partner_context": context,
            "global_move": is_global,
        }
        if is_global:
            update_kwargs["location_id"] = location_id
        await state.update_data(**update_kwargs)
        await state.set_state(MovePartner.enter_position)
        await message.answer(
            f"↕️ <b>Перемещение партнёра</b>\n\n{context}\n\n"
            f"📍 Текущая позиция: <b>{current_pos}</b> из <b>{last_pos}</b>\n\n"
            f"Введите новую позицию (1 = первый, {last_pos} = последний):",
            reply_markup=cancel_kb(back_cb)
        )
    finally:
        db.close()


@router.callback_query(MovePartner.choose_partner, F.data.startswith("mv_prtn:"))
async def move_partner_choose(callback: CallbackQuery, state: FSMContext):
    partner_id = int(callback.data.split(":")[1])
    data = await state.get_data()
    db = SessionLocal()
    try:
        partner = crud.get_partner(db, partner_id)
        package = crud.get_package(db, data.get("package_id"))
        context = _partner_context(partner, package)
        partners = (
            sorted([
                p for p in crud.get_partners(db, partner.package_id)
                if p.is_long_term == partner.is_long_term
            ], key=lambda p: (p.position, p.id))
            if partner else []
        )
        current_pos = next((i for i, item in enumerate(partners, 1) if item.id == partner_id), 1)
        total = max(1, len(partners))
    finally:
        db.close()
    await state.update_data(partner_id=partner_id, partner_context=context)
    await state.set_state(MovePartner.enter_position)
    await callback.message.edit_text(
        f"↕️ <b>Перемещение партнёра</b>\n\n{context}\n\n"
        f"📍 Текущая позиция: <b>{current_pos}</b> из <b>{total}</b>\n\n"
        f"Введите новую позицию (1 = первый, {total} = последний):",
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
    new_position = _position_index(message.text)
    if new_position is None:
        await message.answer("❌ Введите номер позиции, начиная с 1:", reply_markup=cancel_kb("back:mv_p:partner"))
        return

    admin_id, admin_username = get_admin_info(message.from_user)
    data = await state.get_data()
    db = SessionLocal()
    try:
        partner = crud.get_partner(db, data["partner_id"])
        p_username = partner.username
        if data.get("global_move") and data.get("location_id") is not None:
            crud_partner = _move_partner_in_location(
                db, data["partner_id"], int(data["location_id"]), new_position,
                admin_id=admin_id, admin_username=admin_username
            )
        else:
            crud_partner = crud.move_partner(
                db, data["partner_id"], new_position,
                admin_id=admin_id, admin_username=admin_username
            )
        package = crud.get_package(db, data["package_id"])
        location = crud.get_location(db, data["location_id"]) if data.get("location_id") else None
        db.commit()
        await notify_log_chat(
            message.bot,
            f"↕️ [Админ {admin_username or admin_id}] переместил партнера {p_username} на позицию {message.text.strip()}\n"
            f"Пакет: {format_package_ref(package, location)}"
        )
        db.refresh(package)
        channel_posts = []
        if data.get("global_move") and data.get("location_id") is not None:
            seen = set()
            packages = crud.get_packages_no_location(db) if int(data["location_id"]) == 0 else crud.get_packages(db, int(data["location_id"]))
            for pkg in packages:
                db.refresh(pkg)
                for cp in crud.get_channel_posts(db, pkg.id):
                    key = (cp.channel_id, cp.message_id)
                    if key not in seen:
                        seen.add(key)
                        channel_posts.append((pkg, cp))
        else:
            channel_posts = [(package, cp) for cp in crud.get_channel_posts(db, package.id)]

        await state.clear()
        if channel_posts:
            post_keys = [(pkg.id, cp.id) for pkg, cp in channel_posts]
            status_msg = await message.answer(
                f"✅ <b>{p_username}</b> перемещён на позицию <b>{new_position + 1}</b>.\n"
                f"🔄 Запущено фоновое обновление постов (всего: {len(channel_posts)})...",
                reply_markup=cancel_kb(f"loc_open:{data.get('location_id')}" if data.get('location_id') is not None else "menu:main")
            )
            import asyncio
            asyncio.create_task(
                _bg_update_move_posts(
                    bot=message.bot,
                    chat_id=message.chat.id,
                    status_message_id=status_msg.message_id,
                    post_keys=post_keys,
                    p_username=p_username,
                    new_position_label=new_position + 1,
                    location_id=data.get('location_id')
                )
            )
        else:
            await message.answer(
                f"✅ <b>{p_username}</b> перемещён на позицию <b>{new_position + 1}</b>",
                reply_markup=cancel_kb(f"loc_open:{data.get('location_id')}" if data.get('location_id') is not None else "menu:main")
            )
    except Exception as e:
        db.rollback()
        await message.answer(f"❌ Ошибка: {e}", reply_markup=cancel_kb(f"loc_open:{data.get('location_id')}" if data.get('location_id') is not None else "menu:main"))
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
        "📍 Выберите пост:",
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
    package = crud.get_package(db, pkg_id)
    posts = crud.get_channel_posts(db, pkg_id)
    partners = crud.get_partners(db, pkg_id)
    context = _package_context(package, posts)
    db.close()
    await state.update_data(package_id=pkg_id, package_context=context)
    await state.set_state(DeletePartner.choose_partner)
    await callback.message.edit_text(
        f"🗑 <b>Удаление партнёра</b>\n\n{context}\n\n👤 Выберите партнёра для удаления:",
        reply_markup=partners_kb(partners, "del_prtn", show_status=True, back_cb="back:del_p:package")
    )
    await callback.answer()


@router.callback_query(DeletePartner.choose_partner, F.data.startswith("del_prtn:"))
async def delete_partner_confirm(callback: CallbackQuery, state: FSMContext):
    partner_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    data = await state.get_data()
    partner = crud.get_partner(db, partner_id)
    package = crud.get_package(db, data.get("package_id"))
    name = partner.username if partner else "—"
    context = _partner_context(partner, package)
    db.close()
    await state.update_data(partner_id=partner_id, partner_name=name, partner_context=context)
    await state.set_state(DeletePartner.confirm)
    await callback.message.edit_text(
        f"⚠️ <b>Удалить партнёра?</b>\n\n{context}",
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
        location = crud.get_location(db, data["location_id"]) if data.get("location_id") else None
        crud.delete_partner(db, partner_id, admin_id=admin_id, admin_username=admin_username)
        db.commit()
        await notify_log_chat(
            callback.bot,
            f"🗑 [Админ {admin_username or admin_id}] удалил партнера {p_username}\n"
            f"Пакет: {format_package_ref(package, location)}"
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
# СКРЫТЫЕ ПАРТНЁРЫ
# ════════════════════════════════════════════════════════════

def _hidden_location_partner_rows(db, location_id: int):
    """Скрытые партнёры по всем пакетам в посте."""
    packages = crud.get_packages_no_location(db) if location_id == 0 else crud.get_packages(db, location_id)
    rows = []
    for package in packages:
        for partner in crud.get_hidden_partners(db, package.id):
            rows.append((partner, package))
    return sorted(
        rows,
        key=lambda item: (not item[0].is_long_term, item[0].position, item[0].id),
    )


def _hidden_paginate_and_kb(rows, loc_id: int, page: int):
    """Строит кнопки для списка скрытых партнёров с пагинацией."""
    items = []
    for idx, (partner, _pkg) in enumerate(rows):
        pkg = _pkg
        pkg_name = pkg.name if pkg else "?"
        label = f"🙈 {partner.username} ({pkg_name})"
        items.append((idx, label))

    header = ""
    current = []
    current_size = 0
    pages = []
    for idx, line in items:
        if current and current_size + len(line) + 1 > 3800:
            pages.append(current)
            current = [(idx, line)]
            current_size = len(line) + 1
        else:
            current.append((idx, line))
            current_size += len(line) + 1
    if current:
        pages.append(current)
    if not pages:
        pages = [[]]
    total_pages = len(pages)
    page = max(0, min(page, total_pages - 1))
    page_items = pages[page]

    page_partner_objs = [rows[idx] for idx, _ in page_items]
    buttons = [
        [InlineKeyboardButton(
            text=f"🙈 {p.username} ({pkg.name if pkg else '?'})",
            callback_data=f"unhide_prtn:{loc_id}:{p.id}"
        )]
        for p, pkg in page_partner_objs
    ]
    nav = []
    if total_pages > 1:
        if page > 0:
            nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"hidden_list:{loc_id}:{page - 1}"))
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
        if page < total_pages - 1:
            nav.append(InlineKeyboardButton(text="➡️", callback_data=f"hidden_list:{loc_id}:{page + 1}"))
        buttons.append(nav)
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="menu:partners")])
    return buttons, total_pages


@router.callback_query(F.data == "partner:hidden")
async def hidden_partners_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    locations = crud.get_locations(db)
    db.close()
    await state.set_state(ToggleHiddenPartner.choose_location)
    await callback.message.edit_text(
        "🙈 <b>Скрытые партнёры</b>\n\n📍 Выберите пост:",
        reply_markup=locations_kb(locations, "hidden_loc", back_cb="menu:partners", include_no_location=True)
    )
    await callback.answer()


@router.callback_query(ToggleHiddenPartner.choose_location, F.data.startswith("hidden_loc:"))
async def hidden_partners_location(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    try:
        rows = _hidden_location_partner_rows(db, loc_id)
    finally:
        db.close()
    if not rows:
        await callback.answer("Нет скрытых партнёров.", show_alert=True)
        return
    await state.update_data(hidden_loc_id=loc_id, hidden_page=0)
    await state.set_state(ToggleHiddenPartner.choose_partner)
    buttons, _ = _hidden_paginate_and_kb(rows, loc_id, 0)
    await callback.message.edit_text(
        f"🙈 <b>Скрытые партнёры</b> — найдено: {len(rows)}\n\n"
        "Нажмите на партнёра чтобы показать, или отправьте ID / @username:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons)
    )
    await callback.answer()


@router.callback_query(ToggleHiddenPartner.choose_partner, F.data.startswith("hidden_list:"))
async def hidden_partners_page(callback: CallbackQuery, state: FSMContext):
    parts = callback.data.split(":")
    loc_id = int(parts[1])
    page = int(parts[2])
    db = SessionLocal()
    try:
        rows = _hidden_location_partner_rows(db, loc_id)
    finally:
        db.close()
    await state.update_data(hidden_page=page)
    buttons, _ = _hidden_paginate_and_kb(rows, loc_id, page)
    await callback.message.edit_text(
        f"🙈 <b>Скрытые партнёры</b> — найдено: {len(rows)}\n\n"
        "Нажмите на партнёра чтобы показать, или отправьте ID / @username:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons)
    )
    await callback.answer()


@router.callback_query(ToggleHiddenPartner.choose_partner, F.data.startswith("unhide_prtn:"))
async def unhide_partner_do(callback: CallbackQuery, state: FSMContext):
    parts = callback.data.split(":")
    loc_id = int(parts[1])
    partner_id = int(parts[2])
    admin_id, admin_username = get_admin_info(callback.from_user)
    db = SessionLocal()
    try:
        partner = crud.toggle_partner_hidden(db, partner_id, admin_id=admin_id, admin_username=admin_username)
        if not partner:
            await callback.answer("Партнёр не найден.", show_alert=True)
            return
        db.commit()
        await notify_log_chat(
            callback.bot,
            f"🙈 [{admin_username or admin_id}] показал партнера {partner.username}"
        )
        pkg = crud.get_package(db, partner.package_id)
        if pkg:
            db.refresh(pkg)
            channel_posts = crud.get_channel_posts(db, pkg.id)
            if channel_posts:
                await update_package_posts(pkg, channel_posts)

        rows = _hidden_location_partner_rows(db, loc_id)
        data = await state.get_data()
        page = data.get("hidden_page", 0)
        if not rows:
            await callback.message.edit_text(
                "✅ Все партнёры показаны. Скрытых нет.",
                reply_markup=cancel_kb("menu:partners")
            )
        else:
            buttons, total_pages = _hidden_paginate_and_kb(rows, loc_id, page)
            if page >= total_pages:
                page = max(0, total_pages - 1)
                buttons, _ = _hidden_paginate_and_kb(rows, loc_id, page)
                await state.update_data(hidden_page=page)
            await callback.message.edit_text(
                f"✅ <b>{partner.username}</b> показан.\n\n"
                f"🙈 Скрытых осталось: {len(rows)}\n\n"
                "Нажмите на партнёра чтобы показать, или отправьте ID / @username:",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons)
            )
    finally:
        db.close()
    await callback.answer()


@router.message(ToggleHiddenPartner.choose_partner)
async def hidden_partner_find_by_id(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    text = (message.text or "").strip()
    data = await state.get_data()
    loc_id = data.get("hidden_loc_id", 0)
    try:
        rows = _hidden_location_partner_rows(db, loc_id)
        candidates = [partner for partner, _pkg in rows]
        matches = _find_partners(candidates, text)
        if not matches:
            await message.answer(
                "❌ Скрытый партнёр с таким ID или username не найден.",
                reply_markup=cancel_kb("menu:partners"),
            )
            return
        if len(matches) > 1:
            buttons = []
            for partner in matches:
                pkg = crud.get_package(db, partner.package_id)
                pkg_name = pkg.name if pkg else f"ID {partner.package_id}"
                buttons.append([InlineKeyboardButton(
                    text=f"🙈 {partner.username} ({pkg_name})",
                    callback_data=f"unhide_prtn:{loc_id}:{partner.id}",
                )])
            buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="menu:partners")])
            await message.answer(
                "Найдено несколько скрытых записей. Выберите:",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
            )
            return
        partner = matches[0]
        admin_id, admin_username = get_admin_info(message.from_user)
        crud.toggle_partner_hidden(db, partner.id, admin_id=admin_id, admin_username=admin_username)
        db.commit()
        await notify_log_chat(
            message.bot,
            f"🙈 [{admin_username or admin_id}] показал партнера {partner.username}"
        )
        pkg = crud.get_package(db, partner.package_id)
        if pkg:
            db.refresh(pkg)
            channel_posts = crud.get_channel_posts(db, pkg.id)
            if channel_posts:
                await update_package_posts(pkg, channel_posts)
        remaining = _hidden_location_partner_rows(db, loc_id)
        await message.answer(
            f"✅ Партнёр <b>{partner.username}</b> показан.\n"
            f"🙈 Скрытых осталось: {len(remaining)}",
            reply_markup=cancel_kb("menu:partners"),
        )
    finally:
        db.close()


# ════════════════════════════════════════════════════════════
# КНОПКИ НАЗАД
# ════════════════════════════════════════════════════════════

async def _show_location_picker(callback, state, prefix: str, fsm_state, back_cb: str):
    db = SessionLocal()
    locations = crud.get_locations(db)
    db.close()
    await state.set_state(fsm_state)
    await callback.message.edit_text(
        "📍 Выберите пост:",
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
    package = crud.get_package(db, pkg_id) if pkg_id else None
    posts = crud.get_channel_posts(db, pkg_id) if pkg_id else []
    context = _package_context(package, posts) if pkg_id else ""
    db.close()
    await state.set_state(fsm_state)
    await callback.message.edit_text(
        f"{context}\n\n👤 Выберите партнёра:" if context else "👤 Выберите партнёра:",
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
    await _show_location_picker(callback, state, "upd_loc", UpdateStartDate.choose_location, "menu:partners")


@router.callback_query(F.data == "back:upd:package")
async def back_upd_package(callback: CallbackQuery, state: FSMContext):
    await _show_package_picker(callback, state, "upd_pkg", UpdateStartDate.choose_package, "back:upd:location")


@router.callback_query(F.data == "back:upd:partner")
async def back_upd_partner(callback: CallbackQuery, state: FSMContext):
    await _show_partner_picker(callback, state, "upd_prtn", UpdateStartDate.choose_partner,
                               "back:upd:package", show_status=True)


# -- partner appearance back
@router.callback_query(F.data == "back:app:location")
async def back_appearance_location(callback: CallbackQuery, state: FSMContext):
    await _show_location_picker(
        callback, state, "app_loc", PartnerAppearance.choose_location, "menu:partners"
    )


@router.callback_query(F.data == "back:app:package")
async def back_appearance_package(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    root_back_cb = data.get("appearance_root_cb", "menu:partners")
    package_back_cb = (
        root_back_cb
        if root_back_cb.startswith("card_partners:")
        else "back:app:location"
    )
    await _show_package_picker(
        callback, state, "app_pkg", PartnerAppearance.choose_package, package_back_cb
    )


@router.callback_query(F.data == "back:app:partner")
async def back_appearance_partner(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    root_back_cb = data.get("appearance_root_cb", "menu:partners")
    await _ask_appearance_target(
        callback.message.edit_text, state, root_back_cb
    )
    await callback.answer()


@router.callback_query(F.data == "back:app:menu")
async def back_appearance_menu(callback: CallbackQuery, state: FSMContext):
    await _show_appearance_menu(callback.message, state)
    await callback.answer()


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


# -- hidden partners back
@router.callback_query(F.data == "back:hidden:location")
async def back_hidden_location(callback: CallbackQuery, state: FSMContext):
    await _show_location_picker(callback, state, "hidden_loc", ToggleHiddenPartner.choose_location, "menu:partners")
