"""Хендлеры: посты, пакеты. С предпросмотром, логированием, кнопками назад."""

import asyncio
import html
import logging
import re

from aiogram import Router, F
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from datetime import datetime

from bot.keyboards.admin_kb import (
    locations_kb, packages_kb, channel_posts_kb, confirm_kb,
    cancel_kb, main_menu_kb, template_part_kb, skip_kb,
    locations_menu_kb, packages_menu_kb, posts_menu_kb,
    preview_confirm_kb, post_link_or_manual_kb,
    location_card_kb, location_card_partners_kb, location_card_posts_kb,
)
from bot.states import (
    AddLocation, AddPackage, EditTemplate, BindPost, UnbindPost,
    DeleteLocation, DeletePackage, MovePackage, SetPackageAdmin,
    BindLocationPost, MovePartner, UpdateStartDate, PartnerAppearance,
    EditPackageAutoText, ToggleHiddenPartner, UnbindPackageFromLocation,
)
from bot.utils import (
    admin_only_cb, admin_only, get_admin_info, parse_post_link,
    notify_log_chat, format_package_ref, format_post_ref, make_post_link
)
from database.models import SessionLocal
from database import crud
from userbot.editor import (
    update_package_posts, update_package_posts_detailed,
    build_post_text, validate_html_custom_emojis,
)
from userbot.custom_emoji import (
    format_invalid_custom_emojis_html,
    merge_invalid_custom_emojis,
)

router = Router()
logger = logging.getLogger(__name__)

TG_EMOJI_RE = re.compile(r'<tg-emoji\s+emoji-id="[^"]+">(.*?)</tg-emoji>')
CURRENT_TEXT_PREVIEW_LIMIT = 1200
REFRESH_REPORT_LIMIT = 3900


async def _auto_sync_if_configured(db, bot, affected_package_ids: set[int] | None = None):
    """Автоматическая синхронизация с PG, если настроена. Обновляет посты."""
    from config import PG_DATABASE_URL
    if not PG_DATABASE_URL:
        return
    import asyncio
    from database.postgres_sync import sync_partners_from_pg
    try:
        def run_sync():
            sync_db = SessionLocal()
            try:
                return sync_partners_from_pg(sync_db)
            finally:
                sync_db.close()

        loop = asyncio.get_event_loop()
        res = await loop.run_in_executor(None, run_sync)
        if res.get("error"):
            logger.warning(f"Auto PG sync error: {res['error']}")
            return
        db.expire_all()
        pkg_ids = res.get("affected_package_ids") or []
        if affected_package_ids:
            pkg_ids = list(set(pkg_ids) | affected_package_ids)
        for pkg_id in pkg_ids:
            package = crud.get_package(db, pkg_id)
            if not package:
                continue
            db.refresh(package)
            channel_posts = crud.get_channel_posts(db, pkg_id)
            if channel_posts:
                await update_package_posts(package, channel_posts)
    except Exception as e:
        logger.warning(f"Auto PG sync exception: {e}")


def _bind_package_id_button() -> list[list[InlineKeyboardButton]]:
    return [[InlineKeyboardButton(
        text="🔢 Ввести ID пакетов PostgreSQL",
        callback_data="bind_pkg_by_id",
    )]]


def _location_packages_panel_kb(location_id: int, packages) -> InlineKeyboardMarkup:
    rows = []
    if packages:
        rows.append([InlineKeyboardButton(
            text="🔗 Привязать пост к пакетам",
            callback_data=f"loc_bind_post:{location_id}",
        )])
    rows.append([InlineKeyboardButton(
        text="📎 Прикрепить существующий пакет",
        callback_data=f"loc_pkg_attach:{location_id}",
    )])
    rows.append([InlineKeyboardButton(
        text="🔢 Ввести ID пакетов PostgreSQL",
        callback_data=f"bind_pkg_by_id_loc:{location_id}",
    )])
    for pkg in packages:
        rows.append([
            InlineKeyboardButton(
                text=f"{pkg.emoji} {pkg.name} (ID {pkg.source_pg_id or pkg.id})",
                callback_data=f"pkg_panel:{pkg.id}",
            ),
            InlineKeyboardButton(
                text="❌",
                callback_data=f"loc_unbind_pkg:{location_id}:{pkg.id}",
            ),
        ])
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=f"loc_open:{location_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _attach_packages_kb(packages: list, target_location_id: int) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(
            text=f"{pkg.emoji} {pkg.name} (ID {pkg.source_pg_id or pkg.id})",
            callback_data=f"attach_pkg:{pkg.id}",
        )]
        for pkg in packages
    ]
    rows.append([InlineKeyboardButton(text="⬅️ Назад к посту", callback_data=f"loc_open:{target_location_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _package_panel_kb(package_id: int, location_id: int | None) -> InlineKeyboardMarkup:
    loc_back = f"card_pkgs:{location_id}" if location_id else "location:list"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👥 Партнёры", callback_data=f"pkgact:partners:{package_id}")],
        [InlineKeyboardButton(text="📝 Авто-текст пакета", callback_data=f"pkgact:auto_text:{package_id}")],
        [InlineKeyboardButton(text="⬅️ Назад к пакетам", callback_data=loc_back)],
    ])


def _partner_move_label(partner) -> str:
    username = (partner.username or "").strip()
    display_name = (getattr(partner, "display_name", None) or "").strip()
    name = username if username and not username.lstrip("@").isdigit() else display_name or username or "без имени"
    if username and not name.startswith("@") and not username.lstrip("@").isdigit():
        name = f"@{username.lstrip('@')}"
    account_id = partner.telegram_id or username.lstrip("@") or partner.id
    return f"{name} | ID {account_id}"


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


def _flat_location_partner_rows(db, location_id: int):
    """Плоский список (partner, package) для всех пакетов в посте (локации), упорядочен по position."""
    if location_id == 0:
        # 0 — пакеты без привязки
        package_ids = [row[0] for row in db.query(crud.Package.id).all()
                       if not crud.get_package_location_ids(db, row[0])]
        packages = [db.query(crud.Package).get(pid) for pid in package_ids]
    else:
        packages = crud.get_packages(db, location_id)
    rows = []
    for package in packages:
        for partner in crud.get_partners(db, package.id):
            rows.append((partner, package))
    return sorted(
        rows,
        key=lambda item: (
            not item[0].is_long_term,
            item[0].position,
            item[0].id,
        ),
    )


def _active_location_partners(db, location_id: int):
    return sorted(
        (partner for partner in crud.get_partners_in_location(db, location_id) if partner.is_active),
        key=lambda partner: (
            not partner.is_long_term,
            partner.position,
            partner.id,
        ),
    )


def _paginate_lines_by_chars(items_with_idx: list[tuple[int, str]], header: str, page: int, per_page_chars: int = 3800):
    """Разбивает список (idx, line) на страницы по длине текста. Возвращает (page_lines, total_pages)."""
    pages: list[list[tuple[int, str]]] = []
    current: list[tuple[int, str]] = []
    current_size = len(header) + 1
    for idx, line in items_with_idx:
        line_size = len(line) + 1
        if current and current_size + line_size > per_page_chars:
            pages.append(current)
            current = [(idx, line)]
            current_size = line_size
        else:
            current.append((idx, line))
            current_size += line_size
    if current:
        pages.append(current)
    if not pages:
        pages = [[]]
    total_pages = len(pages)
    page = max(0, min(page, total_pages - 1))
    return pages[page], total_pages


def _location_partner_order_text(rows, selected_partner_id: int | None = None, limit: int = 3300) -> tuple[str, int]:
    items = []
    for idx, (partner, _package) in enumerate(rows, 1):
        marker = " 👈" if partner.id == selected_partner_id else ""
        items.append((idx, f"{idx}. {_partner_move_label(partner)}{marker}"))
    text = "\n".join(line for _, line in items) if items else "(нет партнёров)"
    if len(text) <= limit:
        return text, len(items)
    trimmed = []
    size = 0
    for _, line in items:
        if size + len(line) + 1 > limit:
            break
        trimmed.append(line)
        size += len(line) + 1
    hidden = len(items) - len(trimmed)
    trimmed.append(f"... ещё {hidden}. Для быстрого выбора отправьте ID партнёра.")
    return "\n".join(trimmed), len(items)


def _location_partners_list_page(loc, rows, page: int = 0) -> tuple[str, int]:
    """Страница списка «Все партнёры». Возвращает (text, total_pages). Номера с 1."""
    header = f"📍 <b>{loc.emoji} {loc.name}</b> — Все партнёры\n"
    items: list[tuple[int, str]] = []
    for idx, (partner, _package) in enumerate(rows, 1):
        status = "✅" if partner.is_active else "❌"
        days = ""
        if partner.end_date:
            delta = (partner.end_date - datetime.utcnow().date()).days
            days = f" ({delta}д)" if delta > 0 else " (истёк)"
        items.append((idx, f"{idx}. {status} {_partner_move_label(partner)}{days}"))
    page_lines, total_pages = _paginate_lines_by_chars(items, header, page)
    if not page_lines:
        return "Нет партнёров.", 1
    text = header + "\n" + "\n".join(line for _, line in page_lines)
    return text, total_pages


def _template_text_preview(text: str) -> str:
    preview = TG_EMOJI_RE.sub(r"\1", text or "")
    preview = re.sub(r"</?(?:b|strong|i|em|u|s|strike|del|code|pre)>", "", preview)
    preview = re.sub(r'<a\s+href="[^"]*">(.*?)</a>', r"\1", preview)
    preview = re.sub(r"<[^>]+>", "", preview)
    if len(preview) > CURRENT_TEXT_PREVIEW_LIMIT:
        preview = preview[:CURRENT_TEXT_PREVIEW_LIMIT - 3].rstrip() + "..."
    return html.escape(preview)


def _package_posts_context(package, posts) -> str:
    if not package:
        return "📦 <b>Пакет:</b> не найден"
    lines = [f"📦 <b>Пакет:</b> {format_package_ref(package)}"]
    if not posts:
        lines.append("📌 <b>Привязанные посты:</b> нет")
        return "\n".join(lines)

    lines.append("📌 <b>Привязанные посты:</b>")
    for post in posts[:10]:
        media_mark = " 🖼" if post.has_media else ""
        lines.append(f"• {format_post_ref(post.channel_id, post.message_id)}{media_mark}")
    if len(posts) > 10:
        lines.append(f"• ... ещё {len(posts) - 10}")
    return "\n".join(lines)


def _append_limited_report_line(lines: list[str], line: str, limit: int = REFRESH_REPORT_LIMIT) -> bool:
    current_len = sum(len(item) + 1 for item in lines)
    if current_len + len(line) + 1 > limit:
        return False
    lines.append(line)
    return True


# ════════════════════════════════════════════════════════════
# ЛОКАЦИИ
# ════════════════════════════════════════════════════════════

@router.callback_query(F.data == "location:add")
async def location_add_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    db.close()
    await state.set_state(AddLocation.enter_name)
    await callback.message.edit_text(
        "📍 Введите название нового поста:",
        reply_markup=cancel_kb("menu:locations")
    )
    await callback.answer()


@router.message(AddLocation.enter_name)
async def location_add_name(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    db.close()
    await state.update_data(name=message.text.strip())
    await _save_location(message, state, message.from_user)


@router.callback_query(AddLocation.enter_emoji, F.data == "skip")
async def location_add_emoji_skip(callback: CallbackQuery, state: FSMContext):
    await state.update_data(emoji="📍")
    await _save_location(callback.message, state, callback.from_user)
    await callback.answer()


@router.message(AddLocation.enter_emoji)
async def location_add_emoji(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    db.close()
    await state.update_data(emoji=message.text.strip())
    await _save_location(message, state, message.from_user)


async def _save_location(message: Message, state: FSMContext, user):
    admin_id, admin_username = get_admin_info(user)
    data = await state.get_data()
    db = SessionLocal()
    try:
        loc = crud.create_location(db, data["name"], data.get("emoji", "📍"),
                                   admin_id=admin_id, admin_username=admin_username)
        db.commit()
        await state.clear()
        await notify_log_chat(message.bot, f"📍 [{admin_username or admin_id}] создал пост {loc.emoji} {loc.name}")
        await message.answer(
            f"✅ Пост <b>{loc.name}</b> создан.",
            reply_markup=locations_menu_kb()
        )
    except Exception as e:
        db.rollback()
        await message.answer(f"❌ Ошибка: {e}", reply_markup=locations_menu_kb())
    finally:
        db.close()


@router.callback_query(F.data == "location:list")
async def location_list(callback: CallbackQuery):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    try:
        locations = crud.get_locations(db)
        lines = ["📍 <b>Посты:</b>\nВыберите пост, дальше все действия будут внутри него.\n"]
        for loc in locations:
            lines.append(f"{loc.emoji} <b>{loc.name}</b> — {len(loc.packages)} пакет(ов)")
        if not locations:
            lines.append("Постов нет.")
        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=f"{loc.emoji} {loc.name}", callback_data=f"loc_open:{loc.id}")]
            for loc in locations
        ] + [[InlineKeyboardButton(text="⬅️ Назад", callback_data="menu:locations")]])
    finally:
        db.close()
    await callback.message.edit_text("\n".join(lines), reply_markup=keyboard)
    await callback.answer()


@router.callback_query(F.data.startswith("loc_open:"))
async def location_open(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    try:
        loc = crud.get_location(db, loc_id)
        if not loc:
            await callback.answer("Пост не найден.", show_alert=True)
            return
        packages = crud.get_packages(db, loc_id)
        all_posts = crud.get_location_channel_posts(db, loc_id)
        unique_posts = list({(cp.channel_id, cp.message_id): cp for cp in all_posts}.values())
        partners_total = sum(len(pkg.partners) for pkg in packages)
        partners_active = sum(sum(1 for p in pkg.partners if p.is_active) for pkg in packages)
        await state.update_data(location_id=loc_id)
        await callback.message.edit_text(
            f"📍 <b>{loc.emoji} {loc.name}</b>\n\n"
            f"📦 Пакетов: <b>{len(packages)}</b>\n"
            f"👥 Партнёров: <b>{partners_active}</b> активных / <b>{partners_total}</b> всего\n"
            f"📌 Постов канала: <b>{len(unique_posts)}</b>",
            reply_markup=location_card_kb(loc_id, len(packages), len(unique_posts), partners_active, partners_total)
        )
    finally:
        db.close()
    await callback.answer()


@router.callback_query(F.data.startswith("card_pkgs:"))
async def card_packages(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    try:
        loc = crud.get_location(db, loc_id)
        if not loc:
            await callback.answer("Пост не найден.", show_alert=True)
            return
        packages = crud.get_packages(db, loc_id)
        await callback.message.edit_text(
            f"📍 <b>{loc.emoji} {loc.name}</b> — Пакеты\n\n"
            + ("\n".join(f"• {pkg.emoji} {pkg.name} (ID {pkg.source_pg_id or pkg.id})" for pkg in packages) if packages else "Пока нет пакетов."),
            reply_markup=_location_packages_panel_kb(loc_id, packages)
        )
    finally:
        db.close()
    await callback.answer()


@router.callback_query(F.data.startswith("card_posts:"))
async def card_posts(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    try:
        loc = crud.get_location(db, loc_id)
        if not loc:
            await callback.answer("Пост не найден.", show_alert=True)
            return
        packages = crud.get_packages(db, loc_id)
        all_posts = crud.get_location_channel_posts(db, loc_id)
        unique_posts = list({(cp.channel_id, cp.message_id): cp for cp in all_posts}.values())
        await callback.message.edit_text(
            f"📍 <b>{loc.emoji} {loc.name}</b> — Посты канала\n\n"
            + (f"Привязано постов: {len(unique_posts)}" if unique_posts else "Пока нет привязанных постов."),
            reply_markup=location_card_posts_kb(loc_id, unique_posts)
        )
    finally:
        db.close()
    await callback.answer()


@router.callback_query(F.data.startswith("cp_view:"))
async def card_post_view(callback: CallbackQuery, state: FSMContext):
    parts = callback.data.split(":")
    loc_id = int(parts[1])
    post_id = int(parts[2])
    db = SessionLocal()
    try:
        post = db.query(crud.ChannelPost).get(post_id)
        if not post:
            await callback.answer("Пост не найден.", show_alert=True)
            return
        post_link = make_post_link(post.channel_id, post.message_id)
        await callback.message.edit_text(
            f"📌 <b>{post.channel_id}</b> / <b>{post.message_id}</b>\n"
            f"🖼 Медиа: {'да' if post.has_media else 'нет'}\n\n"
            f"🔗 {post_link or 'ссылка недоступна'}",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="❌ Отвязать", callback_data=f"cp_unbind:{loc_id}:{post_id}")],
                [InlineKeyboardButton(text="⬅️ Назад", callback_data=f"card_posts:{loc_id}")],
            ])
        )
    finally:
        db.close()
    await callback.answer()


