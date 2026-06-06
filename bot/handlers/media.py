"""Управление медиа-вложениями к пакетам."""

import logging
from aiogram import Router, F
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.keyboards.admin_kb import (
    locations_kb, packages_kb, media_kb, confirm_kb,
    cancel_kb, main_menu_kb, media_menu_kb
)
from bot.states import AddMedia, DeleteMedia
from bot.utils import admin_only_cb, admin_only, get_admin_info, format_package_ref, format_post_ref, notify_log_chat
from database.models import SessionLocal
from database import crud
from userbot.editor import update_package_posts

logger = logging.getLogger(__name__)
router = Router()

# Буфер для альбомов: media_group_id → [file_id, ...]
_album_buffer: dict[str, list[dict]] = {}


def _package_context(package, posts=None) -> str:
    if not package:
        return "📦 <b>Пакет:</b> не найден"
    lines = [f"📦 <b>Пакет:</b> {format_package_ref(package)}"]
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


# ── Добавить медиа ────────────────────────────────────────────

@router.callback_query(F.data == "media:add")
async def media_add_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    locations = crud.get_locations(db)
    db.close()

    if not locations:
        await callback.answer("Сначала создайте пост!", show_alert=True)
        return

    await state.set_state(AddMedia.choose_location)
    await callback.message.edit_text(
        "📍 Выберите пост:",
        reply_markup=locations_kb(locations, "add_m_loc", back_cb="menu:media")
    )
    await callback.answer()


