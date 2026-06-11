"""Клавиатуры для бота."""

from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from database.models import Location, Package, Partner, ChannelPost, MediaAttachment, Admin


# ── Главное меню ──────────────────────────────────────────────

def main_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📍 Посты", callback_data="menu:locations")],
        [InlineKeyboardButton(text="👮‍♂️ Администраторы", callback_data="menu:admins")],
        [InlineKeyboardButton(text="🔐 Аккаунты (Userbot)", callback_data="menu:accounts")],
        [InlineKeyboardButton(text="📜 История изменений", callback_data="menu:history")],
        [InlineKeyboardButton(text="⚙️ Настройки", callback_data="menu:settings")],
        [InlineKeyboardButton(text="🗄 Синхронизация с БД", callback_data="menu:sync_pg")],
        [InlineKeyboardButton(text="🔄 Принудительно обновить посты", callback_data="menu:refresh")],
    ])


def settings_menu_kb(log_chat_enabled: bool = True,
                     notification_chat_enabled: bool = False,
                     verified_months: int = 6,
                     verified_removal_days: int = 0) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(
        text="📝 Лог-чат",
        callback_data="settings:log_chat",
    )]]
    if log_chat_enabled:
        rows.append([InlineKeyboardButton(
            text="🔕 Отключить лог-чат",
            callback_data="settings:log_chat_disable",
        )])
    rows.append([InlineKeyboardButton(
        text="🔔 Чат уведомлений",
        callback_data="settings:notification_chat",
    )])
    if notification_chat_enabled:
        rows.append([InlineKeyboardButton(
            text="🔕 Отключить уведомления",
            callback_data="settings:notification_chat_disable",
        )])
    rows.append([InlineKeyboardButton(
        text=f"📅 Срок проверенного: {verified_months} мес.",
        callback_data="settings:verified_months",
    )])
    rows.append([InlineKeyboardButton(
        text=f"⏳ Дни удаления проверенных: {verified_removal_days}",
        callback_data="settings:verified_removal_days",
    )])
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="menu:main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ── Подменю ───────────────────────────────────────────────────

def partners_menu_kb() -> InlineKeyboardMarkup:
    return main_menu_kb()


def locations_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Добавить пост", callback_data="location:add")],
        [InlineKeyboardButton(text="📋 Список постов", callback_data="location:list")],
        [InlineKeyboardButton(text="🗑 Удалить пост", callback_data="location:delete")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="menu:main")],
    ])


def packages_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Добавить пакет", callback_data="package:add")],
        [InlineKeyboardButton(text="📋 Список пакетов", callback_data="package:list")],
        [InlineKeyboardButton(text="✏️ Оформление поста", callback_data="package:edit_template")],
        [InlineKeyboardButton(text="🔔 Уведомления", callback_data="package:set_admin")],
        [InlineKeyboardButton(text="↕️ Изменить пост пакета", callback_data="package:move")],
        [InlineKeyboardButton(text="🗑 Удалить пакет", callback_data="package:delete")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="menu:main")],
    ])


def posts_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔗 Привязать пост канала", callback_data="post:bind")],
        [InlineKeyboardButton(text="🔍 Предпросмотр поста", callback_data="post:preview")],
        [InlineKeyboardButton(text="ℹ️ Информация о посте", callback_data="post:info")],
        [InlineKeyboardButton(text="🔎 Найти пост по ссылке", callback_data="menu:find")],
        [InlineKeyboardButton(text="❌ Отвязать пост", callback_data="post:unbind")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="menu:main")],
    ])


def media_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Добавить медиа к пакету", callback_data="media:add")],
        [InlineKeyboardButton(text="📋 Список медиа пакета", callback_data="media:list")],
        [InlineKeyboardButton(text="🗑 Удалить медиа", callback_data="media:delete")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="menu:main")],
    ])


def admins_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Добавить", callback_data="admin:add")],
        [InlineKeyboardButton(text="❌ Удалить", callback_data="admin:remove")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="menu:main")],
    ])


def history_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📦 История по пакету", callback_data="history:package")],
        [InlineKeyboardButton(text="👤 Последние 50 изменений", callback_data="history:admin")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="menu:main")],
    ])