@router.callback_query(F.data.startswith("cp_unbind:"))
async def card_post_unbind(callback: CallbackQuery, state: FSMContext):
    parts = callback.data.split(":")
    loc_id = int(parts[1])
    post_id = int(parts[2])
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    try:
        post = db.query(crud.ChannelPost).get(post_id)
        if not post:
            await callback.answer("Пост уже отвязан.", show_alert=True)
            return
        channel_id = post.channel_id
        message_id = post.message_id
        packages = crud.get_packages(db, loc_id)
        unbound = 0
        for pkg in packages:
            cp = crud.get_channel_posts_by_msg(db, channel_id, message_id)
            for p in cp:
                if p.package_id == pkg.id:
                    crud.remove_channel_post(db, p.id, admin_id=callback.from_user.id,
                                            admin_username=f"@{callback.from_user.username}" if callback.from_user.username else None)
                    unbound += 1
        db.commit()
        for pkg in packages:
            remaining = crud.get_channel_posts(db, pkg.id)
            if remaining:
                await update_package_posts(pkg, remaining)
        await callback.answer(f"✅ Пост отвязан из {unbound} пакетов.", show_alert=False)
        admin_username = f"@{callback.from_user.username}" if callback.from_user.username else None
        loc = crud.get_location(db, loc_id)
        loc_name = f"{loc.emoji} {loc.name}".strip() if loc else f"ID {loc_id}"
        await notify_log_chat(
            callback.bot,
            f"🔌 [{admin_username or callback.from_user.id}] отвязал пост {format_post_ref(channel_id, message_id)} "
            f"от поста {loc_name} (из {unbound} пакетов)"
        )
        all_posts = crud.get_location_channel_posts(db, loc_id)
        unique_posts = list({(cp.channel_id, cp.message_id): cp for cp in all_posts}.values())
        loc = crud.get_location(db, loc_id)
        await callback.message.edit_text(
            f"📍 <b>{loc.emoji} {loc.name}</b> — Посты канала\n\n"
            + (f"Привязано постов: {len(unique_posts)}" if unique_posts else "Пока нет привязанных постов."),
            reply_markup=location_card_posts_kb(loc_id, unique_posts)
        )
    finally:
        db.close()


@router.callback_query(F.data.startswith("card_partners:"))
async def card_partners(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    await state.clear()
    db = SessionLocal()
    try:
        loc = crud.get_location(db, loc_id)
        if not loc:
            await callback.answer("Пост не найден.", show_alert=True)
            return
        packages = crud.get_packages(db, loc_id)
        lines = []
        for pkg in packages:
            partners = crud.get_partners(db, pkg.id)
            active = sum(1 for p in partners if p.is_active)
            lines.append(f"• {pkg.emoji} {pkg.name}: {active}/{len(partners)}")
        await callback.message.edit_text(
            f"📍 <b>{loc.emoji} {loc.name}</b> — Партнёры\n\n"
            + ("\n".join(lines) if lines else "Нет пакетов."),
            reply_markup=location_card_partners_kb(loc_id)
        )
    finally:
        db.close()
    await callback.answer()


@router.callback_query(F.data.startswith("cp_all:"))
async def card_partners_all(callback: CallbackQuery, state: FSMContext):
    parts = callback.data.split(":")
    loc_id = int(parts[1])
    page = int(parts[2]) if len(parts) > 2 else 0
    db = SessionLocal()
    try:
        loc = crud.get_location(db, loc_id)
        if not loc:
            await callback.answer("Пост не найден.", show_alert=True)
            return
        rows = _flat_location_partner_rows(db, loc_id)
        text, total_pages = _location_partners_list_page(loc, rows, page)
        nav = []
        if total_pages > 1:
            if page > 0:
                nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"cp_all:{loc_id}:{page - 1}"))
            nav.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
            if page < total_pages - 1:
                nav.append(InlineKeyboardButton(text="➡️", callback_data=f"cp_all:{loc_id}:{page + 1}"))
        rows_kb = []
        if nav:
            rows_kb.append(nav)
        rows_kb.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=f"card_partners:{loc_id}")])
        await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows_kb))
    finally:
        db.close()
    await callback.answer()


@router.callback_query(F.data.startswith("cp_hide:"))
async def card_partner_hide(callback: CallbackQuery, state: FSMContext):
    parts = callback.data.split(":")
    loc_id = int(parts[1])
    partner_id = int(parts[2])
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    try:
        partner = crud.get_partner(db, partner_id)
        if not partner:
            await callback.answer("Партнёр не найден.", show_alert=True)
            return
        if partner.is_hidden:
            await callback.answer("Партнёр уже скрыт.", show_alert=True)
            return
        partner = crud.toggle_partner_hidden(
            db, partner_id,
            admin_id=callback.from_user.id,
            admin_username=f"@{callback.from_user.username}" if callback.from_user.username else None,
        )
        db.commit()
        await notify_log_chat(
            callback.bot,
            f"🙈 [{callback.from_user.username or callback.from_user.id}] скрыл партнера {partner.username}"
        )
        db.refresh(partner)
        pkg = crud.get_package(db, partner.package_id)
        if pkg:
            db.refresh(pkg)
            channel_posts = crud.get_channel_posts(db, pkg.id)
            if channel_posts:
                await update_package_posts(pkg, channel_posts)

        # Обновляем список с актуальными эмодзи
        rows = [
            row for row in _flat_location_partner_rows(db, loc_id)
            if not row[0].is_hidden
        ]
        data = await state.get_data()
        page = data.get("hide_page", 0)
        button_items = []
        for idx, (p, _pkg) in enumerate(rows):
            label = f"👤 {_partner_move_label(p)}"
            button_items.append((idx, label))
        page_items, total_pages = _paginate_lines_by_chars(
            button_items, header="", page=page, per_page_chars=3800,
        )
        page_partner_objs = [rows[idx] for idx, _ in page_items]
        buttons = [
            [InlineKeyboardButton(
                text=f"👤 {_partner_move_label(p)}",
                callback_data=f"cp_hide:{loc_id}:{p.id}"
            )]
            for p, _pkg in page_partner_objs
        ]
        nav = []
        if total_pages > 1:
            if page > 0:
                nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"cp_hide_start:{loc_id}:{page - 1}"))
            nav.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
            if page < total_pages - 1:
                nav.append(InlineKeyboardButton(text="➡️", callback_data=f"cp_hide_start:{loc_id}:{page + 1}"))
            buttons.append(nav)
        buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=f"card_partners:{loc_id}")])
        await callback.message.edit_text(
            "🙈 <b>Скрыть партнёра</b>\n\n"
            f"✅ {partner.username} — скрыт",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons)
        )
    finally:
        db.close()
    await callback.answer()


@router.callback_query(F.data.startswith("cp_hide_start:"))
async def card_partner_hide_start(callback: CallbackQuery, state: FSMContext):
    parts = callback.data.split(":")
    loc_id = int(parts[1])
    page = int(parts[2]) if len(parts) > 2 else 0
    db = SessionLocal()
    try:
        rows = [
            row for row in _flat_location_partner_rows(db, loc_id)
            if not row[0].is_hidden
        ]
        if not rows:
            await callback.answer("Нет партнёров.", show_alert=True)
            return

        button_items: list[tuple[int, str]] = []
        for idx, (partner, _pkg) in enumerate(rows):
            label = f"👤 {_partner_move_label(partner)}"
            button_items.append((idx, label))

        page_items, total_pages = _paginate_lines_by_chars(
            button_items, header="", page=page, per_page_chars=3800,
        )
        page_partner_objs = [rows[idx] for idx, _ in page_items]
        buttons = [
            [InlineKeyboardButton(
                text=f"👤 {_partner_move_label(p)}",
                callback_data=f"cp_hide:{loc_id}:{p.id}"
            )]
            for p, _pkg in page_partner_objs
        ]
        nav = []
        if total_pages > 1:
            if page > 0:
                nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"cp_hide_start:{loc_id}:{page - 1}"))
            nav.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
            if page < total_pages - 1:
                nav.append(InlineKeyboardButton(text="➡️", callback_data=f"cp_hide_start:{loc_id}:{page + 1}"))
            buttons.append(nav)
        buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=f"card_partners:{loc_id}")])

        await state.update_data(location_id=loc_id, hide_loc_id=loc_id, hide_page=page)
        await state.set_state(ToggleHiddenPartner.hide_partner)
        await callback.message.edit_text(
            "🙈 <b>Скрыть партнёра</b>\n\n"
            "Нажмите на партнёра или отправьте его ID / @username:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons)
        )
    finally:
        db.close()
    await callback.answer()


@router.message(ToggleHiddenPartner.hide_partner)
async def card_partner_hide_find_by_id(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    text = (message.text or "").strip()
    data = await state.get_data()
    loc_id = data.get("hide_loc_id", 0)
    back_cb = f"card_partners:{loc_id}"
    try:
        packages = crud.get_packages_no_location(db) if loc_id == 0 else crud.get_packages(db, loc_id)
        candidates = []
        for pkg in packages:
            candidates.extend(crud.get_partners(db, pkg.id))
        matches = _find_partners(candidates, text)
        if not matches:
            await message.answer(
                "❌ Партнёр с таким ID или username не найден.",
                reply_markup=cancel_kb(back_cb),
            )
            return
        if len(matches) > 1:
            buttons = []
            for partner in matches:
                pkg = crud.get_package(db, partner.package_id)
                pkg_name = pkg.name if pkg else f"ID {partner.package_id}"
                buttons.append([InlineKeyboardButton(
                    text=f"👤 {partner.username} — {pkg_name}",
                    callback_data=f"cp_hide:{loc_id}:{partner.id}",
                )])
            buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=back_cb)])
            await message.answer(
                "Найдено несколько записей. Выберите нужную:",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
            )
            return
        partner = matches[0]
        admin_id, admin_username = get_admin_info(message.from_user)
        crud.toggle_partner_hidden(db, partner.id, admin_id=admin_id, admin_username=admin_username)
        db.commit()
        await message.answer(
            f"✅ Партнёр <b>{partner.username}</b> скрыт.",
            reply_markup=cancel_kb(back_cb),
        )
        await notify_log_chat(
            message.bot,
            f"🙈 [{admin_username or admin_id}] скрыл партнера {partner.username}"
        )
        db.refresh(partner)
        pkg = crud.get_package(db, partner.package_id)
        if pkg:
            db.refresh(pkg)
            channel_posts = crud.get_channel_posts(db, pkg.id)
            if channel_posts:
                await update_package_posts(pkg, channel_posts)
    finally:
        db.close()


@router.callback_query(F.data.startswith("cp_hidden_list:"))
async def card_hidden_list(callback: CallbackQuery, state: FSMContext):
    parts = callback.data.split(":")
    loc_id = int(parts[1])
    page = int(parts[2]) if len(parts) > 2 else 0
    db = SessionLocal()
    try:
        packages = crud.get_packages_no_location(db) if loc_id == 0 else crud.get_packages(db, loc_id)
        rows = []
        for pkg in packages:
            for p in crud.get_hidden_partners(db, pkg.id):
                rows.append((p, pkg))
        rows.sort(key=lambda x: (not x[0].is_long_term, x[0].position, x[0].id))

        if not rows:
            await callback.answer("Нет скрытых партнёров.", show_alert=True)
            return

        button_items = []
        for idx, (p, pkg) in enumerate(rows):
            label = f"🙈 {p.username} ({pkg.name})"
            button_items.append((idx, label))

        page_items, total_pages = _paginate_lines_by_chars(
            button_items, header="", page=page, per_page_chars=3800,
        )
        page_objs = [rows[idx] for idx, _ in page_items]
        buttons = [
            [InlineKeyboardButton(
                text=f"🙈 {p.username} ({pkg.name})",
                callback_data=f"cp_unhide:{loc_id}:{p.id}"
            )]
            for p, pkg in page_objs
        ]
        nav = []
        if total_pages > 1:
            if page > 0:
                nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"cp_hidden_list:{loc_id}:{page - 1}"))
            nav.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
            if page < total_pages - 1:
                nav.append(InlineKeyboardButton(text="➡️", callback_data=f"cp_hidden_list:{loc_id}:{page + 1}"))
            buttons.append(nav)
        buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=f"card_partners:{loc_id}")])

        await state.update_data(hidden_loc_id=loc_id, hidden_page=page)
        await state.set_state(ToggleHiddenPartner.search_hidden)
        await callback.message.edit_text(
            f"🙈 <b>Скрытые партнёры</b> — {len(rows)} шт.\n\n"
            "Нажмите чтобы показать, или отправьте ID / @username:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons)
        )
    finally:
        db.close()
    await callback.answer()


@router.message(ToggleHiddenPartner.search_hidden)
async def card_hidden_find_by_id(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    text = (message.text or "").strip()
    data = await state.get_data()
    loc_id = data.get("hidden_loc_id", 0)
    try:
        packages = crud.get_packages_no_location(db) if loc_id == 0 else crud.get_packages(db, loc_id)
        all_hidden = []
        for pkg in packages:
            for p in crud.get_hidden_partners(db, pkg.id):
                all_hidden.append(p)

        matches = _find_partners(all_hidden, text)
        if not matches:
            await message.answer(
                "❌ Скрытый партнёр с таким ID или username не найден.",
                reply_markup=cancel_kb(f"card_partners:{loc_id}"),
            )
            return
        if len(matches) > 1:
            buttons = []
            for partner in matches:
                pkg = crud.get_package(db, partner.package_id)
                pkg_name = pkg.name if pkg else f"ID {partner.package_id}"
                buttons.append([InlineKeyboardButton(
                    text=f"🙈 {partner.username} ({pkg_name})",
                    callback_data=f"cp_unhide:{loc_id}:{partner.id}",
                )])
            buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=f"card_partners:{loc_id}")])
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
        remaining = sum(len(crud.get_hidden_partners(db, p.id)) for p in packages)
        await message.answer(
            f"✅ Партнёр <b>{partner.username}</b> показан.\n"
            f"🙈 Скрытых осталось: {remaining}",
            reply_markup=cancel_kb(f"card_partners:{loc_id}"),
        )
    finally:
        db.close()


@router.callback_query(F.data.startswith("cp_unhide:"))
async def card_unhide_do(callback: CallbackQuery, state: FSMContext):
    parts = callback.data.split(":")
    loc_id = int(parts[1])
    partner_id = int(parts[2])
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    try:
        partner = crud.toggle_partner_hidden(db, partner_id,
                                             admin_id=callback.from_user.id,
                                             admin_username=f"@{callback.from_user.username}" if callback.from_user.username else None)
        if not partner:
            await callback.answer("Партнёр не найден.", show_alert=True)
            return
        db.commit()
        await notify_log_chat(
            callback.bot,
            f"🙈 [{callback.from_user.username or callback.from_user.id}] показал партнера {partner.username}"
        )
        db.refresh(partner)
        pkg = crud.get_package(db, partner.package_id)
        if pkg:
            db.refresh(pkg)
            channel_posts = crud.get_channel_posts(db, pkg.id)
            if channel_posts:
                await update_package_posts(pkg, channel_posts)

        packages = crud.get_packages_no_location(db) if loc_id == 0 else crud.get_packages(db, loc_id)
        rows = []
        for p_pkg in packages:
            for p in crud.get_hidden_partners(db, p_pkg.id):
                rows.append((p, p_pkg))
        rows.sort(key=lambda x: (not x[0].is_long_term, x[0].position, x[0].id))

        if not rows:
            await callback.message.edit_text(
                "✅ Все партнёры показаны. Скрытых нет.",
                reply_markup=cancel_kb(f"card_partners:{loc_id}")
            )
        else:
            button_items = []
            for idx, (p, p_pkg) in enumerate(rows):
                label = f"🙈 {p.username} ({p_pkg.name})"
                button_items.append((idx, label))
            page_items, total_pages = _paginate_lines_by_chars(
                button_items, header="", page=0, per_page_chars=3800,
            )
            page_objs = [rows[idx] for idx, _ in page_items]
            buttons = [
                [InlineKeyboardButton(
                    text=f"🙈 {p.username} ({p_pkg.name})",
                    callback_data=f"cp_unhide:{loc_id}:{p.id}"
                )]
                for p, p_pkg in page_objs
            ]
            buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=f"card_partners:{loc_id}")])
            await callback.message.edit_text(
                f"✅ <b>{partner.username}</b> показан.\n\n"
                f"🙈 Скрытых осталось: {len(rows)}\n\n"
                "Нажмите чтобы показать:",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons)
            )
    finally:
        db.close()
    await callback.answer()


