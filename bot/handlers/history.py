"""История изменений, информация о посте, поиск поста по ссылке."""

import logging
from datetime import datetime
import html
import json
import re
from aiogram import Router, F
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.keyboards.admin_kb import (
    locations_kb, packages_kb, history_page_kb,
    cancel_kb, main_menu_kb, history_menu_kb, posts_menu_kb
)
from bot.states import ViewHistory, FindPost
from bot.utils import admin_only_cb, admin_only, parse_post_link, make_post_link, format_package_ref
from database.models import SessionLocal
from database import crud
from userbot.editor import get_post_info, build_post_text

logger = logging.getLogger(__name__)
router = Router()

HISTORY_PAGE_SIZE = 10

ACTION_LABELS = {
    "create": "➕ Создан",
    "update": "✏️ Изменён",
    "delete": "🗑 Удалён",
    "activate": "✅ Активирован",
    "deactivate": "❌ Деактивирован",
    "move": "↕️ Перемещён",
}

ENTITY_LABELS = {
    "partner": "Партнёр",
    "package": "Пакет",
    "location": "Локация",
    "channel_post": "Пост",
    "media": "Медиа",
    "admin": "Администратор",
}


KEY_LABELS = {
    "header": "Шапка",
    "footer": "Подвал",
    "name": "Название",
    "username": "Партнёр",
    "start": "Старт",
    "end": "Конец",
    "position": "Позиция",
    "channel": "Канал",
    "message_id": "ID поста",
    "telegram_id": "Telegram ID"
}

def parse_val(val_str):
    if not val_str:
        return ""
    try:
        data = json.loads(val_str)
        if isinstance(data, dict):
            parts = []
            for k, v in data.items():
                if v is None or str(v) == "":
                    v_str = "пусто"
                else:
                    v_str = str(v).replace('\n', ' ')
                    if k in ("header", "footer", "text", "new_text"):
                        v_str = re.sub(r'<[^>]+>', '', v_str) # удаляем html теги
                label = KEY_LABELS.get(k, k)
                if len(v_str) > 25:
                    v_str = v_str[:22] + "..."
                v_str = html.escape(v_str)
                parts.append(f"<i>{label}:</i> {v_str}")
            return " | ".join(parts)
        return html.escape(str(data))
    except Exception:
        val = str(val_str).replace('\n', ' ')
        if len(val) > 40:
            val = val[:37] + "..."
        return html.escape(val)

def format_history_entry(h) -> str:
    ts = h.timestamp.strftime("%d.%m %H:%M")
    action = ACTION_LABELS.get(h.action, h.action)
    entity = ENTITY_LABELS.get(h.entity_type, h.entity_type)
    
    admin_name = html.escape(h.admin_username) if h.admin_username else (f"ID {h.admin_id}" if h.admin_id else "🤖 Планировщик")
    entity_name = html.escape(h.entity_name) if h.entity_name else ""
    
    who = admin_name
    name = f" «<b>{entity_name}</b>»" if entity_name else ""
    
    details = ""
    if h.new_value and h.old_value:
        old_val = parse_val(h.old_value)
        new_val = parse_val(h.new_value)
        if old_val == new_val:
            details = f"\n    └ {new_val}"
        else:
            details = f"\n    └ {old_val}  ➡️  {new_val}"
    elif h.new_value:
        new_val = parse_val(h.new_value)
        details = f"\n    └ {new_val}"
    elif h.old_value:
        old_val = parse_val(h.old_value)
        details = f"\n    └ Удалено: {old_val}"

    return f"🔹 <b>{ts}</b> | 👤 {who}\n{action} {entity}{name}{details}"


# ── История по пакету ─────────────────────────────────────────

@router.callback_query(F.data == "history:package")
async def history_package_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    locations = crud.get_locations(db)
    db.close()

    await state.set_state(ViewHistory.choose_location)
    await callback.message.edit_text(
        "📍 Выберите пост:",
        reply_markup=locations_kb(locations, "hist_loc", back_cb="menu:history")
    )
    await callback.answer()