# ── Карточка поста (локации) ───────────────────────────────────

def location_card_kb(loc_id: int, packages_count: int, posts_count: int,
                     partners_active: int, partners_total: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text=f"📦 Пакеты ({packages_count})", callback_data=f"card_pkgs:{loc_id}"
        )],
        [InlineKeyboardButton(
            text=f"📌 Посты канала ({posts_count})", callback_data=f"card_posts:{loc_id}"
        )],
        [InlineKeyboardButton(
            text=f"👥 Партнёры ({partners_active}/{partners_total})",
            callback_data=f"card_partners:{loc_id}"
        )],
        [InlineKeyboardButton(text="✏️ Оформление поста", callback_data=f"card_template:{loc_id}")],
        [InlineKeyboardButton(text="🔍 Предпросмотр", callback_data=f"card_preview:{loc_id}")],
        [InlineKeyboardButton(text="🔔 Уведомления", callback_data=f"card_admin:{loc_id}")],
        [InlineKeyboardButton(text="🗑 Удалить пост", callback_data=f"card_delete:{loc_id}")],
        [InlineKeyboardButton(text="⬅️ Назад к постам", callback_data="location:list")],
    ])


def location_card_partners_kb(loc_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📋 Все партнёры по пакетам", callback_data=f"cp_all:{loc_id}")],
        [InlineKeyboardButton(text="↕️ Переместить партнёра", callback_data=f"cp_move:{loc_id}")],
        [InlineKeyboardButton(text="✏️ Обновить дату начала", callback_data=f"cp_date:{loc_id}")],
        [InlineKeyboardButton(text="🎨 Оформление партнёра", callback_data=f"cp_appearance:{loc_id}")],
        [InlineKeyboardButton(text="🙈 Скрыть партнёра", callback_data=f"cp_hide_start:{loc_id}")],
        [InlineKeyboardButton(text="🙈 Скрытые партнёры", callback_data=f"cp_hidden_list:{loc_id}")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data=f"loc_open:{loc_id}")],
    ])


def location_card_posts_kb(loc_id: int, posts: list) -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton(
            text=f"{'🖼' if cp.has_media else '📝'} {cp.channel_id}/{cp.message_id}",
            callback_data=f"cp_view:{loc_id}:{cp.id}"
        )]
        for cp in posts
    ]
    buttons.append([InlineKeyboardButton(text="🔗 Привязать пост", callback_data=f"loc_bind_post:{loc_id}")])
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=f"loc_open:{loc_id}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def locations_kb(locations: list[Location], cb_prefix: str,
                 back_cb: str = "menu:main",
                 include_no_location: bool = False) -> InlineKeyboardMarkup:
    buttons = []
    if include_no_location:
        buttons.append([InlineKeyboardButton(
            text="📦 Без поста", callback_data=f"{cb_prefix}:0"
        )])
    buttons += [
        [InlineKeyboardButton(
            text=f"{loc.emoji} {loc.name}",
            callback_data=f"{cb_prefix}:{loc.id}"
        )]
        for loc in locations
    ]
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=back_cb)])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def packages_kb(packages: list[Package], cb_prefix: str,
                back_cb: str = "menu:main",
                extra_buttons: list[list[InlineKeyboardButton]] | None = None) -> InlineKeyboardMarkup:
    buttons = list(extra_buttons or [])
    buttons += [
        [InlineKeyboardButton(
            text=f"{pkg.emoji} {pkg.name} (ID {pkg.source_pg_id or pkg.id})",
            callback_data=f"{cb_prefix}:{pkg.id}"
        )]
        for pkg in packages
    ]
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=back_cb)])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def partners_kb(partners: list[Partner], cb_prefix: str,
                show_status: bool = False,
                back_cb: str = "menu:partners") -> InlineKeyboardMarkup:
    buttons = []
    for p in partners:
        status = "" if not show_status else ("✅ " if p.is_active else "❌ ")
        text = f"{status}{p.username} (с {p.start_date.strftime('%m.%Y')})"
        buttons.append([InlineKeyboardButton(
            text=text, callback_data=f"{cb_prefix}:{p.id}"
        )])
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=back_cb)])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def hidden_partners_kb(partners: list[Partner], cb_prefix: str = "unhide_prtn",
                       back_cb: str = "menu:partners") -> InlineKeyboardMarkup:
    buttons = []
    for p in partners:
        text = f"🙈 {p.username} (с {p.start_date.strftime('%m.%Y')})"
        buttons.append([InlineKeyboardButton(
            text=text, callback_data=f"{cb_prefix}:{p.id}"
        )])
    if not buttons:
        buttons.append([InlineKeyboardButton(text="Скрытых партнёров нет", callback_data="noop")])
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=back_cb)])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def channel_posts_kb(posts: list[ChannelPost], cb_prefix: str,
                     back_cb: str = "menu:posts") -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton(
            text=f"{'🖼 ' if cp.has_media else '📝 '}{cp.channel_id} / {cp.message_id}",
            callback_data=f"{cb_prefix}:{cp.id}"
        )]
        for cp in posts
    ]
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=back_cb)])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def media_kb(media_list: list[MediaAttachment], cb_prefix: str,
             back_cb: str = "menu:media") -> InlineKeyboardMarkup:
    type_icons = {"photo": "🖼", "video": "🎬", "document": "📄"}
    buttons = [
        [InlineKeyboardButton(
            text=f"{type_icons.get(m.file_type, '📎')} {m.file_type} #{m.position + 1}",
            callback_data=f"{cb_prefix}:{m.id}"
        )]
        for m in media_list
    ]
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=back_cb)])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def admins_kb(admins: list[Admin], cb_prefix: str,
              back_cb: str = "menu:admins") -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton(
            text=f"❌ {'@' + a.username if a.username else str(a.telegram_id)}",
            callback_data=f"{cb_prefix}:{a.telegram_id}"
        )]
        for a in admins
    ]
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=back_cb)])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def confirm_kb(yes_data: str, no_data: str = "cancel") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Да, подтверждаю", callback_data=yes_data),
        InlineKeyboardButton(text="❌ Отмена", callback_data=no_data),
    ]])