@router.callback_query(AddMedia.choose_location, F.data.startswith("add_m_loc:"))
async def media_add_location(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    packages = crud.get_packages(db, loc_id)
    db.close()

    if not packages:
        await callback.answer("В посту нет пакетов!", show_alert=True)
        return

    await state.update_data(location_id=loc_id)
    await state.set_state(AddMedia.choose_package)
    await callback.message.edit_text(
        "📦 Выберите пакет:",
        reply_markup=packages_kb(packages, "add_m_pkg", back_cb="menu:media")
    )
    await callback.answer()


@router.callback_query(AddMedia.choose_package, F.data.startswith("add_m_pkg:"))
async def media_add_package(callback: CallbackQuery, state: FSMContext):
    pkg_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    try:
        package = crud.get_package(db, pkg_id)
        posts = crud.get_channel_posts(db, pkg_id)
        context = _package_context(package, posts)
    finally:
        db.close()
    await state.update_data(package_id=pkg_id, package_context=context)
    await state.set_state(AddMedia.receive_media)
    await callback.message.edit_text(
        f"🖼 <b>Добавление медиа</b>\n\n{context}\n\n"
        "Отправьте фото, видео или альбом.\n\n"
        "<i>Медиа будет прикреплено к пакету. Текст поста будет использован как подпись (caption).</i>",
        reply_markup=cancel_kb("menu:media")
    )
    await callback.answer()


@router.message(AddMedia.receive_media, F.photo | F.video | F.document)
async def media_add_receive(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return

    admin_id, admin_username = get_admin_info(message.from_user)
    data = await state.get_data()
    pkg_id = data["package_id"]

    # Определяем тип и file_id
    if message.photo:
        file_id = message.photo[-1].file_id
        file_type = "photo"
    elif message.video:
        file_id = message.video.file_id
        file_type = "video"
    elif message.document:
        file_id = message.document.file_id
        file_type = "document"
    else:
        db.close()
        return

    # Обработка альбомов: буферизуем по media_group_id
    media_group_id = message.media_group_id

    try:
        if media_group_id:
            if media_group_id not in _album_buffer:
                _album_buffer[media_group_id] = []
            _album_buffer[media_group_id].append({
                "file_id": file_id, "file_type": file_type
            })

            # Даём время на получение всех сообщений альбома (0.5с)
            import asyncio
            await asyncio.sleep(0.5)

            # Если мы обрабатываем последнее сообщение альбома — сохраняем
            if _album_buffer.get(media_group_id) and \
               _album_buffer[media_group_id][-1]["file_id"] == file_id:
                items = _album_buffer.pop(media_group_id)
                for item in items:
                    crud.add_media(db, pkg_id, item["file_id"], item["file_type"],
                                   admin_id=admin_id, admin_username=admin_username)
                db.commit()
                count = len(items)
                await _finish_media_add(message, state, db, pkg_id, admin_id, admin_username,
                                        f"✅ Альбом ({count} файлов) прикреплён к пакету!")
                return
            else:
                db.close()
                return
        else:
            crud.add_media(db, pkg_id, file_id, file_type,
                           admin_id=admin_id, admin_username=admin_username)
            db.commit()
            await _finish_media_add(message, state, db, pkg_id, admin_id, admin_username,
                                    f"✅ Медиа (<b>{file_type}</b>) прикреплено к пакету!")

    except Exception as e:
        db.rollback()
        db.close()
        await message.answer(f"❌ Ошибка: {e}", reply_markup=main_menu_kb())
        await state.clear()


async def _finish_media_add(message: Message, state: FSMContext, db,
                             pkg_id: int, admin_id, admin_username, success_text: str):
    try:
        package = crud.get_package(db, pkg_id)
        db.refresh(package)
        channel_posts = crud.get_channel_posts(db, pkg_id)
    finally:
        db.close()

    await state.clear()
    await message.answer(success_text, reply_markup=media_menu_kb())

    if channel_posts:
        await update_package_posts(package, channel_posts)


# ── Список медиа ──────────────────────────────────────────────

@router.callback_query(F.data == "media:list")
async def media_list_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    locations = crud.get_locations(db)
    db.close()

    await state.set_state(AddMedia.choose_location)
    await callback.message.edit_text(
        "📍 Выберите пост:",
        reply_markup=locations_kb(locations, "ml_loc", back_cb="menu:media")
    )
    await callback.answer()


@router.callback_query(AddMedia.choose_location, F.data.startswith("ml_loc:"))
async def media_list_location(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    packages = crud.get_packages(db, loc_id)
    db.close()
    await state.update_data(location_id=loc_id)
    await state.set_state(AddMedia.choose_package)
    await callback.message.edit_text(
        "📦 Выберите пакет:",
        reply_markup=packages_kb(packages, "ml_pkg", back_cb="menu:media")
    )
    await callback.answer()


@router.callback_query(AddMedia.choose_package, F.data.startswith("ml_pkg:"))
async def media_list_package(callback: CallbackQuery, state: FSMContext):
    pkg_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    try:
        package = crud.get_package(db, pkg_id)
        posts = crud.get_channel_posts(db, pkg_id)
        media_list = crud.get_media(db, pkg_id)
        context = _package_context(package, posts)
    finally:
        db.close()

    if not media_list:
        await callback.answer("К этому пакету нет медиа!", show_alert=True)
        return

    type_icons = {"photo": "🖼", "video": "🎬", "document": "📄"}
    lines = [f"🖼 <b>Медиа пакета</b>\n\n{context}\n"]
    for m in media_list:
        icon = type_icons.get(m.file_type, "📎")
        lines.append(f"{m.position + 1}. {icon} {m.file_type} — ID: <code>{m.file_id[:20]}...</code>")

    await state.clear()
    await callback.message.edit_text("\n".join(lines), reply_markup=media_menu_kb())
    await callback.answer()


# ── Удалить медиа ─────────────────────────────────────────────

@router.callback_query(F.data == "media:delete")
async def media_delete_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    locations = crud.get_locations(db)
    db.close()

    await state.set_state(DeleteMedia.choose_location)
    await callback.message.edit_text(
        "📍 Выберите пост:",
        reply_markup=locations_kb(locations, "dm_loc", back_cb="menu:media")
    )
    await callback.answer()


@router.callback_query(DeleteMedia.choose_location, F.data.startswith("dm_loc:"))
async def media_delete_location(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    packages = crud.get_packages(db, loc_id)
    db.close()
    await state.update_data(location_id=loc_id)
    await state.set_state(DeleteMedia.choose_package)
    await callback.message.edit_text(
        "📦 Выберите пакет:",
        reply_markup=packages_kb(packages, "dm_pkg", back_cb="menu:media")
    )
    await callback.answer()


@router.callback_query(DeleteMedia.choose_package, F.data.startswith("dm_pkg:"))
async def media_delete_package(callback: CallbackQuery, state: FSMContext):
    pkg_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    try:
        package = crud.get_package(db, pkg_id)
        posts = crud.get_channel_posts(db, pkg_id)
        media_list = crud.get_media(db, pkg_id)
        context = _package_context(package, posts)
    finally:
        db.close()

    if not media_list:
        await callback.answer("К пакету нет медиа!", show_alert=True)
        return

    await state.update_data(package_id=pkg_id, package_context=context)
    await state.set_state(DeleteMedia.choose_media)
    await callback.message.edit_text(
        f"🗑 <b>Удаление медиа</b>\n\n{context}\n\nВыберите медиа для удаления:",
        reply_markup=media_kb(media_list, "dm_item", back_cb="menu:media")
    )
    await callback.answer()


@router.callback_query(DeleteMedia.choose_media, F.data.startswith("dm_item:"))
async def media_delete_confirm(callback: CallbackQuery, state: FSMContext):
    media_id = int(callback.data.split(":")[1])
    data = await state.get_data()
    await state.update_data(media_id=media_id)
    await state.set_state(DeleteMedia.confirm)
    await callback.message.edit_text(
        f"⚠️ <b>Удалить это медиа?</b>\n\n{data.get('package_context', '')}",
        reply_markup=confirm_kb(f"dm_confirm:{media_id}", "menu:media")
    )
    await callback.answer()


@router.callback_query(DeleteMedia.confirm, F.data.startswith("dm_confirm:"))
async def media_delete_do(callback: CallbackQuery, state: FSMContext):
    media_id = int(callback.data.split(":")[1])
    admin_id, admin_username = get_admin_info(callback.from_user)
    data = await state.get_data()
    pkg_id = data.get("package_id")

    db = SessionLocal()
    try:
        crud.delete_media(db, media_id, admin_id=admin_id, admin_username=admin_username)
        package = crud.get_package(db, pkg_id)
        location = crud.get_location(db, data["location_id"]) if data.get("location_id") else None
        db.commit()
        db.refresh(package)
        await notify_log_chat(
            callback.bot,
            f"🖼 [{admin_username or admin_id}] удалил медиа пакета "
            f"{format_package_ref(package, location)}"
        )
        channel_posts = crud.get_channel_posts(db, pkg_id)

        await state.clear()
        await callback.message.edit_text("✅ Медиа удалено.", reply_markup=media_menu_kb())

        if channel_posts:
            await update_package_posts(package, channel_posts)

    except Exception as e:
        db.rollback()
        await callback.message.edit_text(f"❌ Ошибка: {e}", reply_markup=media_menu_kb())
    finally:
        db.close()
    await callback.answer()