@router.callback_query(ViewHistory.choose_location, F.data.startswith("hist_loc:"))
async def history_location(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    await state.update_data(location_id=loc_id)
    await state.set_state(ViewHistory.browse)
    await _show_history_page_location(callback, loc_id, 0)
    await callback.answer()


@router.callback_query(ViewHistory.browse, F.data.startswith("hist_page:"))
async def history_page(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    loc_id = data.get("location_id")
    _, id_str, offset = callback.data.split(":")
    if loc_id:
        await _show_history_page_location(callback, int(loc_id), int(offset))
    else:
        await _show_history_page(callback, int(id_str), int(offset))
    await callback.answer()


async def _show_history_page_location(callback: CallbackQuery, loc_id: int, offset: int):
    db = SessionLocal()
    try:
        loc = crud.get_location(db, loc_id)
        packages = crud.get_packages(db, loc_id)
        pkg_ids = [p.id for p in packages]
        all_entries = []
        total = 0
        for pkg_id in pkg_ids:
            total += crud.get_history_count(db, package_id=pkg_id)
            all_entries.extend(crud.get_history(db, package_id=pkg_id, limit=1000))
        all_entries.sort(key=lambda h: h.timestamp, reverse=True)
        page = all_entries[offset:offset + HISTORY_PAGE_SIZE]
    finally:
        db.close()

    if not page:
        await callback.message.edit_text(
            f"📜 История поста <b>{loc.name}</b>: пусто",
            reply_markup=history_menu_kb()
        )
        return

    page_num = offset // HISTORY_PAGE_SIZE + 1
    total_pages = max(1, (total + HISTORY_PAGE_SIZE - 1) // HISTORY_PAGE_SIZE)
    header = f"📜 <b>История: {loc.name}</b> (стр. {page_num}/{total_pages}, всего {total})"
    lines = [header] + [format_history_entry(h) for h in page]

    text = ""
    for line in lines:
        if len(text) + len(line) + 1 > 4096:
            break
        text += line + "\n"

    await callback.message.edit_text(
        text.strip(),
        reply_markup=history_page_kb(offset, total, HISTORY_PAGE_SIZE, loc_id)
    )


async def _show_history_page(callback: CallbackQuery, pkg_id: int, offset: int):
    db = SessionLocal()
    try:
        package = crud.get_package(db, pkg_id)
        entries = crud.get_history(db, package_id=pkg_id,
                                   limit=HISTORY_PAGE_SIZE, offset=offset)
        total = crud.get_history_count(db, package_id=pkg_id)
    finally:
        db.close()

    if not entries:
        await callback.message.edit_text(
            f"📜 История пакета <b>{package.name}</b>: пусто",
            reply_markup=history_menu_kb()
        )
        return

    page_num = offset // HISTORY_PAGE_SIZE + 1
    total_pages = (total + HISTORY_PAGE_SIZE - 1) // HISTORY_PAGE_SIZE
    header = f"📜 <b>История: {package.name}</b> (стр. {page_num}/{total_pages}, всего {total})"
    lines = [header] + [format_history_entry(h) for h in entries]

    text = ""
    for line in lines:
        if len(text) + len(line) + 1 > 4096:
            break
        text += line + "\n"

    await callback.message.edit_text(
        text.strip(),
        reply_markup=history_page_kb(offset, total, HISTORY_PAGE_SIZE, pkg_id)
    )


# ── История по администратору ─────────────────────────────────

@router.callback_query(F.data == "history:admin")
async def history_admin(callback: CallbackQuery):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return

    try:
        admins = crud.get_admins(db)
        entries = crud.get_history(db, limit=50)
    finally:
        db.close()

    if not entries:
        await callback.message.edit_text(
            "📜 История пуста.", reply_markup=history_menu_kb()
        )
        await callback.answer()
        return

    lines = ["📜 <b>Последние 50 изменений:</b>\n"]
    lines += [format_history_entry(h) for h in entries]
    
    text = ""
    for line in lines:
        if len(text) + len(line) + 10 > 4096:
            text += "\n..."
            break
        text += line + "\n"

    await callback.message.edit_text(text.strip(), reply_markup=history_menu_kb())
    await callback.answer()


# ── Информация о посте (из меню Постов) ──────────────────────

@router.callback_query(F.data == "post:info")
async def post_info_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    locations = crud.get_locations(db)
    db.close()

    await state.set_state(ViewHistory.choose_location)
    await callback.message.edit_text(
        "📍 Выберите пост:",
        reply_markup=locations_kb(locations, "info_loc", back_cb="menu:posts")
    )
    await callback.answer()


@router.callback_query(ViewHistory.choose_location, F.data.startswith("info_loc:"))
async def post_info_location(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    packages = crud.get_packages(db, loc_id)
    db.close()
    await state.update_data(location_id=loc_id)
    await state.set_state(ViewHistory.choose_package)
    await callback.message.edit_text(
        "📦 Выберите пакет:",
        reply_markup=packages_kb(packages, "info_pkg", back_cb="back:info:location")
    )
    await callback.answer()


@router.callback_query(ViewHistory.choose_package, F.data.startswith("info_pkg:"))
async def post_info_package(callback: CallbackQuery, state: FSMContext):
    pkg_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    try:
        package = crud.get_package(db, pkg_id)
        db.refresh(package)
        channel_posts = crud.get_channel_posts(db, pkg_id)
        partners = package.partners
        active_count = sum(1 for p in partners if p.is_active)
        history = crud.get_history(db, package_id=pkg_id, limit=1)
        media_list = crud.get_media(db, pkg_id)
    finally:
        db.close()

    lines = [
        f"ℹ️ <b>Инфо: {package.emoji} {package.name}</b>\n",
        f"👥 Партнёров: {active_count} активных / {len(partners)} всего",
        f"🖼 Медиа: {len(media_list)} файл(ов)",
        f"📌 Привязанных постов: {len(channel_posts)}",
    ]

    for cp in channel_posts:
        media_mark = " 🖼" if cp.has_media else ""
        post_link = make_post_link(cp.channel_id, cp.message_id)
        if post_link:
            lines.append(
                f'  • <a href="{post_link}">{cp.channel_id} / msg {cp.message_id}</a>{media_mark}'
            )
        else:
            lines.append(f"  • {cp.channel_id} / msg <code>{cp.message_id}</code>{media_mark}")

    if history:
        h = history[0]
        who = h.admin_username or (f"ID {h.admin_id}" if h.admin_id else "🤖 Планировщик")
        ts = h.timestamp.strftime("%d.%m.%Y %H:%M")
        lines.append(f"\n✏️ Последнее изм.: {who} в {ts}")
    else:
        lines.append("\n✏️ Изменений не было")

    await state.clear()
    await callback.message.edit_text("\n".join(lines), reply_markup=posts_menu_kb())
    await callback.answer()


@router.callback_query(F.data == "back:info:location")
async def back_info_location(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    locations = crud.get_locations(db)
    db.close()
    await state.set_state(ViewHistory.choose_location)
    await callback.message.edit_text(
        "📍 Выберите пост:",
        reply_markup=locations_kb(locations, "info_loc", back_cb="menu:posts")
    )
    await callback.answer()


# ── Поиск поста по ссылке ─────────────────────────────────────

@router.message(FindPost.enter_link)
async def find_post_by_link(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return

    result = parse_post_link(message.text)
    if not result:
        await message.answer(
            "❌ Не удалось распознать ссылку.\n"
            "Поддерживаются форматы:\n"
            "• <code>https://t.me/channel/123</code>\n"
            "• <code>https://t.me/c/1234567890/123</code>",
            reply_markup=cancel_kb("menu:posts")
        )
        db.close()
        return

    channel_id, message_id = result
    await message.answer("🔄 Получаю информацию о посте...")

    # Ищем в БД
    try:
        linked_posts = crud.get_channel_posts_by_msg(db, channel_id, message_id)
        package_info = ""
        if linked_posts:
            package_lines = []
            for cp in linked_posts:
                pkg = crud.get_package(db, cp.package_id)
                if pkg:
                    package_lines.append(f"  • {format_package_ref(pkg)}")
            if package_lines:
                label = "Пакеты в системе" if len(package_lines) > 1 else "Пакет в системе"
                package_info = f"\n\n📦 <b>{label}:</b>\n" + "\n".join(package_lines)
    finally:
        db.close()

    # Получаем инфо из Telegram через userbot
    post_data = await get_post_info(channel_id, message_id)

    lines = [f"🔍 <b>Пост: {channel_id} / {message_id}</b>"]

    if post_data:
        date_str = post_data["date"].strftime("%d.%m.%Y %H:%M") if post_data.get("date") else "—"
        edit_str = post_data["edit_date"].strftime("%d.%m.%Y %H:%M") if post_data.get("edit_date") else "не редактировался"
        text_preview = (post_data["text"] or "")[:200]
        if len(post_data.get("text", "")) > 200:
            text_preview += "..."

        lines += [
            f"📅 Опубликован: {date_str}",
            f"✏️ Последнее редактирование: {edit_str}",
            f"{'🖼 Есть медиа' if post_data['has_media'] else '📝 Только текст'}",
        ]
        if post_data.get("views"):
            lines.append(f"👁 Просмотров: {post_data['views']}")
        if post_data.get("forwards"):
            lines.append(f"↗️ Репостов: {post_data['forwards']}")
        if text_preview:
            lines.append(f"\n<b>Текст:</b>\n<code>{text_preview}</code>")
    else:
        lines.append("⚠️ Не удалось получить данные через userbot (проверьте права).")

    lines.append(package_info)

    await state.clear()
    await message.answer("\n".join(lines), reply_markup=main_menu_kb())