def preview_confirm_kb(apply_data: str, edit_again_data: str) -> InlineKeyboardMarkup:
    """Клавиатура после предпросмотра поста."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Применить", callback_data=apply_data)],
        [InlineKeyboardButton(text="✏️ Редактировать снова", callback_data=edit_again_data)],
        [InlineKeyboardButton(text="⬅️ Отмена", callback_data="cancel")],
    ])


def template_part_kb(back_cb: str = "menu:packages",
                     include_middle: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="📝 Шапка поста", callback_data="tpl:header")],
    ]
    if include_middle:
        rows.append([InlineKeyboardButton(
            text="📝 Текст перед новыми", callback_data="tpl:middle"
        )])
    rows.extend([
        [InlineKeyboardButton(text="📝 Подвал поста", callback_data="tpl:footer")],
        [InlineKeyboardButton(text="🧩 Формат партнёра в посте", callback_data="tpl:partner_template")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data=back_cb)],
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def history_page_kb(offset: int, total: int, page_size: int,
                    entity_id: int) -> InlineKeyboardMarkup:
    buttons = []
    row = []
    if offset > 0:
        row.append(InlineKeyboardButton(
            text="⬅️", callback_data=f"hist_page:{entity_id}:{offset - page_size}"
        ))
    if offset + page_size < total:
        row.append(InlineKeyboardButton(
            text="➡️", callback_data=f"hist_page:{entity_id}:{offset + page_size}"
        ))
    if row:
        buttons.append(row)
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="menu:history")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def skip_kb(back_cb: str = "cancel") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⏭ Пропустить", callback_data="skip")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data=back_cb)],
    ])


def cancel_kb(back_cb: str = "cancel") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ Назад", callback_data=back_cb)],
    ])


def post_link_or_manual_kb(back_cb: str = "menu:posts") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✏️ Ввести вручную (ID канала + ID поста)", callback_data="bind:manual")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data=back_cb)],
    ])


def has_media_kb(back_cb: str = "cancel") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🖼 Да, есть медиа", callback_data="bind_media:yes"),
            InlineKeyboardButton(text="📝 Нет, только текст", callback_data="bind_media:no"),
        ],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data=back_cb)],
    ])