@router.callback_query(F.data.startswith("cp_move:"))
async def card_partner_move_start(callback: CallbackQuery, state: FSMContext):
    parts = callback.data.split(":")
    loc_id = int(parts[1])
    page = int(parts[2]) if len(parts) > 2 else 0
    db = SessionLocal()
    try:
        packages = crud.get_packages(db, loc_id)
        all_partners = []
        for pkg in packages:
            for p in crud.get_partners(db, pkg.id):
                all_partners.append((p, pkg))
        if not all_partners:
            await callback.answer("Нет партнёров.", show_alert=True)
            return
        all_partners.sort(
            key=lambda pp: (
                not pp[0].is_long_term,
                pp[0].position,
                pp[0].id,
            )
        )
        # Пагинация по суммарной длине подписей кнопок — включается только когда
        # общий объём переваливает за лимит (≈ размер текста 3800 символов).
        button_items: list[tuple[int, str]] = []
        for idx, (p, _pkg) in enumerate(all_partners):
            label = f"{'✅' if p.is_active else '❌'} {_partner_move_label(p)}"
            button_items.append((idx, label))
        page_items, total_pages = _paginate_lines_by_chars(
            button_items, header="", page=page, per_page_chars=3800,
        )
        page_partner_objs = [all_partners[idx] for idx, _ in page_items]
        buttons = [
            [InlineKeyboardButton(
                text=f"{'✅' if p.is_active else '❌'} {_partner_move_label(p)}",
                callback_data=f"cpm:{loc_id}:{p.id}"
            )]
            for p, _pkg in page_partner_objs
        ]
        nav = []
        if total_pages > 1:
            if page > 0:
                nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"cp_move:{loc_id}:{page - 1}"))
            nav.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
            if page < total_pages - 1:
                nav.append(InlineKeyboardButton(text="➡️", callback_data=f"cp_move:{loc_id}:{page + 1}"))
            buttons.append(nav)
        buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=f"card_partners:{loc_id}")])
        await state.update_data(location_id=loc_id, package_id=None)
        await state.set_state(MovePartner.choose_partner)
        await callback.message.edit_text(
            "↕️ Выберите партнёра для перемещения или отправьте его ID / @username:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons)
        )
    finally:
        db.close()
    await callback.answer()


@router.callback_query(F.data.startswith("cpm:"))
async def card_partner_move_ask(callback: CallbackQuery, state: FSMContext):
    parts = callback.data.split(":")
    loc_id = int(parts[1])
    partner_id = int(parts[2])
    db = SessionLocal()
    try:
        partner = crud.get_partner(db, partner_id)
        if not partner:
            await callback.answer("Партнёр не найден.", show_alert=True)
            return
        rows = [
            row for row in _flat_location_partner_rows(db, loc_id)
            if row[0].is_long_term == partner.is_long_term
        ]
        order_text, total = _location_partner_order_text(rows, partner_id)
        await state.update_data(partner_id=partner_id, package_id=partner.package_id, location_id=loc_id, global_move=True)
        await state.set_state(MovePartner.enter_position)
        await callback.message.edit_text(
            f"↕️ <b>Перемещение</b> {_partner_move_label(partner)}\n\n"
            f"Текущий порядок:\n{order_text}\n\n"
            f"Введите новую позицию (1 = первый, {total} = последний):",
            reply_markup=cancel_kb(f"card_partners:{loc_id}")
        )
    finally:
        db.close()
    await callback.answer()


@router.callback_query(F.data.startswith("cp_date:"))
async def card_partner_date_start(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    try:
        packages = crud.get_packages(db, loc_id)
        all_partners = []
        for pkg in packages:
            for p in crud.get_partners(db, pkg.id):
                all_partners.append((p, pkg))
        if not all_partners:
            await callback.answer("Нет партнёров.", show_alert=True)
            return
        buttons = [
            [InlineKeyboardButton(
                text=f"{'✅' if p.is_active else '❌'} @{p.username.lstrip('@')} (с {p.start_date.strftime('%m.%Y')})",
                callback_data=f"cpd:{loc_id}:{p.id}"
            )]
            for p, pkg in all_partners
        ]
        buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=f"card_partners:{loc_id}")])
        await callback.message.edit_text(
            "📅 Выберите партнёра для изменения даты или отправьте его ID / @username:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons)
        )
        await state.update_data(location_id=loc_id, package_id=None)
        await state.set_state(UpdateStartDate.choose_partner)
    finally:
        db.close()
    await callback.answer()


@router.callback_query(F.data.startswith("cp_appearance:"))
async def card_partner_appearance_start(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    await state.update_data(
        location_id=loc_id,
        appearance_location_id=loc_id,
        appearance_root_cb=f"card_partners:{loc_id}",
        package_id=None,
    )
    await state.set_state(PartnerAppearance.choose_partner)
    await callback.message.edit_text(
        "🎨 <b>Оформление партнёра</b>\n\n"
        "Отправьте Telegram ID, внутренний ID или <code>@username</code> партнёра:",
        reply_markup=cancel_kb(f"card_partners:{loc_id}"),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("cpd:"))
async def card_partner_date_ask(callback: CallbackQuery, state: FSMContext):
    parts = callback.data.split(":")
    loc_id = int(parts[1])
    partner_id = int(parts[2])
    db = SessionLocal()
    try:
        partner = crud.get_partner(db, partner_id)
        if not partner:
            await callback.answer("Партнёр не найден.", show_alert=True)
            return
        await state.update_data(partner_id=partner_id, package_id=partner.package_id, location_id=loc_id)
        await state.set_state(UpdateStartDate.enter_new_date)
        await callback.message.edit_text(
            f"📅 <b>{partner.username}</b> — текущая дата начала: {partner.start_date.strftime('%m.%Y')}\n\n"
            "Введите новую дату начала (ММ.ГГГГ):",
            reply_markup=cancel_kb(f"card_partners:{loc_id}")
        )
    finally:
        db.close()
    await callback.answer()


@router.callback_query(F.data.startswith("card_template:"))
async def card_template(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    try:
        loc = crud.get_location(db, loc_id)
        if not loc:
            await callback.answer("Пост не найден.", show_alert=True)
            return
        await state.update_data(location_id=loc_id)
        await state.set_state(EditTemplate.choose_part)
        await callback.message.edit_text(
            f"✏️ <b>{loc.emoji} {loc.name}</b> — Оформление поста\n\nЧто редактировать?",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="📝 Шапка поста", callback_data="tpl:header")],
                [InlineKeyboardButton(text="📝 Текст перед новыми", callback_data="tpl:middle")],
                [InlineKeyboardButton(text="📝 Подвал поста", callback_data="tpl:footer")],
                [InlineKeyboardButton(text="🧩 Формат партнёра", callback_data="tpl:partner_template")],
                [InlineKeyboardButton(text="⬅️ Назад", callback_data=f"loc_open:{loc_id}")],
            ])
        )
    finally:
        db.close()
    await callback.answer()


@router.callback_query(F.data.startswith("card_admin:"))
async def card_admin(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    try:
        loc = crud.get_location(db, loc_id)
        if not loc:
            await callback.answer("Пост не найден.", show_alert=True)
            return
        await state.update_data(location_id=loc_id)
        await state.set_state(SetPackageAdmin.enter_location_admin_id)
        current = f"<code>{loc.notification_admin_id}</code>" if loc.notification_admin_id else "не назначен"
        await callback.message.edit_text(
            f"🔔 <b>{loc.emoji} {loc.name}</b>\n\n"
            f"Текущий получатель: {current}\n\n"
            "Отправьте ID пользователя, группы или канала либо <code>0</code>, чтобы убрать:",
            reply_markup=cancel_kb(f"loc_open:{loc_id}")
        )
    finally:
        db.close()
    await callback.answer()


@router.message(SetPackageAdmin.enter_location_admin_id)
async def card_admin_save(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    data = await state.get_data()
    loc_id = data.get("location_id")
    text = message.text.strip()
    if not text.lstrip("-").isdigit():
        await message.answer("❌ Введите числовой ID:", reply_markup=cancel_kb(f"loc_open:{loc_id}"))
        db.close()
        return
    admin_id_to_set = int(text) or None
    loc = crud.get_location(db, loc_id)
    if not loc:
        db.close()
        await message.answer("❌ Пост не найден.", reply_markup=main_menu_kb())
        return
    loc.notification_admin_id = admin_id_to_set
    db.commit()
    await state.clear()
    status = f"<code>{admin_id_to_set}</code>" if admin_id_to_set else "удалён"
    await message.answer(
        f"✅ Получатель уведомлений для <b>{loc.name}</b>: {status}",
        reply_markup=cancel_kb(f"loc_open:{loc_id}")
    )
    db.close()


@router.callback_query(F.data.startswith("card_preview:"))
async def card_preview(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    try:
        loc = crud.get_location(db, loc_id)
        if not loc:
            await callback.answer("Пост не найден.", show_alert=True)
            return
        packages = crud.get_packages(db, loc_id)
        if not packages:
            await callback.answer("Нет пакетов.", show_alert=True)
            return
        all_partners = []
        for pkg in packages:
            all_partners.extend([p for p in pkg.partners if p.is_active])

        class LocObj:
            id = 0
            header_text = loc.header_text or ""
            footer_text = loc.footer_text or ""
            middle_text = loc.middle_text or ""
            partner_line_template = loc.partner_line_template
            name = loc.name
            location = loc
            partners = all_partners

        preview = build_post_text(LocObj(), all_partners, for_aiogram=True)
        await callback.message.edit_text(
            f"🔍 <b>Предпросмотр ({len(preview)} симв.):</b>\n\n{preview or 'Пост пуст.'}",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="⬅️ Назад", callback_data=f"loc_open:{loc_id}")]
            ])
        )
    finally:
        db.close()
    await callback.answer()


@router.callback_query(F.data.startswith("card_info:"))
async def card_info(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    try:
        loc = crud.get_location(db, loc_id)
        if not loc:
            await callback.answer("Пост не найден.", show_alert=True)
            return
        packages = crud.get_packages(db, loc_id)
        all_posts = crud.get_location_channel_posts(db, loc_id)
        total_partners = 0
        active_partners = 0
        for pkg in packages:
            total_partners += len(pkg.partners)
            active_partners += sum(1 for p in pkg.partners if p.is_active)
        unique_posts = list({(cp.channel_id, cp.message_id): cp for cp in all_posts}.values())
        admin = f"<code>{loc.notification_admin_id}</code>" if loc.notification_admin_id else "не назначен"
        import html as html_mod
        header_raw = (loc.header_text or "").strip()
        footer_raw = (loc.footer_text or "").strip()
        header = html_mod.escape(header_raw[:80] + "...") if len(header_raw) > 80 else html_mod.escape(header_raw) if header_raw else "пусто"
        footer = html_mod.escape(footer_raw[:80] + "...") if len(footer_raw) > 80 else html_mod.escape(footer_raw) if footer_raw else "пусто"
        await callback.message.edit_text(
            f"ℹ️ <b>{loc.emoji} {loc.name}</b>\n\n"
            f"📦 Пакетов: <b>{len(packages)}</b>\n"
            f"👥 Партнёров: <b>{active_partners}</b> активных / <b>{total_partners}</b> всего\n"
            f"📌 Постов канала: <b>{len(unique_posts)}</b>\n"
            f"🔔 Уведомления: {admin}\n\n"
            f"📝 Шапка: <i>{header}</i>\n"
            f"📝 Подвал: <i>{footer}</i>",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="⬅️ Назад", callback_data=f"loc_open:{loc_id}")]
            ])
        )
    finally:
        db.close()
    await callback.answer()


@router.callback_query(F.data.startswith("card_delete:"))
async def card_delete(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    await state.set_state(DeleteLocation.confirm)
    await state.update_data(location_id=loc_id)
    await callback.message.edit_text(
        "⚠️ Удалить пост со всеми пакетами?",
        reply_markup=confirm_kb(f"del_loc_do:{loc_id}", f"loc_open:{loc_id}")
    )
    await callback.answer()


@router.callback_query(F.data.startswith("loc_unbind_pkg:"))
async def location_unbind_package(callback: CallbackQuery, state: FSMContext):
    parts = callback.data.split(":")
    loc_id = int(parts[1])
    pkg_id = int(parts[2])
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    try:
        pkg = crud.get_package(db, pkg_id)
        loc = crud.get_location(db, loc_id)
        if not pkg:
            await callback.answer("Пакет не найден.", show_alert=True)
            return
        await state.set_state(UnbindPackageFromLocation.confirm)
        loc_name = f"{loc.emoji} {loc.name}".strip() if loc else f"ID {loc_id}"
        await callback.message.edit_text(
            f"⚠️ <b>Отвязать пакет {pkg.emoji or ''} {pkg.name} от поста {loc_name}?</b>\n\n"
            "Бот перестанет обновлять посты этого пакета в данном канале.",
            reply_markup=confirm_kb(f"loc_unbind_pkg_do:{loc_id}:{pkg_id}", f"loc_unbind_pkg_cancel:{loc_id}")
        )
    finally:
        db.close()
    await callback.answer()


@router.callback_query(UnbindPackageFromLocation.confirm, F.data.startswith("loc_unbind_pkg_do:"))
async def location_unbind_package_do(callback: CallbackQuery, state: FSMContext):
    parts = callback.data.split(":")
    loc_id = int(parts[1])
    pkg_id = int(parts[2])
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    try:
        pkg = crud.get_package(db, pkg_id)
        if not pkg:
            await callback.answer("Пакет не найден.", show_alert=True)
            await state.clear()
            return
        admin_username = f"@{callback.from_user.username}" if callback.from_user.username else None
        crud.detach_package_from_location(
            db, package_id=pkg_id, location_id=loc_id,
            admin_id=callback.from_user.id, admin_username=admin_username,
        )
        db.commit()
        await state.clear()
        packages = crud.get_packages(db, loc_id)
        refresh_failures = []
        seen_groups = set()
        for post in crud.get_location_channel_posts(db, loc_id):
            group_key = (
                post.channel_id,
                post.continuation_group_id or f"message:{post.message_id}",
            )
            if group_key in seen_groups:
                continue
            seen_groups.add(group_key)
            remaining_package = crud.get_package(db, post.package_id)
            if remaining_package:
                results = await update_package_posts_detailed(
                    remaining_package, [post]
                )
                refresh_failures.extend(result for result in results if not result.ok)
        loc = crud.get_location(db, loc_id)
        loc_name = f"{loc.emoji} {loc.name}".strip() if loc else f"ID {loc_id}"
        await notify_log_chat(
            callback.bot,
            f"↕️ [{admin_username or callback.from_user.id}] отвязал пакет от поста\n"
            f"Пакет: {format_package_ref(pkg, loc)}\n"
            f"Пост: {loc_name}"
        )
        refresh_note = (
            "\n⚠️ Telegram-пост не обновился; ошибка отправлена в лог."
            if refresh_failures else ""
        )
        await callback.message.edit_text(
            f"✅ Пакет <b>{pkg.name}</b> отвязан от поста.{refresh_note}",
            reply_markup=_location_packages_panel_kb(loc_id, packages)
        )
    finally:
        db.close()
    await callback.answer()


@router.callback_query(UnbindPackageFromLocation.confirm, F.data.startswith("loc_unbind_pkg_cancel:"))
async def location_unbind_package_cancel(callback: CallbackQuery, state: FSMContext):
    parts = callback.data.split(":")
    loc_id = int(parts[1])
    await state.clear()
    db = SessionLocal()
    try:
        loc = crud.get_location(db, loc_id)
        if not loc:
            await callback.answer("Пост не найден.", show_alert=True)
            return
        packages = crud.get_packages(db, loc_id)
        await callback.message.edit_text(
            f"📍 <b>{loc.emoji} {loc.name}</b> — Пакеты\n\n"
            + ("\n".join(f"• {pkg.emoji} {pkg.name} (ID {pkg.source_pg_id or pkg.id})" for pkg in packages) if packages else "Пока нет пакетов."),
            reply_markup=_location_packages_panel_kb(loc_id, packages)
        )
    finally:
        db.close()
    await callback.answer()


@router.callback_query(F.data.startswith("loc_pkg_add:"))
async def location_package_add(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    await state.update_data(location_id=loc_id)
    await state.set_state(AddPackage.enter_name)
    await callback.message.edit_text(
        "📦 Введите название пакета/категории:",
        reply_markup=cancel_kb(f"loc_open:{loc_id}")
    )
    await callback.answer()


@router.callback_query(F.data.startswith("loc_pkg_attach:"))
async def location_package_attach_start(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    try:
        loc = crud.get_location(db, loc_id)
        if not loc:
            await callback.answer("Пост не найден.", show_alert=True)
            return
        packages = crud.get_packages_not_in_location(db, loc_id)
        if not packages:
            await callback.answer("Все пакеты уже прикреплены к этому посту.", show_alert=True)
            return
        await state.update_data(target_location_id=loc_id)
        await state.set_state(MovePackage.choose_package)
        await callback.message.edit_text(
            f"📎 Выберите пакет, который нужно прикрепить к посту <b>{loc.name}</b>:",
            reply_markup=_attach_packages_kb(packages, loc_id)
        )
    finally:
        db.close()
    await callback.answer()


@router.callback_query(MovePackage.choose_package, F.data.startswith("attach_pkg:"))
async def location_package_attach_do(callback: CallbackQuery, state: FSMContext):
    pkg_id = int(callback.data.split(":")[1])
    data = await state.get_data()
    target_location_id = data.get("target_location_id")
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    try:
        pkg = crud.get_package(db, pkg_id)
        loc = crud.get_location(db, target_location_id) if target_location_id else None
        if not pkg or not loc:
            await callback.answer("Пакет или пост не найдены.", show_alert=True)
            await state.clear()
            return
        admin_username = f"@{callback.from_user.username}" if callback.from_user.username else None
        crud.attach_package_to_location(
            db, package_id=pkg_id, location_id=target_location_id,
            admin_id=callback.from_user.id, admin_username=admin_username,
        )
        db.commit()
        await _auto_sync_if_configured(db, callback.bot, {pkg_id})
        await state.clear()
        await notify_log_chat(
            callback.bot,
            f"↕️ [{callback.from_user.username or callback.from_user.id}] прикрепил пакет к посту\n"
            f"Пакет: {format_package_ref(pkg, loc)}"
        )
        packages = crud.get_packages(db, target_location_id)
        await callback.message.edit_text(
            f"✅ Пакет <b>{pkg.name}</b> прикреплён к посту <b>{loc.name}</b>.\n\n"
            "Выберите пакет:",
            reply_markup=_location_packages_panel_kb(target_location_id, packages)
        )
    except Exception as e:
        db.rollback()
        await callback.message.edit_text(f"❌ Ошибка: {e}", reply_markup=locations_menu_kb())
    finally:
        db.close()
    await callback.answer()


@router.callback_query(F.data.startswith("bind_pkg_by_id_loc:"))
async def location_package_add_by_id(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    loc = crud.get_location(db, loc_id)
    db.close()
    if not loc:
        await callback.answer("Пост не найден.", show_alert=True)
        return
    await state.update_data(target_location_id=loc_id)
    await state.set_state(MovePackage.choose_package)
    await callback.message.edit_text(
        f"🔢 Введите ID пакетов из PostgreSQL для поста <b>{loc.name}</b>.\n"
        "Можно несколько через запятую: <code>22, 7, 1</code>",
        reply_markup=cancel_kb(f"loc_open:{loc_id}")
    )
    await callback.answer()


@router.message(MovePackage.choose_package)
async def location_package_add_by_id_input(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    text = message.text.strip()
    package_ids_raw = [int(x) for x in re.findall(r"\d+", text)]
    package_ids_raw = list(dict.fromkeys(package_ids_raw))
    if not package_ids_raw:
        db.close()
        await message.answer("❌ Введите один или несколько ID через запятую:", reply_markup=cancel_kb("menu:locations"))
        return

    data = await state.get_data()
    target_location_id = data.get("target_location_id")

    # Сначала подтягиваем новые пакеты из PG, затем ищем введённые ID локально.
    await _auto_sync_if_configured(db, message.bot)
    db.expire_all()

    found_packages = []
    missing_ids = []
    for pg_id in package_ids_raw:
        pkg = crud.get_package_by_source_pg_id(db, pg_id)
        if pkg:
            found_packages.append(pkg)
        else:
            missing_ids.append(pg_id)

    if not found_packages:
        db.close()
        await message.answer(
            f"❌ Пакеты не найдены: <code>{', '.join(map(str, missing_ids or package_ids_raw))}</code>",
            reply_markup=cancel_kb(f"loc_open:{target_location_id}")
        )
        await state.clear()
        return

    moved = 0
    admin_username = f"@{message.from_user.username}" if message.from_user.username else None
    for pkg in found_packages:
        if not crud.get_package_location(db, pkg.id, target_location_id):
            crud.attach_package_to_location(
                db, package_id=pkg.id, location_id=target_location_id,
                admin_id=message.from_user.id, admin_username=admin_username,
            )
            moved += 1

    db.commit()
    for pkg in found_packages:
        db.refresh(pkg)
        channel_posts = crud.get_channel_posts(db, pkg.id)
        if channel_posts:
            await update_package_posts(pkg, channel_posts)
    await state.clear()

    loc = crud.get_location(db, target_location_id)
    packages = crud.get_packages(db, target_location_id)
    loc_name = f"{loc.emoji} {loc.name}".strip() if loc else f"ID {target_location_id}"
    package_refs = [format_package_ref(pkg, loc) for pkg in found_packages]
    db.close()

    missing_note = f"\n\n⚠️ Не найдены ID: <code>{', '.join(map(str, missing_ids))}</code>" if missing_ids else ""
    await notify_log_chat(
        message.bot,
        f"📎 [{admin_username or message.from_user.id}] прикрепил пакеты к посту {loc_name}\n"
        f"Введено PG ID: <code>{', '.join(map(str, package_ids_raw))}</code>\n"
        f"Найдено: {len(found_packages)}, прикреплено: {moved}"
        + ("\n" + "\n".join(f"• {ref}" for ref in package_refs) if package_refs else "")
        + (f"\n⚠️ Не найдены: <code>{', '.join(map(str, missing_ids))}</code>" if missing_ids else "")
    )
    await message.answer(
        f"✅ Найдено пакетов: {len(found_packages)}, прикреплено: {moved}."
        f"\nСсылка на Telegram-пост не менялась.{missing_note}",
        reply_markup=_location_packages_panel_kb(target_location_id, packages)
    )


@router.callback_query(F.data.startswith("loc_bind_post:"))
async def location_bind_post_start(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    loc = crud.get_location(db, loc_id)
    packages = crud.get_packages(db, loc_id)
    db.close()
    if not loc:
        await callback.answer("Пост не найден.", show_alert=True)
        return
    if not packages:
        await callback.answer("Сначала добавьте пакеты в пост.", show_alert=True)
        return
    pkg_ids = [pkg.id for pkg in packages]
    await state.update_data(location_id=loc_id, package_ids=pkg_ids)
    await state.set_state(BindLocationPost.enter_link)
    await callback.message.edit_text(
        f"🔗 Отправьте ссылку на пост для поста <b>{loc.name}</b> ({len(packages)} пакетов):\n"
        "• <code>https://t.me/channel/123</code>\n"
        "• <code>https://t.me/c/1234567890/123</code>",
        reply_markup=cancel_kb(f"loc_open:{loc_id}")
    )
    await callback.answer()


@router.message(BindLocationPost.enter_link)
async def location_bind_post_link(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    db.close()
    data = await state.get_data()
    loc_id = data.get("location_id")
    result = parse_post_link(message.text)
    if result:
        channel_id, msg_id = result
        await state.update_data(channel_id=channel_id, message_id=msg_id)
        await message.answer("⏳ Определяю тип поста и привязываю ко всем пакетам поста...")
        result_text = await _complete_post_bind(message.bot, message.from_user, state)
        await state.clear()
        back = f"loc_open:{loc_id}" if loc_id else "menu:main"
        await message.answer(result_text, reply_markup=cancel_kb(back))
    else:
        await message.answer(
            "❌ Не удалось распознать ссылку. Попробуйте ещё раз:\n"
            "• <code>https://t.me/channel/123</code>\n"
            "• <code>https://t.me/c/1234567890/123</code>",
            reply_markup=cancel_kb("menu:posts")
        )


@router.callback_query(F.data.startswith("pkg_panel:"))
async def package_panel(callback: CallbackQuery, state: FSMContext):
    pkg_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    try:
        pkg = crud.get_package(db, pkg_id)
        if not pkg:
            await callback.answer("Пакет не найден.", show_alert=True)
            return
        partners = crud.get_partners(db, pkg_id)
        active_count = sum(1 for partner in partners if partner.is_active)
        loc_ids = crud.get_package_location_ids(db, pkg_id)
        state_data = await state.get_data()
        cur_loc = state_data.get("location_id") or (loc_ids[0] if loc_ids else 0)
        await state.update_data(package_id=pkg_id, location_id=cur_loc)
        loc_label = "Без поста"
        if cur_loc:
            cur_loc_obj = crud.get_location(db, cur_loc)
            if cur_loc_obj:
                loc_label = f"{cur_loc_obj.emoji} {cur_loc_obj.name}".strip()
        auto_text_raw = (pkg.auto_text or "").strip()
        auto_text_display = auto_text_raw or "нет"
        if auto_text_raw:
            auto_text_display = re.sub(r"<[^>]+>", "", auto_text_raw).strip() or auto_text_raw[:50]
        pg_id_display = f"PG ID {pkg.source_pg_id}" if pkg.source_pg_id else "локальный"
        await callback.message.edit_text(
            f"📦 <b>{pkg.emoji} {pkg.name}</b> ({pg_id_display})\n\n"
            f"📍 Пост: <b>{loc_label}</b>\n"
            f"👥 Партнёров: <b>{active_count}</b> активных / <b>{len(partners)}</b> всего\n"
            f"📝 Авто-текст: {auto_text_display}",
            reply_markup=_package_panel_kb(pkg_id, cur_loc)
        )
    finally:
        db.close()
    await callback.answer()


@router.callback_query(F.data == "location:delete")
async def location_delete_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    locations = crud.get_locations(db)
    db.close()
    await state.set_state(DeleteLocation.choose_location)
    await callback.message.edit_text(
        "⚠️ Выберите пост для удаления:",
        reply_markup=locations_kb(locations, "del_loc_confirm", back_cb="menu:locations")
    )
    await callback.answer()


@router.callback_query(DeleteLocation.choose_location, F.data.startswith("del_loc_confirm:"))
async def location_delete_confirm(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    try:
        loc = crud.get_location(db, loc_id)
        if not loc:
            await callback.answer("Пост уже удалён.", show_alert=True)
            return
        packages_count = len(loc.packages)
        partners_count = sum(len(pkg.partners) for pkg in loc.packages)
        posts_count = sum(len(pkg.channel_posts) for pkg in loc.packages)
        media_count = sum(len(pkg.media) for pkg in loc.packages)
        await state.update_data(location_id=loc_id)
        await state.set_state(DeleteLocation.confirm)
        await callback.message.edit_text(
            f"⚠️ <b>Удалить пост {loc.emoji} {loc.name}?</b>\n\n"
            "Пакеты будут откреплены от этого поста (не удалены).\n"
            f"• пакетов будет откреплено: <b>{packages_count}</b>\n"
            f"• партнёров в пакетах: <b>{partners_count}</b>\n"
            f"• привязок постов: <b>{posts_count}</b>\n"
            f"• медиа: <b>{media_count}</b>\n\n"
            "Посты в Telegram не удаляются, но бот перестанет их обновлять.",
            reply_markup=confirm_kb(f"del_loc_do:{loc_id}", "location:delete")
        )
    finally:
        db.close()
    await callback.answer()


@router.callback_query(DeleteLocation.confirm, F.data.startswith("del_loc_do:"))
async def location_delete_do(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    admin_id, admin_username = get_admin_info(callback.from_user)
    db = SessionLocal()
    try:
        loc = crud.get_location(db, loc_id)
        name = loc.name if loc else "—"
        crud.delete_location(db, loc_id, admin_id=admin_id, admin_username=admin_username)
        db.commit()
        await state.clear()
        await notify_log_chat(callback.bot, f"🗑 [{admin_username or admin_id}] удалил пост {name}")
        await callback.message.edit_text(
            f"✅ Пост <b>{name}</b> удален.", reply_markup=locations_menu_kb()
        )
    except Exception as e:
        db.rollback()
        await callback.message.edit_text(f"❌ Ошибка: {e}", reply_markup=locations_menu_kb())
    finally:
        db.close()
    await callback.answer()


# ════════════════════════════════════════════════════════════
# ПАКЕТЫ
# ════════════════════════════════════════════════════════════

@router.callback_query(F.data == "package:add")
async def package_add_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    locations = crud.get_locations(db)
    db.close()

    if not locations:
        await state.update_data(location_id=None)
        await state.set_state(AddPackage.enter_name)
        await callback.message.edit_text(
            "📦 Введите название пакета (будет создан без поста):",
            reply_markup=cancel_kb("menu:packages")
        )
        await callback.answer()
        return

    await state.set_state(AddPackage.choose_location)
    await callback.message.edit_text(
        "📍 Выберите пост (или создайте пакет без поста):",
        reply_markup=locations_kb(locations, "pkg_loc", back_cb="menu:packages",
                                  include_no_location=True)
    )
    await callback.answer()


@router.callback_query(AddPackage.choose_location, F.data.startswith("pkg_loc:"))
async def package_add_location(callback: CallbackQuery, state: FSMContext):
    loc_id_raw = int(callback.data.split(":")[1])
    loc_id = None if loc_id_raw == 0 else loc_id_raw
    await state.update_data(location_id=loc_id)
    await state.set_state(AddPackage.enter_name)
    await callback.message.edit_text(
        "📦 Введите название пакета/категории:",
        reply_markup=cancel_kb("back:pkg:location")
    )
    await callback.answer()


@router.message(AddPackage.enter_name)
async def package_add_name(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    db.close()
    await state.update_data(name=message.text.strip())
    await state.set_state(AddPackage.enter_emoji)
    await message.answer("Пакет: <b>" + message.text.strip() + "</b>\n\nОтправьте эмодзи (например: 🏠):", reply_markup=skip_kb("back:pkg:name"))


@router.callback_query(AddPackage.enter_emoji, F.data == "skip")
async def package_add_emoji_skip(callback: CallbackQuery, state: FSMContext):
    await state.update_data(emoji="🏠")
    await state.set_state(AddPackage.enter_header)
    await callback.message.edit_text(
        "📝 Шапка поста (HTML разрешён: <code>&lt;b&gt;</code>, <code>&lt;i&gt;</code>, <code>&lt;a href&gt;</code>).\nПропустите если не нужна:",
        reply_markup=skip_kb("back:pkg:emoji")
    )
    await callback.answer()


@router.message(AddPackage.enter_emoji)
async def package_add_emoji(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    db.close()
    await state.update_data(emoji=message.text.strip())
    await state.set_state(AddPackage.enter_header)
    await message.answer(
        "📝 Шапка поста (HTML разрешён). Пропустите если не нужна:",
        reply_markup=skip_kb("back:pkg:emoji")
    )


@router.callback_query(AddPackage.enter_header, F.data == "skip")
async def package_add_header_skip(callback: CallbackQuery, state: FSMContext):
    await state.update_data(header="")
    await state.set_state(AddPackage.enter_footer)
    await callback.message.edit_text(
        "📝 Подвал поста (HTML разрешён). Пропустите если не нужен:",
        reply_markup=skip_kb("back:pkg:header")
    )
    await callback.answer()


@router.message(AddPackage.enter_header)
async def package_add_header(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    db.close()
    # Сохраняем с HTML
    html_text = message.html_text
    await state.update_data(header=html_text)
    await state.set_state(AddPackage.enter_footer)
    await message.answer("📝 Подвал поста (HTML разрешён). Пропустите если не нужен:", reply_markup=skip_kb("back:pkg:header"))


@router.callback_query(AddPackage.enter_footer, F.data == "skip")
async def package_add_footer_skip(callback: CallbackQuery, state: FSMContext):
    await state.update_data(footer="")
    await _save_package(callback.message, state, callback.from_user)
    await callback.answer()


@router.message(AddPackage.enter_footer)
async def package_add_footer(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    db.close()
    # Сохраняем с HTML
    html_text = message.html_text
    await state.update_data(footer=html_text)
    await _save_package(message, state, message.from_user)


async def _save_package(message: Message, state: FSMContext, user):
    admin_id, admin_username = get_admin_info(user)
    data = await state.get_data()
    db = SessionLocal()
    try:
        pkg = crud.create_package(
            db, location_id=data["location_id"], name=data["name"],
            emoji=data.get("emoji", "🏠"),
            header=data.get("header", ""), footer=data.get("footer", ""),
            admin_id=admin_id, admin_username=admin_username,
        )
        location = crud.get_location(db, data["location_id"]) if data.get("location_id") else None
        db.commit()
        await state.clear()
        await notify_log_chat(
            message.bot,
            f"📦 [{admin_username or admin_id}] создал пакет\n"
            f"Пакет: {format_package_ref(pkg, location)}"
        )
        await message.answer(
            reply_markup=packages_menu_kb()
        )
    except Exception as e:
        db.rollback()
        await message.answer(f"❌ Ошибка: {e}", reply_markup=packages_menu_kb())
    finally:
        db.close()


@router.callback_query(F.data == "package:list")
async def package_list(callback: CallbackQuery):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    try:
        locations = crud.get_locations(db)
        rows = []
        lines = ["📦 <b>Все пакеты:</b>\nНажмите на пакет чтобы открыть:"]
        for loc in locations:
            lines.append(f"\n📍 <b>{loc.name}</b>")
            pkgs = crud.get_packages(db, loc.id)
            for pkg in pkgs:
                posts = len(pkg.channel_posts)
                lines.append(f"  • {pkg.emoji} {pkg.name} ({posts} постов)")
                rows.append([InlineKeyboardButton(
                    text=f"{pkg.emoji} {pkg.name} (ID {pkg.source_pg_id or pkg.id})",
                    callback_data=f"pkg_panel:{pkg.id}",
                )])
            if not pkgs:
                lines.append("  — пакетов нет")
        rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="menu:main")])
        keyboard = InlineKeyboardMarkup(inline_keyboard=rows)
    finally:
        db.close()
    await callback.message.edit_text("\n".join(lines), reply_markup=keyboard)
    await callback.answer()


# ════════════════════════════════════════════════════════════
# РЕДАКТИРОВАНИЕ ШАБЛОНА + ПРЕДПРОСМОТР
# ════════════════════════════════════════════════════════════

@router.callback_query(F.data == "package:edit_template")
async def pkg_edit_template_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    locations = crud.get_locations(db)
    db.close()
    await state.set_state(EditTemplate.choose_location)
    await callback.message.edit_text(
        "📍 Выберите пост:",
        reply_markup=locations_kb(locations, "etpl_loc", back_cb="menu:packages",
                                  include_no_location=True)
    )
    await callback.answer()


@router.callback_query(EditTemplate.choose_location, F.data.startswith("etpl_loc:"))
async def pkg_edit_template_loc(callback: CallbackQuery, state: FSMContext):
    loc_id_raw = int(callback.data.split(":")[1])
    db = SessionLocal()
    packages = crud.get_packages_no_location(db) if loc_id_raw == 0 else crud.get_packages(db, loc_id_raw)
    db.close()
    await state.update_data(location_id=loc_id_raw)
    await state.set_state(EditTemplate.choose_package)
    await callback.message.edit_text(
        "📦 Выберите пакет для настройки оформления поста:",
        reply_markup=packages_kb(packages, "etpl_pkg", back_cb="back:etpl:location")
    )
    await callback.answer()


@router.callback_query(EditTemplate.choose_package, F.data.startswith("etpl_pkg:"))
async def pkg_edit_template_pkg(callback: CallbackQuery, state: FSMContext):
    pkg_id = int(callback.data.split(":")[1])
    data = await state.get_data()
    loc_id = data.get("location_id")
    db = SessionLocal()
    try:
        package = crud.get_package(db, pkg_id)
        posts = crud.get_channel_posts(db, pkg_id)
        context = _package_posts_context(package, posts)
    finally:
        db.close()
    await state.update_data(package_id=pkg_id)
    await state.set_state(EditTemplate.choose_part)
    await callback.message.edit_text(
        f"✏️ <b>Оформление поста</b>\n\n{context}\n\nВыберите часть поста:",
        reply_markup=template_part_kb(
            back_cb="back:etpl:package",
            include_middle=bool(loc_id),
        )
    )
    await callback.answer()


@router.callback_query(EditTemplate.choose_part, F.data.startswith("tpl:"))
async def pkg_edit_template_part(callback: CallbackQuery, state: FSMContext):
    part = callback.data.split(":")[1]
    await state.update_data(part=part)
    data = await state.get_data()
    loc_id = data.get("location_id")

    db = SessionLocal()
    try:
        if loc_id:
            loc = crud.get_location(db, loc_id)
            current_text = (
                loc.partner_line_template or ""
                if part == "partner_template"
                else getattr(loc, f"{part}_text", "")
            )
        else:
            pkg_id = data["package_id"]
            package = crud.get_package(db, pkg_id)
            current_text = getattr(package, f"{'header' if part == 'header' else 'footer'}_text", "") if part != "partner_template" else (package.partner_line_template or "")
    finally:
        db.close()

    await state.set_state(EditTemplate.enter_text)
    part_name = {"header": "шапку поста", "middle": "текст перед новыми партнёрами",
                 "footer": "подвал поста",
                 "partner_template": "формат партнёра в посте"}.get(part, part)

    if part == "partner_template":
        default_tpl = "{emoji}{username}\nID {id} с {date} {text}"
        display_tpl = current_text if current_text else default_tpl
        hint = (
            "🧩 Введите формат одной строки партнёра в посте.\n\n"
            "Доступные переменные:\n"
            "  <code>{username}</code> — @юзернейм\n"
            "  <code>{id}</code> — Telegram ID\n"
            "  <code>{date}</code> — дата начала\n"
            "  <code>{emoji}</code> — premium emoji партнёра\n"
            "  <code>{text}</code> — дополнительный текст\n\n"
            "Текущий формат:\n<code>" + display_tpl + "</code>"
        )
        await callback.message.edit_text(hint, reply_markup=cancel_kb(f"loc_open:{loc_id}" if loc_id else "back:etpl:part"))
        await callback.answer()
        return

    msg_text = f"📝 Введите новый текст для <b>{part_name}</b>:\n"
    if current_text:
        msg_text += f"\nТекущий:\n{_template_text_preview(current_text)}"
    else:
        msg_text += "\nСейчас пуст."

    await callback.message.edit_text(msg_text, reply_markup=cancel_kb(f"loc_open:{loc_id}" if loc_id else "back:etpl:part"))
    await callback.answer()


@router.message(EditTemplate.enter_text)
async def pkg_edit_template_text(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    db.close()
    html_text = message.html_text
    await state.update_data(new_text=html_text)

    data = await state.get_data()
    loc_id = data.get("location_id")
    pkg_id = data.get("package_id")
    part = data["part"]

    db = SessionLocal()
    try:
        if loc_id:
            loc = crud.get_location(db, loc_id)
            temp_header = html_text if part == "header" else (loc.header_text or "")
            temp_middle = html_text if part == "middle" else (loc.middle_text or "")
            temp_footer = html_text if part == "footer" else (loc.footer_text or "")
            temp_partner = message.text if part == "partner_template" else (loc.partner_line_template or "")

            class TempObj:
                header_text = temp_header
                middle_text = temp_middle
                footer_text = temp_footer
                partner_line_template = temp_partner
                name = loc.name
                id = None
                partners = _active_location_partners(db, loc_id)

            preview_text = build_post_text(TempObj(), TempObj.partners, for_aiogram=True)
        else:
            package = crud.get_package(db, pkg_id)
            db.refresh(package)
            temp_header = html_text if part == "header" else package.header_text
            temp_footer = html_text if part == "footer" else package.footer_text
            temp_partner = message.text if part == "partner_template" else package.partner_line_template

            class TempPkg:
                header_text = temp_header
                footer_text = temp_footer
                partner_line_template = temp_partner
                name = package.name
                id = package.id
                partners = [p for p in package.partners if p.is_active]

            preview_text = build_post_text(TempPkg(), TempPkg.partners, for_aiogram=True)
    finally:
        db.close()

    text_to_validate = (message.text or "") if part == "partner_template" else html_text
    validation = await validate_html_custom_emojis(text_to_validate)

    await state.set_state(EditTemplate.confirm_apply)
    back_id = loc_id or pkg_id
    preview_header = f"🔍 <b>Предпросмотр ({len(preview_text)} симв.):</b>"
    if validation.checked and validation.invalid:
        preview_header += (
            "\n\n⚠️ <b>Внимание: найдены недоступные custom emoji:</b>\n"
            f"{format_invalid_custom_emojis_html(validation.invalid, include_sources=False)}\n"
            "В Telegram-посте они будут заменены на обычные эмодзи. "
            "Рекомендуется заменить их через «Редактировать снова»."
        )
    await message.answer(preview_header)
    await message.answer(
        preview_text or "Пост пуст.",
        reply_markup=preview_confirm_kb(
            apply_data=f"tpl_apply:{back_id}",
            edit_again_data=f"tpl_edit_again:{back_id}"
        )
    )


@router.callback_query(EditTemplate.confirm_apply, F.data.startswith("tpl_apply:"))
async def pkg_edit_template_apply(callback: CallbackQuery, state: FSMContext):
    admin_id, admin_username = get_admin_info(callback.from_user)
    data = await state.get_data()
    loc_id = data.get("location_id")
    pkg_id = data.get("package_id")
    part = data["part"]
    new_text = data["new_text"]

    db = SessionLocal()
    callback_answered = False
    try:
        # Подтверждаем callback до любых сетевых действий. В частности,
        # notify_log_chat может ретраить недоступный лог-чат до 15 секунд.
        # Telegram аннулирует callback раньше, и пользователь видел бы
        # "query is too old" вместо результата редактирования.
        await callback.answer()
        callback_answered = True

        part_label = {
            "header": "шапку",
            "middle": "текст перед новыми партнёрами",
            "footer": "подвал",
            "partner_template": "формат партнёра",
        }.get(part, part)
        if loc_id:
            loc = crud.get_location(db, loc_id)
            if part == "partner_template":
                loc.partner_line_template = new_text
            elif part == "header":
                loc.header_text = new_text
            elif part == "middle":
                loc.middle_text = new_text
            elif part == "footer":
                loc.footer_text = new_text
            db.commit()
            loc_name = f"{loc.emoji} {loc.name}".strip() if loc else f"ID {loc_id}"
            asyncio.create_task(notify_log_chat(
                callback.bot,
                f"📝 [{admin_username or admin_id}] обновил {part_label} поста {loc_name}"
            ))
            await state.set_state(EditTemplate.choose_part)
            await state.update_data(new_text=None, part=None)
            await callback.message.edit_text(
                f"✅ Оформление поста <b>{loc.name}</b> обновлено.\n\nЧто ещё?",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="📝 Шапка поста", callback_data="tpl:header")],
                    [InlineKeyboardButton(text="📝 Текст перед новыми", callback_data="tpl:middle")],
                    [InlineKeyboardButton(text="📝 Подвал поста", callback_data="tpl:footer")],
                    [InlineKeyboardButton(text="🧩 Формат партнёра", callback_data="tpl:partner_template")],
                    [InlineKeyboardButton(text="⬅️ Назад", callback_data=f"loc_open:{loc_id}")],
                ])
            )

            seen_posts = set()
            for pkg in crud.get_packages(db, loc_id):
                db.refresh(pkg)
                for cp in crud.get_channel_posts(db, pkg.id):
                    if cp.location_id != loc_id:
                        continue
                    key = (cp.channel_id, cp.message_id)
                    if key in seen_posts:
                        continue
                    seen_posts.add(key)
                    await update_package_posts(pkg, [cp])
        else:
            kwargs = {"partner_line_template": new_text} if part == "partner_template" else {part: new_text}
            pkg = crud.update_package_template(db, pkg_id, admin_id=admin_id,
                                               admin_username=admin_username, **kwargs)
            db.commit()
            db.refresh(pkg)
            location = crud.get_location(db, loc_id) if loc_id else None
            asyncio.create_task(notify_log_chat(
                callback.bot,
                f"📝 [{admin_username or admin_id}] обновил {part_label} пакета "
                f"{format_package_ref(pkg, location)}"
            ))
            await state.set_state(EditTemplate.choose_part)
            await state.update_data(new_text=None, part=None)
            await callback.message.edit_text(
                f"✅ Оформление пакета <b>{pkg.name}</b> обновлено.",
                reply_markup=template_part_kb(back_cb=f"pkg_panel:{pkg.id}")
            )
            channel_posts = crud.get_channel_posts(db, pkg.id)
            if channel_posts:
                await update_package_posts(pkg, channel_posts)
    except Exception as e:
        db.rollback()
        await callback.message.edit_text(f"❌ Ошибка: {e}", reply_markup=main_menu_kb())
    finally:
        db.close()
    if not callback_answered:
        await callback.answer()


@router.callback_query(EditTemplate.confirm_apply, F.data.startswith("tpl_edit_again:"))
async def pkg_edit_template_again(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    part = data.get("part", "header")
    loc_id = data.get("location_id")
    pkg_id = data.get("package_id")
    label = {"header": "шапку поста", "middle": "текст перед новыми партнёрами",
             "footer": "подвал поста",
             "partner_template": "формат партнёра в посте"}.get(part, part)
    await state.set_state(EditTemplate.enter_text)
    back = f"loc_open:{loc_id}" if loc_id else "menu:packages"
    await callback.message.edit_text(
        f"📝 Введите новый текст для <b>{label}</b> (попробуйте снова):",
        reply_markup=cancel_kb(back)
    )
    await callback.answer()


# ── Перемещение пакета ────────────────────────────────────────

@router.callback_query(F.data == "package:move")
async def package_move_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    locations = crud.get_locations(db)
    db.close()
    if not locations:
        await callback.answer("❌ Сначала создайте пост!", show_alert=True)
        return
    await state.set_state(MovePackage.choose_location_from)
    await callback.message.edit_text(
        "📍 Выберите пост, из которого хотите переместить пакет:",
        reply_markup=locations_kb(locations, "mv_pkg_loc", back_cb="menu:packages",
                                  include_no_location=True)
    )
    await callback.answer()

@router.callback_query(MovePackage.choose_location_from, F.data.startswith("mv_pkg_loc:"))
async def package_move_location_from(callback: CallbackQuery, state: FSMContext):
    loc_id_raw = int(callback.data.split(":")[1])
    db = SessionLocal()
    packages = crud.get_packages_no_location(db) if loc_id_raw == 0 else crud.get_packages(db, loc_id_raw)
    db.close()
    if not packages:
        await callback.answer("В этом посту нет пакетов.", show_alert=True)
        return
    await state.update_data(loc_from=None if loc_id_raw == 0 else loc_id_raw)
    await state.set_state(MovePackage.choose_package)
    await callback.message.edit_text(
        "📦 Выберите пакет, который хотите переместить:",
        reply_markup=packages_kb(packages, "mv_pkg", back_cb="back:mv_pkg:from_loc")
    )
    await callback.answer()

@router.callback_query(MovePackage.choose_package, F.data.startswith("mv_pkg:"))
async def package_move_choose_pkg(callback: CallbackQuery, state: FSMContext):
    pkg_id = int(callback.data.split(":")[1])
    await state.update_data(package_id=pkg_id)
    
    db = SessionLocal()
    locations = crud.get_locations(db)
    db.close()
    
    await state.set_state(MovePackage.choose_location_to)
    await callback.message.edit_text(
        "🎯 Выберите новый пост (куда переместить):",
        reply_markup=locations_kb(locations, "mv_pkg_to",
                                  back_cb="back:mv_pkg:from_loc",
                                  include_no_location=True)
    )
    await callback.answer()

@router.callback_query(MovePackage.choose_location_to, F.data.startswith("mv_pkg_to:"))
async def package_move_confirm(callback: CallbackQuery, state: FSMContext):
    loc_to_raw = int(callback.data.split(":")[1])
    loc_to = None if loc_to_raw == 0 else loc_to_raw
    data = await state.get_data()
    pkg_id = data["package_id"]

    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return

    admin_id, admin_username = get_admin_info(callback.from_user)

    pkg = crud.get_package(db, pkg_id)
    if pkg:
        old_location_ids = set(crud.get_package_location_ids(db, pkg.id))
        if loc_to is None:
            # Полностью отвязать пакет от всех постов
            for old_loc in list(old_location_ids):
                crud.detach_package_from_location(
                    db, package_id=pkg.id, location_id=old_loc,
                    admin_id=admin_id, admin_username=admin_username,
                )
        else:
            if loc_to not in old_location_ids:
                crud.attach_package_to_location(
                    db, package_id=pkg.id, location_id=loc_to,
                    admin_id=admin_id, admin_username=admin_username,
                )
        crud.log(
            db, admin_id=admin_id, admin_username=admin_username,
            entity_type="package", entity_id=pkg.id, entity_name=pkg.name,
            action="update", old_value={"location_ids": sorted(old_location_ids)},
            new_value={"location_id": loc_to}, package_id=pkg.id
        )
        db.commit()
        await _auto_sync_if_configured(db, callback.bot, {pkg_id})
        db.refresh(pkg)
        channel_posts = crud.get_channel_posts(db, pkg.id)
        if channel_posts:
            await update_package_posts(pkg, channel_posts)
        loc_label = "Без поста"
        if loc_to:
            loc = crud.get_location(db, loc_to)
            if loc:
                loc_label = f"{loc.emoji} {loc.name}".strip()
        await notify_log_chat(
            callback.bot,
            f"↕️ [{admin_username or admin_id}] переместил пакет\n"
            f"Пакет: {format_package_ref(pkg, loc if loc_to else None)}"
        )
        await callback.message.edit_text(
            f"✅ Пакет <b>{pkg.name}</b> перемещён в {loc_label}!",
            reply_markup=cancel_kb("menu:packages")
        )
    else:
        await callback.message.edit_text("❌ Пакет не найден.", reply_markup=cancel_kb("menu:packages"))

    db.close()
    await state.clear()
    await callback.answer()

# ── Удаление пакета ───────────────────────────────────────────

@router.callback_query(F.data == "package:delete")
async def package_delete_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    locations = crud.get_locations(db)
    db.close()
    await state.set_state(DeletePackage.choose_location)
    await callback.message.edit_text(
        "📍 Выберите пост:",
        reply_markup=locations_kb(locations, "del_pkg_loc", back_cb="menu:packages",
                                  include_no_location=True)
    )
    await callback.answer()


@router.callback_query(DeletePackage.choose_location, F.data.startswith("del_pkg_loc:"))
async def package_delete_location(callback: CallbackQuery, state: FSMContext):
    loc_id_raw = int(callback.data.split(":")[1])
    db = SessionLocal()
    packages = crud.get_packages_no_location(db) if loc_id_raw == 0 else crud.get_packages(db, loc_id_raw)
    db.close()
    await state.update_data(location_id=loc_id_raw)
    await state.set_state(DeletePackage.choose_package)
    await callback.message.edit_text(
        "⚠️ Выберите пакет для удаления:",
        reply_markup=packages_kb(packages, "del_pkg_confirm", back_cb="back:del_pkg:location")
    )
    await callback.answer()


@router.callback_query(DeletePackage.choose_package, F.data.startswith("del_pkg_confirm:"))
async def package_delete_confirm(callback: CallbackQuery, state: FSMContext):
    pkg_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    try:
        pkg = crud.get_package(db, pkg_id)
        if not pkg:
            await callback.answer("Пакет уже удалён.", show_alert=True)
            return
        await state.update_data(package_id=pkg_id)
        await state.set_state(DeletePackage.confirm)
        await callback.message.edit_text(
            f"⚠️ <b>Удалить пакет {format_package_ref(pkg)}?</b>\n\n"
            "Будет удалено из базы:\n"
            f"• партнёров: <b>{len(pkg.partners)}</b>\n"
            f"• привязок постов: <b>{len(pkg.channel_posts)}</b>\n"
            f"• медиа: <b>{len(pkg.media)}</b>\n\n"
            "Посты в Telegram не удаляются, но бот перестанет их обновлять.",
            reply_markup=confirm_kb(f"del_pkg_do:{pkg_id}", "back:del_pkg:location")
        )
    finally:
        db.close()
    await callback.answer()


@router.callback_query(DeletePackage.confirm, F.data.startswith("del_pkg_do:"))
async def package_delete_do(callback: CallbackQuery, state: FSMContext):
    pkg_id = int(callback.data.split(":")[1])
    admin_id, admin_username = get_admin_info(callback.from_user)
    db = SessionLocal()
    try:
        pkg = crud.get_package(db, pkg_id)
        package_ref = format_package_ref(pkg) if pkg else f"ID {pkg_id}"
        locations = [
            crud.get_location(db, location_id)
            for location_id in crud.get_package_location_ids(db, pkg_id)
        ]
        locations = [location for location in locations if location]
        if locations:
            package_ref += "\nПосты: " + ", ".join(
                f"{location.emoji} {location.name}".strip()
                for location in locations
            )
        name = pkg.name if pkg else str(pkg_id)
        crud.delete_package(db, pkg_id, admin_id=admin_id, admin_username=admin_username)
        db.commit()
        await state.clear()
        await notify_log_chat(
            callback.bot,
            f"🗑 [{admin_username or admin_id}] удалил пакет\n"
            f"Пакет: {package_ref}"
        )
        await callback.message.edit_text(
            f"✅ Пакет <b>{name}</b> удалён.", reply_markup=packages_menu_kb()
        )
    except Exception as e:
        db.rollback()
        await callback.message.edit_text(f"❌ Ошибка: {e}", reply_markup=packages_menu_kb())
    finally:
        db.close()
    await callback.answer()


@router.callback_query(F.data.startswith("pkgact:"))
async def package_panel_action(callback: CallbackQuery, state: FSMContext):
    _, action, pkg_id_raw = callback.data.split(":")
    pkg_id = int(pkg_id_raw)
    db = SessionLocal()
    try:
        pkg = crud.get_package(db, pkg_id)
        if not pkg:
            await callback.answer("Пакет не найден.", show_alert=True)
            return

        loc_ids = crud.get_package_location_ids(db, pkg_id)
        state_data = await state.get_data()
        cur_loc = state_data.get("location_id") or (loc_ids[0] if loc_ids else 0)
        await state.update_data(package_id=pkg_id, package_ids=[pkg_id], location_id=cur_loc)

        if action == "partners":
            partners = crud.get_partners(db, pkg_id)
            lines = [f"👥 <b>Партнёры: {format_package_ref(pkg)}</b>"]
            if not partners:
                lines.append("\nПартнёров нет.")
            else:
                for partner in partners[:80]:
                    status = "✅" if partner.is_active else "❌"
                    tg_id = f" / ID {partner.telegram_id}" if partner.telegram_id else ""
                    lines.append(
                        f"{status} {partner.username}{tg_id}\n"
                        f"   с {partner.start_date.strftime('%d.%m.%Y')} до {partner.end_date.strftime('%d.%m.%Y')}"
                    )
                if len(partners) > 80:
                    lines.append(f"\n... ещё {len(partners) - 80}.")
            await callback.message.edit_text(
                "\n".join(lines),
                reply_markup=_package_panel_kb(pkg_id, cur_loc)
            )
            await callback.answer()
            return

        if action == "bind":
            posts = crud.get_channel_posts(db, pkg_id)
            await state.set_state(BindPost.enter_link)
            await callback.message.edit_text(
                f"📌 <b>Привязка поста</b>\n\n"
                f"{_package_posts_context(pkg, posts)}\n\n"
                "Отправьте ссылку на пост или введите вручную:\n"
                "• <code>https://t.me/channel/123</code>\n"
                "• <code>https://t.me/c/1234567890/123</code>",
                reply_markup=post_link_or_manual_kb(back_cb=f"pkg_panel:{pkg_id}")
            )
            await callback.answer()
            return

        if action == "preview":
            posts = crud.get_channel_posts(db, pkg_id)
            text = build_post_text(pkg, sorted([p for p in pkg.partners if p.is_active], key=lambda p: p.position), for_aiogram=True)
            await callback.message.edit_text(
                f"🔍 <b>Предпросмотр поста ({len(text)} симв.)</b>\n\n{_package_posts_context(pkg, posts)}"
            )
            await callback.message.answer(text or "Пост пуст.", reply_markup=_package_panel_kb(pkg_id, cur_loc))
            await callback.answer()
            return

        if action == "posts":
            posts = crud.get_channel_posts(db, pkg_id)
            lines = [f"ℹ️ <b>Посты: {format_package_ref(pkg)}</b>"]
            if not posts:
                lines.append("\nПосты не привязаны.")
            else:
                for post in posts:
                    lines.append(f"• {format_post_ref(post.channel_id, post.message_id)}")
            await callback.message.edit_text("\n".join(lines), reply_markup=_package_panel_kb(pkg_id, cur_loc))
            await callback.answer()
            return

        if action == "template":
            posts = crud.get_channel_posts(db, pkg_id)
            await state.update_data(template_back_cb=f"pkg_panel:{pkg_id}")
            await state.set_state(EditTemplate.choose_part)
            await callback.message.edit_text(
                f"✏️ <b>Оформление поста</b>\n\n{_package_posts_context(pkg, posts)}\n\nВыберите часть поста:",
                reply_markup=template_part_kb(
                    back_cb=f"pkg_panel:{pkg_id}",
                    include_middle=bool(cur_loc),
                )
            )
            await callback.answer()
            return

        if action == "admin":
            await state.update_data(admin_back_package_id=pkg_id)
            await state.set_state(SetPackageAdmin.enter_admin_id)
            await callback.message.edit_text(
                f"🔔 <b>Уведомления об истечении</b>\nПакет: {format_package_ref(pkg)}\n\n"
                f"Сейчас: <code>{pkg.notification_admin_id or 'не назначен'}</code>\n\n"
                "Введите ID пользователя, группы или канала либо <code>0</code>, чтобы убрать:",
                reply_markup=cancel_kb(f"pkg_panel:{pkg_id}")
            )
            await callback.answer()
            return

        if action == "delete":
            await state.set_state(DeletePackage.confirm)
            await callback.message.edit_text(
                f"⚠️ <b>Удалить пакет {format_package_ref(pkg)}?</b>\n\n"
                "Будет удалено из базы:\n"
                f"• партнёров: <b>{len(pkg.partners)}</b>\n"
                f"• привязок постов: <b>{len(pkg.channel_posts)}</b>\n"
                f"• медиа: <b>{len(pkg.media)}</b>\n\n"
                "Посты в Telegram не удаляются, но бот перестанет их обновлять.",
                reply_markup=confirm_kb(f"del_pkg_do:{pkg_id}", f"pkg_panel:{pkg_id}")
            )
            await callback.answer()
            return

        if action == "auto_text":
            current_raw = (pkg.auto_text or "").strip()
            current = current_raw or "не задан"
            if current_raw:
                current = re.sub(r"<[^>]+>", "", current_raw).strip() or current_raw[:50]
            await state.update_data(auto_text_pkg_id=pkg_id)
            await state.set_state(EditPackageAutoText.enter_text)
            await callback.message.edit_text(
                f"📝 <b>Авто-текст пакета</b>\n\n"
                f"Пакет: {format_package_ref(pkg)}\n"
                f"Текущий авто-текст: {current}\n\n"
                "Отправьте текст, который будет автоматически добавлен к каждой строке партнёра.\n"
                "Поддерживается HTML и <code>&lt;tg-emoji&gt;</code>.\n\n"
                "Отправьте <code>-</code> чтобы удалить авто-текст.",
                reply_markup=cancel_kb(f"pkg_panel:{pkg_id}")
            )
            await callback.answer()
            return
    finally:
        db.close()
    await callback.answer()


@router.message(EditPackageAutoText.enter_text)
async def package_auto_text_save(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    data = await state.get_data()
    pkg_id = data.get("auto_text_pkg_id")
    if not pkg_id:
        await message.answer("❌ Пакет не выбран.", reply_markup=main_menu_kb())
        db.close()
        await state.clear()
        return
    text = (message.html_text or "").strip()
    if text == "-":
        text = ""
    validation = await validate_html_custom_emojis(text) if text else None
    admin_id, admin_username = get_admin_info(message.from_user)
    try:
        pkg = crud.get_package(db, pkg_id)
        if not pkg:
            await message.answer("❌ Пакет не найден.", reply_markup=main_menu_kb())
            db.close()
            await state.clear()
            return
        old = pkg.auto_text or ""
        pkg.auto_text = text
        crud.log(db, admin_id=admin_id, admin_username=admin_username,
                 entity_type="package", entity_id=pkg.id, entity_name=pkg.name,
                 action="update", old_value={"auto_text": old}, new_value={"auto_text": text},
                 package_id=pkg.id)
        db.commit()
        db.refresh(pkg)
        channel_posts = crud.get_channel_posts(db, pkg_id)
        if channel_posts:
            await update_package_posts(pkg, channel_posts)
        loc_ids = crud.get_package_location_ids(db, pkg_id)
        cur_loc = loc_ids[0] if loc_ids else 0
        display = text or "удалён"
        if text:
            display = re.sub(r"<[^>]+>", "", text).strip() or text[:50]
        await state.clear()
        reply_text = f"✅ Авто-текст пакета обновлён: {html.escape(display)}"
        if validation and validation.checked and validation.invalid:
            reply_text += (
                "\n\n⚠️ <b>Внимание: найдены недоступные custom emoji:</b>\n"
                f"{format_invalid_custom_emojis_html(validation.invalid, include_sources=False)}\n"
                "В Telegram-посте они будут заменены на обычные эмодзи — рекомендуется заменить их."
            )
        await message.answer(
            reply_text,
            reply_markup=_package_panel_kb(pkg_id, cur_loc)
        )
    except Exception as e:
        db.rollback()
        await message.answer(f"❌ Ошибка: {e}", reply_markup=main_menu_kb())
    finally:
        db.close()


# ════════════════════════════════════════════════════════════
# ПОСТЫ В КАНАЛАХ
# ════════════════════════════════════════════════════════════

@router.callback_query(F.data == "post:bind")
async def post_bind_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    locations = crud.get_locations(db)
    db.close()
    await state.set_state(BindPost.choose_location)
    await callback.message.edit_text(
        "📍 Выберите пост пакета:",
        reply_markup=locations_kb(locations, "bind_loc", back_cb="menu:posts",
                                  include_no_location=True)
    )
    await callback.answer()


@router.callback_query(BindPost.choose_package, F.data == "bind_pkg_by_id")
async def post_bind_by_id_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    db.close()
    await state.set_state(BindPost.enter_package_id)
    await callback.message.edit_text(
        "🔢 Введите ID пакетов из PostgreSQL для выбранного поста.\n"
        "Можно несколько через запятую: <code>22, 7, 1</code>",
        reply_markup=cancel_kb("back:bind:package")
    )
    await callback.answer()


@router.message(BindPost.enter_package_id)
async def post_bind_package_id(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    text = message.text.strip()
    package_ids_raw = [int(x) for x in re.findall(r"\d+", text)]
    package_ids_raw = list(dict.fromkeys(package_ids_raw))
    if not package_ids_raw:
        db.close()
        await message.answer("❌ Введите один или несколько ID пакетов через запятую:", reply_markup=cancel_kb("menu:posts"))
        return

    found_packages = []
    missing_ids = []
    for package_id_raw in package_ids_raw:
        package = crud.get_package_by_source_pg_id(db, package_id_raw)
        if package:
            found_packages.append(package)
        else:
            missing_ids.append(package_id_raw)
    package_refs = [format_package_ref(package) for package in found_packages]
    package_ids = [package.id for package in found_packages]
    db.close()
    if not found_packages:
        await message.answer(
            f"❌ Пакеты не найдены: <code>{', '.join(map(str, missing_ids or package_ids_raw))}</code>",
            reply_markup=posts_menu_kb()
        )
        await state.clear()
        return

    if missing_ids:
        await message.answer(
            "❌ Не все PostgreSQL ID найдены в боте.\n\n"
            f"Не найдены: <code>{', '.join(map(str, missing_ids))}</code>\n"
            + ("Найдены:\n" + "\n".join(f"• {ref}" for ref in package_refs) + "\n\n" if package_refs else "")
            + "Запустите синхронизацию с БД и повторите ввод. Привязка не продолжена.",
            reply_markup=posts_menu_kb()
        )
        await state.clear()
        return

    await state.update_data(package_id=package_ids[0], package_ids=package_ids)
    await state.set_state(BindPost.enter_link)
    await message.answer(
        f"✅ Найдено пакетов: {len(found_packages)}\n"
        + "\n".join(f"• {ref}" for ref in package_refs)
        + "\n\n"
        "🔗 Отправьте ссылку на пост или введите вручную:\n"
        "• <code>https://t.me/channel/123</code>\n"
        "• <code>https://t.me/c/1234567890/123</code>",
        reply_markup=post_link_or_manual_kb(back_cb="menu:posts")
    )

    await state.update_data(package_id=package_ids[0], package_ids=package_ids)
    await state.set_state(BindPost.enter_link)
    missing_note = f"\n\n⚠️ Не найдены ID: <code>{', '.join(map(str, missing_ids))}</code>" if missing_ids else ""
    await message.answer(
        f"✅ Найдено пакетов: {len(found_packages)}\n"
        + "\n".join(f"• {ref}" for ref in package_refs)
        + missing_note
        + "\n\n"
        "🔗 Отправьте ссылку на пост или введите вручную:\n"
        "• <code>https://t.me/channel/123</code>\n"
        "• <code>https://t.me/c/1234567890/123</code>",
        reply_markup=post_link_or_manual_kb(back_cb="menu:posts")
    )


@router.callback_query(BindPost.choose_location, F.data.startswith("bind_loc:"))
async def post_bind_location(callback: CallbackQuery, state: FSMContext):
    loc_id_raw = int(callback.data.split(":")[1])
    db = SessionLocal()
    packages = crud.get_packages_no_location(db) if loc_id_raw == 0 else crud.get_packages(db, loc_id_raw)
    db.close()
    if not packages:
        await callback.answer("В этом посте нет пакетов. Сначала добавьте пакеты.", show_alert=True)
        return
    pkg_ids = [pkg.id for pkg in packages]
    loc_name = "Без поста" if loc_id_raw == 0 else None
    if loc_id_raw != 0:
        db2 = SessionLocal()
        loc = crud.get_location(db2, loc_id_raw)
        loc_name = loc.name if loc else "Неизвестно"
        db2.close()
    await state.update_data(location_id=loc_id_raw, package_ids=pkg_ids)
    await state.set_state(BindPost.enter_link)
    await callback.message.edit_text(
        f"🔗 Отправьте ссылку на пост из канала для <b>{loc_name}</b> ({len(packages)} пакетов):\n"
        "• <code>https://t.me/channel/123</code>\n"
        "• <code>https://t.me/c/1234567890/123</code>",
        reply_markup=cancel_kb("menu:posts")
    )
    await callback.answer()


@router.callback_query(BindPost.choose_package, F.data.startswith("bind_pkg:"))
async def post_bind_package(callback: CallbackQuery, state: FSMContext):
    pkg_id = int(callback.data.split(":")[1])
    await state.update_data(package_id=pkg_id, package_ids=[pkg_id])
    await state.set_state(BindPost.enter_link)
    await callback.message.edit_text(
        "🔗 Отправьте ссылку на пост или введите вручную:\n"
        "• <code>https://t.me/channel/123</code>\n"
        "• <code>https://t.me/c/1234567890/123</code>",
        reply_markup=post_link_or_manual_kb(back_cb="back:bind:package")
    )
    await callback.answer()


@router.message(BindPost.enter_link)
async def post_bind_link(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    db.close()

    result = parse_post_link(message.text)
    if result:
        channel_id, msg_id = result
        await state.update_data(channel_id=channel_id, message_id=msg_id)
        await message.answer("⏳ Определяю тип поста и привязываю...")
        result_text = await _complete_post_bind(message.bot, message.from_user, state)
        await message.answer(result_text, reply_markup=posts_menu_kb())
    else:
        await message.answer(
            "❌ Не удалось распознать ссылку. Попробуйте ввести вручную:",
            reply_markup=post_link_or_manual_kb(back_cb="back:bind:package")
        )


@router.callback_query(BindPost.enter_link, F.data == "bind:manual")
async def post_bind_manual_start(callback: CallbackQuery, state: FSMContext):
    await state.set_state(BindPost.enter_channel)
    await callback.message.edit_text(
        "🔗 Отправьте <b>ID канала</b> (например: <code>-1001234567890</code>):",
        reply_markup=cancel_kb("back:bind:package")
    )
    await callback.answer()


@router.message(BindPost.enter_channel)
async def post_bind_channel(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    db.close()
    await state.update_data(channel_id=message.text.strip())
    await state.set_state(BindPost.enter_message_id)
    await message.answer(
        "Отправьте <b>ID поста</b> в этом канале (число, например <code>1234</code>):",
        reply_markup=cancel_kb("back:bind_post:channel")
    )


@router.message(BindPost.enter_message_id)
async def post_bind_message_id(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    db.close()
    if not message.text.strip().lstrip("-").isdigit():
        await message.answer("❌ ID — число:", reply_markup=cancel_kb("back:bind_post:channel"))
        return
    await state.update_data(message_id=int(message.text.strip()))
    await message.answer("⏳ Определяю тип поста и привязываю...")
    result_text = await _complete_post_bind(message.bot, message.from_user, state)
    await message.answer(result_text, reply_markup=posts_menu_kb())


async def _complete_post_bind(bot, from_user, state: FSMContext) -> str:
    import asyncio
    from userbot.editor import get_post_info

    admin_id, admin_username = get_admin_info(from_user)
    data = await state.get_data()
    package_ids = data.get("package_ids") or [data["package_id"]]
    post_info = None
    try:
        post_info = await asyncio.wait_for(
            get_post_info(data["channel_id"], data["message_id"]),
            timeout=20.0
        )
    except asyncio.TimeoutError:
        post_info = None
    except Exception as e:
        logger.warning("Не удалось проверить привязываемый пост: %s", e)
        post_info = None

    if not post_info:
        await state.clear()
        return (
            "❌ Не удалось прочитать пост через userbot. Привязка не сохранена — "
            "проверьте ссылку и доступ userbot к каналу."
        )

    has_media = bool(post_info and post_info.get("has_media"))

    db = SessionLocal()
    update_results = []
    try:
        packages = []
        location = (
            crud.get_location(db, data["location_id"])
            if data.get("location_id") else None
        )
        continuation_group_id = None
        part_order = 0
        if data.get("location_id") is not None:
            continuation_group_id = (
                f"loc:{data['location_id']}:channel:{data['channel_id']}"
            )
            existing_message = (
                db.query(crud.ChannelPost)
                .filter(crud.ChannelPost.location_id == data["location_id"],
                        crud.ChannelPost.channel_id == data["channel_id"],
                        crud.ChannelPost.message_id == data["message_id"])
                .first()
            )
            if existing_message:
                part_order = existing_message.part_order
            else:
                last_part = (
                    db.query(crud.ChannelPost)
                    .filter(crud.ChannelPost.location_id == data["location_id"],
                            crud.ChannelPost.channel_id == data["channel_id"])
                    .order_by(crud.ChannelPost.part_order.desc())
                    .first()
                )
                part_order = (last_part.part_order + 1) if last_part else 0
        for package_id in package_ids:
            existing_same_package = (
                db.query(crud.ChannelPost)
                .filter(
                    crud.ChannelPost.package_id == package_id,
                    crud.ChannelPost.channel_id == data["channel_id"],
                    crud.ChannelPost.message_id == data["message_id"],
                )
                .first()
            )
            if existing_same_package:
                if existing_same_package.has_media != has_media:
                    existing_same_package.has_media = has_media
                if data.get("location_id") is not None:
                    existing_same_package.location_id = data["location_id"]
                    existing_same_package.continuation_group_id = continuation_group_id
                    existing_same_package.part_order = part_order
                package = crud.get_package(db, package_id)
                if package:
                    packages.append(package)
                continue
            crud.add_channel_post(
                db, package_id=package_id,
                location_id=data.get("location_id"),
                channel_id=data["channel_id"], message_id=data["message_id"],
                has_media=has_media,
                continuation_group_id=continuation_group_id,
                part_order=part_order,
                admin_id=admin_id, admin_username=admin_username,
            )
            package = crud.get_package(db, package_id)
            if package:
                packages.append(package)
        package_refs = [format_package_ref(package, location) for package in packages]
        post_ref = format_post_ref(data["channel_id"], data["message_id"])
        db.commit()
        pkg_ids = set(package_ids)
        await _auto_sync_if_configured(db, bot, pkg_ids)
        # Обновляем целевую группу и проверяем результат до сообщения об успехе.
        db.expire_all()
        target_link = (
            db.query(crud.ChannelPost)
            .filter(crud.ChannelPost.package_id == package_ids[0],
                    crud.ChannelPost.channel_id == data["channel_id"],
                    crud.ChannelPost.message_id == data["message_id"])
            .first()
        )
        target_package = crud.get_package(db, package_ids[0])
        if target_link and target_package:
            update_results = await update_package_posts_detailed(
                target_package, [target_link]
            )
    except Exception as e:
        db.rollback()
        await state.clear()
        return f"❌ Ошибка: {e}"
    finally:
        db.close()

    await state.clear()
    media_note = " (с медиа 🖼)" if has_media else " (только текст 📝)"
    failures = [result for result in update_results if not result.ok]
    if failures:
        reasons = "; ".join(sorted({result.reason for result in failures}))
        return (
            f"⚠️ Пост привязан{media_note}, но список не обновлён.\n"
            f"Причина: {reasons}\n"
            "Привязка сохранена; исправьте причину и запустите принудительное обновление."
        )
    await notify_log_chat(
        bot,
        f"📌 [{admin_username or admin_id}] привязал пост {post_ref}\n"
        f"Пакетов: {len(package_refs)}{media_note}\n"
        + "\n".join(f"• {ref}" for ref in package_refs)
    )

    degraded_invalid = merge_invalid_custom_emojis(
        item
        for result in update_results
        if result.ok
        for item in getattr(result, "invalid_custom_emojis", ())
    )
    warning_block = ""
    if degraded_invalid:
        warning_block = (
            "\n\n⚠️ <b>Найдены недоступные custom emoji</b> (временно заменены на обычные):\n"
            f"{format_invalid_custom_emojis_html(degraded_invalid)}"
        )

    return (
        f"✅ Пост привязан{media_note}!\n"
        f"Канал: <code>{data['channel_id']}</code>\n"
        f"Message ID: <code>{data['message_id']}</code>\n"
        f"Пакетов: {len(package_refs)}"
        f"{warning_block}"
    )


@router.callback_query(BindPost.confirm_media, F.data.startswith("bind_media:"))
async def post_bind_media_confirm(callback: CallbackQuery, state: FSMContext):
    result_text = await _complete_post_bind(callback.bot, callback.from_user, state)
    await callback.message.edit_text(result_text, reply_markup=posts_menu_kb())
    await callback.answer()


# ── Step Back Handlers ──────────────────────────────────────

@router.callback_query(F.data.startswith("back:add_location:"))
async def back_add_location(callback: CallbackQuery, state: FSMContext):
    step = callback.data.split(":")[2]
    if step == "name":
        await state.set_state(AddLocation.enter_name)
        await callback.message.edit_text("📍 Введите название нового поста:", reply_markup=cancel_kb("menu:locations"))
    await callback.answer()


@router.callback_query(F.data == "back:pkg:location")
async def back_pkg_location(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    locations = crud.get_locations(db)
    db.close()
    await state.set_state(AddPackage.choose_location)
    await callback.message.edit_text(
        "📍 Выберите пост:",
        reply_markup=locations_kb(locations, "pkg_loc", back_cb="menu:packages", include_no_location=True)
    )
    await callback.answer()


@router.callback_query(F.data == "back:pkg:name")
async def back_pkg_name(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AddPackage.enter_name)
    await callback.message.edit_text(
        "📦 Введите название пакета/категории:",
        reply_markup=cancel_kb("back:pkg:location")
    )
    await callback.answer()


@router.callback_query(F.data == "back:pkg:emoji")
async def back_pkg_emoji(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    name = data.get("name", "пакет")
    await state.set_state(AddPackage.enter_emoji)
    await callback.message.edit_text(
        f"Пакет: <b>{name}</b>\n\nОтправьте эмодзи (например: 🏠):",
        reply_markup=skip_kb("back:pkg:name")
    )
    await callback.answer()


@router.callback_query(F.data == "back:pkg:header")
async def back_pkg_header(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AddPackage.enter_header)
    await callback.message.edit_text(
        "📝 Шапка поста (HTML разрешён: <code>&lt;b&gt;</code>, <code>&lt;i&gt;</code>, <code>&lt;a href&gt;</code>).\nПропустите если не нужна:",
        reply_markup=skip_kb("back:pkg:emoji")
    )
    await callback.answer()


@router.callback_query(F.data == "back:etpl:location")
async def back_etpl_location(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    locations = crud.get_locations(db)
    db.close()
    await state.set_state(EditTemplate.choose_location)
    await callback.message.edit_text(
        "📍 Выберите пост:",
        reply_markup=locations_kb(locations, "etpl_loc", back_cb="menu:packages", include_no_location=True)
    )
    await callback.answer()


@router.callback_query(F.data == "back:etpl:package")
async def back_etpl_package(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    loc_id_raw = data.get("location_id", 0)
    db = SessionLocal()
    packages = crud.get_packages_no_location(db) if loc_id_raw == 0 else crud.get_packages(db, loc_id_raw)
    db.close()
    await state.set_state(EditTemplate.choose_package)
    await callback.message.edit_text(
        "📦 Выберите пакет:",
        reply_markup=packages_kb(packages, "etpl_pkg", back_cb="back:etpl:location")
    )
    await callback.answer()


@router.callback_query(F.data == "back:etpl:part")
async def back_etpl_part(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    pkg_id = data.get("package_id")
    context = ""
    if pkg_id:
        db = SessionLocal()
        try:
            package = crud.get_package(db, pkg_id)
            posts = crud.get_channel_posts(db, pkg_id)
            context = _package_posts_context(package, posts) + "\n\n"
        finally:
            db.close()
    await state.set_state(EditTemplate.choose_part)
    await callback.message.edit_text(
        f"✏️ <b>Оформление поста</b>\n\n{context}Выберите часть поста:",
        reply_markup=template_part_kb(
            back_cb="back:etpl:package",
            include_middle=bool(data.get("location_id")),
        )
    )
    await callback.answer()


@router.callback_query(F.data == "back:del_pkg:location")
async def back_del_pkg_location(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    locations = crud.get_locations(db)
    db.close()
    await state.set_state(DeletePackage.choose_location)
    await callback.message.edit_text(
        "📍 Выберите пост пакета для удаления:",
        reply_markup=locations_kb(locations, "del_pkg_loc", back_cb="menu:packages", include_no_location=True)
    )
    await callback.answer()


@router.callback_query(F.data == "back:mv_pkg:from_loc")
async def back_mv_pkg_from_loc(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    locations = crud.get_locations(db)
    db.close()
    await state.set_state(MovePackage.choose_location_from)
    await callback.message.edit_text(
        "📍 Выберите пост (откуда переместить):",
        reply_markup=locations_kb(locations, "mv_pkg_loc", back_cb="package:move", include_no_location=True)
    )
    await callback.answer()


@router.callback_query(F.data == "back:bind:location")
async def back_bind_location(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    locations = crud.get_locations(db)
    db.close()
    await state.set_state(BindPost.choose_location)
    await callback.message.edit_text(
        "📍 Выберите пост:",
        reply_markup=locations_kb(locations, "bind_loc", back_cb="menu:posts", include_no_location=True)
    )
    await callback.answer()


@router.callback_query(F.data == "back:bind:package")
async def back_bind_package(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    loc_id_raw = data.get("location_id", 0)
    db = SessionLocal()
    packages = crud.get_packages_no_location(db) if loc_id_raw == 0 else crud.get_packages(db, loc_id_raw)
    db.close()
    await state.set_state(BindPost.choose_package)
    await callback.message.edit_text(
        "📦 Выберите пакет:",
        reply_markup=packages_kb(
            packages, "bind_pkg", back_cb="back:bind:location",
            extra_buttons=_bind_package_id_button()
        )
    )
    await callback.answer()


@router.callback_query(F.data == "back:prev:location")
async def back_prev_location(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    locations = crud.get_locations(db)
    db.close()
    await state.set_state(BindPost.choose_location)
    await callback.message.edit_text(
        "📍 Выберите пост:",
        reply_markup=locations_kb(locations, "prev_loc", back_cb="menu:posts", include_no_location=True)
    )
    await callback.answer()


@router.callback_query(F.data == "back:set_adm:location")
async def back_set_adm_location(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    locations = crud.get_locations(db)
    db.close()
    await state.set_state(SetPackageAdmin.choose_location)
    await callback.message.edit_text(
        "Выберите пост пакета:",
        reply_markup=locations_kb(locations, "set_adm_loc", back_cb="menu:packages", include_no_location=True)
    )
    await callback.answer()


@router.callback_query(F.data == "back:set_adm:package")
async def back_set_adm_package(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    loc_id_raw = data.get("location_id", 0)
    db = SessionLocal()
    packages = crud.get_packages_no_location(db) if loc_id_raw == 0 else crud.get_packages(db, loc_id_raw)
    db.close()
    await state.set_state(SetPackageAdmin.choose_package)
    await callback.message.edit_text(
        "Выберите пакет:",
        reply_markup=packages_kb(packages, "set_adm_pkg", back_cb="back:set_adm:location")
    )
    await callback.answer()


@router.callback_query(F.data.startswith("back:bind_post:"))
async def back_bind_post(callback: CallbackQuery, state: FSMContext):
    step = callback.data.split(":")[2]
    if step == "channel":
        await state.set_state(BindPost.enter_channel)
        await callback.message.edit_text(
            "🔗 Отправьте <b>ID канала</b> (например: <code>-1001234567890</code>):",
            reply_markup=cancel_kb("back:bind:package")
        )
    elif step == "message":
        await state.set_state(BindPost.enter_message_id)
        await callback.message.edit_text(
            "Отправьте <b>ID поста</b> в этом канале (число, например <code>1234</code>):",
            reply_markup=cancel_kb("back:bind_post:channel")
        )
    await callback.answer()


@router.callback_query(F.data == "post:preview")
async def post_preview_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    locations = crud.get_locations(db)
    db.close()
    await state.set_state(BindPost.choose_location)
    await callback.message.edit_text(
        "📍 Выберите пост:",
        reply_markup=locations_kb(locations, "prev_loc", back_cb="menu:posts", include_no_location=True)
    )
    await callback.answer()


@router.callback_query(BindPost.choose_location, F.data.startswith("prev_loc:"))
async def post_preview_location(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    packages = crud.get_packages_no_location(db) if loc_id == 0 else crud.get_packages(db, loc_id)
    db.close()
    await state.update_data(location_id=loc_id)
    await state.set_state(BindPost.choose_package)
    await callback.message.edit_text(
        "📦 Выберите пакет:",
        reply_markup=packages_kb(packages, "prev_pkg", back_cb="back:prev:location")
    )
    await callback.answer()


@router.callback_query(BindPost.choose_package, F.data.startswith("prev_pkg:"))
async def post_preview_package(callback: CallbackQuery, state: FSMContext):
    pkg_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    try:
        package = crud.get_package(db, pkg_id)
        db.refresh(package)
        active = sorted([p for p in package.partners if p.is_active], key=lambda p: p.position)
        # Для предпросмотра передаём for_aiogram=True, чтобы не ломать теги
        text = build_post_text(package, active, for_aiogram=True)
        media_count = len(package.media)
        posts = crud.get_channel_posts(db, pkg_id)
        context = _package_posts_context(package, posts)
    finally:
        db.close()

    media_note = f"\n🖼 Медиа: {media_count} файл(ов)" if media_count else ""
    await state.clear()
    await callback.message.answer(f"🔍 <b>Предпросмотр поста ({len(text)} симв.):</b>{media_note}\n\n{context}")
    await callback.message.answer(text or "Пост пуст.", reply_markup=posts_menu_kb())
    await callback.answer()


@router.callback_query(F.data == "post:unbind")
async def post_unbind_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    locations = crud.get_locations(db)
    db.close()
    await state.set_state(UnbindPost.choose_location)
    await callback.message.edit_text(
        "📍 Выберите пост:",
        reply_markup=locations_kb(locations, "unbind_loc", back_cb="menu:posts")
    )
    await callback.answer()


@router.callback_query(UnbindPost.choose_location, F.data.startswith("unbind_loc:"))
async def post_unbind_location(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    packages = crud.get_packages(db, loc_id)
    db.close()
    await state.update_data(location_id=loc_id)
    await state.set_state(UnbindPost.choose_package)
    await callback.message.edit_text(
        "📦 Выберите пакет:",
        reply_markup=packages_kb(packages, "unbind_pkg", back_cb="menu:posts")
    )
    await callback.answer()


@router.callback_query(UnbindPost.choose_package, F.data.startswith("unbind_pkg:"))
async def post_unbind_package(callback: CallbackQuery, state: FSMContext):
    pkg_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    package = crud.get_package(db, pkg_id)
    posts = crud.get_channel_posts(db, pkg_id)
    context = _package_posts_context(package, posts)
    db.close()

    if not posts:
        await callback.answer("Нет привязанных постов!", show_alert=True)
        return

    await state.update_data(package_id=pkg_id)
    await state.set_state(UnbindPost.choose_post)
    await callback.message.edit_text(
        f"❌ <b>Отвязка поста</b>\n\n{context}\n\nВыберите пост для отвязки:",
        reply_markup=channel_posts_kb(posts, "unbind_post", back_cb="menu:posts")
    )
    await callback.answer()


@router.callback_query(UnbindPost.choose_post, F.data.startswith("unbind_post:"))
async def post_unbind_confirm(callback: CallbackQuery, state: FSMContext):
    post_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    try:
        cp = db.query(crud.ChannelPost).filter(crud.ChannelPost.id == post_id).first()
        if not cp:
            await callback.answer("Пост уже отвязан.", show_alert=True)
            return
        package = crud.get_package(db, cp.package_id)
        location = crud.get_location(db, cp.location_id) if cp.location_id else None
        package_ref = format_package_ref(package, location)
        post_ref = format_post_ref(cp.channel_id, cp.message_id)
        await state.update_data(post_id=post_id)
        await state.set_state(UnbindPost.confirm)
        await callback.message.edit_text(
            f"⚠️ <b>Отвязать пост?</b>\n\n"
            f"Пост: {post_ref}\n"
            f"Пакет: {package_ref}\n\n"
            "Пост в Telegram не удаляется. Бот просто перестанет обновлять этот пост для выбранного пакета.",
            reply_markup=confirm_kb(f"unbind_do:{post_id}", "menu:posts")
        )
    finally:
        db.close()
    await callback.answer()


@router.callback_query(UnbindPost.confirm, F.data.startswith("unbind_do:"))
async def post_unbind_do(callback: CallbackQuery, state: FSMContext):
    post_id = int(callback.data.split(":")[1])
    admin_id, admin_username = get_admin_info(callback.from_user)
    db = SessionLocal()
    try:
        cp = db.query(crud.ChannelPost).filter(crud.ChannelPost.id == post_id).first()
        if not cp:
            await callback.answer("Пост уже отвязан.", show_alert=True)
            await state.clear()
            return
        package = crud.get_package(db, cp.package_id)
        location = crud.get_location(db, cp.location_id) if cp.location_id else None
        package_ref = format_package_ref(package, location)
        post_ref = format_post_ref(cp.channel_id, cp.message_id)
        crud.remove_channel_post(db, post_id, admin_id=admin_id, admin_username=admin_username)
        db.commit()
        await state.clear()
        await notify_log_chat(
            callback.bot,
            f"❌ [{admin_username or admin_id}] отвязал пост {post_ref}\n"
            f"Пакет: {package_ref}"
        )
        await callback.message.edit_text("✅ Пост отвязан.", reply_markup=posts_menu_kb())
    except Exception as e:
        db.rollback()
        await callback.message.edit_text(f"❌ Ошибка: {e}", reply_markup=posts_menu_kb())
    finally:
        db.close()
    await callback.answer()


# ── Синхронизация с PostgreSQL ────────────────────────────────

@router.callback_query(F.data == "menu:sync_pg")
async def sync_pg_handler(callback: CallbackQuery):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
        
    await callback.message.edit_text("⏳ Подключаюсь к БД и синхронизирую партнеров...")
    await callback.answer()
    
    import asyncio
    from database.postgres_sync import sync_partners_from_pg
    
    loop = asyncio.get_event_loop()
    res = await loop.run_in_executor(None, sync_partners_from_pg, db)
    db.close()
    
    if res.get("error"):
        text = f"❌ Ошибка синхронизации: {res['error']}"
    else:
        text = (
            "✅ Синхронизация завершена!\n"
            f"Добавлено: {res.get('added', 0)} | "
            f"Обновлено: {res.get('updated', 0)} | "
            f"Удалено связей: {res.get('deleted', 0)}"
        )
        await notify_log_chat(
            callback.bot,
            f"🔄 [{callback.from_user.username or callback.from_user.id}] запустил синк с БД. "
            f"Добавлено: {res.get('added', 0)}, обновлено: {res.get('updated', 0)}, "
            f"удалено связей: {res.get('deleted', 0)}, постов: {res.get('posts_added', 0)}, "
            f"постов назначено: {res.get('locations_fixed', 0)}"
        )
        
    await callback.message.edit_text(text, reply_markup=main_menu_kb())

# ── Обновить все посты вручную ────────────────────────────────

@router.callback_query(F.data == "menu:refresh")
async def refresh_all_posts(callback: CallbackQuery):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return

    await callback.message.edit_text("🔄 Обновляю все посты...")
    await callback.answer()

    try:
        packages = crud.get_all_packages_with_posts(db)
        total_ok, total_fail = 0, 0
        failures: list[tuple[str, str, str]] = []
        degraded_warnings: dict[tuple[str, int], list] = {}
        seen_posts = set()
        unique_posts = []
        for pkg in packages:
            db.refresh(pkg)
            for cp in crud.get_channel_posts(db, pkg.id):
                key = (cp.channel_id, cp.message_id)
                if key not in seen_posts:
                    seen_posts.add(key)
                    unique_posts.append((pkg, cp))
        total_posts = len(unique_posts)
        done_posts = 0
        for idx, (pkg, cp) in enumerate(unique_posts, 1):
            try:
                await callback.message.edit_text(
                    "🔄 Обновляю все посты...\n"
                    f"Пост {idx}/{total_posts}: {format_package_ref(pkg)}\n"
                    f"{cp.channel_id}/{cp.message_id}"
                )
            except Exception:
                pass
            try:
                results = await update_package_posts_detailed(pkg, [cp])
                for result in results:
                    if result.ok:
                        total_ok += 1
                        invalid_emojis = getattr(result, "invalid_custom_emojis", ())
                        if invalid_emojis:
                            post_key = (result.channel_id, result.message_id)
                            degraded_warnings.setdefault(post_key, []).extend(invalid_emojis)
                    else:
                        total_fail += 1
                        failures.append((format_package_ref(pkg), format_post_ref(result.channel_id, result.message_id), result.reason))
            except Exception as e:
                total_fail += 1
                failures.append((format_package_ref(pkg), format_post_ref(cp.channel_id, cp.message_id), str(e)))
            done_posts += 1
    finally:
        db.close()

    result_text = f"✅ Обновление завершено.\nУспешно: {total_ok} из {total_ok + total_fail} пост(ов)."
    if failures or degraded_warnings:
        lines = [result_text]
        if failures:
            lines.append(f"\n⚠️ Ошибки ({len(failures)}):")
            shown = 0
            for package_ref, post_ref, reason in failures:
                line = f"• {post_ref} — {html.escape(reason)}\n  Пакет: {package_ref}"
                if not _append_limited_report_line(lines, line):
                    break
                shown += 1
            if shown < len(failures):
                lines.append(f"... ещё {len(failures) - shown} ошибок. Остальное смотри в логах сервера.")
        if degraded_warnings:
            lines.append("\n⚠️ Недоступные custom emoji (временно заменены на обычные):")
            for (ch_id, msg_id), items in degraded_warnings.items():
                merged = merge_invalid_custom_emojis(items)
                block = f"{format_post_ref(ch_id, msg_id)}:\n{format_invalid_custom_emojis_html(merged)}"
                if not _append_limited_report_line(lines, block):
                    lines.append("... остальные предупреждения смотри в логах сервера.")
                    break
        result_text = "\n".join(lines)
    await callback.message.edit_text(result_text, reply_markup=main_menu_kb())

# ── Получатель уведомлений об истечении (Пакет) ───────────────

@router.callback_query(F.data == "package:set_admin")
async def package_set_admin_start(callback: CallbackQuery, state: FSMContext):
    db = SessionLocal()
    if not await admin_only_cb(callback, db):
        db.close()
        return
    try:
        locations = crud.get_locations(db)
        if not locations:
            await callback.message.edit_text("Сначала добавьте пост.", reply_markup=cancel_kb("menu:packages"))
            return
        await state.set_state(SetPackageAdmin.choose_location)
        await callback.message.edit_text("Выберите пост пакета:", reply_markup=locations_kb(locations, "set_adm_loc", back_cb="menu:packages", include_no_location=True))
    finally:
        db.close()
    await callback.answer()

@router.callback_query(SetPackageAdmin.choose_location, F.data.startswith("set_adm_loc:"))
async def package_set_admin_location(callback: CallbackQuery, state: FSMContext):
    loc_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    try:
        packages = crud.get_packages_no_location(db) if loc_id == 0 else crud.get_packages(db, loc_id)
        if not packages:
            await callback.answer("В этом посту нет пакетов.", show_alert=True)
            return
        await state.update_data(location_id=loc_id)
        await state.set_state(SetPackageAdmin.choose_package)
        await callback.message.edit_text("Выберите пакет:", reply_markup=packages_kb(packages, "set_adm_pkg", back_cb="back:set_adm:location"))
    finally:
        db.close()
    await callback.answer()

@router.callback_query(SetPackageAdmin.choose_package, F.data.startswith("set_adm_pkg:"))
async def package_set_admin_package(callback: CallbackQuery, state: FSMContext):
    pkg_id = int(callback.data.split(":")[1])
    db = SessionLocal()
    try:
        pkg = crud.get_package(db, pkg_id)
        await state.update_data(package_id=pkg_id)
        await state.set_state(SetPackageAdmin.enter_admin_id)
        
        current = f"<b>{pkg.notification_admin_id}</b>" if pkg.notification_admin_id else "не назначен"
        
        await callback.message.edit_text(
            f"Текущий получатель уведомлений для '{pkg.name}': {current}\n\n"
            f"Введите ID пользователя, группы или канала либо 0, чтобы удалить:",
            reply_markup=cancel_kb("back:set_adm:package")
        )
    finally:
        db.close()
    await callback.answer()

@router.message(SetPackageAdmin.enter_admin_id)
async def package_set_admin_enter(message: Message, state: FSMContext):
    db = SessionLocal()
    if not await admin_only(message, db):
        db.close()
        return
    
    text = message.text.strip()
    if not text.lstrip("-").isdigit():
        await message.answer("Пожалуйста, введите числовой Telegram ID.", reply_markup=cancel_kb("back:set_adm:package"))
        db.close()
        return
        
    admin_id_to_set = int(text)
    if admin_id_to_set == 0:
        admin_id_to_set = None

    data = await state.get_data()
    admin_id, admin_username = get_admin_info(message.from_user)
    try:
        pkg = crud.get_package(db, data["package_id"])
        location = crud.get_location(db, data["location_id"]) if data.get("location_id") else None
        pkg.notification_admin_id = admin_id_to_set
        db.commit()
        db.refresh(pkg)

        back_loc_id = data.get("location_id") or 0
        reply_markup = (
            _package_panel_kb(pkg.id, back_loc_id)
            if data.get("admin_back_package_id") == pkg.id
            else packages_menu_kb()
        )

        await state.clear()

        if admin_id_to_set:
            await notify_log_chat(
                message.bot,
                f"🔔 [{admin_username or admin_id}] назначил получателя уведомлений {admin_id_to_set}\n"
                f"Пакет: {format_package_ref(pkg, location)}"
            )
            await message.answer(f"✅ Для пакета '{pkg.name}' установлен получатель {admin_id_to_set}.", reply_markup=reply_markup)
        else:
            await notify_log_chat(
                message.bot,
                f"🔔 [{admin_username or admin_id}] убрал получателя уведомлений\n"
                f"Пакет: {format_package_ref(pkg, location)}"
            )
            await message.answer(f"✅ Для пакета '{pkg.name}' получатель уведомлений удалён.", reply_markup=reply_markup)
    finally:
        db.close()
